# 04｜API、安全与存储契约

## 1. 不得破坏的命名空间

桌面UI使用：

```text
/admin/v1
```

远端Connector使用：

```text
/agent/v1
```

Hub内部可以继续把它们规范化到现有`/api`实现，但外部调用方不得依赖内部旧路径。
Windows适配不重命名接口，不为Windows另开一套业务API。

## 2. 桌面管理接口

React当前使用的主要接口：

```text
GET    /admin/v1/tasks?archived=1
POST   /admin/v1/tasks
POST   /admin/v1/tasks/{id}/archive
POST   /admin/v1/tasks/{id}/restore
DELETE /admin/v1/tasks/{id}

GET    /admin/v1/chat/{task_id}/messages?limit=100&before=...
POST   /admin/v1/chat/{task_id}/send

GET    /admin/v1/agents
PATCH  /admin/v1/agents/{id}/name
POST   /admin/v1/agents/{id}/pause
POST   /admin/v1/agents/{id}/resume
POST   /admin/v1/agents/{id}/ping
POST   /admin/v1/agents/{id}/repair
POST   /admin/v1/agents/{id}/pairing-invite
DELETE /admin/v1/agents/{id}/delete

POST   /admin/v1/invites
GET    /admin/v1/invites
POST   /admin/v1/invites/{id}/approve
POST   /admin/v1/invites/{id}/reject

GET    /admin/v1/events?after_seq=<seq>&limit=500
```

请求/响应字段以当前`desktop/src/api.ts`和Hub测试为准。Windows Agent若需要调整，
必须同时修改Hub、React、测试和协议版本，不能只在Windows端猜字段。

## 3. 管理会话

永久管理Token只允许Rust从Credential Manager读取。React通过固定命令：

```text
begin_admin_session
```

由Rust向本机Hub调用：

```text
POST /admin/v1/session/bootstrap
Authorization: Bearer <永久管理Token>
```

Hub返回短期：

```text
session
csrf_token
expires_at
```

React后续请求携带短期Session和CSRF。永久Token不得出现在：

- React变量持久化；
- localStorage/sessionStorage；
- Cookie；
- URL；
-进程参数；
- 环境变量；
- 日志；
- 崩溃报告；
- 诊断包。

401时React可刷新Session并对安全请求重试一次。不得无限401循环；写请求重试必须
复用幂等键。

## 4. 写请求幂等

所有可重试变更请求：

```text
Idempotency-Key: <8至160位允许字符>
X-Request-ID: <请求追踪ID>
```

消息发送还带：

```json
{
  "sender": "user",
  "content": "内容",
  "client_message_id": "<稳定UUID>"
}
```

允许字符和校验以当前Hub实现为准。幂等记录必须绑定：

```text
HTTP method
规范化path
body hash
```

相同键不同内容是冲突，不是复用。Hub在同一用户意图的重复请求中返回第一次业务
结果，不重复写业务表或Outbox。

## 5. Connector签名

Agent请求使用设备级凭据与Ed25519签名。现有关键头：

```text
X-AgentHub-Key-Id
X-AgentHub-Timestamp
X-AgentHub-Nonce
X-AgentHub-Content-SHA256
X-AgentHub-Signature
```

Canonical request：

```text
METHOD + "\n"
+ normalized_path + "\n"
+ timestamp + "\n"
+ nonce + "\n"
+ body_sha256
```

安全要求：

- 时间戳限制在允许窗口，当前目标为约±60秒；
- Nonce一次有效；
- Content SHA256与实际原始请求体一致；
- 先验证设备状态和scope；
- 删除/暂停设备后立即失效；
- 关键写请求仍使用Idempotency-Key；
- 失败日志不打印签名、私钥或完整邀请。

Windows桌面壳不需要替换Connector签名协议。

## 6. Host、Origin、CSRF与CSP

管理API防御恶意网页访问localhost：

- 校验`Host`；
- 校验`Origin`；
- 管理会话短期；
- 变更请求要求CSRF；
- bootstrap只有Rust持有永久凭据；
- 响应包含安全头；
- 限流；
- 不使用宽泛CORS。

