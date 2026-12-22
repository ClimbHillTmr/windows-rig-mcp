# Windows Rig MCP

[Chinese (README.md)](README.md) · **English**

Windows Rig MCP is a self-hosted MCP server that connects Codex, Claude Code, Cursor, Gemini CLI and VS Code to Windows test rigs over a private network. By default (Tier 1), the AI client can inspect host status, list processes, browse directories and read files. An operator can explicitly enable screenshots and sandbox-confined file writes on the host.

The **host PC** runs the gateway. The **client PC** runs the AI application. Over Tailscale or a private LAN/VPN, each Windows PC has a one-click root launcher. The installed command and MCP entry are both named `rig-gateway`. [Full documentation index](docs/README.en.md)

## One-click setup on a new Windows PC

Download and extract the [Windows release ZIP](https://github.com/ClimbHillTmr/windows-rig-mcp/releases/latest/download/rig-gateway-windows.zip) on both Windows PCs, or check out the same Git revision. Keep the host folder in its permanent location. First-time online setup uses WinGet for missing prerequisites, refreshes `PATH` ahead of Microsoft Store execution aliases, and automatically rebuilds any stale or cross-machine `.venv`. For air-gapped rigs, run `Setup-Host.cmd -Action Bundle` on an online PC first to bundle offline wheels.

| Order | Computer | Run | Successful result |
|---|---|---|---|
| 1 | Host PC | [Setup-Host.cmd](Setup-Host.cmd) | Verifies the MCP endpoint, writes `rig-connection.json`, and prints + copies a `rig1:` connection code to the clipboard |
| 2 | Client PC | [Setup-Client.cmd](Setup-Client.cmd) | Auto-detects a clipboard `rig1:` code (or accepts paste / file selection) and configures Codex, Claude Code, Cursor, Gemini CLI or VS Code |
| 3 | Host PC | [Open-Panel.cmd](Open-Panel.cmd) | Opens the GUI control panel to copy the URL or `rig1:` code, check listener state, and toggle Tailscale or autostart |
| 4 | Either PC | [Doctor.cmd](Doctor.cmd) | Checks task, listener, Windows Firewall, `/healthz`, MCP inventory and logs in order, then reports one verdict |

**On the host**, `Setup-Host.cmd` prepares Tailscale and a verified Python 3.10+ interpreter, creates or self-heals `.venv`, installs the gateway, registers the single hidden background `rig-gateway` login task (preventing fragile pop-up console windows while preserving interactive `WinSta0` desktop visibility) and starts a **Tier 1 read-only** instance. When run as Administrator, setup automatically configures a scoped Windows Firewall inbound rule restricted to private and Tailscale IPv4 ranges (`100.64.0.0/10` + RFC1918); after a standard-user install, run `Setup-Host.cmd -Action Firewall` once as Administrator if Windows Firewall blocks remote clients. When an installation already exists, `Setup-Host.cmd` performs a backed-up upgrade with automatic rollback and migrates legacy `rig-gateway-user` / `rig-gateway-logon` tasks. The default port is `8099`. To choose an install directory, port, tier or startup mode explicitly:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy/Setup-Windows.ps1 -Role Host -Port 8100 -Tier 2 -SandboxRoot '<approved-directory>'
```

- **Tier and sandbox safety**: A new Tier 2/3 installation requires an explicit absolute `-SandboxRoot`; upgrading an existing Tier 2/3 deployment reuses the sandbox recorded in `deployment.json`. The installer never falls back to the deployment directory. Tier 3 also requires `-AllowTier3` as the second key for command execution and keyboard input. On the industrial rig `DESKTOP-AE2K3NN`, the approved sandbox is `C:\Users\admin\Desktop\TestSim`; that is a site policy for that machine, not a general default.
- **LAN / VPN / same-PC without Tailscale**: Pass `-NoTailscale` to auto-bind a private LAN IPv4 address (or pass `-BindIp <private-ipv4>`; use `-NoTailscale -BindIp 127.0.0.1` for a same-PC trial).
- **Air-gapped / offline new Windows PC**: On an internet-connected Windows PC with matching Python 3.10+, run `Setup-Host.cmd -Action Bundle` to populate `wheelhouse\` and `manifest.sha256`. Copy the folder to the offline Windows PC (with Python 3.10+ installed) and run `Setup-Host.cmd -Offline -NoTailscale -BindIp <private-ipv4>`.

**On the client**, double-click `Setup-Client.cmd`. If a `rig1:` code is already on the clipboard or `rig-connection.json` sits next to the launcher, press Enter to accept it; otherwise paste the `rig1:` code directly or enter `B` to browse for `rig-connection.json`. LAN and loopback targets automatically skip Tailscale installation. Before writing any client configuration, setup verifies the live MCP handshake, Windows hostname, exact tool inventory and sandbox policy, then registers **Codex**, **Claude Code**, **Cursor** (`~/.cursor/mcp.json`), **Gemini CLI** (`~/.gemini/settings.json`), **VS Code** (`Code/User/mcp.json`), or prints generic configuration JSON. Share the record or code privately because it identifies the deployment and its private address.

### Additional devices and accounts

- **Another device you own** can sign in to the same tailnet and run `Setup-Client.cmd`.
- **A teammate** can accept an invitation under Tailscale **Users** using their own account. Grant access to the gateway port.
- **An external collaborator** can accept a single-machine share under **Machines -> Share**. Check both tailnets' access policies. Authorized clients can reuse the same host code or record. [Inviting vs. sharing](https://tailscale.com/docs/reference/inviting-vs-sharing)

## Host control panel

Double-click [Open-Panel.cmd](Open-Panel.cmd) at the root (or `deploy\operator-panel\Open-Panel.cmd`). The panel displays the MCP URL, **Copy URL** and **Copy `rig1:` Code** buttons, version and listener state above Tailscale and autostart controls. [Host controls and permissions](docs/operations.en.md#windows-operator-panel)

![Windows host control panel](docs/operator-panel.png)

## Give the setup to an AI

Copy this sentence into an AI that can operate both machines:

```text
Read https://github.com/ClimbHillTmr/windows-rig-mcp/blob/main/docs/ai-setup.en.md and execute the first-time setup prompt to install the host, configure the client and report the read-only verification results.
```

For an existing connection, use the [read-only acceptance prompt](docs/ai-connect.en.md) to check the tools, hostname and sandbox.

## Manual foreground first connection

**A same-machine trial works without Tailscale.** From the source root on Windows with Python 3.10+:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\rig-gateway.exe --transport streamable-http --host 127.0.0.1 --port 8099
```

Keep the window open and use `http://127.0.0.1:8099/mcp` in the local client. For stdio, configure the absolute executable path with `--transport stdio`. [Manual connection and verification](docs/operations.en.md#remote-access)

## Permissions and troubleshooting

| Situation | What to check |
|---|---|
| Local access succeeds but the remote client times out | Run `Doctor.cmd` to inspect Windows Firewall (`Setup-Host.cmd -Action Firewall` as Administrator allows private/Tailscale TCP), Tailscale sign-in, sharing and port policy. [Troubleshooting by symptom](docs/operations.en.md#troubleshooting) |
| The gateway changed port | Run `Setup-Host.cmd -Action Export` on the host and rerun `Setup-Client.cmd` on the client to verify and update the client entry. [Codex port repair](docs/reliability.en.md#repair-a-changed-codex-port) |
| The operator needs screenshots, file writes or input | Tier 1 offers 6 read-only tools, Tier 2 offers 13 and Tier 3 offers 16. Command execution and input also require explicit host authorization. Gateway HTTP has no built-in authentication; limit access using private network policy. [Permissions and sandbox](docs/operations.en.md) |
| Service answers HTTP, yet screenshots or printers fail | Inspect `host_status` fields `identity.session_id`, `identity.interactive` and `mode.scope`. A `-Mode Startup` boot task runs as SYSTEM in session 0 with no interactive desktop or per-user printer. `health` and `/healthz` return the same facts. |

## Ports, upgrades and management actions

An existing deployment preserves its port from `deployment.json` and the scheduled task; a fresh installation defaults to `8099`. When changing `-Port`, the installer stops any manifest-recorded listener on the old port before starting the new task. `startup-logs\` automatically retains the newest 40 log files.

- **Upgrade**: Extract the new version anywhere and run its `Setup-Host.cmd` (or `-Action Upgrade`). It locates the existing deployment, backs up source and task XML, self-heals `.venv` if needed, installs updates, restarts and verifies MCP, rolling back automatically on any failure (`backups\<timestamp>`).
- **Inspect, export, bundle and remove**:
  - `Setup-Host.cmd -Action Status`: reports version, endpoint, tier, task, listener, firewall and `/healthz`.
  - `Setup-Host.cmd -Action Export`: re-verifies the live endpoint and exports `rig-connection.json` + clipboard `rig1:` code.
  - `Setup-Host.cmd -Action Firewall`: configures the private/Tailscale inbound firewall rule (requires Administrator).
  - `Setup-Host.cmd -Action Bundle`: downloads offline wheels into `wheelhouse\` and generates `manifest.sha256`.
  - `Setup-Host.cmd -Action Doctor`: equivalent to `Doctor.cmd`.
  - `Setup-Host.cmd -Action Uninstall`: removes only the project's scheduled task and firewall rule; `-RemoveFiles` also deletes deployment files while keeping `sandbox` and the connection record.

Download a specific release ZIP and `SHA256SUMS.txt` from [Releases](https://github.com/ClimbHillTmr/windows-rig-mcp/releases) and compare `(Get-FileHash .\rig-gateway-windows.zip -Algorithm SHA256).Hash` before extracting.

## Development and license

Run `python -m pytest tests -q` from the repository root. Exercise the Windows panel with `powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1`. Generate the release manifest with `python deploy/New-PackageManifest.py .`; CI runs verification on `main` pushes, pull requests and release tags.

The server uses the Python MCP SDK. Its tools draw on `dddabtc/winremote-mcp`, which credits `CursorTouch/Windows-MCP`. The operating skill and verifier grew out of `ClimbHillTmr/remote-win-mcp`. The verifier supports legacy tool names with `--profile vendor`. [MIT license](LICENSE)
