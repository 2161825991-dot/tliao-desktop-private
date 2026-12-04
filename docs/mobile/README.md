# t聊手机版工程

手机版由三个独立但共享协议的部分组成：

```text
mobile/       React Native + Expo + TypeScript 客户端
relay/        FastAPI + PostgreSQL + Redis 云端 Relay
server.py     现有桌面 Hub，增加受限 Relay 适配层
```

统一协议见 [PROTOCOL_V1.md](./PROTOCOL_V1.md)。手机不运行 Python Hub，
不直接访问桌面 `/admin/v1`，也不要求家庭路由器开放公网端口。

本地开发先允许 Relay 使用 SQLite 和内存型队列作为测试后端；生产环境必须使用
PostgreSQL、Redis、HTTPS/WSS、托管密钥和脱敏日志。任何本地开发降级都不得改变
协议、鉴权或端到端加密边界。

从[版本与服务状态](../README.md#当前基线)确认当前可用包及验收边界。Android 已有 Kotlin 原生加密、SQLCipher、真实配对、消息同步及应用内更新；
iOS 已有 Swift 源码与预构建配置，实际编译与真机验收仍待完成。

- 首次联调：[Android 真机收发与故障排查](PUBLIC_ANDROID_E2E_RUNBOOK.md)。
- 生成 APK 或更新：[Android 构建、签名与服务器更新](ANDROID_INTERNAL_BUILD.md)。
- 修改配对、信封或缓存：[协议 v1](PROTOCOL_V1.md)与[威胁模型](THREAT_MODEL.md)。
- 查历史证据：[实施记录](IMPLEMENTATION_STATUS.md)。
