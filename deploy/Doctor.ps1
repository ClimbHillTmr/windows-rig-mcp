#requires -Version 5.1
<#
.SYNOPSIS
    One diagnostic entry point for a rig-gateway host or client.

.DESCRIPTION
    Reports the facts in the order they can fail: task, listener, firewall,
    HTTP health, MCP handshake and inventory, then the newest log tail. It exits
    non-zero on the first layer that is not proven, so a green run means the
    endpoint was actually used -- not merely that a socket accepted a connection.

    Host mode discovers the deployment from deployment.json or the scheduled
    task. Client mode accepts a rig-connection.json path, a rig1: code, or a
    rig1: code currently on the clipboard.
#>
[CmdletBinding()]
param(
    [ValidateSet('Host', 'Client')][string]$Role = 'Host',
    [string]$Root,
    [string]$Record,
    [string]$ConnectCode
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')

# Double-clicking Doctor.cmd on a client should diagnose the client when there
# is no host deployment here, using a sibling record or a clipboard rig1: code.
if ($Role -eq 'Host' -and -not $Record -and -not $ConnectCode -and -not (Find-RigDeployment -Root $Root)) {
    $candidate = Join-Path (Split-Path -Parent $PSScriptRoot) 'rig-connection.json'
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $Role = 'Client'
        $Record = $candidate
    } else {
        $clip = Get-RigClipboardConnectionCode
        if ($clip) {
            $Role = 'Client'
            $ConnectCode = $clip
        }
    }
}
if ($ConnectCode -and -not $PSBoundParameters.ContainsKey('Role')) {
    $Role = 'Client'
}

$sourceRoot = Split-Path -Parent $PSScriptRoot
$helperRelative = 'skills\rig-remote-ops\scripts\setup_connection.py'
$verifierRelative = 'skills\rig-remote-ops\scripts\verify_endpoint.py'
$failures = 0

function Pass([string]$Step, [string]$Detail) { Write-Host "[ ok ] ${Step}: $Detail" }
function Warn([string]$Step, [string]$Detail) { Write-Host "[warn] ${Step}: $Detail" }
function Fail([string]$Step, [string]$Detail) {
    Write-Host "[FAIL] ${Step}: $Detail"
    $script:failures++
}

