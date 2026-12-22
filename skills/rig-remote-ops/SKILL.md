---
name: rig-remote-ops
description: Connect to, deploy, and verify a remote Windows rig through rig-gateway. Use for one-click host/client setup, offline bundle preparation, MCP endpoint acceptance, tier and sandbox inspection, and diagnosing a private endpoint that accepts TCP but fails MCP requests.
---

# Remote Windows operations

Use the endpoint and expected tier supplied for this host. For a new host or client PC, see the [operator guide](../../docs/operations.en.md). For an existing MCP connection, use the [read-only acceptance prompt](../../docs/ai-connect.en.md).

## Establish the scope

Record the intended host, transport, port, expected tier, and approved task. Default to Tier 1 for first contact. Ask the operator before enabling Tier 2 or 3. If a higher-tier endpoint is already running, use only the tools authorized for the task. Physical motion, servo configuration, and printhead firing require explicit operator authorization.

For one-click Windows setup:
- **Host PC**: Run `Setup-Host.cmd` (or `deploy/Setup-Windows.ps1 -Role Host`). It verifies Python 3.10+ (skipping Microsoft Store stubs and rebuilding any stale `.venv`), installs the gateway (using `wheelhouse\` offline wheels automatically when present), registers the single hidden `\rig-gateway` scheduled task, verifies MCP, writes `rig-connection.json`, and copies a `rig1:` connection code to the clipboard. Use `-Action Bundle` on an online PC to build an offline `wheelhouse\` + `manifest.sha256` package, `-Offline` on air-gapped rigs, `-NoTailscale` for LAN/VPN, and `-Action Firewall` (as Administrator) to allow private/Tailscale inbound TCP.
- **Client PC**: Run `Setup-Client.cmd` (or `deploy/Setup-Windows.ps1 -Role Client`). It accepts a clipboard/pasted `rig1:` code or `rig-connection.json`, verifies live MCP handshake, hostname, exact tier inventory, and sandbox policy first, then configures `Codex`, `Claude`, `Cursor`, `Gemini`, `VSCode`, or prints `Generic` JSON.
- **Diagnostics & Panel**: Run `Doctor.cmd` on either PC (checks task, listener, firewall, `/healthz`, MCP inventory, client entries, and `startup-logs\`), or `Open-Panel.cmd` on the host for GUI status and `rig1:` code copy.

When uploading a gateway through AweSun, keep the deployment within the owner-approved directory. Close the file session before opening the desktop session. Verify the package and endpoint separately. Keep the recovery channel available until the capabilities required by the operator have been verified.

## Tool inventory

Compare the **complete set of names**. Each row adds tools to the preceding tier.

| Tier | Total | Names added | Gateway CLI |
|---|---:|---|---|
| 1 | 6 | `host_status`, `system_info`, `list_processes`, `list_directory`, `read_file`, `health` | Default |
| 2 | 13 | `capture_screen`, `write_file`, `make_directory`, `move_path`, `delete_path`, `transfer_in`, `transfer_out` | `--enable-tier2` |
| 3 | 16 | `run_command`, `type_text`, `press_keys` | `--enable-tier3` |

Tier 3 calls also require `RIG_ALLOW_TIER3=1` in the server environment (`-AllowTier3` in the installer). Listing a tool confirms its registration. A read-only acceptance check ends after inventory, a status call, and identity verification.

## Verify a connection

1. **Route.** When diagnosing a Tailscale connection, run `tailscale ping <host>` separately. A relayed connection is sufficient. For stdio, the client starts the local process and can proceed directly to MCP initialization.
2. **TCP, firewall, and HTTP.** For a network endpoint, confirm the bind address, Windows Firewall rule (`Setup-Host.cmd -Action Firewall` allows private/Tailscale subnets), and socket, then obtain an HTTP response at `/healthz` or `/mcp`. HTTP status codes establish that a responder exists. Record authentication behavior separately.
3. **Protocol and inventory.** Initialize an MCP session and request `tools/list`. Keep the operator's original expectation on a mismatch. If the client shows only a subset of tools, record the tier as unverified.
4. **Execution, session, and identity.** Call `system_info`, match the full hostname to an independently known value, and inspect `host_status` (`policy.sandbox_root`, `identity.interactive`, `mode.scope`, and `runtime`). Report an unknown expected hostname as unconfirmed.

For direct HTTP, the bundled [verifier](scripts/verify_endpoint.py) checks TCP, HTTP liveness, initialization, inventory, and a live tool call:

```powershell
$gatewayIP = Read-Host 'Gateway IP'
$gatewayPort = Read-Host 'Gateway port'
$expectedName = Read-Host 'Expected Windows hostname'
python .\scripts\verify_endpoint.py --host $gatewayIP --port $gatewayPort --auth none --tier 1 --expect-hostname $expectedName
```

Use `--auth none` for the gateway's unauthenticated endpoint. The verifier sends no bearer token in this mode. Use the configured client for HTTPS or mTLS. The verifier also supports a bearer-authenticated HTTP service with `--auth required` and the older `--profile vendor` naming. Keep credentials out of commands, logs, and the repository.

For Codex, pass `--codex-entry NAME` to compare the effective entry with the expected direct HTTP endpoint before probing. With `--connect-attempts 3`, transient failures during the initial TCP connection are retried twice. For an authorized port repair, run `scripts/repair_codex.py` with the entry name, deployed IPv4 address and port, expected hostname, tier, and sandbox (or rerun `Setup-Client.cmd` with the fresh `rig1:` code). [Recovery procedure and design](../../docs/reliability.en.md)

## Use authorized tools

- Read paths use the service account's permissions. File-tool mutations require a configured `RIG_SANDBOX_ROOT`. Use absolute paths and check the current `policy.sandbox_root` before writing.
- Replacing a file with `write_file` requires both `overwrite=True` and the server's `RIG_ALLOW_OVERWRITE=1`. Directory deletion requires `recursive=True`. Both transfer endpoints are on the Windows host, and the destination is confined to the sandbox.
- Desktop tools (`capture_screen`, `type_text`, `press_keys`) require an interactive desktop (`identity.interactive == True`); a boot-time `SYSTEM` task in Session 0 refuses them with `SESSION_NOT_INTERACTIVE`.
- Shell commands run with the service account's permissions outside the file-tool sandbox. Keyboard input reaches the foreground window. Confirm the interactive session and intended window before authorized input.
- Report each observation separately: package hash, endpoint response, exact inventory, tool result, and any physical outcome explicitly confirmed by the operator.

## Diagnose the first failed step

| Observation | Next check |
|---|---|
| TCP refused or unreachable | Host route, bind address, process, actual port, Windows Firewall (`Doctor.cmd` / `Setup-Host.cmd -Action Firewall`), and tailnet ACLs |
| Socket accepted, then no HTTP response | Server console and `startup-logs\`, undrained stdout/stderr pipes, paused console selection, stalled worker |
| Connection closed without an HTTP response | Server and proxy logs, session handling, and authentication policy. The symptom alone does not identify the cause. |
| HTTP 401/403 | Compare the configured authentication method with the endpoint policy |
| Handshake succeeds but inventory or hostname differs | Verify the process (`runtime.json`), URL, tier, and intended host. Record the mismatch before any higher-tier action. |
