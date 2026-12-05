# Windows 单机配置与验收

这里的单机指 **Windows t聊、Hub 和 Agent 在同一台 Windows 10/11 x64 电脑上**，并由当前 Windows 用户使用。Hub 固定使用 `http://127.0.0.1:8765`。手机二维码、Mac Hub、局域网地址和 Relay 均不参与这条连接。

## 当前可用内容

本分支提供 Windows 源码、构建脚本与本机邀请流程。发布状态以[实施状态](IMPLEMENTATION_STATUS.md)为准。未通过原生安装和真实 Agent 收发验收的包不列入 Windows 下载入口，源码 ZIP 也不是安装包。

0.1.5 候选包已通过 [Windows Server 2022 自动化验收](https://github.com/2161825991-dot/tliao-desktop-private/actions/runs/47502538530)，只在该构建的临时产物里保留。它没有发布到 Releases，也不代表 Windows 10/11 里的真实 Agent 已经能收发。

## 安装后接入

1. 启动 Windows t聊，等待本地 Hub 正常。先在同一电脑的 PowerShell 核对健康接口：

   ```powershell
   Invoke-RestMethod -Uri 'http://127.0.0.1:8765/healthz' -TimeoutSec 5
   ```

   响应应包含 `ok: true`、`hub: agent-hub-local`。若此步失败，先处理桌面 Hub 启动问题。
2. 在当前 Windows 用户下安装并登录所选 Agent 的 CLI（OpenClaw、Codex、Claude Code 或 Hermes）。例如选 Codex 时，在同一个 PowerShell 运行 `Get-Command codex` 和 `codex --version`；两条命令都成功后，先确认 Codex 在这台电脑上能独立回复。Node 或 Python 依赖以所选 CLI 和邀请脚本的提示为准。
3. 在 Windows t聊 点击 **Agent 管理 → 添加 Agent**，选择 CLI 对应类型。“Agent 运行位置”保持 **这台电脑（本机）**。
4. 点击 **生成邀请 → 在 Windows 接入 → 复制 Windows 命令**。在同一台电脑的 PowerShell 运行整条命令。首次引导需要能访问 GitHub 的已签名脚本。
5. 回到 Windows t聊 批准连接。Agent 完成验证并显示在线后，发一条测试消息，确认收到回复。

## 配置值与文件

| 项目 | 取值 |
| --- | --- |
| `hub_url` | `http://127.0.0.1:8765` |
| `hub_urls` | `http://127.0.0.1:8765`，本机邀请只下发这一项 |
| Agent 类型 | 与本机已安装的 CLI 一致 |
| Agent ID、设备凭据 | 由 Hub 在认领时生成或返回，随后由安装脚本写入 |
| 远程 Agent 开关 | 单机使用可保持关闭 |
| t聊 日志目录 | `%LOCALAPPDATA%\com.tliao.desktop\t聊\logs` |
| 连接器配置与日志 | `%USERPROFILE%\.agent-hub\<AgentId>\agenthub.json` 与 `connector-error.log`，打开文件仅用于本机定位 |

正常安装无需手填地址、ID 或凭据。若已安装的旧连接器仍指向旧 Mac 或局域网地址，先保留原配置与历史，再从当前 Windows Hub 生成本机邀请。由本机邀请接入过的 Agent 使用“重新配对”时保留本机连接范围。

## 故障处理

| 首个失败点 | 处理方式 |
| --- | --- |
| `/healthz` 失败 | 在桌面状态卡打开日志，找 `hub-sidecar.log` 的首条错误；用 `Get-NetTCPConnection -LocalPort 8765 -State Listen` 查看端口和占用 PID。不要关闭不认识的进程，不要删除数据库或凭据。 |
| GitHub 下载成功，邀请打不开 | 先核对命令来自这台电脑刚生成的“本机”邀请，再检查 `/healthz`。其他电脑执行这条命令时，`127.0.0.1` 会指向那台电脑自身。 |
| 脚本或签名校验失败 | 停止执行，核对安装包来源与版本，重新生成邀请。向维护人员提供校验错误首行。 |
| 请求已提交但离线 | 先在 t聊 批准。批准后查看 `connector-error.log`，确认 CLI 在同一 Windows 用户下能启动并已登录。 |
| 已在线但没有回复 | 用一条新测试消息定位是否卡在 Agent 执行。记录时间、Agent 类型及首条错误。 |

报障附上 Windows 版本、安装包名称、Hub 健康结果、失败步骤和脱敏错误。邀请链接、Token 和完整 `agenthub.json` 留在本机。

## 接手人如何构建和交付

从本仓库的 **`windows/x64-shell`** 分支构建。使用原生 Windows x64、Python 3.12 x64、Node.js 22、Rust MSVC、Visual Studio C++ 构建工具和 WebView2。首次构建先克隆源码：

```powershell
git clone --branch windows/x64-shell --single-branch https://github.com/2161825991-dot/tliao-desktop-private.git tliao-windows
Set-Location tliao-windows
```

已有该分支的源码时，进入仓库根目录。以下命令同样在仓库根目录执行：

```powershell
git branch --show-current
npm --prefix desktop ci
./desktop/scripts/build-windows-sidecar.ps1
./build/windows/venv/Scripts/python.exe -m unittest tests.test_windows_single_host -v
cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml --features qa -- --test-threads=1
npm --prefix desktop run desktop:build:windows
```

NSIS 安装包位于 `desktop/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/`。构建会校验并固定连接器发布的 Git 提交与签名清单。下载脚本和 Hub 内置校验值属于同一个发布。

### 最终验收与发布

1. 在 Windows 10/11 x64 的测试账户安装同一个候选安装包，记录 Windows 版本、安装包 SHA-256（`Get-FileHash -Algorithm SHA256 <安装包路径>`）和源码提交。保持“允许其他电脑的 Agent 连接”关闭。
2. 按上面的安装步骤完成本机邀请、批准和验证。在 t聊 向 Agent 发送带本次唯一短语的消息，确认同一会话显示真实 CLI 的回复及短语。不要用预设回复、测试 API 或在线状态代替这一步。
3. 彻底退出并重新启动 t聊，确认原会话和回复还在；等 Agent 重新在线后，再发送一条不同短语，确认再次收到回复且第一条没有重复。记录 Agent 类型与 CLI 版本、首轮和重启后两次结果。截图或日志不得包含邀请、账号凭据和真实用户聊天。
4. 只有上面通过才发布。GitHub Windows 下载入口只指向一个当前验收的 x64 安装包；配置和排障指向本页，SHA-256 放在发布正文，不再拆成下载件。先核对新资产能下载且 SHA-256 匹配，再处理已确认的旧 **Windows 桌面**下载入口；保留 Mac、Android、连接器及 Git 历史。无 Authenticode 的版本仍须标记未签名内测，不称为正式签名发行。
