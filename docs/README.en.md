# rig-gateway documentation index

Start with the root [README](../README.en.md). For everyday deployment and maintenance, use the four root launchers: `Setup-Host.cmd`, `Setup-Client.cmd`, `Open-Panel.cmd`, and `Doctor.cmd`.

| What you need | Read |
|---|---|
| New Windows PC one-click setup (Tailscale, LAN, or offline bundle), upgrade, rollback, or firewall setup | [README](../README.en.md), sections "One-click setup on a new Windows PC" and "Ports, upgrades and management actions" |
| macOS `launchd` deployment & Tailscale Funnel + OAuth setup for Gemini mobile connectors | [macos-gemini-connector.en.md](macos-gemini-connector.en.md) |
| Host control panel, manual foreground launch, tier permissions, air-gapped/no-Git hosts, and troubleshooting | [operations.en.md](operations.en.md) |
| Have an AI perform first-time host + client setup end to end | [ai-setup.en.md](ai-setup.en.md) |
| Have an AI verify an existing connection (read-only) | [ai-connect.en.md](ai-connect.en.md) |
| Codex port-drift auto-repair and connection recovery architecture | [reliability.en.md](reliability.en.md) |
| Industrial rig without Git / AweSun file-and-desktop channel discipline | [awesun-deployment.md](awesun-deployment.md) |

Scripts under `deploy/legacy/` are archived for historical reference only; do not use them for new deployments.
