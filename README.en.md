# Windows Rig MCP

[简体中文](README.md) · **English**

Windows Rig MCP is a self-hosted MCP server that connects Codex and Claude Code to Windows test rigs over a private network. By default, the AI client can inspect host status, list processes, browse directories and read files. An operator can also enable screenshots and file writes within a designated sandbox.

The **host PC** runs the gateway. The **client PC** runs the AI application. For a Tailscale connection, each PC has its own setup launcher. The installed command and MCP entry are both named `rig-gateway`. [Full documentation index](docs/README.en.md)

> **Release status**: `main` now contains the unified one-click flow. The latest published release, `v0.1.0`, predates it; use a `main` checkout, or wait for the new `v0.2.0` release.

## One-click setup over Tailscale

Download and extract the [Windows release ZIP](https://github.com/ClimbHillTmr/windows-rig-mcp/releases/latest/download/rig-gateway-windows.zip) on both Windows PCs, or check out the same Git revision. Keep the host folder in its permanent location. First-time setup needs network access and uses WinGet for missing software. Complete any Windows installation prompts and sign in to Tailscale when asked.

| Order | Computer | Run | Successful result |
|---|---|---|---|
| 1 | Host PC | [Setup-Host.cmd](Setup-Host.cmd) | Shows the verified URL and tier and creates `rig-connection.json` plus a one-line `rig1:` connection code |
| 2 | Client PC | [Setup-Client.cmd](Setup-Client.cmd) | Paste the code or select the record, choose Codex, Claude Code or print-config, and confirm the connection |
| 3 | Either PC | [Doctor.cmd](Doctor.cmd) | Checks task, listener, `/healthz`, MCP inventory and logs, then reports one verdict |

**On the host**, setup prepares Tailscale and Python. For a new deployment, it creates a virtual environment, installs the gateway, registers the single `rig-gateway` login task and starts a **Tier 1 read-only** instance. When a deployment already exists, `Setup-Host.cmd` performs a backed-up upgrade with automatic rollback and migrates the old `rig-gateway-user` / `rig-gateway-logon` tasks. The default port is `8099`. To choose a port, tier or startup mode explicitly:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy/Setup-Windows.ps1 -Role Host -Port 8100 -Tier 2 -SandboxRoot '<approved-directory>'
```

A new Tier 2/3 installation requires an explicit `-SandboxRoot`; an upgrade of an existing Tier 2/3 deployment reuses the sandbox recorded in `deployment.json`. The installer never falls back to the deployment directory. The installation directory can live in an owner-approved application directory and need not be the sandbox. Tier 3 also needs `-AllowTier3`; that is the second key for command execution and keyboard input. `-Mode Startup` registers a SYSTEM boot task, needs an elevated shell and has no interactive desktop. `-NoTailscale -BindIp <private-ipv4>` supports a LAN or another VPN. On the industrial rig `DESKTOP-AE2K3NN`, the approved sandbox is `C:\Users\admin\Desktop\TestSim` (or `测试软件`); that is a site policy for that machine, not a general default.

**On the client**, the host’s `rig-connection.json` can be shared privately, or the `rig1:` line can be pasted directly. Setup prepares Tailscale, Python and the selected client CLI, then checks the Windows hostname, full tool inventory and sandbox before registration. Codex discovers tools through a fresh connection. Claude Code checks the effective URL and reports `Connected`. The third option only prints a generic MCP configuration for other clients. For a LAN or another VPN, pass `-NoTailscale` on the client as well. If the client only has the code, diagnose with `Doctor.cmd -Role Client -ConnectCode "<code>"`. Share the record or code privately with the intended operator because it identifies the deployment and its private address.

### Additional devices and accounts

- **Another device you own** can sign in to the same tailnet and run client setup.
- **A teammate** can accept an invitation under Tailscale **Users** using their own account. Grant access to the gateway port.
- **An external collaborator** can accept a single-machine share under **Machines → Share**. Check both tailnets’ access policies. Authorized clients can reuse the same host record. [Inviting vs. sharing](https://tailscale.com/docs/reference/inviting-vs-sharing)

## Host control panel

Double-click [Open-Panel.cmd](deploy/operator-panel/Open-Panel.cmd). The panel shows the copyable MCP URL, version and listener above the Tailscale and startup controls. It shows the version from `deployment.json`; a login task toggles **start at user login**, a boot task toggles **start at boot**, and the legacy `rig-gateway-user` task is still recognised. [Host controls and permissions](docs/operations.en.md#windows-operator-panel)

![Windows host control panel](docs/operator-panel.png)

## Give the setup to an AI

Copy this sentence into an AI that can operate both machines:

```text
Read https://github.com/ClimbHillTmr/windows-rig-mcp/blob/main/docs/ai-setup.en.md and execute the first-time setup prompt to install the host, configure the client and report the read-only verification results.
```

For an existing connection, use the [read-only acceptance prompt](docs/ai-connect.en.md) to check the tools, hostname and sandbox.

## First connection

**A same-machine trial works without Tailscale.** From the source root on Windows with Python 3.10+:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\rig-gateway.exe --transport streamable-http --host 127.0.0.1 --port 8099
```

Keep the window open and use `http://127.0.0.1:8099/mcp` in the local client. For stdio, configure the absolute executable path with `--transport stdio`. On a trusted LAN or another VPN, bind the gateway to the reachable private interface and restrict port access. The two setup launchers default to Tailscale; pass `-NoTailscale` for a LAN or another VPN. [Manual connection and verification](docs/operations.en.md#remote-access)

## Permissions and troubleshooting

| Situation | What to check |
|---|---|
| Local access succeeds but the remote client fails | Check sign-in, invitations or sharing, port access policy and the actual listener. [Troubleshooting by symptom](docs/operations.en.md#troubleshooting) |
| The gateway changed port | Generate a fresh host record. Codex can verify identity and permissions and repair its local URL. Claude Code reports a conflicting URL for inspection. [Codex port repair](docs/reliability.en.md#repair-a-changed-codex-port) |
| The operator needs screenshots, file writes or input | Tier 1 offers 6 read-only tools, Tier 2 offers 13 and Tier 3 offers 16. Command execution and input also require explicit host authorization. Gateway HTTP has no built-in authentication. Limit access using private network policy. [Permissions and sandbox](docs/operations.en.md) |

## Ports, upgrades and rollback

The installed deployment owns the port. A new installation defaults to `8099`; an existing deployment keeps the value in `deployment.json` and its task. An explicit `-Port` applies to a new deployment. A conflict with an existing task or an occupied port stops setup instead of silently starting a second instance.

**Upgrade.** Extract the new version anywhere and run its `Setup-Host.cmd`. It finds the existing deployment through `deployment.json` or the task, stops it, backs up the source and task XML, installs the new source into the original directory, updates the virtual environment, restarts and verifies MCP. Any failure restores the task and files automatically; backups live under `backups\<timestamp>`. `Setup-Host.cmd -Action Upgrade` makes the intent explicit. Old `rig-gateway-user` / `rig-gateway-logon` tasks are migrated to one supported `rig-gateway` task and removed after verification.

**Inspect and export.** `Setup-Host.cmd -Action Status` reports version, endpoint, tier, task, listener and `/healthz`; `-Action Export` issues a fresh record and connection code; `-Action Doctor` is equivalent to `Doctor.cmd`; `-Action Uninstall` removes only the task this installer created, and `-RemoveFiles` also removes deployment files while keeping `sandbox` and the record.

If an address works and later reverts, compare the task, `deployment.json`, the exported record, the effective client entry and any shared configuration manager. After a deliberate port change, export a fresh record and code on the host, update the manager’s named server URL and rerun client setup. Codex supports verified port repair. For Claude Code, update the user entry if it still has the old URL, then check `claude mcp get rig-gateway` for `Connected`.

Download a specific version and `SHA256SUMS.txt` from [Releases](https://github.com/ClimbHillTmr/windows-rig-mcp/releases). Compare `(Get-FileHash .\rig-gateway-windows.zip -Algorithm SHA256).Hash` with the listed digest before extracting. The ZIP also carries `manifest.sha256` for the installer; a source checkout without that file skips per-file verification and uses the ZIP digest as the integrity boundary. For future releases, maintainers set the package version and push the matching `vX.Y.Z` tag. The Windows tests gate publication of the ZIP and checksum. Running the workflow manually on a branch runs verification only.

## Development and license

Run `python -m pytest tests -q` from the repository root. Exercise the Windows panel with `powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1`. The release manifest is generated with `python deploy/New-PackageManifest.py .`; CI verifies it before packaging.

The server uses the Python MCP SDK. Its tools draw on `dddabtc/winremote-mcp`, which credits `CursorTouch/Windows-MCP`. The operating skill and verifier grew out of `ClimbHillTmr/remote-win-mcp`. The verifier supports legacy tool names with `--profile vendor`. [MIT license](LICENSE)
