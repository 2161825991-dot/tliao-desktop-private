# t聊开发文档

只想安装 t聊？请从[统一下载页](DOWNLOAD.md)选择设备。本页保留开发与验收记录。

## 当前基线

2026-12-05 的 Mac 0.1.5 修复了 Hub 启动时的调试状态误判，也让私网 Agent 监听失败不再中断本机服务。下表仍按 GitHub 已发布的安装包列出下载入口；本地构建不等于 GitHub 已发布。

核对日期为 2026-12-04。各平台分别编号，Hub 的 2.0.0 与桌面壳的 0.1.4 属于不同组件。

**目前没有正式客户发行版。** GitHub 可以公开下载内测产物。“Latest” 是 GitHub 默认展示标记，Android 0.1.5 的签名与验收状态仍属内测。

| 组件 | 发布状态 | 下载与验收 |
| --- | --- | --- |
| macOS ARM64 桌面 App | **内部测试** | 桌面壳 0.1.4，内置 Hub 2.0.0。通过桌面测试、包签名结构、DMG 安全扫描和 Windows 邀请校验。Apple 公证和干净 Mac 验收待完成。[DMG](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/v0.1.4-internal) |
| Android ARM64 App | **内部测试** | 0.1.5，`versionCode 6`，包名 `com.tliao.mobile`。已核对 APK 哈希，当前版本真机收发与跨版本应用内更新待复验。[APK](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/mobile-v0.1.5-internal) |
| Windows Agent 连接器 | **可以联调** | Mac 0.1.4 发出绑定到签名连接器 2.1.1 的邀请。脚本、签名清单与下载校验已通过，Windows 真机待复测。使用 Mac 生成的命令。[接入与故障处理](TROUBLESHOOTING.md#windows-下载后连不上-mac) |
| Windows 10/11 x64 桌面 App | **候选待真机验收** | 0.1.5 候选已通过 Windows Server 2022 的自动化安装、启动与重启；真实 Agent 收发待验，未发布。[单机配置与排障](https://github.com/2161825991-dot/tliao-desktop-private/blob/windows/x64-shell/docs/windows-port/WINDOWS_LOCAL_SETUP.md) |
| iOS App | **开发中** | 已有 Swift 模块和 Expo 配置，完整编译、签名及真机闭环待完成。[移动开发](mobile/README.md) |
| 公网 Relay | **内测基础设施** | 有单节点部署记录。2026-12-04 从本机访问时 TLS 握手失败，待从使用方网络复查。[部署说明](../relay/deploy/README.md) |

安装包校验值：

| 文件 | SHA-256 |
| --- | --- |
| `tliao-macos-0.1.4-arm64.dmg` | `e7ff12f8d53e533f2c38448568db1b5e534b31210879ff903296ca8370cad539` |
| `tliao-android-0.1.5-internal-arm64.apk` | `e84bde018765415352950fb4ded9cf8bd8342b586be96e93122495c9c5267290` |

源码以 GitHub `main` 为共享基线。公开 Release 只保留上表各平台当前的安装包；旧 Mac DMG 和 Android APK 附件已下架，原发布说明、标签及提交历史继续保留。公开仓库仍使用内部测试包的签名和验收标准。

### 发布状态怎么判定

- **QA 构建**使用隔离测试环境，适合数据一致性、压力与故障复现。
- **内部测试**可交给测试人员联调。版本页继续标记内测，保留签名方式、已通过的测试和真机待验项。
- **正式发行**以项目公布的正式下载渠道和发布说明为准。各平台完成适用的生产签名、上线门禁和目标设备验收后，才更新本表。移动端的正式门禁见[商店发布清单](mobile/STORE_RELEASE.md)。

2026-12-05 Mac 0.1.5：本地 App/DMG 完整性与安全门禁通过。本机安装后，Hub 2.0.0 仅监听 `127.0.0.1:8765`，健康接口返回 200，未认证的状态请求返回 401。33 项启动和 Hub 安全回归覆盖 Agent 端口冲突；另通过 43 项 Hub 业务和 Relay 适配、传输与密码测试。公网 Relay 仍未能从本机完成 TLS 握手，手机二维码和真机收发未验收。

## 按任务找文档

- [常见故障与处理](TROUBLESHOOTING.md)覆盖 Windows、Mac、Android 和内测 Relay。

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
