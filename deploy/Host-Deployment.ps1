#requires -Version 5.1
<#
.SYNOPSIS
    Install, upgrade, inspect or remove the rig-gateway host deployment.

.DESCRIPTION
    This is the stateful half of Setup-Host.cmd. Setup-Windows.ps1 prepares
    Tailscale, Python and the client; this script owns the deployment itself:

      * one scheduled task (rig-gateway), one deployment.json;
      * install and upgrade are the same verified operation, with a backup and
        an automatic rollback if the new process does not answer;
      * broken or cross-machine virtual environments (.venv) are detected and
        rebuilt automatically;
      * offline wheelhouse/ directories are detected automatically for
        air-gapped or restricted Windows rigs;
      * legacy rig-gateway-user / rig-gateway-logon tasks are migrated instead
        of racing the new task for the port;
      * the task runs hidden through Run-Task.ps1, so logon never opens a
        fragile console window while keeping interactive desktop visibility.

    It changes nothing without an explicit Action. Status and Export are
    read-only; Uninstall removes only tasks and firewall rules this project created.
#>
[CmdletBinding()]
param(
    [ValidateSet('Install', 'Upgrade', 'Status', 'Uninstall', 'Export', 'Firewall')][string]$Action = 'Install',
    [string]$Root,
    [string]$SourceRoot,
    [string]$Python,
    [System.Net.IPAddress]$BindIp,
    [ValidateRange(0, 65535)][int]$Port = 0,
    [ValidateRange(0, 3)][int]$Tier = 0,
    [string]$SandboxRoot,
    [ValidateSet('', 'Logon', 'Startup')][string]$Mode = '',
    [switch]$AllowTier3,
    [switch]$Offline,
    [switch]$Force,
    [switch]$RemoveFiles,
    [string]$Record
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')

$helperRelative = 'skills\rig-remote-ops\scripts\setup_connection.py'
$fileItems = @(
    'rig_gateway',
    'skills',
    'deploy',
    'docs',
    'wheelhouse',
    'pyproject.toml',
    'README.md',
    'README.en.md',
    'LICENSE',
    'Setup-Host.cmd',
    'Setup-Client.cmd',
    'Doctor.cmd',
    'Open-Panel.cmd',
    'manifest.sha256'
)
$skipPatterns = @('Deploy-Local-*', 'Recover-RigGateway.*', 'oneclick.settings.*', '__pycache__')

function Test-RigSkippedName([string]$Name) {
    foreach ($pattern in $skipPatterns) {
        if ($Name -like $pattern) { return $true }
    }
    return $false
}

function Resolve-RigRoot([string]$Path, [switch]$Create) {
    if (-not $Path) { return $null }
    if (Test-Path -LiteralPath $Path -PathType Container) { return (Resolve-Path -LiteralPath $Path).Path }
    $full = [IO.Path]::GetFullPath($Path)
    if ($Create) { New-Item -ItemType Directory -Path $full -Force | Out-Null }
    return $full
}

function Copy-RigTree([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Destination)) { New-Item -ItemType Directory -Path $Destination -Force | Out-Null }
    $base = (Resolve-Path -LiteralPath $Source).Path
    Get-ChildItem -LiteralPath $base -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object { -not (Test-RigSkippedName $_.Name) -and $_.FullName -notmatch '\\__pycache__\\' } |
        ForEach-Object {
            $relative = $_.FullName.Substring($base.Length).TrimStart('\')
            $target = Join-Path $Destination $relative
            $parent = Split-Path -Parent $target
            if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
}

function Backup-RigFiles([string]$TargetRoot, [string]$BackupRoot) {
    $filesRoot = Join-Path $BackupRoot 'files'
    foreach ($item in $fileItems) {
        if ($item -eq 'wheelhouse') { continue }
        $source = Join-Path $TargetRoot $item
        if (-not (Test-Path -LiteralPath $source)) { continue }
        $destination = Join-Path $filesRoot $item
        if (Test-Path -LiteralPath $source -PathType Container) {
            Copy-RigTree $source $destination
        } else {
            $parent = Split-Path -Parent $destination
            if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            Copy-Item -LiteralPath $source -Destination $destination -Force
        }
    }
}

function Restore-RigFiles([string]$TargetRoot, [string]$BackupRoot) {
    $filesRoot = Join-Path $BackupRoot 'files'
    if (-not (Test-Path -LiteralPath $filesRoot)) { return }
    foreach ($item in $fileItems) {
        if ($item -eq 'wheelhouse') { continue }
        $source = Join-Path $filesRoot $item
        $destination = Join-Path $TargetRoot $item
        if (-not (Test-Path -LiteralPath $source)) {
            if ($item -eq 'manifest.sha256' -and (Test-Path -LiteralPath $destination)) {
                Remove-Item -LiteralPath $destination -Force
            }
            continue
        }
        if ((Test-Path -LiteralPath $destination -PathType Leaf) -and
            (Test-Path -LiteralPath $source -PathType Container)) {
            Remove-Item -LiteralPath $destination -Force
        }
        if (Test-Path -LiteralPath $source -PathType Container) {
            # Merge rather than replace: local-only files must survive a rollback.
            Copy-RigTree $source $destination
        } else {
            Copy-Item -LiteralPath $source -Destination $destination -Force
        }
    }
}

function Install-RigFiles([string]$SourceRoot, [string]$TargetRoot) {
    foreach ($item in $fileItems) {
        $source = Join-Path $SourceRoot $item
        $destination = Join-Path $TargetRoot $item
        if (-not (Test-Path -LiteralPath $source)) {
            # A source checkout has no release manifest. Remove an old one so
            # Deploy-OnRig does not verify the new files against stale hashes.
            if ($item -eq 'manifest.sha256' -and (Test-Path -LiteralPath $destination)) {
                Remove-Item -LiteralPath $destination -Force
            }
            continue
        }
        if ((Test-Path -LiteralPath $destination -PathType Leaf) -and
            (Test-Path -LiteralPath $source -PathType Container)) {
            Remove-Item -LiteralPath $destination -Force
        }
        if (Test-Path -LiteralPath $source -PathType Container) {
            # Merge rather than replace: local-only deploy scripts on the rig
            # (for example a pinned recovery launcher) must survive an upgrade.
            Copy-RigTree $source $destination
        } else {
            Copy-Item -LiteralPath $source -Destination $destination -Force
        }
    }
}

function Save-RigTask([string]$TaskName, [string]$Directory) {
    try {
        $xml = Export-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction Stop
        $xml | Set-Content -LiteralPath (Join-Path $Directory "task-$TaskName.xml") -Encoding UTF8
    } catch {
        Write-Warning "Could not export task $TaskName for rollback: $($_.Exception.Message)"
    }
}

function Restore-RigTask([string]$XmlPath, [bool]$Start) {
    if (-not (Test-Path -LiteralPath $XmlPath -PathType Leaf)) { return }
    $name = [IO.Path]::GetFileNameWithoutExtension($XmlPath) -replace '^task-', ''
    $xml = Get-Content -LiteralPath $XmlPath -Raw -Encoding UTF8
    try {
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Xml $xml -Force | Out-Null
        if ($Start) { Start-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue }
        Write-Host "Restored scheduled task: $name"
    } catch {
        Write-Warning "Could not restore task ${name}: $($_.Exception.Message)"
    }
}

function Undo-RigDeployment {
    param([string]$TargetRoot, [string]$BackupRoot, [object[]]$OldTasks, [bool]$RestoreFiles)
    try { Stop-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue } catch { }
    try { Unregister-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -Confirm:$false -ErrorAction SilentlyContinue } catch { }
    if ($RestoreFiles) {
        try {
            Restore-RigFiles $TargetRoot $BackupRoot
        } catch {
            Write-Warning "Could not restore deployment files: $($_.Exception.Message)"
        }
    }
    foreach ($task in $OldTasks) {
        Restore-RigTask $task.Xml $task.WasRunning
    }
}

function Get-RigRuntimeManifestPaths {
    $paths = @()
    if ($env:RIG_RUNTIME_MANIFEST) { $paths += $env:RIG_RUNTIME_MANIFEST }
    if ($env:LOCALAPPDATA) { $paths += Join-Path $env:LOCALAPPDATA 'rig-gateway\runtime.json' }
    if ($env:SystemRoot) {
        $paths += Join-Path $env:SystemRoot 'System32\config\systemprofile\AppData\Local\rig-gateway\runtime.json'
    }
    return ($paths | Select-Object -Unique)
}

function Stop-RigDeploymentProcess([int]$PortNumber, [string]$Bind) {
    # AGENTS rule: identify the gateway by the runtime manifest it wrote, never
    # by matching command lines. A stopped task can leave its child holding the
    # port; only a manifest whose pid owns this port is stopped.
    if ($PortNumber -le 0) { return }
    $listenerPids = @(Get-NetTCPConnection -State Listen -LocalPort $PortNumber -ErrorAction SilentlyContinue |
        ForEach-Object { [int]$_.OwningProcess } | Sort-Object -Unique)
    if (-not $listenerPids.Count) { return }

    foreach ($manifestPath in (Get-RigRuntimeManifestPaths)) {
        $manifest = Read-RigJson $manifestPath
        if (-not $manifest) { continue }
        $manifestPid = Get-RigField $manifest 'pid'
        $manifestPort = Get-RigField $manifest 'port'
        $manifestHost = [string](Get-RigField $manifest 'host' '')
        if (-not $manifestPid -or [int]$manifestPort -ne $PortNumber) { continue }
        if ($Bind -and $manifestHost -and $manifestHost -ne $Bind) { continue }
        $processId = [int]$manifestPid
        if ($listenerPids -notcontains $processId) { continue }
        Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped gateway process from runtime manifest: $processId (port $PortNumber)"
    }
}

function Find-RigWheelhouse([string]$TargetRoot, [string]$SourcePath) {
    foreach ($base in @($TargetRoot, $SourcePath)) {
        if (-not $base) { continue }
        $candidate = Join-Path $base 'wheelhouse'
        if (-not (Test-Path -LiteralPath $candidate -PathType Container)) { continue }
        $wheels = @(Get-ChildItem -LiteralPath $candidate -Filter '*.whl' -File -ErrorAction SilentlyContinue)
        if ($wheels.Count -gt 0) { return $candidate }
    }
    return $null
}

function Install-RigVirtualEnv([string]$BasePython, [string]$TargetRoot, [string]$SourcePath, [string]$Extras, [bool]$ForceOffline) {
    $venvDir = Join-Path $TargetRoot '.venv'
    $venvPython = Join-Path $venvDir 'Scripts\python.exe'
    $healthyVenv = Test-RigPythonCandidate -Exe $venvPython -RequirePip
    if (-not $healthyVenv) {
        if (Test-Path -LiteralPath $venvDir) {
            Write-Host "Rebuilding stale or cross-machine virtual environment at $venvDir ..."
            Remove-Item -LiteralPath $venvDir -Recurse -Force
        }
        & $BasePython -m venv $venvDir
        if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
        $healthyVenv = Test-RigPythonCandidate -Exe $venvPython -RequirePip
        if (-not $healthyVenv) { throw "Created virtual environment at $venvDir is not runnable." }
    }

    $wheelhouse = Find-RigWheelhouse -TargetRoot $TargetRoot -SourcePath $SourcePath
    $spec = "$TargetRoot[$Extras]"
    if ($wheelhouse) {
        Write-Host "Installing deployment from offline wheelhouse ($wheelhouse) into $venvPython ..."
        & $venvPython -m pip install --upgrade --disable-pip-version-check --no-index --find-links $wheelhouse --no-build-isolation $spec
        if ($LASTEXITCODE -eq 0) { return $venvPython }
        if ($ForceOffline) {
            throw "Offline wheelhouse install failed from $wheelhouse. Rebuild the bundle with 'Setup-Host.cmd -Action Bundle' for this Python version."
        }
        Write-Warning 'Wheelhouse did not satisfy all packages; falling back to online PyPI install.'
    } elseif ($ForceOffline) {
        throw "No wheelhouse/*.whl found for -Offline install. Run 'Setup-Host.cmd -Action Bundle' on an online PC first."
    }

    Write-Host "Installing deployment into $venvPython ..."
    & $venvPython -m pip install --upgrade --disable-pip-version-check --retries 3 --timeout 30 $spec
    if ($LASTEXITCODE -ne 0) {
        throw "Gateway package installation failed. Check internet/proxy access, or build an offline bundle with 'Setup-Host.cmd -Action Bundle'."
    }
    return $venvPython
}

function Wait-RigListener([string]$Bind, [int]$Port, [int]$Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
        if ($listeners | Where-Object {
            $_.LocalAddress -eq $Bind -or $_.LocalAddress -eq '0.0.0.0' -or $_.LocalAddress -eq '::'
        }) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Invoke-RigExport([string]$PythonExe, [string]$TargetRoot, [string]$RecordPath,
                          [string]$Bind, [int]$PortNumber, [int]$TierNumber) {
    $helper = Join-Path $TargetRoot $helperRelative
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        throw "Verification helper is missing: $helper"
    }
    $recordDir = Split-Path -Parent $RecordPath
    if ($recordDir -and -not (Test-Path -LiteralPath $recordDir)) {
        New-Item -ItemType Directory -Path $recordDir -Force | Out-Null
    }
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        & $PythonExe $helper $RecordPath export $Bind $PortNumber $TierNumber $env:COMPUTERNAME
        if ($LASTEXITCODE -eq 0) { return $true }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Show-RigStatus([object]$Deployment) {
    if (-not $Deployment) {
        Write-Host 'No rig-gateway deployment was found.'
        return $false
    }
    Write-Host "root        : $($Deployment.Root)"
    Write-Host "version     : $($Deployment.Version)"
    Write-Host "endpoint    : http://$($Deployment.BindIp):$($Deployment.Port)/mcp"
    Write-Host "tier        : $($Deployment.Tier)"
    Write-Host "autostart   : $($Deployment.Mode)"
    Write-Host "sandbox     : $($Deployment.SandboxRoot)"
    if (-not $Deployment.Manifest) {
        Write-Host 'manifest    : missing (legacy deployment; run Setup-Host.cmd -Action Install to migrate)'
    } else {
        Write-Host "manifest    : $($Deployment.ManifestPath)"
    }
    if ($Deployment.TaskName) {
        $task = Get-ScheduledTask -TaskName $Deployment.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
        if ($task) {
            $info = Get-ScheduledTaskInfo -TaskName $Deployment.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
            Write-Host "task        : $($Deployment.TaskName) [$($task.State)] last=$($info.LastTaskResult)"
        }
    }
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Deployment.Port -ErrorAction SilentlyContinue)
    $listening = $listeners | Where-Object {
        $_.LocalAddress -eq $Deployment.BindIp -or $_.LocalAddress -eq '0.0.0.0' -or $_.LocalAddress -eq '::'
    }
    Write-Host "listener    : $(if ($listening) { 'yes' } else { 'no' })"
    $fw = Test-RigFirewallStatus $Deployment.BindIp $Deployment.Port
    Write-Host "firewall    : $($fw.Detail)"
    $health = Get-RigHttpStatus ("http://{0}:{1}/healthz" -f $Deployment.BindIp, $Deployment.Port) 5
    Write-Host "healthz     : $(if ($health -gt 0) { "HTTP $health" } else { 'no response' })"
    return $true
}

# --------------------------------------------------------------------------- actions

$existing = Find-RigDeployment -Root $Root

if ($Action -eq 'Status') {
    if (-not (Show-RigStatus $existing)) { exit 1 }
    exit 0
}

if ($Action -eq 'Firewall') {
    $fwBind = if ($BindIp) { $BindIp.ToString() } elseif ($existing -and $existing.BindIp) { $existing.BindIp } else { Get-RigPrivateIPv4 }
    $fwPort = if ($Port -gt 0) { $Port } elseif ($existing -and $existing.Port -gt 0) { $existing.Port } else { 8099 }
    if (-not $fwBind) { throw 'Pass -BindIp or configure a deployment first.' }
    if (-not (Test-RigAdmin)) {
        throw 'Configuring Windows Firewall requires an elevated (Administrator) PowerShell session.'
    }
    if (-not (Set-RigFirewallRule $fwBind $fwPort)) {
        throw "Could not configure Windows Firewall rule for ${fwBind}:$fwPort."
    }
    Write-Host "Configured private/tailnet inbound firewall rule for ${fwBind}:$fwPort."
    exit 0
}

if ($Action -eq 'Export') {
    if (-not $existing) { throw 'No deployment found to export.' }
    $pythonExe = Get-RigPython $existing.Root
    if (-not $pythonExe) { throw 'No runnable Python 3.10+ interpreter found for the deployment.' }
    $targetRecord = if ($Record) { $Record } else { Join-Path $existing.Root 'rig-connection.json' }
    if (-not (Invoke-RigExport $pythonExe $existing.Root $targetRecord $existing.BindIp $existing.Port $existing.Tier)) {
        throw 'The endpoint did not verify; no new record was issued.'
    }
    $helper = Join-Path $existing.Root $helperRelative
    $code = (& $pythonExe $helper $targetRecord code | Out-String).Trim()
    $copied = Set-RigClipboardText $code
    Write-Host "record      : $targetRecord"
    if ($code) {
        $clipSuffix = if ($copied) { ' (copied to clipboard)' } else { '' }
        Write-Host "connection  : $code$clipSuffix"
        Write-Host "client      : Setup-Client.cmd -ConnectCode `"$code`""
    }
    exit 0
}

if ($Action -eq 'Uninstall') {
    if (-not $existing) {
        $orphan = Get-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
        if ($orphan -and (Test-RigOurs $orphan -or $Force)) {
            Stop-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -Confirm:$false
            [void](Remove-RigFirewallRule)
            Write-Host 'Removed scheduled task: rig-gateway (no deployment manifest was found)'
        } else {
            Write-Host 'No rig-gateway deployment was found.'
        }
        exit 0
    }
    $task = Get-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($task) {
        if (-not (Test-RigOurs $task) -and -not $Force) {
            throw 'The rig-gateway task was not created by this installer; pass -Force to remove it.'
        }
        Stop-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -Confirm:$false
        Write-Host 'Removed scheduled task: rig-gateway'
    }
    foreach ($entry in @($existing.Tasks)) {
        if ($entry.TaskName -eq $script:RigTaskName) { continue }
        if (-not ($entry.Ours -or $Force)) {
            Write-Warning "Left unrelated task in place: $($entry.TaskName)"
            continue
        }
        Stop-ScheduledTask -TaskName $entry.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $entry.TaskName -TaskPath '\' -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Removed scheduled task: $($entry.TaskName)"
    }
    $pointer = Get-RigPointerPath
    if (Test-Path -LiteralPath $pointer) {
        $saved = Read-RigJson $pointer
        if ((Get-RigField $saved 'root') -eq $existing.Root) { Remove-Item -LiteralPath $pointer -Force }
    }
    Stop-RigDeploymentProcess $existing.Port $existing.BindIp
    if (Remove-RigFirewallRule) {
        Write-Host "Removed Windows Firewall rule: $($script:RigFirewallRuleName)"
    }
    if ($RemoveFiles) {
        $left = @()
        foreach ($item in @('rig_gateway', 'skills', 'deploy', 'docs', 'wheelhouse', '.venv',
                            'pyproject.toml', 'README.md', 'README.en.md', 'LICENSE',
                            'Setup-Host.cmd', 'Setup-Client.cmd', 'Doctor.cmd', 'Open-Panel.cmd',
                            'manifest.sha256', 'deployment.json', 'startup-logs')) {
            $path = Join-Path $existing.Root $item
            if (-not (Test-Path -LiteralPath $path)) { continue }
            try {
                Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction Stop
            } catch {
                $left += $item
            }
        }
        if ($left.Count) {
            Write-Warning ("Task removed, but these files are still in use: " + ($left -join ', ') +
                '. Close any running gateway and rerun with -RemoveFiles.')
        } else {
            Write-Host "Removed deployment files under $($existing.Root) (sandbox and record kept)."
        }
    } else {
        Write-Host "Deployment files were kept under $($existing.Root)."
    }
    exit 0
}

if ($Action -eq 'Upgrade' -and -not $existing) {
    throw 'No existing deployment was found. Run Install for a new deployment.'
}

# --- install / upgrade -------------------------------------------------------
$source = if ($SourceRoot) { Resolve-RigRoot $SourceRoot } else { (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path }
if (-not $source) { throw 'The source directory was not found.' }

$target = if ($existing) { $existing.Root } elseif ($Root) { Resolve-RigRoot $Root -Create } else { $source }
if (-not $target) { throw 'The deployment directory was not found.' }

if ($BindIp) { $bind = $BindIp.ToString() }
elseif ($existing -and $existing.BindIp) { $bind = $existing.BindIp }
else { $bind = Get-RigPrivateIPv4 }
if (-not $bind) { throw 'No private IPv4 address was found. Pass -BindIp explicitly (or -BindIp 127.0.0.1 for same-PC use).' }

$port = if ($Port -gt 0) { $Port } elseif ($existing -and $existing.Port -gt 0) { $existing.Port } else { 8099 }
$tier = if ($Tier -gt 0) { $Tier } elseif ($existing -and $existing.Tier -gt 0) { $existing.Tier } else { 1 }
$mode = if ($Mode) { $Mode } elseif ($existing -and $existing.Mode) { $existing.Mode } else { 'Logon' }

# A write tier must never inherit the installation directory by accident. Reuse
# a sandbox only when the existing deployment recorded one at the same tier;
# otherwise the operator names the owner-approved directory explicitly.
$recordedSandbox = if ($existing -and $existing.Manifest) {
    [string](Get-RigField $existing.Manifest 'sandbox_root' '')
} else { '' }
if ($recordedSandbox -and -not [IO.Path]::IsPathRooted($recordedSandbox)) {
    $recordedSandbox = ''
}
if ($SandboxRoot) {
    if (-not [IO.Path]::IsPathRooted($SandboxRoot)) {
        throw '-SandboxRoot must be an absolute path.'
    }
    $sandbox = $SandboxRoot
} elseif ($tier -ge 2) {
    if ($existing -and $existing.Tier -ge 2 -and $recordedSandbox) {
        $sandbox = $recordedSandbox
    } else {
        throw 'Tier 2/3 requires -SandboxRoot. Pass the owner-approved absolute directory; the installer will not use the deployment directory as a sandbox.'
    }
} elseif ($recordedSandbox) {
    $sandbox = $recordedSandbox
} else {
    $sandbox = Join-Path $target 'sandbox'
}

$tier3Authorized = $AllowTier3.IsPresent -or ($existing -and $existing.Tier -eq 3)
if ($tier -eq 3 -and -not $tier3Authorized) {
    throw 'Tier 3 requires -AllowTier3. It enables command execution and keyboard input.'
}
if ($tier -ge 2 -and -not (Test-Path -LiteralPath $sandbox)) {
    New-Item -ItemType Directory -Path $sandbox -Force | Out-Null
}

$isAdmin = Test-RigAdmin
if ($mode -eq 'Startup' -and -not $isAdmin) {
    throw 'A boot-time task runs as SYSTEM and needs an elevated shell. Use -Mode Logon or reopen as Administrator.'
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $target "backups\$stamp"
New-Item -ItemType Directory -Path $backup -Force | Out-Null

$oldTasks = @()
if ($existing) {
    foreach ($entry in $existing.Tasks) {
        Save-RigTask $entry.TaskName $backup
        $oldTasks += [pscustomobject]@{
            Name       = $entry.TaskName
            Xml        = (Join-Path $backup "task-$($entry.TaskName).xml")
            WasRunning = ($entry.Task.State -eq 'Running')
        }
    }
}
$existingTask = Get-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existingTask -and -not (Test-RigOurs $existingTask) -and -not $Force) {
    throw 'An unrelated rig-gateway task exists; refusing to replace it without -Force.'
}
if ($existingTask -and -not ($oldTasks | Where-Object { $_.Name -eq $script:RigTaskName })) {
    Save-RigTask $script:RigTaskName $backup
    $oldTasks += [pscustomobject]@{
        Name       = $script:RigTaskName
        Xml        = (Join-Path $backup "task-$($script:RigTaskName).xml")
        WasRunning = ($existingTask.State -eq 'Running')
    }
}

$restoreFiles = ($target -ne $source)
if ($restoreFiles) {
    $targetDeploy = [IO.Path]::GetFullPath((Join-Path $target 'deploy')).TrimEnd('\')
    if ([IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\') -eq $targetDeploy) {
        throw 'Run Setup-Host.cmd from the new source directory, not from the deployment being upgraded.'
    }
}
try {
    # Stop every task and manifest-owned process (including a previous port when
    # migrating ports) before touching files or rebuilding .venv.
    if ($existing) {
        foreach ($entry in $existing.Tasks) {
            if ($entry.Task.State -eq 'Running') {
                Stop-ScheduledTask -TaskName $entry.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
                Write-Host "Stopped task: $($entry.TaskName)"
            }
        }
    }
    if ($existingTask -and $existingTask.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -ErrorAction SilentlyContinue
    }
    if ($existing -and $existing.Port -gt 0 -and ($existing.Port -ne $port -or $existing.BindIp -ne $bind)) {
        Stop-RigDeploymentProcess $existing.Port $existing.BindIp
    }
    Stop-RigDeploymentProcess $port $bind
    for ($i = 0; $i -lt 15; $i++) {
        $held = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
        if (-not $held.Count) { break }
        Start-Sleep -Seconds 1
    }
    $held = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
    if ($held.Count) {
        $pids = ($held.OwningProcess | Sort-Object -Unique) -join ', '
        throw "Port $port is still held by PID(s): $pids. Stop that process or pick another -Port and rerun."
    }

    if ($restoreFiles) {
        Backup-RigFiles $target $backup
        Install-RigFiles $source $target
        Write-Host "Installed source from $source into $target"
    } else {
        Write-Host "Using the source already present in $target"
    }

    $pythonExe = if ($Python) { Test-RigPythonCandidate -Exe $Python } else { $null }
    if (-not $pythonExe) { $pythonExe = Get-RigPython -Root $target -IgnoreVenv }
    if (-not $pythonExe) { throw 'No runnable Python 3.10+ interpreter was found. Run Setup-Host.cmd to install it.' }

    $extras = if ($tier -ge 2) { 'all' } else { 'mcp' }
    $venv = Install-RigVirtualEnv -BasePython $pythonExe -TargetRoot $target -SourcePath $source -Extras $extras -ForceOffline $Offline.IsPresent

    $runner = Join-Path $target 'deploy\Run-Task.ps1'
    if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
        $runner = Join-Path $target 'Run-Task.ps1'
    }
    if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) { throw 'Run-Task.ps1 is missing from the deployment.' }

    $arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -Root "{1}" -BindIp "{2}" -Port {3} -Tier {4} -AutostartMode {5} -TaskName "{6}" -SandboxRoot "{7}"' -f `
        $runner, $target, $bind, $port, $tier, $mode, $script:RigTaskName, $sandbox
    if ($tier -eq 3) { $arguments += ' -AllowTier3' }
    $taskAction = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument $arguments -WorkingDirectory $target
    $taskSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
        -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

    if ($mode -eq 'Startup') {
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    } else {
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    }

    Register-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\' -Action $taskAction -Trigger $trigger `
        -Principal $principal -Settings $taskSettings -Description 'rig-gateway managed deployment' -Force | Out-Null
    Write-Host "Registered scheduled task: $($script:RigTaskName) ($mode)"

    if ($bind -notlike '127.*') {
        if ($isAdmin) {
            if (Set-RigFirewallRule $bind $port) {
                Write-Host "Configured Windows Firewall rule for private/tailnet TCP $port."
            }
        } else {
            $fwStatus = Test-RigFirewallStatus $bind $port
            if (-not $fwStatus.Covered) {
                Write-Host ("Note: running without Administrator elevation; if remote PCs are blocked by Windows Firewall, run once as Administrator:`n" +
                    "      powershell -NoProfile -ExecutionPolicy Bypass -File `"$target\deploy\Setup-Windows.ps1`" -Role Host -Action Firewall")
            }
        }
    }

    Start-ScheduledTask -TaskName $script:RigTaskName -TaskPath '\'
    if (-not (Wait-RigListener $bind $port 90)) {
        throw "The gateway did not listen on ${bind}:$port within 90 seconds. Run Doctor.cmd to inspect startup-logs."
    }

    $targetRecord = if ($Record) { $Record } else { Join-Path $target 'rig-connection.json' }
    if (-not (Invoke-RigExport $venv $target $targetRecord $bind $port $tier)) {
        throw 'The gateway started but the MCP endpoint did not verify.'
    }

    $installedAt = if ($existing -and $existing.Manifest) {
        Get-RigField $existing.Manifest 'installed_at' ((Get-Date).ToString('o'))
    } else { (Get-Date).ToString('o') }
    $packageManifest = if (Test-Path -LiteralPath (Join-Path $target 'manifest.sha256') -PathType Leaf) {
        'manifest.sha256'
    } else { $null }
    $manifest = [ordered]@{
        schema           = 1
        version          = (Get-RigVersion $target)
        root             = $target
        bind_ip          = $bind
        port             = $port
        tier             = $tier
        sandbox_root     = $sandbox
        autostart_mode   = $mode
        task_name        = $script:RigTaskName
        installed_at     = $installedAt
        updated_at       = (Get-Date).ToString('o')
        source_root      = $source
        package_manifest = $packageManifest
        python           = $venv
        record           = $targetRecord
    }
    Write-RigJson (Join-Path $target 'deployment.json') $manifest
    Write-RigJson (Get-RigPointerPath) ([ordered]@{
        schema     = 1
        root       = $target
        task_name  = $script:RigTaskName
        updated_at = (Get-Date).ToString('o')
    })

    if ($existing) {
        foreach ($entry in $existing.Tasks) {
            if ($entry.TaskName -eq $script:RigTaskName) { continue }
            if ($entry.Ours) {
                try {
                    Stop-ScheduledTask -TaskName $entry.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
                    Unregister-ScheduledTask -TaskName $entry.TaskName -TaskPath '\' -Confirm:$false
                    Write-Host "Removed legacy task: $($entry.TaskName)"
                } catch {
                    Write-Warning "Could not remove legacy task $($entry.TaskName): $($_.Exception.Message)"
                }
            } else {
                Write-Warning "Left unrelated task in place: $($entry.TaskName). Disable it if it owns the same port."
            }
        }
    }

    $helper = Join-Path $target $helperRelative
    $code = (& $venv $helper $targetRecord code | Out-String).Trim()
    $copied = Set-RigClipboardText $code
    Write-Host ''
    Write-Host "Verified http://${bind}:$port/mcp (Tier $tier, $mode)."
    Write-Host "Record      : $targetRecord"
    if ($code) {
        $clipSuffix = if ($copied) { ' (copied to clipboard)' } else { '' }
        Write-Host "Connection  : $code$clipSuffix"
    }
    Write-Host "Client      : Setup-Client.cmd -ConnectCode `"$code`""
    Write-Host "Panel       : Open-Panel.cmd"
    Write-Host "Diagnose    : Doctor.cmd"
    exit 0
} catch {
    $message = $_.Exception.Message
    Write-Warning "Deployment failed: $message"
    Undo-RigDeployment -TargetRoot $target -BackupRoot $backup -OldTasks $oldTasks -RestoreFiles $restoreFiles
    Write-Host "Backup kept at: $backup"
    throw
}
