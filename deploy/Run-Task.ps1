#requires -Version 5.1
<#
.SYNOPSIS
    Runs the gateway from a scheduled task, waiting for the bind address first.

.DESCRIPTION
    At boot the network (including a mesh VPN adapter) is usually not up yet, so
    a server started immediately would fall back to a loopback bind or fail.
    This waits for the configured address, then starts the deploy script under
    a child process whose output goes to a file rather than an undrained pipe.

    Runs correctly under either a user logon task or a SYSTEM startup task.
    Under SYSTEM there is no interactive desktop: screenshot and input tools
    will not work, while file, process and command tools still do.
#>
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][System.Net.IPAddress]$BindIp,
    [ValidateRange(1024, 65535)][int]$Port = 8099,
    [ValidateSet(1, 2, 3)][int]$Tier = 1,
    # Recorded in the runtime manifest and reported by host_status: the server
    # cannot see which scheduled-task trigger fired, and "running as a boot
    # service" versus "running in someone's desktop" is the difference the
    # printer tools care about.
    [ValidateSet('Startup', 'Logon', 'Manual')][string]$AutostartMode = 'Manual',
    [string]$TaskName = ''
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$env:RIG_AUTOSTART_MODE = $AutostartMode
$env:RIG_AUTOSTART_TASK = $TaskName
try {
    $Root = (Resolve-Path -LiteralPath $Root).Path
    $deploy = Join-Path $Root 'Deploy-OnRig.ps1'
    if (-not (Test-Path -LiteralPath $deploy -PathType Leaf)) { throw 'Deployment script missing.' }

    $logs = Join-Path $Root 'startup-logs'
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $outLog = Join-Path $logs "$stamp.stdout.log"
    $errLog = Join-Path $logs "$stamp.stderr.log"

    # A boot-time trigger can precede the VPN adapter. Do not fall back to
    # loopback: a gateway nobody can reach is worse than a visible failure.
    $ready = $false
    for ($attempt = 1; $attempt -le 60; $attempt++) {
        $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue)
        if ($addresses.IPAddress -contains $BindIp.ToString()) { $ready = $true; break }
        Start-Sleep -Seconds 5
    }
    if (-not $ready) {
        "bind address $BindIp did not appear within 5 minutes" | Set-Content -LiteralPath $errLog -Encoding UTF8
        throw "Bind address $BindIp did not become available within five minutes."
    }

    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Root "{1}" -BindIp "{2}" -Port {3}' -f $deploy, $Root, $BindIp, $Port
    if ($Tier -eq 2) { $arguments += ' -EnableTier2' }
    if ($Tier -eq 3) { $arguments += ' -EnableTier3' }

    $child = Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $arguments `
        -WorkingDirectory $Root -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
    $child.WaitForExit()
    $child.Refresh()
    exit $child.ExitCode
} catch {
    Write-Error $_
    exit 1
}