function Get-RigHttpJson([string]$Url) {
    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = 'GET'
        $request.Timeout = 5000
        $request.Proxy = $null
        $response = $request.GetResponse()
        $reader = New-Object System.IO.StreamReader($response.GetResponseStream())
        $text = $reader.ReadToEnd()
        $reader.Close()
        $response.Close()
        return ($text | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Show-NewestLogs([string]$RootPath, [int]$Count = 3) {
    $logs = Join-Path $RootPath 'startup-logs'
    if (-not (Test-Path -LiteralPath $logs -PathType Container)) {
        Write-Host '       logs: none (the task may not have started through Run-Task.ps1)'
        return
    }
    $files = @(Get-ChildItem -LiteralPath $logs -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First $Count)
    if (-not $files.Count) { Write-Host '       logs: directory is empty'; return }
    foreach ($file in $files) {
        Write-Host "       log: $($file.Name) ($($file.Length) bytes, $($file.LastWriteTime))"
    }
    $newestError = $files | Where-Object { $_.Name -like '*.stderr.log' } | Select-Object -First 1
    if ($newestError) {
        Write-Host '       --- stderr tail ---'
        Get-Content -LiteralPath $newestError.FullName -Tail 20 -ErrorAction SilentlyContinue |
            ForEach-Object { Write-Host "       | $_" }
    }
}

function Test-HostDoctor {
    $deployment = Find-RigDeployment -Root $Root
    if (-not $deployment) {
        Fail 'deployment' 'no rig-gateway deployment found; run Setup-Host.cmd first'
        return
    }
    Write-Host '=== rig-gateway host doctor ==='
    Write-Host "root      : $($deployment.Root)"
    Write-Host "version   : $($deployment.Version)"
    Write-Host "endpoint  : http://$($deployment.BindIp):$($deployment.Port)/mcp"
    Write-Host "tier      : $($deployment.Tier)"
    Write-Host "autostart : $($deployment.Mode)"
    Write-Host "sandbox   : $($deployment.SandboxRoot)"

    $task = if ($deployment.TaskName) {
        Get-ScheduledTask -TaskName $deployment.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
    } else { $null }
    if ($task) {
        $info = Get-ScheduledTaskInfo -TaskName $deployment.TaskName -TaskPath '\' -ErrorAction SilentlyContinue
        Pass 'task' "$($deployment.TaskName) state=$($task.State) last=$($info.LastTaskResult)"
    } else {
        Fail 'task' 'no scheduled task found'
    }

    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $deployment.Port -ErrorAction SilentlyContinue)
    $listening = $listeners | Where-Object {
        $_.LocalAddress -eq $deployment.BindIp -or $_.LocalAddress -eq '0.0.0.0' -or $_.LocalAddress -eq '::'
    }
    if ($listening) {
        Pass 'listener' "$($deployment.BindIp):$($deployment.Port) is listening"
    } else {
        Fail 'listener' "$($deployment.BindIp):$($deployment.Port) is not listening"
    }

    $fw = Test-RigFirewallStatus $deployment.BindIp $deployment.Port
    if ($fw.Covered) {
        Pass 'firewall' $fw.Detail
    } else {
        Warn 'firewall' "$($fw.Detail); run Setup-Host.cmd -Action Firewall as Administrator if remote clients time out"
    }

    $healthUrl = 'http://{0}:{1}/healthz' -f $deployment.BindIp, $deployment.Port
    $health = Get-RigHttpJson $healthUrl
    if ($health) {
        $identity = Get-RigField $health 'identity'
        $mode = Get-RigField $health 'mode'
        $desktop = Get-RigField $health 'desktop'
        Pass 'healthz' ("HTTP answered; interactive={0}, autostart={1}, session={2}" -f `
            (Get-RigField $identity 'interactive' 'unknown'),
            (Get-RigField $mode 'autostart' 'unknown'),
            (Get-RigField $identity 'session_id' 'unknown'))
        if ((Get-RigField $identity 'interactive' $false) -eq $false -and $deployment.Tier -ge 2) {
            Write-Host '       note: this session has no interactive desktop; screenshot/input tools will refuse.'
        }
        if ($desktop) {
            Write-Host "       printer: $(Get-RigField $desktop 'default_printer' 'none')"
        }
    } else {
        Warn 'healthz' "no JSON from $healthUrl (MCP verification below is authoritative)"
    }

    $python = Get-RigPython $deployment.Root
    $verifier = Join-Path $deployment.Root $verifierRelative
    if (-not (Test-Path -LiteralPath $verifier -PathType Leaf)) {
        $verifier = Join-Path $sourceRoot $verifierRelative
    }
    if ($python -and (Test-Path -LiteralPath $verifier -PathType Leaf)) {
        & $python $verifier --host $deployment.BindIp --port $deployment.Port --auth none `
            --tier $deployment.Tier --expect-hostname $env:COMPUTERNAME --timeout 8 --connect-attempts 2
        if ($LASTEXITCODE -eq 0) {
            Pass 'mcp' 'MCP handshake, tool inventory and hostname verified'
        } else {
            Fail 'mcp' 'MCP verification failed; see the output above'
        }
    } else {
        Fail 'mcp' 'runnable Python 3.10+ or verify_endpoint.py is missing from the deployment'
    }

    Show-NewestLogs $deployment.Root
}

function Test-JsonClientEntry([string]$StepName, [string]$FilePath, [string]$RootKey, [string]$UrlField, [string]$ExpectedUrl) {
    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) { return }
    $cfg = Read-RigJson $FilePath
    if (-not $cfg) {
        Fail $StepName "cannot parse $FilePath"
        return
    }
    $servers = Get-RigField $cfg $RootKey
    $entry = Get-RigField $servers 'rig-gateway'
    if (-not $entry) { return }
    $actualUrl = [string](Get-RigField $entry $UrlField '')
    if ($actualUrl -eq $ExpectedUrl) {
        Pass $StepName "rig-gateway points at $actualUrl"
    } else {
        Fail $StepName "rig-gateway points at '$actualUrl' in $FilePath, expected '$ExpectedUrl'"
    }
}

function Test-ClientDoctor {
    $recordArg = if ($ConnectCode) { $ConnectCode } elseif ($Record) { $Record } else { Get-RigClipboardConnectionCode }
    if (-not $recordArg) {
        Fail 'record' 'pass -Record <path>, -ConnectCode <rig1:...>, or copy a rig1: code to clipboard'
        return
    }
    $python = Get-RigPython -IgnoreVenv
    if (-not $python) {
        Fail 'python' 'runnable Python 3.10+ is required for client-side verification'
        return
    }
    $helper = Join-Path $sourceRoot $helperRelative
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        Fail 'helper' "setup_connection.py is missing: $helper"
        return
    }

    Write-Host '=== rig-gateway client doctor ==='
    $recordJson = $null
    try {
        $recordText = (& $python $helper $recordArg Show | Out-String).Trim()
        if ($recordText) { $recordJson = $recordText | ConvertFrom-Json }
    } catch {
        $recordJson = $null
    }
    if ($recordJson) {
        $expectedUrl = 'http://{0}:{1}/mcp' -f (Get-RigField $recordJson 'host'), (Get-RigField $recordJson 'port')
        Write-Host "endpoint  : $expectedUrl"
        Write-Host "hostname  : $(Get-RigField $recordJson 'hostname')"
        Write-Host "tier      : $(Get-RigField $recordJson 'tier')"
    } else {
        Fail 'record' 'the record or connection code could not be decoded'
    }

    & $python $helper $recordArg Verify
    if ($LASTEXITCODE -eq 0) {
        Pass 'endpoint' 'TCP, HTTP, MCP inventory and hostname verified'
    } else {
        Fail 'endpoint' 'endpoint verification failed; see the output above'
    }

    if ($recordJson) {
        $expectedUrl = 'http://{0}:{1}/mcp' -f (Get-RigField $recordJson 'host'), (Get-RigField $recordJson 'port')
        $codex = Get-Command codex -ErrorAction SilentlyContinue
        if ($codex) {
            try {
                $entry = (& codex mcp get rig-gateway --json | Out-String) | ConvertFrom-Json
                $url = [string]$entry.transport.url
                if ($url -eq $expectedUrl) {
                    Pass 'codex-entry' "rig-gateway points at $url"
                } else {
                    Fail 'codex-entry' "rig-gateway points at '$url', expected '$expectedUrl'"
                }
            } catch {
                Fail 'codex-entry' "cannot read the rig-gateway Codex entry: $($_.Exception.Message)"
            }
        }
        $claude = Get-Command claude -ErrorAction SilentlyContinue
        if ($claude) {
            try {
                $text = (& claude mcp get rig-gateway | Out-String)
                $urlMatch = [regex]::Match($text, '(?m)^\s*URL:\s*(\S+)\s*$')
                $connected = [regex]::IsMatch($text, '(?im)^\s*Status:.*\bConnected\b')
                if ($urlMatch.Success -and $urlMatch.Groups[1].Value -eq $expectedUrl -and $connected) {
                    Pass 'claude-entry' "rig-gateway is Connected at $expectedUrl"
                } else {
                    Fail 'claude-entry' 'Claude Code entry is missing, has a different URL, or is not Connected'
                }
            } catch {
                Fail 'claude-entry' "cannot read the rig-gateway Claude Code entry: $($_.Exception.Message)"
            }
        }
        if ($env:USERPROFILE) {
            Test-JsonClientEntry 'cursor-entry' (Join-Path $env:USERPROFILE '.cursor\mcp.json') 'mcpServers' 'url' $expectedUrl
            Test-JsonClientEntry 'gemini-entry' (Join-Path $env:USERPROFILE '.gemini\settings.json') 'mcpServers' 'httpUrl' $expectedUrl
        }
        if ($env:APPDATA) {
            Test-JsonClientEntry 'vscode-entry' (Join-Path $env:APPDATA 'Code\User\mcp.json') 'servers' 'url' $expectedUrl
        }
    }
}

if ($Role -eq 'Host') { Test-HostDoctor } else { Test-ClientDoctor }

Write-Host ''
if ($failures -eq 0) {
    Write-Host 'RESULT: OK'
    exit 0
}
Write-Host "RESULT: $failures check(s) failed"
exit 1
