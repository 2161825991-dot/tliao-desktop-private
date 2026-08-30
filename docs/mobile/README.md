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

当前首个工程里程碑：

1. Relay 账号、设备、配对、信封、游标和幂等测试可运行。
2. 移动端能登录、扫码、浏览会话、发送本地队列消息并展示 Agent 状态。
3. Hub 建立 Relay 表结构并提供不泄露管理员凭据的适配接口。
4. 三端共享契约测试通过。

Android ARM64内部测试包已经生成；复现构建、签名边界、APK扫描和真机安装步骤见
[ANDROID_INTERNAL_BUILD.md](./ANDROID_INTERNAL_BUILD.md)。该包只用于真机联调，
正式邮件Provider、推送、商店签名和双端真机验收仍未完成。
