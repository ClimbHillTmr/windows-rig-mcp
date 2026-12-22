#requires -Version 5.1
param([switch]$Inspect, [switch]$Describe)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework
[xml]$layout = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Panel.xaml') -Raw -Encoding UTF8
$reader = New-Object System.Xml.XmlNodeReader $layout
try { $window = [Windows.Markup.XamlReader]::Load($reader) } finally { $reader.Close() }
$ui = @{}
foreach ($name in 'CopyBtn','CopyCodeBtn','RefreshBtn','StartBtn','BootBtn','TsBtn','GatewayState','TsState','BootState','Url','Message') {
    $ui[$name] = $window.FindName($name)
}
$tsCli = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'

function Label([string]$key) { $window.Resources[$key] }
function Flag([bool]$value) { if ($value) { Label On } else { Label Off } }

function Get-DeploymentVersion([string]$Root) {
    $manifest = Join-Path $Root 'deployment.json'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { return '' }
    try {
        return [string]((Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json).version)
    } catch {
        return ''
    }
}

function Get-ConnectionCode([string]$Root) {
    if (-not $Root) { return $null }
    $recordPath = Join-Path $Root 'rig-connection.json'
    if (-not (Test-Path -LiteralPath $recordPath -PathType Leaf)) { return $null }
    try {
        $rec = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $h = [string]$rec.host
        $hn = [string]$rec.hostname
        $p = [int]$rec.port
        $sb = [string]$rec.sandbox
        $t = [int]$rec.tier
        if (-not $h -or -not $hn -or $p -le 0 -or $t -le 0 -or -not $sb) { return $null }
        $esc = { param([string]$s) $s.Replace('\', '\\').Replace('"', '\"') }
        $compact = ('{{"host":"{0}","hostname":"{1}","port":{2},"sandbox":"{3}","tier":{4}}}' -f `
            (& $esc $h), (& $esc $hn), $p, (& $esc $sb), $t)
        $bytes = [Text.Encoding]::UTF8.GetBytes($compact)
        return ('rig1:' + [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_'))
    } catch {
        return $null
    }
}

function Get-Deployment {
    $task = Get-ScheduledTask -TaskName 'rig-gateway' -TaskPath '\' -ErrorAction SilentlyContinue
    if (-not $task) {
        $task = Get-ScheduledTask -TaskName 'rig-gateway-user' -TaskPath '\' -ErrorAction SilentlyContinue
        if (-not $task -or $task.Description -ne 'rig-gateway one-click Tier 1' -or
            @($task.Actions).Count -ne 1 -or @($task.Triggers).Count -ne 1 -or
            $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
            $task.Principal.RunLevel -ne 'Limited' -or
            $task.Actions[0].Execute -notlike '*\.venv\Scripts\pythonw.exe' -or
            $task.Actions[0].Arguments -notmatch '^-I -m rig_gateway.server --transport streamable-http --host ([0-9.]+) --port ([0-9]+)$') { throw (Label Invalid) }
        $root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $task.Actions[0].Execute))
        return [pscustomobject]@{Task=$task; TaskName='rig-gateway-user'; Trigger=$task.Triggers[0];
            Root=$root; Address=$Matches[1]; Port=[int]$Matches[2]; Tier=1; LogonOnly=$true;
            Version=(Get-DeploymentVersion $root); Code=(Get-ConnectionCode $root)}
    }
    $actions = @($task.Actions)
    $triggers = @($task.Triggers)
    $allowedPs = @(
        (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'),
        (Join-Path $env:SystemRoot 'SysWOW64\WindowsPowerShell\v1.0\powershell.exe')
    )
    $execPath = [Environment]::ExpandEnvironmentVariables([string]$actions[0].Execute)
    if (-not $task -or $actions.Count -ne 1 -or ($allowedPs -notcontains $execPath)) {
        throw (Label Invalid)
    }
    $pattern = '-File\s+"([^"]+)"\s+-Root\s+"([^"]+)"\s+-BindIp\s+"?([0-9.]+)"?\s+-Port\s+(\d+)\s+-Tier\s+([123])'
    if ($actions[0].Arguments -notmatch $pattern) { throw (Label Invalid) }
    $runner, $root, $addr, $port, $tier = $Matches[1], $Matches[2], $Matches[3], [int]$Matches[4], $Matches[5]
    if (-not (Test-Path -LiteralPath $runner -PathType Leaf) -or
        $addr -eq '0.0.0.0' -or $port -lt 1 -or $port -gt 65535) { throw (Label Invalid) }
    $logonTrigger = @($triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' }) | Select-Object -First 1
    $bootTrigger = @($triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger' }) | Select-Object -First 1
    $trigger = if ($logonTrigger) { $logonTrigger } elseif ($bootTrigger) { $bootTrigger } else { $null }
    if (-not $trigger) { throw (Label Invalid) }
    [pscustomobject]@{Task=$task; TaskName='rig-gateway'; Trigger=$trigger;
        Root=$root; Address=([ipaddress]$addr).ToString(); Port=$port; Tier=$tier; LogonOnly=([bool]$logonTrigger);
        Version=(Get-DeploymentVersion $root); Code=(Get-ConnectionCode $root)}
}

if ($Describe) { Get-Deployment; return }

function Get-Listeners($deployment) {
    Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq $deployment.Port
}

function Get-TailscaleState {
    $svc = Get-Service -Name Tailscale -ErrorAction SilentlyContinue
    if (-not $svc -or -not (Test-Path -LiteralPath $tsCli -PathType Leaf)) { return (Label TsAbsent) }
    if ($svc.Status -ne 'Running') { return [string]$svc.Status }
    $json = & $tsCli status --json 2>$null
    if (-not $json) { return 'Service running / status unavailable' }
    ($json | ConvertFrom-Json).BackendState
}

$script:CurrentCode = $null

function Update-Panel {
    $ui.StartBtn.IsEnabled = $false
    $ui.BootBtn.IsEnabled = $false
    $ui.Url.Text = ''
    $ui.CopyBtn.IsEnabled = $false
    $ui.CopyCodeBtn.IsEnabled = $false
    $ui.BootState.Text = ''
    $script:CurrentCode = $null
    try {
        $d = Get-Deployment
        $ui.Url.Text = 'http://{0}:{1}/mcp' -f $d.Address, $d.Port
        $ui.CopyBtn.IsEnabled = $true
        $script:CurrentCode = $d.Code
        $ui.CopyCodeBtn.IsEnabled = [bool]$d.Code
        $listeners = @(Get-Listeners $d)
        $listener = if ($listeners.LocalAddress -contains $d.Address) { Label Listening }
                    elseif ($listeners.Count) { Label Busy } else { Label Idle }
        $version = if ($d.Version) { "v$($d.Version)  /  " } else { '' }
        $ui.GatewayState.Text = "$listener  /  Tier $($d.Tier)  /  $version$(Label Task) $($d.Task.State)"
        $ui.StartBtn.IsEnabled = -not $listeners.Count -and $d.Task.State -notin 'Disabled','Running'
        $logon = Get-ScheduledTask -TaskName 'rig-gateway-logon' -TaskPath '\' -ErrorAction SilentlyContinue
        $logonState = Label Missing
        if ($logon -and @($logon.Actions).Count -eq 1 -and
            $logon.Actions[0].Execute -eq $d.Task.Actions[0].Execute -and
            $logon.Actions[0].Arguments -eq $d.Task.Actions[0].Arguments) {
            $active = @($logon.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and $_.Enabled })
            $logonState = Flag ($logon.State -ne 'Disabled' -and $active.Count -gt 0)
        }
        $ui.BootState.Text = "$(Label Boot) $(Flag ($d.Trigger.Enabled -and $d.Task.State -ne 'Disabled'))  /  $(Label Logon) $logonState"
        $ui.BootBtn.Tag = -not $d.Trigger.Enabled
        $ui.BootBtn.Content = if ($d.Trigger.Enabled) { Label BootOff } else { Label BootOn }
        if ($d.LogonOnly) {
            $ui.BootState.Text = "$(Label Logon) $(Flag ($d.Trigger.Enabled -and $d.Task.State -ne 'Disabled'))"
            $ui.BootBtn.Content = if ($d.Trigger.Enabled) { Label LogonOff } else { Label LogonOn }
        }
        $ui.BootBtn.IsEnabled = $d.Task.State -ne 'Disabled'
    } catch { $ui.GatewayState.Text = $_.Exception.Message }
    try {
        $ui.TsState.Text = Get-TailscaleState
        $connected = $ui.TsState.Text -eq 'Running'
        $ui.TsBtn.IsEnabled = -not $connected -and $ui.TsState.Text -ne (Label TsAbsent)
        $ui.TsBtn.Content = if ($connected) { Label Connected } else { Label ConnectTs }
    } catch { $ui.TsState.Text = $_.Exception.Message }
}

function Invoke-PanelAction([scriptblock]$action) {
    try { $ui.Message.Text = & $action } catch { $ui.Message.Text = $_.Exception.Message }
    Update-Panel
}

$ui.CopyBtn.Add_Click({ try { [Windows.Clipboard]::SetText($ui.Url.Text); $ui.Message.Text = Label Copied }
                         catch { $ui.Message.Text = $_.Exception.Message } })
$ui.CopyCodeBtn.Add_Click({
    try {
        if (-not $script:CurrentCode) { $ui.Message.Text = Label CodeMissing; return }
        [Windows.Clipboard]::SetText($script:CurrentCode)
        $ui.Message.Text = Label CodeCopied
    } catch {
        $ui.Message.Text = $_.Exception.Message
    }
})
$ui.RefreshBtn.Add_Click({ Update-Panel })
$ui.StartBtn.Add_Click({ Invoke-PanelAction {
    $d = Get-Deployment
    if (@(Get-Listeners $d).Count) { return (Label Busy) }
    if ($d.Task.State -eq 'Disabled') { throw (Label TaskDisabled) }
    if ($d.Task.State -ne 'Running') { Start-ScheduledTask -InputObject $d.Task }
    Label Started
} })
$ui.BootBtn.Add_Click({ Invoke-PanelAction {
    $d = Get-Deployment
    if ($d.Task.State -eq 'Disabled') { throw (Label TaskDisabled) }
    $desired = [bool]$ui.BootBtn.Tag
    if ($d.Trigger.Enabled -ne $desired) {
        $d.Trigger.Enabled = $desired
        Set-ScheduledTask -TaskName $d.TaskName -TaskPath '\' -Trigger $d.Trigger | Out-Null
    }
    if ((Get-Deployment).Trigger.Enabled -ne $desired) { throw (Label Invalid) }
    Label Saved
} })
$ui.TsBtn.Add_Click({ Invoke-PanelAction {
    $svc = Get-Service -Name Tailscale
    if ($svc.Status -ne 'Running') { Start-Service -InputObject $svc }
    if ((Get-TailscaleState) -eq 'Running') { return (Label TsReady) }
    # The operator can see any sign-in URL or existing-preference conflict.
    Start-Process -FilePath $tsCli -ArgumentList 'up','--timeout=60s'
    Label TsStart
} })

Update-Panel
if ($Inspect) {
    [pscustomobject]@{ Endpoint=$ui.Url.Text; Gateway=$ui.GatewayState.Text; Tailscale=$ui.TsState.Text
        Autostart=$ui.BootState.Text; StartAvailable=$ui.StartBtn.IsEnabled; BootControl=$ui.BootBtn.IsEnabled
        CodeAvailable=$ui.CopyCodeBtn.IsEnabled }
    return
}
[void]$window.ShowDialog()
