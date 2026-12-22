# 使用说明：经 AweSun 部署、启动与重启

本指南描述当前实际采用的流程：**AweSun 负责首次上传、桌面启动及故障恢复；rig-gateway 启动后，MCP 客户端通过私有网络直接连接它。** AweSun 文件传输不是 rig-gateway 的工具。目标机不需要安装 Git。

以下 `C:\approved\gateway`、`<TAILNET_IP>`、`<PORT>` 均为示例或占位符，不代表任何实际设备。本文针对工业真机 `DESKTOP-AE2K3NN`。该机的 site policy 是：`RIG_SANDBOX_ROOT` 和所有 MCP 远端写入必须落在获准的 TestSim（或“测试软件”）目录内，不能是 Desktop 根；程序安装目录、日志和备份按机主批准的位置放置，不必放进沙箱目录（下文示例放在 TestSim 下）。端口须未被占用。真实设备名、地址、凭据及启动预设应保留在私有配置中；不要提交到公开仓库。`.gitignore` 只是防误加保护，`git add -f` 仍能绕过它。

## 1. 准备两条通道

- 控制端：可用的 AweSun 客户端及已授权的文件、桌面会话。若通过本地 REST/MCP 操作，分别确认 file 和 desktop 插件状态为 `success`；连接请求成功不等于会话可用。凭据仅在本地配置，不放入脚本或日志。
- 目标端：Windows PowerShell 5.1、Python 3.10 或更新版本（自动绕过 `WindowsApps` 商店空壳别名）。安装 `mcp`、`psutil`；需要截图或键盘输入时另装 `pillow`、`pyautogui`。统一安装器遇到跨机复制或损坏的 `.venv` 会自动清理并在本地重建。
- 离线工控目标机：可先在联网机运行 `Setup-Host.cmd -Action Bundle`，自动生成 `wheelhouse\*.whl` 完整离线依赖与 `manifest.sha256`；随包上传至目标机后，`Setup-Host.cmd -Offline` 与 `Deploy-OnRig.ps1` 均会自动从 `wheelhouse\` 零网络安装。
- 网络与防火墙：两端加入同一私有网络，ACL 与 Windows 防火墙允许所选 TCP 端口（管理员终端可运行 `Setup-Host.cmd -Action Firewall` 自动配置仅放行 `100.64.0.0/10` 与 RFC1918 私网的入站规则，绝不向公网开放）。
- 桌面启动和按键工具需要已登录、可交互的 Windows 会话。登录欢迎页尚未完成时先等待；锁屏恢复依靠 AweSun/机主，rig-gateway 不能解锁。

## 2. 用 AweSun 上传部署文件

在机主批准的位置建立独立部署目录（本文示例放在 TestSim 下的 gateway 子目录），保留以下布局：

```text
C:\approved\gateway\
  Deploy-OnRig.ps1       <- 本仓库 deploy/Deploy-OnRig.ps1
  pyproject.toml
  rig_gateway\
    __init__.py
    context.py            <- 会话身份，host_status / health 依赖
    pathpolicy.py
    runtime.py            <- 运行清单，启动时写入
    server.py
  .venv\                <- 如使用，在目标机创建
  (沙箱目录)            <- -SandboxRoot 指定的批准目录，通常不在安装目录内
