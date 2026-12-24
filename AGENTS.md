# rig-gateway — Agent & Remote Rig Safety Guidelines

Self-hosted MCP server (`rig_gateway/`), Windows one-click installers (`Setup-Host.cmd`, `Setup-Client.cmd`, `Open-Panel.cmd`, `Doctor.cmd`), and operating skill (`skills/rig-remote-ops/`) for secure, sandbox-confined remote Windows rig operations over a private tailnet or LAN/VPN.

## 1. Architecture & Tiered Security Model
- **Tier 1 (Default — Read-Only, 6 tools)**: `host_status`, `system_info`, `list_processes`, `list_directory`, `read_file`, `health` (plus HTTP `/healthz`).
- **Tier 2 (`--enable-tier2`, 13 tools)**: Screenshot capture and file mutations strictly confined within `RIG_SANDBOX_ROOT` (component-resolved path validation, rejecting symlink/junction/reparse escapes; `write_file` overwrite requires both `overwrite=True` and `RIG_ALLOW_OVERWRITE=1`).
- **Tier 3 (`--enable-tier3` + `RIG_ALLOW_TIER3=1`, 16 tools)**: Two-key gated command execution (`run_command`, temp-file backed to prevent Windows `cmd.exe` inherited-pipe EOF hangs) and keyboard input (`type_text`, `press_keys`); never enabled by default.
- **Companion Skill**: `skills/rig-remote-ops/SKILL.md` defines the deployment sequence, verification ladder, `rig1:` connection handoff, and operational safety discipline.

## 2. Track 5 Redlines (Rule 40 & Rule 41)
- **Rule 40 (Remote Rig Write Confinement)**: On the industrial target rig (`340856667` / `DESKTOP-AE2K3NN`), `RIG_SANDBOX_ROOT` and all remote writes **MUST** be confined to `C:\Users\admin\Desktop\TestSim` (never Desktop root). This site policy constrains the MCP sandbox and remote writes, not the gateway installation directory (`-Root`). Install the gateway in an owner-approved application directory and pass `-SandboxRoot` explicitly.
- **Rule 41 (Channel Mutual Exclusivity)**: When used alongside `awesun-rig`, `file` and `desktop` sessions are mutually exclusive; always close one before opening the other.
- **Hardware Safety Interlock**: Never use Tier 3 commands to modify Delta EtherCAT servo parameters, actuate axes, or fire printheads without explicit human authorization (`INKJET_NO_HARDWARE=1`).

## 2.1 One-Click Windows Deployment, Autostart & Session Identity
- **Four Root Launchers**: `Setup-Host.cmd` (`Install`, `Upgrade`, `Status`, `Export`, `Bundle`, `Firewall`, `Doctor`, `Uninstall`), `Setup-Client.cmd` (`Codex`, `Claude`, `Cursor`, `Gemini`, `VSCode`, `Generic`), `Open-Panel.cmd` (WPF GUI control panel), and `Doctor.cmd` (layered Host/Client diagnostics).
- **Pure-ASCII Script Invariant**: Every shipped `.ps1` and `.cmd` file must remain 100% pure ASCII (enforced by `tests/test_windows_oneclick.py`) so Windows PowerShell 5.1 parses them identically across CP936/CP932/Western OEM codepages without BOM issues; localized UI strings live exclusively in UTF-8 `Panel.xaml`.
- **Self-Healing Python & Offline Bundles**: `DeploymentCommon.ps1` probes real Python 3.10+ execution (rejecting `Microsoft\WindowsApps` Store stubs and orphaned `py.exe` registry entries) and `Host-Deployment.ps1` automatically rebuilds broken/cross-machine `.venv` directories. Offline installs use `Setup-Host.cmd -Action Bundle` (`wheelhouse\*.whl` + `manifest.sha256`) and `Setup-Host.cmd -Offline`.
- **Scoped Firewall Posture**: Inbound firewall rules (`Set-RigFirewallRule` / `-Action Firewall`) restrict remote addresses strictly to private and Tailscale IPv4 subnets (`100.64.0.0/10`, RFC1918, `LocalSubnet`) — never `0.0.0.0/0` public internet.
- **One Autostart Task & Hidden Interactive Session**: `Host-Deployment.ps1` owns the single `\rig-gateway` scheduled task (migrating legacy `rig-gateway-user` / `rig-gateway-logon` tasks) and runs `Run-Task.ps1` with `-WindowStyle Hidden`. In `-Mode Logon` (`Interactive` logon token), this prevents fragile desktop console popups while preserving `WinSta0` `interactive=True`. `-Mode Startup` runs as `SYSTEM` in Session 0 (`interactive=False`), where `capture_screen`, `type_text`, and `press_keys` refuse cleanly with `SESSION_NOT_INTERACTIVE`.
- **Identify Processes by Runtime Manifest, Never Command-Line Matching**: `runtime.py` atomically records `pid` and `process_create_time` (with a Win32 `GetProcessTimes` stdlib fallback to detect Windows PID recycling). Management scripts match manifest PID + listening port so an operator script never kills itself.

## 2.2 macOS LaunchAgent & Mobile-Safe Public Connector Profile
- **Parallel macOS Launchers**: `setup-host.command`, `setup-client.command`, `open-panel.command`, and `doctor.command` (LF line endings, `+x`), backed by `deploy/macos/` and `~/Library/LaunchAgents/com.rig-gateway.agent.plist` (`127.0.0.1` default bind; `psutil` + `ps -p <pid> -o lstart=` anti-PID-reuse fallback).
- **`--profile mobile-safe` (`rig_gateway/mobile_safe.py`)**: Required whenever exposing `/mcp` via `tailscale funnel`. Enforces fail-closed `HTTP 401` OAuth 2.1 (Authorization Code + PKCE `S256` / stable Refresh Token / Client Credentials) or `>=32`-char Bearer authentication, `HTTP 421` Host header guard (`127.0.0.1` / `localhost` / `*.ts.net`), a strict 5-tool allowlist (`host_status`, `system_info`, allowlist-confined `read_file`, `shell=False` `run_checks` for `pytest`/`ruff`, and SHA-256-verified `run_approved_script`), and mandatory `0600` JSONL audit logging (`audit.jsonl`).

## 3. Verification
```powershell
python -m pytest tests -q
powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1
python deploy/New-PackageManifest.py .
powershell -NoProfile -ExecutionPolicy Bypass -File deploy/Deploy-OnRig.ps1 -Root . -VerifyOnly
```
