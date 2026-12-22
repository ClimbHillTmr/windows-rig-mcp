#requires -Version 5.1
<#
.SYNOPSIS
    Runs the gateway from a scheduled task, waiting for the bind address first.

.DESCRIPTION
    At boot the network (including a mesh VPN adapter) is usually not up yet, so
    a server started immediately would fall back to a loopback bind or fail.
    This waits for the configured address, rotates older startup logs, then
    starts the deploy script under a hidden child process whose output goes to a
    file rather than an undrained pipe.

    This is the only task runner used by the current installer. It carries the
    sandbox root and the Tier 3 second key into the server environment, so a
    logon task has the same policy as a manually started instance.
#>
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][System.Net.IPAddress]$BindIp,
    [ValidateRange(1024, 65535)][int]$Port = 8099,
    [ValidateSet(1, 2, 3)][int]$Tier = 1,
    [ValidateSet('Startup', 'Logon', 'Manual')][string]$AutostartMode = 'Manual',
    [string]$TaskName = '',
    [string]$SandboxRoot = '',
    [switch]$AllowTier3
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Tier -eq 3 -and -not $AllowTier3) {
    throw 'Tier 3 requires -AllowTier3 in the task action; refusing to run with elevated tools silently.'
}
if ($Tier -ge 2 -and -not $SandboxRoot) {
    throw 'Tier 2/3 requires -SandboxRoot in the task action; refusing to use the deployment directory as a sandbox.'
}
if (-not $SandboxRoot) { $SandboxRoot = Join-Path $Root 'sandbox' }
if (-not (Test-Path -LiteralPath $SandboxRoot)) {
    New-Item -ItemType Directory -Path $SandboxRoot -Force | Out-Null
}

$env:RIG_AUTOSTART_MODE = $AutostartMode
$env:RIG_AUTOSTART_TASK = $TaskName
$env:RIG_SANDBOX_ROOT = $SandboxRoot
if ($Tier -eq 3) { $env:RIG_ALLOW_TIER3 = '1' }

try {
    $Root = (Resolve-Path -LiteralPath $Root).Path
    $deploy = Join-Path $Root 'deploy\Deploy-OnRig.ps1'
    if (-not (Test-Path -LiteralPath $deploy -PathType Leaf)) {
        # Older deployments kept the launcher at the root.
        $deploy = Join-Path $Root 'Deploy-OnRig.ps1'
    }
    if (-not (Test-Path -LiteralPath $deploy -PathType Leaf)) { throw 'Deployment script missing.' }

    $logs = Join-Path $Root 'startup-logs'
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $oldLogs = @(Get-ChildItem -LiteralPath $logs -Filter '*.log' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -Skip 40)
    foreach ($old in $oldLogs) {
        Remove-Item -LiteralPath $old.FullName -Force -ErrorAction SilentlyContinue
    }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $outLog = Join-Path $logs "$stamp.stdout.log"
    $errLog = Join-Path $logs "$stamp.stderr.log"
    "mode=$AutostartMode tier=$Tier bind=$BindIp port=$Port sandbox=$SandboxRoot task=$TaskName" |
        Set-Content -LiteralPath $errLog -Encoding UTF8

    # A boot-time trigger can precede the VPN adapter. Do not fall back to
    # loopback: a gateway nobody can reach is worse than a visible failure.
    $targetIp = $BindIp.ToString()
    $ready = ($targetIp -like '127.*')
    if (-not $ready) {
        for ($attempt = 1; $attempt -le 60; $attempt++) {
            $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue)
            if ($addresses.IPAddress -contains $targetIp) { $ready = $true; break }
            Start-Sleep -Seconds 5
        }
    }
    if (-not $ready) {
        "bind address $BindIp did not appear within 5 minutes" | Add-Content -LiteralPath $errLog -Encoding UTF8
        throw "Bind address $BindIp did not become available within five minutes."
    }

    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Root "{1}" -BindIp "{2}" -Port {3} -SandboxRoot "{4}"' -f `
        $deploy, $Root, $BindIp, $Port, $SandboxRoot
    if ($Tier -eq 2) { $arguments += ' -EnableTier2' }
    if ($Tier -eq 3) { $arguments += ' -EnableTier3' }

    $child = Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $arguments `
        -WorkingDirectory $Root -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
    $child.WaitForExit()
    $child.Refresh()
    exit $child.ExitCode
} catch {
    Write-Error $_
    exit 1
}
