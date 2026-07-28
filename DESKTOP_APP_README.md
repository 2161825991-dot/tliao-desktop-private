# t聊桌面应用

## 内部测试下载

私有仓库：

```text
https://github.com/2161825991-dot/tliao-desktop-private
```

授权账号可以在 Releases 下载 `t聊_0.1.2_aarch64.dmg`。该安装包面向 Apple
Silicon Mac，使用内部签名，尚未完成 Apple Developer ID 签名与公证。

Windows 电脑可以克隆源码参与适配，但不能运行 macOS DMG。Windows x64 安装包
仍需在 Windows 环境完成 Named Pipe、Credential Manager、Sidecar 和安装器构建。

## 后台运行

- 点击窗口关闭按钮只隐藏窗口，App、Hub 和 Agent 连接继续运行。
- 点击 Dock 或托盘菜单可以恢复窗口。
- 只有点击“彻底退出”才会停止壳拥有的 Hub。
- t聊不会停止或修改 OpenClaw、Hermes、Claude Code、Codex 本身。

## 当前封装

- Tauri 2 + React + TypeScript + Vite。
- App 内置 PyInstaller Python Hub 和 Keychain 辅助程序。
- 不依赖源码目录、系统 Python 或开发环境。
- 管理面固定为 `127.0.0.1:8765`，远程 Agent 接入默认关闭。
- 数据、日志、配置、备份和更新文件位于
  `~/Library/Application Support/t聊/`。
- 管理凭据保存在 macOS Keychain，不进入 React、环境变量或普通配置。
- 生产包没有原始 `.ts/.tsx/.py/.map`，没有普通 DevTools 和右键源码入口。

## 从源码构建

```bash
git clone https://github.com/2161825991-dot/tliao-desktop-private.git
cd tliao-desktop-private
./build_native_app.sh
cd desktop
npm ci
npm run desktop:build
```

产物：

```text
desktop/src-tauri/target/release/bundle/macos/t聊.app
desktop/src-tauri/target/release/bundle/dmg/t聊_0.1.2_aarch64.dmg
```

## 正式发布前

1. 完成 24 小时后台稳定性门禁。
2. 在干净 Apple Silicon Mac 上测试安装、升级和回滚。
3. 使用 Developer ID Application、Hardened Runtime 和 Apple 公证。
4. 配置正式签名更新 Manifest、下载源和失败回滚。
5. 完成 Windows x64 和四类真实 Agent 的跨设备验收。
