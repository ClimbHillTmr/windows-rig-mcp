# Gateway 命令结果卡住：诊断与本地修复

2026-10-26，检查对象为 `D:\GitHub\rig-gateway`。用户报告文件读取可用而命令执行结果持续卡住。本次修复了服务端的 Windows 子进程输出等待缺陷和旧客户端超时参数兼容缺陷，并经用户授权完成 DESKTOP-AE2K3NN 上 gateway 换装、重启与远端命令复验。验证范围为 gateway 服务，不包含喷墨软件或硬件动作验收。

## 已观测证据

原 `run_command` 使用 `subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout_s)`。在本机 Windows / Python 3.12.14 上，用一个输出后休眠 4 秒的 Python 子进程，设置 `timeout_s=1`，实际经过 4.2 秒才收到 `TimeoutExpired`。

Python Windows 实现的超时分支先 `process.kill()`，随后不带超时地调用 `process.communicate()`。在 shell=True 下，杀掉的是 cmd.exe；仍持有输出管道句柄的后代进程会阻止 EOF。这解释了为什么命令已经超时，工具结果仍可能等待到后代退出，或无限期卡住。它是已复现的本地根因，尚不能直接认定为现役远端本次事故的唯一根因。

`inkjet_printing_sdk/_riggw.py::sh` 传递 `timeout`，而旧服务端签名只有 `timeout_s`。本机 MCP 2.3.0 的真实参数验证把 `{command: 'echo test', timeout: 2}` 转成 `{command: 'echo test', timeout_s: 60}`，静默丢弃旧参数。服务端现兼容两个名字，并拒绝两者冲突。

初次对 `http://100.69.227.111:8100/mcp` 发起新会话初始化，8 秒内未收到响应；该次初始化失败后没有执行后续工具调用。随后经用户授权使用 AweSun 恢复通道取证，确认主机 DESKTOP-AE2K3NN、Python 3.13.16、MCP 2.3.0、psutil 7.2.2，旧 server.py SHA256 为 `87b68a056d452d161ceb95e7aa3aa265fa15da5aaca7597ddf023fcfa04858f1`。后续新会话初始化、read_file 和最小 echo 恢复响应，因此“尚未取得现役版本”只适用于初次探测，不再代表当前状态。旧日志记录了 run_command 的 60 秒超时异常；远端桌面另观察到 cmd.exe 的 0xc0000142 启动错误，原因尚未识别。

## 修改

`rig_gateway/server.py` 改为临时文件捕获 stdout/stderr，并将 stdin 设为 DEVNULL。等待 shell 退出时不依赖管道 EOF；超时后只对本次命令的可观测进程树执行终止，回收等待预算为 1 秒。回执保留 command、returncode、stdout、stderr，增加 timed_out、timeout_s、elapsed_s、输出截断标志与清理范围。单流只读取最后最多 32,000 字节并返回最后 8,000 字符，非法编码字节以替换字符保留结果。

`tests/test_run_command.py` 新增 9 项测试，使用真实进程和独立 8 秒 watchdog，覆盖正常双流输出与非零退出、超时与部分输出、子进程清理、父进程退出而后台子进程仍持有句柄、stdin EOF、大量输出与非法字节、旧 timeout 参数、非法参数和 Tier 3 闸门。

README 新增命令超时语义说明；`deploy/Deploy-OnRig.ps1` 更新 server.py 的期望 SHA256 为 `6e8189f321f1033e2213910f04ac6d6a3198d657fc12978f230d856042ced92e`。工作区原有未提交修改保留，未执行 git 写操作。

## 验证结果

本机运行 `python -I -m unittest discover -s tests -v`：56 项通过，0 失败，39.233 秒。部署脚本列出的四份源码文件 SHA256 全部匹配；`git diff --check` 通过。

