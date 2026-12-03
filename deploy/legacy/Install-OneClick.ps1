#requires -Version 5.1
<#
.SYNOPSIS
    Register the verified deployment as a startup task, with optional start.
.DESCRIPTION
    Asks for the deployment root, the address to bind, the port and the tier,
    then delegates to Manage-Autostart.ps1. It performs no deployment of its
    own, so the verification and the refuse-to-overwrite rules stay in one
    place.

    The answers are written to oneclick.settings.psd1 next to this
    script for reuse as prompt defaults. That file names a real machine's
    address and port: it is already covered by .gitignore and must not be
    committed.
#>
[CmdletBinding()]
param(
    [string]$Root,
    [System.Net.IPAddress]$BindIp,
    [ValidateRange(1024, 65535)][int]$Port = 8099,
    [ValidateSet(1, 2, 3)][int]$Tier = 1,
    [switch]$StartNow,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Read-Answer([string]$Prompt, [string]$Default) {
    if ($Default) { $text = Read-Host "$Prompt [$Default]" } else { $text = Read-Host $Prompt }
    if ([string]::IsNullOrWhiteSpace($text)) { return $Default }
    return $text.Trim()
}

$settings = Join-Path $PSScriptRoot 'oneclick.settings.psd1'
$previousSettings = $settings
if (-not (Test-Path -LiteralPath $settings)) {
    $previousSettings = Join-Path $PSScriptRoot 'oneclick.settings.ps1'
}
if (Test-Path -LiteralPath $previousSettings -PathType Leaf) {
    # A hand-edited or truncated file must not stop the installer; if it cannot
    # be read as data, fall through to asking rather than to a parse crash.
    try {
        $saved = Import-PowerShellDataFile -LiteralPath $previousSettings -ErrorAction Stop
        if (-not $Root -and $saved.Root) { $Root = [string]$saved.Root }
        if (-not $PSBoundParameters.ContainsKey('BindIp') -and $saved.BindIp) {
            $BindIp = [System.Net.IPAddress]::Parse([string]$saved.BindIp)
        }
        if (-not $PSBoundParameters.ContainsKey('Port') -and $saved.Port) { $Port = [int]$saved.Port }
        if (-not $PSBoundParameters.ContainsKey('Tier') -and $saved.Tier) { $Tier = [int]$saved.Tier }
        Write-Host "Using saved settings from $previousSettings"
    } catch {
        Write-Warning "Ignoring unreadable settings file: $($_.Exception.Message)"
    }
}

Write-Host ''
Write-Host '=== rig-gateway one-step install ==='
Write-Host 'Press Enter to accept a saved or default value.'
if (-not $Root) { $Root = Read-Answer 'Deployment root (contains Deploy-OnRig.ps1)' $PSScriptRoot }
if (-not $PSBoundParameters.ContainsKey('BindIp') -or -not $BindIp) {
    $ipText = Read-Answer 'Address to bind (must exist on this machine)' ($(if ($BindIp) { $BindIp.ToString() } else { '' }))
    $BindIp = [System.Net.IPAddress]::Parse($ipText)
}
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = [int](Read-Answer 'TCP port' "$Port") }
if (-not $PSBoundParameters.ContainsKey('Tier')) { $Tier = [int](Read-Answer 'Tier (1 read-only, 2 +write, 3 +command/input)' "$Tier") }

$Root = (Resolve-Path -LiteralPath $Root).Path
if (-not (Test-Path -LiteralPath (Join-Path $Root 'Deploy-OnRig.ps1') -PathType Leaf)) {
    throw "No Deploy-OnRig.ps1 under $Root. Upload the deploy tree there first."
}
# Check the address here so a typo fails before anything is registered.
$present = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress
if ($present -notcontains $BindIp.ToString()) {
    throw "Address $BindIp is not configured on this machine. Nothing was installed."
}

# Persist only what was confirmed, and say where it went. Keep the file private.
@"
# Written by Install-OneClick.ps1. Contains this machine's address and port.
# Do not commit. Delete this file to make the next run ask again.
@{
    Root   = '$($Root -replace "'", "''")'
    BindIp = '$($BindIp)'
    Port   = $Port
    Tier   = $Tier
}
"@ | Set-Content -LiteralPath $settings -Encoding UTF8
Write-Host "Saved settings: $settings (do not commit)"
Write-Host ''

$manage = Join-Path $PSScriptRoot 'Manage-Autostart.ps1'
$manageArgs = @{ Action = 'Install'; Root = $Root; BindIp = $BindIp; Port = $Port; Tier = $Tier }
if ($StartNow) { $manageArgs.StartNow = $true }
if ($Force) { $manageArgs.Force = $true }
& $manage @manageArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ''
Write-Host 'Next: verify the endpoint rather than trusting the task state.'
Write-Host "  http://$BindIp`:$Port/mcp   (MCP client, streamable-HTTP)"
Write-Host 'Then call host_status and system_info before relying on it.'
