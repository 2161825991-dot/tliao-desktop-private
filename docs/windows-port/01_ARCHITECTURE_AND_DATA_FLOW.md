# 01｜架构、进程与数据流

## 1. 冻结技术栈

| 层 | 技术 | 职责 |
| --- | --- | --- |
| 桌面UI | React 19 + TypeScript + Vite | 会话、聊天、Agent、设置 |
| 原生壳 | Tauri 2 + Rust | 窗口、托盘、进程、密钥、更新 |
| 本地业务服务 | Python + FastAPI | API、任务、会话、Agent路由 |
| 数据库 | SQLite WAL | 业务表、Outbox、事件 |
| Agent执行 | Node/Python Connector + CLI | 常驻连接、调用Agent CLI |
| 工具扩展 | MCP | 可选工具接入，不作为消息总线 |

不在 Windows 复现阶段重新选择 Electron、C#、Flutter、Go 或重写 Python Hub。
Windows 原生适配使用 Rust/Windows API，因为它属于 Tauri Runtime 的职责。

## 2. 运行时进程模型

```text
t聊.exe（Tauri/Rust）
├── WebView2
│   └── React生产静态资源
├── Hub Supervisor
│   ├── Windows Credential Manager
│   ├── Named Pipe身份通道
│   ├── Job Object
│   ├── 单实例与数据锁
│   └── 生命周期状态机
└── AgentHubServer.exe（Python Sidecar）
    ├── FastAPI：127.0.0.1:8765
    ├── SQLite WAL
    ├── Outbox/Event Dispatcher
    └── 可选Agent私网监听

远端电脑
└── Agent Connector常驻进程
    ├── 注册、心跳、Inbox、ACK、结果回传
    └── 调用OpenClaw/Codex/Claude Code/Hermes CLI
```

React 不启动 Hub，不直接访问 Credential Manager，不管理进程，也不接触永久
密钥。Rust 不代理所有业务数据；Rust只负责发放短期管理会话，然后React直接访问
Hub `/admin/v1`。

## 3. React、Rust与Hub边界

### React通过Tauri Command调用Rust

只允许固定命令：

```text
get_runtime_config
get_runtime_status
start_hub
restart_hub
begin_admin_session
set_launch_at_login
complete_onboarding
set_agent_plane_enabled
export_diagnostics
open_logs_directory
check_update
install_update
notify_new_message
show_window
hide_window
quit_app
```

严禁提供：

```text
execute_shell(command)
read_any_file(path)
write_any_file(path)
spawn_any_process(path)
read_environment(name)
http_request(any_url)
toggle_devtools()
```

### React直接访问Hub

React使用短期Session和CSRF访问：

```text
http://127.0.0.1:8765/admin/v1/...
```

业务请求不需要：

```text
React → Rust → Hub
```

否则Rust会成为无意义代理，增加协议重复和攻击面。

### Connector访问Hub

Connector继续使用：

```text
/agent/v1/...
```

Connector不知道React、Tauri和本地桌面事件。Hub是业务事实来源。

## 4. 启动时序

```text
用户启动t聊.exe
  ↓
OS/Tauri单实例检查
  ├─ 已运行：唤醒已有窗口并退出新进程
  └─ 未运行：继续
  ↓
Rust打开数据目录独占写锁
  ↓
从Credential Manager读取或生成永久设备秘密
  ↓
创建受当前用户ACL保护的Named Pipe
  ↓
生成一次性bootstrap_secret和nonce
  ↓
创建Job Object并启动AgentHubServer.exe
  ↓
通过Sidecar stdin发送一次性bootstrap JSON
  ↓
Hub连接Named Pipe并返回HMAC证明
  ↓
Rust校验HMAC、Hub PID、版本和端口
  ├─ 失败：终止本壳拥有的Job，显示错误
  └─ 成功：销毁bootstrap材料
  ↓
检查http://127.0.0.1:8765/healthz
  ↓
状态running，React申请短期管理Session
```

不能只因为8765返回200就信任该服务。端口可能被其他软件抢占或伪装。

## 5. Sidecar身份握手

Rust生成：

```text
bootstrap_secret = 32字节密码学随机数
nonce = 32字节密码学随机数
```

Hub返回：

```text
hub_pid
hub_version
listen_port
proof
```

其中：

```text
proof = HMAC-SHA256(
  bootstrap_secret,
  nonce || hub_pid || hub_version || listen_port
)
```

编码格式必须固定，不允许一端用字符串拼接、另一端用不明确JSON。建议使用：

