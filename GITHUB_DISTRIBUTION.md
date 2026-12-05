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

## Windows 接入检查

这里的 Windows 接入指 Windows 上的 Agent 连接到已经运行的 t聊 Hub。新建邀请后，展开
“在 Windows 接入”，复制 PowerShell 命令到目标电脑运行，再回到桌面批准接入。

下载 GitHub 文件后，还要执行对应 Hub 生成的邀请命令，Hub 才会收到连接请求。
Mac 设置中的二维码服务于 Android 手机绑定。两个入口及常见错误见[常见故障与处理](docs/TROUBLESHOOTING.md#邀请命令和二维码怎么选)。

- 邀请地址是 `localhost` 或 `127.0.0.1` 时，另外一台电脑无法使用。检查 Hub 是否已经开启远程 Agent 接入并拿到可信局域网或 Tailscale 地址，然后重新创建邀请。
- 在 Windows PowerShell 执行 `Test-NetConnection <邀请里的主机地址> -Port <邀请里的端口>`。缺省端口是 8765。TCP 不通时检查 Hub 是否仍在运行、两台电脑是否共用可达网络，以及防火墙是否允许该私网连接。若邀请使用 Tailscale 地址，Windows 也需要能访问对应 Tailnet。
- 出现 `t聊 bootstrap checksum mismatch` 或签名清单不一致时，先确认 Hub 安装包是否内置固定版本的连接器发布元数据。更换桌面安装包或连接目标后，从桌面重新生成邀请再试。
- 若显示请求已提交，在 Hub 上批准该 Windows Agent 后再验证心跳与收发。排查只需报错或脱敏截图，邀请、配置与日志中的设备凭据保留在本机。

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

桌面打包时使用 `tools/prepare_connector_bundle.py` 指定的连接器 Git 提交。构建校验 Ed25519 清单和引导文件 SHA-256，只在 Hub 内嵌清单、签名、公钥和提交编号。后续连接器发布后，通过更新固定提交和重建桌面包推进版本。
