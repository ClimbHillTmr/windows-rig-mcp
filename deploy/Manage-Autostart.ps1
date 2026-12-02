#requires -Version 5.1
<#
.SYNOPSIS
    Install, inspect, or remove the rig-gateway scheduled task.

.DESCRIPTION
    Two modes, chosen with -Mode:

      Startup  AtStartup, runs as SYSTEM. Survives a reboot with nobody logged
               in and needs no stored password. There is no interactive
               desktop, so screenshot and input tools do not work.

      Logon    AtLogOn, runs as the current user in their interactive session,
               so desktop tools work. Requires that user to sign in; it cannot
               fire at boot, and it is unavailable for a blank-password account
               when the machine is set to block blank-password logon.

    Installation verifies the deployed source set first, refuses to replace a
    task it did not create, and never starts a second instance on a port that
    is already listening.
#>
param(
    [ValidateSet('Install', 'Status', 'Uninstall', 'Start')][string]$Action = 'Status',
    [ValidateSet('Startup', 'Logon')][string]$Mode = 'Startup',
    [string]$TaskName = 'rig-gateway',
    [string]$Root = $PSScriptRoot,
    [System.Net.IPAddress]$BindIp,
    [ValidateRange(1024, 65535)][int]$Port = 8099,
    [ValidateSet(1, 2, 3)][int]$Tier = 1,
    [switch]$StartNow,
    [switch]$Force
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Description = 'rig-gateway scheduled task'
# Earlier revisions of this installer wrote a different description. Treat
# those as ours too, so a mode change can replace them -- but nothing else.
$LegacyDescriptions = @('rig-gateway interactive logon task')
$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$isAdmin = ([System.Security.Principal.WindowsPrincipal] [System.Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [System.Security.Principal.WindowsBuiltInRole]::Administrator)

$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue

function Test-Ours([object]$task) {
    if ($task.Description -eq $Description) { return $true }
    return $LegacyDescriptions -contains $task.Description
}

if ($Action -eq 'Status') {
    # Every rig-gateway* task, not just the one named on the command line. Two
    # of them race for the port, and a boot-time task silently wins -- which is
    # how a healthy-looking gateway ends up without a desktop.
    $siblings = @(Get-ScheduledTask -TaskPath '\' -ErrorAction SilentlyContinue |
        Where-Object { $_.TaskName -like 'rig-gateway*' })
    if ($siblings.Count -gt 1) {
        $enabled = @($siblings | Where-Object { $_.State -ne 'Disabled' })
        if ($enabled.Count -gt 1) {
            Write-Warning ("Multiple enabled autostart tasks ($(($enabled.TaskName) -join ', ')). " +
                'Only one may own the port; a boot-time task always beats a logon task.')
        }
    }
    if (-not $existing) {
        if ($siblings.Count -eq 0) { Write-Host 'Task is not installed.'; exit 0 }
        Write-Host "Task '$TaskName' is not installed. Other rig-gateway* tasks:"
        $siblings | Select-Object TaskName, State | Format-Table -AutoSize | Out-String | Write-Host
        exit 0
    }
    $existing | Select-Object TaskName, State
    'Mode      : ' + $existing.Description
    'User      : ' + $existing.Principal.UserId
    'LogonType : ' + $existing.Principal.LogonType
    'RunLevel  : ' + $existing.Principal.RunLevel
    foreach ($a in $existing.Actions) { 'Action    : ' + $a.Arguments }
    foreach ($g in $existing.Triggers) { 'Trigger   : ' + $g.CimClass.CimClassName }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath '\'
    'LastRun   : ' + $info.LastRunTime
    'LastResult: ' + $info.LastTaskResult
    'NextRun   : ' + $info.NextRunTime
    exit 0
}

if ($Action -eq 'Start') {
    if (-not $existing) { throw 'Task is not installed.' }
    $listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($listening) {
        Write-Host "Port $Port is already listening (PID(s): $(($listening.OwningProcess | Sort-Object -Unique) -join ', '))."
        Write-Host 'Stop that instance first; not starting a duplicate.'
        exit 0
    }
    Start-ScheduledTask -TaskName $TaskName -TaskPath '\'
    Write-Host 'Task started. A Running state is not proof the MCP endpoint answers.'
    exit 0
}

if ($Action -eq 'Uninstall') {
    if (-not $existing) { Write-Host 'Task is not installed.'; exit 0 }
    if (-not (Test-Ours $existing)) { throw 'Task was not created by this installer; refusing removal.' }
    if ($existing.State -eq 'Running') { Stop-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue }
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    Write-Host 'Removed.'
    exit 0
}

# --- Install -----------------------------------------------------------------
if ($Mode -eq 'Startup' -and -not $isAdmin) {
    throw 'Installing a startup task that runs as SYSTEM requires an elevated shell. Re-run as Administrator.'
}
if ($existing) {
    if (-not $Force) { throw 'Task already exists. Use -Force to replace this installer''s task.' }
    if (-not (Test-Ours $existing)) { throw 'Existing task was not created by this installer; refusing to replace it.' }
    if ($existing.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
}

if (-not $BindIp -or $BindIp.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
    throw 'Installation requires an explicit IPv4 -BindIp.'
}
$Root = (Resolve-Path -LiteralPath $Root).Path
if ($Root.Contains('"')) { throw 'Deployment directory must not contain a quote character.' }
foreach ($name in @('Deploy-OnRig.ps1', 'Run-Task.ps1')) {
    if (-not (Test-Path -LiteralPath (Join-Path $Root $name) -PathType Leaf)) { throw "Missing $name in deployment root." }
}

# Verify the deployed source set before creating any persistence.
& "$PSHOME\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'Deploy-OnRig.ps1') -Root $Root -VerifyOnly
if ($LASTEXITCODE -ne 0) { throw 'Deployment verification failed; task not installed.' }

# --- one deployment, one autostart mode --------------------------------------
$conflicts = @()
foreach ($sibling in @(Get-ScheduledTask -TaskPath '\' -ErrorAction SilentlyContinue |
        Where-Object { $_.TaskName -like 'rig-gateway*' -and $_.TaskName -ne $TaskName })) {
    $targets = @($sibling.Actions | ForEach-Object { $_.Arguments } |
        Where-Object { $_ -match 'Run-Task\.ps1' -and $_ -match "-Port\s+$Port(\s|$)" })
    if ($targets.Count -gt 0) { $conflicts += $sibling }
}
if ($conflicts.Count -gt 0) {
    $names = ($conflicts | ForEach-Object { "$($_.TaskName) [$($_.State)]" }) -join ', '
    if (-not $Force) {
        throw ("Another autostart task already targets this deployment and port: $names. " +
            'Two tasks race for the port, and the boot-time one always wins -- which starts ' +
            'the gateway in a non-interactive session. Uninstall or disable it first, or ' +
            'pass -Force to disable it here.')
    }
    foreach ($conflict in $conflicts) {
        Disable-ScheduledTask -TaskName $conflict.TaskName -TaskPath '\' | Out-Null
        Write-Host "Disabled conflicting task: $($conflict.TaskName) (was $($conflict.State))."
    }
}

$runner = Join-Path $Root 'Run-Task.ps1'
$arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Root "{1}" -BindIp "{2}" -Port {3} -Tier {4} -AutostartMode {5} -TaskName "{6}"' -f $runner, $Root, $BindIp, $Port, $Tier, $Mode, $TaskName
$taskAction = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument $arguments -WorkingDirectory $Root

if ($Mode -eq 'Startup') {
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
} else {
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
    $principal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited
}

$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $taskAction -Trigger $trigger `
    -Principal $principal -Settings $settings -Description $Description | Out-Null

Write-Host "Installed ($Mode). Description marker: $Description"
if ($Mode -eq 'Startup') {
    Write-Host 'Runs as SYSTEM at boot with no login required.'
    Write-Host 'There is no interactive desktop: capture_screen / type_text / press_keys will not work.'
} else {
    Write-Host "Starts when $currentUser signs in. No password stored."
}

$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    Write-Host "Port $Port is already listening (PID(s): $(($listening.OwningProcess | Sort-Object -Unique) -join ', '))."
    Write-Host 'Not starting the task; stop that instance first.'
    exit 0
}
if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName -TaskPath '\'
    Write-Host 'Task started. Verify the MCP endpoint; Running is not proof.'
}
Write-Host "Logs: $Root\startup-logs"
exit 0
