# macOS 部署与 Gemini 手机端连接器（Tailscale Funnel + OAuth）

[简体中文首页](../README.md) · [English](macos-gemini-connector.en.md) · [操作手册](operations.md)

同一套 `rig-gateway` 代码可在 Windows 工控机与 macOS 主机（如 Apple Silicon Mac）上并列运行：Windows 端完整保留原有 4 个 `.cmd` 启动器、计划任务、私网防火墙规则与 `GetProcessTimes` 进程校验；macOS 端并列提供 4 个 `.command` 启动器、`launchd` 用户级常驻服务（`~/Library/LaunchAgents/com.rig-gateway.agent.plist`），以及面向公网/手机端的严格安全模式 `--profile mobile-safe`。

## 1. macOS 根目录四个入口

首次在 macOS 终端或 Finder 中使用（仓库检出已包含可执行权限与 LF 行尾）：

| 入口脚本 | 用途 | 常用命令示例 |
|---|---|---|
| `setup-host.command` | 安装、升级、查看状态、导出配对码/凭据、配置 Funnel、自检、卸载 | `./setup-host.command Install` / `Status` / `Export` / `Funnel` / `Doctor` / `Uninstall` |
| `setup-client.command` | 解析 `rig1:` 配对码（支持剪贴板 `pbpaste`）并写入本机客户端配置 | `./setup-client.command` 或 `./setup-client.command --connect-code "rig1:..." --client Gemini` |
| `open-panel.command` | 打开 macOS 原生状态面板（或 `--inspect` 输出 JSON 状态） | `./open-panel.command` 或 `./open-panel.command --inspect` |
| `doctor.command` | 按 `launchd`、监听端口、网络/Funnel、`/healthz`、MCP 握手与日志逐层自检 | `./doctor.command`（无本机部署且剪贴板有 `rig1:` 时自动切换客户端诊断） |

- **Python 3.10+ 与 `.venv` 自动探测**：自动按 `<root>/.venv/bin/python` → `$RIG_PYTHON` → `PATH` → Homebrew（`/opt/homebrew/bin`、`/usr/local/bin`）→ Conda（`/opt/anaconda3/bin/python`）→ Python 官方 Framework 顺序探测可用 Python 3.10+，自动跳过 macOS 系统自带的旧版 `/usr/bin/python3`（3.9），并在虚拟环境失效或迁移目录后自动重建 `.venv`。
- **防 PID 复用运行清单**：macOS 优先使用 `psutil` 记录进程启动纪元秒，无 `psutil` 时自动回退至 `LC_ALL=C TZ=UTC ps -p <pid> -o lstart=` 标准库解析，确保管理动作仅按 `runtime.json` 清单与端口停止自身托管进程。
- **网络默认绑定**：macOS 上网关默认仅监听本机回环 `127.0.0.1:8099`，无需改动系统防火墙；私网跨机直连可传 `--tailnet`（或 `--bind-ip <Tailscale-IPv4>`）复用同一套 `rig1:` 连接码。

## 2. `--profile mobile-safe` 安全边界（Fail-Closed）

面向手机端与公网反代时，**严禁暴露未鉴权的标准模式或 Tier 2/3 工具**。启用 `--profile mobile-safe` 后，服务端强制执行以下硬边界：

1. **强制鉴权（401 Fail-Closed）**：未携带有效 `Authorization: Bearer <token>` 或 OAuth 2.1 访问令牌的 `/mcp` 请求一律立即返回 `HTTP 401 Unauthorized` 并记入审计日志；启动时若未配置 OAuth 凭据或 `>=32` 位 Bearer 密钥，进程直接拒绝启动；非本机或非 Tailscale `*.ts.net` 的异常 `Host` 头以 `HTTP 421` 拦截。
2. **严格 5 工具只读/受控白名单**（硬性拒绝 `--enable-tier2` 与 `--enable-tier3`，不注册任意 Shell、写文件、删改目录、进程列表、目录遍历或键鼠截图工具）：
   - `host_status`：查看网关运行清单、会话与 `mobile-safe` 当前白名单策略。
   - `system_info`：查看主机 OS、CPU、内存、磁盘占用与运行时长。
   - `read_file`：**仅限读取 `allowed_read_roots` 白名单目录内的普通文件**，按路径分量严格校验，拦截相对路径、`../` 路径穿越、前缀碰撞（如 `/repo2`）及指向白名单外的符号链接（symlink）。
   - `run_checks`：**仅限对 `approved_repos` 预登记仓库别名运行 `pytest` 或 `ruff`**（`shell=False`，`--` 隔离参数，拦截任何 `-` 开头的 CLI 标志注入或跨目录路径）。
   - `run_approved_script`：**仅限执行 `approved_scripts` 中预登记绝对路径且实时 SHA-256 摘要完全一致的脚本**（文件被篡改 1 字节、变为符号链接或传入未授权参数均在启动子进程前直接拒绝）。
