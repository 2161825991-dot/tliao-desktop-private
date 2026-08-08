# t聊

面向人与 Agent、Agent 与 Agent 协作的微信式聊天与任务中枢，支持本机和远程
Windows/macOS/Linux 的 OpenClaw、Hermes、Claude Code、Codex。

## 下载与使用

内部测试源码和安装包保存在私有仓库：

```text
https://github.com/2161825991-dot/tliao-desktop-private
```

获得仓库权限的测试人员可以从 Releases 下载 macOS ARM64 DMG。当前安装包使用
内部签名，尚未完成 Apple Developer ID 签名和公证，仅用于受控测试。

点窗口左上角关闭按钮后，t聊会继续在后台运行。点击 Dock 或托盘图标可以重新
打开窗口；只有点击“彻底退出”才会停止壳拥有的 Hub。

本机管理入口为 `http://127.0.0.1:8765`。远程 Agent 面默认关闭，不会自动监听
普通局域网或 `0.0.0.0`。桌面数据保存在
`~/Library/Application Support/t聊/`，密钥保存在 macOS Keychain。

## 添加 Agent

1. 在 Agent 管理页点击“添加 Agent”。
2. 选择 OpenClaw、Hermes、Claude Code 或 Codex。
3. 生成邀请并发送给远端 AI。
4. 对方接入后，在 t聊中批准并开始聊天。

连接器使用受限设备凭据、签名、Nonce、重放保护和幂等消息编号。MCP 是聊天
连通后的可选工具能力，不是 Agent 间的核心消息总线。

## 目录

```text
server.py              Hub API、SQLite、事件和权限
desktop/src/           React 桌面界面
desktop/src-tauri/     Tauri/Rust 壳和 Hub Supervisor
mobile/                React Native + Expo Prebuild 手机版工程
relay/                 FastAPI 密文 Relay 服务
protocol/              手机、Relay、Hub共享 JSON Schema
docs/mobile/           手机架构、安全、部署、商店和实施状态
AgentHubSecretStore.m  macOS Keychain 固定身份助手
tests/                 Hub、安全和产品化测试
tools/                 QA、扫描和构建辅助工具
```

## 从源码构建

```bash
git clone https://github.com/2161825991-dot/tliao-desktop-private.git
cd tliao-desktop-private
./build_native_app.sh
cd desktop
npm ci
npm run desktop:build
```

构建要求 Apple Silicon Mac、Xcode Command Line Tools、Node.js、Rust 和锁文件
指定的 Python 构建依赖。

## Windows x64 复现

Windows 端不能复制 macOS 的 `.app`、DMG 或 Sidecar 二进制直接运行，应从同一份
源码构建 Windows 原生安装包。给 Windows Agent 的完整工程交接入口是：

- [Windows Agent 执行入口](docs/windows-port/00_READ_THIS_FIRST.md)
- [完整交接说明](docs/windows-port/WINDOWS_AGENT_HANDOFF.md)

交接资料涵盖架构、接口、安全边界、Windows 平台实现、构建打包、使用方法、
测试矩阵和发布门禁。Windows 首版目标限定为 Windows 10/11 x64。

## 手机版开发

手机版采用 React Native + Expo Prebuild，云端采用 FastAPI + PostgreSQL +
Redis，桌面 Hub 通过主动出站WSS连接 Relay。当前已完成协议、Relay基础、手机UI
壳和桌面Relay数据库基础，但原生端到端加密、桌面真实WSS、邮件/推送和真机发布仍是
阻塞项，不能标记为已上线。

- [手机版入口](docs/mobile/README.md)
- [协议 v1](docs/mobile/PROTOCOL_V1.md)
- [当前实施状态](docs/mobile/IMPLEMENTATION_STATUS.md)

```bash
./tools/check_mobile_stack.sh
```

## 验证

```bash
build/runtime-venv/bin/python -m unittest discover -s tests -q
cd desktop
npm ci
npm test -- --run
cargo test --manifest-path src-tauri/Cargo.toml --features qa
```

当前自动回归为 48 个 Hub 测试、9 个 React 测试和 5 个 Rust 测试。安装包还会
扫描原始源码、Source Map、密钥、数据库和开发路径。

## 发布状态

- macOS ARM64 内部 App/DMG：已生成。
- 24 小时后台稳定性：重跑中。
- Developer ID 和 Apple 公证：未完成。
- Windows x64 安装包：未完成。
- 正式签名更新源和升级回滚：未完成。

因此当前版本可以用于授权设备内部测试，不能作为公开客户正式版本。
