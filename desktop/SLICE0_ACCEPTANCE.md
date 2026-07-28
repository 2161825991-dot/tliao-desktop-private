# t聊 2.0 桌面壳 Slice 0 验收记录

日期：2026-07-22

## 本切片结论

Slice 0 已形成可运行的 macOS ARM64 Tauri 桌面壳，并与当前 t聊 Hub 完成安全兼容接入。0.1.1 追加生产源码暴露面防护。当前安装包是工程预览包，供本机验证与下一阶段接续开发，不是签名公证后的正式发行版。

## 已验收

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| React + TypeScript + Vite 生产构建 | 通过 | `npm run build` |
| Tauri/Rust 编译 | 通过 | `cargo check` |
| Rust 格式与严格静态检查 | 通过 | `cargo fmt --check`、`cargo clippy --all-targets -- -D warnings` |
| Rust 测试 | 通过 | `cargo test` |
| 原 Hub 回归 | 45/45 通过 | `build/runtime-venv/bin/python -m unittest discover -s tests -p 'test_*.py'` |
| npm 依赖安全审计 | 0 漏洞 | `npm audit --audit-level=high` |
| 敏感模式扫描 | 0 命中 | 源码、配置、锁文件扫描 |
| 真实窗口启动 | 通过 | `artifacts/t聊-Tauri-Slice0-运行验收.png` |
| 复用现有 Hub | 通过 | 识别 `v2.0.0`，不接管旧 PID |
| 单实例 | 通过 | 第二实例退出码 0，实例计数保持 1 |
| 新壳退出不影响旧 Hub | 通过 | 原 PID 保持，`/healthz` 继续返回正常 |
| macOS App/DMG | 通过 | `dist/t聊-Tauri-Slice0-0.1.1-源码防护版-macOS-arm64.dmg` |
| 右键菜单与调试快捷键 | 生产禁用 | `src/security.ts` |
| Web Inspector | Release 禁用 | `tauri.conf.json: devtools=false`，Rust 未启用 `devtools` feature |
| Source Map/源文件泄露门禁 | 通过 | `npm run verify:bundle` |
| Rust 符号剥离与 LTO | 通过 | `[profile.release]` |

## 已实现行为

- 关闭主窗口时阻止销毁并隐藏，Hub 与托盘继续运行；
- 托盘可重新显示主窗口、打开固定日志目录、显式退出；
- 重复启动仅唤醒已有主窗口；
- 检测到旧 Hub 时只复用，不按端口、名称或模糊路径结束旧进程；
- Hub 不在线时可使用项目锁定的 Python runtime 启动并监控；
- 仅停止新版壳自己创建并持有句柄的 Hub 子进程；
- 监控周期 3 秒，自动恢复预算为 5 分钟最多 3 次；
- React 只获得 `core:default` 和自有固定 Command，不开放通用 shell/fs/process/http 权限。

## 下一阶段入口

Slice 1 从安全运行时接入开始：受保护管理 IPC、PID + nonce/HMAC 身份验证、短期 UI Bearer、Origin 绑定与会话撤销。之后进入 Slice 2 的最小真实聊天纵向闭环。

## 当前明确限制

- 预览包未做 Developer ID 签名与 Apple 公证；
- 当前壳在开发机上从现有项目目录启动 Python Hub，正式发布时改为整体签名 Sidecar；
- 尚未实现短期 Bearer、Outbox、Snapshot、WebSocket Event Stream 和业务页面；
- Windows x64 构建与实机验证留在对应平台阶段。

## 源码保密边界

0.1.1 已阻断普通客户可使用的源码查看路径，但不能承诺本地程序在理论上“绝对不可逆向”。安装到客户机器的机器码和压缩后的前端字节必然可被具备专业逆向能力的人动态观察。必须绝对保密的算法、授权规则、模型提示、私钥和商业规则不得进入客户端，应迁移至客户拿不到二进制的远程服务端；本地客户端仅保留展示和最小编排逻辑。
