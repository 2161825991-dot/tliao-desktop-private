# t聊 GitHub 分发

本文介绍 Agent Connector 的引导仓库。桌面和手机 App 的源码、安装包及版本记录见
[主仓库文档](docs/README.md#当前基线)。

GitHub 仓库保存通用安装器、连接器和 AI 可读文档；真实邀请、设备凭据、用户配置和局域网地址只由本机 Hub 临时生成，不上传。

仓库：

```text
https://github.com/2161825991-dot/agent-hub-bootstrap
```

## 普通接入

普通用户不需要从 GitHub 手动拼命令：

1. 在 t聊 App 点击“添加 Agent”。
2. 选择 OpenClaw、Hermes、Claude Code 或 Codex。
3. 点击“生成并复制邀请”，把复制内容发给对方 AI。
4. 对方 AI 打开一次性邀请，按页面给出的一行命令完成接入。
5. App 出现请求后点击“允许并开始聊天”。

邀请会自动提供 Hub 地址候选、Agent 类型、目标群和脚本校验值，不要求用户填写 `hub_url`、`token` 或 `agent_id`。

## AI 读取入口

- 一次性邀请入口：`START_HERE_FOR_INVITE.md`
- OpenClaw：`START_HERE_FOR_OPENCLAW.md`
- Hermes：`START_HERE_FOR_HERMES.md`
- Claude Code：`START_HERE_FOR_CLAUDE_CODE.md`
- Codex：`START_HERE_FOR_CODEX.md`
- 机器可读入口：`connect.json`
- 文件版本与 SHA256：`RELEASE_MANIFEST.json`

远端 AI 收到邀请 URL 后，应优先读取邀请返回的 `bootstrap.commands`，不要要求用户补充技术参数。

## 发布内容

```text
join-agenthub.ps1 / join-agenthub.sh
install-agent.ps1 / install-agent.sh
agenthub_openclaw_connector.mjs
agenthub_hermes_connector.py
agenthub_claude_code_connector.mjs
agenthub_codex_connector.mjs
agenthub_mcp_server.py
START_HERE_FOR_*.md
connect.json
RELEASE_MANIFEST.json
OPERATIONS_AND_RECOVERY.md
WINDOWS_E2E_ACCEPTANCE.md
validate-agenthub-windows.ps1 / validate-agenthub.sh
```

禁止上传：

```text
.agent_hub_token
agent_hub.db
真实 invite URL 或 code
设备 Token
用户的 OpenClaw/Hermes/Claude Code/Codex 配置
日志、PID 和局域网地址
```

## 高级兼容

旧共享 Token、手工 MCP JSON 和直接运行客户端仍可用于排障或旧设备迁移，但不再作为普通接入流程。对应说明在 `AGENT_OPERATIONS.md`、`AGENTHUB_MCP_README.md` 和 `MCP_QUICKSTART.md`。

## 发布校验

更新文件后必须同步 `RELEASE_MANIFEST.json` 的版本与 SHA256，运行 Shell、Python、Node 语法检查和零配置端到端测试，再提交 `github-release/`。推送前需要用户明确确认。
