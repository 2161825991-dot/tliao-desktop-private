# 00｜Windows Agent 执行入口

## 1. 任务目标

在一台干净的 Windows 10/11 x64 电脑上，从 GitHub 主仓库的 `main` 构建并验收
t聊桌面客户端。最终产物是可安装、可卸载、可后台运行、可自动恢复本地 Hub 的
Windows x64 安装包。

必须复用当前产品的：

- React + TypeScript 界面和交互；
- Tauri 2 + Rust 桌面壳总体结构；
- Python FastAPI Hub；
- SQLite WAL 数据模型；
- `/admin/v1`、`/agent/v1` 接口契约；
- Agent Connector 协议；
- Outbox、全局事件序号和前端 cursor 恢复模型；
- 最小 Tauri Command 白名单；
- 现有测试和源码防泄漏门禁。

Windows Agent 的工作重点不是重写业务，而是补齐并验证 Windows 平台实现。

## 2. 开工前必须理解的事实

当前仓库内的 macOS 安装包不能在 Windows 上运行，以下产物都不能复制使用：

- `t聊.app`
- `.dmg`
- Mach-O 格式 `AgentHubServer`
- macOS `AgentHubSecretStore`
- `.icns`
- Developer ID 签名或 Apple 公证结果

可以通过 Git 传到 Windows 的内容是源代码、锁文件、图标和本文档。Windows
必须在 Windows 本机生成：

- PE/COFF 格式的 Rust 主程序；
- `AgentHubServer.exe` Python Sidecar；
- Windows Credential Manager 实现；
- Named Pipe 身份握手；
- NSIS 或 MSI 安装包；
- Authenticode 签名后的最终文件。

## 3. 当前已经做好的部分

以下能力已有实现，优先复用而非复制重写：

| 能力 | 位置 | Windows策略 |
| --- | --- | --- |
| React三栏聊天界面 | `desktop/src` | 原样复用，修平台差异 |
| 管理API客户端 | `desktop/src/api.ts` | 原样复用 |
| 固定Tauri命令封装 | `desktop/src/runtime.ts` | 原样复用 |
| Hub API、数据库和事件 | `server.py`及Python模块 | 原样复用并跑测试 |
| 权限、Session、CSRF、幂等 | `agenthub_security.py`等 | 禁止削弱 |
| Hub Supervisor主体 | `desktop/src-tauri/src/hub.rs` | 抽出平台层后复用 |
| 托盘、关窗隐藏、单实例 | `desktop/src-tauri/src/lib.rs` | 使用Tauri跨平台能力并实机验证 |
| 前端生产构建门禁 | `desktop/scripts` | 扩展Windows扫描 |
| React/Hub/Rust测试 | `desktop`、`tests` | Windows必须全部通过 |

## 4. 当前必须完成的 Windows 缺口

代码中已经明确存在 Windows 占位或 Unix 专用实现：

1. macOS Keychain 必须替换为 Windows Credential Manager。
2. Unix Domain Socket 身份握手必须替换为 Windows Named Pipe。
3. Unix 进程组必须替换为 Windows Job Object 或等价的受控进程树。
4. macOS App Support 路径必须映射到当前用户 `LocalAppData`。
5. macOS 文件权限语义必须替换为 Windows ACL。
6. Python Sidecar 必须在 Windows 本机用 PyInstaller 生成 `.exe`。
7. Tauri bundle 配置必须增加 NSIS/MSI 和 Windows 图标。
8. 登录启动、托盘、通知、WebView2、休眠唤醒必须在真机验证。
9. 正式包必须进行 Authenticode 签名；无证书时只能标注内部测试包。
10. Defender/SmartScreen、安装、升级、回滚、卸载必须留存证据。

不得用以下“临时方案”绕过：

- 把永久密钥写入 `.json`、`.env`、注册表明文、命令行或环境变量；
- 删除 Hub 身份校验；
- 让 Windows 接受占用 `127.0.0.1:8765` 的任意进程；
- 把管理端监听改成 `0.0.0.0`；
- 给 React 开通通用 Shell、文件、进程或环境变量权限；
- 为了方便调试，在正式构建开启 DevTools 或 Source Map；
- 用 WSL 进程作为正式客户端运行时；
- 把现有 HTTP/Connector 协议全部改写成 WebSocket。

## 5. 建议分支和工作方式

在 Windows 电脑上：

```powershell
git clone https://github.com/2161825991-dot/tliao-desktop-private.git
Set-Location tliao-desktop-private
git switch -c windows/x64-shell
```

