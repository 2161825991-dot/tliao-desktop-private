# t聊 0.1.3 内部测试版发布复验

复验时间：2026-08-31（Asia/Shanghai）
目标平台：macOS ARM64
桌面壳版本：0.1.3
内置 Hub 版本：2.0.0

## 结论

`t聊 0.1.3` 已通过本机内部测试版发布门禁，可以上传私密 GitHub 供受控测试。

这不是正式客户发布版：当前使用固定 ad-hoc 签名，未提供 Apple Developer ID，
因此尚未完成 Apple 公证；移动端也尚未完成真实手机安装、登录、扫码配对和 Agent
回复闭环。

## 本轮修复

- Hub 先完成桌面身份握手，再在后台执行大数据库备份和清理，避免真实 438 MB
  数据库使 8 秒身份窗口超时。
- Rust 身份握手上限调整为 15 秒，并继续使用有界非阻塞读取。
- 前端启动改为动态加载；若依赖初始化失败，会显示安全故障页，不再停留灰色空白页。
- Tauri ACL 补充通知权限查询，并由安全门禁校验精确白名单。
- 将 `freezePrototype` 关闭，解决当前 React/二维码依赖在只读原型环境中的
  `Attempted to assign to readonly property` 启动故障。
- Hub 退出前主动唤醒 Agent 长轮询，避免优雅关闭期间产生 `CancelledError`。

## 自动化结果

| 测试层 | 结果 |
| --- | ---: |
| Python Hub、Relay Adapter、安全与产品化 | 78/78 |
| Relay 服务 | 20/20 |
| React 桌面端 | 10/10 |
| React Native 手机端 | 30/30，TypeScript 通过 |
| Rust/Tauri | 6/6 |
| App/DMG 安全发布门禁 | 通过，0 项违规 |

并行测试曾使两个 Python 进程互相触发反调试锁，该轮结果已判为无效；随后使用
隔离目录顺序执行，以上表格仅记录有效复跑结果。

## 实机与生命周期

- `/Applications/t聊.app` 已替换为最终构建并成功显示真实会话和历史消息。
- `/healthz` 返回 Hub `2.0.0` 正常。
- 重复启动后壳进程数为 1，`127.0.0.1:8765` 监听数为 1。
- 完全退出后壳进程数为 0，8765 监听数为 0。
- 退出新增日志中无 `ERROR`、`Traceback` 或 `CancelledError`。
- 旧 App 均已移动到
  `/Users/mhc/Documents/Codex/t聊旧版本备份/2026-08-31`，未删除，可恢复。

## 正式数据只读检查

| 项目 | 结果 |
| --- | ---: |
| SQLite `integrity_check` | `ok` |
| Agent / Task / Message / Event / Delivery | 3 / 9 / 276 / 4194 / 34 |
| 重复 `client_message_id` | 0 |
| 重复事件序号 | 0 |
| 孤儿投递 / 孤儿消息任务 / 孤儿事件任务 | 0 / 0 / 0 |
| 无效投递 Agent 引用 | 0 |
| Relay Outbox / Inbox | 0 / 0 |
| 已配对手机 | 0 |
| 数据库权限 | `0600` |
| data/config/logs/backups 目录权限 | `0700` |

本轮检查未写入或删除正式消息、Agent、Token 和数据库记录。

## 源码与敏感信息门禁

- App 与 DMG 内未发现 `.ts`、`.tsx`、`.jsx`、`.py`、`.map`、数据库、WAL、
  `.env`、私钥、已知 Secret、开发 URL 或本机源码路径。
- PyInstaller 归档未包含原始 Python 源文件。
- Tauri 权限仅允许固定业务命令、事件监听、通知权限查询，并明确拒绝内部
  DevTools 开关；没有通用 Shell、任意文件、任意 HTTP 或任意进程能力。
- 正式前端没有 Source Map，普通右键和开发者快捷入口不可用。
- 本地原生二进制无法承诺理论上绝对不可逆向；本门禁保证客户不能直接取得原始
  工程源码、Source Map 或秘密信息。

安全报告：`desktop/reports/security-release-gate-0.1.3.json`

## 安装包

- 文件：`tliao-macos-0.1.3-arm64.dmg`
- SHA-256：`cd073a666a6981901ce5511d361a2ae27edbf2268a5d81706ea82c33d712b569`
- DMG 校验：通过
- App 代码签名结构校验：通过（内部 ad-hoc 身份）

## 剩余门禁

1. 使用 Developer ID 对 Sidecar、动态库和 App 签名并完成 Apple 公证。
2. 在第二台无源码、无开发 Python 的干净 Apple Silicon Mac 安装验收。
3. 完成真实手机 APK 安装、登录、扫码配对、发送消息和收到 Agent 回复。
4. 配置正式更新 Manifest、签名密钥和可回滚下载通道。
