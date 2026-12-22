#requires -Version 5.1
<#
.SYNOPSIS
    Shared discovery, Python resolution, firewall and manifest helpers for rig-gateway.

.DESCRIPTION
    There used to be three task names, a connection record, a runtime manifest
    and a hand-edited settings file, with each script interpreting a different
    subset. This file is the one place that answers "what is deployed here":
    one scheduled task (rig-gateway), one deployment.json, with the legacy task
    names and task actions understood only long enough to migrate them.

    All callers dot-source this file. It changes nothing on its own.
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:RigTaskName = 'rig-gateway'
$script:RigLegacyTaskNames = @('rig-gateway-user', 'rig-gateway-logon')
$script:RigFirewallRuleName = 'rig-gateway-inbound-tcp'
$script:RigPrivateRemoteRanges = @(
    '100.64.0.0/10',
    '10.0.0.0/8',
    '172.16.0.0/12',
    '192.168.0.0/16',
    'LocalSubnet'
)
$script:RigTaskDescriptions = @(
    'rig-gateway managed deployment',
    'rig-gateway scheduled task',
    'rig-gateway one-click Tier 1',
    'rig-gateway interactive logon task'
)

function Get-RigStateDir {
    $base = $env:LOCALAPPDATA
    if (-not $base) { $base = $env:TEMP }
    return (Join-Path $base 'rig-gateway')
}

function Get-RigPointerPath {
    return (Join-Path (Get-RigStateDir) 'deployment.json')
}

function Test-RigAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Update-RigProcessPath {
    $rawParts = @()
    foreach ($scope in 'Machine', 'User') {
        $val = [Environment]::GetEnvironmentVariable('Path', $scope)
        if ($val) { $rawParts += ($val -split ';') }
    }
    if ($env:Path) { $rawParts += ($env:Path -split ';') }

    $seen = @{}
    $normal = @()
    $windowsApps = @()
    foreach ($entry in $rawParts) {
        $trimmed = ([string]$entry).Trim()
        if (-not $trimmed) { continue }
        $key = $trimmed.TrimEnd('\').ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        if ($key -like '*\microsoft\windowsapps*') {
            $windowsApps += $trimmed
        } else {
            $normal += $trimmed
        }
    }
    $env:Path = (@($normal) + @($windowsApps)) -join ';'
}

