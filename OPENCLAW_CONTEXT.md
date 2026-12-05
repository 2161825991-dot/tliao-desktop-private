# t聊当前上下文

## 2026-12-05 Windows 单机交付检查点

- 目标：同一台 Windows 10/11 x64 的 t聊 与真实 Agent 在 `127.0.0.1:8765` 双向收发；不使用手机二维码、远程 Agent 开关或 Relay。用测试账号，不触碰已有聊天和连接器配置。
- 门禁：原生安装包、真实 Agent 上线、首轮与重启后的回复、包 SHA-256；通过后仅发布一个 Windows 安装包。未签名只标内测。Mac 和 Android 发布不动。
- 证据：GitHub Actions `47502538530` 产出 Windows 0.1.5 x64 候选包，构建源提交 `08176a7`。Windows Server 2022 的安装、启动、协议双向收发（测试 Agent）、重启、卸载和数据保留通过；下载后已核对 SHA-256。配置、排障和校验值见 [Windows 单机配置与验收](docs/windows-port/WINDOWS_LOCAL_SETUP.md)及[实施状态](docs/windows-port/IMPLEMENTATION_STATUS.md)。
- 下一步：准备一台有桌面、已登录真实 Agent 的 Windows 10/11 x64 测试环境，验收候选包的首轮和重启后收发；通过后才发布一个 Windows 资产。目前未发布到 Releases，未修改 Mac 或 Android 下载项。

更新时间：2026-07-27

## 当前开发任务

将 `desktop/` 下的 Tauri 2 + React 新版壳生产化，并按 Phase 1–7
逐步接入现有 Hub 功能。当前优先级是 Mac ARM64；Windows 保持接口和目录
边界可移植，但不阻塞本轮 Mac 验收。

当前执行约束：

- 保留 Python Hub、SQLite WAL、`/agent/v1` Connector 协议和现有用户数据。
- React 静态资源进入 Tauri Bundle，Hub 不提供新版页面。
- 正式 App 只能启动 Bundle 内的固定 `AgentHubServer`，不得搜索源码目录、
  `runtime-venv`、系统 Python 或 `PATH`。
- 新版使用 `~/Library/Application Support/t聊/{data,logs,config,backups,updates}`。
  如果新版数据库不存在而旧 `Agent Hub/agent_hub.db` 存在，首次启动通过
  Hub 的 SQLite Online Backup 迁入；旧库只读保留，不做 WAL 运行期文件复制。
- 管理面固定为 `127.0.0.1:8765`；远程 Agent 面默认关闭，用户明确开启后
  才绑定选中的 RFC1918/Tailscale 地址。
- Keychain 永久凭据不得进入 React、普通配置、磁盘明文文件或日志。
- 不增加通用 Shell、任意文件、任意进程和环境变量读取 Tauri Command。
- 未取得 Developer ID / 公证凭据前，构建只能标记为内部测试包。

当前里程碑：

- Phase 1–3、Phase 5–6 的代码接入已经完成；Phase 4 生成了内部签名 App/DMG，
  但正式公证和更新安装仍缺 Developer ID、公证凭据和签名更新源。
- Tauri 壳已内置固定 `AgentHubServer`，不再依赖源码目录、开发 Python、
  `runtime-venv` 或 `PATH`。
- Phase 7 的自动化、独立 Sidecar 冒烟和安装包扫描已通过；干净 Mac、24 小时、
  休眠/网络/磁盘/更新中断仍需外部设备验收。

## 产品目标

t聊是微信式多 Agent 桌面 App：普通用户通过一次性邀请添加 OpenClaw/Hermes/Claude Code/Codex，批准后直接群聊；Agent 可受控认领任务、互相 @、申请好友、私聊和提交记忆候选，关键决策始终交给用户。

## 当前运行

- 项目：`/Users/mhc/Documents/Codex/2026-05-29/agent-open-claw-hermes/agent-hub-local`
- App：`/Applications/t聊.app`（Tauri 0.1.2，当前唯一向启动台登记的 t聊）
- Hub：`http://127.0.0.1:8765`，由 App 内置 `AgentHubServer` 提供；管理面只监听回环，Agent 面自动优先选择 Tailscale，否则只绑定当前 RFC1918 私网地址。可用 `AGENT_HUB_ALLOW_LAN=0` 关闭局域网 Agent 面
- App 数据：`~/Library/Application Support/t聊/data/`
- App 日志：`~/Library/Application Support/t聊/logs/`
- DMG：`desktop/src-tauri/target/release/bundle/dmg/t聊_0.1.2_aarch64.dmg`
- GitHub：`https://github.com/2161825991-dot/agent-hub-bootstrap`
- 当前 App 是用户要求的“新用户测试”数据：1 个 Agent、1 个群聊、16 条消息、1 份群聊上下文文档，数据库完整性为 `ok`
- 项目迁移基准库仍保持 3 个 Agent、9 个群聊、309 条消息；升级测试会为 9 个群自动补建 9 份文档且不改变原计数
- 不停止、删除或修改 Mac OpenClaw 进程与配置

