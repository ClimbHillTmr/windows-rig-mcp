# Windows Rig MCP

[Chinese (README.md)](README.md) · **English**

Windows Rig MCP is a self-hosted MCP server that connects **Codex**, **Claude Code**, **Cursor**, **Gemini CLI**, and **VS Code** to Windows test rigs over a private network. By default (**Tier 1**, read-only), the AI client can inspect host status, list processes, browse directories, and read files. An operator can explicitly opt into screenshots and sandbox-confined file writes (**Tier 2**) or two-key gated command/input tools (**Tier 3**) on the host.

The **host PC** runs the gateway. The **client PC** runs the AI application. Over Tailscale or a private LAN/VPN, each Windows PC has a one-click root launcher. The installed command and MCP entry are both named `rig-gateway`. [Full documentation index](docs/README.en.md)

## One-click setup on a new Windows PC

Download and extract the [Windows release ZIP](https://github.com/ClimbHillTmr/windows-rig-mcp/releases/latest/download/rig-gateway-windows.zip) on both Windows PCs, or check out the same Git revision. Keep the host folder in its permanent location. First-time online setup uses WinGet for missing prerequisites, refreshes `PATH` ahead of Microsoft Store execution aliases, and automatically rebuilds any stale or cross-machine `.venv`. For air-gapped rigs without internet, build an offline bundle on an online PC first with `Setup-Host.cmd -Action Bundle`.

| Order | Computer | Run | Successful result |
|---|---|---|---|
| 1 | Host PC | [Setup-Host.cmd](Setup-Host.cmd) | Verifies the MCP endpoint, writes `rig-connection.json`, and prints + copies a `rig1:` connection code to the clipboard |
| 2 | Client PC | [Setup-Client.cmd](Setup-Client.cmd) | Auto-detects a clipboard `rig1:` code (or accepts paste / file selection) and configures Codex, Claude Code, Cursor, Gemini CLI, or VS Code |
| 3 | Host PC | [Open-Panel.cmd](Open-Panel.cmd) | Opens the GUI control panel to copy the URL or `rig1:` code, check listener state, and toggle Tailscale or autostart |
| 4 | Either PC | [Doctor.cmd](Doctor.cmd) | Checks task, listener, Windows Firewall, `/healthz`, MCP inventory, and logs in order, then reports one verdict |

### Quick deployment scenarios (Host PC)

Run from the extracted root directory on the target Windows PC:

| Scenario | Command on Host PC | Notes |
|---|---|---|
| **Standard new PC (Tailscale, Read-Only)** | Double-click `Setup-Host.cmd` | Installs Python/Tailscale if missing, registers hidden Logon task on port `8099`, copies `rig1:` code |
| **Custom install path + Tier 2 sandbox** | `.\Setup-Host.cmd -Root "C:\RigGateway" -Port 8100 -Tier 2 -SandboxRoot "C:\RigSandbox"` | Separates app binaries (`C:\RigGateway`) from writable sandbox (`C:\RigSandbox`) |
| **Trusted LAN / VPN (no Tailscale)** | `.\Setup-Host.cmd -NoTailscale` (or add `-BindIp 192.168.1.50`) | Auto-selects private LAN IPv4; client setup also skips Tailscale automatically |
| **Same-PC local trial** | `.\Setup-Host.cmd -NoTailscale -BindIp 127.0.0.1` | Loopback-only background service; needs no VPN or firewall rule |
| **Air-gapped / offline new PC** | 1. Online PC: `.\Setup-Host.cmd -Action Bundle`<br>2. Offline PC: `.\Setup-Host.cmd -Offline -NoTailscale -BindIp <private-ip>` | Bundles `wheelhouse\*.whl` + `manifest.sha256`; offline PC only needs preinstalled Python 3.10+ |
| **Allow Windows Firewall (Admin)** | `.\Setup-Host.cmd -Action Firewall` | Run once in an elevated terminal if a non-admin install is blocked by Windows Firewall; restricts inbound TCP strictly to `100.64.0.0/10` + RFC1918 private subnets |

### Host details & safety boundaries

- **Hidden interactive Logon task**: By default (`-Mode Logon`), `Setup-Host.cmd` registers a single `rig-gateway` task running hidden (`-WindowStyle Hidden`) under the logged-on user's interactive session. No fragile console window pops up at login, while `WinSta0` desktop visibility (`interactive: true`) remains intact for screenshots and per-user printers.
- **Boot-time service mode (`-Mode Startup`)**: Registers an elevated `SYSTEM` boot trigger. Works before anyone logs in, but runs in **Session 0** with no interactive desktop (`capture_screen`, `type_text`, and `press_keys` refuse cleanly with `SESSION_NOT_INTERACTIVE`).
- **Tier and sandbox gates**: A new Tier 2/3 installation requires an explicit absolute `-SandboxRoot`; upgrading an existing Tier 2/3 deployment reuses the sandbox recorded in `deployment.json`. The installer never falls back to the deployment directory. Tier 3 also requires `-AllowTier3` as the second key for command execution and keyboard input. On the industrial rig `DESKTOP-AE2K3NN`, the approved sandbox is `C:\Users\admin\Desktop\TestSim`; that is a site policy for that machine, not a general default.

### Client connection (`Setup-Client.cmd`)

Double-click `Setup-Client.cmd` on the client PC (or pass `-ConnectCode "rig1:..."` / `-Record path\to\rig-connection.json` / `-Client <Name>`):

1. **Zero-friction input**: If a `rig1:` code is already on the Windows clipboard or `rig-connection.json` sits next to `Setup-Client.cmd`, press **Enter** to use it; otherwise paste the `rig1:` code (surrounding quotes/spaces are stripped automatically) or type `B` to browse for a JSON file.
2. **Pre-registration verification**: Before touching any client config, setup performs a live MCP handshake against the target rig and verifies its **Windows hostname**, **exact tier tool inventory** (`6` / `13` / `16` tools), and **sandbox policy**.
3. **Supported MCP clients**:
   - `1` **Codex** (`Codex`): Installs CLI via WinGet if missing, writes user config, and verifies tool discovery in a fresh Codex connection.
   - `2` **Claude Code** (`Claude`): Installs CLI via WinGet if missing, registers/updates user HTTP entry, and verifies `Connected` status.
   - `3` **Cursor** (`Cursor`): Atomically merges `mcpServers.rig-gateway` into `~/.cursor/mcp.json` and verifies read-back.
   - `4` **Gemini CLI** (`Gemini`): Atomically merges `mcpServers.rig-gateway` (`httpUrl`) into `~/.gemini/settings.json` and verifies read-back.
   - `5` **VS Code** (`VSCode`): Atomically merges `servers.rig-gateway` into `%APPDATA%\Code\User\mcp.json` and verifies read-back.
   - `6` **Generic** (`Generic`): Prints ready-to-paste `mcpServers` JSON for other MCP clients.

### Additional devices and accounts

- **Another device you own** can sign in to the same tailnet and run `Setup-Client.cmd`.
- **A teammate** can accept an invitation under Tailscale **Users** using their own account. Grant access to the gateway port.
- **An external collaborator** can accept a single-machine share under **Machines -> Share**. Check both tailnets' access policies. Authorized clients can reuse the same host code or record. [Inviting vs. sharing](https://tailscale.com/docs/reference/inviting-vs-sharing)

## macOS setup & Gemini mobile connector (Tailscale Funnel + OAuth)

Alongside the four Windows `.cmd` launchers (which remain unchanged), the repository root ships four parallel **macOS `.command` launchers**: [setup-host.command](setup-host.command) (`Install` / `Upgrade` / `Status` / `Export` / `Funnel` / `Doctor` / `Uninstall`), [setup-client.command](setup-client.command) (decodes `rig1:` pairing codes and configures Codex, Claude Code, Cursor, Gemini CLI, or VS Code), [open-panel.command](open-panel.command), and [doctor.command](doctor.command). Background persistence uses a user `launchd` LaunchAgent (`~/Library/LaunchAgents/com.rig-gateway.agent.plist`) bound to `127.0.0.1:8099` by default without modifying firewall rules.

To connect a Mac safely to **Gemini Custom Connectors** on web and mobile, enable the fail-closed `--profile mobile-safe` mode (enforces OAuth 2.1 PKCE `S256` / Bearer authentication returning `HTTP 401` when unauthenticated; disables arbitrary shell, `eval`, and file writes; registers only `host_status`, `system_info`, allowlist-confined `read_file`, preset-repo `run_checks` (`pytest` / `ruff`), and SHA-256-verified `run_approved_script`; and logs every call to a `0600` local `audit.jsonl`):

```bash
# 1. Install mobile-safe LaunchAgent on 127.0.0.1:8099 (writes 0600 mobile-safe.json secrets)
./setup-host.command Install --profile mobile-safe --port 8099 \
  --read-root "$HOME/GitHub/windows-rig-mcp/docs" \
  --approve-repo "windows-rig-mcp=$HOME/GitHub/windows-rig-mcp"

# 2. Enable path-scoped Tailscale Funnel (/mcp only; never exposes '/' or SSH)
./setup-host.command Funnel --with-oauth-discovery

# 3. Inspect endpoint + credentials, then link at https://gemini.google.com/customize/connectors
./setup-host.command Export
./doctor.command
```

See the full step-by-step guide in [macOS Deployment & Gemini Mobile Connector](docs/macos-gemini-connector.en.md).

## Host control panel

Double-click [Open-Panel.cmd](Open-Panel.cmd) at the root (or `deploy\operator-panel\Open-Panel.cmd`). The panel displays the MCP URL, **Copy URL** and **Copy `rig1:` Code** buttons, version, and listener state above Tailscale and autostart controls. [Host controls and permissions](docs/operations.en.md#windows-operator-panel)

![Windows host control panel](docs/operator-panel.png)

## Give the setup to an AI

Copy this sentence into an AI that can operate both machines:

```text
Read https://github.com/ClimbHillTmr/windows-rig-mcp/blob/main/docs/ai-setup.en.md and execute the first-time setup prompt to install the host, configure the client and report the read-only verification results.
```

For an existing connection, use the [read-only acceptance prompt](docs/ai-connect.en.md) to check the tools, hostname, and sandbox.

## Manual foreground first connection

**A same-machine trial also works in a foreground terminal without scheduled tasks.** From the source root on Windows with Python 3.10+:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\rig-gateway.exe --transport streamable-http --host 127.0.0.1 --port 8099
```

Keep the window open and use `http://127.0.0.1:8099/mcp` in the local client. For stdio, configure the absolute executable path with `--transport stdio`. [Manual connection and verification](docs/operations.en.md#remote-access)

## Permissions and troubleshooting

| Situation | What to check |
|---|---|
| Host works locally, remote client times out | Run `Doctor.cmd` on the host to check `[ ok ] / [warn] firewall` (run `Setup-Host.cmd -Action Firewall` as Administrator to allow private/Tailscale TCP), Tailscale sign-in, sharing, and port ACLs. [Troubleshooting by symptom](docs/operations.en.md#troubleshooting) |
| The gateway changed port | Run `Setup-Host.cmd -Action Export` on the host to copy a fresh `rig1:` code, then rerun `Setup-Client.cmd` on the client to verify and update the client entry. [Codex port repair](docs/reliability.en.md#repair-a-changed-codex-port) |
| Need screenshots, file writes, or input | Tier 1 offers 6 read-only tools, Tier 2 offers 13, and Tier 3 offers 16. Command execution and input also require explicit host authorization (`-AllowTier3` / `RIG_ALLOW_TIER3=1`). Gateway HTTP has no built-in auth; restrict access using private network policy. [Permissions and sandbox](docs/operations.en.md#permissions) |
| Service answers HTTP, yet screenshots or printers fail | Inspect `host_status` fields `identity.session_id`, `identity.interactive`, and `mode.scope`. A `-Mode Startup` boot task runs as SYSTEM in Session 0 with no visible desktop or per-user printer. `health` and `/healthz` report the same facts. |

`host_status` returns four blocks: `identity` (user, session, desktop visibility, integrity), `mode` (manual / boot / logon), `runtime` (PID, process creation time, bind endpoint, manifest), and `health` (interactive desktop, Spooler, default printer). At startup the gateway atomically writes `runtime.json` (`pid` + `process_create_time` with a Win32 `GetProcessTimes` stdlib fallback to prevent PID-reuse false positives); management scripts identify processes strictly by manifest and listening port, never by fragile command-line string matching.

## Ports, upgrades and management actions

An existing deployment preserves its port from `deployment.json` and the scheduled task; a fresh installation defaults to `8099`. When migrating `-Port`, the installer stops any manifest-recorded listener on the old port before starting the new task. `startup-logs\` automatically rotates to keep the newest 40 log files.

- **Upgrade**: Extract the new release anywhere and run its `Setup-Host.cmd` (or `Setup-Host.cmd -Action Upgrade`). It locates the existing deployment, backs up source files and task XML under `backups\<timestamp>`, self-heals `.venv` if needed, installs updates, restarts, and verifies MCP — rolling back automatically on any failure.
- **Management actions (`Setup-Host.cmd -Action <Name>`)**:
  - `Status`: prints root, version, endpoint, tier, autostart mode, sandbox, task state, listener, firewall status, and `/healthz`.
  - `Export`: re-verifies the live endpoint and exports `rig-connection.json` + clipboard `rig1:` code.
  - `Firewall`: creates/updates the private + Tailscale inbound TCP firewall rule (requires Administrator).
  - `Bundle`: downloads offline wheels (`setuptools`, `wheel`, `rig-gateway[all]`) into `wheelhouse\` and generates `manifest.sha256`.
  - `Doctor`: runs the layered host diagnostics (same as `Doctor.cmd`).
  - `Uninstall`: stops the gateway and removes only this installer's scheduled task and firewall rule; add `-RemoveFiles` to remove deployment binaries while keeping `sandbox` and `rig-connection.json`.

Download a specific release ZIP and `SHA256SUMS.txt` from [Releases](https://github.com/ClimbHillTmr/windows-rig-mcp/releases) and compare `(Get-FileHash .\rig-gateway-windows.zip -Algorithm SHA256).Hash` before extracting.

## Development and license

Run `python -m pytest tests -q` from the repository root. Exercise the Windows panel with `powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1`. Generate the release manifest with `python deploy/New-PackageManifest.py .`; CI runs verification on `main` pushes, pull requests, and release tags.

The server uses the Python MCP SDK. Its tools draw on `dddabtc/winremote-mcp`, which credits `CursorTouch/Windows-MCP`. The operating skill and verifier grew out of `ClimbHillTmr/remote-win-mcp`. The verifier supports legacy tool names with `--profile vendor`. [MIT license](LICENSE)