function Test-RigWindowsAppsStub([string]$PathValue) {
    if (-not $PathValue) { return $true }
    return ($PathValue.Replace('/', '\') -match '(?i)\\Microsoft\\WindowsApps\\')
}

function Test-RigPythonCandidate([string]$Exe, [string[]]$PrefixArgs = @(), [switch]$RequirePip) {
    if (-not $Exe -or (Test-RigWindowsAppsStub $Exe)) { return $null }
    if ([IO.Path]::IsPathRooted($Exe) -and -not (Test-Path -LiteralPath $Exe -PathType Leaf)) {
        return $null
    }
    $probe = if ($RequirePip) {
        'import sys, pip; print(sys.executable) if sys.version_info >= (3, 10) else sys.exit(1)'
    } else {
        'import sys; print(sys.executable) if sys.version_info >= (3, 10) else sys.exit(1)'
    }
    try {
        $out = & $Exe @PrefixArgs -c $probe 2>$null
        $code = $LASTEXITCODE
    } catch {
        return $null
    }
    if ($code -ne 0 -or -not $out) { return $null }
    $resolved = ([string]($out | Select-Object -First 1)).Trim()
    if (-not $resolved -or (Test-RigWindowsAppsStub $resolved)) { return $null }
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) { return $null }
    if ([IO.Path]::IsPathRooted($Exe) -and ($Exe -match '(?i)\\\.venv\\Scripts\\pythonw?\.exe$')) {
        return $Exe
    }
    return $resolved
}

function Get-RigPython([string]$Root = '', [switch]$IgnoreVenv) {
    if ($Root -and -not $IgnoreVenv) {
        $venv = Join-Path $Root '.venv\Scripts\python.exe'
        $verifiedVenv = Test-RigPythonCandidate -Exe $venv -RequirePip
        if ($verifiedVenv) { return $verifiedVenv }
    }

    $pyLauncher = Get-Command 'py.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pyLauncher) {
        foreach ($selector in @('-3.13', '-3.12', '-3.11', '-3.10', '-3')) {
            $verified = Test-RigPythonCandidate -Exe $pyLauncher.Source -PrefixArgs @($selector)
            if ($verified) { return $verified }
        }
    }

    $commands = @(Get-Command 'python.exe' -CommandType Application -All -ErrorAction SilentlyContinue)
    foreach ($cmd in $commands) {
        $verified = Test-RigPythonCandidate -Exe $cmd.Source
        if ($verified) { return $verified }
    }

    $searchRoots = @()
    if ($env:LOCALAPPDATA) { $searchRoots += (Join-Path $env:LOCALAPPDATA 'Programs\Python') }
    if ($env:ProgramFiles) { $searchRoots += $env:ProgramFiles }
    if (${env:ProgramFiles(x86)}) { $searchRoots += ${env:ProgramFiles(x86)} }
    $searchRoots += 'C:\'

    foreach ($base in ($searchRoots | Select-Object -Unique)) {
        if (-not $base -or -not (Test-Path -LiteralPath $base -PathType Container)) { continue }
        $dirs = @(Get-ChildItem -LiteralPath $base -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending)
        foreach ($dir in $dirs) {
            $candidate = Join-Path $dir.FullName 'python.exe'
            $verified = Test-RigPythonCandidate -Exe $candidate
            if ($verified) { return $verified }
        }
    }
    return $null
}

