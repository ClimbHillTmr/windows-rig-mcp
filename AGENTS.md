# rig-gateway — Agent & Remote Rig Safety Guidelines

Self-hosted MCP server (`rig_gateway/`) and operating skill (`skills/rig-remote-ops/`) for secure, sandbox-confined remote Windows rig operations over a private tailnet.

## 1. Architecture & Tiered Security Model
- **Tier 1 (Default — Read-Only)**: System/process inspection, directory listing, and file reading.
- **Tier 2 (`--enable-tier2`)**: Screenshot capture and file mutations strictly confined within `RIG_SANDBOX_ROOT` (component-resolved path validation, rejecting symlink/reparse escapes).
- **Tier 3 (`--enable-tier3` + `RIG_ALLOW_TIER3=1`)**: Two-key gated command execution and keyboard input; never enabled by default.
- **Companion Skill**: `skills/rig-remote-ops/SKILL.md` defines the deployment sequence, verification ladder, and operational safety discipline.

## 2. Track 5 Redlines (Rule 40 & Rule 41)
- **Rule 40 (Remote Rig Write Confinement)**: On the industrial target rig (`340856667` / `DESKTOP-AE2K3NN`), `RIG_SANDBOX_ROOT` and all remote writes **MUST** be confined to `C:\Users\admin\Desktop\TestSim` (or `测试软件`, never Desktop root). This is a site-specific policy for that rig: it constrains the sandbox and MCP-driven remote writes, not the gateway installation directory. Install the gateway in an owner-approved application directory and pass the approved sandbox explicitly (`-SandboxRoot` / `RIG_SANDBOX_ROOT`).
- **Rule 41 (Channel Mutual Exclusivity)**: When used alongside `awesun-rig`, `file` and `desktop` sessions are mutually exclusive; always close one before opening the other.
- **Hardware Safety Interlock**: Never use Tier 3 commands to modify Delta EtherCAT servo parameters, actuate axes, or fire printheads without explicit human authorization (`INKJET_NO_HARDWARE=1`).

## 2.1 Autostart & Session Identity
- **One autostart task per deployment.** A Boot (SYSTEM) task and a Logon (admin) task race for the same port; the boot task always starts first, so the gateway silently lands in session 0 with no interactive desktop and no per-user printer. `Host-Deployment.ps1` owns the single `rig-gateway` task, migrates the legacy task names, and refuses to replace an unrelated task unless `-Force` is given.
- **Desktop capability requires Logon mode.** `capture_screen`, `type_text`, `press_keys` refuse a non-interactive session with `SESSION_NOT_INTERACTIVE`; check `host_status.identity.interactive` and `mode.scope` before diagnosing a desktop failure as a driver fault.
- **Identify processes by the runtime manifest, never by command-line matching.** The manifest records pid, session, port and start mode; matching a command line can select the script doing the matching (this happened, and the rollback died with it).

## 3. Verification
```powershell
python -m pytest tests -q
```
