#requires -Version 5.1
<#
.SYNOPSIS
    Builds an offline-ready wheelhouse and manifest.sha256 for air-gapped Windows PCs.

.DESCRIPTION
    Downloads wheels for rig-gateway and all optional Tier 2/3 screen dependencies
    (plus setuptools and wheel so --no-build-isolation works cleanly offline) into
    <Root>\wheelhouse, then generates <Root>\manifest.sha256.

    Copy the resulting folder (or ZIP it) to any new Windows PC that already has
    a matching Python 3.10+ interpreter installed and run:

        Setup-Host.cmd -Offline -NoTailscale -BindIp <private-ip>
#>
[CmdletBinding()]
param(
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = ''
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')

$resolvedRoot = (Resolve-Path -LiteralPath $Root).Path
$py = if ($Python) { Test-RigPythonCandidate -Exe $Python } else { Get-RigPython -Root $resolvedRoot -IgnoreVenv }
if (-not $py) {
    throw 'Python 3.10+ is required to build an offline bundle.'
}

$wheelhouse = Join-Path $resolvedRoot 'wheelhouse'
New-Item -ItemType Directory -Path $wheelhouse -Force | Out-Null
Get-ChildItem -LiteralPath $wheelhouse -Filter '*.whl' -File -ErrorAction SilentlyContinue |
    Remove-Item -Force

Write-Host "Building offline wheelhouse under $wheelhouse using $py ..."
& $py -m pip download --dest $wheelhouse --disable-pip-version-check 'setuptools>=68' wheel "$resolvedRoot[all]"
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to download wheels for the offline bundle.'
}

$manifestScript = Join-Path $resolvedRoot 'deploy\New-PackageManifest.py'
if (Test-Path -LiteralPath $manifestScript -PathType Leaf) {
    & $py $manifestScript $resolvedRoot
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to generate manifest.sha256.'
    }
}

$count = @(Get-ChildItem -LiteralPath $wheelhouse -Filter '*.whl' -File).Count
Write-Host ''
Write-Host "Offline bundle ready at: $resolvedRoot ($count wheel files in wheelhouse\)."
Write-Host 'Copy this folder to the target Windows PC and run Setup-Host.cmd (or Setup-Host.cmd -Offline).'
