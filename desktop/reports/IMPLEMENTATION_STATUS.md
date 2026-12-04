# t聊桌面壳生产化与功能接入实施报告

> 这是阶段实施记录。“重跑中”是当时的过程状态，结果以 [QA 总报告](QA_TEST_REPORT_2026-07-27.md) 和 [0.1.3 发布复验](QA_RELEASE_CHECK_2026-08-31.md) 为准。

更新时间：2026-08-31
桌面壳版本：0.1.3
内置 Hub 版本：2.0.0  
目标平台：macOS ARM64

## 1. 本轮结论

2026-08-31 复验已修复真实大数据库启动超时、前端灰屏和长轮询退出噪声，最终
App 已安装到 `/Applications/t聊.app` 并显示真实会话。Python 78 项、Relay
20 项、桌面 React 10 项、手机端 30 项、Rust 6 项及 App/DMG 安全门禁全部
通过。详细证据见 `desktop/reports/QA_RELEASE_CHECK_2026-08-31.md`。

本轮已把原来的 Tauri Slice 0 推进为可独立打包的 macOS ARM64 内部测试版，
并完成真实聊天、Agent 管理与四类邀请的界面和接口接入。生成的 App 不再依赖
项目源码、`runtime-venv`、系统 Python 或 `PATH`。

当前产物仍不是正式客户发布版，原因不是代码编译失败，而是尚未提供 Apple
Developer ID、公证凭据和签名更新源。构建系统会明确标记 `notarized: false`，
更新安装命令也会安全拒绝执行未签名更新。

## 2. 已实现

### 独立运行与数据

- Python Hub 已打包为 App 内固定 `AgentHubServer`。
- React/Vite 静态资源直接进入 Tauri Bundle，Hub 不提供前端页面。
- 生产模式只读取 Bundle 内固定路径，并校验壳、Hub、辅助程序版本、大小和
  SHA-256。
- 数据统一进入：
  - `~/Library/Application Support/t聊/data`
  - `logs`
  - `config`
  - `backups`
  - `updates`
- 首次启动发现旧 `Agent Hub/agent_hub.db` 时，使用 SQLite Online Backup
  迁移；不直接复制运行中的 WAL 数据库。
- License、设备指纹和桌面设置进入 `config`，数据库和日志不写入 App Bundle。
- 管理面固定为 `127.0.0.1:8765`；远程 Agent 面默认关闭。

### 生命周期与安全

- Supervisor 状态覆盖 checking、starting、authenticating、running、
  degraded、restarting、failed、stopped。
- 启动操作放到阻塞任务中，React 状态读取和窗口操作不被 15 秒启动等待卡住。
- macOS 使用权限为 `0600` 的 Unix Domain Socket 完成一次性
  secret + nonce + PID + Hub 版本 + 端口 HMAC-SHA256 身份证明。
- PyInstaller 双进程模式按受壳管理的进程组验证真实 Hub PID。
- 凭据由受签名身份限制的 Keychain 辅助程序读取，通过 stdin 一次性管道注入；
  不进入 React、环境变量、普通配置或日志。
- 数据目录使用独占写锁，旧进程占用 8765 时拒绝把未知服务当作 Hub。
- 优雅终止超时后只清理当前壳拥有的进程组。
- 连续失败后降级，5 分钟内最多自动恢复 3 次。
- Tauri 单实例、关闭隐藏、托盘恢复、明确退出、登录自启动均已接入。
- Tauri 页面不具备通用 Shell、文件、进程、环境变量或 HTTP 插件权限。

### 客户端体验

- 已完成首次启动引导、真实设置保存、动态托盘、运行状态页、失败恢复入口、
  打开日志和脱敏诊断导出。
- 通知只通过固定 `notify_new_message` 命令发送，并限制标题和正文长度。
- 生产前端无 Source Map、`.ts`、`.tsx` 或普通 DevTools 入口。
- 不宣称客户端“理论上不可逆向”；当前措施用于显著减少直接源码暴露。

### 真实聊天

- React 使用 Rust 签发的短期管理会话；永久管理凭据不进入 React。
- 已接入真实会话列表、消息历史分页、创建、发送、归档、恢复和永久删除。
- `/admin/v1/events?after_seq=` 增量补拉已接入，客户端保存
  `last_applied_seq` 并幂等忽略重复事件。
- 消息历史使用有上限的游标分页；已通过 10,000 条消息回归测试。
- v1 保留 HTTP 补拉，没有把 WebSocket 设为上线前置条件。

### Agent 管理与邀请

- 已接入真实 Agent 列表、在线状态、重命名、删除、暂停、恢复、探测、修复和
  重新配对。
- 删除要求二次确认；后端同步撤销设备凭据和待投递。
- 重命名不改变 Agent ID、设备凭据、群聊或线程绑定。
- 已接入 OpenClaw、Codex、Claude Code、Hermes 四类邀请入口。
- Codex 的 `thread_id` 保存、resume 和幂等路径已有自动化回归测试。

### 打包与保护

