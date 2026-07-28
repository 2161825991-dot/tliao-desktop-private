# t聊 安全与缺陷测试报告

日期：2026-07-17

## 结论

- **本机及可信局域网邀请制 Beta：可以使用。** 本轮确认的高优先级缺陷已修复，新版桌面 App 已重建并在正式数据上启动。
- **公司级云端正式上线：暂不通过。** 当前 `agent-hub-cloud` 只有架构和资源文档，没有可部署的云端业务服务、租户体系、PostgreSQL/Redis 实现或阿里云环境。
- 本报告不能证明软件能够抵御所有未知漏洞、供应链零日漏洞或大规模 DDoS。公开上线前仍需要独立渗透测试和云侧 WAF/Anti-DDoS 验收。

## 数据保护

- 正式数据库测试前备份：`~/Library/Application Support/Agent Hub/Pre-Security-QA-20260717-134348.db`
- 升级前后数据库完整性：`PRAGMA integrity_check = ok`
- 升级前后数据数量一致：3 个 Agent、9 个群聊、309 条消息
- 测试使用临时数据库和独立端口；Mac OpenClaw/ClawX 未停止、未重配、未删除。

## 已修复缺陷

| 级别 | 缺陷 | 修复结果 |
|---|---|---|
| 高 | ACK 对象级越权，Agent 可确认其他 Agent 的消息 | ACK 必须属于当前设备且处于 leased 状态；重复 ACK 幂等 |
| 高 | Host/DNS rebinding 校验可被畸形端口绕过 | 严格解析 authority、端口、账号信息和非法字符 |
| 高 | 慢请求头与 Transfer-Encoding/Content-Length 混用 | 首请求头 5 秒超时；拒绝 Transfer-Encoding 和歧义报文 |
| 中 | 负数分页触发 SQLite `LIMIT -1`，可读取全部事件 | 拒绝负数/零 limit 和负 cursor；高 limit 统一封顶 |
| 中 | JSON 类型混淆可造成 500 或写入异常字段 | 路由白名单和字段类型集中校验，未知字段直接 400 |
| 中 | Agent 消息重试会重复产生 relay/notice 副作用 | 主消息命中幂等键后立即返回，不重复创建派生消息 |
| 中 | OpenClaw/Hermes 实例选择与首条消息存在竞态 | inbox 下发选定实例，连接器处理消息前先切换实例/profile |
| 中 | MCP Hub URL 可尝试非预期协议或跳转 | 仅允许有效 HTTP(S) origin/API 相对路径，禁止自动重定向 |
| 低 | 弹窗打开后背景仍可键盘聚焦 | 增加 inert、焦点循环和关闭后焦点恢复 |

## 自动化结果

- 单元、迁移、产品化、零配置接入：**35/35 通过**
- `pip-audit`：runtime/server/build 三份锁定依赖均未发现已知漏洞
- Bandit：高危 0、中危 0；动态 SQL 位置已逐项确认使用绑定参数
- Semgrep：219 条 Python/JavaScript 规则，0 findings
- 发布安全扫描：通过；GitHub release/bootstrap 的 Ed25519 清单签名均验证通过
- Python 编译检查、Node 语法检查：通过

## 动态安全测试

- 已覆盖：CORS、CSRF、DNS rebinding、Host 注入、BOLA、Token/设备签名、Nonce 重放、XSS、SQL/命令注入探针、路径穿越、超大请求体、深层 JSON、类型混淆、请求走私和慢请求头。
- 前端标题与消息中的 `<img onerror>`、`<svg onload>` 均按文本渲染，没有执行脚本。
- 限流生效：心跳第 13 次、邀请读取第 21 次和连续错误认证均返回 `429 + Retry-After`。
- 过载保护生效：并发长轮询超过上限时返回 503，服务随后继续健康。

## 并发与故障结果

- 健康接口：5000 请求、并发 100，失败 0，约 1591.76 RPS，P95 84 ms。
- SQLite 写入：1200 请求、并发 50，全部 201，约 354.9 RPS，P95 320.4 ms；数据库准确保存 1200 条且完整性为 ok。
- 20 个设备并发认领同一邀请：仅 1 个成功，其余 19 个 409。
- 20 次相同幂等消息并发提交：只保存 1 条业务消息。
- 写入过程中强杀并重启：已确认成功的 45 条全部保留，0 条已确认消息丢失；未确认但已提交的请求按至少一次语义由幂等键消除重复效果。

## UI 与打包

- 1024x640、1280x800、1440x900 均无页面溢出，输入区始终可见。
- 添加 Agent 邀请、二维码、消息发送、XSS 转义和弹窗键盘焦点已验证。
- 独立 App 已重建：`/Users/mhc/Desktop/t聊.app`
- DMG：`dist/t聊-2.0.0-macOS-arm64.dmg`
- DMG SHA256：`8127dca2f326c4f777c8506852f1a4e26b4614da7dc423c58956574fc717efed`
- `codesign --verify --deep --strict` 和 DMG 校验通过。
- 当前签名仍是 ad-hoc，TeamIdentifier 为空；本机 Gatekeeper 强制检查处于关闭状态，因此不能视为外部分发验收。

## 上线阻断项

1. 实现真正的云端运行时：组织/租户、账号、邀请、房间、消息、回执、设备凭据、PostgreSQL Outbox、Redis 在线路由和 Worker。
2. 建立阿里云 staging/production：VPC、ALB/API Gateway、TLS、WAF、Anti-DDoS、RDS PostgreSQL、Tair/Redis、OSS、KMS、日志和监控告警。
3. 完成云端 1000 Agent 容量测试，以及 200 RPS 持续 60 分钟、500 RPS 突发 5 分钟的正式验收。
4. 在真实 Windows OpenClaw、Windows Hermes、macOS/Linux 客户端完成邀请、审批、入群、首次回复、断网重连和开机恢复验收。
5. 将前端内联脚本和样式拆出或使用 nonce/hash，移除 CSP 中的 `unsafe-inline`。
6. 获取 Apple Developer ID，完成 hardened runtime、公证和未关闭 Gatekeeper 的干净 Mac 安装测试。
7. 完成独立第三方渗透测试、隐私与数据合规评审、备案/等保适用性评估、备份恢复演练和事故响应演练。

## 发布建议

- 当前版本可以继续用于本机和可信局域网邀请制 Beta。
- 不要把 Mac 的 `8765` 端口直接映射到公网。
- 公司云端正式上线应在上述阻断项全部关闭后，再按 3、20、100、500、1000 Agent 分批放量。
