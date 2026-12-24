# Windows Rig MCP

**简体中文** · [English](README.en.md)

Windows Rig MCP 是一个自托管的 MCP 服务，让 **Codex**、**Claude Code**、**Cursor**、**Gemini CLI** 和 **VS Code** 通过私网安全连接 Windows 测试设备。默认只读（**Tier 1**），你可以让 AI 查看真机状态、列出进程、浏览目录和读取文件；需要截图或在指定沙箱内写入文件（**Tier 2**），或开启双钥匙命令与键盘输入（**Tier 3**）时，由操作员在目标机显式授权启用。

网关运行在**目标机**，AI 客户端运行在**使用机**。两台电脑可通过 Tailscale 或局域网/VPN 接入，各自双击根目录的一键部署入口。安装后的命令和 MCP 连接条目名均为 `rig-gateway`。[完整文档索引](docs/README.md)

## 新 Windows 电脑一键部署

在两台电脑上下载并完整解压[Windows 发布包](https://github.com/ClimbHillTmr/windows-rig-mcp/releases/latest/download/rig-gateway-windows.zip)，或使用同一版本的 Git 检出。请长期保留目标机上的安装目录。首次联网安装缺少依赖时，脚本通过 WinGet 自动安装并刷新环境（自动绕过 Windows Store 空壳别名，损坏或跨机复制的 `.venv` 会自动重建）；无外网的新机器支持先在联网机运行 `Setup-Host.cmd -Action Bundle` 生成离线依赖包。

| 顺序 | 在哪里操作 | 运行什么 | 完成标志 |
|---|---|---|---|
| 1 | 目标机 | [Setup-Host.cmd](Setup-Host.cmd) | 自动验证 MCP 端点，生成 `rig-connection.json` 并输出兼自动复制 `rig1:` 连接码 |
| 2 | 使用机 | [Setup-Client.cmd](Setup-Client.cmd) | 自动识别剪贴板 `rig1:` 连接码（也可粘贴或选文件），一键配置 Codex / Claude Code / Cursor / Gemini CLI / VS Code |
| 3 | 目标机 | [Open-Panel.cmd](Open-Panel.cmd) | 打开真机连接面板，一键复制地址或 `rig1:` 连接码、管理 Tailscale 与自启动 |
| 4 | 任一端 | [Doctor.cmd](Doctor.cmd) | 任务、监听、防火墙、`/healthz`、MCP 工具清单和日志逐层检查，给出一个结论 |

### 目标机常见部署场景速查

在目标 Windows 电脑解压后的根目录执行：

| 部署场景 | 目标机命令 | 说明 |
|---|---|---|
| **标准联网新机（Tailscale，只读）** | 直接双击 `Setup-Host.cmd` | 自动补齐 Python / Tailscale，注册隐藏窗口登录任务（默认端口 `8099`），自动复制 `rig1:` 连接码 |
| **指定安装目录 + Tier 2 受控沙箱** | `.\Setup-Host.cmd -Root "C:\RigGateway" -Port 8100 -Tier 2 -SandboxRoot "C:\RigSandbox"` | 程序目录（`C:\RigGateway`）与可写沙箱（`C:\RigSandbox`）严格分离 |
| **局域网 / 已有 VPN（免 Tailscale）** | `.\Setup-Host.cmd -NoTailscale`（可选 `-BindIp 192.168.1.50`） | 自动选择本机局域网私网 IPv4；使用机接入时也会自动跳过 Tailscale |
| **同机回环试用** | `.\Setup-Host.cmd -NoTailscale -BindIp 127.0.0.1` | 仅监听本机回环后台运行，无需专网或防火墙放行 |
| **无外网 / 内网隔离新电脑** | 1. 联网机：`.\Setup-Host.cmd -Action Bundle`<br>2. 离线新机：`.\Setup-Host.cmd -Offline -NoTailscale -BindIp <私网IP>` | 联网机打包 `wheelhouse\*.whl` 与 `manifest.sha256`；离线新机仅需已预装 Python 3.10+ |
| **放行 Windows 防火墙（管理员）** | `.\Setup-Host.cmd -Action Firewall` | 普通用户安装后若远端连接被防火墙拦截，用管理员终端运行一次即可（仅放行 `100.64.0.0/10` 与 RFC1918 私网） |

### 目标机与使用机细节说明

- **目标机后台与权限边界**：默认 `-Mode Logon` 注册唯一的隐藏窗口登录任务 `rig-gateway`（不弹出易误关或误点冻结的控制台黑框，同时完整保留 `WinSta0` 交互桌面可见性供截图和用户打印机使用）。`-Mode Startup` 使用 `SYSTEM` 开机任务，需管理员终端，运行于无交互桌面的 Session 0（截图与按键工具会以 `SESSION_NOT_INTERACTIVE` 明确拒绝）。Tier 2/3 新安装必须显式传入绝对路径 `-SandboxRoot`，升级时自动复用 `deployment.json` 中记录的沙箱；Tier 3 还需显式传入 `-AllowTier3` 作为第二把钥匙。工业真机 `DESKTOP-AE2K3NN` 的批准沙箱为 `C:\Users\admin\Desktop\TestSim`（或 `测试软件`），属该机现场策略而非通用默认。
- **使用机零摩擦接入（`Setup-Client.cmd`）**：双击后自动识别剪贴板中的 `rig1:` 连接码或同目录 `rig-connection.json`（直接回车采用，也可粘贴连接码或输入 `B` 浏览文件；首尾多余引号或空格自动清理）。写入配置前先执行实时 MCP 握手，核对 **Windows 主机名**、**完整工具清单**（6 / 13 / 16 个工具）与**沙箱策略**，支持一键写入并校验：
  - `1` **Codex**（自动安装 CLI、写入配置并建立新连接核验工具发现）
  - `2` **Claude Code**（自动安装 CLI、注册或更新 URL 并确认 `Connected`）
  - `3` **Cursor**（原子合并至 `~/.cursor/mcp.json` 并读回校验）
  - `4` **Gemini CLI**（原子合并 `httpUrl` 至 `~/.gemini/settings.json` 并读回校验）
  - `5` **VS Code**（原子合并至 `%APPDATA%\Code\User\mcp.json` 并读回校验）
  - `6` **Generic**（打印标准 `mcpServers` 配置供其他客户端粘贴）
  记录和连接码含私网地址与部署信息，请通过可信渠道传递。

### 多设备与多账号

- **自己的第二台电脑**：登录同一 tailnet，再运行使用机入口。
- **团队成员**：管理员在 Tailscale **Users** 邀请对方自己的账号，允许访问目标机的网关端口。
- **外部协作者**：通过 **Machines -> Share** 共享指定目标机，核对双方的访问规则。每台获准的使用机可以复用同一份连接记录。[邀请与设备共享](https://tailscale.com/docs/reference/inviting-vs-sharing)

## macOS 常驻部署与 Gemini 手机端连接器（Tailscale Funnel + OAuth）

仓库根目录同时提供与 Windows 4 个 `.cmd` 并列的 **macOS 启动器**（完整保留 Windows 行为不变）：[setup-host.command](setup-host.command)（`Install` / `Upgrade` / `Status` / `Export` / `Funnel` / `Doctor` / `Uninstall`）、[setup-client.command](setup-client.command)（解析剪贴板或命令行 `rig1:` 连接码写入 Codex / Claude / Cursor / Gemini CLI / VS Code）、[open-panel.command](open-panel.command) 与 [doctor.command](doctor.command)。后台常驻采用用户级 `launchd` LaunchAgent（`~/Library/LaunchAgents/com.rig-gateway.agent.plist`），默认仅监听本机回环 `127.0.0.1:8099`，无需修改防火墙。

面向 **Gemini 手机端 App** 自定义连接器时，启用严格 fail-closed 的 `--profile mobile-safe` 模式（强制 OAuth 2.1 PKCE `S256` / Bearer 鉴权，未鉴权一律返回 `HTTP 401`；禁止任意 Shell、`eval` 与写文件，仅开放 `host_status`、`system_info`、白名单目录只读 `read_file`、预设仓库 `run_checks`（`pytest` / `ruff`）及 SHA-256 校验脚本 `run_approved_script`，所有调用写入 `0600` 本地 `audit.jsonl`）：

```bash
# 1. 安装 mobile-safe 模式（监听 127.0.0.1:8099，自动生成 0600 mobile-safe.json 凭据）
./setup-host.command Install --profile mobile-safe --port 8099 \
  --read-root "$HOME/GitHub/windows-rig-mcp/docs" \
  --approve-repo "windows-rig-mcp=$HOME/GitHub/windows-rig-mcp"

# 2. 开启仅限 /mcp 路径的 Tailscale Funnel 反代（不暴露根路径 / 或 SSH）
./setup-host.command Funnel --with-oauth-discovery

# 3. 查看连接器 URL 与凭据位置，在 https://gemini.google.com/customize/connectors 填入 Client ID/Secret 绑定
./setup-host.command Export
./doctor.command
```

完整配置说明见 [macOS 部署与 Gemini 手机端连接器指南](docs/macos-gemini-connector.md)。

## 真机操作面板

双击根目录的 [Open-Panel.cmd](Open-Panel.cmd)（或 [deploy/operator-panel/Open-Panel.cmd](deploy/operator-panel/Open-Panel.cmd)）。顶部显示可复制的 MCP 地址、**复制连接码**按钮、版本和监听状态，下方显示 Tailscale 和自启动状态。面板显示 `deployment.json` 中的版本；登录任务可切换**登录启动**，开机任务可切换**开机触发**，旧 `rig-gateway-user` 任务仍可识别。[面板与任务权限](docs/operations.md#真机操作面板)

![Windows host control panel](docs/operator-panel.png)

## 让 AI 帮忙

从零部署时，把下面这句复制给能操作目标机和使用机的 AI：

```text
请读取 https://github.com/ClimbHillTmr/windows-rig-mcp/blob/main/docs/ai-setup.md 并执行其中的从零接入提示词，完成目标机安装、使用机配置和只读连接验证，报告实际结果。
```

仅验收已有连接时，使用[只读验收提示词](docs/ai-connect.md)，检查工具列表、主机名和沙箱。

## 手动前台首次连接

**同机试用也可以直接在终端前台启动，无需注册计划任务。** 在已安装 Python 3.10+ 的 Windows 机器上，从源码根目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
.\.venv\Scripts\rig-gateway.exe --transport streamable-http --host 127.0.0.1 --port 8099
```

保持窗口打开，客户端使用 `http://127.0.0.1:8099/mcp`。同机客户端也可用可执行文件的绝对路径和 `--transport stdio` 启动网关。跨机走受信局域网或其他 VPN 时，将网关绑定到可达的私网接口，并限制端口访问。双击部署入口默认准备 Tailscale；加 `-NoTailscale` 可改用局域网或其他 VPN。[手动连接与验证](docs/operations.md#远程接入)

## 权限与故障排查

| 症状或需求 | 检查什么 |
|---|---|
| 目标机本地可用，使用机连接超时 | 在目标机运行 `Doctor.cmd` 检查防火墙状态（管理员运行 `Setup-Host.cmd -Action Firewall` 放行私网/Tailscale TCP 端口）、两端登录状态、设备邀请或共享及端口访问规则。[按现象排障](docs/operations.md#故障排查) |
| 端口发生变化 | 在目标机运行 `Setup-Host.cmd -Action Export` 重新生成并复制 `rig1:` 连接码，再在使用机运行 `Setup-Client.cmd` 自动核验并更新客户端 URL。[Codex 端口修复](docs/reliability.md#自动修复-codex-端口) |
| 需要写文件、截图或远程输入 | Tier 1 提供 6 个只读工具；Tier 2 共 13 个；Tier 3 共 16 个，执行命令和输入还需服务端显式授权（`-AllowTier3` / `RIG_ALLOW_TIER3=1`）。网关 HTTP 本身无身份认证，应通过私网访问规则限定使用者。[权限与沙箱](docs/operations.md#权限设置) |
| 服务“活着”但截图、输入或打印不可用 | 先看 `host_status` 的 `identity.session_id`、`identity.interactive` 和 `mode.scope`。开机任务（`-Mode Startup`）以 SYSTEM 运行在 session 0：没有可见桌面，也没有当前用户的打印机。`health` 工具与 `/healthz` 返回同样的信息。 |

`host_status` 返回 `identity`（用户、会话、桌面可见性、完整性级别）、`mode`（手动 / 开机 / 登录启动）、`runtime`（版本、进程、创建时间、端口、运行清单）与 `health`（交互桌面、Spooler、默认打印机）四块。桌面类工具在非交互会话会直接以 `SESSION_NOT_INTERACTIVE` 拒绝，而不是在更深处报一个无关错误。

服务启动时原子写入运行清单（`RIG_RUNTIME_MANIFEST` 可指定路径），记录 `pid`、`process_create_time`（带 Win32 `GetProcessTimes` 标准库回退，防止 Windows PID 复用误判）、会话、端口和启动方式。管理脚本严格按清单与监听端口识别进程，绝不用命令行字符串匹配误杀自身。`startup-logs\` 自动轮转保留最新 40 份启动日志。

## 端口、升级与常用管理动作

已有任务时，以 `deployment.json` 和任务保存的端口为准；全新安装才默认使用 `8099`。主动传入新 `-Port` 迁移端口时，安装器会先按运行清单停止旧端口监听进程再更新任务；端口若被其他无关程序占用则会停止并提示处理，不会静默启动第二实例。

- **平滑升级与自动回滚**：把新版本解压到任意目录，双击其中的 `Setup-Host.cmd`（或显式传 `-Action Upgrade`）。它会通过 `deployment.json` 或现有任务找到原部署，停止任务、备份源码和任务 XML（保存在 `backups\<时间戳>`）、把新源码装入原目录、按需自愈或更新虚拟环境、重启并做完整 MCP 验收；任一步失败会自动恢复原任务和文件。旧的 `rig-gateway-user` / `rig-gateway-logon` 任务会在验收成功后自动清理，只保留唯一的 `rig-gateway` 任务。
- **管理动作速查（`Setup-Host.cmd -Action <动作>`）**：
  - `Status`：显示部署目录、版本、端点、Tier、自启动方式、沙箱、任务状态、监听、防火墙状态与 `/healthz`。
  - `Export`：重新实时验证端点并导出 `rig-connection.json` 与 `rig1:` 连接码（自动写入剪贴板）。
  - `Firewall`：管理员终端下创建或更新仅限私网与 Tailscale 入站的 TCP 防火墙规则。
  - `Bundle`：在联网机将 `setuptools`、`wheel` 与 `rig-gateway[all]` 全部依赖下载至 `wheelhouse\` 并生成 `manifest.sha256`，制作可离线部署的完整目录。
  - `Doctor`：执行目标机分层诊断（等价于双击 `Doctor.cmd`）。
  - `Uninstall`：停止服务并仅移除本安装器创建的计划任务与防火墙规则；加 `-RemoveFiles` 同时删除部署程序文件（保留 `sandbox` 和 `rig-connection.json`）。

从 [Releases](https://github.com/ClimbHillTmr/windows-rig-mcp/releases) 下载指定版本的 ZIP 和 `SHA256SUMS.txt`，用 `(Get-FileHash .\rig-gateway-windows.zip -Algorithm SHA256).Hash` 对照摘要后解压。发布包内附带 `manifest.sha256` 供安装器逐文件校验；源码检出没有该文件时跳过逐文件校验，以 ZIP 摘要为完整性边界。

## 开发与许可

在仓库根目录运行 `python -m pytest tests -q`。Windows 面板测试使用 `powershell -NoProfile -STA -ExecutionPolicy Bypass -File tests/test_operator_panel.ps1`。发布包清单由 `python deploy/New-PackageManifest.py .` 生成，CI 在 `main` 推送、PR 及版本标签发布时都会先完成校验再打包。

服务端使用 Python MCP SDK。工具设计参考 `dddabtc/winremote-mcp` 及其致谢的 `CursorTouch/Windows-MCP`，操作技能与验证器源自 `ClimbHillTmr/remote-win-mcp`。旧工具名可使用 `--profile vendor` 验证。[MIT 许可证](LICENSE)