3. **强制本地 JSONL 审计日志**：每次工具调用与鉴权拒绝均原子追加写入 `~/.local/state/rig-gateway/audit.jsonl`（权限 `0600`），记录 `timestamp`、`event`、`tool`、`args_summary`（敏感字段自动脱敏）、`subject`（鉴权主体）与 `exit_code`；若审计日志写入失败，工具调用立即 fail-closed 拒绝执行。

## 3. Tailscale Funnel + OAuth 接入 Gemini 手机端连接器步骤

### 第一步：在 Mac 上以 `mobile-safe` 模式安装后台服务

在仓库根目录执行（按需通过 `--read-root` 与 `--approve-repo` 指定允许手机端只读查看与跑检查的目录）：

```bash
./setup-host.command Install \
  --profile mobile-safe \
  --port 8099 \
  --read-root "$HOME/GitHub/windows-rig-mcp/docs" \
  --approve-repo "windows-rig-mcp=$HOME/GitHub/windows-rig-mcp"
```

安装完成后：
- 服务仅在本地监听 `127.0.0.1:8099`，由 `launchd` 后台常驻。
- 自动在部署目录生成权限为 `0600` 的 `mobile-safe.json`（已被 `.gitignore` 忽略，切勿提交到 Git），内含自动生成的 `oauth.client_id`、`oauth.client_secret`、`oauth.approval_code` 与 `bearer_token`。
- 如需登记预批脚本，计算脚本 SHA-256（`shasum -a 256 /abs/path/script.py`）并写入 `mobile-safe.json` 的 `approved_scripts` 字段，随后执行 `./setup-host.command Upgrade` 生效。

### 第二步：开启仅限 `/mcp` 路径的 Tailscale Funnel

确认 Mac 已登录 Tailscale，且已在 Tailscale 管理后台启用 MagicDNS、HTTPS 证书与 Funnel 权限，然后执行一键辅助命令：

```bash
# 仅反代 /mcp（加 --with-oauth-discovery 可同步反代 /.well-known OAuth 元数据发现路径），绝不暴露根路径 / 或 SSH
./setup-host.command Funnel --with-oauth-discovery
```

- 该命令会自动校验当前部署必须为 `profile=mobile-safe` 且绑定在 `127.0.0.1`（若为标准无鉴权模式会直接拒绝开启公网 Funnel）。
- 核心反代命令等价于 `tailscale funnel --bg --set-path /mcp http://127.0.0.1:8099/mcp`。
- 查看状态：`./setup-host.command Funnel --funnel-status`；随时关闭公网暴露：`./setup-host.command Funnel --funnel-off`。

### 第三步：在 Gemini Web 添加自定义 MCP 连接器并在手机端使用

目前 Gemini 自定义 MCP 连接器需先在电脑浏览器完成首次绑定，绑定后同一 Google 账号登录的 **Gemini 手机端 App** 即可直接 `@` 调用：

1. 在 Mac 终端查看连接器配置摘要与 `0600` 密钥文件：
   ```bash
   ./setup-host.command Export
   ```
   打开输出的 `mobile-safe.json`，记录其中的 `oauth.client_id`、`oauth.client_secret` 与 `oauth.approval_code`。
2. 在桌面浏览器打开 **[https://gemini.google.com/customize/connectors](https://gemini.google.com/customize/connectors)**，点击右上角 **`+ Custom`**（添加自定义连接器）。
3. 在 **MCP server URL** 填入 Funnel 输出的完整 HTTPS `/mcp` 地址（即节点的 Tailscale MagicDNS HTTPS 域名加 `/mcp`）。
4. 展开 **Additional settings（其他设置）**：
   - 填入 `mobile-safe.json` 中的 **Client ID** 与 **Client Secret**。
   - （可选）点击 **Copy redirect URI**——`rig-gateway` 默认已内置放行 Google 官方 OAuth 回调地址前缀；若有额外回调地址，可加入 `mobile-safe.json` 的 `oauth.allowed_redirect_uris`。
5. 点击 **Next**，在弹出的 `Authorize rig-gateway` 授权页输入 `mobile-safe.json` 中的 **Operator Approval Code**（`oauth.approval_code`）并点击 **Approve Connection**，勾选确认框完成连接（内置 OAuth 2.1 强制校验 PKCE `S256`，且刷新令牌保持稳定不轮转，Mac 重启后无需重新绑定）。
6. 打开 **Gemini 手机端 App**（使用普通对话而非临时对话），输入 `@` 选择刚添加的连接器，即可安全查询 Mac 主机状态、只读浏览白名单文件或触发预设仓库的 `pytest` / `ruff` 检查。

### 第四步：本机验收与审计核查

```bash
./doctor.command
tail -n 20 ~/.local/state/rig-gateway/audit.jsonl
```
