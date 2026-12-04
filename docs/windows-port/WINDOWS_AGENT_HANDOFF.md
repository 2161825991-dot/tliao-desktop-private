# t聊 0.1.2 Windows x64 桌面壳完整交接说明

> 本文件可以整体交给Windows电脑上的Agent。执行前仍应阅读同目录的分模块文档，
> 它们包含更详细的接口、安全和验收要求。

## 任务

请从 GitHub 主仓库共享源码出发，在 Windows 10/11 x64 本机复现 t聊桌面壳，生成可安装
的NSIS或MSI内部测试包。不要复制或转换Mac的`.app`、DMG和二进制，不要重写业务
架构。

## 产品技术栈

```text
React 19 + TypeScript + Vite
        ↓ /admin/v1 REST + Event补拉
Python FastAPI Hub + SQLite WAL + Outbox
        ↓ /agent/v1
常驻Agent Connector
        ↓
OpenClaw / Codex / Claude Code / Hermes CLI

Tauri 2 + Rust旁路负责：
窗口、托盘、单实例、Credential、Named Pipe、
Hub进程、自动启动、通知、更新和固定系统命令
```

MCP只是可选工具接口，不是Agent消息总线。现阶段保留HTTP补拉，不需要为了Windows
把Connector整体改成WebSocket。

## 必须复用

- `desktop/src` React界面；
- `desktop/src/api.ts`管理API；
- `desktop/src/runtime.ts`固定Tauri命令；
- Python Hub、数据库、事件、权限和测试；
- `/admin/v1`和`/agent/v1`；
- 幂等键、`client_message_id`；
- Agent设备签名、Nonce与重放保护；
- React生产构建和安全扫描；
- Tauri Supervisor状态机。

## 必须在Windows实现

1. Credential Manager替代macOS Keychain；
2. Named Pipe替代Unix Domain Socket；
3. Job Object替代Unix进程组；
4. Windows ACL替代chmod；
5. `%LOCALAPPDATA%\t聊`数据目录；
6. PyInstaller Windows x64 `AgentHubServer.exe`；
7. WebView2；
8. NSIS/MSI；
9. 登录启动、托盘、通知和休眠唤醒；
10. Authenticode与Defender验收。

## 明确禁止

- 永久密钥写普通文件、环境变量或命令行；
- 跳过Hub身份握手；
- 信任任意占用8765的进程；
- 管理面绑定`0.0.0.0`；
- 给React通用Shell/文件/进程能力；
- 正式包开启DevTools或Source Map；
- 正式依赖WSL、系统Python、Node、Rust或源码目录；
- 另写一套Windows聊天业务；
- 擅自改变接口字段和Connector协议；
- 把真实数据、凭据或未经门禁验证的安装包放到公开渠道。

## 平台实现要求

### Credential

Rust直接使用Windows Credential API保存prod/qa隔离的admin、device和backup秘密。
读写失败时中止安全启动，不得降级明文。

### Named Pipe

Rust创建仅当前用户和SYSTEM可访问的随机Pipe，生成一次性secret和nonce，再启动
Sidecar。Hub返回：

```text
HMAC-SHA256(secret, nonce || hub_pid || hub_version || listen_port)
```

Rust核对HMAC、Pipe客户端PID、Hub声明PID、版本和端口。成功后销毁一次性材料，
失败则终止本壳拥有的Sidecar。

### Process

用Job Object收纳Hub进程树并设置`KILL_ON_JOB_CLOSE`。退出先优雅停止，超时才
终止Job。禁止按进程名清场。

### Sidecar

在Windows本机用锁定Python/PyInstaller构建`AgentHubServer.exe`，作为Tauri资源
打包。干净目标机不能要求Python。bootstrap秘密只通过子进程stdin传递。

### Storage

```text
%LOCALAPPDATA%\t聊\
  data\
  logs\
  config\
  backups\
  updates\
```

SQLite与日志不写Program Files。数据目录有当前用户ACL，数据库使用WAL和独占
数据锁。升级使用SQLite Backup API，不能运行中只复制`.db`。

### Desktop

关窗只隐藏；托盘恢复；第二次启动唤醒已有实例；“彻底退出”才停止Hub。登录启动
默认开启但可关闭。Agent私网监听默认关闭。

## 推荐实施步骤

```powershell
git clone https://github.com/2161825991-dot/tliao-desktop-private.git
Set-Location tliao-desktop-private
git switch -c windows/x64-shell

# 先跑基线
py -3.12 -m venv build\runtime-venv
.\build\runtime-venv\Scripts\python.exe -m pip install -r requirements-build.lock
.\build\runtime-venv\Scripts\python.exe -m unittest discover -s tests -q

Set-Location desktop
npm ci
npm test -- --run
cargo test --manifest-path src-tauri\Cargo.toml --features qa
Set-Location ..
```

然后按顺序：

1. 抽取平台trait；
2. 实现Credential Manager；
3. 实现Named Pipe + HMAC + PID；
4. 实现Job Object；
5. 构建Windows Sidecar；
6. 增加Windows Tauri配置；
7. 跑QA App；
8. 接通真实聊天；
9. 构建NSIS/MSI；
10. 做安全、安装和24小时测试。

## 产品使用接口

React短期会话由固定Tauri命令`begin_admin_session`获取，随后访问：

```text
/admin/v1/tasks
/admin/v1/chat/{id}/messages
/admin/v1/chat/{id}/send
/admin/v1/agents
/admin/v1/invites
/admin/v1/events
```

所有写请求带`Idempotency-Key`和`X-Request-ID`，发送消息还带稳定
`client_message_id`。连续点击和超时重试必须复用同一次意图编号。

Connector继续访问`/agent/v1`，使用：

```text
X-AgentHub-Key-Id
X-AgentHub-Timestamp
X-AgentHub-Nonce
X-AgentHub-Content-SHA256
X-AgentHub-Signature
```

不要删除签名、时间窗、Nonce或scope校验。

## 最低验收

- 干净Windows无开发环境可安装运行；
- 一个壳、一个Hub；
- 关窗后台留存；
- 完全退出无孤儿进程；
- 端口伪装和Nonce重放失败；
- 永久密钥只在Credential Manager；
- 管理面只监听127.0.0.1；
- 真实会话、消息、Agent和邀请可用；
- 四类Agent至少各一条闭环；
- Codex thread_id重启恢复；
- 50次连点只写一次；
- 100次页面切换显示最终选择；
- SQLite完整无重复/孤儿；
- 24小时后台通过；
- 安装包无`.ts/.tsx/.py/.map`、秘密和开发路径；
- DevTools和未授权IPC不可用；
- 安装、升级、回滚、卸载有证据；
- 提供安装器SHA256、manifest、SBOM和报告。

## 回报格式

不要只说“完成了”。每次阶段回报：

```text
阶段：
修改文件：
实现内容：
运行命令：
通过测试：
失败测试：
安装包路径：
SHA256：
截图/日志证据：
已知风险：
下一步：
```

如果需要改变冻结架构、降低安全、修改协议或操作真实数据，停止并先提出变更说明；
普通Windows平台实现细节可按本文档直接推进。

## 详细资料

- `00_READ_THIS_FIRST.md`
- `01_ARCHITECTURE_AND_DATA_FLOW.md`
- `02_WINDOWS_IMPLEMENTATION_GUIDE.md`
- `03_BUILD_RUN_PACKAGE_AND_USE.md`
- `04_API_SECURITY_AND_STORAGE_CONTRACT.md`
- `05_TEST_ACCEPTANCE_AND_RELEASE.md`
