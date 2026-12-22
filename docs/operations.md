# Windows Rig MCP 操作手册

[简体中文首页](../README.md) · [English](operations.en.md) · [AI 验收提示词](ai-connect.md)

**目标机**运行网关，**控制端**运行 MCP 客户端。在交接一次部署时，记录目标机的 Windows 主机名、监听 IP、TCP 端口、预期权限级别和已批准的写入目录。主机名用来核对身份，IP 和端口用来连接。连接已有服务时先使用这份记录。

## 真机操作面板

在目标机根目录双击 `Open-Panel.cmd`（或把 [operator-panel 文件夹](../deploy/operator-panel)中的三个文件放在同一目录双击其中的 `Open-Panel.cmd`）。当前部署使用唯一的 `rig-gateway` 任务和部署目录中的 `deployment.json`。面板从任务读取地址、端口和 Tier，从清单读取版本，从 `rig-connection.json` 生成一键 `rig1:` 连接码，并兼容旧的 `rig-gateway-user` 登录任务。只有前台进程、没有计划任务的部署会显示网关控制不可用。

- **复制地址 / 复制连接码**分别将 `http://<IP>:<Port>/mcp` 或 `rig1:` 连接码写入剪贴板，方便直接传给控制端 `Setup-Client.cmd`。
- **启动连接**会启动已有网关任务。面板显示实际配置的 URL、任务状态和端口监听状态。启动后点“刷新状态”，再从控制端验收 MCP。
- **启动 Tailscale** 会按需启动已安装的 Windows 服务并请求连接。需要登录时，在真机完成登录。同机回环、可达的受信局域网或其他 VPN 都可以不用 Tailscale。若网关只监听 Tailscale IP，当前 URL 就需要这条网络。
- **启用 / 关闭启动**按当前任务类型切换登录或开机触发器。同一部署只保留一个 `rig-gateway` 任务；旧 `rig-gateway-logon` 仅作为兼容状态显示。修改触发器需要任务管理权限。打开面板只读取状态。

## 远程接入

