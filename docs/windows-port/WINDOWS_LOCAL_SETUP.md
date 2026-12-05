# Windows 单机配置与验收

这里的单机指 **Windows t聊、Hub 和 Agent 在同一台 Windows 10/11 x64 电脑上**，并由当前 Windows 用户使用。Hub 固定使用 `http://127.0.0.1:8765`。手机二维码、Mac Hub、局域网地址和 Relay 均不参与这条连接。

## 当前可用内容

本分支提供 Windows 源码、构建脚本与本机邀请流程。Windows 原生安装和真实 Agent 收发仍待实测。源码 ZIP 是开发输入，用户下载只使用项目明确公布的 Windows 最终安装包。

## 安装后接入

1. 启动 Windows t聊，等待本地 Hub 正常。先在同一电脑的 PowerShell 核对健康接口：

   ```powershell
   Invoke-RestMethod -Uri 'http://127.0.0.1:8765/healthz' -TimeoutSec 5
   ```

   响应应包含 `ok: true`、`hub: agent-hub-local`。若此步失败，先处理桌面 Hub 启动问题。
2. 在当前 Windows 用户下安装并登录所选 Agent 的 CLI（OpenClaw、Codex、Claude Code 或 Hermes）。Node 或 Python 依赖以该 CLI 和邀请脚本的提示为准。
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
| 连接器配置与日志 | `%USERPROFILE%\.agent-hub\<AgentId>\agenthub.json` 与 `connector-error.log`，打开文件仅用于本机定位 |

正常安装无需手填地址、ID 或凭据。若已安装的旧连接器仍指向旧 Mac 或局域网地址，先保留原配置与历史，再从当前 Windows Hub 生成本机邀请。由本机邀请接入过的 Agent 使用“重新配对”时保留本机连接范围。

## 故障处理

| 首个失败点 | 处理方式 |
| --- | --- |
| `/healthz` 失败 | 在桌面状态卡打开日志，找 `hub-sidecar.log` 的首条错误。端口冲突时核对占用的程序，保留数据库与凭据。 |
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

验收时保持远程 Agent 开关关闭，并完成安装、Hub 健康、生成本机邀请、批准、真实 Agent 收发和重启后的重新联机。记录提交、安装包 SHA-256、Windows 版本和验收结果。通过后，GitHub Windows 下载入口只挂一个当前验收通过的 x64 安装包与本说明，SHA-256 写入发布说明。中间构建留在本机或 CI，未签名包按内测标注。
