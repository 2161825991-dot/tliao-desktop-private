# t聊手机版

React Native + Expo Prebuild + TypeScript 客户端。手机只访问云端 Relay
的 `/v1` API，不直接访问桌面 Hub 的 `/admin/v1`。

## 本地运行

```bash
cd mobile
npm install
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
- 离线队列和解密投影当前只在进程内保存正文，项目已移除AsyncStorage依赖，
  避免后续误把消息明文写入普通偏好存储。接入生产前须用通过安全评审的
  SQLCipher原生适配器替换内存缓存；在此之前不能宣称离线或重启恢复完成。
- 正式构建不得包含 Source Map；Dev Menu、调试符号、日志和崩溃报告需按发布
  门禁再次扫描。
- Relay密码字节规范见`../protocol/relay-crypto-v1.md`，四个平台必须通过
  `relay-crypto-v1-test-vector.json`后才能解除`native_crypto_required`保护。

## 当前里程碑

已包含邮箱验证码登录、真实扫码认领与桌面确认流程、会话/聊天/Agent密文命令、
Event游标补拉、逐设备加密Snapshot、幂等离线发送队列、设备/隐私设置，以及共享
Relay信封和API错误契约校验。Python参考加密实现、固定测试向量和TypeScript规范化
JSON已经落地。iOS/Android原生安全源码、依赖固定、Keychain/Keystore密钥边界、
签名、密钥协商、密文信封及重放计数器已经接入；当前机器尚未完成原生编译和
固定向量真机验收。SQLCipher、推送厂商SDK、商店签名和真实端到端联调仍属于
后续生产阶段，不能把当前开发壳标记为商店正式版。

仓库级隔离验收已经证明手机密文请求可通过真实Relay API进入桌面Hub、生成唯一
Agent投递，并把Hub事件及Agent回复逐设备加密返回手机；同一请求连续50次仍只写入
一次，Relay数据库和日志不出现消息明文。该证据不等于iOS/Android真机验收：原生
Development Build、SQLCipher持久化和真实Connector联调仍必须完成。