function Read-RigJson([string]$Path) {
    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        return (Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Write-RigJson([string]$Path, $Value) {
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $tmp = Join-Path $dir ('.' + [IO.Path]::GetFileName($Path) + '.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $Value | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $tmp -Encoding UTF8
        Move-Item -LiteralPath $tmp -Destination $Path -Force
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    }
}

function ConvertTo-RigConnectionCode($Record) {
    if ($null -eq $Record) { return $null }
    $hostVal = [string](Get-RigField $Record 'host' '')
    $hostnameVal = [string](Get-RigField $Record 'hostname' '')
    $portVal = [int](Get-RigField $Record 'port' 0)
    $sandboxVal = [string](Get-RigField $Record 'sandbox' '')
    $tierVal = [int](Get-RigField $Record 'tier' 0)
    if (-not $hostVal -or -not $hostnameVal -or $portVal -le 0 -or $tierVal -le 0 -or -not $sandboxVal) {
        return $null
    }
    $esc = {
        param([string]$s)
        return $s.Replace('\', '\\').Replace('"', '\"')
    }
    $compact = ('{{"host":"{0}","hostname":"{1}","port":{2},"sandbox":"{3}","tier":{4}}}' -f `
        (& $esc $hostVal), (& $esc $hostnameVal), $portVal, (& $esc $sandboxVal), $tierVal)
    $bytes = [Text.Encoding]::UTF8.GetBytes($compact)
    $b64 = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    return ('rig1:' + $b64)
}

function Set-RigClipboardText([string]$Text) {
    if (-not $Text) { return $false }
    try {
        if (Get-Command Set-Clipboard -ErrorAction SilentlyContinue) {
            Set-Clipboard -Value $Text -ErrorAction Stop
            return $true
        }
    } catch { }
    try {
        Add-Type -AssemblyName PresentationCore -ErrorAction Stop
        [Windows.Clipboard]::SetText($Text)
        return $true
    } catch {
        return $false
    }
}

function Get-RigClipboardConnectionCode {
    $raw = $null
    try {
        if (Get-Command Get-Clipboard -ErrorAction SilentlyContinue) {
            $raw = (Get-Clipboard -Raw -ErrorAction Stop)
        }
    } catch { }
    if (-not $raw) {
        try {
            Add-Type -AssemblyName PresentationCore -ErrorAction Stop
            if ([Windows.Clipboard]::ContainsText()) {
                $raw = [Windows.Clipboard]::GetText()
            }
        } catch { }
    }
    if (-not $raw) { return $null }
    $trimmed = ([string]$raw).Trim().Trim('"', "'").Trim()
    if ($trimmed -match '^rig1:[A-Za-z0-9_-]{16,}$') { return $trimmed }
    return $null
}

function Get-RigField($Object, [string]$Name, $Default = $null) {
    if ($null -eq $Object) { return $Default }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -ne $prop -and $null -ne $prop.Value -and "$($prop.Value)" -ne '') { return $prop.Value }
    return $Default
}

function Get-RigVersion([string]$Root) {
    $pyproject = Join-Path $Root 'pyproject.toml'
    if (Test-Path -LiteralPath $pyproject -PathType Leaf) {
        $match = Select-String -LiteralPath $pyproject -Pattern '^\s*version\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($match) { return $match.Matches[0].Groups[1].Value }
    }
    return 'unknown'
}

function Get-RigPrivateIPv4 {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -ne '0.0.0.0' })
    $tailnet = $addresses | Where-Object {
        $_.IPAddress -match '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.'
    } | Select-Object -First 1
    if ($tailnet) { return $tailnet.IPAddress }
    $lan = $addresses | Where-Object {
        $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)'
    } | Select-Object -First 1
    if ($lan) { return $lan.IPAddress }
    return $null
}

function Test-RigFirewallStatus([string]$BindIp, [int]$Port) {
    if (-not $BindIp -or $BindIp -like '127.*' -or $Port -le 0) {
        return [pscustomobject]@{
            Loopback    = $true
            RulePresent = $false
            Covered     = $true
            Detail      = 'loopback bind requires no inbound firewall rule'
        }
    }
    if (-not (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue)) {
        return [pscustomobject]@{
            Loopback    = $false
            RulePresent = $false
            Covered     = $false
            Detail      = 'NetSecurity firewall cmdlets unavailable'
        }
    }
    try {
        $rule = Get-NetFirewallRule -Name $script:RigFirewallRuleName -ErrorAction SilentlyContinue
        if (-not $rule) {
            return [pscustomobject]@{
                Loopback    = $false
                RulePresent = $false
                Covered     = $false
                Detail      = "no managed rule '$($script:RigFirewallRuleName)' for TCP $Port"
            }
        }
        $enabled = ([string]$rule.Enabled -eq 'True') -and ([string]$rule.Action -eq 'Allow')
        $portFilter = $rule | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue
        $ports = @($portFilter.LocalPort)
        $portMatches = ($ports -contains "$Port") -or ($ports -contains 'Any')
        $covered = ($enabled -and $portMatches)
        $detail = if ($covered) {
            "rule '$($script:RigFirewallRuleName)' allows private/tailnet TCP $Port"
        } else {
            "rule '$($script:RigFirewallRuleName)' exists but does not cover active TCP $Port"
        }
        return [pscustomobject]@{
            Loopback    = $false
            RulePresent = $true
            Covered     = $covered
            Detail      = $detail
        }
    } catch {
        return [pscustomobject]@{
            Loopback    = $false
            RulePresent = $false
            Covered     = $false
            Detail      = "could not query firewall rule: $($_.Exception.Message)"
        }
    }
}

function Set-RigFirewallRule([string]$BindIp, [int]$Port) {
    if (-not $BindIp -or $BindIp -like '127.*' -or $Port -le 0) { return $true }
    if (-not (Test-RigAdmin)) { return $false }
    if (-not (Get-Command New-NetFirewallRule -ErrorAction SilentlyContinue)) { return $false }
    try {
        $existing = Get-NetFirewallRule -Name $script:RigFirewallRuleName -ErrorAction SilentlyContinue
        if ($existing) {
            Remove-NetFirewallRule -Name $script:RigFirewallRuleName -ErrorAction SilentlyContinue
        }
        New-NetFirewallRule -Name $script:RigFirewallRuleName `
            -DisplayName "rig-gateway (Private/Tailnet TCP $Port)" `
            -Description 'rig-gateway managed inbound rule restricted to private and Tailscale IPv4 ranges' `
            -Direction Inbound -Action Allow -Enabled True `
            -Protocol TCP -LocalAddress $BindIp -LocalPort $Port `
            -RemoteAddress $script:RigPrivateRemoteRanges `
            -Profile Any | Out-Null
        return $true
    } catch {
        Write-Warning "Could not configure Windows Firewall rule: $($_.Exception.Message)"
        return $false
    }
}

function Remove-RigFirewallRule {
    if (-not (Test-RigAdmin)) { return $false }
    if (-not (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue)) { return $false }
    try {
        $existing = Get-NetFirewallRule -Name $script:RigFirewallRuleName -ErrorAction SilentlyContinue
        if ($existing) {
            Remove-NetFirewallRule -Name $script:RigFirewallRuleName -ErrorAction Stop
            return $true
        }
    } catch {
        Write-Warning "Could not remove Windows Firewall rule: $($_.Exception.Message)"
    }
    return $false
}

function Get-RigHttpStatus([string]$Url, [int]$TimeoutSeconds = 5) {
    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = 'GET'
        $request.Timeout = $TimeoutSeconds * 1000
        $request.Proxy = $null
        $response = $request.GetResponse()
        $status = [int]$response.StatusCode
        $response.Close()
        return $status
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        return 0
    } catch {
        return 0
    }
}

function Get-RigTaskNames {
    return @($script:RigTaskName) + $script:RigLegacyTaskNames
}

function Test-RigOurs($Task) {
    if ($null -eq $Task) { return $false }
    if ($script:RigTaskDescriptions -contains [string]$Task.Description) { return $true }
    foreach ($action in @($Task.Actions)) {
        $arguments = [string]$action.Arguments
        $execute = [string]$action.Execute
        if ($arguments -match 'Run-Task\.ps1|Run-AtLogon\.ps1|Deploy-OnRig\.ps1') { return $true }
        if ($execute -match '\\\.venv\\Scripts\\pythonw?\.exe$') { return $true }
    }
    return $false
}

function Get-RigTaskDeployment([string]$TaskName) {
    $task = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if (-not $task) { return $null }
    $actions = @($task.Actions)
    if ($actions.Count -ne 1) { return $null }
    $execute = [string]$actions[0].Execute
    $arguments = [string]$actions[0].Arguments

    $info = [ordered]@{
        TaskName    = $TaskName
        Task        = $task
        Root        = $null
        BindIp      = $null
        Port        = 0
        Tier        = 0
        Mode        = $null
        SandboxRoot = $null
        Legacy      = ([string]$task.Description -ne 'rig-gateway managed deployment')
        TriggerKind = $null
        Description = [string]$task.Description
        Ours        = (Test-RigOurs $task)
    }

    foreach ($trigger in @($task.Triggers)) {
        $kind = [string]$trigger.CimClass.CimClassName
        if ($kind -match 'Logon') { $info.TriggerKind = 'Logon'; break }
        if ($kind -match 'Boot') { $info.TriggerKind = 'Startup'; break }
    }

    if ($arguments -match '-Root\s+"([^"]+)"') { $info.Root = $Matches[1] }
    if ($arguments -match '-BindIp\s+"?([0-9.]+)"?') { $info.BindIp = $Matches[1] }
    if ($arguments -match '-Port\s+(\d+)') { $info.Port = [int]$Matches[1] }
    if ($arguments -match '-Tier\s+([123])') { $info.Tier = [int]$Matches[1] }
    if ($arguments -match '-AutostartMode\s+"?([A-Za-z]+)"?') { $info.Mode = $Matches[1] }
    if ($arguments -match '-SandboxRoot\s+"([^"]+)"') { $info.SandboxRoot = $Matches[1] }
    if ($arguments -match '--host\s+"?([0-9.]+)"?') { $info.BindIp = $Matches[1] }
    if ($arguments -match '--port\s+(\d+)') { $info.Port = [int]$Matches[1] }

    if (-not $info.Root -and $execute -match '^(.*)\\\.venv\\Scripts\\pythonw?\.exe$') {
        $info.Root = $Matches[1]
    }
    if (-not $info.Mode) { $info.Mode = $info.TriggerKind }
    if (-not $info.Tier) { $info.Tier = 1 }
    if ($info.Root -and -not $info.SandboxRoot) {
        $info.SandboxRoot = Join-Path $info.Root 'sandbox'
    }
    return [pscustomobject]$info
}

function Find-RigDeployment([string]$Root = '') {
    $manifest = $null
    $manifestRoot = $null

    if ($Root -and (Test-Path -LiteralPath $Root -PathType Container)) {
        $resolved = (Resolve-Path -LiteralPath $Root).Path
        $candidate = Read-RigJson (Join-Path $resolved 'deployment.json')
        if ($candidate) { $manifest = $candidate; $manifestRoot = $resolved }
    }
    if (-not $manifest) {
        $pointer = Read-RigJson (Get-RigPointerPath)
        $pointerRoot = Get-RigField $pointer 'root'
        if ($pointerRoot) {
            $candidate = Read-RigJson (Join-Path $pointerRoot 'deployment.json')
            if ($candidate) { $manifest = $candidate; $manifestRoot = $pointerRoot }
        }
    }

    $tasks = @()
    foreach ($name in (Get-RigTaskNames)) {
        $info = Get-RigTaskDeployment $name
        if ($info) { $tasks += $info }
    }

    if (-not $manifest) {
        foreach ($info in $tasks) {
            if (-not $info.Root) { continue }
            $candidate = Read-RigJson (Join-Path $info.Root 'deployment.json')
            if ($candidate) { $manifest = $candidate; $manifestRoot = $info.Root; break }
        }
    }

    $primary = $tasks | Where-Object { $_.TaskName -eq $script:RigTaskName } | Select-Object -First 1
    if (-not $primary) { $primary = $tasks | Select-Object -First 1 }
    $resolvedRoot = $manifestRoot
    if (-not $resolvedRoot -and $primary) { $resolvedRoot = $primary.Root }
    if (-not $resolvedRoot -and $Root -and (Test-Path -LiteralPath $Root -PathType Container)) {
        $resolvedRoot = (Resolve-Path -LiteralPath $Root).Path
    }
    if (-not $resolvedRoot) { return $null }

    $bind = Get-RigField $manifest 'bind_ip' (Get-RigField $primary 'BindIp')
    $port = Get-RigField $manifest 'port' (Get-RigField $primary 'Port' 0)
    $tier = Get-RigField $manifest 'tier' (Get-RigField $primary 'Tier' 1)
    $mode = Get-RigField $manifest 'autostart_mode' (Get-RigField $primary 'Mode' 'Logon')
    $sandbox = Get-RigField $manifest 'sandbox_root' (Get-RigField $primary 'SandboxRoot' (Join-Path $resolvedRoot 'sandbox'))
    $version = Get-RigField $manifest 'version' (Get-RigVersion $resolvedRoot)

    return [pscustomobject]@{
        Root         = $resolvedRoot
        Manifest     = $manifest
        ManifestPath = (Join-Path $resolvedRoot 'deployment.json')
        Version      = $version
        BindIp       = $bind
        Port         = [int]$port
        Tier         = [int]$tier
        Mode         = $mode
        SandboxRoot  = $sandbox
        TaskName     = if ($primary) { $primary.TaskName } else { $null }
        Task         = if ($primary) { $primary.Task } else { $null }
        Tasks        = $tasks
    }
}