## 已完成

### 零配置接入

- 普通流程：选择 OpenClaw/Hermes/Claude Code/Codex，生成并复制邀请，允许并开始聊天。
- 邀请默认 30 分钟、一次使用；不暴露管理 Token。
- OpenClaw/Claude Code/Codex 使用 Node 连接器，Hermes 使用自身 Python；一群一持久会话。
- Claude Code 使用非交互 JSON 输出、默认权限模式和每群独立 `session_id`；后续同群通过 `--resume` 续接。
- Codex 使用 `codex exec --json` 的 JSONL 事件、只读沙箱和每群独立 `thread_id`；后续同群通过 `codex exec resume` 续接，不启用危险绕过参数。
- Windows 计划任务、macOS LaunchAgent、Linux systemd user/PID 监督负责自启动。
- MCP 是聊天后的可选增强，失败不阻断聊天。

### 稳定性与迁移

- 连接健康、自启动、失败次数、下次重试和最近回复均有记录。
- 心跳每次最多领取一条安全命令：`probe`、`reload_endpoints`、`retry_delivery`、`restart_connector`。
- 投递按 `5/15/45/120/300s` 退避，五次后进入异常消息；幂等键防止重复执行。
- 重新配对保留 Agent ID、群成员和历史消息；批准后必须通过隐藏 CLI 验证。
- WAL 数据库和全新目标目录迁移已覆盖回归测试。
- 原生壳只接管并清理自己内置的 Hub 进程组；正常关闭和 SIGTERM 均不留后台服务。

### 群聊上下文文档

- 每个群由 Hub 维护一份有版本的 Markdown 上下文文档，包含目标、成员、协作规则、用户批准记忆、待决策和最近 20 条有效消息。
- 文档在群消息和 Agent 回复落库后由 Hub 自动更新；Agent 只读自己所在群，不能直接覆盖文档，避免多 Agent 并发写冲突。
- `compact-v1` 为每个 Agent/群聊维护独立已读游标，正常轮次只传当前消息与其他成员自上次成功处理后的未读增量。
- 连接器首轮、重启后首轮、游标丢失、策略变化或每 20 轮加载完整快照；当前消息通过边界 ID 从快照排除，广播副本也会去重。
- 增量内容带 SHA256，只在模型成功处理后的 ACK 才推进游标；运行失败时保留未读，下一轮自动补回。Agent 自己的发言不重复注入，跨群消息不会串入。
- 旧连接器继续使用原完整上下文字段，不会因升级断线；新邀请默认安装连接器 `3.5.0`。
- 当前本机 `openclaw-windows-1` 已无损升级到 `3.5.0`，由 `com.agenthub.openclaw-windows-1` LaunchAgent 保持自启动，验证状态为通过；OpenClaw/ClawX 主进程未改动。

### 社交与记忆

- 好友申请必须由用户批准；支持拒绝、拉黑和可见的 Agent 私聊。
- 默认每对 Agent 每天 50 条、每次连续讨论 12 回合，可按关系覆盖。
- 超限立即停止投递并只创建一条用户决策。
- Agent 只能提交记忆候选；批准后默认限来源群/关系，用户可提升全局。
- 每次最多注入 10 条、总计 4000 字，保留来源和批准记录。

### UI 与 App

