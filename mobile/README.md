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
  原生安全操作和公开身份。必须等原生libsodium模块接入后才允许生成和使用
  真实设备身份。
- 离线队列当前只在进程内保存正文，避免把消息明文写入 AsyncStorage。
  接入生产前须用通过安全评审的 SQLCipher + libsodium 原生适配器替换
  `QueuePersistence`；接口已隔离在 `src/state/offlineQueue.ts`。
- 正式构建不得包含 Source Map；Dev Menu、调试符号、日志和崩溃报告需按发布
  门禁再次扫描。
- Relay密码字节规范见`../protocol/relay-crypto-v1.md`，四个平台必须通过
  `relay-crypto-v1-test-vector.json`后才能解除`native_crypto_required`保护。

## 当前里程碑

已包含邮箱验证码登录、二维码解析/扫码页面、会话与聊天UI、幂等离线发送队列、
Agent暂停恢复UI、设备/隐私设置，以及共享 Relay 信封和 API 错误契约校验。
Python参考加密实现、固定测试向量和TypeScript规范化JSON已经落地。
在原生加密模块接入前，所有业务正文读写都会失败关闭，不会把明文发给Relay。
推送厂商SDK、原生libsodium、SQLCipher、商店签名和真实端到端联调属于后续
生产阶段，不能把当前开发壳标记为商店正式版。
