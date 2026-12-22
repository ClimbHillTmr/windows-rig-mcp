#requires -Version 5.1
<#
.SYNOPSIS
    One entry point for host installation and client connection.

.DESCRIPTION
    Setup-Host.cmd and Setup-Client.cmd are thin wrappers around this file.

    Host actions: Install (default), Upgrade, Status, Doctor, Uninstall, Export,
                  Bundle (build an offline wheelhouse), Firewall.
    Client actions: Connect (default), Doctor.

    Host state lives in one scheduled task and one deployment.json, managed by
    Host-Deployment.ps1. This file prepares the machine (Tailscale, Python,
    the client CLI) and then delegates. Status and Doctor do not install anything.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Host', 'Client')][string]$Role,
    [Parameter(Position = 1)][string]$Action = '',
    [ValidateSet('Codex', 'Claude', 'Cursor', 'Gemini', 'VSCode', 'Generic')][string]$Client,
    [string]$Record,
    [string]$ConnectCode,
    [System.Net.IPAddress]$BindIp,
    [ValidateRange(0, 65535)][int]$Port = 0,
    [ValidateRange(0, 3)][int]$Tier = 0,
    [string]$SandboxRoot,
    [ValidateSet('', 'Logon', 'Startup')][string]$Mode = '',
    [switch]$AllowTier3,
    [switch]$NoTailscale,
    [switch]$NoInstall,
    [switch]$Offline,
    [switch]$Force,
    [switch]$RemoveFiles,
    [string]$Root
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')
$sourceRoot = Split-Path -Parent $PSScriptRoot
$hostDeploy = Join-Path $PSScriptRoot 'Host-Deployment.ps1'
$doctor = Join-Path $PSScriptRoot 'Doctor.ps1'
$offlineBuilder = Join-Path $PSScriptRoot 'New-OfflineBundle.ps1'
$helper = Join-Path $sourceRoot 'skills\rig-remote-ops\scripts\setup_connection.py'

Update-RigProcessPath
if ($Offline) { $NoInstall = $true }
if (-not $Action) { $Action = if ($Role -eq 'Client') { 'Connect' } else { 'Install' } }
if ($Client) {
    $Client = @('Codex', 'Claude', 'Cursor', 'Gemini', 'VSCode', 'Generic') |
        Where-Object { $_ -eq $Client } | Select-Object -First 1
}
if ($Mode) { $Mode = @('Logon', 'Startup') | Where-Object { $_ -eq $Mode } | Select-Object -First 1 }
if ($Role -eq 'Client' -and $Action -notin @('Connect', 'Doctor')) {
    throw "Client supports Connect or Doctor, not $Action."
}
if ($Role -eq 'Host' -and $Action -notin @('Install', 'Upgrade', 'Status', 'Doctor', 'Uninstall', 'Export', 'Bundle', 'Firewall')) {
    throw 'Host supports Install, Upgrade, Status, Doctor, Uninstall, Export, Bundle or Firewall.'
}

function Install-PackageId([string]$id) {
    if ($NoInstall) { throw "$id is required but -NoInstall/-Offline was given." }
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw "Install Windows App Installer (WinGet), or prepare an offline bundle with 'Setup-Host.cmd -Action Bundle'. Required package: $id"
    }
    & winget.exe install --id $id --exact --source winget --accept-package-agreements --accept-source-agreements | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "WinGet could not install $id (exit $LASTEXITCODE)." }
    Update-RigProcessPath
}

function Ensure-Python {
    $python = Get-RigPython -IgnoreVenv
    if ($python) { return $python }
    if ($NoInstall) { throw 'Python 3.10+ is required on this Windows PC (install Python 3.12+ or omit -NoInstall/-Offline).' }
    Install-PackageId 'Python.Python.3.12'
    $python = Get-RigPython -IgnoreVenv
    if (-not $python) { throw 'Python 3.10+ was installed but not yet detected. Reopen setup to refresh environment.' }
    return $python
}

