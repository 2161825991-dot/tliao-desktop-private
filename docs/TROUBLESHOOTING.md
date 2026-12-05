# t聊常见故障与处理

适用于当前内测版本。排查前记下出问题的设备、版本和第一条报错。下载和版本状态见[当前基线](README.md#当前基线)。已有聊天记录或配对的设备优先覆盖更新，先保留原安装和数据。

## 邀请命令和二维码怎么选

| 你在连接什么 | 从哪里开始 |
| --- | --- |
| Hub 和 Agent 都在同一台 Windows | 选“这台电脑（本机）”，在同一台 Windows 执行邀请。检查地址 `127.0.0.1:8765`。[单机配置与验收](windows-port/WINDOWS_LOCAL_SETUP.md) |
| Windows 上的 OpenClaw、Codex、Claude Code 或 Hermes 要接入 Mac | Mac **Agent 管理 → 添加 Agent → 生成邀请 → 在 Windows 接入**，将 PowerShell 命令交给目标 Windows 电脑运行，再回 Mac 批准。接入走可信局域网或可达的 Tailscale 网络。[Windows 下载后排查](#windows-下载后连不上-mac) |
| Android 手机要绑定这台 Mac | Mac **设置 → 连接手机 → 连接新手机**，手机在 t聊 内扫码，然后在 Mac 核对六位码并确认。二维码有效期为 5 分钟，生成和配对需要内测 Relay 可用。[手机二维码排查](#手机配对二维码) |

## Windows 下载后连不上 Mac

先确认下载了什么。Mac ARM64 的 `.dmg` 用在 Hub 所在的 Mac 上。GitHub 的 `Source code.zip` 与历史 Windows 交接 ZIP 是源码或移植资料。Windows 原生桌面 App 仍在移植阶段，当前可联调的是 Windows Agent 连接器。即使 GitHub 下载成功，Windows 也要能访问邀请里的 Mac 私网地址，才能完成接入。

1. 将运行 Hub 的 Mac 升级到 0.1.4，打开 t聊，确认本地 Hub 正常运行。
2. 在 Mac 打开 **Agent 管理 → 添加 Agent**，选择 Windows 上已经安装的 Agent 类型。生成邀请后展开 **在 Windows 接入**，复制新的 PowerShell 命令。
3. 在能访问该 Mac 的 Windows 电脑上运行。Windows 与 Mac 可以使用同一可信局域网，或使用两端都能访问的 Tailscale 网络。
4. Windows 显示连接请求已发送后，回到 Mac 批准。看到 Agent 在线后，发送一条测试消息并确认回复。

| 卡在哪一步 | 怎么处理 |
| --- | --- |
| Windows 只下载或解压了文件 | 保留原文件，在 Mac 0.1.4 中新建邀请，从“在 Windows 接入”复制完整命令到 Windows PowerShell。下载 GitHub 文件这一步不会创建配对。 |
| Mac 显示 Hub 启动失败，或本机健康检查不通 | 先恢复 Mac Hub。此时 Windows 邀请和手机二维码都可能无法使用。[Mac Hub 排查](#mac-打不开或-hub-启动失败) |
| 邀请地址里是 `localhost` 或 `127.0.0.1` | 这是执行命令的电脑自己。到 Mac 设置中确认已允许其他电脑接入 Agent，再生成带 Mac 私网地址的新邀请。 |
| `无法读取邀请` 或连接超时 | 先看下面的 TCP 和健康检查。检查 Mac 是否在运行、两台电脑能否互访，以及 Mac 防火墙是否允许可信私网访问邀请端口。访客 Wi-Fi 常会隔离设备。用 Tailscale 地址时，确认 Windows 能访问对应 Tailnet。 |
| `t聊 bootstrap checksum mismatch` 或“邀请与签名发布清单不一致” | 旧桌面包遇到过这个问题。升级 Mac Hub 到 0.1.4，重新生成邀请，在 Windows 运行新复制的命令。新版仍报错时保留完整错误文字，并记录 Mac 版本。校验失败时停止安装，交给维护人员核对发布内容。 |
| 邀请过期、无效或已使用 | 在 Mac 生成当前目标 Agent 的新邀请。已有 Agent 需要恢复时，优先从原 Agent 条目进入修复或重新配对。 |
| 找不到 Node、Python 或 Agent 运行环境 | 在运行邀请的同一个 Windows 用户下确认所选 Agent 和脚本提示的依赖可启动。安装依赖后重新打开 PowerShell，再重试。 |
| 已发送请求，列表里仍显示待批准 | 在 Mac 的 Agent 管理页核对设备、Agent 类型并批准。批准后仍离线时，查看 Windows 连接器是否持续运行。 |
| 已批准，离线或收不到回复 | 先确认 Windows 到 Hub 的健康检查正常。从该 Agent 的本机安装目录查看 `connector-error.log` 中最新一条错误。Windows 端 Agent CLI 能运行后，再测试一条消息。 |

### 在 Windows 上检查网络

只填邀请里的 **协议、主机和端口**。下面的地址是示例，替换为你自己的 Mac 私网地址和端口。邀请路径和邀请码留在原命令里。

```powershell
$hub = [uri]"http://192.168.1.20:8765"
Test-NetConnection -ComputerName $hub.DnsSafeHost -Port $hub.Port
Invoke-RestMethod -Uri ([uri]::new($hub, "/healthz")) -TimeoutSec 5
```

- `TcpTestSucceeded=False` 时，优先检查网段、Tailscale、Mac 防火墙和 Hub 是否正在监听邀请里的地址。
- TCP 成功，但健康请求报错或没有返回 `ok: true`、`hub: agent-hub-local` 时，核对地址和端口，记录 HTTP 错误。连通与健康都通过后，再排查邀请、凭据和批准状态。
- 已安装的 Agent 可以使用连接器仓库中对应签名版本的 `validate-agenthub-windows.ps1` 做检查。首次运行使用默认只读方式，查看 `hub_reachable`、`credential_valid`、`runtime_found` 和 `connector_running`。多个实例时使用 `-AgentId` 指定。操作入口见[分发与接入文档](../GITHUB_DISTRIBUTION.md#windows-接入检查)。

## Mac 打不开或 Hub 启动失败

- **DMG 无法打开或 macOS 提示无法验证。** 从 GitHub 对应版本重新下载，对照[版本基线](README.md#当前基线)核对文件名和 SHA-256。内测包尚未公证，系统提示与 Hub 启动报错要分开记录。
- **一直显示“正在启动”或“身份未验证”。** 先确认只开了一个桌面版本，点“彻底退出”后重新打开当前构建。仍失败时，从故障卡片“打开日志”或设置的“数据与日志”查看 `hub-sidecar.log` 最近的错误。
- **钥匙串弹窗要求密码。** 查清请求来源和钥匙串名称。确认请求来自自己刚打开的可信 t聊 构建时，按 macOS 提示解锁“登录”钥匙串，通常使用 Mac 登录密码。遇到不认识的来源先拒绝并记录名称。
- **端口被占用或身份检查失败。** 先确认旧版 t聊 或旧 Hub 是否还在运行，只退出自己可识别的旧实例，再重试。保留数据库与钥匙串，遇到未知占用时交给维护人员定位。
- **日志显示“检测到调试环境，软件已锁定”。** 桌面界面可能已经打开，Hub 进程仍会退出。Mac 0.1.5 源码修复了其他进程命令行误触发的情况。对照桌面设置里的版本，并复查 `http://127.0.0.1:8765/healthz`。新构建继续报错时，提供 `hub-sidecar.log` 最近的错误首行和时间。
- **日志出现“私网监听启动失败”及“保留本机服务”。** Mac 0.1.5 会继续运行本机 Hub，不清除远程 Agent 偏好、不改绑到公网。先复查本机健康接口；需要跨电脑接入时，再确认原私网网卡已连接、Agent 端口无冲突，然后从设置重启 Hub。偏好开关开启不代表私网已监听；以 Hub 日志与目标电脑的连通性检查为准。手机二维码仍取决于 Relay，不使用这个私网端口。

## 手机配对二维码

1. 等 Mac t聊 的 Hub 显示运行正常。进入 **设置 → 连接手机 → 连接新手机**。
2. 在已登录的 Android t聊 打开 **设置 → 连接桌面 t聊**，用应用内相机扫描 Mac 上的二维码。
3. 在两台设备核对同一个六位确认码，再在 Mac 点击 **确认绑定**。二维码过期时，从 Mac 重新生成。

如果 Mac 没有“连接新手机”按钮，先确认 Hub 运行和身份验证状态，再看“连接手机”里的 Relay 状态。按钮可点击但生成失败时，保留第一条错误，按[真机联调手册](mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md#2-联调前检查)核对 Relay 的 TLS 与健康接口。二维码和确认码属于本次配对信息，报障截图里请遮住。

## Android 登录、配对与消息

| 现象 | 怎么处理 |
| --- | --- |
| `Email delivery is not configured` 或收不到验证码 | 先确认内测 Relay 可用。当前正式邮件投递未接通，内测账号按授权运维流程取验证码。见[真机联调手册](mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md#3-内部验证码)。 |
| `No workspace is paired` 或“尚未连接电脑” | 从 Mac 发起手机绑定，在 Android t聊 内扫码并核对六位码。[手机配对二维码](#手机配对二维码) |
| `ensureDeviceIdentity` / `com.sun.jna.Pointer` | 先核对手机版本，旧包覆盖安装 Android 0.1.5 后重试。0.1.5 仍报错时记录机型、Android 版本和错误首行。 |
| “重复或乱序的加密信封”或“消息事件缺少消息或房间编号” | 同签名覆盖安装 0.1.5，保留原登录和配对并重新打开同步。仍报错时记录会话和出现时间，先保留原数据。 |
| “等待电脑上线”、消息不更新或外网不可用 | 确认 Mac Hub、目标 Agent 和手机网络可用。Mac 本地聊天正常而手机失败时，检查桌面“连接手机”状态及内测 Relay 的 TLS、`/healthz` 和 `/readyz`。2026-12-04 从本机访问内测端点曾遇到 TLS 握手失败，正在使用的网络需单独验证。 |
| APK 提示签名冲突或应用内更新失败 | 保留旧应用。先核对 APK 来源、SHA-256、包名、签名与版本号。0.1.5 是包含应用内更新入口的内测包，推送更高版本后才能真机验证跨版本安装。安装仍需 Android 系统确认。 |

## 报给维护人员或接手 Agent

发下面几项就能开始排查。截取报错前后几行，并遮住邀请链接、二维码、验证码、Token、聊天正文和本机账户路径。完整配置、数据库和密钥留在本机。

```text
设备与系统：
t聊版本 / 下载的文件名：
Mac 上 Hub 状态 / Agent 类型：
网络：同一局域网 / Tailscale / 手机流量
进行到哪一步：
第一条报错和时间：
检查结果：如 TCP 成功或失败、健康接口是否成功
```

Mac 可从 **设置 → 数据与日志 → 导出脱敏诊断** 获取诊断文件，分享前检查内容。Windows 优先发 PowerShell 第一条报错或 `connector-error.log` 中经过遮挡的相关几行。