1. **准备网络。** 同机用回环地址，受信局域网或已有 VPN 用目标机的私网地址。使用 Tailscale 时，在目标机和每台控制端分别登录。自己的设备用同一账号和私网；团队成员接受管理员在 **Users** 发出的邀请；外部用户接受 **Machines → 目标机 → Share** 发出的设备共享。用访问规则限定谁能访问该主机上的网关 TCP 端口。[邀请与共享的区别](https://tailscale.com/docs/reference/inviting-vs-sharing) · [共享步骤与所需角色](https://tailscale.com/docs/features/sharing)
2. **确认目标机监听地址。** 已运行的实例如果已绑定所需私网地址和端口，直接复用。若是刚完成首页的回环试用，在该试用窗口按 Ctrl+C，再运行下例。命令从已安装网关的仓库根目录执行。局域网部署可将第一行替换为实际私网 IPv4 的赋值。

   ```powershell
   $gatewayIP = tailscale ip -4
   $gatewayPort = 8099
   .\.venv\Scripts\rig-gateway.exe --transport streamable-http --host $gatewayIP --port $gatewayPort
   ```

3. **配置控制端。** 添加 Streamable HTTP 服务器，URL 填 `http://<目标机私网IP>:<实际端口>/mcp`。新控制电脑复用同一 URL。部署选择了其他端口时，客户端 URL、网络访问规则、验证命令都要使用实际值。
4. **从控制端验收。** 在控制端仓库根目录运行下例。脚本只需 Python 标准库。填写从目标机独立确认的完整机名。以下命令用于直连、无 HTTP 认证、预期 Tier 1 的服务。

   ```powershell
   $gatewayIP = Read-Host 'Gateway IP'
   $gatewayPort = Read-Host 'Gateway port'
   $expectedName = Read-Host 'Expected Windows hostname'
   python .\skills\rig-remote-ops\scripts\verify_endpoint.py --host $gatewayIP --port $gatewayPort --auth none --tier 1 --expect-hostname $expectedName
   ```

验证通过时，`tools/list` 与预期清单完全匹配，`system_info` 返回主机名和沙箱路径，`identity` 确认机名，退出码为 0。若已知部署为 Tier 2 或 3，使用相应的 `--tier`。仅知道 IP 时可以省略 `--expect-hostname`，记录「连接成功，身份待确认」。HTTPS、mTLS 或认证代理按已有客户端配置验证；仓库脚本直接使用 HTTP。

## 没有 Git 或无外网的目标机

1. **有网但无 Git 的目标机**：在控制端下载对应版本的 Release ZIP，记录版本与 `Get-FileHash -Algorithm SHA256` 得到的包哈希；传到目标机核对相同哈希后，解压到机主批准的独立目录（切勿直接解压在受保护桌面根；工业真机 `DESKTOP-AE2K3NN` 的 MCP 沙箱须使用批准的 TestSim 或“测试软件”目录，程序安装目录可与沙箱分离）。通过 AweSun 上传时，传输完成后先关闭文件通道，再打开桌面通道。
2. **无外网 / 内网隔离的新目标机（离线一键包）**：先在任意装有同版本架构 Python 3.10+ 的联网 Windows 电脑解压源码，运行 `Setup-Host.cmd -Action Bundle`。脚本会自动将 `setuptools`、`wheel` 与 `rig-gateway[all]` 全部运行及桌面依赖下载至 `wheelhouse\`，并生成 `manifest.sha256`。随后将整个目录打包拷入已预装 Python 3.10+ 的离线目标机，直接运行：

   ```powershell
   .\Setup-Host.cmd -Offline -NoTailscale -BindIp <目标机私网IP>
   ```

   安装器会自动重建目标机本地 `.venv`（即使源目录带了旧 `.venv` 也会自动清理重建），优先从 `wheelhouse\` 零网络安装并完成本机 MCP 验收。
3. **手工前台或清单独立校验**：也可按[手动前台首次连接](../README.md#手动前台首次连接)创建虚拟环境并前台运行（Ctrl+C 停止），升级时优先解压新版本运行 `Setup-Host.cmd`（自动备份、失败自动回滚）。发布包与离线包均附带 `manifest.sha256`，可在源码根目录单独执行逐文件完整性校验：

   ```powershell
   .\deploy\Deploy-OnRig.ps1 -Root $PWD.Path -VerifyOnly
   ```

若选择 `.\deploy\Deploy-OnRig.ps1` 前台启动，传入 `-Root $PWD.Path`、`-BindIp` 和实际 `-Port`（省略 `-VerifyOnly`）；存在 `wheelhouse\` 时它同样优先离线安装依赖。常规安装、升级和卸载优先使用 `Setup-Host.cmd`，由它统一管理唯一的 `rig-gateway` 任务和 `deployment.json`。

## 权限设置

| 预期级别 | 如何启动 | 验收与使用边界 |
|---|---|---|
| 1 · 6 个工具 | 默认 | 查看健康状态、主机、系统、进程、目录和文件。读取范围由服务账户决定。 |
| 2 · 13 个工具 | `--enable-tier2` | 新增写文件、目录操作、目标机内复制和截图。对文件工具开放写入前，在服务进程环境中设置 `RIG_SANDBOX_ROOT` 为已批准的绝对目录。 |
| 3 · 16 个工具 | `--enable-tier3` | 新增 `run_command`、`type_text`、`press_keys`。实际调用还要求服务端 `RIG_ALLOW_TIER3=1`（安装器需传 `-AllowTier3`）。Shell 继承服务账户的系统权限。 |

统一安装器和任务启动器都会拒绝未提供沙箱的 Tier 2/3，避免把安装目录误当沙箱。

- **文件。** 使用 `Setup-Host.cmd -Tier 2 -SandboxRoot '<批准目录>'` 时，安装器会把该目录写入任务环境；手动启动则设置 `RIG_SANDBOX_ROOT`。用 `host_status` 核对 `policy.sandbox_root`。调用文件工具时写完整路径。`write_file` 覆盖现有文件需调用方传 `overwrite=True` 且服务端设置 `RIG_ALLOW_OVERWRITE=1`。删除目录需显式传 `recursive=True`。`transfer_in` 和 `transfer_out` 都在目标机上复制，跨机器上传或下载二进制文件使用单独的文件传输通道。
- **桌面。** Tier 2/3 安装时统一安装器会自动安装 `.[all]` 桌面依赖（手动安装可运行 `.\.venv\Scripts\python.exe -m pip install -e ".[all]"`）。截图支持活动显示器，按键发往前台窗口，需要已登录、已解锁的交互桌面（默认 `-Mode Logon` 隐藏窗口任务保留完整交互桌面；`-Mode Startup` 开机任务运行于 Session 0，会以 `SESSION_NOT_INTERACTIVE` 拒绝桌面工具）。多人协作时由一人负责桌面输入。
- **多人授权。** 同一实例向连接者提供同一套工具。需要隔离权限时，用不同端口分别运行只读和操作员实例，并让网络规则仅向相应用户开放各自的端口。工业设备的轴运动、伺服参数变更和喷头操作须单独获得操作员授权。

## 故障排查

先在目标机双击 `Doctor.cmd`，或在控制端运行 `Doctor.cmd`（剪贴板有 `rig1:` 连接码或同目录有 `rig-connection.json` 时自动进入客户端诊断，也可显式传 `-Role Client -ConnectCode "<rig1:...>"`）。它按**任务、监听、Windows 防火墙、`/healthz`、MCP 工具清单与各客户端配置条目、最新日志**的顺序报告第一个失败层。

| 第一个失败的环节 | 到哪里查 |
|---|---|
| 目标机不可达 | 在控制端核对私网、目标地址和共享状态。Tailscale 可单独运行 `tailscale ping <目标机IP>` 检查路由。 |
| TCP 连接失败或超时 | 检查目标进程、监听地址、实际端口及 **Windows 防火墙**。新 Windows 电脑以普通用户安装后，若远端连接超时，在目标机用管理员终端执行一次 `Setup-Host.cmd -Action Firewall` 放行私网/Tailscale 入站 TCP。回环地址只能在目标机本机访问。 |
| TCP 已通，HTTP 超时或连接关闭 | 看目标端 `startup-logs\` 最新日志、控制台及代理配置（确保控制端本地 HTTP 代理绕过 `100.64.0.0/10` 及局域网私网 IP）。手工前台窗口切勿拖选文本触发 QuickEdit 冻结。 |
| HTTP 有响应，初始化或认证失败 | 核对 URL 的 `/mcp` 路径、Streamable HTTP 传输和服务端认证方式。 |
| `tools/list` 与预期不同 | 核对运行实例的启动参数、客户端连接的端口及预期权限（Codex / Claude / Cursor / Gemini / VS Code 条目不一致时重跑 `Setup-Client.cmd`），重新建立 MCP 会话。 |
| 主机名不符、沙箱未配置或截图失败 | 主机名不符时先停止高权限操作核实身份；文件操作前核对 `policy.sandbox_root`；截图或打印机不可用时检查 `host_status.identity.interactive` 是否为 `true`（避免误用 Session 0 开机任务）。 |

记录失败步骤、实际返回值和仍待核实的字段。完整工具名称与代理执行步骤见[操作技能](../skills/rig-remote-ops/SKILL.md)。
