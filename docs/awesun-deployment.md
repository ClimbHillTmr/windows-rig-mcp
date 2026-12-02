# 使用说明：经 AweSun 部署、启动与重启

本指南描述当前实际采用的流程：**AweSun 负责首次上传、桌面启动及故障恢复；rig-gateway 启动后，MCP 客户端通过私有网络直接连接它。** AweSun 文件传输不是 rig-gateway 的工具。目标机不需要安装 Git。

以下 `C:\approved\gateway`、`<TAILNET_IP>`、`<PORT>` 均为示例或占位符，不代表任何实际设备。现场工业设备的部署目录、文件和日志须在获准的 TestSim（或“测试软件”）目录内，端口须未被占用。真实设备名、地址、凭据及启动预设应保留在私有配置中；不要提交到公开仓库。`.gitignore` 只是防误加保护，`git add -f` 仍能绕过它。

## 1. 准备两条通道

- 控制端：可用的 AweSun 客户端及已授权的文件、桌面会话。若通过本地 REST/MCP 操作，分别确认 file 和 desktop 插件状态为 `success`；连接请求成功不等于会话可用。凭据仅在本地配置，不放入脚本或日志。
- 目标端：Windows PowerShell 5.1、Python 3.10 或更新版本。安装 `mcp`、`psutil`；需要截图或键盘输入时另装 `pillow`、`pyautogui`。建议在目标部署目录创建自己的虚拟环境，不要从别的机器复制 `.venv`。
- 网络：两端加入同一私有网络，ACL/防火墙允许所选 TCP 端口。不要向公网开放此服务；服务本身没有认证。实际允许谁访问，应由私有网络 ACL 或前置认证代理决定。
- 桌面启动和按键工具需要已登录、可交互的 Windows 会话。登录欢迎页尚未完成时先等待；锁屏恢复依靠 AweSun/机主，rig-gateway 不能解锁。

部署脚本检查 `mcp`、`psutil`，缺少时会尝试用 pip 安装；离线目标应提前准备依赖。脚本优先使用部署根目录的 `.venv\Scripts\python.exe`，最后尝试 PATH 上的 `python`。截图/键盘依赖应提前安装好。

## 2. 用 AweSun 上传部署文件

在目标的批准目录下建立独立部署目录（例如 TestSim 下的 gateway 子目录），保留以下布局：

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
  sandbox\              <- 脚本启动时自动创建
```

用 AweSun 文件插件上传；本地文件名与目标文件名保持一致。上传后列出目标父目录，核对文件名和字节数。**字节数只是初检**：随后运行 `-VerifyOnly`，逐个校验脚本中记录的 SHA-256。若源码变更，发布者必须同步更新部署脚本的预期哈希；不要用 `-SkipVerify` 掩盖不匹配。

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
| 不加权限开关 | 5 | 只读：状态、系统、进程、目录、文件读取 |
| `-EnableTier2` | 12 | 加截图与受沙箱约束的文件操作 |
| `-EnableTier3` | 15 | 包含 Tier-2，并加命令执行与键盘输入 |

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

## 6. 停止与重启：依靠 AweSun 恢复

当前是**前台常驻进程**，不是自动恢复的 Windows 服务。

1. 用 AweSun 截图找到本次 rig-gateway 控制台，确认标题/启动信息，向该窗口发送 Ctrl+C。
2. 确认对应服务已停止。端口若仍被占用，查出监听进程及其命令行，确认确实属于 rig-gateway 后才处理；不要批量结束所有 Python 进程。
3. 若更新代码，用 AweSun 上传到独立版本目录并校验 SHA-256；保留旧目录用于回退。
4. 用 AweSun Win+R 重新运行对应的 `start-gateway.cmd`。每次启动都重新明确权限和端口；旧进程的内存状态不会随磁盘文件更新。
5. MCP 客户端重新连接并建立新会话，重新核对工具集合、沙箱根及真实工具调用。

### 可选的计划任务

将 `deploy/Manage-Autostart.ps1` 和 `deploy/Run-Task.ps1` 放入上面的部署根目录，与 `Deploy-OnRig.ps1` 同级。在目标端 PowerShell 中切换到此目录，先完成 `-VerifyOnly` 校验。如果手工实例仍在运行，先用 Ctrl+C 停止该实例。

| 模式 | 触发时机和账户 | 适用场景 |
|---|---|---|
| `-Mode Logon` | 当前用户登录后，以其交互令牌运行 | 需要活动桌面的截图、输入和当前用户打印机 |
| `-Mode Startup`（默认） | 系统启动后，以 SYSTEM 运行。安装需要提升权限 | 无人登录时的后台诊断；**没有交互桌面和用户级打印机** |

**同一部署只应存在一套自启任务。** 开机任务和登录任务会争抢同一个端口，且开机任务总是先启动——结果是网关悄悄运行在 session 0。安装器会检测指向同一端口和部署目录的其他 `rig-gateway*` 任务：默认拒绝安装，传 `-Force` 才会停用它们。切换模式前先 `-Action Status` 查看所有相关任务。

以登录启动、只读工具为例，将 `<TAILNET_IP>` 替换为本机私网 IPv4 地址。以下命令在安装后立即请求启动：

```powershell
.\Manage-Autostart.ps1 -Action Install -Mode Logon -Root $PWD.Path -BindIp '<TAILNET_IP>' -Port 8099 -Tier 1 -StartNow
.\Manage-Autostart.ps1 -Action Status
```

省略 `-StartNow` 会等到下次触发。手工启动已注册的任务用 `-Action Start -Port 8099`，自定义端口时填写安装时的端口。启动器最多等待绑定地址五分钟，输出写入部署目录的 `startup-logs`。确认 MCP 可用仍要从控制端完成第 5 节验证。

**一键安装。** 将 `Install-OneClick.cmd` 和 `Install-OneClick.ps1` 也放入同一部署目录。一键入口使用默认的 Startup / SYSTEM 模式。此模式要求部署脚本和解释器所在目录仅可由受信管理员写入。在管理员 PowerShell 中运行 `.\Install-OneClick.cmd`。按提示确认绑定地址、端口和 Tier。安装器将本机设置保存在同目录的 `oneclick.settings.psd1`；已有的 `oneclick.settings.ps1` 将作为数据读取。安装后可通过 `-Action Start` 启动，或等待下次开机。需要交互桌面时使用上面的显式 Logon 命令。

卸载本安装器注册的任务：

```powershell
.\Manage-Autostart.ps1 -Action Uninstall
```

若安装时指定了 `-TaskName`，查询、启动和卸载时都传入相同名称。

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
