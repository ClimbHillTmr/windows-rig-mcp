# macOS Deployment & Gemini Mobile Connector (Tailscale Funnel + OAuth)

[English home](../README.en.md) · [简体中文](macos-gemini-connector.md) · [Operator guide](operations.en.md)

The same `rig-gateway` codebase supports both Windows industrial rigs and macOS hosts (such as Apple Silicon Macs) side by side: all four Windows `.cmd` launchers, Scheduled Tasks, scoped Windows Firewall rules, and Win32 `GetProcessTimes` checks remain untouched, while macOS adds four parallel `.command` launchers, a user `launchd` LaunchAgent (`~/Library/LaunchAgents/com.rig-gateway.agent.plist`), and the strict `--profile mobile-safe` security profile for public/mobile connectors.

## 1. Four root macOS launchers

Run from Terminal or double-click in Finder (executable permissions and LF line endings are tracked in Git):

| Launcher | Purpose | Common commands |
|---|---|---|
| `setup-host.command` | Install, upgrade, inspect status, export credentials/codes, manage Funnel, run Doctor, or uninstall | `./setup-host.command Install` / `Status` / `Export` / `Funnel` / `Doctor` / `Uninstall` |
| `setup-client.command` | Decode a `rig1:` pairing code (auto-detects `pbpaste` clipboard) and configure local MCP clients | `./setup-client.command` or `./setup-client.command --connect-code "rig1:..." --client Gemini` |
| `open-panel.command` | Open the native macOS operator panel (`osascript`) or emit JSON via `--inspect` | `./open-panel.command` or `./open-panel.command --inspect` |
| `doctor.command` | Layered check of `launchd`, TCP listener, network/Funnel scope, `/healthz`, live MCP handshake, and logs | `./doctor.command` (auto-switches to Client mode if no host is installed and a `rig1:` code is found) |

- **Python 3.10+ & self-healing `.venv`**: Probes `<root>/.venv/bin/python` → `$RIG_PYTHON` → `PATH` → Homebrew (`/opt/homebrew/bin`, `/usr/local/bin`) → Conda (`/opt/anaconda3/bin/python`) → official Python Framework, skipping macOS's legacy `/usr/bin/python3` (3.9) and rebuilding broken or moved `.venv` environments automatically.
- **Anti-PID-reuse runtime manifest**: Uses `psutil` process start time with a zero-dependency `LC_ALL=C TZ=UTC ps -p <pid> -o lstart=` stdlib fallback on macOS so lifecycle scripts stop only the manifest-recorded PID owning the configured port.
- **Loopback-first network binding**: Binds `127.0.0.1:8099` by default on macOS (no firewall rule mutations required). For private tailnet peer access, pass `--tailnet` (or `--bind-ip <tailscale-ip>`) to issue standard `rig1:` connection codes compatible with Windows and macOS clients.

## 2. `--profile mobile-safe` security boundaries (Fail-Closed)

Never expose an unauthenticated standard tier or Tier 2/3 tools over a public URL. Enabling `--profile mobile-safe` enforces three hard invariants:

1. **Mandatory authentication (401 Fail-Closed)**: Every `/mcp` request without a verified static Bearer token or an OAuth 2.1 access token returns `HTTP 401 Unauthorized` immediately and writes an audit record. Startup aborts if neither OAuth credentials nor a `>=32`-character Bearer secret is configured, or if disallowed `Host` headers arrive (`HTTP 421` DNS-rebinding guard with `*.ts.net` support).
2. **Strict 5-tool allowlist** (`--enable-tier2` and `--enable-tier3` are hard-refused; no arbitrary shell, no `eval`, no file writes/deletes, no directory listing, no process listing, and no desktop input/capture):
   - `host_status`: Reports runtime manifest, session state, and active `mobile-safe` allowlist boundaries.
   - `system_info`: Reports OS, CPU, memory, disk usage, and uptime.
   - `read_file`: **Restricted strictly to regular files inside `allowed_read_roots`**, verified component-wise while blocking relative paths, `../` traversal, sibling prefix collisions, and symlink escapes.
   - `run_checks`: **Runs only `pytest` or `ruff` inside pre-registered `approved_repos` aliases** (`shell=False`, `--` option terminator, rejecting any leading `-` CLI flag injection or out-of-repo target path).
   - `run_approved_script`: **Executes only pre-registered scripts in `approved_scripts` whose live on-disk SHA-256 matches the configured 64-hex digest** (`shell=False`, non-symlink regular file required, caller arguments refused unless explicitly listed in `allowed_args`).