function Find-TailscaleCli {
    $candidates = @()
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe') }
    if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'Tailscale\tailscale.exe') }
    $cmd = Get-Command 'tailscale.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { $candidates += $cmd.Source }
    foreach ($path in ($candidates | Select-Object -Unique)) {
        if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { return $path }
    }
    return $null
}

function Connect-Tailnet {
    if ($NoTailscale) { return $null }
    $cli = Find-TailscaleCli
    if (-not $cli) {
        if ($Offline) {
            $lanIp = Get-RigPrivateIPv4
            if ($lanIp) {
                Write-Warning "Offline mode without Tailscale installed; using private IPv4 $lanIp."
                return $lanIp
            }
        }
        Install-PackageId 'Tailscale.Tailscale'
        $cli = Find-TailscaleCli
    }
    if (-not $cli) { throw 'Tailscale CLI was not found after installation.' }
    $service = Get-Service Tailscale -ErrorAction SilentlyContinue
    if (-not $service) { throw 'Tailscale is installed but its service was not found.' }
    if ($service.Status -ne 'Running') { Start-Service Tailscale }
    $status = (& $cli status --json | Out-String) | ConvertFrom-Json
    if ($status.BackendState -ne 'Running') {
        & $cli up --timeout=5m | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Complete Tailscale sign-in, then rerun setup.' }
    }
    $addr = (& $cli ip -4 | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0 -or -not $addr) { throw 'Tailscale IPv4 is unavailable.' }
    return ([string]$addr).Trim()
}

function Resolve-ClientRecordInput {
    if ($ConnectCode) { return $ConnectCode.Trim() }
    if ($Record) { return $Record.Trim() }

    $localRecord = Join-Path $sourceRoot 'rig-connection.json'
    $clipboardCode = Get-RigClipboardConnectionCode
    $defaultValue = if ($clipboardCode) {
        $clipboardCode
    } elseif (Test-Path -LiteralPath $localRecord -PathType Leaf) {
        $localRecord
    } else {
        ''
    }

    $hint = if ($clipboardCode) {
        'Paste rig1: code or path, type B to browse, or press Enter to use clipboard rig1: code'
    } elseif ($defaultValue) {
        "Paste rig1: code or path, type B to browse, or press Enter for [$defaultValue]"
    } else {
        'Paste rig1: connection code, enter path to rig-connection.json, or press Enter to browse'
    }

    $entered = (Read-Host $hint).Trim().Trim('"', "'").Trim()
    if (-not $entered -and $defaultValue) {
        return $defaultValue
    }
    if ($entered -and $entered -notin @('b', 'B', 'browse', 'Browse')) {
        return $entered
    }

    Add-Type -AssemblyName PresentationFramework
    $dialog = New-Object Microsoft.Win32.OpenFileDialog
    $dialog.Title = 'Select rig-connection.json from the target PC'
    $dialog.Filter = 'Deployment record (*.json)|*.json'
    if (-not $dialog.ShowDialog()) {
        throw 'Paste a rig1: connection code or select rig-connection.json to connect.'
    }
    return $dialog.FileName
}

function Test-RecordNeedsTailscale([string]$PythonExe, [string]$RecordValue) {
    if ($NoTailscale) { return $false }
    try {
        $jsonText = (& $PythonExe $helper $RecordValue Show 2>$null | Out-String).Trim()
        if (-not $jsonText) { return $true }
        $parsed = $jsonText | ConvertFrom-Json
        $targetHost = [string](Get-RigField $parsed 'host' '')
        if (-not $targetHost) { return $true }
        return ($targetHost -match '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.')
    } catch {
        return $true
    }
}