```text
nonce_bytes
|| hub_pid的8字节大端无符号整数
|| hub_version UTF-8长度前缀+内容
|| listen_port的2字节大端无符号整数
```

如果必须保持当前字符串格式，Windows实现要与macOS现有实现逐字节兼容，并增加
固定测试向量。

握手约束：

- Named Pipe仅允许当前登录用户和SYSTEM；
- Rust是Pipe Server，Hub是Pipe Client；
- `bootstrap_secret`不进入命令行、环境变量、磁盘或日志；
- Nonce单次有效且有短超时；
- Rust核对Named Pipe客户端PID等于刚启动的Sidecar PID；
- Hub返回的PID也必须一致；
- 握手结束立即清零内存中的一次性材料；
- 任意失败都不建立管理信任。

## 6. Hub Supervisor状态机

```text
stopped
  ↓
checking
  ├─ 已有可信Hub → running
  └─ 无可信Hub → starting
                    ↓
              authenticating
               ├─ 成功 → running
               └─ 失败 → failed

running
  ├─ 暂时异常 → degraded
  ├─ 用户重启 → restarting
  └─ 完全退出 → stopped

degraded
  ├─ 恢复 → running
  └─ 连续失败 → restarting

restarting
  ├─ 成功 → running
  └─ 超限 → failed
```

规则：

- 启动健康等待最多15秒；
- 单次网络抖动不立即判死；
- 5分钟最多自动恢复3次；
- 启动等待不能持有阻塞整个窗口的全局锁；
- 同一时间只有一个start/restart动作；
- 只终止由当前壳创建且仍在Job Object中的进程；
- 完全退出先请求优雅停止，超时后终止Job；
- 休眠唤醒和网络切换后重新检查，不盲目再启动一个Hub。

## 7. 业务写入与事件一致性

所有需要驱动UI恢复的写操作采用同一SQLite事务：

```text
BEGIN IMMEDIATE
  INSERT/UPDATE 业务表
  INSERT outbox_events
COMMIT
```

禁止：

```text
先提交消息
再由另一个线程尝试生成事件
```

否则会出现“数据库有消息，UI永远收不到事件”。

全局事件序号采用SQLite：

```sql
seq INTEGER PRIMARY KEY AUTOINCREMENT
```

React保存：

```text
last_applied_seq
```

恢复：

```text
GET /admin/v1/events?after_seq=<last>&limit=500
```

重复事件按`seq`和实体版本幂等忽略。v1不引入`event_delivery`；未来出现Relay、
多租户或多消费者时再引入`consumer_offsets`。

## 8. 消息写入幂等

每次用户“发送一次”的意图生成稳定：

```text
client_message_id
Idempotency-Key
X-Request-ID
```

React连续点击、超时重试或响应丢失时必须复用同一意图编号。Hub发现相同
Idempotency-Key和相同请求内容时返回第一次结果；编号相同但请求内容不同时返回
冲突，不能静默覆盖。

## 9. 管理面与Agent面

### 管理面

- 固定`127.0.0.1:8765`；
- 不绑定`0.0.0.0`；
- 只接受合法Host/Origin；
- Session短期有效；
- 变更请求要求CSRF；
- Rust的永久管理秘密不进入React。

### Agent面

- 默认关闭；
- 用户首次创建远程邀请时明确开启；
- 只绑定用户选择的RFC1918或Tailscale地址；
- 不自动绑定公网网卡；
- 使用设备密钥、Ed25519签名、Nonce和时间窗；
- HTTP轮询仍为可靠补拉路径，WebSocket不作为本轮阻塞项。

## 10. 数据目录

Windows建议使用：

```text
%LOCALAPPDATA%\t聊\
├── data\
│   └── agenthub.db
├── logs\
├── config\
├── backups\
├── updates\
└── runtime.lock
```

应用程序文件位于安装目录；用户数据永远不写进安装目录。不要把SQLite、WAL、
日志和备份放入Program Files，也不要依赖当前工作目录。

永久秘密位于Windows Credential Manager，不位于上述目录。

## 11. 关闭、隐藏与退出

- 点击窗口关闭：隐藏窗口，Hub继续运行；
- 点击托盘图标：恢复并聚焦同一个窗口；
- 再次启动应用：唤醒已有实例；
- “彻底退出”：停止自动恢复，优雅关闭Hub，释放锁，退出；
- 系统关机：尽力优雅关闭，但数据库必须依赖SQLite事务/WAL保证异常安全；
- 卸载：默认保留用户数据；删除全部数据必须在App内二次确认。