3. **Mandatory local JSONL audit log**: Every tool call and auth denial is appended to `~/.local/state/rig-gateway/audit.jsonl` (`chmod 0600`) with `timestamp`, `event`, `tool`, secret-redacted `args_summary`, authenticated `subject`, and `exit_code`. If the audit file cannot be written, tool execution fails closed.

## 3. Connecting to Gemini Mobile via Tailscale Funnel + OAuth

### Step 1: Install the background LaunchAgent in `mobile-safe` mode

From the repository root on your Mac, specify the read-only directories and repository aliases you want reachable from your phone:

```bash
./setup-host.command Install \
  --profile mobile-safe \
  --port 8099 \
  --read-root "$HOME/GitHub/windows-rig-mcp/docs" \
  --approve-repo "windows-rig-mcp=$HOME/GitHub/windows-rig-mcp"
```

- The gateway listens locally on `127.0.0.1:8099` under `launchd` (`com.rig-gateway.agent`).
- Setup creates `mobile-safe.json` (`chmod 0600`, gitignored) containing generated `oauth.client_id`, `oauth.client_secret`, `oauth.approval_code`, and `bearer_token`.
- To register an approved script, compute `shasum -a 256 /abs/path/job.py`, add it under `approved_scripts` in `mobile-safe.json`, and run `./setup-host.command Upgrade`.

### Step 2: Enable path-scoped Tailscale Funnel (`/mcp` only)

Ensure your Mac is signed in to Tailscale with MagicDNS, HTTPS certificates, and Funnel enabled in your tailnet policy, then run:

```bash
# Proxies only /mcp (plus /.well-known OAuth discovery metadata); never exposes '/' or SSH
./setup-host.command Funnel --with-oauth-discovery
```

- `Funnel` refuses to enable public proxying unless the active local deployment uses `profile=mobile-safe` and binds `127.0.0.1`.
- Underlying proxy command: `tailscale funnel --bg --set-path /mcp http://127.0.0.1:8099/mcp`.
- Inspect status anytime with `./setup-host.command Funnel --funnel-status`, or turn public Funnel off with `./setup-host.command Funnel --funnel-off`.

### Step 3: Link in Gemini Web Connectors and use from the Gemini mobile app

Custom MCP connectors are added once in the Gemini web interface and then become available in the **Gemini mobile app** on the same Google account:

1. Print your endpoint and `0600` credential file location on the Mac:
   ```bash
   ./setup-host.command Export
   ```
   Open `mobile-safe.json` locally to copy `oauth.client_id`, `oauth.client_secret`, and `oauth.approval_code`.
2. In a desktop browser, open **[https://gemini.google.com/customize/connectors](https://gemini.google.com/customize/connectors)** and select **`+ Custom`**.
3. Enter your Funnel HTTPS `/mcp` endpoint (your node's Tailscale MagicDNS HTTPS hostname followed by `/mcp`) in **MCP server URL**.
4. Open **Additional settings** and paste **Client ID** and **Client Secret** from `mobile-safe.json` (Google's official OAuth redirect callback prefixes are allowlisted out of the box).
5. Click **Next**, enter your **Operator Approval Code** (`oauth.approval_code`) on the `Authorize rig-gateway` consent page, click **Approve Connection**, and confirm in Gemini. OAuth 2.1 enforces PKCE `S256` and returns stable non-rotating refresh tokens signed via HMAC-SHA256 so Mac reboots do not require re-linking.
6. Open a regular chat in the **Gemini mobile app**, type `@` to select your connector, and run read-only status checks, scoped file reads, or preset `pytest` / `ruff` checks.

### Step 4: Verify health and audit records

```bash
./doctor.command
tail -n 20 ~/.local/state/rig-gateway/audit.jsonl
```