- 微信式会话、通讯录、待决策、归档和添加 Agent 小窗已完成。
- 页面切换使用视图版本号和串行刷新保护；过期异步响应不能再把旧的右侧页面覆盖回来。会话消息按群缓存，切回会话时立即恢复，不等待下一轮轮询。
- `file://` 源码预览为 Lucide、二维码和品牌图片增加了相对路径回退，左侧图标不会再因绝对资源路径全部消失；完整聊天和接入仍必须通过 `t聊.app` 的本地 Hub 打开。
- `1024x640`、`1280x800`、`1440x900` 无横向溢出，输入区始终贴底。
- 长待决策内容内部滚动，底部操作始终可见。
- App 为 Apple Silicon 原生二进制，不依赖项目目录或系统 Python。
- 关闭主窗口不再退出 App；Hub 和 Agent 连接留在后台，Dock 或菜单栏 t聊 图标可恢复窗口，只有明确“退出 t聊”或 `Command+Q` 才停止 App 自己启动的 Hub。
- App 和 DMG 使用本地 ad-hoc 签名并设置固定 designated requirement；暂无 Developer ID，因此未公证。
- 管理 Token、设备密钥和备份密钥已迁入 macOS Keychain，磁盘明文密钥文件数量为 0。
- 独立 `AgentHubSecretStore` 校验父 App 名称与签名身份，只允许旧 `Agent Hub.app` 和新 `t聊.app`；终端直接调用会被拒绝。当前未嵌套签名前辅助程序 SHA256 为 `751becdf794f76d5b3024db1c7dc84125f696816afb8e3ce026c7614ccb48cb3`，最终 Bundle 以运行时清单哈希为准。
- 迁移备份不再落盘保存 Token 或设备密钥；遗留的 4 个明文凭据副本已清理，数据库与消息备份保持不变。

### 安全与并发

- 管理 API 与 Agent API 已提供 `/admin/v1/*`、`/agent/v1/*` 分面路由，旧 `/api/*` 保留兼容。
- Host、Origin、CORS、CSRF、请求类型、请求体、路径、URL 和对象权限均有严格校验；错误响应不返回堆栈、SQL 或文件路径。
- 设备凭据支持作用域、吊销、轮换、Ed25519 签名、时间窗、Nonce 和正文哈希；重放请求会被拒绝。
- 邀请、心跳、消息、群聊、管理写操作和认证失败均有独立限流；连续认证失败执行指数封禁。
- 单节点 256 并发、512 排队；`429` 返回 `Retry-After`，过载返回 `503`。
- SQLite 使用 WAL、原子条件更新、收件租约和幂等键；桌面模式仍建议不超过约 100 个活跃 Agent。
- GitHub 安装器先校验 SHA256 与 Ed25519 清单，再执行下载内容；38 个可分发文件全部被签名。

## 验证证据

- 47 项 Python 安全、产品化和零配置接入回归测试全部通过，包含 10,000 条消息游标分页、Keychain 桌面迁移不落明文、四类 Agent 会话恢复和原有安全/产品化覆盖。
- Tauri React 正式构建、Rust `cargo check` 和 Unix Socket 有界非阻塞读取回归测试通过；前端仅 3 个生产文件，无 Source Map 或源文件。
- Bundle 内独立 Hub 已验证 HMAC 身份证明、`/healthz`、短期管理会话、`/admin/v1/tasks`、License 配置目录和无明文凭据。
- 真 App 已交叉验证会话、待我决策、Agent 管理和已归档四个页面；等待超过一次 5 秒后台刷新周期后，右侧页面不会回跳。
- 当前网络实测同时监听 `127.0.0.1:8765` 与当前私网地址；私网 `/healthz` 返回 200，私网管理首页返回 404，确认远程 Agent 可达而管理面未暴露。
- Python、Node、Bash、Objective-C、JSON、发布 SHA256 和 Ed25519 校验通过。
- `pip-audit` 三份哈希锁文件均未发现已知漏洞；Bandit 中高危为 0；Semgrep 219 条规则为 0。
- `/healthz` 负载冒烟：200 RPS 持续 10 秒，P95 为 7.95ms；500 RPS 持续 5 秒，P95 为 14.2ms；两档均 0 错误。
- 成品二进制沙箱迁移后仍为 3/9/309，四个产品化表存在，完整性为 `ok`。
- `codesign --verify` 和 `hdiutil verify` 通过。
- Tauri 内部测试 DMG：`desktop/src-tauri/target/release/bundle/dmg/t聊_0.1.2_aarch64.dmg`。
- Tauri 内部测试 DMG SHA256：`490d663408e3814eb081b4535caa409571b17fb1d484e758996580521853b43d`。
- 详细实施状态：`desktop/reports/IMPLEMENTATION_STATUS.md`。
- 2026-07-27 已把唯一新版安装到 `/Applications/t聊.app`；7 个桌面/项目旧
  构建移入 `/Users/mhc/t聊旧版与测试构建.noindex/2026-07-27-cleanup`，
  未删除旧数据库。Launch Services 和 Spotlight 均只剩一条新版登记。

