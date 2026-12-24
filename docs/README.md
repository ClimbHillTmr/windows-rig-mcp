# rig-gateway 文档索引

先读仓库根目录的 [README](../README.md)。日常部署与维护直接使用根目录四个一键入口：`Setup-Host.cmd`、`Setup-Client.cmd`、`Open-Panel.cmd` 和 `Doctor.cmd`。

| 你现在要做什么 | 读这一份 |
|---|---|
| 新 Windows 电脑一键部署（Tailscale、局域网或离线包）、平滑升级、回滚或防火墙放行 | [README](../README.md) 的“新 Windows 电脑一键部署”和“端口、升级与常用管理动作” |
| macOS 常驻部署（`launchd`）与 Tailscale Funnel + OAuth 接入 Gemini 手机端连接器 | [macos-gemini-connector.md](macos-gemini-connector.md) |
| 真机操作面板、手动前台连接、权限级别、无 Git / 离线目标机与故障排查 | [operations.md](operations.md) |
| 让 AI 从零完成目标机与控制端接入 | [ai-setup.md](ai-setup.md) |
| 让 AI 仅验收已有连接（只读） | [ai-connect.md](ai-connect.md) |
| Codex 端口漂移自动修复与连接恢复架构设计 | [reliability.md](reliability.md) |
| 工业现场无 Git / AweSun 文件与桌面双通道规范 | [awesun-deployment.md](awesun-deployment.md) |

`deploy/legacy/` 里的脚本仅保留作历史记录参考，不再作为新部署入口。
