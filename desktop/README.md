# t聊 2.0 桌面壳

React + Vite 静态资源直接进入 Tauri Bundle，Python Hub 不负责页面。

当前版本、已验证平台及对应下载见[版本基线](../docs/README.md#当前基线)。

## 已实现

- Tauri 2 + React + TypeScript + Vite；
- macOS ARM64 App/DMG；
- App 内固定 Python Hub Sidecar；
- OS 单实例、关窗隐藏、托盘恢复和明确退出；
- Hub 启动、健康检查、身份验证、重启限流和有限自动恢复；
- UDS + 一次性 HMAC 握手、Keychain、数据目录独占锁；
- 真实会话、消息、归档、Agent 管理和四类邀请接口；
- 0.1.3 起正式构建默认启用出站手机 Relay，固定连接
  `https://tliao.103-185-249-133.sslip.io`；QA 构建保持关闭并使用本地 Relay；
- 设置页可创建手机配对二维码、核对六位确认码、查看和撤销已绑定手机；
- 写操作幂等、同步操作锁、过期请求丢弃和 single-flight Event 补拉；
- 固定 Tauri Command 白名单，无通用 Shell、文件、HTTP、进程和环境变量权限；
- 生产包无 Source Map、原始前端源码和普通 DevTools 入口；
- QA 构建使用独立应用名、Bundle ID、端口、目录和 Keychain 服务。

## 源码保护边界

普通客户无法通过右键、快捷键、Web Inspector、Source Map 或解开 App/DMG
直接获得原始工程源码和秘密信息。任何本地二进制仍存在被专业人员逆向的理论
可能，不能承诺绝对不可逆向。

## 开发

```bash
npm ci
npm run desktop:dev
```

## 构建 macOS App/DMG

```bash
cd ..
./build_native_app.sh
cd desktop
npm ci
npm run desktop:build
```

当前内部测试包尚未使用 Apple Developer ID 签名或公证。正式客户发布前必须
补齐签名、公证和干净 Mac 安装验收。历史 24 小时 QA 采样、权限修正及复查结果见
[QA 总报告](reports/QA_TEST_REPORT_2026-07-27.md)，0.1.3 的发布复验见
[0.1.3 报告](reports/QA_RELEASE_CHECK_2026-08-31.md)。

0.1.3 内部包已经把 Relay 配置传给应用内 Python Hub，用户不需要在终端设置
`AGENT_HUB_RELAY_*`。Relay 仅由 Hub 主动发起 HTTPS/WSS 出站连接，不开放家庭公网
端口。正式品牌域名和邮件服务上线后，应替换当前仅供内部测试的 `sslip.io` 地址。
