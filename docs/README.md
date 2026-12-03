# rig-gateway 文档索引

先读仓库根目录的 [README](../README.md)。大多数用户只需要 `Setup-Host.cmd`、`Setup-Client.cmd` 和 `Doctor.cmd`。

| 你现在要做什么 | 读这一份 |
|---|---|
| 首次安装、连接客户端、升级或回滚 | [README](../README.md) 的“通过 Tailscale 一键接入”和“端口、升级与回滚” |
| 手动连接、权限级别、故障排查 | [operations.md](operations.md) |
| 让 AI 从零接入 | [ai-setup.md](ai-setup.md) |
| 只验收已有连接 | [ai-connect.md](ai-connect.md) |
| Codex 端口漂移修复、连接恢复设计 | [reliability.md](reliability.md) |
| 工业现场无 Git / AweSun 通道 | [awesun-deployment.md](awesun-deployment.md) |

`deploy/legacy/` 里的脚本只用于阅读旧记录，不再作为新部署入口。