try {
    if ($Role -eq 'Host' -and $Action -eq 'Doctor') {
        & $doctor -Role Host -Root $Root
        exit $LASTEXITCODE
    }
    if ($Role -eq 'Client' -and $Action -eq 'Doctor') {
        & $doctor -Role Client -Record $Record -ConnectCode $ConnectCode
        exit $LASTEXITCODE
    }
    if ($Role -eq 'Host' -and $Action -eq 'Bundle') {
        $python = Ensure-Python
        $bundleRoot = if ($Root) { $Root } else { $sourceRoot }
        & $offlineBuilder -Python $python -Root $bundleRoot
        exit $LASTEXITCODE
    }

    if ($Role -eq 'Client') {
        $recordArg = Resolve-ClientRecordInput
        $python = Ensure-Python
        if (Test-RecordNeedsTailscale -PythonExe $python -RecordValue $recordArg) {
            [void](Connect-Tailnet)
        }
        if (-not $Client) {
            $choice = (Read-Host 'MCP client: 1 Codex [default], 2 Claude Code, 3 Cursor, 4 Gemini CLI, 5 VS Code, 6 print config only').Trim()
            $Client = switch ($choice) {
                ''  { 'Codex' }
                '1' { 'Codex' }
                '2' { 'Claude' }
                '3' { 'Cursor' }
                '4' { 'Gemini' }
                '5' { 'VSCode' }
                '6' { 'Generic' }
                default { throw 'Choose 1 (Codex), 2 (Claude Code), 3 (Cursor), 4 (Gemini CLI), 5 (VS Code), or 6 (Generic).' }
            }
        }
        if ($Client -in @('Codex', 'Claude') -and -not (Get-Command $Client.ToLowerInvariant() -ErrorAction SilentlyContinue)) {
            $id = if ($Client -eq 'Codex') { 'OpenAI.Codex' } else { 'Anthropic.ClaudeCode' }
            Install-PackageId $id
        }
        & $python $helper $recordArg $Client
        if ($LASTEXITCODE -ne 0) { throw 'Client registration or verification failed.' }
        return
    }

    if ($Action -in @('Status', 'Uninstall', 'Export', 'Firewall')) {
        $deployArgs = @{ Action = $Action }
        if ($Root) { $deployArgs.Root = $Root }
        if ($Record) { $deployArgs.Record = $Record }
        if ($BindIp) { $deployArgs.BindIp = $BindIp }
        if ($Port) { $deployArgs.Port = $Port }
        if ($Force) { $deployArgs.Force = $true }
        if ($RemoveFiles) { $deployArgs.RemoveFiles = $true }
        & $hostDeploy @deployArgs
        exit $LASTEXITCODE
    }

    $tailnetIp = if ($BindIp) {
        $null
    } elseif ($NoTailscale) {
        $lanIp = Get-RigPrivateIPv4
        if (-not $lanIp) {
            throw 'No private IPv4 address was detected for -NoTailscale. Pass -BindIp explicitly (for same-PC trial, pass -BindIp 127.0.0.1).'
        }
        $lanIp
    } else {
        $deployed = Find-RigDeployment -Root $Root
        if ($deployed -and $deployed.BindIp -and $deployed.BindIp -notmatch '^100\.') {
            # A LAN/VPN/loopback deployment does not need Tailscale installed or signed in.
            $null
        } else {
            Connect-Tailnet
        }
    }
    $python = Ensure-Python
    $deployArgs = @{
        Action     = $Action
        SourceRoot = $sourceRoot
        Python     = $python
    }
    if ($Root) { $deployArgs.Root = $Root }
    if ($BindIp) { $deployArgs.BindIp = $BindIp }
    elseif ($tailnetIp) { $deployArgs.BindIp = [System.Net.IPAddress]::Parse($tailnetIp) }
    if ($Port) { $deployArgs.Port = $Port }
    if ($Tier) { $deployArgs.Tier = $Tier }
    if ($SandboxRoot) { $deployArgs.SandboxRoot = $SandboxRoot }
    if ($Mode) { $deployArgs.Mode = $Mode }
    if ($AllowTier3) { $deployArgs.AllowTier3 = $true }
    if ($Offline) { $deployArgs.Offline = $true }
    if ($Force) { $deployArgs.Force = $true }
    if ($Record) { $deployArgs.Record = $Record }
    & $hostDeploy @deployArgs
    exit $LASTEXITCODE
} catch {
    Write-Error -ErrorAction Continue $_.Exception.Message
    exit 1
}