## GitHub 发布状态

- `github-release/` 是实际 Git 仓库，`github-bootstrap/` 是本地发布镜像。
- 本地发布镜像已同步全部 38 个可分发文件，并通过独立 Ed25519 验签和逐文件字节比对。
- 新增 `OPERATIONS_AND_RECOVERY.md`、`WINDOWS_E2E_ACCEPTANCE.md`、`validate-agenthub-windows.ps1`、`validate-agenthub.sh`。
- `RELEASE_MANIFEST.json` 当前 38 个文件 SHA256 全匹配，安全扫描未发现真实 Token、数据库、日志或本机局域网地址。
- 本地发布改动尚未提交或推送；远端仍停留在 `b4bd404`。未经用户本轮明确确认不要推送。

## 上线边界

- 当前版本可用于本机和 Tailscale/可信私网，不批准把 Mac `8765` 直接映射到公网。
- 200/500 RPS 结果是健康检查冒烟，不是 500 Agent 业务容量认证。
- 500 Agent 正式模式仍需 PostgreSQL、Redis、持久化 Outbox、共享限流、60 分钟持续压测、独立渗透测试、托管 TLS、WAF 与 DDoS 防护。

## 尚需外部设备验收

1. 在真实 Windows OpenClaw 上执行新邀请，验证 PowerShell、计划任务、批准、CLI 校验、首次回复和重启恢复。
2. 用同一流程验收 Windows Hermes。
3. 用同一流程验收 Windows Claude Code，并确认保持默认权限模式、同群 `session_id` 续接和重启恢复。
4. 用同一流程验收 Windows Codex，并确认只读沙箱、同群 `thread_id` 续接和重启恢复。
5. 在没有项目目录和系统 Python 的另一台 Apple Silicon Mac 上安装 DMG，确认首次导入与端口冲突提示。

这些需要对应硬件，不能在当前 Mac 上伪造；可直接按 GitHub 中 `WINDOWS_E2E_ACCEPTANCE.md` 执行。

## 2026-08-08 手机版工程检查点

- 新增 `mobile/` React Native + Expo Prebuild 工程、`relay/` FastAPI密文Relay、
  `protocol/` 共享Schema和 `docs/mobile/` 工程文档。
- 首配对改为临时Hub自签名身份 → 已登录手机认领 → 桌面6位码确认；首次配对不再错误依赖Hub用户Token。
- WSS 使用连接内一次性Ed25519挑战，不在URL传Access Token；验证码、Token、密文正文均不进入日志。
- 桌面Hub新增Relay Outbox/Inbox/游标/设备/命令去重数据基础，Relay默认关闭；尚未接真实WSS Transport和端到端加密。
- 移动端缺原生libsodium/SQLCipher时严格失败关闭，聊天明文不会发往云端；当前是可验证工程壳，不是真实聊天成品。
- 验证：Relay 9/9、移动端3/3、Expo依赖检查通过、iOS/Android Hermes Bundle导出通过；生成原生目录后Expo Doctor 19/20，唯一失败是系统缺CocoaPods；完整Hub 57/57。
- 外部/发布阻塞：CocoaPods、Android JDK/SDK、SES/APNs/个推、腾讯云环境、备案域名、商店账号，以及npm审计中的7中危/14高危上游构建链告警。
- 详细边界见 `docs/mobile/IMPLEMENTATION_STATUS.md`，统一检查入口为 `tools/check_mobile_stack.sh`。

## GitHub 持久化约束

- 用户要求每轮代码或文档工作完成后都推送到私有 GitHub 仓库，防止本地工作丢失。
- 固定流程：运行相关测试与敏感信息扫描 → 提交 → 先同步远端 → 普通推送 → 报告分支和提交号。
- 禁止用 force push 覆盖其他电脑或 Agent 已经推送的提交；发现分叉时先检查差异并安全 rebase/merge。
- 数据库、日志、Token、私钥、真实邀请、用户聊天内容、虚拟环境、`node_modules`和本机构建缓存不得进入仓库。

## 2026-08-11 双端原生安全核心检查点

- 当前目标：iOS和Android手机都能通过密文Relay直接与桌面真实Agent聊天，体验接近微信；
  手机不直连桌面管理面，Relay不保存聊天明文。
