# Legacy deployment scripts

These files are kept for older notes and for reading, not for new deployments.
The supported entry points are:

- `Setup-Host.cmd` — install, upgrade, status, doctor, export, uninstall
- `Setup-Client.cmd` — register a client from a record or `rig1:` code
- `Doctor.cmd` — diagnose the host or a client

The current host deployment is one scheduled task (`rig-gateway`) and one
`deployment.json`, managed by `deploy/Host-Deployment.ps1`. `Setup-Host.cmd`
migrates `rig-gateway-user` and `rig-gateway-logon` automatically.

| File | Why it is here |
|---|---|
| `Install-OneClick.ps1` / `.cmd` | Superseded by `Host-Deployment.ps1`; the old script asked for a root, address, port and tier, then delegated. |
| `Manage-Autostart.ps1` | Superseded by the unified installer; it could create a boot or logon task with the old names. |
| `Run-AtLogon.ps1` | Superseded by `Run-Task.ps1`, which carries the sandbox and Tier 3 second key. |
| `Start-RigGateway.ps1` | Superseded by the installed task; it started a foreground instance. |
| `Apply-ServerPatch.ps1` / `patch_main.py` | Disabled earlier: they spliced a second copy of `main()` into the deployed source. |