生产CSP保持最小：

```text
default-src 'self'
script-src 'self'
style-src 'self' 'unsafe-inline'
img-src 'self' data: blob:
font-src 'self'
connect-src 'self' ipc: http://ipc.localhost
            http://127.0.0.1:8765 ws://127.0.0.1:8765
object-src 'none'
frame-src 'none'
base-uri 'none'
form-action 'none'
```

如果样式构建能去掉`unsafe-inline`可进一步收紧，但不能为了Windows接入远程CDN、
任意HTTP或`*`。

## 7. 端口与Plane

```text
管理面：127.0.0.1:8765
QA管理面：127.0.0.1:18765
Agent面：默认关闭
```

启用Agent面时必须由用户选择具体地址。管理面和Agent面即使由同一FastAPI进程提供，
认证、路由和监听策略仍应逻辑隔离。

## 8. SQLite

建议数据位置：

```text
%LOCALAPPDATA%\t聊\data\agenthub.db
```

要求：

- WAL模式；
- 外键开启；
- schema版本检查；
- 同一数据目录只允许一个Hub写；
- 写操作和Outbox同一事务；
- 使用SQLite Backup API做在线一致性备份；
- 每次迁移前备份；
- 迁移后验证schema和`PRAGMA integrity_check`；
- 应用旧版本不得打开不兼容的新schema写入。

不要在Hub运行时用普通文件复制单独复制`.db`而忽略`-wal`和`-shm`。

## 9. 数据库版本与回滚

每个应用版本声明支持的schema范围，例如：

```text
App 0.1.2 supports schema N..N
```

升级：

1. maintenance；
2. 停止新写入；
3. checkpoint/SQLite Backup API；
4. 记录旧App和数据库备份；
5. 迁移；
6. schema验证；
7. 健康检查；
8. 成功提交。

失败：

- 停止新Hub；
- 恢复旧App；
- 恢复迁移前数据库备份；
- 验证旧App支持的schema；
- 记录不含消息正文的失败证据。

## 10. 数据访问与脱敏

### 日志允许

- 时间；
- 版本；
- 状态转换；
- 错误类型；
- 脱敏ID；
- HTTP状态码；
- 重试次数；
- 进程PID；
- 不敏感性能指标。

### 日志禁止

- Token；
- bootstrap secret；
- nonce完整值；
-私钥；
- 邀请完整链接；
- Cookie/Session/CSRF；
- 消息正文；
- 设备Credential；
- 数据库完整内容；
- 用户主目录中的绝对源码路径。

诊断包只包含版本、状态、脱敏日志摘要、目录权限结果和健康信息。导出前再执行一层
敏感规则扫描。

## 11. Tauri能力

生产能力文件只允许：

- 固定自有命令；
-必要的事件listen/unlisten；
- 窗口/托盘正常能力；
- 明确拒绝DevTools。

禁止`core:default`带来未审计的多余能力。每新增一个权限必须回答：

1. 哪个UI动作需要？
2. 是否能用更窄的自有命令？
3. 参数是否固定目标？
4. 被恶意React调用时最坏后果是什么？
5. 有无测试证明未授权调用被拒绝？

## 12. 版本一致性

启动时校验：

```text
App version
React build version
Hub version
Connector protocol version
runtime-manifest hash
schema version
```

不兼容时进入明确的`failed`或`maintenance`页面，不要勉强运行。版本和Hash可以记录，
但不要把签名私钥或永久秘密放入manifest。

## 13. 更新Manifest目标格式

未来更新Manifest至少：

```json
{
  "version": "0.1.3",
  "platform": "windows",
  "arch": "x86_64",
  "min_app_version": "0.1.2",
  "min_schema_version": 1,
  "hub_version": "2.0.1",
  "download_url": "https://...",
  "size": 123456,
  "sha256": "...",
  "signature": "...",
  "signing_key_id": "release-key-1"
}
```

下载URL必须是可信更新源；先验证Manifest签名，再下载，再验证Hash和安装器签名。
