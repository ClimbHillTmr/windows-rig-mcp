# Windows Rig MCP

**简体中文** · [English](README.en.md)

Windows Rig MCP 是一个自托管的 MCP 服务，让 Codex 和 Claude Code 通过私网连接 Windows 测试设备。默认只读，你可以让 AI 查看真机状态、列出进程、浏览目录和读取文件。需要截图或在指定沙箱内写入文件时，由操作员在目标机启用相应权限。

网关运行在**目标机**，AI 客户端运行在**使用机**。两台电脑可通过 Tailscale 或局域网/VPN 接入，各自双击根目录的一键部署入口。安装后的命令和 MCP 连接条目名均为 `rig-gateway`。[完整文档索引](docs/README.md)

## 通过 Tailscale 一键接入

在两台电脑上下载并完整解压[Windows 发布包](https://github.com/ClimbHillTmr/windows-rig-mcp/releases/latest/download/rig-gateway-windows.zip)，或使用同一版本的 Git 检出。请长期保留目标机上的安装目录。首次安装需要网络；缺少依赖时脚本通过 Windows 包管理器 WinGet 安装。按窗口提示完成安装授权和 Tailscale 登录。

| 顺序 | 在哪里操作 | 运行什么 | 完成标志 |
|---|---|---|---|
| 1 | 目标机 | [Setup-Host.cmd](Setup-Host.cmd) | 自动验证 MCP 端点，生成 `rig-connection.json` 并输出兼自动复制 `rig1:` 连接码 |
| 2 | 使用机 | [Setup-Client.cmd](Setup-Client.cmd) | 自动识别剪贴板 `rig1:` 连接码（也可粘贴或选文件），一键配置 Codex / Claude Code / Cursor / Gemini CLI / VS Code |
| 3 | 目标机 | [Open-Panel.cmd](Open-Panel.cmd) | 打开真机连接面板，一键复制地址或 `rig1:` 连接码、管理 Tailscale 与自启动 |
| 4 | 任一端 | [Doctor.cmd](Doctor.cmd) | 任务、监听、防火墙、`/healthz`、MCP 工具清单和日志逐层检查，给出一个结论 |

**目标机。** 入口准备 Tailscale 和可用 Python 3.10+（自动绕过 Windows Store 空壳别名，遇到跨机复制或损坏的 `.venv` 会自动重建），安装网关、注册**唯一的**隐藏窗口后台登录任务 `rig-gateway` 并立即启动 **Tier 1，只读**。管理员运行时自动配置仅限私网与 Tailscale 入站的 Windows 防火墙规则；普通用户安装后如需放行防火墙，由管理员运行一次 `Setup-Host.cmd -Action Firewall`。无外网的新机器支持先在联网机执行 `Setup-Host.cmd -Action Bundle` 生成离线 `wheelhouse\` 包，再在目标机运行 `Setup-Host.cmd -Offline -NoTailscale -BindIp <私网IP>`。已有部署时，`Setup-Host.cmd` 执行带备份和失败回滚的升级，并自动迁移旧的 `rig-gateway-user` / `rig-gateway-logon` 任务。默认端口为 `8099`。需要指定端口、权限或启动方式时，从仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File deploy/Setup-Windows.ps1 -Role Host -Port 8100 -Tier 2 -SandboxRoot '<批准目录>'
```

Tier 2/3 新安装必须显式传入 `-SandboxRoot`；升级已有 Tier 2/3 部署时复用 `deployment.json` 中记录的沙箱。安装器不会默认把部署目录当沙箱；程序安装目录可以放在机主批准的应用目录，不需要与沙箱相同。Tier 3 还必须显式传入 `-AllowTier3`；这是命令执行和键盘输入的第二把钥匙。`-Mode Startup` 使用 SYSTEM 开机任务，需要管理员终端，且没有交互桌面。`-NoTailscale`（可选 `-BindIp <私网IPv4>`）可改用局域网或其他 VPN。工业真机 `DESKTOP-AE2K3NN` 的批准沙箱是 `C:\Users\admin\Desktop\TestSim`（或 `测试软件`）；这是该机的 site policy，不是通用默认。

**使用机。** 目标机生成的 `rig1:` 连接码会自动复制到目标机剪贴板，也可私下传递 `rig-connection.json`。在使用机双击 `Setup-Client.cmd`：自动识别剪贴板 `rig1:` 连接码或同目录 `rig-connection.json`（直接回车采用，也可粘贴连接码或输入 `B` 浏览文件）；目标为局域网或回环 IP 时自动跳过 Tailscale。配置前先核对 Windows 主机名、完整工具清单和沙箱，支持一键注册 **Codex**、**Claude Code**、**Cursor**、**Gemini CLI**、**VS Code** 或仅打印通用 MCP 配置。客户端只拿到连接码时，用 `Doctor.cmd -Role Client -ConnectCode "<连接码>"`（或复制连接码后直接运行 `Doctor.cmd`）诊断。记录和连接码含私网地址和部署信息，请通过可信渠道传递。

### 多设备与多账号

- **自己的第二台电脑**：登录同一 tailnet，再运行使用机入口。
- **团队成员**：管理员在 Tailscale **Users** 邀请对方自己的账号，允许访问目标机的网关端口。
- **外部协作者**：通过 **Machines -> Share** 共享指定目标机，核对双方的访问规则。每台获准的使用机可以复用同一份连接记录。[邀请与设备共享](https://tailscale.com/docs/reference/inviting-vs-sharing)

## 真机操作面板

双击根目录的 [Open-Panel.cmd](Open-Panel.cmd)（或 [deploy/operator-panel/Open-Panel.cmd](deploy/operator-panel/Open-Panel.cmd)）。顶部显示可复制的 MCP 地址、**复制连接码**按钮、版本和监听状态，下方显示 Tailscale 和自启动状态。面板显示 `deployment.json` 中的版本；登录任务可切换**登录启动**，开机任务可切换**开机触发**，旧 `rig-gateway-user` 任务仍可识别。[面板与任务权限](docs/operations.md#真机操作面板)

![Windows host control panel](docs/operator-panel.png)

## 让 AI 帮忙

从零部署时，把下面这句复制给能操作目标机和使用机的 AI：

```text
请读取 https://github.com/ClimbHillTmr/windows-rig-mcp/blob/main/docs/ai-setup.md 并执行其中的从零接入提示词，完成目标机安装、使用机配置和只读连接验证，报告实际结果。
```

仅验收已有连接时，使用[只读验收提示词](docs/ai-connect.md)，检查工具列表、主机名和沙箱。

## 首次连接

**同机试用可以不用 Tailscale。** 在已安装 Python 3.10+ 的 Windows 机器上，从源码根目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\rig-gateway.exe --transport streamable-http --host 127.0.0.1 --port 8099
```

保持窗口打开，客户端使用 `http://127.0.0.1:8099/mcp`。同机客户端也可用可执行文件的绝对路径和 `--transport stdio` 启动网关。跨机走受信局域网或其他 VPN 时，将网关绑定到可达的私网接口，并限制端口访问。双击部署入口默认准备 Tailscale；加 `-NoTailscale` 可改用局域网或其他 VPN。[手动连接与验证](docs/operations.md#远程接入)

## 权限与故障排查

| 症状或需求 | 检查什么 |
|---|---|
| 目标机本地可用，使用机失败 | 两端登录状态、设备邀请或共享、端口访问规则和实际监听地址。[按现象排障](docs/operations.md#故障排查) |
| 端口发生变化 | 在目标机重新生成连接记录。Codex 可以核对身份和权限后更新本地 URL；Claude Code 遇到不同 URL 会提示检查已有条目。[Codex 端口修复](docs/reliability.md#自动修复-codex-端口) |
| 需要写文件、截图或远程输入 | Tier 1 提供 6 个只读工具；Tier 2 共 13 个；Tier 3 共 16 个，执行命令和输入还需服务端显式授权。网关 HTTP 本身无身份认证，应通过私网访问规则限定使用者。[权限与沙箱](docs/operations.md) |
| 服务“活着”但截图、输入或打印不可用 | 先看 `host_status` 的 `identity.session_id`、`identity.interactive` 和 `mode.scope`。开机任务以 SYSTEM 运行在 session 0：没有可见桌面，也没有当前用户的打印机。`health` 工具与 `/healthz` 返回同样的信息。 |

`host_status` 返回 `identity`（用户、会话、桌面可见性、完整性级别）、`mode`（手动 / 开机 / 登录启动）、`runtime`（版本、进程、端口、运行清单）与 `health`（交互桌面、Spooler、默认打印机）四块。桌面类工具在非交互会话会直接以 `SESSION_NOT_INTERACTIVE` 拒绝，而不是在更深处报一个无关错误。

服务启动时写入运行清单（`RIG_RUNTIME_MANIFEST` 可指定路径），记录 pid、会话、端口和启动方式。管理脚本按清单识别进程；不要用命令行字符串匹配来判定“哪个是网关”，那会把执行匹配的脚本自己也选进去。

## 端口、升级与回滚

已有任务时，以 `deployment.json` 和任务保存的端口为准。全新安装才默认使用 `8099`。显式 `-Port` 用于新建部署；参数与已有任务冲突、端口仍被占用时，安装会停止并提示处理，不会静默启动第二实例。

**升级。** 把新版本解压到任意目录，运行其中的 `Setup-Host.cmd`。它会通过 `deployment.json` 或现有任务找到原部署，停止任务、备份源码和任务 XML、把新源码装入原目录、更新虚拟环境、重启并做 MCP 验收。任一步失败会自动恢复任务和文件；备份位于部署目录的 `backups\<时间戳>`。也可以显式运行 `Setup-Host.cmd -Action Upgrade`。旧的 `rig-gateway-user` / `rig-gateway-logon` 任务只保留一个受支持的 `rig-gateway`，其余在验收成功后移除。

**查看与导出。** `Setup-Host.cmd -Action Status` 显示版本、端点、Tier、任务、监听和 `/healthz`；`-Action Export` 重新生成记录和连接码；`-Action Doctor` 与 `Doctor.cmd` 等价；`-Action Uninstall` 只移除本安装器创建的任务，加 `-RemoveFiles` 才删除部署文件（保留 `sandbox` 和连接记录）。

遇到“刚修好又变回去”，按顺序核对目标机任务、`deployment.json`、导出的连接记录、客户端实际条目和共享配置管理器。主动迁移端口后，在目标机重新导出记录和连接码，同时更新管理器里对应服务的 URL，再运行使用机入口。Codex 支持核验后自动修复端口；Claude Code 若仍是旧 URL，需要更新用户条目，再用 `claude mcp get rig-gateway` 确认 `Connected`。

从 [Releases](https://github.com/ClimbHillTmr/windows-rig-mcp/releases) 下载指定版本的 ZIP 和 `SHA256SUMS.txt`，用 `(Get-FileHash .\rig-gateway-windows.zip -Algorithm SHA256).Hash` 对照摘要后解压。发布包内另有安装器使用的 `manifest.sha256`；源码检出没有该文件时会跳过逐文件校验，以 ZIP 摘要为完整性边界。维护者更新包版本并推送匹配的 `vX.Y.Z` 标签后，Windows 测试通过才会发布 ZIP 和摘要；在分支上手动运行 Action 可以单独验收。

## 开发与许可

在仓库根目录运行 `python -m pytest tests -q`。Windows 面板测试使用 `powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1`。发布包清单由 `python deploy/New-PackageManifest.py .` 生成，CI 会先校验再打包。

服务端使用 Python MCP SDK。工具设计参考 `dddabtc/winremote-mcp` 及其致谢的 `CursorTouch/Windows-MCP`，操作技能与验证器源自 `ClimbHillTmr/remote-win-mcp`。旧工具名可使用 `--profile vendor` 验证。[MIT 许可证](LICENSE)
