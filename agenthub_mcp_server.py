#!/usr/bin/env python3
"""
AgentHub MCP Server

Zero-dependency stdio MCP server that exposes the local t聊 HTTP API
as MCP tools. It is intentionally small and conservative so OpenClaw/Hermes
can use it without installing extra packages.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "agenthub.env"
TOKEN_PATH = ROOT / ".agent_hub_token"
INSTALLATION_PATH = ROOT / "installation-id"


def read_env_file(path):
    values = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"')
    return values


def normalize_hub_base_url(value):
    text = str(value or "").strip().rstrip("/")
    if not text or any(ord(char) < 32 for char in text):
        raise ValueError("Hub URL is empty or contains control characters")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Hub URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Hub URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Hub URL must not contain a query or fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Hub URL has an invalid port") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Hub URL has an invalid port")
    return urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, parsed.path.rstrip("/"), "", "")
    )


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP_OPENER = urllib.request.build_opener(NoRedirectHandler())


FILE_ENV = read_env_file(ENV_PATH)
DEFAULT_HUB_URL = normalize_hub_base_url(
    os.environ.get("AGENT_HUB_URL") or FILE_ENV.get("AGENT_HUB_URL") or "http://127.0.0.1:8765"
)
DEFAULT_HUB_URLS = [
    normalize_hub_base_url(url)
    for url in (os.environ.get("AGENT_HUB_URLS") or FILE_ENV.get("AGENT_HUB_URLS") or DEFAULT_HUB_URL).split(",")
    if url.strip()
]
if DEFAULT_HUB_URL not in DEFAULT_HUB_URLS:
    DEFAULT_HUB_URLS.insert(0, DEFAULT_HUB_URL)
DEFAULT_HUB_URLS = list(dict.fromkeys(DEFAULT_HUB_URLS))
DEFAULT_TOKEN = (
    os.environ.get("AGENT_HUB_TOKEN")
    or FILE_ENV.get("AGENT_HUB_TOKEN")
    or (TOKEN_PATH.read_text(encoding="utf-8").strip() if TOKEN_PATH.exists() else "")
)
DEFAULT_INVITE_URL = os.environ.get("AGENT_HUB_INVITE_URL") or FILE_ENV.get("AGENT_HUB_INVITE_URL") or ""
DEFAULT_INVITE_CODE = os.environ.get("AGENT_HUB_INVITE_CODE") or FILE_ENV.get("AGENT_HUB_INVITE_CODE") or ""
DEFAULT_AGENT_ID = os.environ.get("AGENT_HUB_ID") or FILE_ENV.get("AGENT_HUB_ID") or ""
DEFAULT_AGENT_NAME = os.environ.get("AGENT_HUB_NAME") or FILE_ENV.get("AGENT_HUB_NAME") or DEFAULT_AGENT_ID
DEFAULT_AGENT_ROLE = os.environ.get("AGENT_HUB_ROLE") or FILE_ENV.get("AGENT_HUB_ROLE") or "agent"


TOOLS = [
    {
        "name": "agenthub_read_invite",
        "description": "Read a one-time t聊 invite without requiring a long-lived token.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "invite_url": {"type": ["string", "null"]},
                "invite_code": {"type": ["string", "null"]},
                "hub_url": {"type": ["string", "null"]},
            },
        },
    },
    {
        "name": "agenthub_claim_invite",
        "description": "Claim a one-time invite, register the agent as pending approval, and save the returned connection credentials locally.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "invite_url": {"type": ["string", "null"]},
                "invite_code": {"type": ["string", "null"]},
                "hub_url": {"type": ["string", "null"]},
                "agent_id": {"type": "string"},
                "name": {"type": "string"},
                "role": {"type": ["string", "null"]},
                "platform": {"type": ["string", "null"]},
                "device_label": {"type": ["string", "null"]},
                "capabilities": {"type": ["object", "array", "null"]},
            },
        },
    },
    {
        "name": "agenthub_register_from_invite",
        "description": "Recommended one-step invite onboarding. Read, claim, register, persist MCP config, then wait for approval in the Hub app.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "invite_url": {"type": ["string", "null"]},
                "invite_code": {"type": ["string", "null"]},
                "hub_url": {"type": ["string", "null"]},
                "agent_id": {"type": "string"},
                "name": {"type": "string"},
                "role": {"type": ["string", "null"]},
                "platform": {"type": ["string", "null"]},
                "device_label": {"type": ["string", "null"]},
                "capabilities": {"type": ["object", "array", "null"]},
            },
        },
    },
    {
        "name": "agenthub_register",
        "description": "Register an agent with t聊 and mark it online.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "name": {"type": "string"},
                "role": {"type": "string"},
                "endpoint": {"type": ["string", "null"]},
            },
            "required": ["agent_id", "name", "role"],
        },
    },
    {
        "name": "agenthub_heartbeat",
        "description": "Send heartbeat for an agent.",
        "inputSchema": {
            "type": "object",
            "properties": {"agent_id": {"type": "string"}},
            "required": ["agent_id"],
        },
    },
    {
        "name": "agenthub_connection_report",
        "description": "Report this device's connector, MCP, runtime, and service state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "stage": {"type": "string"},
                "preflight_status": {"type": ["string", "null"]},
                "mcp_status": {"type": ["string", "null"]},
                "connector_status": {"type": ["string", "null"]},
                "service_status": {"type": ["string", "null"]},
                "last_error_code": {"type": ["string", "null"]},
                "last_error": {"type": ["string", "null"]},
            },
            "required": ["agent_id", "stage"],
        },
    },
    {
        "name": "agenthub_inbox",
        "description": "Get pending messages for an agent. Messages include conversation_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["agent_id"],
        },
    },
    {
        "name": "agenthub_send_message",
        "description": "Send a message to a user or agent through t聊.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": ["integer", "null"]},
                "from_agent": {"type": "string"},
                "to_agent": {"type": "string"},
                "type": {"type": "string"},
                "content": {"type": "string"},
                "conversation_id": {"type": ["string", "null"]},
                "reply_to": {"type": ["string", "null"]},
            },
            "required": ["from_agent", "to_agent", "type", "content"],
        },
    },
    {
        "name": "agenthub_ack",
        "description": "Acknowledge a message after it has been safely handled.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "string"},
                "agent_id": {"type": "string"},
            },
            "required": ["message_id", "agent_id"],
        },
    },
    {
        "name": "agenthub_claim_task",
        "description": "Claim a task for an agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent_id": {"type": "string"},
            },
            "required": ["task_id", "agent_id"],
        },
    },
    {
        "name": "agenthub_complete_task",
        "description": "Mark a task done and store a result.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent_id": {"type": "string"},
                "result": {"type": "string"},
            },
            "required": ["task_id", "agent_id", "result"],
        },
    },
    {
        "name": "agenthub_get_chat",
        "description": "Read chat messages for a task/group.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "agenthub_list_tasks",
        "description": "List tasks, optionally filtered by status, role, or priority.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": ["string", "null"]},
                "role": {"type": ["string", "null"]},
                "priority": {"type": ["string", "null"]},
            },
        },
    },
    {
        "name": "agenthub_status",
        "description": "Get t聊 status, agents, and delivery counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "agenthub_list_agents",
        "description": "List registered agents with online, paused, pending, and dead-letter status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "agenthub_ping_agent",
        "description": "Send a lightweight ping to an online agent to verify inbox/ack delivery.",
        "inputSchema": {
            "type": "object",
            "properties": {"agent_id": {"type": "string"}},
            "required": ["agent_id"],
        },
    },
    {
        "name": "agenthub_create_task",
        "description": "Create a group task/chat and deliver the first message to selected participants.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "text": {"type": "string"},
                "role": {"type": "string"},
                "priority": {"type": "string"},
                "participants": {"type": "array", "items": {"type": "string"}},
                "auto_mode": {"type": "string", "enum": ["manual", "balanced", "autonomous"]},
                "agent_policy": {"type": "string", "enum": ["quiet", "mentions", "team"]},
                "proactive_enabled": {"type": "boolean"},
                "message_limit": {"type": "integer", "minimum": 5, "maximum": 200},
            },
            "required": ["title", "text"],
        },
    },
    {
        "name": "agenthub_update_task_settings",
        "description": "Update a group/task collaboration policy.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "auto_mode": {"type": "string", "enum": ["manual", "balanced", "autonomous"]},
                "agent_policy": {"type": "string", "enum": ["quiet", "mentions", "team"]},
                "proactive_enabled": {"type": "boolean"},
                "message_limit": {"type": "integer", "minimum": 5, "maximum": 200},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "agenthub_list_decisions",
        "description": "List user decision requests created when agents @user.",
        "inputSchema": {
            "type": "object",
            "properties": {"status": {"type": ["string", "null"]}},
        },
    },
    {
        "name": "agenthub_resolve_decision",
        "description": "Mark a user decision request resolved.",
        "inputSchema": {
            "type": "object",
            "properties": {"decision_id": {"type": "integer"}},
            "required": ["decision_id"],
        },
    },
]

TOOL_BY_NAME = {tool["name"]: tool for tool in TOOLS}
PUBLIC_TOOL_NAMES = {
    "agenthub_read_invite",
    "agenthub_claim_invite",
    "agenthub_register_from_invite",
}


class McpError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def hub_request(method, path, body=None, use_auth=True, base_urls=None):
    headers = {"Content-Type": "application/json"}
    if use_auth and DEFAULT_TOKEN:
        headers["Authorization"] = f"Bearer {DEFAULT_TOKEN}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    last_error = None
    candidates = base_urls or DEFAULT_HUB_URLS
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise McpError(-32602, "t聊 API path must be relative to the configured Hub")
    for candidate in candidates:
        try:
            base_url = normalize_hub_base_url(candidate)
        except ValueError as exc:
            last_error = exc
            continue
        url = base_url + path
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with HTTP_OPENER.open(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code >= 500:
                last_error = f"HTTP {exc.code}: {detail[:300]}"
                continue
            raise McpError(-32001, f"t聊 HTTP {exc.code}: {detail[:1000]}")
        except Exception as exc:
            last_error = exc
    raise McpError(-32002, f"t聊 request failed for all configured URLs: {last_error}")


def resolve_invite(args):
    invite_url = (args.get("invite_url") or DEFAULT_INVITE_URL or "").strip()
    invite_code = (args.get("invite_code") or DEFAULT_INVITE_CODE or "").strip()
    hub_url = (args.get("hub_url") or "").strip().rstrip("/")
    if invite_url:
        parsed = urllib.parse.urlparse(invite_url)
        try:
            invite_base_url = normalize_hub_base_url(f"{parsed.scheme}://{parsed.netloc}")
        except ValueError:
            raise McpError(-32602, "invite_url must be an http(s) URL")
        parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[-2] != "invites":
            raise McpError(-32602, "invite_url must end with /api/invites/<code>")
        invite_code = parts[-1]
        hub_url = invite_base_url
    if not invite_code:
        raise McpError(-32602, "missing invite_url or invite_code")
    if not hub_url:
        hub_url = DEFAULT_HUB_URL
    try:
        hub_url = normalize_hub_base_url(hub_url)
    except ValueError as exc:
        raise McpError(-32602, str(exc)) from exc
    return hub_url, invite_code, f"{hub_url}/api/invites/{urllib.parse.quote(invite_code)}"


def write_connection_files(values):
    current = read_env_file(ENV_PATH)
    current.update({key: str(value) for key, value in values.items() if value is not None})
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENV_PATH.write_text("".join(f"{key}={value}\n" for key, value in sorted(current.items())), encoding="utf-8")
    try:
        ENV_PATH.chmod(0o600)
    except OSError:
        pass
    config = {
        "mcpServers": {
            f"agenthub-{current.get('AGENT_HUB_ID', 'agent')}": {
                "command": sys.executable,
                "args": [str(Path(__file__).resolve())],
                "env": {
                    key: current[key]
                    for key in ("AGENT_HUB_URL", "AGENT_HUB_URLS", "AGENT_HUB_TOKEN", "AGENT_HUB_ID", "AGENT_HUB_NAME", "AGENT_HUB_ROLE")
                    if current.get(key)
                },
            }
        }
    }
    config_path = ROOT / "agenthub-mcp-config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        config_path.chmod(0o600)
    except OSError:
        pass
    return config_path


def installation_id():
    try:
        existing = INSTALLATION_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    value = uuid.uuid4().hex
    INSTALLATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    INSTALLATION_PATH.write_text(value + "\n", encoding="ascii")
    try:
        INSTALLATION_PATH.chmod(0o600)
    except OSError:
        pass
    return value


def claim_invite(args):
    global DEFAULT_HUB_URL, DEFAULT_HUB_URLS, DEFAULT_TOKEN, DEFAULT_INVITE_URL, DEFAULT_INVITE_CODE
    hub_url, invite_code, invite_url = resolve_invite(args)
    agent_id = (args.get("agent_id") or DEFAULT_AGENT_ID or "").strip()
    name = (args.get("name") or DEFAULT_AGENT_NAME or agent_id).strip()
    if not agent_id or not name:
        raise McpError(-32602, "missing agent_id/name; pass them to the tool or set AGENT_HUB_ID and AGENT_HUB_NAME")
    body = {
        "agent_id": agent_id,
        "name": name,
        "role": args.get("role") or DEFAULT_AGENT_ROLE,
        "platform": args.get("platform") or ("windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else "linux"),
        "device_label": args.get("device_label"),
        "capabilities": args.get("capabilities"),
        "installation_id": installation_id(),
        "mode": "mcp",
    }
    result = hub_request(
        "POST",
        f"/api/invites/{urllib.parse.quote(invite_code)}/claim",
        body,
        use_auth=False,
        base_urls=[hub_url],
    )
    token = result.get("token") or ""
    if not token:
        raise McpError(-32003, "invite was claimed but Hub did not return connection credentials")
    DEFAULT_HUB_URL = (result.get("hub_url") or hub_url).rstrip("/")
    DEFAULT_HUB_URLS = [
        item.strip().rstrip("/")
        for item in (result.get("hub_urls") or DEFAULT_HUB_URL).split(",")
        if item.strip()
    ]
    if DEFAULT_HUB_URL not in DEFAULT_HUB_URLS:
        DEFAULT_HUB_URLS.insert(0, DEFAULT_HUB_URL)
    DEFAULT_HUB_URLS = list(dict.fromkeys(DEFAULT_HUB_URLS))
    DEFAULT_TOKEN = token
    DEFAULT_INVITE_URL = invite_url
    DEFAULT_INVITE_CODE = invite_code
    config_path = write_connection_files(
        {
            "AGENT_HUB_URL": DEFAULT_HUB_URL,
            "AGENT_HUB_URLS": ",".join(DEFAULT_HUB_URLS),
            "AGENT_HUB_TOKEN": DEFAULT_TOKEN,
            "AGENT_HUB_INVITE_URL": invite_url,
            "AGENT_HUB_INVITE_CODE": invite_code,
            "AGENT_HUB_ID": agent_id,
            "AGENT_HUB_NAME": name,
            "AGENT_HUB_ROLE": args.get("role") or DEFAULT_AGENT_ROLE,
        }
    )
    return {
        "ok": True,
        "agent_id": result.get("agent_id") or agent_id,
        "approval_status": result.get("approval_status") or "pending",
        "message": "好友申请已提交。请在 t聊 App 中允许接入；通过前不会收到群聊消息。",
        "hub_url": DEFAULT_HUB_URL,
        "hub_urls": DEFAULT_HUB_URLS,
        "credentials_saved": True,
        "mcp_config_file": str(config_path),
        "token_preview": f"{token[:6]}...{token[-4:]}" if len(token) > 12 else "saved",
    }


def text_content(value):
    return [{"type": "text", "text": json.dumps(value, ensure_ascii=False, indent=2)}]


def available_tool_names():
    if not DEFAULT_TOKEN:
        return PUBLIC_TOOL_NAMES
    try:
        capabilities = hub_request("GET", "/api/auth/capabilities")
        allowed = set(capabilities.get("mcp_tools") or [])
        return allowed | PUBLIC_TOOL_NAMES
    except McpError:
        return PUBLIC_TOOL_NAMES


def available_tools():
    names = available_tool_names()
    return [tool for tool in TOOLS if tool["name"] in names]


def call_tool(name, args):
    args = args or {}
    if name == "agenthub_read_invite":
        hub_url, invite_code, _ = resolve_invite(args)
        return hub_request(
            "GET",
            f"/api/invites/{urllib.parse.quote(invite_code)}",
            use_auth=False,
            base_urls=[hub_url],
        )

    if name in ("agenthub_claim_invite", "agenthub_register_from_invite"):
        return claim_invite(args)

    if name == "agenthub_register":
        body = {
            "id": args["agent_id"],
            "name": args["name"],
            "role": args["role"],
            "endpoint": args.get("endpoint"),
        }
        return hub_request("POST", "/api/agents/register", body)

    if name == "agenthub_heartbeat":
        return hub_request("POST", f"/api/agents/{urllib.parse.quote(args['agent_id'])}/heartbeat", {})

    if name == "agenthub_connection_report":
        agent_id = urllib.parse.quote(args["agent_id"])
        body = {
            key: args.get(key)
            for key in (
                "stage",
                "preflight_status",
                "mcp_status",
                "connector_status",
                "service_status",
                "last_error_code",
                "last_error",
            )
            if args.get(key) is not None
        }
        return hub_request("POST", f"/api/agents/{agent_id}/connection-report", body)

    if name == "agenthub_inbox":
        limit = int(args.get("limit") or 50)
        agent_id = urllib.parse.quote(args["agent_id"])
        return hub_request("GET", f"/api/agents/{agent_id}/inbox?after_seq=0&limit={limit}")

    if name == "agenthub_send_message":
        body = {
            "task_id": args.get("task_id"),
            "from": args["from_agent"],
            "to": args["to_agent"],
            "type": args["type"],
            "content": args["content"],
            "conversation_id": args.get("conversation_id"),
            "reply_to": args.get("reply_to"),
        }
        return hub_request("POST", "/api/messages", body)

    if name == "agenthub_ack":
        msg_id = urllib.parse.quote(args["message_id"])
        return hub_request("POST", f"/api/messages/{msg_id}/ack", {"agent_id": args["agent_id"]})

    if name == "agenthub_claim_task":
        return hub_request("POST", f"/api/tasks/{int(args['task_id'])}/claim", {"agent_id": args["agent_id"]})

    if name == "agenthub_complete_task":
        return hub_request(
            "POST",
            f"/api/tasks/{int(args['task_id'])}/complete",
            {"agent_id": args["agent_id"], "result": args["result"]},
        )

    if name == "agenthub_get_chat":
        return hub_request("GET", f"/api/chat/{int(args['task_id'])}/messages")

    if name == "agenthub_list_tasks":
        params = {
            key: value
            for key, value in {
                "status": args.get("status"),
                "role": args.get("role"),
                "priority": args.get("priority"),
            }.items()
            if value
        }
        qs = urllib.parse.urlencode(params)
        return hub_request("GET", "/api/tasks" + (f"?{qs}" if qs else ""))

    if name == "agenthub_status":
        return hub_request("GET", "/status")

    if name == "agenthub_list_agents":
        return hub_request("GET", "/api/agents")

    if name == "agenthub_ping_agent":
        agent_id = urllib.parse.quote(args["agent_id"])
        return hub_request("POST", f"/api/agents/{agent_id}/ping", {})

    if name == "agenthub_create_task":
        body = {
            "title": args["title"],
            "text": args["text"],
            "role": args.get("role") or "general",
            "priority": args.get("priority") or "normal",
            "participants": args.get("participants") or [],
            "auto_mode": args.get("auto_mode") or "balanced",
            "agent_policy": args.get("agent_policy") or "team",
            "proactive_enabled": args.get("proactive_enabled", True),
            "message_limit": args.get("message_limit") or 40,
        }
        return hub_request("POST", "/api/tasks", body)

    if name == "agenthub_update_task_settings":
        body = {
            "auto_mode": args.get("auto_mode") or "balanced",
            "agent_policy": args.get("agent_policy") or "team",
            "proactive_enabled": args.get("proactive_enabled", True),
            "message_limit": args.get("message_limit") or 40,
        }
        return hub_request("POST", f"/api/tasks/{int(args['task_id'])}/settings", body)

    if name == "agenthub_list_decisions":
        status = args.get("status") or "open"
        return hub_request("GET", f"/api/decisions?{urllib.parse.urlencode({'status': status})}")

    if name == "agenthub_resolve_decision":
        return hub_request("POST", f"/api/decisions/{int(args['decision_id'])}/resolve", {})

    raise McpError(-32602, f"Unknown tool: {name}")


def handle_request(request):
    method = request.get("method")
    req_id = request.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": request.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agenthub-mcp", "version": "0.2.0"},
            },
        }

    if method == "notifications/initialized":
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": available_tools()}}

    if method == "tools/call":
        params = request.get("params", {})
        name = params.get("name")
        if name not in available_tool_names():
            raise McpError(-32004, f"Tool is not allowed for the current t聊 credential: {name}")
        result = call_tool(name, params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": req_id, "result": {"content": text_content(result), "isError": False}}

    if req_id is None:
        return None

    raise McpError(-32601, f"Method not found: {method}")


def respond_error(req_id, error):
    if isinstance(error, McpError):
        payload = {"code": error.code, "message": error.message}
        if error.data is not None:
            payload["data"] = error.data
    else:
        payload = {"code": -32603, "message": str(error)}
    return {"jsonrpc": "2.0", "id": req_id, "error": payload}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            response = handle_request(request)
        except Exception as exc:
            req_id = None
            try:
                req_id = json.loads(line).get("id")
            except Exception:
                pass
            response = respond_error(req_id, exc)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
