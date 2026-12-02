#requires -Version 5.1
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][System.Net.IPAddress]$BindIp,
    [ValidateRange(1024, 65535)][int]$Port = 8099,
    [ValidateSet(1, 2, 3)][int]$Tier = 1,
    [string]$TaskName = ''
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$env:RIG_AUTOSTART_MODE = 'Logon'
$env:RIG_AUTOSTART_TASK = $TaskName
try {
    $Root = (Resolve-Path -LiteralPath $Root).Path
    $deploy = Join-Path $Root 'Deploy-OnRig.ps1'
    if (-not (Test-Path -LiteralPath $deploy -PathType Leaf)) { throw 'Deployment script missing.' }
    # A login trigger can precede the VPN adapter. Do not fall back to loopback.
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue)
        if ($addresses.IPAddress -contains $BindIp.ToString()) { $ready = $true; break }
        Start-Sleep -Seconds 5
    }
    if (-not $ready) { throw 'Configured bind address did not become available within five minutes.' }
    $logs = Join-Path $Root 'startup-logs'
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Root "{1}" -BindIp "{2}" -Port {3}' -f $deploy, $Root, $BindIp, $Port
    if ($Tier -eq 2) { $arguments += ' -EnableTier2' }
    if ($Tier -eq 3) { $arguments += ' -EnableTier3' }
    # File redirection avoids an undrained anonymous output pipe.
    $child = Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $arguments -WorkingDirectory $Root -RedirectStandardOutput (Join-Path $logs "$stamp.stdout.log") -RedirectStandardError (Join-Path $logs "$stamp.stderr.log") -PassThru
    $child.WaitForExit()
    $child.Refresh()
    exit $child.ExitCode
} catch {
    Write-Error $_
    exit 1
}
