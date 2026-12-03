#requires -Version 5.1
<#
.SYNOPSIS
    Shared discovery and manifest helpers for the rig-gateway deployment.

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

function Get-RigPython([string]$Root) {
    if ($Root) {
        $venv = Join-Path $Root '.venv\Scripts\python.exe'
        if (Test-Path -LiteralPath $venv -PathType Leaf) { return $venv }
    }
    foreach ($spec in 'py', 'python') {
        $cmd = Get-Command "$spec.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { return $cmd.Source }
    }
    return $null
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
        Root        = $resolvedRoot
        Manifest    = $manifest
        ManifestPath = (Join-Path $resolvedRoot 'deployment.json')
        Version     = $version
        BindIp      = $bind
        Port        = [int]$port
        Tier        = [int]$tier
        Mode        = $mode
        SandboxRoot = $sandbox
        TaskName    = if ($primary) { $primary.TaskName } else { $null }
        Task        = if ($primary) { $primary.Task } else { $null }
        Tasks       = $tasks
    }
}