另启动独立的本地 loopback HTTP MCP 服务，使用真实 initialize、tools/list、tools/call 验证：旧参数 timeout=2 生效，休眠 30 秒的命令在 2.047 秒返回 timed_out=true、部分输出 PARTIAL、cleanup_pending_pids=[]；命令等待期间并发 read_file 在 0.047 秒返回；随后 echo AFTER_TIMEOUT 在 0.031 秒返回成功。测试只启动和关闭本次创建的本地 gateway。

## 限制与后续

成功返回只说明 shell 已退出，不证明后台应用健康。已脱离父进程、来不及被枚举的后代不在清理保证内。临时文件避免 EOF 等待，但运行中的输出仍占磁盘；长期后台服务应显式重定向到自己的受管理日志。该实现不是操作系统级硬实时截止保证，进程创建、系统调用和文件系统异常仍可能引入额外延迟。

初次阶段未重启远端 gateway；随后用户明确授权恢复、换装与复验，已完成以下远端闭环。全程未触及运动、喷印、头电或引擎接管，未执行 git 写操作。

## 远端换装与复验

2026-10-26 21:34–21:36（北京时间），通过恢复后的 rig-gateway 通道完成换装。远端根为 `C:\Users\admin\Desktop\TestSim\_rg_deploy_20261015`。仅替换 `rig_gateway/server.py`；`Deploy-OnRig.ps1` 采用远端原文件，只替换其中一处 server.py 哈希，未覆盖远端已有启动逻辑。部署脚本新 SHA256 为 `96b573ad655ffb3ab1a4d37eef647b1f0e35dc00e13469f5c1d2a0e8026ef217`。

原 server.py、Deploy-OnRig.ps1 和计划任务 XML 保存在远端 `rollback-command-timeout-20261026`。任务 `\rig-gateway` 的定义逐字节核对未变，仍通过 Run-Task.ps1 启动，使用 SYSTEM、Tier 3、100.69.227.111:8100 和原 TestSim 沙箱。

第一次 `schtasks /end` 和 `/run` 均返回 0，但旧 Python PID 2636 仍监听端口；新会话 tools/list 仍缺少 timeout 参数。因此撤回“初始化响应即证明更新已启动”的初步判断，该次初始化只证明旧服务仍活着。随后根据完整命令行、可执行文件路径及创建时间复核，仅终止确认属于旧 gateway 的 PID 2636、10196、8256，重新运行原任务。最终监听 PID 为 9680，venv 启动器 PID 为 12284，旧 PID 2636 已不存在。原始中间回执保留，最终结论以外部复验和 final-state 为准。

远端二进制读取的 server.py SHA256 与本地修复版完全一致：`6e8189f321f1033e2213910f04ac6d6a3198d657fc12978f230d856042ced92e`；tools/list 的运行时 schema 同时暴露 timeout_s 和 timeout。普通 echo 返回 0，服务端耗时 0.020 秒。使用旧参数 timeout=2 执行“输出 REMOTE_PARTIAL 后休眠 30 秒”的 Python 命令，服务端耗时 2.025 秒，客户端总耗时 2.782 秒，返回 timed_out=true、部分输出与 cleanup_pending_pids=[]。等待期间另一个 MCP 会话 read_file 返回成功，耗时 1.563 秒；随后 echo 返回 0，服务端耗时 0.016 秒。计划任务查询显示正在运行。

并发读取的结果证明本次请求在命令测试期间成功返回，但不证明读取延迟完全独立于同步命令处理。cmd.exe 0xc0000142 的系统层原因未识别；当前恢复和复验通过不能推导整台 Windows 的所有进程启动问题已永久消除。

机器可读证据保存在 [远端复验结果](evidence/gateway-recovery-20261026/gateway-remote-verification.json)、[最终进程及哈希](evidence/gateway-recovery-20261026/gateway-final-state.json)、[原始换装回执](evidence/gateway-recovery-20261026/gateway-patch-receipt.json) 和 [精确重启回执](evidence/gateway-recovery-20261026/gateway-exact-restart.json)。远端沙箱另保存 `gateway-external-verification-20261026.json`。