```

用 AweSun 文件插件上传；本地文件名与目标文件名保持一致。上传后列出目标父目录，核对文件名和字节数。**字节数只是初检**：发布包带有构建时生成的 `manifest.sha256`，随后运行 `-VerifyOnly` 按清单校验；源码检出没有清单时以发布 ZIP 的 `SHA256SUMS.txt` 为完整性边界。不要用 `-SkipVerify` 掩盖不匹配。

## 3. 创建启动包装器，通过 AweSun 执行

将以下示例保存为目标目录的 `start-gateway.cmd`，替换示例目录和端口，采用 CRLF 换行。它不重定向服务器输出，窗口需要保持打开。

```bat
@echo off
cd /d "C:\approved\gateway"
powershell -NoProfile -ExecutionPolicy Bypass -File ".\Deploy-OnRig.ps1" -Port <PORT>
echo GATEWAY_EXIT=%ERRORLEVEL%
pause
```

权限选择：

| PowerShell 部署参数 | 注册工具 | 行为 |
|---|---:|---|
| 不加权限开关 | 6 | 只读：健康检查（`health`）、主机状态、系统、进程、目录、文件读取 |
| `-EnableTier2` | 13 | 包含 Tier 1，并加截图与受沙箱约束的文件操作（须指定 `-SandboxRoot`） |
| `-EnableTier3` | 16 | 包含 Tier 2，并加命令执行与键盘输入（须指定 `-SandboxRoot`） |

`-EnableTier3` 是部署者明确授权的选择；包装脚本会设置 `RIG_ALLOW_TIER3=1` 并传 `--enable-tier3`。直接使用 Python CLI 启动时，必须自行同时设置环境变量和 CLI 开关。不要误以为部署包装器还要求额外手工设置一次环境变量。

`-BindIp <TAILNET_IP>` 可显式指定绑定地址。省略时脚本自动选择一个 `100.64.0.0/10` 地址；未找到则回退到 `127.0.0.1`，此时其他机器无法直连。默认端口为示例默认值 `8099`，可用 `-Port` 改变。

首次可以另建一个包装器，运行：

```bat
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\approved\gateway\Deploy-OnRig.ps1" -VerifyOnly
```

关闭 AweSun 文件通道，再打开桌面通道。启动顺序如下：

1. 截图确认桌面可操作，未处于登录过渡或模态对话框中。
2. 打开 Win+R，先查看当前输入框；Ctrl+A 清除历史项，粘贴 `start-gateway.cmd` 的完整路径。中文路径优先用剪贴板粘贴，逐字符输入可能损坏。
3. 截图确认落点正确，再按回车。长路径会横向滚动，显示不全不等于丢了前缀。
4. 等待控制台打印哈希校验、解释器、绑定地址、沙箱根目录及启动消息。
5. 从控制端完成下一节的 MCP 验证。按键接口返回成功、出现窗口、TCP 端口打开，都不足以证明服务已正常工作。

启动器和日志也要放在批准目录内。不要在 Win+R 中拼接复杂 `&` 命令；把逻辑写进包装器。不要将常驻服务器输出接到无人读取的管道，也不要在控制台拖选文本造成 QuickEdit 暂停。

## 4. MCP 客户端怎么连接

在支持远程 MCP 的客户端中选择 **streamable-HTTP**，URL 填：

```text
http://<TAILNET_IP>:<PORT>/mcp
```

连接后先调用 `host_status` 核对沙箱根，再调用 `system_info` 确认目标身份。需要确认“网关在哪个会话、以什么方式启动”时调用 `health`，或直接请求 `http://<TAILNET_IP>:<PORT>/healthz`（无需 MCP 握手）。部署脚本启动时会打印实际 URL 和客户端配置 JSON，并可用 `-ClientConfigOut <路径>` 写出，用实际绑定的端口生成客户端条目，避免手工填写后漂移。

协议客户端应执行 `initialize` → `notifications/initialized` → `tools/list` / `tools/call`，并按服务器响应携带 `mcp-session-id`。已有 MCP 客户端通常自行处理这些步骤。

若控制端设置了 HTTP 代理，给目标私有地址配置代理绕过；否则请求可能被代理接管。无需强制所有客户端使用裸 socket；关键是确保连接确实直达目标。

## 5. 验证与日常操作

- `tools/list` 应分别有 6 / 13 / 16 个工具，取决于启动权限。
- `host_status` 应返回实际沙箱策略；`system_info` 应返回目标系统信息。
- `host_status.identity` 的 `interactive` 必须与你的预期一致：需要截图或输入时应为 `true`，且 `session_id` 不为 0。`mode.scope` 为 `boot` 且 `interactive=false` 时，桌面类工具会以 `SESSION_NOT_INTERACTIVE` 拒绝。
- Tier-2 验证：在 `host_status` 返回的沙箱根下，以**完整绝对路径**写入一个唯一命名的文本文件、读回核对、再删除该测试文件。相对路径按进程工作目录解析，并非按沙箱根解析。
- Tier-3 验证：调用 `run_command` 执行只读命令 `hostname`，检查返回码与输出。仅列出工具不证明环境门禁已经放行。
- 在控制端仓库根目录运行 `python .\skills\rig-remote-ops\scripts\verify_endpoint.py --host <TAILNET_IP> --port <PORT> --auth none --tier 1 --expect-hostname <目标机名>`。将 `--tier` 改成实际启用的 1、2 或 3。

