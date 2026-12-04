# t聊

t聊把电脑上的 Agent 接入统一的会话界面。桌面 Hub 管理会话和 Agent，Android 客户端通过 Relay 配对电脑并远程收发消息。

## 下载与使用

**当前没有正式客户版。** 下列 Mac DMG 和 Android APK 用于内部测试。Windows Agent 可通过邀请联调，Windows 桌面 App 仍在移植。

| 平台 | 安装包 | 状态 |
| --- | --- | --- |
| macOS · Apple Silicon | [桌面 0.1.4 DMG](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/v0.1.4-internal) | 修复 Windows Agent 入网校验问题，内部联调，尚未完成 Apple 公证 |
| Android · ARM64 | [手机 0.1.5 APK](https://github.com/2161825991-dot/tliao-desktop-private/releases/tag/mobile-v0.1.5-internal) | 内部联调，已有旧版的测试设备应覆盖安装以保留配对 |
| Windows · x64 | [复现与验收指南](docs/windows-port/README.md) | 暂无已验证的安装包 |
| iOS | [手机版文档](docs/mobile/README.md) | 原生代码已入仓，待实际编译和真机验收 |

桌面端关窗后继续运行 Hub。可以用 Dock 或托盘恢复窗口，使用“彻底退出”停止由桌面壳托管的 Hub。添加 Agent 时，在 **Agent 管理 → 添加 Agent** 选择 OpenClaw、Hermes、Claude Code 或 Codex，生成邀请并批准接入。

手机联调从 [Android 真机联调手册](docs/mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md) 开始。GitHub 发布页可提供安装包。远程登录、配对和聊天还需要可用的 Relay 和在线桌面 Hub，请先看 [版本与服务状态](docs/README.md#当前基线)。

安装、连接或同步失败时，看 [t聊常见故障与处理](docs/TROUBLESHOOTING.md)。

## 开发与交接

- [文档总入口](docs/README.md)汇总版本、模块、验证记录和后续工作。
- [AGENTS.md](AGENTS.md)说明接手前要看什么、修改后怎么验证。
- [桌面构建](desktop/README.md)、[Android 构建](docs/mobile/ANDROID_INTERNAL_BUILD.md)、[Relay 本地开发](relay/README.md)和 [Windows 移植](docs/windows-port/README.md)各自维护操作步骤。

从源码构建 macOS ARM64 桌面版：

```bash
./build_native_app.sh
cd desktop
npm ci
npm run desktop:build
```

需要 Apple Silicon Mac、Xcode Command Line Tools、Node.js、Rust，以及构建锁文件指定的 Python 依赖。打包与运行的更多说明见 [桌面构建文档](desktop/README.md)。