- 已新增Expo Inline Module双端源码：iOS使用Swift Sodium 0.11.0/Clibsodium和
  `WhenUnlockedThisDeviceOnly` Keychain；Android使用LazySodium 5.2.0、JNA 5.19.1
  和Keystore AES-GCM包裹状态。
- 两端接口覆盖设备身份、HTTP/WSS签名、X25519+HKDF配对、XChaCha20-Poly1305信封、
  重试信封复用、计数器和入站签名/重放检查；Hub签名公钥已纳入手机配对状态。
- Expo预构建和模块发现、Swift语法、TypeScript及18项移动测试通过。项目隔离JDK17
  和Android命令行工具已准备，Gradle识别minSdk24/compileSdk36/NDK27.1。
- 当前阻塞：Android SDK/NDK许可必须由用户确认后才能安装并实际编译；iOS需要用户
  从App Store安装完整Xcode，之后才能解析Swift Package、安装CocoaPods并真机编译。
- 下一步：取得Android许可确认→安装本地SDK组件→编译并修复Kotlin→固定向量测试；
  同时继续SQLCipher缓存和本地Relay端到端自动化，不触碰正式桌面App或用户数据。

## 2026-08-11 手机本地聊天整链路检查点

- 新增真实Relay HTTP路由到桌面Supervisor/Hub业务层的隔离端到端测试：手机加密发送、
  Agent投递、Hub加密事件、Agent回复和手机验签解密全部贯通。
- 同一手机密文发送连续请求50次，只产生1条Hub消息和1组投递；恢复轮询重复执行不
  重复消息。Relay API、SQLite和日志扫描均不含两端消息明文。
- 整链路发现并修复跨端时间表示改变造成的签名失效，信封时间冻结为UTC秒级`...Z`；
  iOS、Android、桌面、Relay和共享Schema同步更新。
- 自动化代码链路已通，但真机成品仍受SQLCipher、Android许可/实编、完整Xcode/
  CocoaPods及真实Connector设备联调阻塞，不能对外标为完成。

## 2026-08-11 手机SQLCipher持久化检查点

- iOS/Android新增固定`TliaoEncryptedCache`原生白名单模块和SQLCipher 4.17.0依赖；
  iOS密钥进入ThisDeviceOnly Keychain，Android密钥由Keystore包裹并存于禁止备份边界。
- 手机缓存不再是纯内存接线：游标和会话/消息/Agent投影同一加密事务保存，写入失败
  回滚内存游标，冷启动从加密缓存恢复后继续密文补拉；缺模块时失败关闭。
- 新增持久化恢复和失败回滚测试；正式验收仍需接受Android许可实编、
  安装完整Xcode/CocoaPods实编，并在真机检查数据库头、错密钥拒绝及重启恢复。

## 2026-08-11 双端自动聊天队列检查点

- iOS/Android共用的TypeScript层已把待发正文、幂等编号和状态落入SQLCipher原生模块；
  进程重启恢复、写盘失败回滚、`sending`恢复和Relay已接受消息不重复发送已有测试。
- 全局2秒同步循环会自动补拉密文事件、发送加密队列、读取Hub结果并更新聊天状态，
  不要求用户停留在聊天页。失败/过期后的显式重试使用新操作编号，避免旧幂等结果锁死。
- 当前移动端26项、Relay 17项及共享/桌面29项门禁通过；下一步是原生实编、真机数据库
  验收和真实Connector联调。GitHub远端仍需确认网络恢复后推送本地待提交里程碑。

## 2026-08-11 手机WSS实时唤醒检查点

- 手机实现无URL Token的一次性挑战签名WSS，收到事件后唤醒统一HTTP游标补拉；断线
  1–15秒退避，2秒HTTP兜底继续工作。设置页显示实时连接或补拉状态。
- Relay修复其他设备事件导致流游标停滞；新增测试确保手机跳过发给Hub的信封后仍能收到
  自己的下一条事件。待跑本阶段完整门禁后独立提交并继续尝试推送私密`main`。

## 2026-08-11 手机撤销与事件隔离检查点

- Event补拉强制绑定有效手机ID，只返回该设备密文，并用`next_seq`跳过其他设备事件；
  Bootstrap、HTTP及WSS均拒绝已撤销手机。
- 活动workspace ID保存于ThisDeviceOnly SecureStore；在线或冷启动收到`device_revoked`
  后删除SQLCipher数据库密钥与配对内容密钥。移动端30项、Relay19项、共享/桌面29项和
  Hub完整77项通过。下一步提交推送后，外部阻塞只剩原生工具链/许可和真机联调为主。
