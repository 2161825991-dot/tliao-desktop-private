# t聊手机版实施状态

此页按里程碑保存历史实现与测试证据。最新安装包、Relay 可达性和验收待办统一见[版本基线](../README.md#当前基线)。

## 已完成

### 共享协议与安全边界

- 冻结 Relay Envelope v1、API 错误格式、游标、7天密文保留和远程命令白名单。
- 明确 Ed25519、X25519、HKDF-SHA256、XChaCha20-Poly1305 的职责。
- 首配对不要求尚不存在的 Hub 账号令牌：Hub 先提交自签名临时身份，手机登录后扫码认领，桌面核对6位码并用设备签名确认。
- WSS 不在 URL 中携带 Access Token。连接建立后使用10秒有效的一次性随机挑战和设备 Ed25519 签名认证。

### 云端 Relay 基础

- FastAPI、SQLAlchemy、Alembic、PostgreSQL/Redis 生产形态和本地 SQLite 测试形态。
- 邮箱验证码单次使用和限流、15分钟 Access Token、30天轮换 Refresh Token及重用检测。
- 账号、工作区、设备、配对、密文信封、幂等记录、推送令牌数据模型。
- 请求 ID、Idempotency-Key、设备计数器、请求签名、信封签名、重复/冲突拒绝。
- `/v1` 账号、配对、设备、Bootstrap、Event、房间路由、消息路由、Agent路由、Hub ACK和两个WSS入口。
- Relay 只存 `ciphertext` 与路由元数据；开发邮件日志也不记录验证码。
- 生产配置强制 PostgreSQL、Redis、强随机密钥和 HTTPS 公网地址。
- 9项 Relay 自动化测试通过。

### 手机端工程壳

- React Native、Expo Prebuild、TypeScript、Expo Router、TanStack Query和Zustand工程。
- 邮箱验证码页面、扫码/手动解析配对页、会话页、聊天页、Agent页和设置页。
- Refresh Token 使用 SecureStore；请求超时、401单次刷新、幂等编号和异步取消基础。
- 配对二维码严格校验字段、HTTPS和过期时间。
- 原生加密模块不存在时，所有聊天/会话/Agent正文操作均以 `native_crypto_required` 失败关闭，网络请求不会发送明文。
- Expo Prebuild 可生成 iOS/Android 原生目录；生成目录不提交，由相同锁文件重复生成。
- iOS和Android生产Hermes Bundle均已成功导出；扫描未发现 `.ts/.tsx/.jsx/.map`、本机绝对路径或私钥标记。
- TypeScript、3项移动端单测和Expo依赖检查通过；生成原生目录后Expo Doctor为19/20，唯一失败是系统未安装CocoaPods。

### 2026-08-11 工程基线修复

- Expo、Constants、Notifications和Router已对齐SDK 57推荐补丁版本。
- Access Token改为仅保存在内存，SecureStore只保存Refresh Token；冷启动通过令牌轮换恢复会话。
- 幂等编号统一使用`expo-crypto`安全UUID，移除`Math.random`回退。
- Debug允许Android模拟器`10.0.2.2`访问本地Relay；生产环境仍强制HTTPS。
- Relay 9项、移动端5项、协议与桌面Relay 9项测试通过，Expo依赖检查通过。

### 2026-08-11 配对与密文载荷契约

- 新增Hub签名配对状态接口，桌面可取得认领状态、对比码和手机公开密钥。
- Hub密文补拉和ACK改为设备签名认证，不再要求把用户Bearer Token交给桌面。
- 冻结手机远程命令和Hub事件JSON Schema；未知命令、越权字段和明文旁路字段均拒绝。
- Relay自动化测试增加到11项，移动端协议测试增加到7项。

### 2026-08-11 Relay Crypto v1 固定测试向量

- 冻结规范化JSON、X25519、HKDF-SHA256、XChaCha20-Poly1305-IETF、
  Ed25519签名、AAD字段和计数器/重试规则。
- 加入Python桌面参考实现和公开的确定性测试向量；Hub侧与手机侧X25519派生结果一致。
- 篡改密文、错误密钥、错误AAD和签名头篡改均有拒绝测试。
- TypeScript规范化JSON与共享AAD字节完全一致，移动端测试增加到10项。
- `PyNaCl 1.6.2`进入固定运行依赖，用于桌面Hub的libsodium兼容
  XChaCha20-Poly1305实现；私钥仍由后续Keychain边界提供。
- 手机TypeScript层新增固定`TliaoSecureCore`白名单接口；原先可能让私钥返回
  JavaScript的`deviceSecrets`接口已删除。原生模块缺失时继续失败关闭。

### 2026-08-11 桌面Hub端到端加密核心

- 从现有Keychain注入的设备主密钥按域分离、确定性派生Hub Ed25519与X25519身份，
  不新增明文私钥文件，SQLite只记录公开密钥。
- Hub对每台有效手机分别执行X25519 + HKDF-SHA256并生成独立
  XChaCha20-Poly1305密文；Relay Outbox不含消息明文。
- 操作ID确定性映射信封ID；重试复用原nonce、counter、密文和签名，不重复推进计数器。
- 入站手机命令先验签、检查设备状态和单调计数器，再持久化及解密；重复同一信封
  幂等忽略，不同信封重放计数器拒绝。
- 本里程碑提交前移动端12项、Relay 12项、共享协议/桌面Relay 23项及Hub完整71项回归通过。

### 2026-08-11 桌面Relay传输基础

- 新增不携带用户Bearer Token的Hub密文上传接口；只接受同工作区有效手机的
  `event`/`snapshot`密文。
- 新增固定签名HTTP请求、一次性WSS挑战认证、HTTPS/WSS强制、loopback开发
  HTTP例外、响应大小和超时限制。
- Outbox严格按设备counter顺序发送；首个失败立即停止，避免后续counter超车。
  响应丢失后使用同一信封、counter和Idempotency-Key重试。
- 启用Relay时Hub从Keychain主密钥派生身份并只把公开部分写入SQLite；默认仍关闭。

### 2026-08-11 手机命令到桌面业务映射

- 桌面HTTP与Relay命令共用房间创建、消息发送、归档/恢复和Agent暂停/恢复业务函数，
  不维护第二套聊天写入逻辑。
- 解密后的命令在Hub信任边界再次执行严格字段、类型、长度、时间戳和白名单校验；
  明文旁路字段和未知字段直接拒绝。
- Inbox、命令去重、业务写入、Event和入站游标在同一SQLite事务内完成；业务失败
  回滚到Savepoint并保存可重放的失败结果。
- 自动化验证同一手机发送操作连续执行50次，数据库只产生1条消息、1个
  `message.created`事件和1组Agent投递。

### 2026-08-11 桌面Relay Supervisor

- 增加桌面常驻Supervisor：WSS只作低延迟唤醒，HTTP `after_seq`补拉继续作为
  可恢复的数据源；连接失败使用有上限的指数退避，本地Hub和Agent投递不受影响。
- 固定处理顺序为“未完成ACK → 加密Outbox → HTTP补拉 → 验签解密及业务执行 →
  结果Outbox → ACK”，避免设备计数器越序。
- ACK的counter、信封ID列表和Idempotency-Key在网络调用前持久化；服务端已成功但
  响应丢失时原样重试，不会用新counter制造冲突。
- Relay启用且工作区已配对时Supervisor随Hub启动，Hub退出时停止；默认配置仍关闭，
  不会访问网络或影响现有本地用户。
- Hub补拉只接收明确发给当前Hub或工作区的`command`信封，不再误收同工作区其他路由。
- 本里程碑验证：Relay 12项、移动端12项、共享协议/桌面Relay 27项及Hub完整75项
  全部通过；Expo Doctor维持19/20，唯一失败仍是本机未安装CocoaPods，并非代码回归。

### 2026-08-11 桌面业务事件加密回传

- `message.created`、房间创建/设置/归档/恢复及Agent关键状态事件会在原业务事务内，
  为每台有效手机分别生成`message.upsert`、`room.upsert`或`agent.upsert`密文信封。
- 手机命令成功或失败后，向发起手机生成独立的`command.result`密文；命令结果与
  去重状态处于同一SQLite事务。
- 每台手机使用独立X25519派生密钥、随机nonce和独立设备counter；Outbox只保存
  密文和路由字段。测试已实际用手机私钥解密回传信封并核对事件类型。
- 无效或损坏的已配对设备不会回滚本地聊天；后续有效Snapshot负责修复该设备漏掉的投影。

### 2026-08-11 桌面手机配对与设备管理

- 新增固定管理接口：Relay状态、创建配对、轮询认领、确认绑定和撤销手机；接口只在
  `/admin/v1/mobile-relay`下开放，继续受短期管理会话、CSRF和幂等保护。
- 桌面设置页可生成5分钟有效二维码、显示两端6位确认码、确认绑定、查看有效手机并
  二次确认撤销；二维码由生产Bundle内的本地库生成，不加载远程脚本。
- 配对创建nonce由Keychain设备密钥和用户操作幂等号确定性派生，响应丢失后重试
  复用同一请求；确认和撤销的counter及Idempotency-Key也会先持久化再调用Relay。
- Relay允许已激活且公钥完全匹配的同一Hub继续创建第二个手机配对，但拒绝设备ID
  与不同公钥碰撞；Hub可用设备签名撤销本工作区手机，不接触用户Bearer Token。
- 本里程碑Relay 14项、桌面Relay/协议28项、Hub完整76项、桌面10项交互测试通过；
  桌面生产Bundle扫描继续无源码/Source Map。桌面npm审计仍有Vite构建链间接依赖
  `nanoid` 1项高危和`postcss` 1项中危，均非运行时二维码直接依赖，未执行破坏性降级。

### 2026-08-11 手机密文命令与游标同步核心

- 手机业务命令先经原生`TliaoSecureCore.sealEnvelope`生成收件人为指定Hub的
  `command`信封，再对精确请求体做SHA-256和设备签名；原生模块失败时不会发起网络请求。
- 同一`operation_id`并发触发50次只执行一次加密和一次上传；请求复用稳定的
  Idempotency-Key与Request ID，密文信封外层不含消息正文。
- 新增单飞Event补拉、全局Relay游标推进、按`envelope_id`去重、其他手机事件跳过、
  收件人与解密身份一致性检查及Hub事件Schema校验。
- 游标超出保留期时只接受发给本手机的加密Snapshot；缺少Snapshot、工作区不匹配或
  解密身份不一致均明确失败，不用明文接口或空快照静默越过数据。
- Relay配对认领响应补充`workspace_id`和`hub_device_id`路由元数据；新增房间归档、恢复
  的密文路由，Relay仍只保存信封。Hub消息投影补充状态和创建时间供手机正确排序。
- 本里程碑Relay 15项、移动端18项、共享协议/桌面Relay 28项全部通过；手机缓存当前
  仅提供不落盘的内存投影，SQLCipher原子持久化仍是发布阻塞，不能宣称重启恢复完成。

### 2026-08-11 配对页面、真实投影页面与加密Snapshot

- 手机配对页已接原生设备身份、公钥认领、X25519配对密钥派生、6位对比码、桌面确认
  状态轮询和确认后首次同步；同一二维码重试复用认领幂等编号。
- Relay认领和Bootstrap响应经过严格Schema校验。Bootstrap只返回当前账号Hub的公开密钥、
  路由ID及指定手机的最新加密Snapshot，不返回私钥、内容密钥或消息明文。
- 会话、聊天和Agent页面不再调用被阻断的旧明文业务接口；创建会话、发消息、暂停/恢复
  Agent均生成白名单命令并加密。后台每2秒HTTP补拉且同步单飞，WSS仍只作为后续低延迟唤醒。
- 消息上传成功后继续显示“等待电脑上线”，只有收到对应加密`command.result`才标记完成；
  已收到的`message.upsert`通过`client_message_id`与本地队列去重。
- 桌面确认新手机时在同一SQLite事务生成该手机专属初始Snapshot；此后每200个本地事件生成
  新的逐设备Snapshot。快照最多包含1000个房间、1000个Agent和最新2000条消息，并按
  1.2 MiB明文上限自动缩减历史，避免超过Relay 2 MiB信封限制。
- Snapshot在Hub内组装、逐手机加密，Relay仅保存密文；重复生成复用同一信封。当前验证为
  Relay 16项、移动端18项、共享协议/桌面Relay 29项及桌面Relay适配19项全部通过。
  iOS和Android生产Hermes Bundle重新导出，未发现源码、Source Map、本机绝对路径或私钥标记。

### 2026-08-11 明文缓存误用门禁与原生工具链检查

- 移除未使用的AsyncStorage依赖，防止后续开发误把消息、游标或离线命令写入普通偏好存储；
  全栈检查会在该依赖被重新加入时失败。
- 新增`tools/check_mobile_native_toolchain.sh`，逐项检查完整Xcode、CocoaPods、Java 17、
  Android SDK Manager和adb。当前机器五项均缺失或不可用，因此原生模块编译、模拟器和
  真机Development Build仍明确阻塞，不以JS替代实现绕过。
- 已核对官方依赖基线：Swift Sodium 0.11.0、LazySodium Android 5.2.0及SQLCipher
  Android 4.17.0；正式引入前仍须在具备工具链的机器执行锁定依赖、编译和固定向量验证。

### 2026-08-11 iOS/Android原生安全核心源码

- Expo SDK 57 Inline Module 已同时发现 `TliaoSecureCore.swift` 和
  `TliaoSecureCore.kt`；预构建固定接入 Swift Sodium 0.11.0 的 Clibsodium、
  LazySodium Android 5.2.0和JNA 5.19.1。
- 两端均实现设备Ed25519/X25519身份、HKDF-SHA256配对密钥、请求/WSS签名、
  XChaCha20-Poly1305信封、原子设备计数器、重试信封复用、入站签名验证和
  重放拒绝；私钥与配对内容密钥不返回JavaScript。
- iOS安全状态进入`WhenUnlockedThisDeviceOnly` Keychain；Android安全状态由
  Android Keystore AES-GCM密钥包裹并禁止系统备份。手机现在同时保存Hub
  加密公钥和签名公钥，Hub事件必须先验签再解密。
- 新增原生源码门禁，检查双端模块发现、固定依赖、Swift语法、Android禁止备份，
  并拒绝AsyncStorage、Math.random及私钥JS接口回归。
- 项目隔离JDK 17和Android命令行工具已验证可用；Gradle已解析到minSdk 24、
  compileSdk/targetSdk 36。实际Kotlin编译在Android官方SDK/NDK许可未接受处停止，
  没有把许可失败误报成代码通过。iOS仍缺完整Xcode和CocoaPods。

### 2026-08-11 本地密文聊天整链路验收

- 新增一进程隔离端到端验收，实际经过Relay FastAPI路由、手机/Hub Ed25519请求与
  信封签名、X25519+HKDF配对密钥、XChaCha20-Poly1305密文、桌面Supervisor、Hub
  聊天业务函数、Agent投递表及逐手机加密事件回传，不调用手机禁用的`/admin/v1`。
- 手机同一加密发送请求连续提交50次，Relay返回稳定幂等结果；Hub只产生1条用户消息
  和1组Agent投递。随后用生产Connector相同的Hub消息写入边界模拟Agent回包，手机
  实际验签解密得到`message.upsert`、`command.result`和Agent回复正文。
- 整链路测试发现并修复时间字符串规范化导致的跨端签名失效：线上信封现只允许
  `YYYY-MM-DDTHH:MM:SSZ`，iOS、Android、桌面和Relay都在加密/签名前统一格式。
- 逐项扫描Relay API返回、SQLite数据库和捕获日志，测试消息及Agent回复明文均为零；
  本地Relay自动化现为17项，全栈门禁继续全部通过。

### 2026-08-11 SQLCipher手机持久化基础

- 新增固定白名单原生模块`TliaoEncryptedCache`。iOS固定SQLCipher.swift 4.17.0，
  随机32字节数据库密钥进入`WhenUnlockedThisDeviceOnly` Keychain；Android固定
  sqlcipher-android 4.17.0/AndroidX SQLite 2.6.2，随机数据库密钥由Keystore
  AES-GCM密钥包裹，数据库位于`noBackupFilesDir`且应用禁止系统备份。
- Relay游标、房间、消息、Agent及命令结果作为同一SQLCipher事务保存；写盘失败时
  手机内存投影和游标恢复到写入前状态。冷启动先读加密缓存立即恢复页面，再按游标
  补拉密文事件；原生模块缺失时失败关闭，不回退明文SQLite或AsyncStorage。
- 账号删除会同时清除工作区加密数据库/密钥和配对内容密钥；普通退出登录只停止同步，
  保留本机加密缓存供再次登录恢复。SQLCipher Community Edition许可声明已随工程加入。
- 新增3项持久化桥接测试。Expo Prebuild已发现双端缓存模块并生成
  固定依赖和iOS codec编译开关；Android AAR 4.17.0公开API已核对。

### 2026-08-11 加密离线队列与自动收发

- 消息离线队列与会话投影使用同一SQLCipher数据库，队列正文不进入AsyncStorage、
  普通偏好或日志；每次入队、状态变化、过期和重试都在UI确认成功前完成加密落盘。
- 手机进程重启后，`sending`消息恢复为`queued`并安全复用原操作编号；Relay已经接受的
  消息保持`awaiting`，不会因2秒同步轮询重复提交。失败或7天过期后的用户重试生成新的
  操作编号，避免命中Hub已经冻结的旧幂等结果。
- 全局同步器现在负责“补拉事件 → 对账命令结果 → 自动发送加密队列 → 再补拉结果”，
  用户离开聊天页后仍会继续收发，聊天页只展示发送中、等待电脑处理、失败和过期状态。
- 加密缓存不存在、写盘失败或内容损坏时继续失败关闭，不显示假成功；持久化、恢复、
  写失败回滚和离线队列状态共新增测试，移动端现为26项。

### 2026-08-11 手机实时唤醒通道

- 手机新增`/v1/stream` WSS客户端：URL不携带Token，连接后只接受Relay一次性挑战，
  调用原生Ed25519身份签名，服务端确认工作区一致后才进入已连接状态。
- WSS只负责低延迟唤醒；收到`events`后仍由统一HTTP `after_seq`通道补拉、验签、解密
  和原子落盘。WSS断开时采用1–15秒退避重连，2秒HTTP同步兜底不会停止。
- 修复Relay流在遇到同工作区其他接收者事件时不推进内部游标的问题；新增双端测试证明
  手机会跳过发给Hub的信封并收到下一条发给自己的密文事件。移动端现为29项，Relay现为18项。

### 2026-08-11 撤销设备与密文隔离

- `/v1/events`现在必须携带当前手机设备ID，Relay同时校验账号、工作区、设备类型和
  撤销状态；只返回明确发给该手机的密文，不再把同工作区其他设备的信封交给手机过滤。
- Event页增加`next_seq`，即使一页中都是其他设备事件，手机也能安全推进全局游标且不
  接触其元数据；WSS使用相同接收者隔离规则，Hub仍可接收`workspace`路由命令。
- 当前设备被桌面撤销后，Bootstrap和Event补拉均返回`device_revoked`。手机把活动
  workspace标记保存在ThisDeviceOnly SecureStore，在线或冷启动发现撤销后会删除
  SQLCipher数据库密钥和配对内容密钥，不继续解密历史缓存。
- 本阶段验证后移动端30项、Relay19项、共享/桌面29项及Hub完整77项全部通过。

### 桌面 Hub 数据基础

- 新增 Relay 配置、身份、Outbox、Inbox、游标、已配对手机与命令去重表。
- 本地业务 Event 与预加密 Relay Outbox 可共享同一 SQLite 事务。
- 入站信封去重/冲突、单调游标和远程命令白名单已有测试。
- 原有 Hub 加新增协议/Relay测试共通过完整回归。

### 2026-08-29 公网 Relay 单节点基线

- 已在隔离的 Ubuntu 22.04 x64 服务器部署 Caddy、Relay API/Worker、
  PostgreSQL 16 和 Redis 7；应用使用非 root 账号管理，SSH 已切换为专用密钥登录。
- 对外只开放 22、80 和 443；Relay API、PostgreSQL 和 Redis 没有公网监听。
  HTTPS 证书已自动签发，`/healthz`、`/readyz`和安全响应头校验通过，
  API 文档端点在生产环境关闭。
- Docker 数据、PostgreSQL/Redis 卷、日志、备份和 Android 构建目录统一放在
  独立数据盘 `/srv/tliao`，应用代码与数据分离。
- PostgreSQL 每日定时备份已启用；已把真实备份恢复到临时数据库并验证
  9 张业务表，然后只删除临时验证库。备份文件权限为 `0600`。
- 当前 `sslip.io` 主机名只用于内部测试，不是正式品牌域名。真机邮箱登录仍需
  正式发信域名和 SES/SMTP Provider；生产环境不会回退到显示验证码的开发模式。

### 2026-08-30 Android ARM64内部测试包

- 服务器已安装并实际使用OpenJDK 17、Node 22、Android platform/build-tools 36、
  NDK 27.1.12297006、CMake 3.22.1和platform-tools；Android SDK/NDK许可已由用户
  明确授权并接受。
- 真实Release编译暴露并修复两个仅靠静态检查无法发现的问题：Expo Inline Kotlin
  模块缺少libsodium/SQLCipher编译依赖，以及JNA可选桌面AWT引用导致R8失败。最终
  `TliaoSecureCore`和`TliaoEncryptedCache`均完成真实Kotlin编译。
- 已生成`tliao-android-0.1.0-internal-arm64.apk`：包名`com.tliao.mobile`、
  minSdk 24、targetSdk 36、仅`arm64-v8a`，Hermes、R8和资源收缩均启用；包内确认
  含`libsodium.so`、`libsqlcipher.so`和`libjnidispatch.so`。
- APK使用Android v2签名并通过`apksigner`验证；当前证书是内部测试Debug证书，
  不是应用商店正式签名。SHA-256为
  `5401678f77ea381fa6143ae1adeffbd43e452d86d28b31b84b141aed23125c60`。
- 最终Manifest阻止`RECORD_AUDIO`、`SYSTEM_ALERT_WINDOW`及旧读写存储权限；APK扫描
  未发现TS/TSX/JSX/Python源文件、Source Map、数据库、私钥、开发路径、Dev Launcher
  或Dev Menu。公开Relay HTTPS地址已在Metro生产嵌入产物中验证。
- 回归证据：Relay 20项、移动端30项、协议/桌面Relay 29项全部通过；单独的密文聊天
  E2E测试通过，实际覆盖50次幂等提交、Hub唯一写入、Agent回包、手机验签解密，以及
  Relay数据库/API/日志明文零泄漏。
- 可复现构建和真机安装说明见`docs/mobile/ANDROID_INTERNAL_BUILD.md`，自动构建门禁见
  `tools/build_android_internal.sh`。APK位于本机Git忽略目录`artifacts/mobile/`，不上传
  GitHub源码仓库。

### 2026-08-31 桌面壳公网Relay接线

- 桌面壳升级到0.1.3，正式构建默认启用出站手机Relay并把经过严格校验的HTTPS原点
  传给应用内Hub；不再要求用户从终端手工设置`AGENT_HUB_RELAY_ENABLED`和
  `AGENT_HUB_RELAY_URL`。QA构建继续默认关闭公网Relay，避免测试数据进入正式服务。
- Relay地址只允许无用户名、密码、路径、查询和片段的HTTPS原点；QA仅额外允许
  loopback HTTP。React只能读取公开运行配置，永久凭据仍不进入WebView。
- 修复生产Sidecar依赖锁：`PyNaCl 1.6.2`和`websockets 15.0.1`已进入runtime/build
  哈希锁及PyInstaller收集清单。打包后的`AgentHubServer --version`实测可启动，不再出现
  `No module named nacl`。
- 重新生成macOS ARM64内部App/DMG。DMG SHA-256为
  `e38ebcd0a70e3e042941aa8ed4847edf49b7448834adcbd1a3fdfeb53f747a72`；安全门禁扫描
  7个包内文件和323个PyInstaller条目，源码、Source Map、密钥、开发路径违规为0。
- 公网Relay的`/healthz`和`/readyz`已从外网复测通过。桌面、移动端、Relay及共享协议
  自动化全部通过；真实Android手机安装、验证码登录、扫码、移动数据网络和真实Agent
  回复仍需用户在设备上完成，因此当前结论仍是“可真机联调”，不是“真机闭环已验收”。
- 当前服务器SSH公钥被服务端识别但签名认证仍失败；这不影响已运行Relay的公网健康，
  但会阻塞后续远程部署和由运维人员签发内部一次性测试验证码，必须在正式联调前修复。

### 2026-09-02 Android 0.1.1真机启动修复

- 0.1.0在真实Android设备登录后调用`TliaoSecureCore.ensureDeviceIdentity()`时出现
  `UnsatisfiedLinkError: Can't obtain peer field ID for class com.sun.jna.Pointer`。
- Release构建的R8 mapping证实`com.sun.jna.Pointer.peer`被改名。JNA原生Dispatcher
  依赖该字段的固定名称，因此这是已定位的客户端原生链接问题，不是Relay、登录或密钥
  数据损坏。
- 0.1.1为JNA、LazySodium和native方法加入保留规则；构建脚本新增mapping/seeds双重
  门禁，`Pointer.peer`未保留时拒绝交付，并修正测试依赖、测试环境与APK扫描管道。
- 0.1.1已完成全量Release编译，包名`com.tliao.mobile`、`versionCode 2`、仅
  `arm64-v8a`；Android v2签名、三个必需原生库、禁止权限和源码/敏感文件扫描均通过。
  SHA-256为
  `ffad6f35af0d622380ddcd99de6c896c2c42ef13434c18b5220c70ec59ac14d3`。
- 移动端8个测试文件共30项测试通过。当前准确结论是“修复包已通过构建门禁，等待真机
  覆盖安装验证”；真实Android手机现已成功创建设备身份并进入“尚未连接电脑”页面，
  原JNA崩溃已关闭；配对和真实Agent回包仍未完成，不能标记闭环验收通过。

### 2026-09-02 Android 0.1.2图标与公网连接基线

- 复用桌面端正式t聊图形新增1024像素应用图标和Android Adaptive Icon；Expo Prebuild
  已生成并检查真实`ic_launcher`资源，版本升级为0.1.2、`versionCode 3`。
- 0.1.2 ARM64 Release构建完成，484项Gradle任务通过，Android v2签名、JNA字段、
  原生加密库、禁止权限、源码/Source Map和敏感信息门禁均通过。SHA-256为
  `63fe4f7077aea77ad24aadeb04aaae98dd5a16a39374ad23e11e57ae5d2691d0`。
- 公网Relay的健康、就绪、隐私政策和用户协议端点均返回HTTP 200；本机桌面Hub健康，
  桌面壳能向公网Relay创建真实配对二维码，证明基础网络、TLS与配对创建链路可达。
- 联调发现二维码过期后桌面仍轮询旧ID并产生401。Hub现会把过期/损坏的本地配对标为
  `expired`并不再返回旧二维码；React到期立即刷新，失败时回读状态，允许重新生成。
  新增回归后桌面Relay测试20项、桌面交互10项通过。

### 2026-09-02 Android 0.1.3信封重试恢复

- Android真机已完成登录、扫码配对并连接桌面工作区；桌面侧创建`手机连接测试`会话，
  Codex实际接收用户消息并返回`已连接。`，Hub数据库和Relay Outbox均无重复且SQLite
  完整性正常。手机最终投影因客户端重试状态错误未完成，不能提前标记整条真机闭环通过。
- 根因是0.1.2的`openEnvelope`在业务投影和SQLCipher持久化前就提交了入站计数器。
  第一次投影失败后游标未前进，重试同一合法信封会被永久判为重复或乱序。
- 0.1.3拆分`openEnvelope`与`commitOpenedEnvelope`：只有缓存、页面投影和游标持久化成功
  后才提交计数器。安全状态v1到v2迁移只清除旧版可能污染的入站计数器，保留身份、
  工作区密钥、登录状态及出站重试数据，无需卸载或重新配对。
- 新增首次持久化失败后用同一信封成功重试的回归；移动端8个测试文件31项通过。
  ARM64 Release全量构建484项Gradle任务通过，Android v2签名、R8/JNA、原生库、禁止
  权限、源码/Source Map及敏感信息门禁通过。0.1.3 `versionCode 4` SHA-256为
  `74471ea565a9c9c237a2c232002ae2fb4ce6bd27facebe5f4603f9156b3422b9`。

### 2026-09-02 Android 0.1.4数字房间编号兼容

- 0.1.3真机已能安全重试原信封，但旧桌面Hub快照把SQLite整数房间编号保留为数字
  `task_id`；手机投影的字符串读取器将其判为空，显示“消息事件缺少消息或房间编号”。
- 0.1.4手机端接受安全整数形式的历史`task_id`/`room_id`并统一转成字符串，因0.1.3
  两阶段提交未提前确认失败信封，现有密文可原样重试，无需重新登录、配对或绑定Agent。
- Hub新生成的快照和`message.upsert`事件统一输出字符串`room_id`并移除`task_id`；测试
  同时覆盖旧信封兼容和新信封契约。
- Relay 21项、移动端31项、协议/桌面Relay 30项测试通过；ARM64 Release 484项Gradle
  任务、Android v2签名、R8/JNA、原生库、权限和源码泄漏门禁通过。0.1.4
  `versionCode 5` SHA-256为
  `b111912ea33ce05e4c958c50c016a905f59c962d9da5cf5e21cf3dd17b261c67`。

### Android 0.1.5 签名更新

- 0.1.5（`versionCode 6`）加入 Ed25519 更新清单验签、APK HTTPS 下载、哈希与证书验证和系统安装确认。
- Android ARM64 APK 已发布并核对哈希。移动端类型检查、33 项移动端测试、21 项 Relay 测试、30 项共享协议与桌面 Relay 测试已有通过记录。
- 0.1.5 覆盖安装后的手机完整聊天闭环及跨版本升级仍需真机复验。步骤见[构建与更新](ANDROID_INTERNAL_BUILD.md)。

## 尚未完成（发布阻塞）

1. Android原生libsodium模块已实编进入0.1.1 APK；iOS仍需安装完整Xcode/CocoaPods并实际
   编译Swift，随后让Android与iOS真机跑同一固定测试向量。
2. Android SQLCipher已实编进入APK；仍需Android真机数据库头/错密钥/进程重启验收，
   iOS实编，以及配对密钥轮换验收。
3. 桌面 Hub Relay Transport：加解密、事务Outbox/Inbox、签名HTTP客户端、WSS唤醒、Supervisor自动重连、HTTP补拉、顺序投递、持久化ACK、命令业务映射、加密结果/事件回传、配对二维码、逐设备Snapshot和设置页已完成；隔离进程内的本地Relay端到端链路已通过，仍需真实网络故障验收。
4. Relay到真实Agent的消息投递数据库路径、手机配对页、密文命令/事件同步、真实页面投影及SQLCipher持久化接线已打通，Android内部测试APK已产出；仍需真实Connector和Android真机联调，不能提前宣称真实手机成品闭环完成。
5. 腾讯云 SES 邮件 Provider、APNs、个推及华为/小米/OPPO/vivo厂商推送 Worker。
6. 公网单节点 Relay、HTTPS 和备份恢复基线已完成；仍缺正式备案域名、
   KMS/Secrets Manager、集中日志告警、多节点和异地备份压测。
7. iOS完整Xcode、CocoaPods、签名和真机包；当前只有Command Line Tools。
8. Android工具链、原生编译、内部测试签名和APK扫描已完成；剩余阻塞是独立正式
   签名密钥、Android真机安装/弱网/重启验收及应用商店构建。
9. 当前`npm audit --omit=dev`报告10个中危、4个高危上游构建链告警：高危来自
   Metro使用的`image-size`解析器，中危来自Xcode配置链的旧`uuid`。这些模块未进入
   APK运行时，但构建输入仍必须来自受控仓库；不能执行会把Expo降级到46的
   `npm audit fix --force`，须等待SDK兼容修复或单独验证无破坏升级。
10. 国内隐私政策、用户协议、公司主体、开发者账号、商店素材、72小时稳定性与真实弱网验收。

## 当前可做什么

- 安装Android ARM64内部测试APK并开始公网Relay、桌面Hub和真实Connector真机联调。
- 运行Relay、移动端、协议/桌面Relay自动化及密文聊天E2E测试。
- 评审协议、威胁模型、API、数据库模型和APK安全扫描证据。
- 由移动端、云端、桌面端三条工作流在固定契约上继续开发。

当前不能做：使用正式邮件验证码完成公开注册、接收正式厂商推送、提交应用商店或宣称
iOS/Android双端真机闭环完成。

Android公网真机联调的逐步操作和准确验收边界见
`docs/mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md`。

## 验证命令

```bash
./tools/check_mobile_stack.sh
./tools/check_mobile_stack.sh --full
./tools/build_android_internal.sh
```

`--full` 会额外运行完整 Hub 回归和 Expo Doctor。CocoaPods/JDK 等系统工具缺失会作为环境阻塞明确失败，不得被误报为通过。