文件能力的实际边界：

| 工具/通道 | 用法和限制 |
|---|---|
| `write_file(path, content, encoding="utf-8")` | 写文本，目标必须在沙箱内。`encoding` 是 Python 文本编码，**不支持 base64 二进制解码**。覆盖须同时传 `overwrite=True` 且服务器环境有 `RIG_ALLOW_OVERWRITE=1`。 |
| `read_file(path, encoding="binary")` | 读取目标机文件并返回 base64；文本默认 UTF-8。 |
| `transfer_in(local_path, remote_path)` | 两个路径都在目标机磁盘上；读取源文件，复制到沙箱内。 |
| `transfer_out(remote_path, local_path)` | 同样是目标机内部复制；**目标也必须在沙箱内**，不会把文件下载到控制端。 |
| AweSun 文件传输 | 上传/下载 ZIP、DLL 等二进制文件；先核对远端落点，再校验 SHA-256。上传库文件与加载/执行库文件是两回事。 |

Tier-3 的 `run_command` 不受文件工具沙箱约束；`type_text`、`press_keys` 操作当前前台窗口。文件工具的沙箱保证不适用于任意命令执行。直接文件写入和命令生成的产物都应遵守机主批准的目录范围。

## 6. 停止、重启与自启动

推荐使用统一安装器。它只注册一个 `rig-gateway` 任务，通过 `Run-Task.ps1` 启动，日志写入部署目录的 `startup-logs`，并把 `RIG_SANDBOX_ROOT` 和 Tier 3 第二把钥匙带进服务进程。

| 模式 | 触发时机和账户 | 适用场景 |
|---|---|---|
| `-Mode Logon`（默认） | 当前用户登录后，以其交互令牌运行 | 需要活动桌面的截图、输入和当前用户打印机 |
| `-Mode Startup` | 系统启动后，以 SYSTEM 运行。安装需要提升权限 | 无人登录时的后台诊断；**没有交互桌面和用户级打印机** |

以登录启动、只读工具为例，将 `<PRIVATE_IP>` 替换为本机私网 IPv4 地址：

```powershell
.\Setup-Host.cmd -BindIp '<PRIVATE_IP>' -Port 8099 -Tier 1 -Mode Logon
.\Setup-Host.cmd -Action Status
.\Doctor.cmd
```

已有部署时，同一条 `Setup-Host.cmd` 执行带备份和失败回滚的升级；旧 `rig-gateway-user` / `rig-gateway-logon` 任务会被迁移并移除。需要写文件或截图时使用 `-Tier 2 -SandboxRoot '<批准目录>'`；Tier 3 还需 `-AllowTier3`。`-NoTailscale` 可改用局域网或其他 VPN。

卸载本安装器注册的任务：

```powershell
.\Setup-Host.cmd -Action Uninstall
```

任务被停止或需要人工重启时，用 AweSun 截图确认当前会话，只处理确认属于 rig-gateway 的进程；不要批量结束所有 Python 进程。旧版本的 `Manage-Autostart.ps1`、`Install-OneClick.ps1`、`Run-AtLogon.ps1` 和 `Start-RigGateway.ps1` 已移到 `deploy/legacy/`，仅作参考，不再用于新部署。

## 7. 常见问题

| 症状 | 检查与处理 |
|---|---|
| AweSun 请求成功但文件不在 | 列父目录确认实际文件名/大小；传输启动不等于完成。 |
| file 插件失败、desktop 正常 | 分别诊断；只恢复失败的通道，不打断别人正在使用的会话。 |
| 空白截图/登录欢迎页 | 等待桌面恢复后再输入；不要向不可确认的窗口盲发启动命令。 |
| 连接被拒绝 | 服务未监听、启动退出或绑定地址/端口不正确；先看目标控制台。 |
| TCP 通但 MCP 超时 | 检查输出管道、QuickEdit、服务器异常及代理；不能只凭端口判成功。 |
| `Address already in use` | 确认占用者；不要反复启动第二个实例占同一端口。 |
| 哈希不匹配 | 停止部署，核对源码版本与上传完整性，不能跳过校验后继续宣布成功。 |
| 文件写入被拒绝 | 核对完整绝对路径是否在实际沙箱内，以及覆盖的两项授权。 |
