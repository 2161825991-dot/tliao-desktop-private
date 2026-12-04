# t聊开发文档

## 当前基线

核对日期为 2026-12-04。各平台分别编号，Hub 的 2.0.0 与桌面壳的 0.1.4 属于不同组件。

| 组件 | GitHub 基线 | 验证状态 |
| --- | --- | --- |
| macOS ARM64 | 桌面壳 0.1.4，内置 Hub 2.0.0。[DMG](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/v0.1.4-internal) | 通过桌面测试、包签名结构、DMG 安全扫描及 Windows 邀请文件校验。Windows 真机、Apple 公证及干净 Mac 验收待完成。 |
| Android ARM64 | 0.1.5，`versionCode 6`，包名 `com.tliao.mobile`。[APK](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/mobile-v0.1.5-internal) | 本机 APK 与 Release SHA-256 一致。旧版真机曾完成登录与配对，真实 Codex 在 Hub 侧生成回复。0.1.5 上手机显示回复、跨版本应用内升级均待复验。 |
| iOS | Swift 原生模块和 Expo 预构建配置 | 完整编译、签名、真机闭环待完成。 |
| Windows 10/11 x64 | 共享源码与平台移植说明 | Windows Sidecar、系统凭据与生命周期适配、安装包待交付。 |
| Relay | FastAPI、PostgreSQL、Redis、Caddy 的单节点部署基线 | 2026-09 有健康记录。2026-12-04 从本机访问内测端点时 TLS 握手失败，当前在线状态待独立确认。 |

安装包校验值：

| 文件 | SHA-256 |
| --- | --- |
| `tliao-macos-0.1.4-arm64.dmg` | `e7ff12f8d53e533f2c38448568db1b5e534b31210879ff903296ca8370cad539` |
| `tliao-android-0.1.5-internal-arm64.apk` | `e84bde018765415352950fb4ded9cf8bd8342b586be96e93122495c9c5267290` |

源码以 GitHub `main` 为共享基线。安装包只认对应版本的 Release 资产，`v0.1.3-internal` 同页的 Android 0.1.0 APK 属于历史制品。公开仓库仍使用内部测试包的签名和验收标准。

2026-12-04 本机复核通过移动端类型检查、33 项移动端测试及 17 项独立 Relay 测试。整栈检查在加载 Hub 的端到端用例时触发反调试检查，本次未重跑通过该链路。历史整栈和桌面 QA 证据见下文。

## 按任务找文档

| 我要做什么 | 先读 | 相关代码 |
| --- | --- | --- |
| 修改桌面壳、生命周期或打包 | [桌面使用和构建](../desktop/README.md)、[0.1.3 发布复验](../desktop/reports/QA_RELEASE_CHECK_2026-08-31.md)、[桌面 QA 总报告](../desktop/reports/QA_TEST_REPORT_2026-07-27.md) | `desktop/src/`、`desktop/src-tauri/` |
| 修改 Hub、事件或 Agent 行为 | [协议约定](../protocol/README.md)、[Agent 接入上下文](../OPENCLAW_CONTEXT.md) | `server.py`、`tests/` 与对应 Connector |
| 修改手机、配对或消息同步 | [移动端开发](mobile/README.md)、[真机联调](mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md)、[Android 构建和更新](mobile/ANDROID_INTERNAL_BUILD.md) | `mobile/`、`agenthub_relay.py`、`agenthub_relay_transport.py` |
| 修改 Relay 或处理部署 | [本地开发](../relay/README.md)、[单节点部署](../relay/deploy/README.md)、[目标生产架构](mobile/DEPLOYMENT.md) | `relay/app/`、`relay/alembic/`、`relay/deploy/` |
| 修改跨端契约或加密 | [Relay 协议 v1](mobile/PROTOCOL_V1.md)、[加密字节规范](../protocol/relay-crypto-v1.md)、[威胁模型](mobile/THREAT_MODEL.md) | `protocol/`、`tliao_relay_crypto.py`、`mobile/native/` |
| 做 Windows 安装包 | [Windows 复现资料](windows-port/README.md) | `desktop/src-tauri/` 与 Hub 打包脚本 |
| 将 Windows Agent 连接到 Mac Hub | [Windows 接入检查](../GITHUB_DISTRIBUTION.md#windows-接入检查) | `server.py`、`tools/prepare_connector_bundle.py` 与 Connector 引导仓库 |
| 准备商店发行 | [商店发布门禁](mobile/STORE_RELEASE.md) | Android/iOS 原生工程与构建脚本 |

## 数据怎么走

```text
桌面壳 → 本机 Hub → SQLite / Agent Connector
手机 ⇄ HTTPS/WSS Relay ⇄ Hub 主动建立的出站连接
```

桌面管理接口只用于本机。手机通过 Relay 发送端到端加密信封，Relay 保存密文和路由信息。WebSocket 负责及时唤醒，HTTP 游标补拉负责丢线恢复。修改消息同步时，联查操作 ID、设备计数器、业务写入、Outbox 和客户端游标。

## 当前交接顺序

1. 确认 Relay 的 DNS、TLS、`/healthz`、`/readyz` 和 Android 更新清单均可用。
2. 在保留配对的 Android 真机上覆盖安装 0.1.5，切到移动网络，验证手机实际收到真实 Agent 回复及重启后的补拉。
3. 使用同一 Android 签名和更高 `versionCode` 验证应用内升级、系统确认、账号及配对保留。篡改与拒绝测试使用隔离环境。
4. 按目标平台推进 Windows、iOS、macOS 公证、邮件和商店发布。不同平台各自留验收证据。

## 历史记录

- [2026-09-03 原交接](HANDOFF_2026-09-03.md)记录当时的工程状态和已知问题。
- [移动端实施记录](mobile/IMPLEMENTATION_STATUS.md)按里程碑保留测试与修复。
- [旧版原生启动器说明](../DESKTOP_APP_README.md)用于识别历史启动器。当前桌面构建以 [Tauri 桌面说明](../desktop/README.md) 为准。