- 已生成完整 `.app` 和 `.dmg`。
- 内层 Sidecar、Keychain 辅助程序和外层 App 均具有固定签名身份。
- 安装包扫描未发现 `.ts`、`.tsx`、`.py`、`.map`、数据库、Token、私钥、
  开发 URL 或绝对源码路径。
- 固定 `check_update` / `install_update` 命令已注册；未配置正式签名通道时，
  检查会说明原因，安装会安全拒绝。

## 3. 验证结果

- 完整测试集连续通过两轮：
  - Python Hub：每轮 48 项，共 96/96；
  - React/Vitest：每轮 9 项，共 18/18；
  - Rust/Tauri：每轮 5 项，共 10/10。
- React/TypeScript 正式构建：通过。
- 前端产物：3 个文件，无源码和 Source Map。
- 消息和会话创建 50 次重复触发均只写入一次。
- Agent 重命名和删除应用内弹窗已实机回归；取消不写数据，连续确认只执行一次。
- QA 数据库 `integrity_check=ok`，重复消息编号、孤儿投递、孤儿消息、孤儿事件和
  无效 Agent 引用均为 0。
- 长聊天已实机滚动到最底部，消息区独立滚动，导航、会话列表、输入区和页脚均保持固定。
- 独立 Sidecar 冒烟：
  - 无源码和系统 Python 依赖；
  - HMAC 身份证明通过；
  - `/healthz` 通过；
  - 短期管理会话通过；
  - `/admin/v1/tasks` 通过；
  - License 状态写入 `config`；
  - 无明文 Token/Secret 文件。
- App 签名结构、运行时哈希和 DMG 校验：通过。

最终内部测试 DMG：

`desktop/src-tauri/target/release/bundle/dmg/t聊_0.1.3_aarch64.dmg`

SHA-256：

`cd073a666a6981901ce5511d361a2ae27edbf2268a5d81706ea82c33d712b569`

## 4. 尚未完成或需要外部条件

### 正式发布条件

- 未提供 Developer ID，当前只有内部 ad-hoc 签名。
- 未执行 Apple 公证，Gatekeeper 客户发布标准未达成。
- 未提供正式签名更新 Manifest、公钥和下载通道，因此没有启用自动安装更新。
- 数据库更新前备份与回滚的 Hub 能力已存在，但桌面正式更新全链路要等签名
  更新源后联调。

### 外部设备验收

- 未在第二台无源码、无开发 Python 的干净 Apple Silicon Mac 上安装。
- 24 小时后台运行门禁被测试人员主动退出，未生成有效的最终通过报告。
  这不计为应用崩溃或稳定性 Bug，但测试结果无效，需要保持 QA 应用运行并重新
  连续计时。2026-07-28 已重新启动 QA 和一次性监控作业，结果将写入
  `desktop/reports/qa-soak-24h-rerun.json`；在通过前不得标记正式可发布。
- 休眠唤醒、网络切换、磁盘不足和更新中断仍需在受控设备上完成最终验收。
- 当前 Mac 的 8765 正由旧版 AppKit t聊占用；为避免中断用户正在使用的服务，
  本轮没有强制停止它，也没有覆盖 `/Users/mhc/Desktop/t聊.app`。
- 四类 Agent 的后端自动化测试通过，但真实 Windows 设备的端到端接入仍需按
  Windows 验收清单执行。

### Windows

- 共享的 React、API、状态和目录边界保持可移植。
- Windows Credential Manager、Named Pipe、Windows Sidecar 和安装包由
  Windows 端继续实现，本轮没有伪装成已完成。

## 5. Phase 状态

| 阶段 | 状态 | 说明 |
| --- | --- | --- |
| Phase 1 | 已实现，待干净 Mac 验收 | 独立 Sidecar、目录、迁移、版本校验完成 |
| Phase 2 | 已实现，待真实桌面生命周期验收 | Supervisor、UDS/HMAC、Keychain、单实例、自启动完成 |
| Phase 3 | 已实现主要功能 | 引导、设置、托盘、状态、诊断、通知完成 |
| Phase 4 | 部分完成 | App/DMG/内部签名完成；Developer ID、公证、正式更新源缺失 |
| Phase 5 | 已实现，待真实 Agent 闭环 | 真实聊天、分页、事件游标完成 |
| Phase 6 | 已实现，待四类真实设备联调 | Agent 管理和邀请完成 |
| Phase 7 | 重跑中 | 两轮回归、数据检查和包扫描通过；24 小时测试已从零重新计时 |

## 6. 交付注意事项

- 本轮源代码、复验报告及最终内部测试安装包会推送到私密 GitHub。
- 新版已经安装到 `/Applications/t聊.app` 并从该位置正常运行。
- 桌面及项目目录中的 7 个旧/测试 `t聊.app` 已移动到
  `/Users/mhc/t聊旧版与测试构建.noindex/2026-07-27-cleanup`，没有永久删除；
  旧数据库仍保留。
- Launch Services 的无效 DMG 临时登记已经清理，Spotlight 和启动台当前只
  登记 `/Applications/t聊.app`。
- 正式发客户前必须补 Developer ID、公证和干净 Mac 验收。
