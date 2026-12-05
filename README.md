# t聊

[下载 t聊：每个平台只列一个当前安装包](docs/DOWNLOAD.md)

t聊把电脑上的 Agent 接入统一的会话界面。桌面 Hub 管理会话和 Agent，Android 客户端通过 Relay 配对电脑并远程收发消息。

## 下载与使用

当前公开下载的是 macOS 和 Android 的内测包。Windows 候选已通过自动化安装测试，
真实 Agent 收发仍待验，因此不放进下载入口。源码文件旁边的版本字样是提交说明，并不是一排安装版本。

桌面端关窗后继续运行 Hub。可以用 Dock 或托盘恢复窗口，使用“彻底退出”停止由桌面壳托管的 Hub。添加 Agent 时，在 **Agent 管理 → 添加 Agent** 选择 OpenClaw、Hermes、Claude Code 或 Codex，生成邀请并批准接入。

手机联调从 [Android 真机联调手册](docs/mobile/PUBLIC_ANDROID_E2E_RUNBOOK.md) 开始。远程登录、配对和聊天还需要可用的 Relay 和在线桌面 Hub，请先看 [版本与服务状态](docs/README.md#当前基线)。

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
