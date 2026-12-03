#requires -Version 5.1
<#
.SYNOPSIS
    One entry point for host installation and client connection.

.DESCRIPTION
    Setup-Host.cmd and Setup-Client.cmd are thin wrappers around this file.

    Host actions: Install (default), Upgrade, Status, Doctor, Uninstall, Export.
    Client actions: Connect (default), Doctor.

    Host state lives in one scheduled task and one deployment.json, managed by
    Host-Deployment.ps1. This file only prepares the machine (Tailscale,
    Python, the client CLI) and then delegates. Status and Doctor do not
    install anything.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Host', 'Client')][string]$Role,
    [Parameter(Position = 1)][string]$Action = '',
    [ValidateSet('Codex', 'Claude', 'Generic')][string]$Client,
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
    [switch]$Force,
    [switch]$RemoveFiles,
    [string]$Root
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')
$sourceRoot = Split-Path -Parent $PSScriptRoot
$hostDeploy = Join-Path $PSScriptRoot 'Host-Deployment.ps1'
$doctor = Join-Path $PSScriptRoot 'Doctor.ps1'
$helper = Join-Path $sourceRoot 'skills\rig-remote-ops\scripts\setup_connection.py'

if (-not $Action) { $Action = if ($Role -eq 'Client') { 'Connect' } else { 'Install' } }
if ($Client) { $Client = @('Codex', 'Claude', 'Generic') | Where-Object { $_ -eq $Client } | Select-Object -First 1 }
if ($Mode) { $Mode = @('Logon', 'Startup') | Where-Object { $_ -eq $Mode } | Select-Object -First 1 }
if ($Role -eq 'Client' -and $Action -notin @('Connect', 'Doctor')) {
    throw "Client supports Connect or Doctor, not $Action."
}
if ($Role -eq 'Host' -and $Action -eq 'Connect') {
    throw 'Host supports Install, Upgrade, Status, Doctor, Uninstall or Export.'
}

function Install-PackageId([string]$id) {
    if ($NoInstall) { throw "$id is required but -NoInstall was given." }
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw "Install Windows App Installer (WinGet), then rerun setup. Required package: $id"
    }
    & winget.exe install --id $id --exact --source winget --accept-package-agreements --accept-source-agreements | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "WinGet could not install $id (exit $LASTEXITCODE)." }
    $env:Path += ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Find-Python {
    foreach ($spec in 'py', 'python') {
        $exe = Get-Command "$spec.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $exe) { continue }
        $opts = @()
        if ($spec -eq 'py') { $opts += '-3' }
        try {
            $out = & $exe.Source @opts -c 'import sys; print(sys.executable) if sys.version_info >= (3,10) else sys.exit(1)' 2>$null
        } catch {
            # Windows App Installer aliases may exist before Python is installed.
            continue
        }
        if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path -LiteralPath $out -PathType Leaf)) { return $out }
    }
    return $null
}

function Ensure-Python {
    $python = Find-Python
    if ($python) { return $python }
    if ($NoInstall) { throw 'Python 3.10+ is required but -NoInstall was given.' }
    Install-PackageId 'Python.Python.3.12'
    $python = Find-Python
    if (-not $python) { throw 'Python 3.10+ was not found. Reopen setup after installation.' }
    return $python
}

function Connect-Tailnet {
    if ($NoTailscale) { return $null }
    $cli = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    if (-not (Test-Path -LiteralPath $cli)) {
        Install-PackageId 'Tailscale.Tailscale'
    }
    $service = Get-Service Tailscale -ErrorAction SilentlyContinue
    if (-not $service) { throw 'Tailscale is installed but its service was not found.' }
    if ($service.Status -ne 'Running') { Start-Service Tailscale }
    $status = (& $cli status --json | Out-String) | ConvertFrom-Json
    if ($status.BackendState -ne 'Running') {
        & $cli up --timeout=5m | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Complete Tailscale sign-in, then rerun setup.' }
    }
    $addr = & $cli ip -4 | Select-Object -First 1
    if ($LASTEXITCODE -ne 0 -or -not $addr) { throw 'Tailscale IPv4 is unavailable.' }
    return $addr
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

    if ($Role -eq 'Client') {
        if (-not $Record -and -not $ConnectCode) {
            Add-Type -AssemblyName PresentationFramework
            $dialog = New-Object Microsoft.Win32.OpenFileDialog
            $dialog.Title = 'Select rig-connection.json from the target PC'
            $dialog.Filter = 'Deployment record (*.json)|*.json'
            if (-not $dialog.ShowDialog()) { throw 'Select the host deployment record to connect.' }
            $Record = $dialog.FileName
        }
        $recordArg = if ($ConnectCode) { $ConnectCode } else { $Record }
        $tailnetIp = Connect-Tailnet
        $python = Ensure-Python
        if (-not $Client) {
            $choice = Read-Host 'MCP client: 1 Codex [default], 2 Claude Code, 3 print config only'
            $Client = switch ($choice) { '2' { 'Claude' } '3' { 'Generic' } '1' { 'Codex' } '' { 'Codex' } default { throw 'Choose 1, 2 or 3.' } }
        }
        if ($Client -ne 'Generic' -and -not (Get-Command $Client -ErrorAction SilentlyContinue)) {
            $id = if ($Client -eq 'Codex') { 'OpenAI.Codex' } else { 'Anthropic.ClaudeCode' }
            Install-PackageId $id
        }
        & $python $helper $recordArg $Client
        if ($LASTEXITCODE -ne 0) { throw 'Client registration or verification failed.' }
        return
    }

    if ($Action -in @('Status', 'Uninstall', 'Export')) {
        $deployArgs = @{ Action = $Action }
        if ($Root) { $deployArgs.Root = $Root }
        if ($Record) { $deployArgs.Record = $Record }
        if ($Force) { $deployArgs.Force = $true }
        if ($RemoveFiles) { $deployArgs.RemoveFiles = $true }
        & $hostDeploy @deployArgs
        exit $LASTEXITCODE
    }

    $tailnetIp = if ($BindIp) {
        $null
    } else {
        $deployed = Find-RigDeployment -Root $Root
        if ($deployed -and $deployed.BindIp -and $deployed.BindIp -notmatch '^100\.') {
            # A LAN/VPN deployment does not need Tailscale installed or signed in.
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
    if ($Force) { $deployArgs.Force = $true }
    if ($Record) { $deployArgs.Record = $Record }
    & $hostDeploy @deployArgs
    exit $LASTEXITCODE
} catch {
    Write-Error -ErrorAction Continue $_.Exception.Message
    exit 1
}