执行规则：

1. 先保留基线测试结果。
2. 平台代码尽量放到独立模块，不在大量 `if cfg!(windows)` 中复制业务。
3. 每完成一个平台能力就加入单元测试。
4. 每个提交只解决一个边界清楚的问题。
5. 不提交构建目录、安装包、数据库、日志、密钥或用户数据。
6. 安装包通过 GitHub Release 资产交付，不提交到 Git 历史。
7. 未完成门禁前，不合并到 `main`。

## 6. 推荐实施顺序

### W0：建立 Windows 基线

- 安装工具链；
- 克隆 GitHub 主仓库；
- 运行 Python、React 和 Rust 测试；
- 记录所有仅因平台造成的失败；
- 不在此阶段修改业务接口。

退出标准：测试清单和阻塞清单可复现。

### W1：平台抽象

将以下职责从 Hub Supervisor 中抽出：

```text
PlatformCredentials
PlatformIdentityChannel
PlatformChildProcess
PlatformFileSecurity
PlatformAutostart
```

Unix/macOS 实现保持现有行为；增加 Windows 实现。公共 Supervisor 只处理状态机。

退出标准：macOS现有逻辑未被破坏，Windows Rust代码能编译。

### W2：Sidecar与本机身份

- 构建 `AgentHubServer.exe`；
- 接入 Windows Credential Manager；
- 实现 Named Pipe bootstrap；
- 实现 Job Object；
- 验证端口伪装、Nonce重放、PID不符都会失败。

退出标准：无源码目录、无系统 Python 的 Windows 仍能启动本机 Hub。

### W3：桌面与安装

- 修正Windows Tauri配置；
- 完成NSIS或MSI；
- 登录启动；
- 托盘与关窗隐藏；
- WebView2、通知、打开日志；
- 正确卸载且默认保留用户数据。

退出标准：普通用户全程不需要终端。

### W4：业务闭环

- 创建会话；
- 发送消息；
- 接收Agent回复；
- Agent管理；
- 四类邀请；
- Codex `thread_id` 恢复。

退出标准：Windows安装包与Mac连接到同一协议行为一致。

### W5：稳定性与安全

- 压力点击；
- 故障注入；
- 24小时后台运行；
- Defender/SmartScreen；
- 源码与密钥扫描；
- 安装、升级、回滚、卸载。

退出标准：达到 `05_TEST_ACCEPTANCE_AND_RELEASE.md` 的全部发布门禁。

## 7. 最终必须交付

Windows Agent 不应只回复“已经运行”。必须提供：

```text
artifacts/
├── tliao_<version>_windows_x64_setup.exe 或 .msi
├── SHA256SUMS.txt
├── build-manifest.json
├── sbom.json
└── signatures/

reports/windows/
├── environment.md
├── baseline-tests.md
├── implementation-changes.md
├── functional-tests.md
├── security-gate.md
├── installer-upgrade-uninstall.md
├── soak-24h.json
└── release-decision.md
```

`build-manifest.json` 至少包括：

```json
{
  "app_version": "0.1.2",
  "hub_version": "2.0.0",
  "platform": "windows",
  "arch": "x86_64",
  "git_commit": "<完整commit>",
  "rustc": "<版本>",
  "node": "<版本>",
  "python": "<版本>",
  "webview2": "<版本>",
  "sidecar_sha256": "<hash>",
  "installer_sha256": "<hash>",
  "signed": false
}
```

无代码签名证书时，`signed` 必须为 `false`，发布结论只能是“内部测试”，不能写
“客户正式版”。

## 8. 完成定义

只有同时满足以下条件才算 Windows 壳复现完成：

- 在未安装Python、Node、Rust且没有源码的干净Windows上能安装并启动；
- 关窗后继续后台运行，托盘可以恢复窗口；
- 重复启动不会出现第二个壳或第二个Hub；
- 完全退出后没有孤儿Hub和8765监听；
- 永久凭据只在Credential Manager；
- Named Pipe握手和PID校验通过后才信任Hub；
- 本地管理面只监听`127.0.0.1:8765`；
- 远程Agent面默认关闭；
- React真实连接Hub，不显示占位数据；
- 发送、删除、邀请等连点不会重复写入；
- 安装包不包含原始源码、Source Map、秘密或开发路径；
- 24小时后台运行和数据一致性检查通过；
- 生成可核验的安装包、SHA256和报告。
