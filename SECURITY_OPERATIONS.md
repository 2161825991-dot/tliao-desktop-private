# t聊安全部署与运行边界

## 当前可用范围

当前桌面版适合：

- 同一台 Mac 本机管理。
- 通过 Tailscale 或其他可信私网接入远程 Agent。
- SQLite 桌面模式，建议不超过约 100 个活跃 Agent。

当前版本不批准：

- 把 Mac 的 `8765` 端口直接映射到公网。
- 使用反向代理把完整管理 API 暴露给远端。
- 把 SQLite 桌面模式当作 500 Agent 的生产集群。
- 宣称可以防住所有未知漏洞或无限规模 DDoS。

## 网络边界

- 管理面只允许监听回环地址，默认 `127.0.0.1:8765`。
- Agent 面默认只在检测到本机 Tailscale IPv4 时启用。
- `--host 0.0.0.0`、公网 Agent 地址、链路本地地址和非本机网卡地址会被拒绝。
- 普通局域网只能通过显式 `AGENT_HUB_ALLOW_LAN=1` 开启；该模式只用于可信、隔离的 LAN，优先使用 Tailscale。
- `/healthz` 仅返回存活状态，不进入业务限流桶，但仍受 Host 校验、请求大小和并发上限保护；`/status` 和安全控制台必须认证。

## 认证与权限

- Native App 将管理凭据保存在 macOS Keychain。独立密钥助手在 App 数据目录中保持固定身份，升级时不会因 App 重建而触发授权卡死；助手拒绝终端直接调用，文件哈希变化时 App 停止启动而不是轮换凭据。
- 浏览器管理会话使用 `HttpOnly`、`SameSite=Strict` Cookie，写操作同时校验 CSRF Token。
- 远程 Agent 使用独立的 256 位设备凭据；服务端只保存哈希和加密恢复副本。
- 设备请求支持 Ed25519 签名、60 秒时间窗、Nonce 和正文哈希，重复 Nonce 会被拒绝。
- 管理面与 Agent 面使用不同路由和权限矩阵；设备只能访问自身及其所在群聊的数据。
- 连续认证失败会触发指数封禁；成功认证后才清除该来源的失败状态。

## 默认限额

| 类型 | 默认限制 |
| --- | --- |
| 邀请读取 | 20 次/分钟/IP |
| 邀请认领 | 5 次/分钟/IP |
| Agent 心跳 | 12 次/分钟/设备 |
| Agent 发消息 | 60 次/分钟/设备 |
| 群聊总发送 | 300 次/分钟/群 |
| 管理写操作 | 30 次/分钟/会话 |
| 普通 JSON | 256KB |
| 单条消息 | 64KB |
| 诊断信息 | 16KB |
| URL | 4KB |
| 请求头 | 16KB |

单节点并发槽为 256，排队上限为 512；限流返回 `429 + Retry-After`，过载返回 `503`。

## 数据与日志

- App 数据目录权限为 `700`；数据库、日志、备份和敏感文件为 `600`。
- 旧数据迁移只在内存中保留凭据回滚副本；Keychain 模式不会把旧 Token 或设备密钥写入迁移备份。
- SQLite 使用 WAL、`BEGIN IMMEDIATE` 和条件更新保护认领、租约、ACK、任务状态及命令领取。
- 每日加密备份保留 7 份，每周保留 4 份；每月执行恢复完整性验证。
- 运行事件保留 14 天，安全事件保留 90 天；日志会脱敏并按大小轮换。
- “一键锁定”暂停新邀请和 Agent 投递，但不删除 Agent、群聊或历史消息。

## 发布门禁

每次发布至少执行：

```bash
build/runtime-venv/bin/python -m unittest -v \
  tests.test_security_hardening \
  tests.test_productization \
  tests.test_zero_config_onboarding
build/runtime-venv/bin/python tools/security_scan.py
uvx --from pip-audit pip-audit --disable-pip --require-hashes -r requirements-runtime.lock
uvx bandit -q -r server.py agenthub_security.py github-release tools -ll -ii -s B608
uvx semgrep scan --config p/python --config p/javascript --error \
  server.py agenthub_security.py github-release tools
```

发布文件必须通过 Ed25519 清单签名和 SHA256 校验。Windows PowerShell 文件还要在 Windows CI 中通过解析，并按 `github-release/WINDOWS_E2E_ACCEPTANCE.md` 做真实端到端验收。

本机最终门禁结果：

- 29 项安全、产品化和零配置接入回归测试通过。
- `pip-audit` 对运行、构建和服务端三份锁文件均未发现已知漏洞。
- Bandit 中高危结果为 0；Semgrep 219 条规则结果为 0。
- 34 个 GitHub 可分发文件均纳入 Ed25519 发布清单。
- `/healthz` 负载冒烟：200 RPS 持续 10 秒和 500 RPS 持续 5 秒均为 0 错误，P95 分别为 7.95ms 和 14.2ms。

负载冒烟只验证当前单机 HTTP 路径和过载保护，不等同于 500 Agent 业务容量认证。

## 500 Agent 生产模式

500 Agent、持续 200 RPS、突发 500 RPS 的正式目标需要 PostgreSQL、Redis、持久化 Outbox、共享限流与跨进程通知。目前这些集群组件尚未接入业务代码。

正式公网发布前还必须完成：

1. PostgreSQL + Redis 后端和迁移工具。
2. 500 Agent、200 RPS 持续 60 分钟及 500 RPS 突发 5 分钟验收。
3. Hub、数据库、Redis、磁盘满、断网和时钟偏差故障测试。
4. 独立渗透测试。
5. 托管 TLS、WAF 与 DDoS 防护。

在这些门禁完成前，只把当前版本视为本机和可信私网产品。
