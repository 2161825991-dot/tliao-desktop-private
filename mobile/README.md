# t聊手机版

React Native + Expo Prebuild + TypeScript 客户端。手机只访问云端 Relay
的 `/v1` API，不直接访问桌面 Hub 的 `/admin/v1`。

版本和下载见[项目文档](../docs/README.md#当前基线)，真机联调和更新从[移动文档](../docs/mobile/README.md)开始。

## 本地运行

```bash
cd mobile
npm ci
cp .env.example .env.local
npm run typecheck
npm test
npm start
```

需要相机、Keychain/Keystore、通知等原生能力时，使用 Development Build：

```bash
npm run prebuild
npm run ios
# 或 npm run android
```

## 配置与安全

- `EXPO_PUBLIC_RELAY_URL` 是唯一 API 根地址。生产构建只允许 HTTPS。
- `EXPO_PUBLIC_*` 会进入安装包，只能保存公开配置，禁止放 Token、推送私钥、
  邮件密钥或 Hub 管理凭据。
- Access Token 只在内存中；冷启动使用 `expo-secure-store` 中的Refresh Token
  轮换并恢复短期会话。Refresh Token写入iOS Keychain / Android Keystore。
  JavaScript不提供私钥读写接口；`src/crypto/secureCore.ts`只暴露固定的
  原生安全操作和公开身份。`native/TliaoSecureCore.swift`和`.kt`分别使用
  Keychain、Android Keystore及libsodium实现这些操作；没有原生Development
  Build时继续失败关闭，Expo Go不能处理聊天明文。
- 解密投影和Relay游标已接入`TliaoEncryptedCache`：iOS使用SQLCipher.swift
  4.17.0与Keychain随机数据库密钥，Android使用sqlcipher-android 4.17.0与
  Keystore包裹的随机数据库密钥。游标和投影同一事务写入，失败时内存状态回滚；
  原生模块缺失时同步失败关闭，不会退回AsyncStorage或明文SQLite。
- 离线发送正文和状态也保存在SQLCipher中。全局同步器每2秒执行补拉和队列投递，
  Relay接受后进入“等待电脑处理”，手机切换页面或重启后仍可继续；失败重试会生成
  新操作编号，普通网络重试则复用原幂等编号和原加密信封。
- `/v1/stream` WSS使用原生设备Ed25519签署每连接一次性挑战，只作为实时唤醒；
  消息始终通过HTTP游标补拉后验签解密，WSS失败会自动退回2秒补拉，不影响离线队列。
- HTTP补拉必须绑定当前有效手机设备，只返回该手机的密文；桌面撤销设备后，手机在
  在线同步或下次冷启动时删除SQLCipher数据库密钥和工作区配对密钥。
- 正式构建不得包含 Source Map；Dev Menu、调试符号、日志和崩溃报告需按发布
  门禁再次扫描。
- Relay密码字节规范见`../protocol/relay-crypto-v1.md`，四个平台必须通过
  `relay-crypto-v1-test-vector.json`后才能解除`native_crypto_required`保护。

## 当前里程碑

已包含邮箱验证码登录、真实扫码认领与桌面确认流程、会话/聊天/Agent密文命令、
Event游标补拉、逐设备加密Snapshot、幂等离线发送队列、设备/隐私设置，以及共享
Relay信封和API错误契约校验。Python参考加密实现、固定测试向量和TypeScript规范化
JSON已经落地。iOS/Android原生安全源码、依赖固定、Keychain/Keystore密钥边界、
签名、密钥协商、密文信封及重放计数器已经接入。Android原生安全核心和SQLCipher
已在Ubuntu构建服务器完成真实Kotlin/NDK编译，并产出ARM64内部测试APK；iOS实编、
双端固定向量真机验收、推送厂商SDK、商店签名和真实Connector联调仍属于后续生产
阶段，不能把当前内部包标记为商店正式版。Android构建说明见
`../docs/mobile/ANDROID_INTERNAL_BUILD.md`。

仓库级隔离验收已经证明手机密文请求可通过真实Relay API进入桌面Hub、生成唯一
Agent投递，并把Hub事件及Agent回复逐设备加密返回手机；同一请求连续50次仍只写入
一次，Relay数据库和日志不出现消息明文。该证据不等于iOS/Android真机验收：原生
Development Build的Android产物已生成，但SQLCipher数据库头/错密钥/重启测试、真实
Connector联调和iOS Development Build仍必须完成。当前自动化证明共享业务链路可用，
但没有完成Android和iPhone真机验收前，不能把工程标为正式可交付手机App。

SQLCipher Community Edition的二进制分发声明见`THIRD_PARTY_NOTICES.md`，正式包
必须在“关于/开源许可”页面或随包文档中保留该声明。
