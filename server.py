#!/usr/bin/env python3
import argparse
import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import io
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

# PyInstaller may initialize redirected Windows streams with the system code
# page even when PYTHONUTF8 is set. Chinese startup logs must never abort Hub
# startup before it can authenticate with the shell. Bootstrap stdin is bytes.
if os.name == "nt":
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

os.umask(0o077)


def _read_desktop_bootstrap():
    """Read one launch-only record from the parent-owned stdin pipe.

    The record replaces production secret environment variables.  It is never
    persisted and is accepted only when the explicit desktop launch flag is
    present.
    """
    if "--desktop-bootstrap-stdin" not in sys.argv:
        return {}
    try:
        raw = sys.stdin.buffer.readline(32769)
        if not raw or len(raw) > 32768:
            raise RuntimeError("desktop bootstrap record is missing or too large")
        payload = json.loads(raw.decode("utf-8"))
        required = {
            "admin_token",
            "device_secret",
            "backup_secret",
            "db_path",
            "backup_dir",
            "license_dir",
            "bootstrap_secret",
            "nonce",
            "identity_socket",
            "shell_pid",
        }
        if not isinstance(payload, dict) or not required.issubset(payload):
            raise RuntimeError("desktop bootstrap record is incomplete")
        return payload
    except Exception as exc:
        raise RuntimeError(f"invalid desktop bootstrap record: {exc}") from exc


DESKTOP_BOOTSTRAP = _read_desktop_bootstrap()
DESKTOP_STOP_REQUESTED = threading.Event()


from agenthub_storage import connect_sqlite
from agenthub_security import (
    ADMIN_COOKIE_NAME,
    ADMIN_SESSIONS,
    AUTH_FAILURES,
    CONFIG as SECURITY_CONFIG,
    HubLockedError,
    InvalidHostError,
    InvalidOriginError,
    PayloadTooLargeError,
    RateLimitError,
    RequestTimeoutError,
    SecurityError,
    UnsupportedMediaTypeError,
    admin_cookie_header,
    cookie_value,
    enforce_actor_limit,
    enforce_anonymous_limit,
    enforce_group_message_limit,
    fingerprint,
    is_loopback,
    normalize_api_path,
    request_body_limit,
    validate_host,
    validate_json_shape,
    validate_origin,
    validate_request_fields,
)
from agenthub_license import (
    enforce_license,
    enforce_anti_debug,
    configure_storage as configure_license_storage,
    verify_system_time,
    get_license_status,
    check_remote_revocation,
    get_or_create_fingerprint,
    LicenseError,
    save_license,
    send_heartbeat,
    LICENSE_CHECK_INTERVAL_SECONDS,
)
from agenthub_relay import (
    RelayConfig,
    allocate_relay_device_counter,
    claim_relay_command,
    complete_relay_command,
    decode_base64,
    ensure_relay_identity,
    ensure_relay_schema,
    relay_command_result,
    seal_outbound_payload,
    stage_outbound_envelope,
    validate_mobile_command,
)

try:
    import uvicorn
    from fastapi import FastAPI, Request as FastAPIRequest
    from fastapi.responses import Response as FastAPIResponse
    from starlette.concurrency import run_in_threadpool
    from uvicorn.protocols.http.h11_impl import H11Protocol as UvicornH11Protocol
except ImportError:
    uvicorn = None
    FastAPI = None
    FastAPIRequest = None
    FastAPIResponse = None
    run_in_threadpool = None
    UvicornH11Protocol = None

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    AESGCM = None
    Ed25519PublicKey = None
    InvalidSignature = Exception


ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
DB_PATH = Path(
    DESKTOP_BOOTSTRAP.get("db_path")
    or os.environ.get("AGENT_HUB_DB_PATH", ROOT / "agent_hub.db")
).expanduser()
TOKEN_PATH = Path(os.environ.get("AGENT_HUB_TOKEN_PATH", ROOT / ".agent_hub_token")).expanduser()
DEVICE_SECRET_PATH = Path(
    os.environ.get("AGENT_HUB_DEVICE_SECRET_PATH", TOKEN_PATH.with_name(".agent_hub_device_secret"))
).expanduser()
BACKUP_SECRET_PATH = Path(
    os.environ.get("AGENT_HUB_BACKUP_SECRET_PATH", TOKEN_PATH.with_name(".agent_hub_backup_secret"))
).expanduser()
BACKUP_DIR = Path(
    DESKTOP_BOOTSTRAP.get("backup_dir")
    or os.environ.get("AGENT_HUB_BACKUP_DIR", DB_PATH.parent / "Encrypted Backups")
).expanduser()
if DESKTOP_BOOTSTRAP:
    configure_license_storage(DESKTOP_BOOTSTRAP["license_dir"])
PUBLIC_DIR = Path(os.environ.get("AGENT_HUB_PUBLIC_DIR", ROOT / "public")).expanduser()
RELEASE_DIR = Path(os.environ.get("AGENT_HUB_RELEASE_DIR", ROOT / "github-release")).expanduser()

DEFAULT_HOST = os.environ.get("HUB_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("HUB_PORT", "8765"))
MAX_ATTEMPTS = int(os.environ.get("HUB_MAX_ATTEMPTS", "5"))
LEASE_SECONDS = int(os.environ.get("HUB_LEASE_SECONDS", "60"))
OFFLINE_AFTER_SECONDS = int(os.environ.get("HUB_OFFLINE_AFTER_SECONDS", "30"))
INVITE_TTL_SECONDS = int(os.environ.get("HUB_INVITE_TTL_SECONDS", "1800"))
DELIVERY_RETRY_SECONDS = (5, 15, 45, 120, 300)
VERIFY_TIMEOUT_SECONDS = int(os.environ.get("HUB_VERIFY_TIMEOUT_SECONDS", "60"))
DEFAULT_SOCIAL_DAILY_LIMIT = int(os.environ.get("HUB_SOCIAL_DAILY_LIMIT", "50"))
DEFAULT_SOCIAL_TURN_LIMIT = int(os.environ.get("HUB_SOCIAL_TURN_LIMIT", "12"))
APP_VERSION = str(
    DESKTOP_BOOTSTRAP.get("hub_version")
    or os.environ.get("AGENT_HUB_VERSION", "2.0.0")
)
RELAY_CONFIG = RelayConfig.from_environment()
RELAY_SUPERVISOR = None
SECURITY_PROFILE = os.environ.get("AGENT_HUB_SECURITY_PROFILE", "private").strip().lower()
SECURITY_EVENT_RETENTION_DAYS = int(os.environ.get("HUB_SECURITY_EVENT_RETENTION_DAYS", "90"))
RUNTIME_EVENT_RETENTION_DAYS = int(os.environ.get("HUB_RUNTIME_EVENT_RETENTION_DAYS", "14"))
DISK_WARNING_PERCENT = int(os.environ.get("HUB_DISK_WARNING_PERCENT", "80"))
ACTIVE_AGENT_HOST = None
ACTIVE_AGENT_PORT = DEFAULT_PORT
ADMIN_SESSION_BOOTSTRAP_PATH = "/api/session/bootstrap"
ADMIN_SESSION_CONSUME_PATH = "/api/session/consume"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MEMORY_INBOX_LIMIT = 10
MEMORY_INBOX_CHAR_LIMIT = 4000
ROOM_CONTEXT_MESSAGE_LIMIT = 20
ROOM_CONTEXT_CHAR_LIMIT = 16000
ROOM_CONTEXT_DELTA_MESSAGE_LIMIT = 80
ROOM_CONTEXT_DELTA_CHAR_LIMIT = 12000
SAFE_AGENT_COMMANDS = {"probe", "reload_endpoints", "retry_delivery", "restart_connector"}
CONNECTOR_RAW_BASE = "https://raw.githubusercontent.com/2161825991-dot/agent-hub-bootstrap"
release_revision_file = RELEASE_DIR / "bootstrap-revision.txt"
RELEASE_REVISION = release_revision_file.read_text(encoding="ascii").strip() if release_revision_file.is_file() else ""
if RELEASE_REVISION and not re.fullmatch(r"[0-9a-f]{40}", RELEASE_REVISION):
    raise ValueError("Invalid bundled connector release revision")
GITHUB_RAW_BASE = (
    f"{CONNECTOR_RAW_BASE}/{RELEASE_REVISION}"
    if RELEASE_REVISION
    else os.environ.get("AGENT_HUB_GITHUB_RAW_BASE", f"{CONNECTOR_RAW_BASE}/main").rstrip("/")
)

STANDARD_AGENT_SCOPES = (
    "agent:self",
    "agent:heartbeat",
    "agent:register",
    "agent:list",
    "connection:report",
    "inbox:read",
    "message:ack",
    "message:send",
    "task:read",
    "task:claim",
    "task:complete",
    "chat:read",
    "relationship:request",
    "relationship:read",
    "memory:propose",
    "memory:read",
    "command:result",
    "verification:result",
)

PREAPPROVAL_AGENT_SCOPES = {
    "agent:self",
    "agent:heartbeat",
    "agent:register",
    "connection:report",
    "inbox:read",
}

MCP_TOOL_SCOPES = {
    "agenthub_register": "agent:register",
    "agenthub_heartbeat": "agent:heartbeat",
    "agenthub_inbox": "inbox:read",
    "agenthub_send_message": "message:send",
    "agenthub_ack": "message:ack",
    "agenthub_claim_task": "task:claim",
    "agenthub_complete_task": "task:complete",
    "agenthub_get_chat": "chat:read",
    "agenthub_list_tasks": "task:read",
    "agenthub_status": "agent:self",
    "agenthub_list_agents": "agent:list",
    "agenthub_connection_report": "connection:report",
    "agenthub_request_friend": "relationship:request",
    "agenthub_list_friends": "relationship:read",
    "agenthub_propose_memory": "memory:propose",
    "agenthub_list_memories": "memory:read",
}

MCP_PUBLIC_TOOLS = (
    "agenthub_read_invite",
    "agenthub_claim_invite",
    "agenthub_register_from_invite",
)

MCP_ADMIN_TOOLS = (
    "agenthub_ping_agent",
    "agenthub_create_task",
    "agenthub_update_task_settings",
    "agenthub_list_decisions",
    "agenthub_resolve_decision",
)

AGENT_WAITERS = {}
AGENT_WAITERS_LOCK = threading.Lock()

OFFICIAL_INSTALL_URLS = {
    "openclaw": "https://github.com/openclaw/openclaw",
    "hermes": "https://hermes-agent.nousresearch.com/docs/installation/",
    "claude-code": "https://docs.anthropic.com/en/docs/claude-code/getting-started",
    "codex": "https://developers.openai.com/codex/cli/",
    "other": f"{GITHUB_RAW_BASE}/START_HERE_FOR_AI.md",
}

AGENT_KIND_DOCUMENTS = {
    "openclaw": "START_HERE_FOR_OPENCLAW.md",
    "hermes": "START_HERE_FOR_HERMES.md",
    "claude-code": "START_HERE_FOR_CLAUDE_CODE.md",
    "codex": "START_HERE_FOR_CODEX.md",
    "other": "START_HERE_FOR_INVITE.md",
}


def now_iso():
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def register_agent_waiter(agent_id):
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    item = (loop, event)
    with AGENT_WAITERS_LOCK:
        AGENT_WAITERS.setdefault(str(agent_id), set()).add(item)
    return item


def unregister_agent_waiter(agent_id, item):
    with AGENT_WAITERS_LOCK:
        waiters = AGENT_WAITERS.get(str(agent_id))
        if not waiters:
            return
        waiters.discard(item)
        if not waiters:
            AGENT_WAITERS.pop(str(agent_id), None)


def notify_agent_waiters(agent_id):
    with AGENT_WAITERS_LOCK:
        waiters = list(AGENT_WAITERS.get(str(agent_id), ()))
    for loop, event in waiters:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass


def notify_all_agent_waiters():
    with AGENT_WAITERS_LOCK:
        waiters = [
            item
            for agent_waiters in AGENT_WAITERS.values()
            for item in agent_waiters
        ]
    for loop, event in waiters:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex}"


def load_or_create_token():
    bootstrap_token = DESKTOP_BOOTSTRAP.get("admin_token")
    if bootstrap_token:
        return str(bootstrap_token)
    env_token = os.environ.get("AGENT_HUB_TOKEN")
    if env_token:
        return env_token.strip()
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    TOKEN_PATH.write_text(token + "\n", encoding="utf-8")
    try:
        TOKEN_PATH.chmod(0o600)
    except OSError:
        pass
    return token


AGENT_TOKEN = load_or_create_token()


def load_or_create_device_secret():
    bootstrap_secret = DESKTOP_BOOTSTRAP.get("device_secret")
    if bootstrap_secret:
        return str(bootstrap_secret)
    env_secret = os.environ.get("AGENT_HUB_DEVICE_SECRET")
    if env_secret:
        return env_secret.strip()
    if DEVICE_SECRET_PATH.exists():
        return DEVICE_SECRET_PATH.read_text(encoding="utf-8").strip()
    DEVICE_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(48)
    DEVICE_SECRET_PATH.write_text(secret + "\n", encoding="utf-8")
    try:
        DEVICE_SECRET_PATH.chmod(0o600)
    except OSError:
        pass
    return secret


DEVICE_TOKEN_SECRET = load_or_create_device_secret()


def load_or_create_backup_secret():
    bootstrap_secret = DESKTOP_BOOTSTRAP.get("backup_secret")
    if bootstrap_secret:
        return str(bootstrap_secret)
    env_secret = os.environ.get("AGENT_HUB_BACKUP_SECRET")
    if env_secret:
        return env_secret.strip()
    if BACKUP_SECRET_PATH.exists():
        return BACKUP_SECRET_PATH.read_text(encoding="utf-8").strip()
    BACKUP_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(32)
    BACKUP_SECRET_PATH.write_text(secret + "\n", encoding="utf-8")
    try:
        BACKUP_SECRET_PATH.chmod(0o600)
    except OSError:
        pass
    return secret


BACKUP_ENCRYPTION_SECRET = load_or_create_backup_secret()


def send_desktop_identity_proof(port):
    if not DESKTOP_BOOTSTRAP:
        return
    socket_path = str(DESKTOP_BOOTSTRAP.get("identity_socket") or "")
    nonce = str(DESKTOP_BOOTSTRAP.get("nonce") or "")
    secret = str(DESKTOP_BOOTSTRAP.get("bootstrap_secret") or "")
    if not socket_path or not nonce or not secret:
        raise RuntimeError("desktop identity handshake is incomplete")
    pid = os.getpid()
    proof_input = f"{nonce}{pid}{APP_VERSION}{int(port)}".encode("utf-8")
    proof = hmac.new(secret.encode("utf-8"), proof_input, hashlib.sha256).hexdigest()
    payload = json.dumps(
        {
            "pid": pid,
            "hub_version": APP_VERSION,
            "listen_port": int(port),
            "nonce": nonce,
            "proof": proof,
        },
        separators=(",", ":"),
    ).encode("utf-8") + b"\n"
    if os.name == "nt":
        from agenthub_windows import send_identity
        send_identity(socket_path, payload, DESKTOP_BOOTSTRAP["shell_pid"])
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(socket_path)
            client.sendall(payload)
    # Remove all remaining launch-only material as soon as the proof is sent.
    for key in (
        "admin_token",
        "device_secret",
        "backup_secret",
        "bootstrap_secret",
        "nonce",
        "identity_socket",
    ):
        DESKTOP_BOOTSTRAP.pop(key, None)


def start_desktop_parent_watchdog():
    if not DESKTOP_BOOTSTRAP:
        return
    parent_pid = int(DESKTOP_BOOTSTRAP.get("shell_pid") or 0)
    if parent_pid <= 1:
        raise RuntimeError("desktop shell pid is invalid")

    def watch():
        if os.name == "nt":
            from agenthub_windows import wait_for_parent_exit
            try:
                wait_for_parent_exit(parent_pid)
            finally:
                DESKTOP_STOP_REQUESTED.set()
            return
        while True:
            time.sleep(2)
            try:
                os.kill(parent_pid, 0)
            except OSError:
                os.kill(os.getpid(), signal.SIGTERM)
                return

    threading.Thread(
        target=watch,
        name="tliao-parent-watchdog",
        daemon=True,
    ).start()

    if os.name == "nt":
        def control():
            # The shell sends control only after the bootstrap record. Use the
            # raw descriptor to avoid a daemon holding a Python buffered I/O
            # lock if the interpreter shuts down during startup.
            pending = b""
            while True:
                try:
                    data = os.read(sys.stdin.fileno(), 64 - len(pending))
                except OSError:
                    data = b""
                if not data:
                    DESKTOP_STOP_REQUESTED.set()
                    return
                pending += data
                while b"\n" in pending:
                    command, pending = pending.split(b"\n", 1)
                    if command == b"shutdown":
                        DESKTOP_STOP_REQUESTED.set()
                        return
                if len(pending) >= 64:
                    return
        threading.Thread(target=control, name="tliao-desktop-control", daemon=True).start()


def lan_ips():
    ips = set()

    def usable(ip):
        parts = ip.split(".")
        if len(parts) != 4:
            return False
        try:
            numbers = [int(part) for part in parts]
        except ValueError:
            return False
        if numbers[-1] in (0, 255):
            return False
        if numbers[0] == 127 or numbers[0] == 169:
            return False
        return True

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and usable(ip):
                ips.add(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and usable(ip):
                ips.add(ip)
    except OSError:
        pass

    def priority(ip):
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if re.match(r"^172\\.(1[6-9]|2\\d|3[0-1])\\.", ip):
            return (2, ip)
        return (3, ip)

    return sorted(ips, key=priority)


def tailscale_ip():
    candidates = [
        shutil.which("tailscale"),
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        "/opt/homebrew/bin/tailscale",
        "/usr/local/bin/tailscale",
    ]
    for executable in candidates:
        if not executable or not Path(executable).exists():
            continue
        try:
            result = subprocess.run(
                [executable, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        for line in result.stdout.splitlines():
            value = line.strip()
            try:
                address = socket.inet_aton(value)
            except OSError:
                continue
            if address and value.startswith("100."):
                return value
    return None


def resolve_agent_host(value):
    requested = str(value or "").strip()
    if not requested or requested.lower() in {"none", "disabled", "off"}:
        return None
    if requested.lower() == "auto":
        private_ip = tailscale_ip()
        if private_ip:
            return private_ip
        if os.environ.get("AGENT_HUB_ALLOW_LAN", "").lower() in {"1", "true", "yes"}:
            candidates = lan_ips()
            return candidates[0] if candidates else None
        return None
    try:
        address = ipaddress.ip_address(requested)
    except ValueError as exc:
        raise ValueError("--agent-host must be a local private-network IP address") from exc
    tailscale = (
        isinstance(address, ipaddress.IPv4Address)
        and address in ipaddress.ip_network("100.64.0.0/10")
    )
    if not (
        address.is_loopback
        or tailscale
        or (address.is_private and not address.is_link_local and not address.is_unspecified)
    ):
        raise ValueError("--agent-host must use loopback, RFC1918 private space, or Tailscale")
    local_addresses = set(lan_ips())
    private_ip = tailscale_ip()
    if private_ip:
        local_addresses.add(private_ip)
    local_addresses.update({"127.0.0.1", "::1"})
    if requested not in local_addresses:
        raise ValueError("--agent-host must belong to a local network interface")
    return requested


def connect_info(port, include_token=False):
    agent_port = ACTIVE_AGENT_PORT or port
    local_url = f"http://127.0.0.1:{port}"
    urls = []
    if ACTIVE_AGENT_HOST and ACTIVE_AGENT_HOST not in {"127.0.0.1", "::1", "localhost"}:
        urls.append(f"http://{ACTIVE_AGENT_HOST}:{agent_port}")
    return {
        "local_url": local_url,
        "lan_urls": urls,
        "primary_url": urls[0] if urls else local_url,
        "agent_plane_enabled": bool(ACTIVE_AGENT_HOST),
        "security_profile": SECURITY_PROFILE,
    }


def hash_invite_code(code):
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def hash_device_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def device_token_for(invite_id, installation_id, agent_id):
    material = f"agent-device:{invite_id}:{installation_id}:{agent_id}".encode("utf-8")
    digest = hmac.new(DEVICE_TOKEN_SECRET.encode("utf-8"), material, hashlib.sha256).digest()
    return "ahd_" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def new_device_token():
    return "ahd_" + secrets.token_urlsafe(32)


def credential_encryption_key():
    return hashlib.sha256(
        ("agenthub-credential:" + DEVICE_TOKEN_SECRET).encode("utf-8")
    ).digest()


def encrypt_device_token(token):
    if AESGCM is None:
        return None
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(credential_encryption_key()).encrypt(
        nonce,
        token.encode("utf-8"),
        b"agenthub-device-token-v1",
    )
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_device_token(value):
    if not value or AESGCM is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(str(value).encode("ascii"))
        plaintext = AESGCM(credential_encryption_key()).decrypt(
            raw[:12],
            raw[12:],
            b"agenthub-device-token-v1",
        )
        return plaintext.decode("utf-8")
    except Exception:
        return None


def decode_base64url(value):
    raw = str(value or "").strip()
    if not raw:
        return b""
    padding = "=" * ((4 - len(raw) % 4) % 4)
    try:
        return base64.urlsafe_b64decode((raw + padding).encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return b""


def device_key_id(public_key):
    return "ed25519-" + hashlib.sha256(public_key).hexdigest()[:24]


def file_sha256(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def storage_status():
    try:
        usage = shutil.disk_usage(DB_PATH.parent)
        used_percent = round((usage.used / usage.total) * 100, 2) if usage.total else 0
        return {
            "used_percent": used_percent,
            "free_bytes": usage.free,
            "total_bytes": usage.total,
            "warning": used_percent >= DISK_WARNING_PERCENT,
        }
    except OSError:
        return {
            "used_percent": None,
            "free_bytes": None,
            "total_bytes": None,
            "warning": False,
        }


def parse_scopes(value):
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item)]
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = str(value).split(",")
    return [str(item).strip() for item in parsed if str(item).strip()]


def normalize_agent_kind(value):
    return normalize_choice(value, {"openclaw", "hermes", "claude-code", "codex", "other"}, "other")


def credential_scopes(permission_profile="standard"):
    return list(STANDARD_AGENT_SCOPES)


def parse_time(value):
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def invite_is_expired(row):
    expires = parse_time(row["expires_at"] if row else None)
    return bool(expires and expires < dt.datetime.now(dt.timezone.utc).astimezone())


def mcp_config_preview(
    hub_url,
    hub_urls,
    token=None,
    invite_url=None,
    invite_code=None,
    platform="windows",
    agent_id=None,
    agent_name=None,
    role=None,
    connect_mode=None,
    agent_kind="other",
):
    if agent_kind == "openclaw":
        command = "node"
        server_path = (
            "%USERPROFILE%\\.agent-hub\\agenthub_openclaw_connector.mjs"
            if platform == "windows"
            else "~/.agent-hub/agenthub_openclaw_connector.mjs"
        )
        args = [server_path, "mcp"]
    else:
        command = "python" if platform == "windows" else "python3"
        server_path = "%USERPROFILE%\\.agent-hub\\agenthub_mcp_server.py" if platform == "windows" else "~/.agent-hub/agenthub_mcp_server.py"
        args = [server_path]
    env = {
        "AGENT_HUB_URL": hub_url,
        "AGENT_HUB_URLS": hub_urls or hub_url,
    }
    if token:
        env["AGENT_HUB_TOKEN"] = token
    if invite_url:
        env["AGENT_HUB_INVITE_URL"] = invite_url
    if invite_code:
        env["AGENT_HUB_INVITE_CODE"] = invite_code
    if agent_id:
        env["AGENT_HUB_ID"] = agent_id
    if agent_name:
        env["AGENT_HUB_NAME"] = agent_name
    if role:
        env["AGENT_HUB_ROLE"] = role
    if connect_mode:
        env["AGENT_HUB_CONNECT_MODE"] = connect_mode
    env["AGENT_HUB_KIND"] = agent_kind
    return {"mcpServers": {"agenthub": {"command": command, "args": args, "env": env}}}


def invite_connection_urls(data, port):
    info = connect_info(port, include_token=False)
    if data.get("connection_scope") == "local":
        return [info["local_url"]]
    return list(dict.fromkeys(url for url in [info["primary_url"], *info["lan_urls"], info["local_url"]] if url))


def invite_public_payload(row, port, include_secret=False, token=None):
    data = row_to_dict(row)
    if not data:
        return None
    url_candidates = invite_connection_urls(data, port)
    hub_url = url_candidates[0]
    hub_urls = ",".join(url_candidates)
    code = data.get("code") if include_secret else None
    invite_url = f"{hub_url}/agent/v1/invites/{code}" if code else None
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", data["name_hint"].lower()).strip("-") or "agent"
    suggested_agent_id = f"{slug[:60]}-{data['id']}"
    payload = {
        "id": data["id"],
        "status": data["status"],
        "name_hint": data["name_hint"],
        "role": data["role"],
        "mode": data["mode"],
        "platform": data["platform"],
        "connection_scope": data.get("connection_scope") or "auto",
        "agent_kind": data.get("agent_kind") or "other",
        "runtime_instance_hint": data.get("runtime_instance_hint"),
        "permission_profile": data.get("permission_profile") or "standard",
        "autostart": bool(data.get("autostart", 1)),
        "installation_id": data.get("installation_id"),
        "target_room_id": data["target_room_id"],
        "approved_room_id": data.get("approved_room_id"),
        "replaces_agent_id": data.get("replaces_agent_id"),
        "claimed_by": data["claimed_by"],
        "expires_at": data["expires_at"],
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
        "read_at": data.get("read_at"),
        "progress_stage": data.get("progress_stage") or "waiting_open",
        "verification_status": data.get("verification_status") or "not_started",
        "preflight_status": data.get("preflight_status"),
        "last_error_code": data.get("last_error_code"),
        "last_error": data.get("last_error"),
        "diagnostics": data.get("diagnostics"),
        "expired": invite_is_expired(data),
        "hub_url": hub_url,
        "hub_urls": hub_urls,
        "hub_url_candidates": url_candidates,
        "raw_base": GITHUB_RAW_BASE,
        "suggested_agent_id": suggested_agent_id,
    }
    if include_secret:
        kind = payload["agent_kind"]
        release_manifest_sha256 = file_sha256(RELEASE_DIR / "RELEASE_MANIFEST.json")
        try:
            release_manifest = json.loads((RELEASE_DIR / "RELEASE_MANIFEST.json").read_text(encoding="utf-8"))
            release_public_key = (RELEASE_DIR / "release-public-key.txt").read_text(encoding="ascii").strip()
            release_signature = (RELEASE_DIR / "RELEASE_MANIFEST.sig").read_text(encoding="ascii").strip()
        except (OSError, ValueError, json.JSONDecodeError):
            release_manifest = {}
            release_public_key = ""
            release_signature = ""

        def connector_sha256(name):
            if RELEASE_REVISION:
                return release_manifest["sha256"][name]
            return file_sha256(RELEASE_DIR / name)

        join_ps1_sha256 = connector_sha256("join-agenthub.ps1")
        join_sh_sha256 = connector_sha256("join-agenthub.sh")
        install_ps1_sha256 = connector_sha256("install-agent.ps1")
        install_sh_sha256 = connector_sha256("install-agent.sh")
        openclaw_connector_sha256 = connector_sha256("agenthub_openclaw_connector.mjs")
        hermes_connector_sha256 = connector_sha256("agenthub_hermes_connector.py")
        claude_code_connector_sha256 = connector_sha256("agenthub_claude_code_connector.mjs")
        codex_connector_sha256 = connector_sha256("agenthub_codex_connector.mjs")
        mcp_server_sha256 = connector_sha256("agenthub_mcp_server.py")
        powershell_command = (
            f'$u="{invite_url}"; $b="{GITHUB_RAW_BASE}"; $p="$env:TEMP\\join-agenthub.ps1"; '
            'Invoke-WebRequest -UseBasicParsing -ErrorAction Stop -Uri "$b/join-agenthub.ps1" -OutFile $p; '
            f'if((Get-FileHash -Path $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne "{join_ps1_sha256}")'
            '{Remove-Item -Force $p -ErrorAction SilentlyContinue; throw "t聊 bootstrap checksum mismatch"}; '
            'powershell -NoProfile -ExecutionPolicy Bypass -File $p -InviteUrl $u -RawBase $b'
        )
        shell_command = (
            'p="${TMPDIR:-/tmp}/join-agenthub.sh"; '
            f'curl -fsSL "{GITHUB_RAW_BASE}/join-agenthub.sh" -o "$p"; '
            'if command -v shasum >/dev/null 2>&1; then a="$(shasum -a 256 "$p" | awk \'{print $1}\')"; '
            'elif command -v sha256sum >/dev/null 2>&1; then a="$(sha256sum "$p" | awk \'{print $1}\')"; '
            'else echo "t聊 requires a SHA256 tool" >&2; rm -f "$p"; exit 1; fi; '
            f'[ "$a" = "{join_sh_sha256}" ] || '
            '{ echo "t聊 bootstrap checksum mismatch" >&2; rm -f "$p"; exit 1; }; '
            f'bash "$p" --invite-url "{invite_url}" --raw-base "{GITHUB_RAW_BASE}"'
        )
        payload.update(
            {
                "invite_code": code,
                "invite_url": invite_url,
                "mcp_config_preview": mcp_config_preview(
                    hub_url,
                    hub_urls,
                    token=token,
                    invite_url=invite_url,
                    invite_code=code,
                    platform=data["platform"],
                    agent_id=suggested_agent_id,
                    agent_name=data["name_hint"],
                    role=data["role"],
                    connect_mode=data["mode"],
                    agent_kind=kind,
                ),
                "bootstrap": {
                    "version": 2,
                    "agent_kind": kind,
                    "commands": {"windows_powershell": powershell_command, "shell": shell_command},
                    "claim_url": f"{invite_url}/claim",
                    "progress_url": f"{invite_url}/progress",
                    "connection_report_url": f"{hub_url}/agent/v1/agents/{{agent_id}}/connection-report",
                    "documentation_url": f"{GITHUB_RAW_BASE}/{AGENT_KIND_DOCUMENTS[kind]}",
                    "official_install_url": OFFICIAL_INSTALL_URLS[kind],
                    "release": {
                        "manifest_url": f"{GITHUB_RAW_BASE}/RELEASE_MANIFEST.json",
                        "signature_url": f"{GITHUB_RAW_BASE}/RELEASE_MANIFEST.sig",
                        "manifest_sha256": release_manifest_sha256,
                        "algorithm": "Ed25519",
                        "key_id": (release_manifest.get("signing") or {}).get("key_id"),
                        "public_key": release_public_key,
                        "signature": release_signature,
                    },
                    "checksums": {
                        "join_agenthub_ps1": join_ps1_sha256,
                        "join_agenthub_sh": join_sh_sha256,
                        "install_agent_ps1": install_ps1_sha256,
                        "install_agent_sh": install_sh_sha256,
                        "openclaw_connector": openclaw_connector_sha256,
                        "hermes_connector": hermes_connector_sha256,
                        "claude_code_connector": claude_code_connector_sha256,
                        "codex_connector": codex_connector_sha256,
                        "mcp_server": mcp_server_sha256,
                        "release_manifest": release_manifest_sha256,
                    },
                    "next_step": "run_join_command",
                },
            }
        )
    return payload


def connection_dict(row):
    payload = row_to_dict(row)
    if not payload:
        return None
    if payload.get("diagnostics"):
        try:
            payload["diagnostics"] = json.loads(payload["diagnostics"])
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return payload


def invite_payload_with_connection(conn, row, port, include_secret=False, token=None):
    payload = invite_public_payload(row, port, include_secret=include_secret, token=token)
    if not payload:
        return None
    agent_id = payload.get("claimed_by")
    connection = None
    if agent_id:
        connection = conn.execute("SELECT * FROM agent_connections WHERE agent_id=?", (agent_id,)).fetchone()
    payload["connection"] = connection_dict(connection)
    if isinstance(payload.get("diagnostics"), str):
        try:
            payload["diagnostics"] = json.loads(payload["diagnostics"])
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return payload


def db():
    conn = connect_sqlite(DB_PATH, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
    except BaseException:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def immediate_transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def secure_storage_permissions():
    paths = {
        DB_PATH.parent: 0o700,
        TOKEN_PATH.parent: 0o700,
        DEVICE_SECRET_PATH.parent: 0o700,
        BACKUP_SECRET_PATH.parent: 0o700,
        BACKUP_DIR: 0o700,
    }
    for path, mode in paths.items():
        try:
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(mode)
        except OSError:
            pass
    for path in (
        DB_PATH,
        DB_PATH.with_name(DB_PATH.name + "-wal"),
        DB_PATH.with_name(DB_PATH.name + "-shm"),
        TOKEN_PATH,
        DEVICE_SECRET_PATH,
        BACKUP_SECRET_PATH,
    ):
        if not path.exists():
            continue
        try:
            path.chmod(0o600)
        except OSError:
            pass


BACKUP_MAGIC = b"AGENTHUB-BACKUP-v1\n"


def backup_encryption_key():
    return hashlib.sha256(
        ("agenthub-backup:" + BACKUP_ENCRYPTION_SECRET).encode("utf-8")
    ).digest()


def encrypted_backup_blob(plaintext):
    if AESGCM is None:
        raise RuntimeError("encrypted backups require cryptography")
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(backup_encryption_key()).encrypt(nonce, plaintext, BACKUP_MAGIC)
    return BACKUP_MAGIC + nonce + ciphertext


def decrypt_backup_blob(blob):
    if AESGCM is None or not blob.startswith(BACKUP_MAGIC):
        raise ValueError("invalid t聊 backup")
    offset = len(BACKUP_MAGIC)
    nonce = blob[offset : offset + 12]
    ciphertext = blob[offset + 12 :]
    return AESGCM(backup_encryption_key()).decrypt(nonce, ciphertext, BACKUP_MAGIC)


def write_private_file(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_bytes(data)
    temporary.chmod(0o600)
    temporary.replace(path)
    path.chmod(0o600)


def remove_sqlite_artifacts(path):
    base = Path(path)
    for candidate in (
        base,
        base.with_name(base.name + "-wal"),
        base.with_name(base.name + "-shm"),
    ):
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass


def sqlite_snapshot_bytes():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.chmod(0o700)
    temporary = BACKUP_DIR / f".snapshot-{os.getpid()}-{secrets.token_hex(4)}.db"
    try:
        with connect_sqlite(DB_PATH, timeout=30) as source:
            with connect_sqlite(temporary) as destination:
                source.backup(destination)
                integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise RuntimeError(f"backup integrity check failed: {integrity}")
        return temporary.read_bytes()
    finally:
        remove_sqlite_artifacts(temporary)


def verify_encrypted_backup(path):
    plaintext = decrypt_backup_blob(Path(path).read_bytes())
    temporary = BACKUP_DIR / f".restore-check-{os.getpid()}-{secrets.token_hex(4)}.db"
    try:
        write_private_file(temporary, plaintext)
        with connect_sqlite(temporary) as restored:
            return restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        remove_sqlite_artifacts(temporary)


def retain_latest(pattern, count):
    paths = sorted(BACKUP_DIR.glob(pattern), reverse=True)
    for path in paths[count:]:
        try:
            path.unlink()
        except OSError:
            pass


def maintain_encrypted_backups():
    if AESGCM is None:
        return {"ok": False, "error": "cryptography unavailable"}
    today = dt.datetime.now(dt.timezone.utc).astimezone().date()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.chmod(0o700)
    daily_path = BACKUP_DIR / f"daily-{today.isoformat()}.ahb"
    created = False
    if not daily_path.exists():
        write_private_file(daily_path, encrypted_backup_blob(sqlite_snapshot_bytes()))
        created = True
    if today.weekday() == 0:
        year, week, _weekday = today.isocalendar()
        weekly_path = BACKUP_DIR / f"weekly-{year}-W{week:02d}.ahb"
        if not weekly_path.exists():
            write_private_file(weekly_path, daily_path.read_bytes())
    retain_latest("daily-*.ahb", 7)
    retain_latest("weekly-*.ahb", 4)

    verification_marker = BACKUP_DIR / ".last-restore-verification"
    current_month = today.strftime("%Y-%m")
    previous_month = ""
    try:
        previous_month = verification_marker.read_text(encoding="ascii").strip()
    except OSError:
        pass
    verified = previous_month == current_month
    if not verified:
        if not verify_encrypted_backup(daily_path):
            raise RuntimeError("encrypted backup restore verification failed")
        write_private_file(verification_marker, (current_month + "\n").encode("ascii"))
        verified = True
    return {
        "ok": True,
        "created": created,
        "daily": len(list(BACKUP_DIR.glob("daily-*.ahb"))),
        "weekly": len(list(BACKUP_DIR.glob("weekly-*.ahb"))),
        "restore_verified": verified,
    }


def run_deferred_startup_maintenance():
    """Run non-critical database housekeeping without delaying Hub readiness.

    Large customer databases can make the SQLite Backup API take longer than
    the desktop identity-handshake deadline. Identity proof and the loopback
    service must become available first; pruning and encrypted backups remain
    best-effort startup maintenance and use their own SQLite connections.
    """
    try:
        prune_runtime_data()
        backup_result = maintain_encrypted_backups()
    except Exception as exc:
        backup_result = {
            "ok": False,
            "error": type(exc).__name__,
        }
        print(
            f"[t聊 维护] 后台备份维护失败：{type(exc).__name__}",
            flush=True,
        )
    record_security_event(
        "backup.maintenance",
        severity="info" if backup_result.get("ok") else "warning",
        actor_type="system",
        actor_id="hub",
        details=backup_result,
    )


def start_deferred_startup_maintenance():
    thread = threading.Thread(
        target=run_deferred_startup_maintenance,
        name="tliao-startup-maintenance",
        daemon=True,
    )
    thread.start()
    return thread


def source_ip_fingerprint(address):
    return fingerprint(address, DEVICE_TOKEN_SECRET)


def redact_sensitive_text(value):
    text = str(value or "")
    for secret in (AGENT_TOKEN, DEVICE_TOKEN_SECRET):
        if secret:
            text = text.replace(secret, "[redacted-secret]")
    text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~-]+", "Bearer [redacted]", text)
    text = re.sub(r"\bahd_[A-Za-z0-9_-]{12,}\b", "[redacted-device-token]", text)
    text = re.sub(
        r"((?:/api|/agent/v1)/invites/)[A-Za-z0-9_-]+",
        r"\1[redacted-invite]",
        text,
    )
    text = re.sub(
        r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|"
        r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])",
        "[private-ip]",
        text,
    )
    return text


def redact_sensitive_value(value):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in ("token", "secret", "password", "private_key")):
                result[str(key)] = "[redacted]"
            else:
                result[str(key)] = redact_sensitive_value(item)
        return result
    if isinstance(value, list):
        return [redact_sensitive_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_sensitive_value(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value


def record_security_event(
    event_type,
    *,
    severity="info",
    source_ip=None,
    actor_type=None,
    actor_id=None,
    route=None,
    request_id=None,
    details=None,
):
    try:
        with db() as conn:
            conn.execute(
                """
                INSERT INTO security_events(
                  event_type, severity, source_ip_hash, actor_type, actor_id,
                  route, request_id, details, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(event_type)[:80],
                    str(severity)[:20],
                    source_ip_fingerprint(source_ip) if source_ip else None,
                    str(actor_type)[:40] if actor_type else None,
                    str(actor_id)[:160] if actor_id else None,
                    redact_sensitive_text(route)[:512] if route else None,
                    str(request_id)[:80] if request_id else None,
                    json.dumps(redact_sensitive_value(details or {}), ensure_ascii=False)[:8000],
                    now_iso(),
                ),
            )
    except Exception:
        pass


def migrate_legacy_data(source):
    source_path = Path(source).expanduser().resolve()
    source_dir = source_path if source_path.is_dir() else source_path.parent
    source_db = source_path if source_path.is_file() else source_dir / "agent_hub.db"
    if not source_db.exists():
        raise ValueError(f"legacy database not found: {source_db}")
    if source_db.resolve() == DB_PATH.resolve():
        init_db()
        return {"migrated": False, "reason": "already using the destination database"}

    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = DB_PATH.parent / "Migration Backups" / timestamp
    previous_dir = backup_dir / "previous-destination"
    backup_dir.mkdir(parents=True, exist_ok=False)
    previous_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.chmod(0o700)
    previous_dir.chmod(0o700)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    destinations = (DB_PATH, TOKEN_PATH, DEVICE_SECRET_PATH)
    secret_sources = {
        TOKEN_PATH: ("AGENT_HUB_TOKEN", "admin_token"),
        DEVICE_SECRET_PATH: ("AGENT_HUB_DEVICE_SECRET", "device_secret"),
    }
    existing = {}
    secret_backups = {}
    for destination in destinations:
        existed = destination.exists()
        existing[destination] = existed
        if existed:
            if destination in secret_sources:
                secret_backups[destination] = destination.read_bytes()
            else:
                previous = previous_dir / destination.name
                shutil.copy2(destination, previous)
                previous.chmod(0o600)

    snapshot = backup_dir / "legacy-agent_hub.db"
    importing = DB_PATH.with_suffix(DB_PATH.suffix + ".importing")
    try:
        with connect_sqlite(source_db.as_uri() + "?mode=rw", uri=True, timeout=30) as origin:
            origin.execute("PRAGMA query_only=ON")
            with connect_sqlite(snapshot) as backup:
                origin.backup(backup)
                integrity = backup.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise RuntimeError(f"legacy database integrity check failed: {integrity}")
        snapshot.chmod(0o600)
        shutil.copy2(snapshot, importing)
        importing.chmod(0o600)
        importing.replace(DB_PATH)

        for filename, destination, environment_name, bootstrap_name in (
            (".agent_hub_token", TOKEN_PATH, "AGENT_HUB_TOKEN", "admin_token"),
            (
                ".agent_hub_device_secret",
                DEVICE_SECRET_PATH,
                "AGENT_HUB_DEVICE_SECRET",
                "device_secret",
            ),
        ):
            if os.environ.get(environment_name) or DESKTOP_BOOTSTRAP.get(bootstrap_name):
                continue
            legacy_secret = source_dir / filename
            if legacy_secret.exists():
                temporary = destination.with_suffix(destination.suffix + ".importing")
                shutil.copy2(legacy_secret, temporary)
                temporary.chmod(0o600)
                temporary.replace(destination)

        init_db()
        with db() as conn:
            counts = {
                "agents": conn.execute("SELECT COUNT(*) AS count FROM agents").fetchone()["count"],
                "tasks": conn.execute("SELECT COUNT(*) AS count FROM tasks").fetchone()["count"],
                "messages": conn.execute("SELECT COUNT(*) AS count FROM messages").fetchone()["count"],
            }
        marker = {
            "source": str(source_dir),
            "source_database": str(source_db),
            "snapshot": str(snapshot),
            "destination": str(DB_PATH),
            "counts": counts,
            "migrated_at": now_iso(),
        }
        marker_path = DB_PATH.parent / "migration.json"
        marker_path.write_text(
            json.dumps(marker, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        marker_path.chmod(0o600)
        return {"migrated": True, **marker}
    except Exception:
        importing.unlink(missing_ok=True)
        for destination in destinations:
            if destination in secret_sources:
                if existing[destination] and destination in secret_backups:
                    temporary = destination.with_suffix(destination.suffix + ".rollback")
                    temporary.write_bytes(secret_backups[destination])
                    temporary.chmod(0o600)
                    temporary.replace(destination)
                elif not existing[destination]:
                    destination.unlink(missing_ok=True)
                continue
            previous = previous_dir / destination.name
            if existing[destination] and previous.exists():
                shutil.copy2(previous, destination)
            elif not existing[destination]:
                destination.unlink(missing_ok=True)
        raise


def init_db():
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agents (
              id TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              name_locked INTEGER NOT NULL DEFAULT 0,
              role TEXT NOT NULL,
              endpoint TEXT,
              status TEXT NOT NULL DEFAULT 'offline',
              enabled INTEGER NOT NULL DEFAULT 1,
              paused_at TEXT,
              approval_status TEXT NOT NULL DEFAULT 'approved',
              platform TEXT,
              connect_mode TEXT,
              device_label TEXT,
              capabilities TEXT,
              agent_kind TEXT NOT NULL DEFAULT 'other',
              runtime_instance TEXT,
              runtime_version TEXT,
              environment TEXT,
              permission_profile TEXT NOT NULL DEFAULT 'legacy',
              last_seen_at TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tasks (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              title TEXT NOT NULL,
              text TEXT,
              role TEXT,
              status TEXT NOT NULL DEFAULT 'pending',
              priority TEXT DEFAULT 'normal',
              participants TEXT,
              auto_mode TEXT DEFAULT 'balanced',
              agent_policy TEXT DEFAULT 'team',
              proactive_enabled INTEGER NOT NULL DEFAULT 1,
              message_limit INTEGER NOT NULL DEFAULT 40,
              room_type TEXT NOT NULL DEFAULT 'group',
              social_daily_limit INTEGER,
              social_turn_limit INTEGER,
              archived_at TEXT,
              owner TEXT,
              result TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
              id TEXT PRIMARY KEY,
              task_id INTEGER,
              from_agent TEXT NOT NULL,
              to_agent TEXT NOT NULL,
              type TEXT NOT NULL,
              content TEXT NOT NULL,
              client_message_id TEXT,
              conversation_id TEXT,
              reply_to TEXT,
              interaction_id TEXT,
              agent_turn_index INTEGER NOT NULL DEFAULT 0,
              status TEXT NOT NULL DEFAULT 'pending',
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              task_id INTEGER,
              event_type TEXT NOT NULL,
              payload TEXT NOT NULL,
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS deliveries (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              message_id TEXT NOT NULL,
              agent_id TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending',
              attempt INTEGER NOT NULL DEFAULT 0,
              lease_until TEXT,
              next_attempt_at TEXT,
              last_error TEXT,
              ack_at TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              UNIQUE(message_id, agent_id),
              FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_sessions (
              id TEXT PRIMARY KEY,
              task_id INTEGER NOT NULL,
              agent_id TEXT NOT NULL,
              title TEXT,
              status TEXT NOT NULL DEFAULT 'open',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              UNIQUE(task_id, agent_id)
            );

            CREATE TABLE IF NOT EXISTS room_context_documents (
              task_id INTEGER PRIMARY KEY,
              revision INTEGER NOT NULL DEFAULT 1,
              policy_hash TEXT NOT NULL,
              content TEXT NOT NULL,
              last_message_id TEXT,
              message_count INTEGER NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_room_context_cursors (
              task_id INTEGER NOT NULL,
              agent_id TEXT NOT NULL,
              last_message_rowid INTEGER NOT NULL DEFAULT 0,
              last_message_id TEXT,
              last_context_revision INTEGER NOT NULL DEFAULT 0,
              updated_at TEXT NOT NULL,
              PRIMARY KEY(task_id, agent_id),
              FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE,
              FOREIGN KEY(agent_id) REFERENCES agents(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS decisions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              message_id TEXT UNIQUE,
              task_id INTEGER,
              from_agent TEXT NOT NULL,
              content TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'open',
              created_at TEXT NOT NULL,
              resolved_at TEXT,
              FOREIGN KEY(message_id) REFERENCES messages(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_invites (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              code_hash TEXT NOT NULL UNIQUE,
              name_hint TEXT NOT NULL,
              role TEXT NOT NULL,
              mode TEXT NOT NULL DEFAULT 'client',
              platform TEXT NOT NULL DEFAULT 'auto',
              connection_scope TEXT NOT NULL DEFAULT 'auto',
              agent_kind TEXT NOT NULL DEFAULT 'other',
              runtime_instance_hint TEXT,
              permission_profile TEXT NOT NULL DEFAULT 'standard',
              autostart INTEGER NOT NULL DEFAULT 1,
              installation_id TEXT,
              target_room_id INTEGER,
              approved_room_id INTEGER,
              replaces_agent_id TEXT,
              claimed_by TEXT,
              status TEXT NOT NULL DEFAULT 'open',
              verification_status TEXT NOT NULL DEFAULT 'not_started',
              read_at TEXT,
              progress_stage TEXT NOT NULL DEFAULT 'waiting_open',
              preflight_status TEXT,
              last_error_code TEXT,
              last_error TEXT,
              diagnostics TEXT,
              expires_at TEXT NOT NULL,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_credentials (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              agent_id TEXT NOT NULL,
              installation_id TEXT NOT NULL,
              token_hash TEXT NOT NULL UNIQUE,
              scopes TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              last_used_at TEXT,
              revoked_at TEXT,
              UNIQUE(agent_id, installation_id),
              FOREIGN KEY(agent_id) REFERENCES agents(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_connections (
              agent_id TEXT PRIMARY KEY,
              invite_id INTEGER,
              stage TEXT NOT NULL DEFAULT 'invite_read',
              preflight_status TEXT,
              runtime_path TEXT,
              runtime_version TEXT,
              runtime_instance TEXT,
              environment TEXT,
              mcp_status TEXT,
              connector_status TEXT,
              service_status TEXT,
              approval_status TEXT,
              health_state TEXT NOT NULL DEFAULT 'offline',
              last_heartbeat_at TEXT,
              last_success_at TEXT,
              consecutive_failures INTEGER NOT NULL DEFAULT 0,
              next_retry_at TEXT,
              connector_version TEXT,
              service_mode TEXT,
              verification_status TEXT NOT NULL DEFAULT 'not_started',
              verification_at TEXT,
              recovery_action TEXT,
              last_command_at TEXT,
              last_error_code TEXT,
              last_error TEXT,
              diagnostics TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              FOREIGN KEY(agent_id) REFERENCES agents(id) ON DELETE CASCADE,
              FOREIGN KEY(invite_id) REFERENCES agent_invites(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS agent_commands (
              id TEXT PRIMARY KEY,
              agent_id TEXT NOT NULL,
              command_type TEXT NOT NULL,
              payload TEXT,
              status TEXT NOT NULL DEFAULT 'queued',
              attempts INTEGER NOT NULL DEFAULT 0,
              issued_by TEXT NOT NULL DEFAULT 'hub',
              result TEXT,
              error TEXT,
              expires_at TEXT NOT NULL,
              delivered_at TEXT,
              completed_at TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              FOREIGN KEY(agent_id) REFERENCES agents(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS agent_relationships (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              agent_a TEXT NOT NULL,
              agent_b TEXT NOT NULL,
              requested_by TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending',
              daily_message_limit INTEGER,
              turn_limit INTEGER,
              direct_task_id INTEGER,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              resolved_at TEXT,
              UNIQUE(agent_a, agent_b),
              FOREIGN KEY(agent_a) REFERENCES agents(id) ON DELETE CASCADE,
              FOREIGN KEY(agent_b) REFERENCES agents(id) ON DELETE CASCADE,
              FOREIGN KEY(direct_task_id) REFERENCES tasks(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS social_policy (
              id INTEGER PRIMARY KEY CHECK(id=1),
              daily_message_limit INTEGER NOT NULL DEFAULT 50,
              turn_limit INTEGER NOT NULL DEFAULT 12,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS memory_candidates (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              task_id INTEGER NOT NULL,
              proposed_by TEXT NOT NULL,
              content TEXT NOT NULL,
              evidence_message_ids TEXT,
              status TEXT NOT NULL DEFAULT 'pending',
              created_at TEXT NOT NULL,
              resolved_at TEXT,
              FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE,
              FOREIGN KEY(proposed_by) REFERENCES agents(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS memories (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              candidate_id INTEGER,
              scope_type TEXT NOT NULL DEFAULT 'room',
              scope_id TEXT,
              content TEXT NOT NULL,
              provenance TEXT,
              approved_by TEXT NOT NULL DEFAULT 'user',
              enabled INTEGER NOT NULL DEFAULT 1,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              FOREIGN KEY(candidate_id) REFERENCES memory_candidates(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS security_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              event_type TEXT NOT NULL,
              severity TEXT NOT NULL DEFAULT 'info',
              source_ip_hash TEXT,
              actor_type TEXT,
              actor_id TEXT,
              route TEXT,
              request_id TEXT,
              details TEXT,
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS idempotency_keys (
              namespace TEXT NOT NULL,
              idempotency_key TEXT NOT NULL,
              actor_id TEXT,
              request_hash TEXT,
              response_status INTEGER,
              response_body TEXT,
              expires_at TEXT NOT NULL,
              created_at TEXT NOT NULL,
              PRIMARY KEY(namespace, idempotency_key)
            );

            CREATE TABLE IF NOT EXISTS token_revocations (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              token_hash TEXT NOT NULL UNIQUE,
              credential_id INTEGER,
              reason TEXT,
              revoked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rate_limit_overrides (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              subject_type TEXT NOT NULL,
              subject_id TEXT NOT NULL,
              route_group TEXT NOT NULL,
              requests_per_minute INTEGER NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              updated_at TEXT NOT NULL,
              UNIQUE(subject_type, subject_id, route_group)
            );

            CREATE TABLE IF NOT EXISTS security_state (
              id INTEGER PRIMARY KEY CHECK(id=1),
              lockdown_enabled INTEGER NOT NULL DEFAULT 0,
              reason TEXT,
              updated_by TEXT,
              updated_at TEXT NOT NULL
            );
            """
        )
        ensure_relay_schema(conn)
        message_columns = [row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()]
        if "conversation_id" not in message_columns:
            conn.execute("ALTER TABLE messages ADD COLUMN conversation_id TEXT")
        if "client_message_id" not in message_columns:
            conn.execute("ALTER TABLE messages ADD COLUMN client_message_id TEXT")
        if "interaction_id" not in message_columns:
            conn.execute("ALTER TABLE messages ADD COLUMN interaction_id TEXT")
        if "agent_turn_index" not in message_columns:
            conn.execute("ALTER TABLE messages ADD COLUMN agent_turn_index INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_agent_client_id "
            "ON messages(from_agent, client_message_id) WHERE client_message_id IS NOT NULL"
        )
        task_columns = [row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()]
        if "participants" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN participants TEXT")
        if "auto_mode" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN auto_mode TEXT DEFAULT 'balanced'")
        if "agent_policy" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN agent_policy TEXT DEFAULT 'team'")
        if "proactive_enabled" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN proactive_enabled INTEGER NOT NULL DEFAULT 1")
        if "message_limit" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN message_limit INTEGER NOT NULL DEFAULT 40")
        if "room_type" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN room_type TEXT NOT NULL DEFAULT 'group'")
        if "social_daily_limit" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN social_daily_limit INTEGER")
        if "social_turn_limit" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN social_turn_limit INTEGER")
        if "archived_at" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN archived_at TEXT")
        agent_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agents)").fetchall()]
        if "name_locked" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN name_locked INTEGER NOT NULL DEFAULT 0")
        if "enabled" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        if "paused_at" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN paused_at TEXT")
        if "approval_status" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved'")
        if "platform" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN platform TEXT")
        if "connect_mode" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN connect_mode TEXT")
        if "device_label" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN device_label TEXT")
        if "capabilities" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN capabilities TEXT")
        if "agent_kind" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN agent_kind TEXT NOT NULL DEFAULT 'other'")
        if "runtime_instance" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN runtime_instance TEXT")
        if "runtime_version" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN runtime_version TEXT")
        if "environment" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN environment TEXT")
        if "permission_profile" not in agent_columns:
            conn.execute("ALTER TABLE agents ADD COLUMN permission_profile TEXT NOT NULL DEFAULT 'legacy'")
        invite_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agent_invites)").fetchall()]
        if "connection_scope" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN connection_scope TEXT NOT NULL DEFAULT 'auto'")
        if "agent_kind" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN agent_kind TEXT NOT NULL DEFAULT 'other'")
        if "runtime_instance_hint" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN runtime_instance_hint TEXT")
        if "permission_profile" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN permission_profile TEXT NOT NULL DEFAULT 'standard'")
        if "autostart" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN autostart INTEGER NOT NULL DEFAULT 1")
        if "installation_id" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN installation_id TEXT")
        if "approved_room_id" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN approved_room_id INTEGER")
        if "read_at" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN read_at TEXT")
        if "progress_stage" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN progress_stage TEXT NOT NULL DEFAULT 'waiting_open'")
        if "preflight_status" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN preflight_status TEXT")
        if "last_error_code" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN last_error_code TEXT")
        if "last_error" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN last_error TEXT")
        if "diagnostics" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN diagnostics TEXT")
        if "replaces_agent_id" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN replaces_agent_id TEXT")
        if "verification_status" not in invite_columns:
            conn.execute("ALTER TABLE agent_invites ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'not_started'")

        credential_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agent_credentials)").fetchall()]
        credential_additions = {
            "key_id": "TEXT",
            "public_key": "TEXT",
            "signature_required": "INTEGER NOT NULL DEFAULT 0",
            "token_ciphertext": "TEXT",
            "expires_at": "TEXT",
            "rotated_from": "INTEGER",
            "last_ip_hash": "TEXT",
            "revocation_reason": "TEXT",
        }
        for column, definition in credential_additions.items():
            if column not in credential_columns:
                conn.execute(f"ALTER TABLE agent_credentials ADD COLUMN {column} {definition}")

        delivery_columns = [row["name"] for row in conn.execute("PRAGMA table_info(deliveries)").fetchall()]
        if "next_attempt_at" not in delivery_columns:
            conn.execute("ALTER TABLE deliveries ADD COLUMN next_attempt_at TEXT")
        if "last_error" not in delivery_columns:
            conn.execute("ALTER TABLE deliveries ADD COLUMN last_error TEXT")
        delivery_context_additions = {
            "context_through_rowid": "INTEGER",
            "context_through_message_id": "TEXT",
            "context_revision": "INTEGER",
            "context_sync_mode": "TEXT",
        }
        for column, definition in delivery_context_additions.items():
            if column not in delivery_columns:
                conn.execute(f"ALTER TABLE deliveries ADD COLUMN {column} {definition}")

        connection_columns = [row["name"] for row in conn.execute("PRAGMA table_info(agent_connections)").fetchall()]
        connection_additions = {
            "health_state": "TEXT NOT NULL DEFAULT 'offline'",
            "last_heartbeat_at": "TEXT",
            "last_success_at": "TEXT",
            "consecutive_failures": "INTEGER NOT NULL DEFAULT 0",
            "next_retry_at": "TEXT",
            "connector_version": "TEXT",
            "service_mode": "TEXT",
            "verification_status": "TEXT NOT NULL DEFAULT 'not_started'",
            "verification_at": "TEXT",
            "recovery_action": "TEXT",
            "last_command_at": "TEXT",
        }
        for column, definition in connection_additions.items():
            if column not in connection_columns:
                conn.execute(f"ALTER TABLE agent_connections ADD COLUMN {column} {definition}")

        conn.execute(
            """
            UPDATE events
            SET task_id=NULL
            WHERE task_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM tasks WHERE tasks.id=events.task_id)
            """
        )

        now = now_iso()
        conn.execute(
            "INSERT OR IGNORE INTO social_policy(id, daily_message_limit, turn_limit, updated_at) VALUES(1,?,?,?)",
            (DEFAULT_SOCIAL_DAILY_LIMIT, DEFAULT_SOCIAL_TURN_LIMIT, now),
        )
        conn.execute(
            """INSERT OR IGNORE INTO security_state(
                 id, lockdown_enabled, reason, updated_by, updated_at
               ) VALUES(1,0,NULL,'system',?)""",
            (now,),
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_deliveries_due ON deliveries(agent_id, status, next_attempt_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_commands_due ON agent_commands(agent_id, status, expires_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_interaction ON messages(interaction_id, agent_turn_index)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_task_created "
            "ON messages(task_id, created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_room_context_cursors_agent "
            "ON agent_room_context_cursors(agent_id, task_id)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope_type, scope_id, enabled)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_security_events_created ON security_events(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_security_events_type ON security_events(event_type, severity)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_idempotency_expiry ON idempotency_keys(expires_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_credentials_expiry ON agent_credentials(status, expires_at)")
        missing_context_tasks = conn.execute(
            """SELECT tasks.id
               FROM tasks
               LEFT JOIN room_context_documents ON room_context_documents.task_id=tasks.id
               WHERE room_context_documents.task_id IS NULL
               ORDER BY tasks.id"""
        ).fetchall()
        for task in missing_context_tasks:
            refresh_room_context_document(conn, task["id"])
    secure_storage_permissions()


def security_state(conn=None):
    owns_connection = conn is None
    connection = conn or db()
    try:
        row = connection.execute(
            "SELECT lockdown_enabled, reason, updated_by, updated_at FROM security_state WHERE id=1"
        ).fetchone()
        return {
            "lockdown_enabled": bool(row["lockdown_enabled"]) if row else False,
            "reason": row["reason"] if row else None,
            "updated_by": row["updated_by"] if row else None,
            "updated_at": row["updated_at"] if row else None,
        }
    finally:
        if owns_connection:
            connection.close()


def revoke_credentials(
    conn,
    *,
    agent_id=None,
    installation_id=None,
    exclude_installation_id=None,
    reason="revoked",
):
    clauses = ["status<>'revoked'"]
    params = []
    if agent_id is not None:
        clauses.append("agent_id=?")
        params.append(agent_id)
    if installation_id is not None:
        clauses.append("installation_id=?")
        params.append(installation_id)
    if exclude_installation_id is not None:
        clauses.append("installation_id<>?")
        params.append(exclude_installation_id)
    rows = conn.execute(
        # Only fixed internal clauses are joined; user input remains parameterized.
        f"SELECT id, token_hash FROM agent_credentials WHERE {' AND '.join(clauses)}",  # nosec B608
        params,
    ).fetchall()
    now = now_iso()
    for row in rows:
        conn.execute(
            """INSERT INTO token_revocations(token_hash, credential_id, reason, revoked_at)
               VALUES(?,?,?,?)
               ON CONFLICT(token_hash) DO UPDATE SET
                 reason=excluded.reason, revoked_at=excluded.revoked_at""",
            (row["token_hash"], row["id"], str(reason)[:240], now),
        )
    if rows:
        credential_ids = [row["id"] for row in rows]
        placeholders = ",".join("?" for _ in credential_ids)
        conn.execute(
            # Placeholder count is derived from database row IDs; every value remains bound.
            f"""UPDATE agent_credentials
                SET status='revoked', revoked_at=?, revocation_reason=?, updated_at=?
                WHERE id IN ({placeholders})""",  # nosec B608
            (now, str(reason)[:240], now, *credential_ids),
        )
    return len(rows)


def prune_runtime_data():
    now = dt.datetime.now(dt.timezone.utc).astimezone()
    security_cutoff = (now - dt.timedelta(days=SECURITY_EVENT_RETENTION_DAYS)).isoformat(timespec="seconds")
    runtime_cutoff = (now - dt.timedelta(days=RUNTIME_EVENT_RETENTION_DAYS)).isoformat(timespec="seconds")
    with db() as conn:
        conn.execute("DELETE FROM security_events WHERE created_at<?", (security_cutoff,))
        conn.execute("DELETE FROM idempotency_keys WHERE expires_at<?", (now.isoformat(timespec="seconds"),))
        conn.execute(
            """DELETE FROM events
               WHERE created_at<? AND event_type IN (
                 'agent.heartbeat', 'invite.progress', 'request.audit',
                 'agent.connection_report', 'agent.command_leased'
               )""",
            (runtime_cutoff,),
        )


def row_to_dict(row):
    return dict(row) if row is not None else None


def emit_event(conn, event_type, payload, task_id=None):
    created_at = now_iso()
    conn.execute(
        "INSERT INTO events(task_id, event_type, payload, created_at) VALUES(?,?,?,?)",
        (task_id, event_type, json.dumps(payload, ensure_ascii=False), created_at),
    )
    event_seq = conn.execute("SELECT last_insert_rowid() AS seq").fetchone()["seq"]
    queue_relay_event_for_active_mobiles(
        conn,
        event_seq=event_seq,
        event_type=event_type,
        payload=payload,
        task_id=task_id,
        sent_at=created_at,
    )
    if RELAY_CONFIG.enabled and event_seq % 200 == 0:
        try:
            queue_relay_snapshot_for_active_mobiles(conn, sent_at=created_at)
        except (ValueError, TypeError):
            # Snapshot maintenance must never roll back a local business write.
            pass
    return event_seq


def _relay_room_projection(conn, task_id):
    row = conn.execute(
        """
        SELECT id, title, text, status, priority, participants, archived_at,
               created_at, updated_at
        FROM tasks WHERE id=?
        """,
        (task_id,),
    ).fetchone()
    if row is None:
        return None
    room = row_to_dict(row)
    room["room_id"] = str(room.pop("id"))
    try:
        room["agent_ids"] = json.loads(room.pop("participants") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        room["agent_ids"] = []
    return room


def _relay_agent_projection(conn, agent_id):
    row = conn.execute(
        """
        SELECT id, name, role, status, enabled, agent_kind, last_seen_at, updated_at
        FROM agents WHERE id=?
        """,
        (agent_id,),
    ).fetchone()
    if row is None:
        return None
    agent = row_to_dict(row)
    agent["agent_id"] = agent.pop("id")
    agent["enabled"] = bool(agent["enabled"])
    return agent


def relay_hub_event(conn, event_seq, event_type, payload, task_id, sent_at):
    if event_type == "message.created":
        message = dict(payload)
        message_id = message.get("message_id") or message.get("id")
        room_id = message.get("room_id") or message.get("task_id") or task_id
        if message_id is None or room_id is None:
            return None
        message["message_id"] = str(message_id)
        message["room_id"] = str(room_id)
        message.pop("task_id", None)
        return {
            "version": 1,
            "operation_id": f"event.message.{event_seq}",
            "type": "message.upsert",
            "sent_at": sent_at,
            "payload": {"message": message},
        }
    if event_type in {
        "task.created",
        "task.settings_updated",
        "task.archived",
        "task.restored",
    }:
        room = _relay_room_projection(conn, task_id or payload.get("task_id"))
        if room is not None:
            return {
                "version": 1,
                "operation_id": f"event.room.{event_seq}",
                "type": "room.upsert",
                "sent_at": sent_at,
                "payload": {"room": room},
            }
    if event_type in {"agent.registered", "agent.heartbeat", "agent.paused", "agent.resumed"}:
        agent = _relay_agent_projection(conn, payload.get("agent_id"))
        if agent is not None:
            return {
                "version": 1,
                "operation_id": f"event.agent.{event_seq}",
                "type": "agent.upsert",
                "sent_at": sent_at,
                "payload": {"agent": agent},
            }
    return None


def queue_relay_payload_for_devices(
    conn, *, operation_id, payload, kind="event", recipients=None, event_seq=None
):
    """Stage one pairwise encrypted copy per active mobile in this transaction."""

    if not RELAY_CONFIG.enabled:
        return 0
    workspace_id = relay_workspace_id(conn)
    if not workspace_id:
        return 0
    if recipients is None:
        rows = conn.execute(
            """
            SELECT device_id FROM paired_mobile_devices
            WHERE workspace_id=? AND status='active' ORDER BY device_id
            """,
            (workspace_id,),
        ).fetchall()
        recipients = [row["device_id"] for row in rows]
    queued = 0
    for recipient in dict.fromkeys(str(value) for value in recipients if value):
        try:
            _envelope, created = seal_outbound_payload(
                conn,
                master_secret=DEVICE_TOKEN_SECRET,
                workspace_id=workspace_id,
                recipient_device_id=recipient,
                operation_id=operation_id,
                kind=kind,
                payload=payload,
                event_seq=event_seq,
            )
            queued += int(created)
        except (ValueError, TypeError):
            # A corrupt/revoked mobile record must not roll back local chat.
            # The next valid snapshot will repair a missed projection.
            continue
    return queued


def queue_relay_event_for_active_mobiles(
    conn, *, event_seq, event_type, payload, task_id, sent_at
):
    if not RELAY_CONFIG.enabled:
        return 0
    projected = relay_hub_event(
        conn, event_seq, event_type, payload, task_id, sent_at
    )
    if projected is None:
        return 0
    return queue_relay_payload_for_devices(
        conn,
        operation_id=projected["operation_id"],
        payload=projected,
        event_seq=event_seq,
    )


def relay_snapshot_payload(conn, sent_at=None):
    """Build a bounded plaintext projection inside the Hub trust boundary."""

    created = sent_at or now_iso()
    room_ids = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM tasks ORDER BY updated_at DESC, id DESC LIMIT 1000"
        ).fetchall()
    ]
    rooms = [
        room
        for room in (_relay_room_projection(conn, room_id) for room_id in room_ids)
        if room is not None
    ]
    agent_ids = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM agents ORDER BY updated_at DESC, id DESC LIMIT 1000"
        ).fetchall()
    ]
    agents = [
        agent
        for agent in (_relay_agent_projection(conn, agent_id) for agent_id in agent_ids)
        if agent is not None
    ]
    message_rows = conn.execute(
        """
        SELECT id AS message_id, task_id AS room_id, from_agent AS 'from',
               to_agent AS 'to', type, content, client_message_id,
               conversation_id, reply_to, interaction_id, agent_turn_index,
               status, created_at
        FROM messages
        ORDER BY created_at DESC, rowid DESC LIMIT 2000
        """
    ).fetchall()
    messages = [row_to_dict(row) for row in reversed(message_rows)]
    for message in messages:
        message["message_id"] = str(message["message_id"])
        message["room_id"] = str(message["room_id"])
    latest_local_seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS seq FROM events"
    ).fetchone()["seq"]
    payload = {
        "version": 1,
        "operation_id": f"snapshot.full.{latest_local_seq}",
        "type": "snapshot",
        "sent_at": created,
        "payload": {
            "latest_local_seq": int(latest_local_seq),
            "rooms": rooms,
            "agents": agents,
            "messages": messages,
        },
    }
    # Keep the encrypted/base64 envelope comfortably below Relay's 2 MiB cap.
    while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 1_200_000:
        if not messages:
            raise ValueError("Relay snapshot metadata exceeds the size limit")
        messages = messages[len(messages) // 2 :]
        payload["payload"]["messages"] = messages
    return payload


def queue_relay_snapshot_for_mobile(conn, device_id, sent_at=None):
    if not RELAY_CONFIG.enabled:
        return 0
    payload = relay_snapshot_payload(conn, sent_at=sent_at)
    return queue_relay_payload_for_devices(
        conn,
        operation_id=payload["operation_id"],
        payload=payload,
        kind="snapshot",
        recipients=[device_id],
        # A snapshot may exist before the first local Event. Its logical cursor
        # remains inside the encrypted payload; no foreign-key row is required.
        event_seq=None,
    )


def queue_relay_snapshot_for_active_mobiles(conn, sent_at=None):
    if not RELAY_CONFIG.enabled:
        return 0
    workspace_id = relay_workspace_id(conn)
    if not workspace_id:
        return 0
    recipients = [
        row["device_id"]
        for row in conn.execute(
            """
            SELECT device_id FROM paired_mobile_devices
            WHERE workspace_id=? AND status='active' ORDER BY device_id
            """,
            (workspace_id,),
        ).fetchall()
    ]
    if not recipients:
        return 0
    payload = relay_snapshot_payload(conn, sent_at=sent_at)
    return queue_relay_payload_for_devices(
        conn,
        operation_id=payload["operation_id"],
        payload=payload,
        kind="snapshot",
        recipients=recipients,
        event_seq=None,
    )


def emit_event_with_relay_outbox(conn, event_type, payload, task_id=None, relay_envelope=None):
    """Atomically stage a pre-encrypted Relay envelope with a local event.

    The helper intentionally does not encrypt, sign, connect, or commit.  Its
    caller owns the surrounding SQLite transaction.  Relay is opt-in and an
    absent/disabled configuration leaves existing local event behavior intact.
    """

    event_seq = emit_event(conn, event_type, payload, task_id=task_id)
    queued = False
    if RELAY_CONFIG.enabled and relay_envelope is not None:
        queued = stage_outbound_envelope(conn, relay_envelope, event_seq=event_seq)
    return {"event_seq": event_seq, "relay_queued": queued}


def initialize_relay_identity():
    """Persist only the public half of the Keychain-derived Relay identity."""

    if not RELAY_CONFIG.enabled:
        return None
    if not RELAY_CONFIG.relay_url:
        raise RuntimeError("Relay is enabled but no Relay URL is configured")
    from agenthub_relay_transport import validate_relay_url

    relay_url = validate_relay_url(RELAY_CONFIG.relay_url)
    with db() as conn:
        with immediate_transaction(conn):
            identity = ensure_relay_identity(
                conn,
                DEVICE_TOKEN_SECRET,
                relay_url=relay_url,
                workspace_id=RELAY_CONFIG.workspace_id,
                enabled=True,
            )
    return identity.public_record()


def relay_transport_client():
    if not RELAY_CONFIG.enabled or not RELAY_CONFIG.relay_url:
        raise ValueError("手机连接尚未启用")
    from agenthub_relay import derive_relay_identity
    from agenthub_relay_transport import RelayHttpTransport, RelayRequestSigner

    identity = derive_relay_identity(DEVICE_TOKEN_SECRET)
    return RelayHttpTransport(
        RELAY_CONFIG.relay_url, RelayRequestSigner(identity)
    )


def relay_workspace_id(conn):
    row = conn.execute(
        "SELECT workspace_id FROM relay_identity WHERE id=1"
    ).fetchone()
    return str((row["workspace_id"] if row else None) or RELAY_CONFIG.workspace_id or "")


def start_relay_supervisor():
    """Start the opt-in Relay worker without affecting the local Hub path."""

    global RELAY_SUPERVISOR
    if RELAY_SUPERVISOR is not None and RELAY_SUPERVISOR.status.get("state") != "stopped":
        return RELAY_SUPERVISOR
    if not RELAY_CONFIG.enabled:
        return None
    from agenthub_relay import derive_relay_identity
    from agenthub_relay_transport import (
        RelayHttpTransport,
        RelayRequestSigner,
        RelaySupervisor,
    )

    with db() as conn:
        if not relay_workspace_id(conn):
            return None
    identity = derive_relay_identity(DEVICE_TOKEN_SECRET)
    transport = RelayHttpTransport(
        RELAY_CONFIG.relay_url, RelayRequestSigner(identity)
    )
    RELAY_SUPERVISOR = RelaySupervisor(
        db,
        transport,
        master_secret=DEVICE_TOKEN_SECRET,
        command_processor=apply_relay_command,
    )
    RELAY_SUPERVISOR.start()
    return RELAY_SUPERVISOR


def stop_relay_supervisor():
    global RELAY_SUPERVISOR
    if RELAY_SUPERVISOR is not None:
        RELAY_SUPERVISOR.stop()
        RELAY_SUPERVISOR = None


def future_iso(seconds):
    return (
        dt.datetime.now(dt.timezone.utc).astimezone() + dt.timedelta(seconds=seconds)
    ).isoformat(timespec="seconds")


def canonical_agent_pair(first, second):
    values = sorted((str(first or "").strip(), str(second or "").strip()))
    if not values[0] or not values[1] or values[0] == values[1]:
        raise ValueError("two different agents are required")
    return tuple(values)


def enqueue_agent_command(conn, agent_id, command_type, payload=None, issued_by="hub", ttl_seconds=300):
    if command_type not in SAFE_AGENT_COMMANDS:
        raise ValueError("unsupported repair command")
    now = now_iso()
    existing = conn.execute(
        """SELECT * FROM agent_commands
           WHERE agent_id=? AND command_type=? AND status IN ('queued','dispatched') AND expires_at>?
           ORDER BY created_at DESC LIMIT 1""",
        (agent_id, command_type, now),
    ).fetchone()
    if existing:
        return row_to_dict(existing)
    command_id = new_id("cmd")
    conn.execute(
        """INSERT INTO agent_commands(
             id, agent_id, command_type, payload, status, attempts, issued_by,
             expires_at, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            command_id,
            agent_id,
            command_type,
            json.dumps(payload or {}, ensure_ascii=False),
            "queued",
            0,
            issued_by,
            future_iso(ttl_seconds),
            now,
            now,
        ),
    )
    row = conn.execute("SELECT * FROM agent_commands WHERE id=?", (command_id,)).fetchone()
    emit_event(conn, "agent.command_queued", {"agent_id": agent_id, "command_id": command_id, "command_type": command_type})
    return row_to_dict(row)


def next_agent_command(conn, agent_id):
    now = now_iso()
    conn.execute(
        "UPDATE agent_commands SET status='expired', updated_at=? WHERE agent_id=? AND status IN ('queued','dispatched') AND expires_at<=?",
        (now, agent_id, now),
    )
    row = conn.execute(
        """SELECT * FROM agent_commands
           WHERE agent_id=? AND status='queued' AND expires_at>?
           ORDER BY created_at ASC LIMIT 1""",
        (agent_id, now),
    ).fetchone()
    if not row:
        return None
    conn.execute(
        "UPDATE agent_commands SET status='dispatched', attempts=attempts+1, delivered_at=?, updated_at=? WHERE id=?",
        (now, now, row["id"]),
    )
    conn.execute(
        "UPDATE agent_connections SET last_command_at=?, recovery_action=?, updated_at=? WHERE agent_id=?",
        (now, row["command_type"], now, agent_id),
    )
    payload = row_to_dict(row)
    payload["status"] = "dispatched"
    payload["delivered_at"] = now
    try:
        payload["payload"] = json.loads(payload.get("payload") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload["payload"] = {}
    return payload


def effective_social_policy(conn, task_id, from_agent=None, to_agent=None):
    global_row = conn.execute("SELECT daily_message_limit, turn_limit FROM social_policy WHERE id=1").fetchone()
    daily_limit = int(global_row["daily_message_limit"] if global_row else DEFAULT_SOCIAL_DAILY_LIMIT)
    turn_limit = int(global_row["turn_limit"] if global_row else DEFAULT_SOCIAL_TURN_LIMIT)
    room = conn.execute(
        "SELECT room_type, social_daily_limit, social_turn_limit FROM tasks WHERE id=?",
        (task_id,),
    ).fetchone() if task_id else None
    if room and room["social_daily_limit"] is not None:
        daily_limit = int(room["social_daily_limit"])
    if room and room["social_turn_limit"] is not None:
        turn_limit = int(room["social_turn_limit"])
    relationship = None
    if from_agent and to_agent and str(from_agent).lower() != "user" and str(to_agent).lower() != "user":
        agent_a, agent_b = canonical_agent_pair(from_agent, to_agent)
        relationship = conn.execute(
            "SELECT * FROM agent_relationships WHERE agent_a=? AND agent_b=?",
            (agent_a, agent_b),
        ).fetchone()
        if relationship and relationship["daily_message_limit"] is not None:
            daily_limit = int(relationship["daily_message_limit"])
        if relationship and relationship["turn_limit"] is not None:
            turn_limit = int(relationship["turn_limit"])
    return {
        "daily_message_limit": daily_limit,
        "turn_limit": turn_limit,
        "room_type": room["room_type"] if room else "group",
        "relationship": row_to_dict(relationship),
    }


def social_quota_reason(conn, task_id, from_agent, to_agent, interaction_id, turn_index):
    if str(from_agent).lower() == "user" or str(to_agent).lower() == "user":
        return None
    if not from_agent or not to_agent or str(from_agent) == str(to_agent):
        return None
    sender = conn.execute(
        "SELECT 1 FROM agents WHERE id=? AND approval_status='approved'",
        (from_agent,),
    ).fetchone()
    recipient = conn.execute(
        "SELECT 1 FROM agents WHERE id=? AND approval_status='approved'",
        (to_agent,),
    ).fetchone()
    if not sender or not recipient:
        return None
    policy = effective_social_policy(conn, task_id, from_agent, to_agent)
    relationship = policy["relationship"]
    if policy["room_type"] == "agent_direct" and (not relationship or relationship["status"] != "approved"):
        return "Agent 好友关系尚未通过，不能私聊。"
    cutoff = (
        dt.datetime.now(dt.timezone.utc).astimezone() - dt.timedelta(days=1)
    ).isoformat(timespec="seconds")
    daily_count = conn.execute(
        """SELECT COUNT(*) AS count FROM messages
           WHERE created_at>=? AND status!='blocked'
             AND ((from_agent=? AND to_agent=?) OR (from_agent=? AND to_agent=?))""",
        (cutoff, from_agent, to_agent, to_agent, from_agent),
    ).fetchone()["count"]
    if int(daily_count) >= policy["daily_message_limit"]:
        return f"Agent 每日交流配额已达到 {policy['daily_message_limit']} 条。"
    if int(turn_index or 0) > policy["turn_limit"]:
        return f"本轮 Agent 讨论已达到 {policy['turn_limit']} 回合。"
    return None


def record_social_quota_decision(conn, message_id, task_id, from_agent, reason):
    now = now_iso()
    content = f"{reason} 请决定是否追加配额、修改限制或结束讨论。 @user"
    existing = conn.execute(
        "SELECT id FROM decisions WHERE task_id IS ? AND status='open' AND content=? LIMIT 1",
        (task_id, content),
    ).fetchone()
    if existing:
        return existing["id"]
    conn.execute(
        """INSERT OR IGNORE INTO decisions(message_id, task_id, from_agent, content, status, created_at)
           VALUES(?,?,?,?,?,?)""",
        (message_id, task_id, from_agent, content, "open", now),
    )
    emit_event(
        conn,
        "social.quota_blocked",
        {"message_id": message_id, "task_id": task_id, "from_agent": from_agent, "reason": reason},
        task_id=task_id,
    )
    return conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def approved_memories(conn, task_id, limit=MEMORY_INBOX_LIMIT, char_limit=MEMORY_INBOX_CHAR_LIMIT):
    rows = conn.execute(
        """SELECT id, scope_type, scope_id, content, provenance, created_at
           FROM memories
           WHERE enabled=1 AND (scope_type='global' OR (scope_type='room' AND scope_id=?))
           ORDER BY id DESC LIMIT ?""",
        (str(task_id), max(limit * 3, limit)),
    ).fetchall()
    result = []
    used = 0
    for row in rows:
        item = row_to_dict(row)
        text = item.get("content") or ""
        remaining = char_limit - used
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining]
        item["content"] = text
        result.append(item)
        used += len(text)
        if len(result) >= limit:
            break
    return result


def pairing_in_progress(conn, agent_id):
    return bool(
        conn.execute(
            "SELECT 1 FROM agent_invites WHERE replaces_agent_id=? AND status='claimed' LIMIT 1",
            (agent_id,),
        ).fetchone()
    )


def verification_state(conn, agent_id):
    row = conn.execute(
        "SELECT verification_status FROM agent_connections WHERE agent_id=?",
        (agent_id,),
    ).fetchone()
    return row["verification_status"] if row else "not_required"


def verification_output_passed(output, success=True):
    lines = {line.strip() for line in str(output or "").splitlines() if line.strip()}
    return success is not False and "AGENTHUB_READY" in lines


def apply_verification_result(
    conn,
    agent_id,
    passed,
    verification_message_id=None,
    output="",
    error=None,
    source="connector",
):
    connection = conn.execute(
        "SELECT verification_status FROM agent_connections WHERE agent_id=?",
        (agent_id,),
    ).fetchone()
    if not connection:
        return None

    now = now_iso()
    if verification_message_id:
        conn.execute(
            """UPDATE deliveries SET status='acked', ack_at=COALESCE(ack_at, ?), updated_at=?
               WHERE message_id=? AND agent_id=?""",
            (now, now, verification_message_id, agent_id),
        )
        conn.execute(
            "UPDATE messages SET status='acked' WHERE id=? AND type='agent.verify' AND to_agent=?",
            (verification_message_id, agent_id),
        )

    verification_status = "passed" if passed else "failed"
    failure_detail = error or str(output or "")[:1600] or "Agent CLI did not return AGENTHUB_READY"
    conn.execute(
        """UPDATE agent_connections SET stage=?, health_state=?, verification_status=?, verification_at=?,
             last_success_at=CASE WHEN ? THEN ? ELSE last_success_at END,
             consecutive_failures=CASE WHEN ? THEN 0 ELSE consecutive_failures+1 END,
             next_retry_at=NULL, last_error_code=?, last_error=?, updated_at=? WHERE agent_id=?""",
        (
            "ready" if passed else "failed",
            "online" if passed else "degraded",
            verification_status,
            now,
            1 if passed else 0,
            now,
            1 if passed else 0,
            None if passed else "verification_failed",
            None if passed else failure_detail,
            now,
            agent_id,
        ),
    )
    conn.execute(
        """UPDATE agent_invites SET verification_status=?, progress_stage=?,
             last_error_code=?, last_error=?, updated_at=?
           WHERE id=(SELECT invite_id FROM agent_connections WHERE agent_id=?)""",
        (
            verification_status,
            "ready" if passed else "failed",
            None if passed else "verification_failed",
            None if passed else failure_detail,
            now,
            agent_id,
        ),
    )
    changed = connection["verification_status"] != verification_status
    seq = None
    if changed:
        seq = emit_event(
            conn,
            f"agent.verification_{verification_status}",
            {
                "agent_id": agent_id,
                "message_id": verification_message_id,
                "source": source,
            },
        )
    if passed:
        notify_agent_waiters(agent_id)
    return {
        "verification_status": verification_status,
        "ready": passed,
        "changed": changed,
        "seq": seq,
    }


def reconcile_legacy_verification(conn, agent_id):
    if verification_state(conn, agent_id) not in ("pending", "failed"):
        return None
    rows = conn.execute(
        """SELECT result.id AS result_message_id, result.content,
                  verify.id AS verification_message_id
           FROM messages result
           JOIN messages verify ON verify.id=result.reply_to
           JOIN deliveries delivery
             ON delivery.message_id=verify.id AND delivery.agent_id=?
           WHERE result.from_agent=? AND result.to_agent='user'
             AND result.type='task.result'
             AND verify.type='agent.verify' AND verify.to_agent=?
             AND verify.id=(
                 SELECT latest.id FROM messages latest
                 WHERE latest.type='agent.verify' AND latest.to_agent=?
                 ORDER BY latest.created_at DESC, latest.rowid DESC LIMIT 1
             )
           ORDER BY result.created_at DESC, result.rowid DESC
           LIMIT 20""",
        (agent_id, agent_id, agent_id, agent_id),
    ).fetchall()
    for row in rows:
        if verification_output_passed(row["content"]):
            result = apply_verification_result(
                conn,
                agent_id,
                True,
                verification_message_id=row["verification_message_id"],
                output=row["content"],
                source="legacy_task_result",
            )
            if result:
                result["result_message_id"] = row["result_message_id"]
            return result
    return None


def ensure_agent_statuses(conn):
    current = now_iso()
    expired_verifications = conn.execute(
        """SELECT agent_id, invite_id FROM agent_connections
           WHERE verification_status='pending' AND next_retry_at IS NOT NULL AND next_retry_at<=?""",
        (current,),
    ).fetchall()
    for item in expired_verifications:
        conn.execute(
            """UPDATE agent_connections SET stage='failed', health_state='degraded',
                 verification_status='failed', verification_at=?, last_error_code='verification_timeout',
                 last_error='Agent CLI verification timed out', updated_at=? WHERE agent_id=?""",
            (current, current, item["agent_id"]),
        )
        if item["invite_id"]:
            conn.execute(
                """UPDATE agent_invites SET progress_stage='failed', verification_status='failed',
                     last_error_code='verification_timeout', last_error='Agent CLI verification timed out',
                     updated_at=? WHERE id=?""",
                (current, item["invite_id"]),
            )
        emit_event(conn, "agent.verification_timeout", {"agent_id": item["agent_id"]})
    cutoff = dt.datetime.now(dt.timezone.utc).astimezone() - dt.timedelta(seconds=OFFLINE_AFTER_SECONDS)
    rows = conn.execute(
        "SELECT id, last_seen_at, status FROM agents WHERE status != 'offline' AND last_seen_at IS NOT NULL"
    ).fetchall()
    for row in rows:
        try:
            seen = dt.datetime.fromisoformat(row["last_seen_at"])
        except ValueError:
            continue
        if seen < cutoff:
            conn.execute(
                "UPDATE agents SET status='offline', updated_at=? WHERE id=?",
                (now_iso(), row["id"]),
            )
            conn.execute(
                """UPDATE agent_connections SET health_state='offline', connector_status='stopped',
                     consecutive_failures=consecutive_failures+1, updated_at=? WHERE agent_id=?""",
                (now_iso(), row["id"]),
            )
            emit_event(conn, "agent.offline", {"agent_id": row["id"]})


def ensure_agent_session(conn, task_id, agent_id):
    if not task_id or not agent_id or str(agent_id).lower() == "user":
        return None
    row = conn.execute(
        "SELECT * FROM agent_sessions WHERE task_id=? AND agent_id=?",
        (task_id, agent_id),
    ).fetchone()
    if row:
        return row["id"]

    task = conn.execute("SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()
    title = task["title"] if task else f"Task #{task_id}"
    session_id = f"{agent_id}-task-{task_id}"
    created_at = now_iso()
    conn.execute(
        """
        INSERT OR IGNORE INTO agent_sessions(id, task_id, agent_id, title, status, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?)
        """,
        (session_id, task_id, agent_id, title, "open", created_at, created_at),
    )
    emit_event(
        conn,
        "agent_session.created",
        {"conversation_id": session_id, "task_id": task_id, "agent_id": agent_id, "title": title},
        task_id=task_id,
    )
    return session_id


def create_message(conn, payload):
    message_id = payload.get("message_id") or payload.get("id") or new_id("msg")
    task_id = payload.get("task_id") or payload.get("taskId")
    from_agent = payload.get("from") or payload.get("from_agent") or payload.get("sender") or "user"
    to_agent = payload.get("to") or payload.get("to_agent")
    msg_type = payload.get("type") or "chat.message"
    content = payload.get("content") or payload.get("text") or ""
    client_message_id = payload.get("client_message_id") or payload.get("idempotency_key")
    conversation_id = payload.get("conversation_id") or payload.get("conversationId")
    reply_to = payload.get("reply_to")
    interaction_id = payload.get("interaction_id") or payload.get("interactionId")
    requested_turn_index = payload.get("agent_turn_index") or payload.get("agentTurnIndex")
    created_at = payload.get("created_at") or now_iso()

    parent = None
    if reply_to:
        parent = conn.execute(
            "SELECT interaction_id, agent_turn_index FROM messages WHERE id=?",
            (reply_to,),
        ).fetchone()
    if not interaction_id:
        interaction_id = parent["interaction_id"] if parent and parent["interaction_id"] else new_id("interaction")
    if requested_turn_index is None:
        parent_turn = int(parent["agent_turn_index"] or 0) if parent else 0
        agent_turn_index = parent_turn + (0 if str(from_agent).lower() == "user" else 1)
    else:
        agent_turn_index = max(0, int(requested_turn_index))

    if isinstance(to_agent, list):
        created = []
        for target in to_agent:
            clone = dict(payload)
            clone["to"] = target
            if client_message_id:
                clone["client_message_id"] = f"{client_message_id}:{target}"
            clone["interaction_id"] = interaction_id
            clone["agent_turn_index"] = agent_turn_index
            clone.pop("message_id", None)
            clone.pop("id", None)
            created.append(create_message(conn, clone))
        return created

    if not to_agent:
        raise ValueError("missing target agent: to")
    if not content:
        raise ValueError("missing content")

    if client_message_id:
        existing = conn.execute(
            "SELECT * FROM messages WHERE from_agent=? AND client_message_id=?",
            (from_agent, str(client_message_id)),
        ).fetchone()
        if existing:
            return {
                "message_id": existing["id"],
                "task_id": existing["task_id"],
                "from": existing["from_agent"],
                "to": existing["to_agent"],
                "type": existing["type"],
                "content": existing["content"],
                "conversation_id": existing["conversation_id"],
                "reply_to": existing["reply_to"],
                "interaction_id": existing["interaction_id"],
                "agent_turn_index": existing["agent_turn_index"],
                "client_message_id": existing["client_message_id"],
                "duplicate": True,
            }

    if not conversation_id:
        conversation_id = ensure_agent_session(conn, task_id, to_agent)

    is_user_target = str(to_agent).lower() == "user"
    can_deliver = not is_user_target
    quota_reason = social_quota_reason(
        conn, task_id, from_agent, to_agent, interaction_id, agent_turn_index
    ) if not is_user_target else None
    if can_deliver:
        recipient = conn.execute(
            "SELECT enabled, approval_status FROM agents WHERE id=?",
            (to_agent,),
        ).fetchone()
        can_deliver = bool(
            recipient
            and int(recipient["enabled"] or 0) == 1
            and recipient["approval_status"] == "approved"
            and not quota_reason
        )
    message_status = "acked" if is_user_target else ("pending" if can_deliver else "blocked")
    conn.execute(
        """
        INSERT OR IGNORE INTO messages(
          id, task_id, from_agent, to_agent, type, content, client_message_id,
          conversation_id, reply_to, interaction_id, agent_turn_index, status, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            task_id,
            from_agent,
            to_agent,
            msg_type,
            content,
            str(client_message_id) if client_message_id else None,
            conversation_id,
            reply_to,
            interaction_id,
            agent_turn_index,
            message_status,
            created_at,
        ),
    )
    if can_deliver:
        conn.execute(
            """
            INSERT OR IGNORE INTO deliveries(
              message_id, agent_id, status, attempt, lease_until, next_attempt_at, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (message_id, to_agent, "pending", 0, None, created_at, created_at, created_at),
        )
        notify_agent_waiters(to_agent)
    if quota_reason:
        record_social_quota_decision(conn, message_id, task_id, from_agent, quota_reason)
    event_payload = {
        "message_id": message_id,
        "task_id": task_id,
        "from": from_agent,
        "to": to_agent,
        "type": msg_type,
        "content": content,
        "client_message_id": client_message_id,
        "conversation_id": conversation_id,
        "reply_to": reply_to,
        "interaction_id": interaction_id,
        "agent_turn_index": agent_turn_index,
        "quota_blocked": bool(quota_reason),
        "quota_reason": quota_reason,
        "status": message_status,
        "created_at": created_at,
    }
    seq = emit_event(conn, "message.created", event_payload, task_id=task_id)
    event_payload["seq"] = seq
    if task_id:
        refresh_room_context_document(conn, task_id)
    return event_payload


def create_group_message(conn, payload, targets):
    """Persist one visible room message and fan it out through delivery rows."""
    task_id = payload.get("task_id") or payload.get("taskId")
    from_agent = payload.get("from") or payload.get("from_agent") or payload.get("sender") or "user"
    msg_type = payload.get("type") or "chat.message"
    content = payload.get("content") or payload.get("text") or ""
    client_message_id = payload.get("client_message_id") or payload.get("idempotency_key")
    created_at = payload.get("created_at") or now_iso()
    unique_targets = list(dict.fromkeys(str(target) for target in targets if target))
    if not unique_targets:
        raise ValueError("missing target agents")
    if not content:
        raise ValueError("missing content")

    if client_message_id:
        existing = conn.execute(
            "SELECT * FROM messages WHERE from_agent=? AND client_message_id=?",
            (from_agent, str(client_message_id)),
        ).fetchone()
        if existing:
            existing_targets = [
                row["agent_id"]
                for row in conn.execute(
                    "SELECT agent_id FROM deliveries WHERE message_id=? ORDER BY agent_id",
                    (existing["id"],),
                ).fetchall()
            ]
            return {
                "message_id": existing["id"],
                "task_id": existing["task_id"],
                "from": existing["from_agent"],
                "to": existing_targets,
                "type": existing["type"],
                "content": existing["content"],
                "conversation_id": existing["conversation_id"],
                "reply_to": existing["reply_to"],
                "interaction_id": existing["interaction_id"],
                "agent_turn_index": existing["agent_turn_index"],
                "client_message_id": existing["client_message_id"],
                "duplicate": True,
            }

    message_id = payload.get("message_id") or payload.get("id") or new_id("msg")
    interaction_id = payload.get("interaction_id") or payload.get("interactionId") or new_id("interaction")
    agent_turn_index = max(0, int(payload.get("agent_turn_index") or 0))
    conversation_id = (
        payload.get("conversation_id")
        or payload.get("conversationId")
        or (f"task-{task_id}" if task_id else None)
    )
    deliverable_targets = []
    blocked_targets = []
    quota_reasons = {}
    for target in unique_targets:
        quota_reason = social_quota_reason(
            conn, task_id, from_agent, target, interaction_id, agent_turn_index
        )
        recipient = conn.execute(
            "SELECT enabled, approval_status FROM agents WHERE id=?",
            (target,),
        ).fetchone()
        if (
            recipient
            and int(recipient["enabled"] or 0) == 1
            and recipient["approval_status"] == "approved"
            and not quota_reason
        ):
            deliverable_targets.append(target)
        else:
            blocked_targets.append(target)
            if quota_reason:
                quota_reasons[target] = quota_reason

    message_status = "pending" if deliverable_targets else "blocked"
    conn.execute(
        """
        INSERT INTO messages(
          id, task_id, from_agent, to_agent, type, content, client_message_id,
          conversation_id, reply_to, interaction_id, agent_turn_index, status, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            task_id,
            from_agent,
            "@group",
            msg_type,
            content,
            str(client_message_id) if client_message_id else None,
            conversation_id,
            payload.get("reply_to"),
            interaction_id,
            agent_turn_index,
            message_status,
            created_at,
        ),
    )
    for target in deliverable_targets:
        conn.execute(
            """
            INSERT INTO deliveries(
              message_id, agent_id, status, attempt, lease_until, next_attempt_at, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (message_id, target, "pending", 0, None, created_at, created_at, created_at),
        )
        notify_agent_waiters(target)
    if quota_reasons:
        first_reason = next(iter(quota_reasons.values()))
        record_social_quota_decision(conn, message_id, task_id, from_agent, first_reason)
    event_payload = {
        "message_id": message_id,
        "task_id": task_id,
        "from": from_agent,
        "to": unique_targets,
        "type": msg_type,
        "content": content,
        "client_message_id": client_message_id,
        "conversation_id": conversation_id,
        "reply_to": payload.get("reply_to"),
        "interaction_id": interaction_id,
        "agent_turn_index": agent_turn_index,
        "quota_blocked": bool(quota_reasons),
        "quota_reason": next(iter(quota_reasons.values()), None),
        "blocked_targets": blocked_targets,
        "status": message_status,
        "created_at": created_at,
    }
    seq = emit_event(conn, "message.created", event_payload, task_id=task_id)
    event_payload["seq"] = seq
    if task_id:
        refresh_room_context_document(conn, task_id)
    return event_payload


def decision_needed(content):
    return bool(re.search(r"@(?:user|我|用户)(?:\s|$|[，。！？,.!?])", content or "", re.I))


def track_decision_from_message(conn, message):
    if isinstance(message, list):
        for item in message:
            track_decision_from_message(conn, item)
        return
    if not message:
        return
    sender = message.get("from") or message.get("from_agent")
    msg_type = message.get("type") or ""
    content = message.get("content") or ""
    if not sender or str(sender).lower() == "user":
        return
    if msg_type in ("task.progress", "agent_session.created", "agent.notice"):
        return
    if not decision_needed(content):
        return
    created_at = now_iso()
    conn.execute(
        """
        INSERT OR IGNORE INTO decisions(message_id, task_id, from_agent, content, status, created_at)
        VALUES(?,?,?,?,?,?)
        """,
        (message.get("message_id"), message.get("task_id"), sender, content, "open", created_at),
    )
    emit_event(
        conn,
        "decision.created",
        {"message_id": message.get("message_id"), "task_id": message.get("task_id"), "from_agent": sender},
        task_id=message.get("task_id"),
    )


def normalize_targets(value):
    if value is None:
        return []
    if isinstance(value, str):
        if value.lstrip().startswith("["):
            try:
                return normalize_targets(json.loads(value))
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        return [value] if value else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    return []


def normalize_choice(value, allowed, default):
    value = str(value or "").strip().lower()
    return value if value in allowed else default


def clamp_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def registered_agent_ids(conn, include_offline=True):
    if include_offline:
        rows = conn.execute(
            "SELECT id FROM agents WHERE approval_status='approved' AND enabled=1 ORDER BY id"
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id FROM agents
            WHERE status='online' AND approval_status='approved' AND enabled=1
            ORDER BY id
            """
        ).fetchall()
    return [row["id"] for row in rows if row["id"] != "user"]


def task_participants(conn, task_id):
    row = conn.execute("SELECT role, participants FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return []
    if row["participants"]:
        try:
            participants = normalize_targets(json.loads(row["participants"]))
            if participants:
                return participants
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    fallback = normalize_targets(role_target(row["role"]))
    return fallback or registered_agent_ids(conn)


def recent_group_context(conn, task_id, limit=14):
    if not task_id:
        return []
    rows = conn.execute(
        """
        SELECT id AS message_id, from_agent, to_agent, type, content, created_at
        FROM messages
        WHERE task_id=?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (task_id, limit),
    ).fetchall()
    items = []
    for row in reversed(rows):
        item = row_to_dict(row)
        content = item.get("content") or ""
        if len(content) > 1600:
            item["content"] = content[:1600] + "\n...[已截断]"
        items.append(item)
    return items


def collaboration_instruction(conn, task_id, agent_id):
    task = conn.execute(
        """
        SELECT title, role, status, priority, auto_mode, agent_policy, proactive_enabled, message_limit
        FROM tasks
        WHERE id=?
        """,
        (task_id,),
    ).fetchone()
    participants = task_participants(conn, task_id)
    title = task["title"] if task else f"#{task_id}"
    auto_mode = task["auto_mode"] if task else "balanced"
    agent_policy = task["agent_policy"] if task else "team"
    proactive_enabled = int(task["proactive_enabled"] if task else 1)
    message_limit = int(task["message_limit"] if task else 40)
    social_policy = effective_social_policy(conn, task_id)
    if auto_mode == "manual":
        mode_rule = "当前群聊是手动模式：只在被用户或其他 agent 明确 @ 时回复，不主动认领或扩展。"
    elif auto_mode == "autonomous":
        mode_rule = "当前群聊是自动推进模式：可以主动认领、拆分、交叉验证和推动下一步，但仍要避免无意义循环。"
    else:
        mode_rule = "当前群聊是均衡模式：可主动认领明显适合自己的部分；不确定时先交叉验证，关键选择再 @user。"
    if agent_policy == "quiet":
        policy_rule = "当前群聊禁止 agent 之间互相接力；不要 @其他 agent，除非用户明确要求。"
    elif agent_policy == "mentions":
        policy_rule = "当前群聊只允许明确点名接力：只有看到 @agent_id 时才继续接力，旁听消息不需要回应。"
    else:
        policy_rule = "当前群聊允许项目组接力：可以 @其他 agent 询问、交叉验证或让对方补充。"
    if not proactive_enabled:
        proactive_rule = "当前群聊关闭主动发言：你只处理明确发给你的消息，不因为旁听内容主动插话。"
    else:
        proactive_rule = "当前群聊允许有限主动发言：有明确补充、异议、认领或风险时可以主动发言。"
    return {
        "mode": "autonomous_ai_project_group",
        "task_title": title,
        "task_role": task["role"] if task else "general",
        "auto_mode": auto_mode,
        "agent_policy": agent_policy,
        "proactive_enabled": proactive_enabled,
        "message_limit": message_limit,
        "participants": participants,
        "recipient": agent_id,
        "rules": [
            mode_rule,
            policy_rule,
            proactive_rule,
            f"本群聊 agent 之间接力/旁听消息上限约为 {message_limit} 条，接近上限时请收敛为结论或 @user 决策。",
            f"Agent 间默认每日最多 {social_policy['daily_message_limit']} 条、单次连续讨论最多 {social_policy['turn_limit']} 回合；达到限制后必须等待用户决定。",
            "收到新任务后，先判断自己最擅长的部分；如果适合自己做，请在群里明确写「我认领：...」。",
            "不要等待用户逐步分配；能决断的方案、拆分、下一步由 agent 自行推进。",
            "遇到不确定点，优先 @其他 agent 询问、交叉验证或让对方接力。",
            "只有在缺少关键业务选择、权限、外部事实或风险需要人类拍板时，才 @user 提问。",
            "回复要面向群聊，说明结论、依据、风险和下一步；需要接力时写明确的 @agent_id。",
            "看到其他 agent 的旁听消息时，不需要每条都回复；只有有补充、异议、认领或被点名时再发言。",
        ],
    }


def room_context_message_rows(conn, task_id, before_message_id=None, limit=ROOM_CONTEXT_MESSAGE_LIMIT):
    cutoff = None
    if before_message_id:
        row = conn.execute(
            "SELECT rowid FROM messages WHERE id=? AND task_id=?",
            (before_message_id, task_id),
        ).fetchone()
        if row:
            cutoff = int(row["rowid"])
    cutoff_sql = " AND rowid < ?" if cutoff is not None else ""
    params = [task_id]
    if cutoff is not None:
        params.append(cutoff)
    params.append(max(limit * 4, limit))
    rows = conn.execute(
        f"""
        SELECT rowid AS message_rowid, id AS message_id, from_agent, to_agent, type,
               content, interaction_id, created_at
        FROM messages
        WHERE task_id=?
          AND type NOT IN ('agent.verify', 'task.progress', 'agent_session.created', 'agent.notice')
          {cutoff_sql}
        ORDER BY rowid DESC
        LIMIT ?
        """,  # nosec B608 - cutoff_sql is a fixed server-side fragment.
        params,
    ).fetchall()
    logical_rows = []
    seen = set()
    for row in reversed(rows):
        item = row_to_dict(row)
        interaction_id = item.get("interaction_id")
        key = (
            interaction_id or item["message_id"],
            item.get("from_agent"),
            item.get("type"),
            item.get("content"),
        )
        if key in seen:
            continue
        seen.add(key)
        logical_rows.append(item)
    return logical_rows[-limit:]


def room_context_logical_key(item):
    return (
        item.get("interaction_id") or item.get("message_id") or item.get("id"),
        item.get("from_agent") or item.get("from"),
        item.get("type"),
        item.get("content"),
    )


def build_agent_room_context_delta(conn, task_id, agent_id, current_message, current_rowid):
    current_rowid = int(current_rowid or 0)
    cursor = conn.execute(
        "SELECT * FROM agent_room_context_cursors WHERE task_id=? AND agent_id=?",
        (task_id, agent_id),
    ).fetchone()
    base = {
        "task_id": task_id,
        "agent_id": agent_id,
        "from_message_id": cursor["last_message_id"] if cursor else None,
        "through_message_id": current_message.get("message_id"),
        "through_rowid": current_rowid,
        "messages": [],
        "message_count": 0,
        "content": "",
        "content_sha256": hashlib.sha256(b"").hexdigest(),
    }
    if not cursor or current_rowid <= 0:
        return {**base, "sync_mode": "full", "requires_snapshot": True, "reason": "cursor_missing"}

    cursor_rowid = max(0, int(cursor["last_message_rowid"] or 0))
    if cursor_rowid > current_rowid:
        return {**base, "sync_mode": "full", "requires_snapshot": True, "reason": "cursor_ahead"}

    rows = conn.execute(
        """
        SELECT rowid AS message_rowid, id AS message_id, from_agent, to_agent, type,
               content, reply_to, interaction_id, created_at
        FROM messages
        WHERE task_id=? AND rowid>? AND rowid<? AND from_agent<>?
          AND type NOT IN ('agent.verify', 'task.progress', 'agent_session.created', 'agent.notice')
        ORDER BY rowid ASC
        LIMIT ?
        """,
        (task_id, cursor_rowid, current_rowid, agent_id, ROOM_CONTEXT_DELTA_MESSAGE_LIMIT + 1),
    ).fetchall()
    if len(rows) > ROOM_CONTEXT_DELTA_MESSAGE_LIMIT:
        return {**base, "sync_mode": "full", "requires_snapshot": True, "reason": "delta_too_large"}

    current_key = room_context_logical_key(current_message)
    represented_message_id = (
        current_message.get("reply_to")
        if current_message.get("type") in ("agent.notice", "agent.relay")
        else None
    )
    seen = set()
    messages = []
    for row in rows:
        item = row_to_dict(row)
        if represented_message_id and item["message_id"] == represented_message_id:
            continue
        key = room_context_logical_key(item)
        if key == current_key or key in seen:
            continue
        seen.add(key)
        messages.append(
            {
                "message_id": item["message_id"],
                "from": item["from_agent"],
                "to": item["to_agent"],
                "type": item["type"],
                "content": str(item.get("content") or "")[:1600],
                "created_at": item["created_at"],
            }
        )

    activity = []
    for item in messages:
        content = item["content"].replace("\n", "\n  ")
        activity.append(
            f"- {item['created_at']} | @{item['from']} -> @{item['to']} [{item['type']}]\n  {content}"
        )
    content = "\n".join(activity)
    if len(content) > ROOM_CONTEXT_DELTA_CHAR_LIMIT:
        return {**base, "sync_mode": "full", "requires_snapshot": True, "reason": "delta_too_large"}
    return {
        **base,
        "sync_mode": "delta",
        "requires_snapshot": False,
        "reason": "resume",
        "messages": messages,
        "message_count": len(messages),
        "content": content,
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }


def build_room_context_snapshot(conn, task_id, before_message_id=None):
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not task:
        return None
    task_data = row_to_dict(task)
    instruction = collaboration_instruction(conn, task_id, "group")
    memories = approved_memories(conn, task_id)
    decisions = [
        row_to_dict(row)
        for row in conn.execute(
            """SELECT id, from_agent, content, created_at FROM decisions
               WHERE task_id=? AND status='open' ORDER BY id DESC LIMIT 10""",
            (task_id,),
        ).fetchall()
    ]
    messages = room_context_message_rows(conn, task_id, before_message_id=before_message_id)
    if before_message_id:
        boundary = conn.execute(
            """
            SELECT id AS message_id, from_agent, type, content, interaction_id
            FROM messages WHERE id=? AND task_id=?
            """,
            (before_message_id, task_id),
        ).fetchone()
        if boundary:
            boundary_key = room_context_logical_key(row_to_dict(boundary))
            messages = [item for item in messages if room_context_logical_key(item) != boundary_key]
    policy_payload = {
        "title": task_data.get("title"),
        "text": task_data.get("text"),
        "role": task_data.get("role"),
        "status": task_data.get("status"),
        "priority": task_data.get("priority"),
        "participants": instruction.get("participants"),
        "rules": instruction.get("rules"),
        "memories": [(item.get("id"), item.get("content")) for item in memories],
        "decisions": [(item.get("id"), item.get("content")) for item in decisions],
    }
    policy_hash = hashlib.sha256(
        json.dumps(policy_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    participants = instruction.get("participants") or []
    prefix_lines = [
        "# t聊群聊上下文",
        "",
        "> 该文档由 t聊自动维护。Agent 不应直接覆盖原文；回复成功后 Hub 会自动写入最新对话。",
        "",
        "## 群聊",
        f"- ID: {task_id}",
        f"- 名称: {task_data.get('title') or '未命名群聊'}",
        f"- 状态: {task_data.get('status') or 'pending'}",
        f"- 成员: {', '.join(participants) if participants else '暂无'}",
        "",
        "## 目标",
        str(task_data.get("text") or "尚未填写群目标。")[:3000],
        "",
        "## 协作规则",
    ]
    prefix_lines.extend(f"{index}. {rule}" for index, rule in enumerate(instruction.get("rules") or [], 1))
    prefix_lines.extend(["", "## 用户已批准记忆"])
    if memories:
        prefix_lines.extend(f"- {str(item.get('content') or '')[:1000]}" for item in memories)
    else:
        prefix_lines.append("- 暂无")
    prefix_lines.extend(["", "## 待用户决策"])
    if decisions:
        prefix_lines.extend(
            f"- [{item.get('id')}] @{item.get('from_agent')}: {str(item.get('content') or '')[:700]}"
            for item in reversed(decisions)
        )
    else:
        prefix_lines.append("- 暂无")
    prefix_lines.extend(["", "## 最近对话"])
    prefix = "\n".join(prefix_lines).strip()

    activity = []
    for item in messages:
        content = str(item.get("content") or "")[:800].replace("\n", "\n  ")
        activity.append(
            f"- {item.get('created_at')} | @{item.get('from_agent')} -> @{item.get('to_agent')} "
            f"[{item.get('type')}]\n  {content}"
        )
    if not activity:
        activity.append("- 暂无")
    while len(prefix) + 2 + len("\n".join(activity)) > ROOM_CONTEXT_CHAR_LIMIT and len(activity) > 1:
        activity.pop(0)
    content = f"{prefix}\n{chr(10).join(activity)}\n"
    if len(content) > ROOM_CONTEXT_CHAR_LIMIT:
        content = content[: ROOM_CONTEXT_CHAR_LIMIT - 18].rstrip() + "\n...[内容已截断]\n"
    return {
        "task_id": task_id,
        "policy_hash": policy_hash,
        "content": content,
        "last_message_id": messages[-1]["message_id"] if messages else None,
        "message_count": len(messages),
        "generated_at": now_iso(),
    }


def refresh_room_context_document(conn, task_id):
    if not task_id:
        return None
    snapshot = build_room_context_snapshot(conn, task_id)
    if not snapshot:
        return None
    existing = conn.execute(
        "SELECT * FROM room_context_documents WHERE task_id=?",
        (task_id,),
    ).fetchone()
    if existing and (
        existing["policy_hash"] == snapshot["policy_hash"]
        and existing["content"] == snapshot["content"]
        and existing["last_message_id"] == snapshot["last_message_id"]
    ):
        return row_to_dict(existing)
    now = now_iso()
    revision = int(existing["revision"] or 0) + 1 if existing else 1
    conn.execute(
        """INSERT INTO room_context_documents(
             task_id, revision, policy_hash, content, last_message_id, message_count, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(task_id) DO UPDATE SET
             revision=excluded.revision, policy_hash=excluded.policy_hash, content=excluded.content,
             last_message_id=excluded.last_message_id, message_count=excluded.message_count,
             updated_at=excluded.updated_at""",
        (
            task_id,
            revision,
            snapshot["policy_hash"],
            snapshot["content"],
            snapshot["last_message_id"],
            snapshot["message_count"],
            now,
            now,
        ),
    )
    return row_to_dict(
        conn.execute("SELECT * FROM room_context_documents WHERE task_id=?", (task_id,)).fetchone()
    )


def task_ai_policy(conn, task_id):
    row = conn.execute(
        "SELECT auto_mode, agent_policy, proactive_enabled, message_limit FROM tasks WHERE id=?",
        (task_id,),
    ).fetchone()
    if not row:
        return {"auto_mode": "balanced", "agent_policy": "team", "proactive_enabled": 1, "message_limit": 40}
    return {
        "auto_mode": row["auto_mode"] or "balanced",
        "agent_policy": row["agent_policy"] or "team",
        "proactive_enabled": int(row["proactive_enabled"] if row["proactive_enabled"] is not None else 1),
        "message_limit": int(row["message_limit"] or 40),
    }


def ai_chatter_count(conn, task_id):
    row = conn.execute(
        """
        SELECT COUNT(*) AS count
        FROM messages
        WHERE task_id=?
          AND from_agent != 'user'
          AND type IN ('agent.relay', 'agent.notice', 'task.result', 'chat.message')
        """,
        (task_id,),
    ).fetchone()
    return int(row["count"] if row else 0)


def can_emit_ai_chatter(conn, task_id):
    policy = task_ai_policy(conn, task_id)
    return ai_chatter_count(conn, task_id) < policy["message_limit"]


def route_targets(content, agents=None, participants=None, exclude=None):
    text = content or ""
    targets = []
    if re.search(r"@(?:all|全部)", text, re.I):
        targets.extend(participants or agents or [])
    known = agents or []
    aliases = {"clawx": "openclaw", "open claw": "openclaw"}
    for alias, target in aliases.items():
        if re.search(rf"@{re.escape(alias)}(?:\s|$)", text, re.I):
            targets.append(target)
    for agent_id in known:
        if re.search(rf"@{re.escape(agent_id)}(?:\s|$)", text, re.I):
            targets.append(agent_id)
    excluded = set(normalize_targets(exclude))
    return sorted(target for target in set(targets) if target not in excluded)


def agent_relay_targets(conn, task_id, content, sender):
    if not task_id or not sender or str(sender).lower() == "user":
        return []
    policy = task_ai_policy(conn, task_id)
    if policy["agent_policy"] == "quiet" or not can_emit_ai_chatter(conn, task_id):
        return []
    participants = task_participants(conn, task_id)
    agents = registered_agent_ids(conn)
    return route_targets(content, agents=agents, participants=participants, exclude=[sender])


def agent_notice_targets(conn, task_id, sender, msg_type, to_agent, explicit_targets=None):
    if not task_id or not sender or str(sender).lower() == "user":
        return []
    policy = task_ai_policy(conn, task_id)
    if policy["agent_policy"] != "team" or not policy["proactive_enabled"] or not can_emit_ai_chatter(conn, task_id):
        return []
    if str(to_agent).lower() != "user":
        return []
    if msg_type in ("agent.relay", "agent.notice", "agent_session.created", "task.progress"):
        return []
    participants = task_participants(conn, task_id)
    excluded = {sender, *(explicit_targets or [])}
    return [agent_id for agent_id in participants if agent_id not in excluded]


def role_target(role):
    role = (role or "").lower()
    if role in ("backend", "server", "api"):
        return "openclaw"
    if role in ("frontend", "ui", "web"):
        return "hermes"
    if role in ("fullstack", "full-stack", "all"):
        return ["openclaw", "hermes"]
    if role in ("general", "chat", "group", ""):
        return ["openclaw", "hermes"]
    return None


def _relay_room_id(value):
    text = str(value or "").strip()
    if not text.isdigit() or int(text) < 1:
        raise ValueError("room does not exist")
    return int(text)


def create_chat_room_business(
    conn,
    *,
    title,
    agent_ids,
    text="",
    role="general",
    priority="normal",
    auto_mode="balanced",
    agent_policy="team",
    proactive_enabled=1,
    message_limit=40,
    room_type="group",
    social_daily_limit=None,
    social_turn_limit=None,
    validate_participants=False,
):
    """Create one room inside the caller's transaction."""

    title = str(title or "").strip()
    if not title:
        raise ValueError("room title is required")
    participants = normalize_targets(agent_ids)
    if participants and validate_participants:
        approved = set(registered_agent_ids(conn))
        unknown = [agent_id for agent_id in participants if agent_id not in approved]
        if unknown:
            raise ValueError("room contains an unavailable agent")
    created_at = now_iso()
    cursor = conn.execute(
        """
        INSERT INTO tasks(
          title, text, role, status, priority, participants, auto_mode, agent_policy,
          proactive_enabled, message_limit, room_type, social_daily_limit, social_turn_limit,
          created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            title,
            str(text or ""),
            role,
            "pending",
            priority,
            json.dumps(participants, ensure_ascii=False),
            auto_mode,
            agent_policy,
            proactive_enabled,
            message_limit,
            room_type,
            social_daily_limit,
            social_turn_limit,
            created_at,
            created_at,
        ),
    )
    task_id = cursor.lastrowid
    seq = emit_event(
        conn,
        "task.created",
        {"task_id": task_id, "title": title, "role": role, "participants": participants},
        task_id=task_id,
    )
    message = None
    if participants and str(text).strip():
        message = create_group_message(
            conn,
            {
                "task_id": task_id,
                "from": "user",
                "type": "task.request",
                "content": f"{title}\n\n{text}".strip(),
            },
            participants,
        )
    return {"room_id": str(task_id), "task_id": task_id, "seq": seq, "message": message}


def send_chat_message_business(conn, *, room_id, content, client_message_id, sender="user"):
    """Route and persist one chat intent inside the caller's transaction."""

    task_id = _relay_room_id(room_id)
    task = conn.execute(
        "SELECT id, archived_at FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if task is None:
        raise ValueError("room does not exist")
    if task["archived_at"]:
        raise ValueError("room is archived")
    participants = task_participants(conn, task_id)
    agents = registered_agent_ids(conn)
    targets = route_targets(content, agents=agents, participants=participants) or participants
    if not targets:
        raise ValueError("room has no available agents")
    created = create_group_message(
        conn,
        {
            "task_id": task_id,
            "from": sender,
            "type": "chat.message",
            "content": str(content),
            "client_message_id": (
                str(client_message_id) if client_message_id not in (None, "") else None
            ),
        },
        targets,
    )
    return {"room_id": str(task_id), "task_id": task_id, "message": created}


def set_room_archived_business(conn, *, room_id, archived):
    task_id = _relay_room_id(room_id)
    existing = conn.execute("SELECT id, archived_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    if existing is None:
        raise ValueError("room does not exist")
    now = now_iso()
    archived_at = now if archived else None
    conn.execute(
        "UPDATE tasks SET archived_at=?, updated_at=? WHERE id=?",
        (archived_at, now, task_id),
    )
    seq = emit_event(
        conn,
        "task.archived" if archived else "task.restored",
        {"task_id": task_id},
        task_id=task_id,
    )
    return {"room_id": str(task_id), "task_id": task_id, "archived_at": archived_at, "seq": seq}


def set_agent_enabled_business(conn, *, agent_id, enabled, require_existing=False):
    agent_id = str(agent_id or "").strip()
    existing = conn.execute(
        "SELECT approval_status FROM agents WHERE id=?", (agent_id,)
    ).fetchone()
    if require_existing and existing is None:
        raise ValueError("agent does not exist")
    if enabled and existing and existing["approval_status"] != "approved":
        raise ValueError("agent is not approved")
    now = now_iso()
    paused_at = None if enabled else now
    conn.execute(
        """
        INSERT INTO agents(id, name, role, status, enabled, paused_at, created_at, updated_at)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
          enabled=excluded.enabled,
          paused_at=excluded.paused_at,
          updated_at=excluded.updated_at
        """,
        (agent_id, agent_id, "agent", "offline", 1 if enabled else 0, paused_at, now, now),
    )
    seq = emit_event(
        conn,
        "agent.resumed" if enabled else "agent.paused",
        {"agent_id": agent_id, "enabled": bool(enabled)},
    )
    return {"agent_id": agent_id, "enabled": bool(enabled), "seq": seq}


def apply_relay_command(conn, envelope_id, command):
    """Apply one verified/decrypted command exactly once in this transaction."""

    command = validate_mobile_command(command)
    inbox = conn.execute(
        "SELECT relay_seq, workspace_id, sender_device_id FROM relay_inbox WHERE envelope_id=?",
        (envelope_id,),
    ).fetchone()
    if inbox is None:
        raise ValueError("Relay command envelope is missing")
    command_type = command["type"]
    created_at = now_iso()
    if not claim_relay_command(conn, envelope_id, command_type, created_at):
        return {"duplicate": True, **(relay_command_result(conn, envelope_id) or {})}

    payload = command["payload"]
    conn.execute("SAVEPOINT relay_command_business")
    try:
        if command_type == "room.create":
            result = create_chat_room_business(
                conn,
                title=payload["title"],
                agent_ids=payload["agent_ids"],
                validate_participants=True,
            )
        elif command_type == "message.send":
            result = send_chat_message_business(
                conn,
                room_id=payload["room_id"],
                content=payload["content"],
                client_message_id=payload["client_message_id"],
            )
        elif command_type in {"room.archive", "room.restore"}:
            result = set_room_archived_business(
                conn,
                room_id=payload["room_id"],
                archived=command_type == "room.archive",
            )
        else:
            result = set_agent_enabled_business(
                conn,
                agent_id=payload["agent_id"],
                enabled=command_type == "agent.resume",
                require_existing=True,
            )
    except Exception as exc:
        conn.execute("ROLLBACK TO SAVEPOINT relay_command_business")
        conn.execute("RELEASE SAVEPOINT relay_command_business")
        failure = {
            "operation_id": command["operation_id"],
            "error": {
                "code": "invalid_request" if isinstance(exc, ValueError) else "command_failed",
                "message": str(exc)[:200] if isinstance(exc, ValueError) else "Command could not be completed",
            },
        }
        complete_relay_command(
            conn,
            envelope_id,
            int(inbox["relay_seq"]),
            inbox["workspace_id"],
            False,
            failure,
            now_iso(),
        )
        result_event = {
            "version": 1,
            "operation_id": "command.result."
            + hashlib.sha256(command["operation_id"].encode("utf-8")).hexdigest()[:32],
            "type": "command.result",
            "sent_at": now_iso(),
            "payload": {
                "command_operation_id": command["operation_id"],
                "status": "failed",
                "error": failure["error"],
            },
        }
        queue_relay_payload_for_devices(
            conn,
            operation_id=result_event["operation_id"],
            payload=result_event,
            recipients=[inbox["sender_device_id"]],
        )
        return {"duplicate": False, "status": "failed", "result": failure}
    else:
        conn.execute("RELEASE SAVEPOINT relay_command_business")

    success = {"operation_id": command["operation_id"], **result}
    complete_relay_command(
        conn,
        envelope_id,
        int(inbox["relay_seq"]),
        inbox["workspace_id"],
        True,
        success,
        now_iso(),
    )
    result_event = {
        "version": 1,
        "operation_id": "command.result."
        + hashlib.sha256(command["operation_id"].encode("utf-8")).hexdigest()[:32],
        "type": "command.result",
        "sent_at": now_iso(),
        "payload": {
            "command_operation_id": command["operation_id"],
            "status": "succeeded",
            "result": success,
        },
    }
    queue_relay_payload_for_devices(
        conn,
        operation_id=result_event["operation_id"],
        payload=result_event,
        recipients=[inbox["sender_device_id"]],
    )
    return {"duplicate": False, "status": "succeeded", "result": success}


class HubHandler(BaseHTTPRequestHandler):
    server_version = "AgentHub/2.1"
    sys_version = ""

    def setup(self):
        super().setup()
        try:
            self.connection.settimeout(SECURITY_CONFIG.socket_timeout_seconds)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        request_id = getattr(self, "request_id", "-")
        entry = {
            "timestamp": now_iso(),
            "level": "info",
            "event": "http.access",
            "request_id": request_id,
            "source_ip_hash": source_ip_fingerprint(self.client_address[0]),
            "message": redact_sensitive_text(fmt % args)[:1200],
        }
        sys.stderr.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")

    def common_response_headers(self):
        values = []
        origin = getattr(self, "validated_origin", None)
        if origin:
            values.extend(
                [
                    ("Access-Control-Allow-Origin", origin),
                    ("Vary", "Origin"),
                ]
            )
        values.extend(
            [
                ("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS"),
                (
                    "Access-Control-Allow-Headers",
                    "Content-Type, Authorization, X-CSRF-Token, Idempotency-Key, X-Request-ID, X-AgentHub-Key-Id, "
                    "X-AgentHub-Timestamp, X-AgentHub-Nonce, "
                    "X-AgentHub-Content-SHA256, X-AgentHub-Signature",
                ),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                ("X-Frame-Options", "DENY"),
                ("Referrer-Policy", "no-referrer"),
                ("Cross-Origin-Resource-Policy", "same-origin"),
                ("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"),
                (
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
                    "connect-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'",
                ),
            ]
        )
        if getattr(self, "request_id", None):
            values.append(("X-Request-ID", self.request_id))
        return values

    def end_headers(self):
        for key, value in self.common_response_headers():
            self.send_header(key, value)
        super().end_headers()

    def do_OPTIONS(self):
        self.dispatch("OPTIONS")

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        parsed = urlparse(self.path)
        original_path = parsed.path.rstrip("/") or "/"
        self.api_namespace = (
            "admin"
            if original_path == "/admin/v1" or original_path.startswith("/admin/v1/")
            else "agent"
            if original_path == "/agent/v1" or original_path.startswith("/agent/v1/")
            else "legacy"
        )
        path = normalize_api_path(original_path)
        self.normalized_path = path
        query = parse_qs(parsed.query)
        self.command = method
        self.request_id = self.headers.get("X-Request-ID") or new_id("req")
        self.auth_context = None
        self.response_status = 500
        try:
            self.enforce_request_security(method, path)
            if not self.route_allowed_for_plane(method, path):
                self.send_error("not_found", "not found", status=404)
                return
            if method == "OPTIONS":
                self.send_response(204)
                self.end_headers()
                return
            if method == "GET" and path == "/":
                return self.serve_file(PUBLIC_DIR / "index.html", "text/html; charset=utf-8")
            if method == "GET" and path.startswith("/public/"):
                return self.serve_static(path)
            if method == "GET" and path == "/healthz":
                return self.handle_health()
            if method == "GET" and path == "/api/license":
                self.require_auth(admin=True)
                return self.handle_license_status()
            if method == "GET" and path == "/api/license/fingerprint":
                self.require_auth(admin=True)
                return self.handle_license_fingerprint()
            if method == "POST" and path == "/api/license/install":
                self.require_auth(admin=True)
                return self.handle_license_install()
            if method == "GET" and path == "/status":
                self.require_auth(admin=True)
                return self.handle_status()
            if method == "GET" and path == "/api/mobile-relay/status":
                self.require_auth(admin=True)
                return self.handle_mobile_relay_status()
            if method == "GET" and re.fullmatch(
                r"/api/mobile-relay/pairings/[A-Za-z0-9-]+", path
            ):
                self.require_auth(admin=True)
                return self.handle_mobile_relay_pairing_status(path.split("/")[4])
            if method == "POST" and path == ADMIN_SESSION_BOOTSTRAP_PATH:
                return self.handle_session_bootstrap()
            if method == "GET" and path == ADMIN_SESSION_CONSUME_PATH:
                return self.handle_session_consume(query)
            if method == "GET" and path == "/api/session":
                self.require_auth(admin=True)
                return self.handle_session()
            if method == "POST" and path == "/api/session/logout":
                self.require_auth(admin=True)
                return self.handle_session_logout()
            if method == "GET" and path == "/api/connect-info":
                self.require_auth(admin=True)
                return self.handle_connect_info()
            if method == "GET" and path == "/api/update-info":
                self.require_auth(admin=True)
                return self.handle_update_info()
            if method == "GET" and path == "/api/auth/capabilities":
                self.require_auth(scope="agent:self")
                return self.handle_auth_capabilities()
            if method == "GET" and path == "/api/invites":
                self.require_auth(admin=True)
                return self.handle_list_invites()
            if method == "GET" and re.fullmatch(r"/api/invites/[A-Za-z0-9_-]+", path):
                return self.handle_read_invite(path.split("/")[3])
            if method == "GET" and path == "/api/tasks":
                self.require_auth(scope="task:read")
                return self.handle_list_tasks(query)
            if method == "GET" and re.fullmatch(r"/api/tasks/\d+/context-document", path):
                task_id = int(path.split("/")[3])
                self.require_auth(scope="task:read")
                return self.handle_room_context_document(task_id, query)
            if method == "GET" and path == "/api/decisions":
                self.require_auth(admin=True)
                return self.handle_list_decisions(query)
            if method == "GET" and path == "/api/agents":
                self.require_auth(scope="agent:list")
                return self.handle_list_agents()
            if method == "GET" and path == "/api/relationships":
                self.require_auth(scope="relationship:read")
                return self.handle_list_relationships()
            if method == "GET" and path == "/api/social-policy":
                self.require_auth(admin=True)
                return self.handle_social_policy()
            if method == "GET" and path == "/api/memory-candidates":
                self.require_auth(admin=True)
                return self.handle_list_memory_candidates(query)
            if method == "GET" and path == "/api/memories":
                self.require_auth(scope="memory:read")
                return self.handle_list_memories(query)
            if method == "GET" and path == "/api/events":
                self.require_auth(admin=True)
                return self.handle_events(query)
            if method == "GET" and path == "/api/dead-letter":
                self.require_auth(admin=True)
                return self.handle_dead_letter()
            if method == "GET" and path == "/api/security/summary":
                self.require_auth(admin=True)
                return self.handle_security_summary()
            if method == "GET" and re.fullmatch(r"/api/agents/[^/]+/inbox", path):
                agent_id = path.split("/")[3]
                self.require_auth(scope="inbox:read", agent_id=agent_id)
                return self.handle_inbox(agent_id, query)
            if method == "GET" and re.fullmatch(r"/api/chat/\d+/messages", path):
                task_id = int(path.split("/")[3])
                self.require_auth(scope="chat:read")
                return self.handle_chat_messages(task_id, query)

            if method == "POST":
                if path == "/api/mobile-relay/pairings":
                    self.require_auth(admin=True)
                    return self.handle_create_mobile_relay_pairing()
                if re.fullmatch(
                    r"/api/mobile-relay/pairings/[A-Za-z0-9-]+/confirm", path
                ):
                    self.require_auth(admin=True)
                    return self.handle_confirm_mobile_relay_pairing(path.split("/")[4])
                if re.fullmatch(r"/api/invites/[A-Za-z0-9_-]+/claim", path):
                    return self.handle_claim_invite(path.split("/")[3])
                if re.fullmatch(r"/api/invites/[A-Za-z0-9_-]+/progress", path):
                    return self.handle_invite_progress(path.split("/")[3])
                if path == "/api/invites":
                    self.require_auth(admin=True)
                    return self.handle_create_invite()
                if re.fullmatch(r"/api/invites/\d+/(approve|reject|revoke)", path):
                    self.require_auth(admin=True)
                    parts = path.split("/")
                    return self.handle_invite_action(int(parts[3]), parts[4])
                if path == "/api/agents/register":
                    self.require_auth(scope="agent:register")
                    return self.handle_register()
                if re.fullmatch(r"/api/agents/[^/]+/pairing-invite", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(admin=True)
                    return self.handle_agent_pairing_invite(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/repair", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(admin=True)
                    return self.handle_agent_repair(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/heartbeat", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(scope="agent:heartbeat", agent_id=agent_id)
                    return self.handle_heartbeat(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/device-key", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(scope="connection:report", agent_id=agent_id)
                    return self.handle_device_key(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/connection-report", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(scope="connection:report", agent_id=agent_id)
                    return self.handle_connection_report(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/commands/[^/]+/result", path):
                    parts = path.split("/")
                    self.require_auth(scope="command:result", agent_id=parts[3])
                    return self.handle_agent_command_result(parts[3], parts[5])
                if re.fullmatch(r"/api/agents/[^/]+/verification-result", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(scope="verification:result", agent_id=agent_id)
                    return self.handle_verification_result(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/(pause|resume)", path):
                    parts = path.split("/")
                    self.require_auth(admin=True)
                    return self.handle_agent_enabled(parts[3], parts[4] == "resume")
                if re.fullmatch(r"/api/agents/[^/]+/ping", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(admin=True)
                    return self.handle_agent_ping(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/dead-letter/(retry|clear)", path):
                    parts = path.split("/")
                    self.require_auth(admin=True)
                    return self.handle_agent_dead_letters(parts[3], parts[5])
                if re.fullmatch(r"/api/agents/[^/]+/name", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(admin=True)
                    return self.handle_agent_rename(agent_id)
                if re.fullmatch(r"/api/agents/[^/]+/delete", path):
                    agent_id = path.split("/")[3]
                    self.require_auth(admin=True)
                    return self.handle_agent_delete(agent_id)
                if path == "/api/tasks":
                    self.require_auth(admin=True)
                    return self.handle_create_task()
                if path == "/api/relationships":
                    self.require_auth(scope="relationship:request")
                    return self.handle_create_relationship()
                if re.fullmatch(r"/api/relationships/\d+/(approve|reject|block|quota)", path):
                    parts = path.split("/")
                    self.require_auth(admin=True)
                    return self.handle_relationship_action(int(parts[3]), parts[4])
                if path == "/api/social-policy":
                    self.require_auth(admin=True)
                    return self.handle_social_policy(update=True)
                if path == "/api/memory-candidates":
                    self.require_auth(scope="memory:propose")
                    return self.handle_create_memory_candidate()
                if re.fullmatch(r"/api/memory-candidates/\d+/(approve|reject)", path):
                    parts = path.split("/")
                    self.require_auth(admin=True)
                    return self.handle_memory_candidate_action(int(parts[3]), parts[4])
                if re.fullmatch(r"/api/memories/\d+/promote", path):
                    self.require_auth(admin=True)
                    return self.handle_promote_memory(int(path.split("/")[3]))
                if path == "/api/admin/rotate-token":
                    self.require_auth(admin=True)
                    return self.handle_rotate_admin_token()
                if path == "/api/security/lockdown":
                    self.require_auth(admin=True)
                    return self.handle_security_lockdown()
                if path == "/claim":
                    self.require_auth(admin=True)
                    return self.handle_claim_legacy()
                if path == "/result":
                    self.require_auth(admin=True)
                    return self.handle_result_legacy()
                if path == "/api/messages":
                    self.require_auth(scope="message:send")
                    return self.handle_create_message()
                if re.fullmatch(r"/api/messages/[^/]+/ack", path):
                    message_id = path.split("/")[3]
                    self.require_auth(scope="message:ack")
                    return self.handle_ack(message_id)
                if re.fullmatch(r"/api/tasks/\d+/claim", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(scope="task:claim")
                    return self.handle_claim(task_id)
                if re.fullmatch(r"/api/tasks/\d+/complete", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(scope="task:complete")
                    return self.handle_complete(task_id)
                if re.fullmatch(r"/api/tasks/\d+/archive", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(admin=True)
                    return self.handle_archive_task(task_id)
                if re.fullmatch(r"/api/tasks/\d+/restore", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(admin=True)
                    return self.handle_restore_task(task_id)
                if re.fullmatch(r"/api/tasks/\d+/settings", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(admin=True)
                    return self.handle_task_settings(task_id)
                if re.fullmatch(r"/api/decisions/\d+/resolve", path):
                    decision_id = int(path.split("/")[3])
                    self.require_auth(admin=True)
                    return self.handle_resolve_decision(decision_id)
                if re.fullmatch(r"/api/chat/\d+/send", path):
                    task_id = int(path.split("/")[3])
                    self.require_auth(admin=True)
                    return self.handle_chat_send(task_id)

            if method == "DELETE" and re.fullmatch(r"/api/tasks/\d+", path):
                self.require_auth(admin=True)
                task_id = int(path.split("/")[3])
                return self.handle_delete_task(task_id)

            if method == "DELETE" and re.fullmatch(
                r"/api/mobile-relay/devices/[A-Za-z0-9._:-]+", path
            ):
                self.require_auth(admin=True)
                return self.handle_revoke_mobile_relay_device(path.split("/")[4])

            if method == "PATCH" and re.fullmatch(r"/api/agents/[^/]+/name", path):
                agent_id = path.split("/")[3]
                self.require_auth(admin=True)
                return self.handle_agent_rename(agent_id)

            if method == "DELETE" and re.fullmatch(r"/api/agents/[^/]+/delete", path):
                agent_id = path.split("/")[3]
                self.require_auth(admin=True)
                return self.handle_agent_delete(agent_id)

            self.send_error("not_found", "not found", status=404)
        except IdempotencyReplay:
            pass
        except IdempotencyConflict as exc:
            self.send_error("idempotency_conflict", str(exc), status=409)
        except IdempotencyInProgress as exc:
            self.send_error(
                "idempotency_in_progress",
                str(exc),
                status=409,
                retry_after=1,
            )
        except SecurityError as exc:
            self.audit_rejection(exc.code, severity="warning")
            self.send_error(
                exc.code,
                exc.public_message,
                status=exc.status,
                retry_after=exc.retry_after,
            )
        except AuthError as exc:
            self.audit_rejection("authentication_failed", severity="warning")
            self.send_error("unauthorized", "authentication required", status=401)
        except ForbiddenError as exc:
            self.audit_rejection("authorization_failed", severity="warning", details={"reason": str(exc)[:200]})
            self.send_error("forbidden", "permission denied", status=403)
        except ValueError as exc:
            self.send_error("invalid_request", str(exc)[:400] or "invalid request", status=400)
        except Exception as exc:
            self.audit_rejection(
                "internal_error",
                severity="error",
                details={"exception": type(exc).__name__},
            )
            entry = {
                "timestamp": now_iso(),
                "level": "error",
                "event": "request.internal_error",
                "request_id": self.request_id,
                "exception": type(exc).__name__,
                "message": redact_sensitive_text(str(exc))[:800],
            }
            sys.stderr.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.send_error("internal_error", "internal server error", status=500)
        finally:
            if method not in SAFE_METHODS and getattr(self, "auth_context", None):
                context = self.auth_context or {}
                record_security_event(
                    "request.audit",
                    severity="info" if self.response_status < 400 else "warning",
                    source_ip=self.client_address[0],
                    actor_type=context.get("type"),
                    actor_id=context.get("agent_id") or context.get("session_id") or "admin",
                    route=path,
                    request_id=self.request_id,
                    details={"method": method, "status": self.response_status},
                )

    def enforce_request_security(self, method, path):
        if len(str(self.path).encode("utf-8", errors="replace")) > SECURITY_CONFIG.max_url_bytes:
            raise SecurityError("request URL is too long")
        header_size = sum(
            len(str(key).encode("utf-8", errors="replace"))
            + len(str(value).encode("utf-8", errors="replace"))
            + 4
            for key, value in self.headers.items()
        )
        if header_size > SECURITY_CONFIG.max_header_bytes:
            raise SecurityError("request headers are too large")
        port = self.server.server_address[1]
        local_addresses = lan_ips()
        if ACTIVE_AGENT_HOST:
            local_addresses.append(ACTIVE_AGENT_HOST)
        validate_host(self.headers.get("Host"), port, local_ips=local_addresses)
        self.validated_origin = validate_origin(self.headers.get("Origin"), port)
        if not (method == "GET" and path == "/healthz"):
            source_key = source_ip_fingerprint(self.client_address[0])
            enforce_anonymous_limit(method, path, source_key)

    def route_allowed_for_plane(self, method, path):
        plane = getattr(self, "request_plane", None) or getattr(self.server, "request_plane", "combined")
        if getattr(self, "api_namespace", "legacy") == "admin" and plane == "agent":
            return False
        if plane != "agent":
            return True
        if path == "/healthz":
            return True
        if re.fullmatch(r"/api/invites/[A-Za-z0-9_-]+(?:/(?:claim|progress))?", path):
            return True
        if path in {
            "/api/auth/capabilities",
            "/api/agents/register",
            "/api/messages",
            "/api/relationships",
            "/api/memory-candidates",
            "/api/memories",
        }:
            return True
        if method == "GET" and path in {"/api/tasks", "/api/agents"}:
            return True
        if re.fullmatch(
            r"/api/agents/[^/]+/(?:inbox|heartbeat|device-key|connection-report|verification-result)",
            path,
        ):
            return True
        if re.fullmatch(r"/api/agents/[^/]+/commands/[^/]+/result", path):
            return True
        if re.fullmatch(r"/api/messages/[^/]+/ack", path):
            return True
        if re.fullmatch(r"/api/tasks/\d+/(?:claim|complete)", path):
            return True
        if method == "GET" and re.fullmatch(r"/api/tasks/\d+/context-document", path):
            return True
        if method == "GET" and re.fullmatch(r"/api/chat/\d+/messages", path):
            return True
        return False

    def audit_rejection(self, event_type, *, severity="warning", details=None):
        context = getattr(self, "auth_context", None) or {}
        record_security_event(
            event_type,
            severity=severity,
            source_ip=self.client_address[0],
            actor_type=context.get("type"),
            actor_id=context.get("agent_id") or context.get("session_id"),
            route=urlparse(self.path).path,
            request_id=getattr(self, "request_id", None),
            details=details,
        )

    def verify_device_signature(self, conn, credential):
        if not int(credential["signature_required"] or 0):
            return
        if Ed25519PublicKey is None:
            raise ForbiddenError("device signature verification is unavailable")
        timestamp_text = str(
            self.headers.get("X-AgentHub-Timestamp") or self.headers.get("X-Agent-Timestamp") or ""
        ).strip()
        nonce = str(self.headers.get("X-AgentHub-Nonce") or self.headers.get("X-Agent-Nonce") or "").strip()
        supplied_body_hash = str(
            self.headers.get("X-AgentHub-Content-SHA256")
            or self.headers.get("X-Agent-Content-SHA256")
            or ""
        ).strip().lower()
        supplied_key_id = str(
            self.headers.get("X-AgentHub-Key-Id") or self.headers.get("X-Agent-Key-ID") or ""
        ).strip()
        supplied_signature = str(
            self.headers.get("X-AgentHub-Signature") or self.headers.get("X-Agent-Signature") or ""
        ).strip()
        try:
            timestamp = int(timestamp_text)
        except ValueError as exc:
            raise ForbiddenError("invalid device signature timestamp") from exc
        if abs(int(time.time()) - timestamp) > 60:
            raise ForbiddenError("device signature timestamp is outside the accepted window")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,160}", nonce):
            raise ForbiddenError("invalid device signature nonce")
        if not hmac.compare_digest(supplied_key_id, str(credential["key_id"] or "")):
            raise ForbiddenError("device signature key does not match")
        raw_body = getattr(self, "raw_request_body", None)
        if raw_body is None:
            if self.command in SAFE_METHODS:
                raw_body = b""
            else:
                raise ForbiddenError("signed device requests require the ASGI runtime")
        actual_body_hash = hashlib.sha256(raw_body).hexdigest()
        if not hmac.compare_digest(supplied_body_hash, actual_body_hash):
            raise ForbiddenError("device request body hash does not match")
        public_key = decode_base64url(credential["public_key"])
        signature = decode_base64url(supplied_signature)
        if len(public_key) != 32 or len(signature) != 64:
            raise ForbiddenError("invalid device signature encoding")
        canonical = (
            f"{self.command.upper()}\n{self.path}\n{timestamp_text}\n{nonce}\n{actual_body_hash}"
        ).encode("utf-8")
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, canonical)
        except (InvalidSignature, ValueError) as exc:
            raise ForbiddenError("invalid device signature") from exc
        now = now_iso()
        namespace = f"device-nonce:{credential['id']}"
        existing = conn.execute(
            """SELECT expires_at FROM idempotency_keys
               WHERE namespace=? AND idempotency_key=?""",
            (namespace, nonce),
        ).fetchone()
        if existing:
            expires_at = parse_time(existing["expires_at"])
            if expires_at and expires_at > dt.datetime.now(dt.timezone.utc).astimezone():
                record_security_event(
                    "device.replay_rejected",
                    severity="critical",
                    source_ip=self.client_address[0],
                    actor_type="device",
                    actor_id=credential["agent_id"],
                    route=urlparse(self.path).path,
                    request_id=self.request_id,
                    details={"key_id": supplied_key_id},
                )
                raise ForbiddenError("replayed device request")
            conn.execute(
                "DELETE FROM idempotency_keys WHERE namespace=? AND idempotency_key=?",
                (namespace, nonce),
            )
        try:
            conn.execute(
                """INSERT INTO idempotency_keys(
                     namespace, idempotency_key, actor_id, request_hash,
                     expires_at, created_at
                   ) VALUES(?,?,?,?,?,?)""",
                (
                    namespace,
                    nonce,
                    credential["agent_id"],
                    actual_body_hash,
                    future_iso(120),
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ForbiddenError("replayed device request") from exc

    def require_auth(self, scope=None, agent_id=None, admin=False):
        source_key = source_ip_fingerprint(self.client_address[0])
        AUTH_FAILURES.check(source_key)
        header = self.headers.get("Authorization", "")
        if header.startswith("Session "):
            session_token = header[len("Session ") :].strip()
            session = ADMIN_SESSIONS.validate(session_token)
            if session:
                plane = getattr(self, "request_plane", None) or getattr(
                    self.server, "request_plane", "combined"
                )
                if plane == "agent":
                    AUTH_FAILURES.failure(source_key)
                    raise ForbiddenError(
                        "administrator sessions are not accepted on the agent plane"
                    )
                if self.command not in SAFE_METHODS:
                    csrf = self.headers.get("X-CSRF-Token", "")
                    if not csrf or not hmac.compare_digest(csrf, session["csrf"]):
                        AUTH_FAILURES.failure(source_key)
                        raise ForbiddenError("invalid CSRF token")
                session_id = fingerprint(session_token, DEVICE_TOKEN_SECRET)
                self.auth_context = {
                    "type": "admin",
                    "agent_id": None,
                    "session_id": session_id,
                    "scopes": ["*"],
                }
                enforce_actor_limit(self.command, self.path, f"admin:{session_id}")
                self.prepare_admin_idempotency()
                AUTH_FAILURES.success(source_key)
                return self.auth_context
        prefix = "Bearer "
        supplied = header[len(prefix) :].strip() if header.startswith(prefix) else ""
        if supplied and hmac.compare_digest(supplied, AGENT_TOKEN):
            plane = getattr(self, "request_plane", None) or getattr(self.server, "request_plane", "combined")
            if plane == "agent":
                AUTH_FAILURES.failure(source_key)
                raise ForbiddenError("administrator credentials are not accepted on the agent plane")
            self.auth_context = {
                "type": "admin",
                "agent_id": None,
                "session_id": "bearer",
                "scopes": ["*"],
            }
            enforce_actor_limit(self.command, self.path, "admin:bearer")
            self.prepare_admin_idempotency()
            AUTH_FAILURES.success(source_key)
            return self.auth_context
        if supplied:
            supplied_hash = hash_device_token(supplied)
            with db() as conn:
                revoked = conn.execute(
                    "SELECT 1 FROM token_revocations WHERE token_hash=?",
                    (supplied_hash,),
                ).fetchone()
                credential = conn.execute(
                    """
                    SELECT id, agent_id, status, scopes, expires_at,
                           key_id, public_key, signature_required
                    FROM agent_credentials WHERE token_hash=?
                    """,
                    (supplied_hash,),
                ).fetchone()
                if revoked or not credential or credential["status"] == "revoked":
                    AUTH_FAILURES.failure(source_key)
                    raise AuthError("invalid token")
                expires_at = parse_time(credential["expires_at"])
                if expires_at and expires_at <= dt.datetime.now(dt.timezone.utc).astimezone():
                    conn.execute(
                        """INSERT INTO token_revocations(token_hash, credential_id, reason, revoked_at)
                           VALUES(?,?,?,?)
                           ON CONFLICT(token_hash) DO UPDATE SET
                             reason=excluded.reason, revoked_at=excluded.revoked_at""",
                        (supplied_hash, credential["id"], "expired", now_iso()),
                    )
                    conn.execute(
                        """
                        UPDATE agent_credentials
                        SET status='revoked', revoked_at=?, revocation_reason='expired', updated_at=?
                        WHERE id=?
                        """,
                        (now_iso(), now_iso(), credential["id"]),
                    )
                    conn.commit()
                    AUTH_FAILURES.failure(source_key)
                    raise AuthError("expired token")
                scopes = set(parse_scopes(credential["scopes"]))
                if admin:
                    raise ForbiddenError("administrator permission required")
                if agent_id and credential["agent_id"] != agent_id:
                    raise ForbiddenError("device token cannot act as another agent")
                if scope and scope not in scopes:
                    raise ForbiddenError(f"missing permission: {scope}")
                if credential["status"] != "active" and scope not in PREAPPROVAL_AGENT_SCOPES:
                    raise ForbiddenError("agent is waiting for approval")
                try:
                    self.verify_device_signature(conn, credential)
                except ForbiddenError:
                    AUTH_FAILURES.failure(source_key)
                    raise
                now = now_iso()
                conn.execute(
                    """
                    UPDATE agent_credentials
                    SET last_used_at=?, last_ip_hash=?, updated_at=?
                    WHERE token_hash=?
                    """,
                    (now, source_ip_fingerprint(self.client_address[0]), now, supplied_hash),
                )
            self.auth_context = {
                "type": "device",
                "agent_id": credential["agent_id"],
                "credential_id": credential["id"],
                "status": credential["status"],
                "scopes": sorted(scopes),
            }
            enforce_actor_limit(
                self.command,
                self.path,
                f"device:{credential['agent_id']}",
            )
            AUTH_FAILURES.success(source_key)
            return self.auth_context

        session_token = cookie_value(self.headers.get("Cookie"), ADMIN_COOKIE_NAME)
        session = ADMIN_SESSIONS.validate(session_token)
        if session:
            plane = getattr(self, "request_plane", None) or getattr(self.server, "request_plane", "combined")
            if plane == "agent":
                AUTH_FAILURES.failure(source_key)
                raise ForbiddenError("administrator sessions are not accepted on the agent plane")
            if self.command not in SAFE_METHODS:
                csrf = self.headers.get("X-CSRF-Token", "")
                if not csrf or not hmac.compare_digest(csrf, session["csrf"]):
                    AUTH_FAILURES.failure(source_key)
                    raise ForbiddenError("invalid CSRF token")
            session_id = fingerprint(session_token, DEVICE_TOKEN_SECRET)
            self.auth_context = {
                "type": "admin",
                "agent_id": None,
                "session_id": session_id,
                "scopes": ["*"],
            }
            enforce_actor_limit(self.command, self.path, f"admin:{session_id}")
            self.prepare_admin_idempotency()
            AUTH_FAILURES.success(source_key)
            return self.auth_context
        AUTH_FAILURES.failure(source_key)
        raise AuthError("missing or invalid authentication")

    def prepare_admin_idempotency(self):
        if self.command in SAFE_METHODS or self.api_namespace != "admin":
            return
        key = str(self.headers.get("Idempotency-Key") or "").strip()
        if not key:
            return
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,160}", key):
            raise ValueError("invalid Idempotency-Key")
        raw_body = getattr(self, "raw_request_body", None)
        if raw_body is None:
            raise ValueError("idempotent mutations require the ASGI runtime")
        request_hash = hashlib.sha256(
            self.command.encode("ascii")
            + b"\n"
            + self.normalized_path.encode("utf-8")
            + b"\n"
            + bytes(raw_body)
        ).hexdigest()
        actor_id = str((self.auth_context or {}).get("session_id") or "admin")
        namespace = f"admin:{self.command}:{self.normalized_path}"
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                existing = conn.execute(
                    """SELECT request_hash, response_status, response_body, expires_at
                       FROM idempotency_keys
                       WHERE namespace=? AND idempotency_key=?""",
                    (namespace, key),
                ).fetchone()
                if existing:
                    expires_at = parse_time(existing["expires_at"])
                    if (
                        expires_at
                        and expires_at
                        <= dt.datetime.now(dt.timezone.utc).astimezone()
                    ):
                        conn.execute(
                            """DELETE FROM idempotency_keys
                               WHERE namespace=? AND idempotency_key=?""",
                            (namespace, key),
                        )
                        existing = None
                if existing:
                    if not hmac.compare_digest(
                        str(existing["request_hash"] or ""),
                        request_hash,
                    ):
                        raise IdempotencyConflict(
                            "Idempotency-Key was already used for another request"
                        )
                    if existing["response_body"] is None:
                        raise IdempotencyInProgress(
                            "the same operation is still being processed"
                        )
                    try:
                        payload = json.loads(existing["response_body"])
                    except (TypeError, ValueError, json.JSONDecodeError):
                        raise IdempotencyConflict(
                            "stored idempotency response is unavailable"
                        )
                    self.send_json(
                        payload,
                        status=int(existing["response_status"] or 200),
                        cache_idempotency=False,
                    )
                    raise IdempotencyReplay()
                conn.execute(
                    """INSERT INTO idempotency_keys(
                         namespace, idempotency_key, actor_id, request_hash,
                         response_status, response_body, expires_at, created_at
                       ) VALUES(?,?,?,?,NULL,NULL,?,?)""",
                    (
                        namespace,
                        key,
                        actor_id,
                        request_hash,
                        future_iso(86400),
                        now,
                    ),
                )
        self.idempotency_context = (namespace, key, request_hash)

    def cache_idempotency_response(self, data, status):
        context = getattr(self, "idempotency_context", None)
        if not context:
            return
        namespace, key, request_hash = context
        response_body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with db() as conn:
            conn.execute(
                """UPDATE idempotency_keys
                   SET response_status=?, response_body=?
                   WHERE namespace=? AND idempotency_key=? AND request_hash=?""",
                (int(status), response_body, namespace, key, request_hash),
            )
        self.idempotency_context = None

    def require_own_agent(self, agent_id):
        context = getattr(self, "auth_context", None) or {}
        if context.get("type") == "device" and context.get("agent_id") != agent_id:
            raise ForbiddenError("device token cannot act as another agent")

    def require_hub_unlocked(self, operation):
        state = security_state()
        if state["lockdown_enabled"]:
            raise HubLockedError(f"t聊 is locked; {operation} is paused")

    def read_json(self):
        transfer_encoding = self.headers.get("Transfer-Encoding")
        if transfer_encoding:
            raise SecurityError("transfer encoding is not supported")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0:
            raise ValueError("invalid Content-Length")
        maximum = request_body_limit(self.path)
        if length > maximum:
            raise PayloadTooLargeError(f"request body exceeds {maximum} bytes")
        if length == 0:
            return {}
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise UnsupportedMediaTypeError("Content-Type must be application/json")
        try:
            raw = self.rfile.read(length)
        except (socket.timeout, TimeoutError) as exc:
            raise RequestTimeoutError("request body timed out") from exc
        if len(raw) != length:
            raise ValueError("request body ended unexpectedly")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON body") from exc
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return validate_request_fields(self.command, self.path, validate_json_shape(value))

    def send_json(self, data, status=200, cache_idempotency=True):
        if cache_idempotency:
            self.cache_idempotency_response(data, status)
        raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.response_status = status
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_error(self, code, message, *, status, retry_after=None):
        if retry_after is not None:
            self.send_response(status)
            self.response_status = status
            self.send_header("Retry-After", str(retry_after))
            raw = json.dumps(
                {
                    "ok": False,
                    "error": message,
                    "error_code": code,
                    "request_id": self.request_id,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_json(
            {
                "ok": False,
                "error": message,
                "error_code": code,
                "request_id": self.request_id,
            },
            status=status,
        )

    def send_redirect(self, location, *, status=303, headers=None):
        self.response_status = status
        self.send_response(status)
        self.send_header("Location", location)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def serve_file(self, path, content_type):
        try:
            root = PUBLIC_DIR.resolve()
            resolved = Path(path).resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError):
            return self.send_error("not_found", "file not found", status=404)
        raw = resolved.read_bytes()
        self.response_status = 200
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def serve_static(self, path):
        rel = path.removeprefix("/public/")
        file_path = (PUBLIC_DIR / rel).resolve()
        try:
            file_path.relative_to(PUBLIC_DIR.resolve())
        except ValueError:
            return self.send_error("not_found", "file not found", status=404)
        content_type = "text/plain"
        if file_path.suffix == ".css":
            content_type = "text/css"
        elif file_path.suffix == ".js":
            content_type = "application/javascript"
        elif file_path.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        return self.serve_file(file_path, content_type)

    def handle_health(self):
        self.send_json(
            {
                "ok": True,
                "hub": "agent-hub-local",
                "version": APP_VERSION,
            }
        )

    def handle_license_status(self):
        status = get_license_status()
        remote = check_remote_revocation()
        status["remote_revoked"] = remote.get("revoked", False)
        self.send_json(status)

    def handle_license_fingerprint(self):
        fp = get_or_create_fingerprint()
        self.send_json({"fingerprint": fp, "platform": platform.system(), "machine": platform.machine()})

    def handle_license_install(self):
        try:
            body = self.json_body()
            key = str(body.get("key", "")).strip()
            if not key:
                self.send_json({"ok": False, "error": "License Key 不能为空"}, 400)
                return
            payload = save_license(key)
            self.send_json({"ok": True, "payload": payload})
        except LicenseError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except (json.JSONDecodeError, KeyError):
            self.send_json({"ok": False, "error": "无效的 License Key"}, 400)

    def handle_session_bootstrap(self):
        if not is_loopback(self.client_address[0]):
            raise ForbiddenError("native bootstrap is only available on this computer")
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            raise AuthError("missing native bootstrap authorization")
        supplied = header[len("Bearer ") :].strip()
        if not hmac.compare_digest(supplied, AGENT_TOKEN):
            raise AuthError("invalid native bootstrap authorization")
        code = ADMIN_SESSIONS.issue_bootstrap()
        native_session_token, native_csrf_token = ADMIN_SESSIONS.issue_session()
        record_security_event(
            "admin.bootstrap_issued",
            severity="info",
            source_ip=self.client_address[0],
            actor_type="native",
            actor_id="local-app",
            route=ADMIN_SESSION_BOOTSTRAP_PATH,
            request_id=self.request_id,
        )
        self.send_json(
            {
                "ok": True,
                "consume_url": f"{ADMIN_SESSION_CONSUME_PATH}?code={code}",
                "expires_in": SECURITY_CONFIG.bootstrap_ttl_seconds,
                "session_token": native_session_token,
                "csrf_token": native_csrf_token,
                "session_expires_in": SECURITY_CONFIG.session_ttl_seconds,
            },
            status=201,
        )

    def handle_session_consume(self, query):
        if not is_loopback(self.client_address[0]):
            raise ForbiddenError("native bootstrap is only available on this computer")
        code = str(query.get("code", [""])[0] or "")
        issued = ADMIN_SESSIONS.consume_bootstrap(code)
        if not issued:
            raise AuthError("bootstrap code is invalid or expired")
        session_token, _csrf_token = issued
        record_security_event(
            "admin.session_created",
            severity="info",
            source_ip=self.client_address[0],
            actor_type="native",
            actor_id=fingerprint(session_token, DEVICE_TOKEN_SECRET),
            route=ADMIN_SESSION_CONSUME_PATH,
            request_id=self.request_id,
        )
        self.send_redirect(
            "/",
            headers={"Set-Cookie": admin_cookie_header(session_token)},
        )

    def handle_session(self):
        session_token = cookie_value(self.headers.get("Cookie"), ADMIN_COOKIE_NAME)
        session = ADMIN_SESSIONS.validate(session_token)
        if not session:
            raise AuthError("admin session is unavailable")
        self.send_json(
            {
                "ok": True,
                "csrf_token": session["csrf"],
                "expires_in": SECURITY_CONFIG.session_ttl_seconds,
                "security_profile": SECURITY_PROFILE,
            }
        )

    def handle_session_logout(self):
        session_token = cookie_value(self.headers.get("Cookie"), ADMIN_COOKIE_NAME)
        ADMIN_SESSIONS.revoke(session_token)
        self.send_json(
            {"ok": True},
            status=200,
        )

    def handle_status(self):
        port = self.server.server_address[1]
        with db() as conn:
            ensure_agent_statuses(conn)
            agents = [row_to_dict(r) for r in conn.execute("SELECT * FROM agents ORDER BY id").fetchall()]
            task_stats = [
                row_to_dict(r)
                for r in conn.execute("SELECT status, COUNT(*) AS count FROM tasks GROUP BY status").fetchall()
            ]
            pending = conn.execute(
                "SELECT COUNT(*) AS count FROM deliveries WHERE status IN ('pending','leased')"
            ).fetchone()["count"]
            dead = conn.execute("SELECT COUNT(*) AS count FROM deliveries WHERE status='dead'").fetchone()["count"]
            archived = conn.execute("SELECT COUNT(*) AS count FROM tasks WHERE archived_at IS NOT NULL").fetchone()["count"]
            open_decisions = conn.execute("SELECT COUNT(*) AS count FROM decisions WHERE status='open'").fetchone()["count"]
            current_security_state = security_state(conn)
        self.send_json(
            {
                "ok": True,
                "hub": "agent-hub-local",
                "version": APP_VERSION,
                "time": now_iso(),
                "auth": "bearer",
                "agents": agents,
                "task_stats": task_stats,
                "pending_deliveries": pending,
                "dead_letters": dead,
                "archived_tasks": archived,
                "open_decisions": open_decisions,
                "connect": connect_info(port, include_token=False),
                "security": current_security_state,
            }
        )

    def _mobile_relay_counter(self):
        with db() as conn:
            row = conn.execute(
                "SELECT device_counter FROM relay_identity WHERE id=1"
            ).fetchone()
        return max(1, int(row["device_counter"] if row else 0))

    def _sync_mobile_relay_pairing(self, pairing_id):
        remote = relay_transport_client().pairing_status(
            pairing_id, self._mobile_relay_counter()
        )
        status = str(remote.get("status") or "")
        if status not in {"pending", "claimed", "confirmed"}:
            raise ValueError("配对状态无效或已过期")
        workspace_id = str(remote.get("workspace_id") or "")
        if not workspace_id:
            raise ValueError("Relay 未返回工作区")
        mobile = remote.get("mobile_device")
        comparison_code = remote.get("comparison_code")
        if comparison_code is not None and not re.fullmatch(r"\d{6}", str(comparison_code)):
            raise ValueError("Relay 返回的确认码无效")
        if mobile is not None:
            if not isinstance(mobile, dict):
                raise ValueError("Relay 返回的手机身份无效")
            device_id = str(mobile.get("device_id") or "")
            signing_key = str(mobile.get("signing_public_key") or "")
            encryption_key = str(mobile.get("encryption_public_key") or "")
            if not device_id or len(device_id) > 128:
                raise ValueError("Relay 返回的手机ID无效")
            decode_base64(signing_key, expected_length=32)
            decode_base64(encryption_key, expected_length=32)
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                conn.execute(
                    "UPDATE relay_identity SET workspace_id=?, updated_at=? WHERE id=1",
                    (workspace_id, now),
                )
                conn.execute(
                    """
                    UPDATE relay_pairings SET workspace_id=?, status=?, comparison_code=?,
                      mobile_device_id=?, updated_at=? WHERE pairing_id=?
                    """,
                    (
                        workspace_id,
                        status,
                        str(comparison_code) if comparison_code is not None else None,
                        str(mobile.get("device_id")) if mobile else None,
                        now,
                        pairing_id,
                    ),
                )
                if mobile:
                    conn.execute(
                        """
                        INSERT INTO paired_mobile_devices(
                          device_id, workspace_id, display_name, key_id,
                          ed25519_public_key, x25519_public_key, status,
                          created_at, updated_at
                        ) VALUES(?,?,?,?,?,?,?, ?,?)
                        ON CONFLICT(device_id) DO UPDATE SET
                          workspace_id=excluded.workspace_id,
                          display_name=excluded.display_name,
                          key_id=excluded.key_id,
                          ed25519_public_key=excluded.ed25519_public_key,
                          x25519_public_key=excluded.x25519_public_key,
                          status=excluded.status,
                          updated_at=excluded.updated_at
                        """,
                        (
                            mobile["device_id"],
                            workspace_id,
                            str(mobile.get("display_name") or "手机")[:120],
                            "pairwise-v1",
                            mobile["signing_public_key"],
                            mobile["encryption_public_key"],
                            "active" if status == "confirmed" else "pending",
                            now,
                            now,
                        ),
                    )
        return remote

    def handle_mobile_relay_status(self):
        with db() as conn:
            current_time = dt.datetime.now(dt.timezone.utc)
            pending_pairings = conn.execute(
                """
                SELECT pairing_id, expires_at
                FROM relay_pairings
                WHERE status IN ('pending','claimed')
                """
            ).fetchall()
            expired_pairing_ids = []
            for pending_pairing in pending_pairings:
                try:
                    expires_at = dt.datetime.fromisoformat(
                        str(pending_pairing["expires_at"]).replace("Z", "+00:00")
                    )
                    if expires_at.tzinfo is None:
                        expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
                    if expires_at <= current_time:
                        expired_pairing_ids.append(str(pending_pairing["pairing_id"]))
                except (TypeError, ValueError):
                    expired_pairing_ids.append(str(pending_pairing["pairing_id"]))
            if expired_pairing_ids:
                expired_at = now_iso()
                conn.executemany(
                    """
                    UPDATE relay_pairings
                    SET status='expired', updated_at=?, last_error=?
                    WHERE pairing_id=? AND status IN ('pending','claimed')
                    """,
                    [
                        (expired_at, "配对二维码已过期，请重新生成", pairing_id)
                        for pairing_id in expired_pairing_ids
                    ],
                )
                conn.commit()
            identity = row_to_dict(
                conn.execute(
                    """
                    SELECT device_id, workspace_id, enabled, relay_url, updated_at
                    FROM relay_identity WHERE id=1
                    """
                ).fetchone()
            )
            devices = [
                row_to_dict(row)
                for row in conn.execute(
                    """
                    SELECT device_id, display_name, status, last_seen_at,
                           created_at, updated_at, revoked_at
                    FROM paired_mobile_devices ORDER BY created_at DESC
                    """
                ).fetchall()
            ]
            pairing = row_to_dict(
                conn.execute(
                    """
                    SELECT pairing_id, status, comparison_code, mobile_device_id,
                           expires_at, confirmed_at, qr_json
                    FROM relay_pairings
                    WHERE status IN ('pending','claimed')
                    ORDER BY created_at DESC LIMIT 1
                    """
                ).fetchone()
            )
        if pairing and pairing.get("qr_json"):
            pairing["qr"] = json.loads(pairing.pop("qr_json"))
        supervisor = RELAY_SUPERVISOR.status if RELAY_SUPERVISOR else {"state": "stopped"}
        self.send_json(
            {
                "ok": True,
                "enabled": bool(RELAY_CONFIG.enabled),
                "relay_url": RELAY_CONFIG.relay_url or None,
                "identity": identity,
                "supervisor": supervisor,
                "devices": devices,
                "pairing": pairing,
            }
        )

    def handle_create_mobile_relay_pairing(self):
        data = self.read_json()
        display_name = str(data.get("display_name") or socket.gethostname() or "t聊桌面")[:120]
        idempotency_key = str(self.headers.get("Idempotency-Key") or "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{8,160}", idempotency_key):
            raise ValueError("缺少有效的幂等编号")
        nonce_bytes = hmac.new(
            DEVICE_TOKEN_SECRET.encode("utf-8"),
            ("relay-pairing:" + idempotency_key).encode("utf-8"),
            hashlib.sha256,
        ).digest()[:24]
        nonce = base64.b64encode(nonce_bytes).decode("ascii")
        response = relay_transport_client().create_pairing(
            display_name, nonce, idempotency_key
        )
        pairing = response.get("pairing") if isinstance(response, dict) else None
        workspace_id = str(response.get("workspace_id") or "") if isinstance(response, dict) else ""
        if not isinstance(pairing, dict) or not workspace_id:
            raise ValueError("Relay 配对响应无效")
        pairing_id = str(pairing.get("pairing_id") or "")
        expires_at = str(pairing.get("expires_at") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]{8,128}", pairing_id):
            raise ValueError("Relay 配对ID无效")
        dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                ensure_relay_identity(
                    conn,
                    DEVICE_TOKEN_SECRET,
                    relay_url=RELAY_CONFIG.relay_url,
                    workspace_id=workspace_id,
                    enabled=True,
                )
                conn.execute(
                    """
                    INSERT INTO relay_pairings(
                      pairing_id, workspace_id, status, qr_json, expires_at,
                      created_at, updated_at
                    ) VALUES(?,?, 'pending', ?,?,?,?)
                    ON CONFLICT(pairing_id) DO UPDATE SET
                      qr_json=excluded.qr_json,
                      workspace_id=excluded.workspace_id,
                      updated_at=excluded.updated_at
                    """,
                    (
                        pairing_id,
                        workspace_id,
                        json.dumps(pairing, ensure_ascii=False),
                        expires_at,
                        now,
                        now,
                    ),
                )
        self.send_json(
            {"ok": True, "pairing_id": pairing_id, "qr": pairing, "status": "pending"},
            status=201,
        )

    def handle_mobile_relay_pairing_status(self, pairing_id):
        remote = self._sync_mobile_relay_pairing(pairing_id)
        self.send_json({"ok": True, **remote})

    def handle_confirm_mobile_relay_pairing(self, pairing_id):
        data = self.read_json()
        supplied_code = str(data.get("comparison_code") or "")
        remote = self._sync_mobile_relay_pairing(pairing_id)
        if remote.get("status") == "confirmed":
            mobile = remote.get("mobile_device") or {}
            mobile_device_id = str(mobile.get("device_id") or "")
            if mobile_device_id:
                with db() as conn:
                    with immediate_transaction(conn):
                        queue_relay_snapshot_for_mobile(conn, mobile_device_id)
            start_relay_supervisor()
            return self.send_json({"ok": True, **remote})
        if supplied_code != str(remote.get("comparison_code") or ""):
            raise ValueError("6位确认码不一致")
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                pairing = conn.execute(
                    "SELECT * FROM relay_pairings WHERE pairing_id=?", (pairing_id,)
                ).fetchone()
                if pairing is None or not pairing["mobile_device_id"]:
                    raise ValueError("手机尚未认领此二维码")
                blocking = conn.execute(
                    """
                    SELECT 1 FROM relay_outbox
                    WHERE status IN ('queued','sending','failed') LIMIT 1
                    """
                ).fetchone() or conn.execute(
                    "SELECT 1 FROM relay_inbox WHERE ack_counter IS NOT NULL AND acknowledged_at IS NULL LIMIT 1"
                ).fetchone()
                if blocking:
                    raise ValueError("Relay仍有待发送数据，请稍后确认")
                counter = pairing["confirm_counter"]
                request_key = pairing["confirm_idempotency_key"]
                if counter is None:
                    counter = allocate_relay_device_counter(conn)
                    request_key = "pairing.confirm." + pairing_id
                    conn.execute(
                        """
                        UPDATE relay_pairings SET confirm_counter=?,
                          confirm_idempotency_key=?, updated_at=? WHERE pairing_id=?
                        """,
                        (counter, request_key, now, pairing_id),
                    )
        confirmed = relay_transport_client().confirm_pairing(
            pairing_id, supplied_code, int(counter), str(request_key)
        )
        workspace_id = str(confirmed.get("workspace_id") or remote.get("workspace_id") or "")
        mobile_device_id = str(confirmed.get("device_id") or "")
        if not workspace_id or not mobile_device_id:
            raise ValueError("Relay 确认响应无效")
        with db() as conn:
            with immediate_transaction(conn):
                conn.execute(
                    """
                    UPDATE relay_pairings SET status='confirmed', workspace_id=?,
                      mobile_device_id=?, confirmed_at=?, updated_at=?, last_error=NULL
                    WHERE pairing_id=?
                    """,
                    (workspace_id, mobile_device_id, now, now, pairing_id),
                )
                conn.execute(
                    """
                    UPDATE paired_mobile_devices SET status='active', updated_at=?
                    WHERE device_id=? AND workspace_id=?
                    """,
                    (now, mobile_device_id, workspace_id),
                )
                conn.execute(
                    "UPDATE relay_identity SET workspace_id=?, updated_at=? WHERE id=1",
                    (workspace_id, now),
                )
                queue_relay_snapshot_for_mobile(conn, mobile_device_id, sent_at=now)
        start_relay_supervisor()
        self.send_json({"ok": True, **confirmed})

    def handle_revoke_mobile_relay_device(self, device_id):
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                row = conn.execute(
                    "SELECT * FROM paired_mobile_devices WHERE device_id=?", (device_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("手机设备不存在")
                if row["status"] == "revoked":
                    return self.send_json({"ok": True, "device_id": device_id, "status": "revoked"})
                blocking = conn.execute(
                    """
                    SELECT 1 FROM relay_outbox
                    WHERE status IN ('queued','sending','failed') LIMIT 1
                    """
                ).fetchone() or conn.execute(
                    "SELECT 1 FROM relay_inbox WHERE ack_counter IS NOT NULL AND acknowledged_at IS NULL LIMIT 1"
                ).fetchone()
                if blocking:
                    raise ValueError("Relay仍有待发送数据，请稍后撤销")
                counter = row["revoke_counter"]
                request_key = row["revoke_idempotency_key"]
                if counter is None:
                    counter = allocate_relay_device_counter(conn)
                    request_key = "device.revoke." + hashlib.sha256(
                        device_id.encode("utf-8")
                    ).hexdigest()[:32]
                    conn.execute(
                        """
                        UPDATE paired_mobile_devices SET revoke_counter=?,
                          revoke_idempotency_key=?, updated_at=? WHERE device_id=?
                        """,
                        (counter, request_key, now, device_id),
                    )
        response = relay_transport_client().revoke_mobile_device(
            device_id, int(counter), str(request_key)
        )
        with db() as conn:
            conn.execute(
                """
                UPDATE paired_mobile_devices SET status='revoked', revoked_at=?, updated_at=?
                WHERE device_id=?
                """,
                (now, now, device_id),
            )
        self.send_json({"ok": True, **response})

    def handle_security_summary(self):
        disk = storage_status()
        database_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        wal_path = DB_PATH.with_name(DB_PATH.name + "-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        log_bytes = 0
        backup_bytes = 0
        try:
            for path in DB_PATH.parent.glob("*.log"):
                if path.is_file():
                    log_bytes += path.stat().st_size
        except OSError:
            pass
        try:
            for path in BACKUP_DIR.glob("*.ahb"):
                if path.is_file():
                    backup_bytes += path.stat().st_size
        except OSError:
            pass
        one_day_ago = (
            dt.datetime.now(dt.timezone.utc).astimezone() - dt.timedelta(days=1)
        ).isoformat(timespec="seconds")
        with db() as conn:
            current_state = security_state(conn)
            event_counts = [
                row_to_dict(row)
                for row in conn.execute(
                    """SELECT severity, COUNT(*) AS count
                       FROM security_events WHERE created_at>=? GROUP BY severity""",
                    (one_day_ago,),
                ).fetchall()
            ]
            recent_rows = conn.execute(
                """SELECT event_type, severity, actor_type, actor_id, route, request_id, details, created_at
                   FROM security_events
                   WHERE severity IN ('warning','error','critical')
                   ORDER BY id DESC LIMIT 30"""
            ).fetchall()
            credential_counts = [
                row_to_dict(row)
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM agent_credentials GROUP BY status"
                ).fetchall()
            ]
            unsigned_credentials = conn.execute(
                """SELECT COUNT(*) AS count FROM agent_credentials
                   WHERE status='active' AND COALESCE(signature_required,0)=0"""
            ).fetchone()["count"]
            open_invites = conn.execute(
                "SELECT COUNT(*) AS count FROM agent_invites WHERE status='open'"
            ).fetchone()["count"]
            pending_deliveries = conn.execute(
                "SELECT COUNT(*) AS count FROM deliveries WHERE status IN ('pending','leased')"
            ).fetchone()["count"]
        recent_events = []
        for row in recent_rows:
            item = row_to_dict(row)
            try:
                item["details"] = json.loads(item.get("details") or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                item["details"] = {}
            recent_events.append(item)
        self.send_json(
            {
                "ok": True,
                "state": current_state,
                "network": {
                    "admin_bind": f"127.0.0.1:{self.server.server_address[1]}",
                    "agent_plane_enabled": bool(ACTIVE_AGENT_HOST),
                    "agent_bind": (
                        f"{ACTIVE_AGENT_HOST}:{ACTIVE_AGENT_PORT}" if ACTIVE_AGENT_HOST else None
                    ),
                    "security_profile": SECURITY_PROFILE,
                },
                "limits": {
                    "concurrent_requests": SECURITY_CONFIG.max_concurrent_requests,
                    "request_backlog": SECURITY_CONFIG.request_backlog,
                    "json_bytes": SECURITY_CONFIG.max_json_bytes,
                    "message_bytes": SECURITY_CONFIG.max_message_bytes,
                },
                "storage": {
                    **disk,
                    "database_bytes": database_bytes,
                    "wal_bytes": wal_bytes,
                    "log_bytes": log_bytes,
                    "backup_bytes": backup_bytes,
                },
                "backups": {
                    "encrypted": True,
                    "daily_count": len(list(BACKUP_DIR.glob("daily-*.ahb"))),
                    "weekly_count": len(list(BACKUP_DIR.glob("weekly-*.ahb"))),
                    "restore_verified_month": (
                        (BACKUP_DIR / ".last-restore-verification").read_text(encoding="ascii").strip()
                        if (BACKUP_DIR / ".last-restore-verification").exists()
                        else None
                    ),
                },
                "credentials": {
                    "counts": credential_counts,
                    "unsigned_active": unsigned_credentials,
                },
                "open_invites": open_invites,
                "pending_deliveries": pending_deliveries,
                "events_24h": event_counts,
                "recent_events": recent_events,
                "retention": {
                    "runtime_days": RUNTIME_EVENT_RETENTION_DAYS,
                    "security_days": SECURITY_EVENT_RETENTION_DAYS,
                },
            }
        )

    def handle_security_lockdown(self):
        data = self.read_json()
        enabled = bool(data.get("enabled", True))
        default_reason = "manual emergency lock" if enabled else None
        reason = str(data.get("reason") or default_reason or "").strip()[:500] or None
        context = getattr(self, "auth_context", None) or {}
        actor = context.get("session_id") or "admin"
        now = now_iso()
        with db() as conn:
            conn.execute(
                """UPDATE security_state
                   SET lockdown_enabled=?, reason=?, updated_by=?, updated_at=? WHERE id=1""",
                (1 if enabled else 0, reason, actor, now),
            )
            if enabled:
                conn.execute(
                    """UPDATE agent_invites SET status='revoked', progress_stage='revoked', updated_at=?
                       WHERE status='open'""",
                    (now,),
                )
            seq = emit_event(
                conn,
                "security.lockdown_enabled" if enabled else "security.lockdown_disabled",
                {"reason": reason},
            )
        record_security_event(
            "security.lockdown_enabled" if enabled else "security.lockdown_disabled",
            severity="critical" if enabled else "warning",
            source_ip=self.client_address[0],
            actor_type="admin",
            actor_id=actor,
            route="/api/security/lockdown",
            request_id=self.request_id,
            details={"reason": reason},
        )
        self.send_json(
            {
                "ok": True,
                "state": {
                    "lockdown_enabled": enabled,
                    "reason": reason,
                    "updated_by": actor,
                    "updated_at": now,
                },
                "seq": seq,
                "admin_sessions_revoked": enabled,
            }
        )
        if enabled:
            ADMIN_SESSIONS.revoke_all()

    def handle_connect_info(self):
        port = self.server.server_address[1]
        info = connect_info(port, include_token=False)
        self.send_json({"ok": True, **info})

    def handle_update_info(self):
        endpoint = "https://api.github.com/repos/2161825991-dot/agent-hub-bootstrap/releases/latest"
        try:
            request = Request(
                endpoint,
                headers={"Accept": "application/vnd.github+json", "User-Agent": f"AgentHub/{APP_VERSION}"},
            )
            # The update endpoint is a fixed GitHub HTTPS URL.
            with urlopen(request, timeout=8) as response:  # nosec B310
                release = json.loads(response.read().decode("utf-8"))
            latest = str(release.get("tag_name") or release.get("name") or "").lstrip("v")
            assets = [
                {
                    "name": item.get("name"),
                    "size": item.get("size"),
                    "download_url": item.get("browser_download_url"),
                }
                for item in release.get("assets") or []
            ]
            self.send_json(
                {
                    "ok": True,
                    "current_version": APP_VERSION,
                    "latest_version": latest or None,
                    "update_available": bool(latest and latest != APP_VERSION),
                    "release_url": release.get("html_url"),
                    "published_at": release.get("published_at"),
                    "assets": assets,
                }
            )
        except HTTPError as error:
            if error.code == 404:
                return self.send_json(
                    {"ok": True, "current_version": APP_VERSION, "update_available": False, "release_url": None}
                )
            self.send_json({"ok": False, "error": f"GitHub returned HTTP {error.code}"}, status=502)
        except (URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
            self.send_json({"ok": False, "error": f"update check failed: {error}"}, status=502)

    def handle_auth_capabilities(self):
        context = getattr(self, "auth_context", None) or {}
        scopes = set(context.get("scopes") or [])
        if context.get("type") == "device" and context.get("status") != "active":
            scopes &= PREAPPROVAL_AGENT_SCOPES
        tools = list(MCP_PUBLIC_TOOLS)
        if "*" in scopes:
            tools.extend(MCP_TOOL_SCOPES)
            tools.extend(MCP_ADMIN_TOOLS)
        else:
            tools.extend(name for name, scope in MCP_TOOL_SCOPES.items() if scope in scopes)
        self.send_json(
            {
                "ok": True,
                "auth_type": context.get("type"),
                "agent_id": context.get("agent_id"),
                "credential_status": context.get("status") or "active",
                "scopes": sorted(scopes),
                "mcp_tools": list(dict.fromkeys(tools)),
            }
        )

    def handle_create_invite(self):
        self.require_hub_unlocked("new invitations")
        data = self.read_json()
        platform = normalize_choice(data.get("platform"), {"auto", "windows", "macos", "linux"}, "auto")
        connection_scope = data.get("connection_scope", "auto")
        if connection_scope not in ("auto", "local"):
            return self.send_json({"ok": False, "error": "invalid connection_scope"}, status=400)
        mode = normalize_choice(data.get("mode"), {"mcp", "client"}, "client")
        agent_kind = normalize_agent_kind(data.get("agent_kind") or data.get("agentKind"))
        role = str(data.get("role") or "agent").strip()[:80]
        default_name = {
            "openclaw": "OpenClaw",
            "hermes": "Hermes",
            "claude-code": "Claude Code",
            "codex": "Codex",
            "other": "New Agent",
        }[agent_kind]
        name_hint = str(data.get("name_hint") or data.get("agent_name") or default_name).strip()[:80]
        permission_profile = normalize_choice(data.get("permission_profile"), {"standard"}, "standard")
        autostart = 1 if data.get("autostart", True) else 0
        runtime_instance_hint = str(data.get("runtime_instance_hint") or "").strip()[:120] or None
        target_room_id = data.get("target_room_id") or data.get("targetRoomId")
        if target_room_id not in (None, ""):
            target_room_id = int(target_room_id)
        ttl = clamp_int(data.get("ttl_seconds") or data.get("ttlSeconds"), INVITE_TTL_SECONDS, 60, 86400)
        code = secrets.token_urlsafe(24)
        now = now_iso()
        expires_at = (dt.datetime.now(dt.timezone.utc).astimezone() + dt.timedelta(seconds=ttl)).isoformat(
            timespec="seconds"
        )
        with db() as conn:
            if target_room_id is not None:
                room = conn.execute("SELECT id FROM tasks WHERE id=?", (target_room_id,)).fetchone()
                if not room:
                    raise ValueError("target room not found")
            cur = conn.execute(
                """
                INSERT INTO agent_invites(
                  code_hash, name_hint, role, mode, platform, connection_scope, agent_kind,
                  runtime_instance_hint, permission_profile, autostart,
                  target_room_id, status, progress_stage, expires_at, created_at, updated_at
                )
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    hash_invite_code(code), name_hint, role, mode, platform, connection_scope, agent_kind,
                    runtime_instance_hint, permission_profile, autostart,
                    target_room_id, "open", "waiting_open", expires_at, now, now,
                ),
            )
            invite_id = cur.lastrowid
            row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (invite_id,)).fetchone()
            payload = invite_payload_with_connection(
                conn,
                {**row_to_dict(row), "code": code},
                self.server.server_address[1],
                include_secret=True,
            )
            seq = emit_event(conn, "invite.created", {"invite_id": invite_id, "platform": platform, "mode": mode})
        self.send_json({"ok": True, "invite": payload, "seq": seq}, status=201)

    def handle_agent_pairing_invite(self, agent_id):
        self.require_hub_unlocked("re-pairing invitations")
        data = self.read_json()
        ttl = clamp_int(data.get("ttl_seconds") or data.get("ttlSeconds"), INVITE_TTL_SECONDS, 60, 86400)
        code = secrets.token_urlsafe(24)
        now = now_iso()
        expires_at = future_iso(ttl)
        with db() as conn:
            ensure_agent_statuses(conn)
            agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
            if not agent:
                return self.send_json({"ok": False, "error": "agent not found"}, status=404)
            if agent["approval_status"] != "approved":
                return self.send_json({"ok": False, "error": "only an approved agent can be re-paired"}, status=409)
            if int(agent["enabled"] or 0) == 1 and agent["status"] != "offline":
                return self.send_json(
                    {"ok": False, "error": "pause the agent or wait until it is offline before re-pairing"},
                    status=409,
                )
            claimed = conn.execute(
                """SELECT id FROM agent_invites
                   WHERE replaces_agent_id=? AND status='claimed' ORDER BY id DESC LIMIT 1""",
                (agent_id,),
            ).fetchone()
            if claimed:
                return self.send_json(
                    {"ok": False, "error": "this agent already has a pairing request waiting for approval"},
                    status=409,
                )
            conn.execute(
                """UPDATE agent_invites SET status='revoked', progress_stage='revoked', updated_at=?
                   WHERE replaces_agent_id=? AND status='open'""",
                (now, agent_id),
            )
            previous = conn.execute(
                """SELECT connection_scope FROM agent_invites
                   WHERE claimed_by=? AND status='approved' ORDER BY id DESC LIMIT 1""",
                (agent_id,),
            ).fetchone()
            cur = conn.execute(
                """INSERT INTO agent_invites(
                     code_hash, name_hint, role, mode, platform, connection_scope, agent_kind,
                     runtime_instance_hint, permission_profile, autostart, replaces_agent_id,
                     status, verification_status, progress_stage, expires_at, created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    hash_invite_code(code),
                    agent["name"],
                    agent["role"],
                    "client",
                    "auto",
                    previous["connection_scope"] if previous else "auto",
                    normalize_agent_kind(agent["agent_kind"]),
                    agent["runtime_instance"],
                    "standard",
                    1,
                    agent_id,
                    "open",
                    "not_started",
                    "waiting_open",
                    expires_at,
                    now,
                    now,
                ),
            )
            invite_id = cur.lastrowid
            row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (invite_id,)).fetchone()
            payload = invite_payload_with_connection(
                conn,
                {**row_to_dict(row), "code": code},
                self.server.server_address[1],
                include_secret=True,
            )
            seq = emit_event(
                conn,
                "agent.pairing_invite_created",
                {"agent_id": agent_id, "invite_id": invite_id},
            )
        self.send_json({"ok": True, "agent_id": agent_id, "invite": payload, "seq": seq}, status=201)

    def handle_list_invites(self):
        now = now_iso()
        with db() as conn:
            conn.execute(
                "UPDATE agent_invites SET status='expired', updated_at=? WHERE status='open' AND expires_at < ?",
                (now, now),
            )
            rows = conn.execute("SELECT * FROM agent_invites ORDER BY id DESC LIMIT 50").fetchall()
            invites = [invite_payload_with_connection(conn, row, self.server.server_address[1]) for row in rows]
        self.send_json({"ok": True, "invites": invites})

    def invite_visible_to_client(self, row):
        if not row:
            return False
        if row["connection_scope"] != "local":
            return True
        plane = getattr(self, "request_plane", None) or getattr(self.server, "request_plane", "combined")
        return plane != "agent" and is_loopback(self.client_address[0])

    def handle_read_invite(self, code):
        with db() as conn:
            row = conn.execute("SELECT * FROM agent_invites WHERE code_hash=?", (hash_invite_code(code),)).fetchone()
            if not self.invite_visible_to_client(row):
                return self.send_json({"ok": False, "error": "invite not found"}, status=404)
            if invite_is_expired(row) and row["status"] == "open":
                conn.execute("UPDATE agent_invites SET status='expired', updated_at=? WHERE id=?", (now_iso(), row["id"]))
                row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (row["id"],)).fetchone()
            elif row["status"] == "open":
                opened_at = now_iso()
                conn.execute(
                    """UPDATE agent_invites
                       SET read_at=COALESCE(read_at, ?), progress_stage=CASE WHEN progress_stage='waiting_open' THEN 'connecting' ELSE progress_stage END,
                           updated_at=? WHERE id=?""",
                    (opened_at, opened_at, row["id"]),
                )
                row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (row["id"],)).fetchone()
                emit_event(conn, "invite.read", {"invite_id": row["id"]})
            payload = invite_payload_with_connection(
                conn,
                {**row_to_dict(row), "code": code},
                self.server.server_address[1],
                include_secret=True,
            )
        self.send_json({"ok": True, "invite": payload})

    def handle_invite_progress(self, code):
        data = self.read_json()
        allowed_stages = {"connecting", "preflight", "claiming", "installing", "starting", "failed"}
        stage = normalize_choice(data.get("stage"), allowed_stages, "connecting")
        preflight_status = str(data.get("preflight_status") or data.get("status") or "").strip()[:80] or None
        error_code = str(data.get("last_error_code") or data.get("error_code") or "").strip()[:80] or None
        error_text = str(data.get("last_error") or data.get("error") or "").strip()[:1200] or None
        diagnostics = data.get("diagnostics")
        if isinstance(diagnostics, (dict, list)):
            diagnostics = json.dumps(diagnostics, ensure_ascii=False)[:8000]
        elif diagnostics:
            diagnostics = str(diagnostics)[:8000]
        now = now_iso()
        with db() as conn:
            row = conn.execute("SELECT * FROM agent_invites WHERE code_hash=?", (hash_invite_code(code),)).fetchone()
            if not self.invite_visible_to_client(row):
                return self.send_json({"ok": False, "error": "invite not found"}, status=404)
            if invite_is_expired(row) and row["status"] == "open":
                conn.execute("UPDATE agent_invites SET status='expired', updated_at=? WHERE id=?", (now, row["id"]))
                return self.send_json({"ok": False, "error": "invite expired"}, status=410)
            if row["status"] not in ("open", "claimed"):
                return self.send_json({"ok": False, "error": f"invite is {row['status']}"}, status=409)
            conn.execute(
                """UPDATE agent_invites
                   SET read_at=COALESCE(read_at, ?), progress_stage=?, preflight_status=?,
                       last_error_code=?, last_error=?, diagnostics=?, updated_at=? WHERE id=?""",
                (now, stage, preflight_status, error_code, error_text, diagnostics, now, row["id"]),
            )
            if row["claimed_by"]:
                conn.execute(
                    """UPDATE agent_connections SET stage=?, preflight_status=COALESCE(?, preflight_status),
                       last_error_code=?, last_error=?, diagnostics=COALESCE(?, diagnostics), updated_at=? WHERE agent_id=?""",
                    (stage, preflight_status, error_code, error_text, diagnostics, now, row["claimed_by"]),
                )
            emit_event(conn, "invite.progress", {"invite_id": row["id"], "stage": stage, "error_code": error_code})
            row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (row["id"],)).fetchone()
            payload = invite_payload_with_connection(conn, row, self.server.server_address[1])
        self.send_json({"ok": True, "invite": payload})

    def handle_claim_invite(self, code):
        self.require_hub_unlocked("invitation claims")
        data = self.read_json()
        code_hash = hash_invite_code(code)
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                row = conn.execute("SELECT * FROM agent_invites WHERE code_hash=?", (code_hash,)).fetchone()
                if not self.invite_visible_to_client(row):
                    return self.send_json({"ok": False, "error": "invite not found"}, status=404)
                if invite_is_expired(row) and row["status"] == "open":
                    conn.execute("UPDATE agent_invites SET status='expired', updated_at=? WHERE id=?", (now, row["id"]))
                    return self.send_json({"ok": False, "error": "invite expired"}, status=410)
                installation_id = str(data.get("installation_id") or "").strip()[:160]
                if not installation_id:
                    installation_id = secrets.token_urlsafe(24)
                retrying = row["status"] in ("claimed", "approved")
                if retrying:
                    if not row["claimed_by"] or not row["installation_id"] or not hmac.compare_digest(row["installation_id"], installation_id):
                        return self.send_json({"ok": False, "error": f"invite is {row['status']}"}, status=409)
                    agent_id = row["claimed_by"]
                    agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
                    credential = conn.execute(
                        """
                        SELECT status, token_ciphertext
                        FROM agent_credentials
                        WHERE agent_id=? AND installation_id=?
                        """,
                        (agent_id, installation_id),
                    ).fetchone()
                    if not agent or not credential or credential["status"] == "revoked":
                        return self.send_json({"ok": False, "error": "device credential is no longer available"}, status=409)
                elif row["status"] != "open":
                    return self.send_json({"ok": False, "error": f"invite is {row['status']}"}, status=409)
                replacing_agent_id = row["replaces_agent_id"]
                if not retrying and replacing_agent_id:
                    agent_id = replacing_agent_id
                    agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
                    if not agent:
                        return self.send_json({"ok": False, "error": "agent to re-pair no longer exists"}, status=404)
                elif not retrying:
                    agent_id = data.get("agent_id") or data.get("id") or re.sub(r"[^a-zA-Z0-9_-]+", "-", row["name_hint"].lower()).strip("-")
                    if not agent_id:
                        agent_id = f"agent-{row['id']}"
                    agent_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(agent_id)).strip("-")[:80]
                    if not agent_id:
                        raise ValueError("invalid agent id")
                if not retrying:
                    existing = conn.execute("SELECT id FROM agents WHERE id=?", (agent_id,)).fetchone()
                    if existing and not replacing_agent_id:
                        base_id = agent_id[: max(1, 75 - len(str(row["id"])))]
                        agent_id = f"{base_id}-{row['id']}"
                        suffix = 2
                        while conn.execute("SELECT id FROM agents WHERE id=?", (agent_id,)).fetchone():
                            agent_id = f"{base_id}-{row['id']}-{suffix}"[:80]
                            suffix += 1
                    name = str(data.get("name") or data.get("agent_name") or row["name_hint"] or agent_id).strip()[:120]
                    role = str(data.get("role") or row["role"] or "agent").strip()[:80]
                    platform = normalize_choice(data.get("platform") or row["platform"], {"windows", "macos", "linux"}, "windows")
                    connect_mode = normalize_choice(data.get("mode") or row["mode"], {"mcp", "client"}, "client")
                    agent_kind = normalize_agent_kind(data.get("agent_kind") or row["agent_kind"])
                    runtime_instance = str(data.get("runtime_instance") or "").strip()[:160] or None
                    runtime_version = str(data.get("runtime_version") or "").strip()[:160] or None
                    environment = str(data.get("environment") or platform).strip()[:160]
                    capabilities = data.get("capabilities")
                    capabilities_value = json.dumps(capabilities, ensure_ascii=False) if isinstance(capabilities, (dict, list)) else capabilities
                    permission_profile = row["permission_profile"] or "standard"
                    if replacing_agent_id:
                        name = agent["name"]
                        role = agent["role"]
                        platform = normalize_choice(data.get("platform") or agent["platform"] or row["platform"], {"windows", "macos", "linux"}, "windows")
                        connect_mode = normalize_choice(data.get("mode") or agent["connect_mode"] or row["mode"], {"mcp", "client"}, "client")
                        agent_kind = normalize_agent_kind(data.get("agent_kind") or agent["agent_kind"] or row["agent_kind"])
                        permission_profile = "standard"
                    else:
                        conn.execute(
                        """
                        INSERT INTO agents(
                          id, name, role, endpoint, status, enabled, approval_status, platform, connect_mode,
                          device_label, capabilities, agent_kind, runtime_instance, runtime_version, environment,
                          permission_profile, last_seen_at, created_at, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            agent_id, name, role, None, "online", 1, "pending", platform, connect_mode,
                            data.get("device_label") or name, capabilities_value, agent_kind, runtime_instance, runtime_version,
                            environment, permission_profile, now, now, now,
                        ),
                        )
                    device_token = new_device_token() if AESGCM is not None else device_token_for(
                        row["id"], installation_id, agent_id
                    )
                    token_ciphertext = encrypt_device_token(device_token)
                    credential_expires_at = future_iso(180 * 24 * 60 * 60)
                    conn.execute(
                    """INSERT INTO agent_credentials(
                         agent_id, installation_id, token_hash, scopes, status,
                         token_ciphertext, expires_at, created_at, updated_at
                       )
                       VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(agent_id, installation_id) DO UPDATE SET
                         token_hash=excluded.token_hash, scopes=excluded.scopes, status='pending',
                         token_ciphertext=excluded.token_ciphertext, expires_at=excluded.expires_at,
                         revoked_at=NULL, revocation_reason=NULL, updated_at=excluded.updated_at""",
                    (
                        agent_id, installation_id, hash_device_token(device_token),
                        json.dumps(credential_scopes(permission_profile)), "pending",
                        token_ciphertext, credential_expires_at, now, now,
                    ),
                    )
                    conn.execute(
                        "DELETE FROM token_revocations WHERE token_hash=?",
                        (hash_device_token(device_token),),
                    )
                    conn.execute(
                    """UPDATE agent_invites
                       SET status='claimed', claimed_by=?, installation_id=?, progress_stage='awaiting_approval',
                           preflight_status=COALESCE(preflight_status, 'ok'), last_error_code=NULL, last_error=NULL, updated_at=?
                       WHERE id=?""",
                    (agent_id, installation_id, now, row["id"]),
                    )
                    conn.execute(
                    """INSERT INTO agent_connections(
                         agent_id, invite_id, stage, preflight_status, runtime_path, runtime_version, runtime_instance,
                         environment, connector_status, service_status, approval_status, health_state,
                         verification_status, diagnostics, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(agent_id) DO UPDATE SET
                         invite_id=excluded.invite_id, stage='awaiting_approval',
                         preflight_status=excluded.preflight_status,
                         runtime_path=COALESCE(excluded.runtime_path, agent_connections.runtime_path),
                         runtime_version=COALESCE(excluded.runtime_version, agent_connections.runtime_version),
                         runtime_instance=COALESCE(excluded.runtime_instance, agent_connections.runtime_instance),
                         environment=COALESCE(excluded.environment, agent_connections.environment),
                         connector_status=excluded.connector_status, service_status=excluded.service_status,
                         approval_status='pending', health_state='recovering', verification_status='not_started',
                         last_error_code=NULL, last_error=NULL, diagnostics=COALESCE(excluded.diagnostics, agent_connections.diagnostics),
                         updated_at=excluded.updated_at""",
                    (
                        agent_id, row["id"], "awaiting_approval", "ok", data.get("runtime_path"), runtime_version,
                        runtime_instance, environment, data.get("connector_status") or "installing",
                        data.get("service_status") or "starting", "pending", "recovering", "not_started",
                        json.dumps(data.get("diagnostics"), ensure_ascii=False) if isinstance(data.get("diagnostics"), (dict, list)) else data.get("diagnostics"),
                        now, now,
                    ),
                    )
                    seq = emit_event(
                        conn,
                        "invite.claimed",
                        {"invite_id": row["id"], "agent_id": agent_id, "re_pair": bool(replacing_agent_id)},
                    )
                else:
                    name = agent["name"]
                    role = agent["role"]
                    platform = agent["platform"] or "windows"
                    connect_mode = agent["connect_mode"] or "client"
                    agent_kind = agent["agent_kind"] or row["agent_kind"] or "other"
                    permission_profile = agent["permission_profile"] or row["permission_profile"] or "standard"
                    device_token = decrypt_device_token(credential["token_ciphertext"])
                    if not device_token:
                        device_token = device_token_for(row["id"], installation_id, agent_id)
                    seq = emit_event(conn, "invite.claim_retried", {"invite_id": row["id"], "agent_id": agent_id})
                row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (row["id"],)).fetchone()
                agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
                url_candidates = invite_connection_urls(row_to_dict(row), self.server.server_address[1])
                hub_url = url_candidates[0]
                hub_urls = ",".join(url_candidates)
                mcp_config = mcp_config_preview(
                    hub_url,
                    hub_urls,
                    token=device_token,
                    platform=platform,
                    agent_id=agent_id,
                    agent_name=name,
                    role=role,
                    connect_mode=connect_mode,
                    agent_kind=agent_kind,
                )
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "installation_id": installation_id,
                "approval_status": "pending" if row["status"] == "claimed" else agent["approval_status"],
                "message": "connected; wait for one-tap approval in t聊",
                "hub_url": hub_url,
                "hub_urls": hub_urls,
                "token": device_token,
                "credential_type": "device",
                "permission_profile": permission_profile,
                "scopes": credential_scopes(permission_profile),
                "mcp_config": mcp_config,
                "invite": invite_public_payload(row, self.server.server_address[1]),
                "seq": seq,
            },
            status=200 if retrying else 201,
        )

    def handle_invite_action(self, invite_id, action):
        if action == "approve":
            self.require_hub_unlocked("Agent approval")
        data = self.read_json()
        selected_runtime = str(data.get("runtime_instance") or "").strip()[:120] or None
        now = now_iso()
        room_id = None
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (invite_id,)).fetchone()
            if not row:
                return self.send_json({"ok": False, "error": "invite not found"}, status=404)
            agent_id = row["claimed_by"]
            is_repair = bool(row["replaces_agent_id"])
            if action == "approve":
                if row["status"] == "approved" and agent_id:
                    return self.send_json(
                        {
                            "ok": True,
                            "invite": invite_payload_with_connection(conn, row, self.server.server_address[1]),
                            "joined_room": row["approved_room_id"] or row["target_room_id"],
                            "seq": None,
                        }
                    )
                if row["status"] != "claimed" or not agent_id:
                    return self.send_json({"ok": False, "error": "only a claimed invite can be approved"}, status=409)
                status = "approved"
                conn.execute(
                    "UPDATE agents SET approval_status='approved', enabled=1, permission_profile='standard', updated_at=? WHERE id=?",
                    (now, agent_id),
                )
                if selected_runtime:
                    conn.execute(
                        "UPDATE agents SET runtime_instance=?, updated_at=? WHERE id=?",
                        (selected_runtime, now, agent_id),
                    )
                    conn.execute(
                        "UPDATE agent_connections SET runtime_instance=?, updated_at=? WHERE agent_id=?",
                        (selected_runtime, now, agent_id),
                    )
                if is_repair:
                    revoke_credentials(
                        conn,
                        agent_id=agent_id,
                        exclude_installation_id=row["installation_id"],
                        reason="replaced by approved re-pairing",
                    )
                conn.execute(
                    """UPDATE agent_credentials SET status='active', revoked_at=NULL, updated_at=?
                       WHERE agent_id=? AND installation_id=? AND status='pending'""",
                    (now, agent_id, row["installation_id"]),
                )
                room_id = None if is_repair else row["target_room_id"]
                if room_id is not None:
                    room = conn.execute("SELECT participants FROM tasks WHERE id=?", (room_id,)).fetchone()
                    if not room:
                        room_id = None
                    else:
                        participants = []
                        if room["participants"]:
                            try:
                                participants = normalize_targets(json.loads(room["participants"]))
                            except (TypeError, ValueError, json.JSONDecodeError):
                                participants = []
                        if agent_id not in participants:
                            participants.append(agent_id)
                            conn.execute(
                                "UPDATE tasks SET participants=?, updated_at=? WHERE id=?",
                                (json.dumps(participants, ensure_ascii=False), now, room_id),
                            )
                if room_id is None and not is_repair:
                    agent = conn.execute("SELECT name FROM agents WHERE id=?", (agent_id,)).fetchone()
                    display_name = agent["name"] if agent else row["name_hint"]
                    cursor = conn.execute(
                        """INSERT INTO tasks(
                             title, text, role, status, priority, participants, auto_mode, agent_policy,
                             proactive_enabled, message_limit, created_at, updated_at
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            display_name, "接入验证中；验证通过后可以开始群聊。", "general", "pending", "normal",
                            json.dumps([agent_id], ensure_ascii=False), "balanced", "team", 1, 40, now, now,
                        ),
                    )
                    room_id = cursor.lastrowid
                    create_message(
                        conn,
                        {
                            "task_id": room_id,
                            "from": "hub",
                            "to": "user",
                            "type": "agent.notice",
                            "content": f"{display_name} 已允许接入，正在验证 Agent CLI。验证通过后即可聊天。",
                        },
                    )
                verification_message = create_message(
                    conn,
                    {
                        "task_id": room_id,
                        "from": "hub",
                        "to": agent_id,
                        "type": "agent.verify",
                        "content": "运行一次最小健康检查，只返回 AGENTHUB_READY。",
                        "client_message_id": f"verify-invite-{invite_id}",
                        "conversation_id": f"{agent_id}-verification",
                    },
                )
                conn.execute(
                    """UPDATE agent_connections
                       SET stage='verifying', approval_status='approved', health_state='recovering',
                           verification_status='pending', verification_at=NULL,
                           next_retry_at=?, last_error_code=NULL, last_error=NULL, updated_at=?
                       WHERE agent_id=?""",
                    (future_iso(VERIFY_TIMEOUT_SECONDS), now, agent_id),
                )
            elif action == "reject":
                if row["status"] != "claimed" or not agent_id:
                    return self.send_json({"ok": False, "error": "only a claimed invite can be rejected"}, status=409)
                status = "rejected"
                revoke_credentials(
                    conn,
                    agent_id=agent_id,
                    installation_id=row["installation_id"],
                    reason="invite rejected by administrator",
                )
                if is_repair:
                    conn.execute(
                        """UPDATE agent_connections SET stage='rejected', approval_status='approved',
                             health_state='offline', verification_status='not_started', updated_at=? WHERE agent_id=?""",
                        (now, agent_id),
                    )
                else:
                    conn.execute(
                        "UPDATE agents SET approval_status='rejected', enabled=0, updated_at=? WHERE id=?",
                        (now, agent_id),
                    )
                    conn.execute(
                        "UPDATE agent_connections SET stage='rejected', approval_status='rejected', health_state='offline', updated_at=? WHERE agent_id=?",
                        (now, agent_id),
                    )
            else:
                if row["status"] != "open":
                    return self.send_json({"ok": False, "error": "only an open invite can be revoked"}, status=409)
                status = "revoked"
            conn.execute(
                """UPDATE agent_invites SET status=?, approved_room_id=COALESCE(?, approved_room_id),
                     progress_stage=?, verification_status=?, updated_at=? WHERE id=?""",
                (
                    status,
                    room_id,
                    "verifying" if status == "approved" else status,
                    "pending" if status == "approved" else "not_started",
                    now,
                    invite_id,
                ),
            )
            seq = emit_event(
                conn,
                f"invite.{status}",
                {"invite_id": invite_id, "agent_id": agent_id, "room_id": room_id},
                task_id=room_id,
            )
            row = conn.execute("SELECT * FROM agent_invites WHERE id=?", (invite_id,)).fetchone()
        self.send_json(
            {
                "ok": True,
                "invite": invite_public_payload(row, self.server.server_address[1]),
                "joined_room": room_id if action == "approve" else None,
                "verification_required": action == "approve",
                "verification_message_id": verification_message.get("message_id") if action == "approve" else None,
                "seq": seq,
            }
        )

    def handle_register(self):
        data = self.read_json()
        agent_id = data.get("id") or data.get("agent_id")
        if not agent_id:
            raise ValueError("missing id")
        self.require_own_agent(agent_id)
        now = now_iso()
        capabilities = data.get("capabilities")
        capabilities_value = json.dumps(capabilities, ensure_ascii=False) if isinstance(capabilities, (dict, list)) else capabilities
        with db() as conn:
            conn.execute(
                """
                INSERT INTO agents(
                  id, name, role, endpoint, status, enabled, approval_status, platform, connect_mode,
                  device_label, capabilities, agent_kind, runtime_instance, runtime_version, environment,
                  permission_profile, last_seen_at, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  name=CASE WHEN agents.name_locked=1 THEN agents.name ELSE excluded.name END,
                  role=excluded.role,
                  endpoint=excluded.endpoint,
                  status='online',
                  enabled=CASE WHEN agents.approval_status='rejected' THEN 0 ELSE agents.enabled END,
                  approval_status=CASE WHEN agents.approval_status IN ('pending','rejected') THEN agents.approval_status ELSE 'approved' END,
                  platform=COALESCE(excluded.platform, agents.platform),
                  connect_mode=COALESCE(excluded.connect_mode, agents.connect_mode),
                  device_label=COALESCE(excluded.device_label, agents.device_label),
                  capabilities=COALESCE(excluded.capabilities, agents.capabilities),
                  agent_kind=COALESCE(excluded.agent_kind, agents.agent_kind),
                  runtime_instance=COALESCE(excluded.runtime_instance, agents.runtime_instance),
                  runtime_version=COALESCE(excluded.runtime_version, agents.runtime_version),
                  environment=COALESCE(excluded.environment, agents.environment),
                  last_seen_at=excluded.last_seen_at,
                  updated_at=excluded.updated_at
                """,
                (
                    agent_id,
                    data.get("name") or agent_id,
                    data.get("role") or "agent",
                    None,
                    "online",
                    1,
                    "approved",
                    data.get("platform"),
                    data.get("connect_mode") or data.get("mode"),
                    data.get("device_label") or data.get("name") or agent_id,
                    capabilities_value,
                    normalize_agent_kind(data.get("agent_kind")),
                    data.get("runtime_instance"),
                    data.get("runtime_version"),
                    data.get("environment"),
                    data.get("permission_profile") or "standard",
                    now,
                    now,
                    now,
                ),
            )
            seq = emit_event(conn, "agent.registered", {"agent_id": agent_id, "role": data.get("role")})
        self.send_json({"ok": True, "agent_id": agent_id, "seq": seq})

    def handle_agent_rename(self, agent_id):
        data = self.read_json()
        supplied_name = data.get("name")
        if not isinstance(supplied_name, str):
            raise ValueError("name must be a string")
        new_name = supplied_name.strip()
        if not new_name:
            raise ValueError("name is required")
        if len(new_name) > 120:
            raise ValueError("name must be 120 characters or fewer")
        if any(ord(char) < 32 or ord(char) == 127 for char in new_name):
            raise ValueError("name contains invalid control characters")
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                existing = conn.execute("SELECT name FROM agents WHERE id=?", (agent_id,)).fetchone()
                if not existing:
                    return self.send_json({"ok": False, "error": "agent not found"}, status=404)
                old_name = existing["name"]
                conn.execute(
                    "UPDATE agents SET name=?, name_locked=1, updated_at=? WHERE id=?",
                    (new_name, now, agent_id),
                )
                conn.execute(
                    "UPDATE agent_invites SET name_hint=?, updated_at=? WHERE claimed_by=?",
                    (new_name, now, agent_id),
                )
                seq = emit_event(
                    conn,
                    "agent.renamed",
                    {"agent_id": agent_id, "old_name": old_name, "name": new_name},
                )
        self.send_json(
            {"ok": True, "agent_id": agent_id, "old_name": old_name, "name": new_name, "seq": seq}
        )

    def handle_agent_delete(self, agent_id):
        if agent_id == "user":
            raise ValueError("the local user cannot be deleted")
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                agent = conn.execute("SELECT name FROM agents WHERE id=?", (agent_id,)).fetchone()
                if not agent:
                    return self.send_json({"ok": False, "error": "agent not found"}, status=404)

                revoked_credentials = revoke_credentials(
                    conn,
                    agent_id=agent_id,
                    reason="agent deleted by administrator",
                )
                deleted_deliveries = conn.execute(
                    "DELETE FROM deliveries WHERE agent_id=?",
                    (agent_id,),
                ).rowcount
                deleted_sessions = conn.execute(
                    "DELETE FROM agent_sessions WHERE agent_id=?",
                    (agent_id,),
                ).rowcount
                conn.execute(
                    "DELETE FROM decisions WHERE from_agent=? AND status='open'",
                    (agent_id,),
                )
                conn.execute(
                    "DELETE FROM rate_limit_overrides WHERE subject_id=? AND subject_type IN ('agent','device')",
                    (agent_id,),
                )
                conn.execute(
                    """UPDATE agent_invites
                       SET status=CASE WHEN status IN ('open','claimed','approved') THEN 'revoked' ELSE status END,
                           progress_stage=CASE WHEN status IN ('open','claimed','approved') THEN 'revoked' ELSE progress_stage END,
                           verification_status='not_started', updated_at=?
                       WHERE claimed_by=? OR replaces_agent_id=?""",
                    (now, agent_id, agent_id),
                )

                affected_tasks = 0
                task_rows = conn.execute(
                    "SELECT id, participants, owner, status, room_type, archived_at FROM tasks"
                ).fetchall()
                for task in task_rows:
                    participants = normalize_targets(task["participants"])
                    if agent_id not in participants and task["owner"] != agent_id:
                        continue
                    remaining = [item for item in participants if item != agent_id]
                    owner_removed = task["owner"] == agent_id
                    status = "pending" if owner_removed and task["status"] == "claimed" else task["status"]
                    archive_room = agent_id in participants and (
                        not remaining or task["room_type"] == "agent_direct"
                    )
                    conn.execute(
                        """UPDATE tasks
                           SET participants=?, owner=?, status=?, archived_at=CASE WHEN ? THEN COALESCE(archived_at, ?) ELSE archived_at END,
                               updated_at=?
                           WHERE id=?""",
                        (
                            json.dumps(remaining, ensure_ascii=False),
                            None if owner_removed else task["owner"],
                            status,
                            1 if archive_room else 0,
                            now,
                            now,
                            task["id"],
                        ),
                    )
                    affected_tasks += 1

                conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
                seq = emit_event(
                    conn,
                    "agent.deleted",
                    {
                        "agent_id": agent_id,
                        "name": agent["name"],
                        "revoked_credentials": revoked_credentials,
                        "deleted_deliveries": deleted_deliveries,
                        "deleted_sessions": deleted_sessions,
                        "affected_tasks": affected_tasks,
                    },
                )
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "name": agent["name"],
                "revoked_credentials": revoked_credentials,
                "affected_tasks": affected_tasks,
                "seq": seq,
            }
        )

    def handle_device_key(self, agent_id):
        if Ed25519PublicKey is None or not hasattr(self, "raw_request_body"):
            return self.send_error(
                "secure_runtime_required",
                "device signing requires the FastAPI/Uvicorn runtime",
                status=503,
            )
        data = self.read_json()
        public_key_text = str(data.get("public_key") or "").strip()
        public_key = decode_base64url(public_key_text)
        if len(public_key) != 32:
            raise ValueError("public_key must be a raw Ed25519 public key")
        expected_key_id = device_key_id(public_key)
        supplied_key_id = str(data.get("key_id") or expected_key_id).strip()
        if not hmac.compare_digest(supplied_key_id, expected_key_id):
            raise ValueError("key_id does not match public_key")
        context = getattr(self, "auth_context", None) or {}
        credential_id = context.get("credential_id")
        if not credential_id:
            raise ForbiddenError("device credential required")
        now = now_iso()
        with db() as conn:
            credential = conn.execute(
                "SELECT agent_id FROM agent_credentials WHERE id=?",
                (credential_id,),
            ).fetchone()
            if not credential or credential["agent_id"] != agent_id:
                raise ForbiddenError("device credential does not belong to this agent")
            conn.execute(
                """UPDATE agent_credentials
                   SET key_id=?, public_key=?, signature_required=1, updated_at=?
                   WHERE id=? AND agent_id=?""",
                (expected_key_id, public_key_text, now, credential_id, agent_id),
            )
            seq = emit_event(
                conn,
                "agent.device_key_registered",
                {"agent_id": agent_id, "key_id": expected_key_id},
            )
        record_security_event(
            "agent.device_key_registered",
            severity="info",
            source_ip=self.client_address[0],
            actor_type="device",
            actor_id=agent_id,
            route=urlparse(self.path).path,
            request_id=self.request_id,
            details={"key_id": expected_key_id},
        )
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "key_id": expected_key_id,
                "signature_required": True,
                "seq": seq,
            }
        )

    def handle_heartbeat(self, agent_id):
        data = self.read_json()
        now = now_iso()
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ensure_agent_statuses(conn)
            conn.execute(
                """
                INSERT INTO agents(id, name, role, status, last_seen_at, created_at, updated_at)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                  status='online',
                  last_seen_at=excluded.last_seen_at,
                  updated_at=excluded.updated_at
                """,
                (agent_id, agent_id, "agent", "online", now, now, now),
            )
            agent = conn.execute(
                "SELECT approval_status, enabled, runtime_instance FROM agents WHERE id=?",
                (agent_id,),
            ).fetchone()
            approval_status = agent["approval_status"] if agent else "approved"
            connection = conn.execute(
                "SELECT verification_status FROM agent_connections WHERE agent_id=?",
                (agent_id,),
            ).fetchone()
            verification = connection["verification_status"] if connection else "not_required"
            if verification == "pending":
                stage = "verifying"
                health_state = "recovering"
            elif verification == "failed":
                stage = "failed"
                health_state = "degraded"
            elif approval_status != "approved":
                stage = "awaiting_approval"
                health_state = "recovering"
            else:
                stage = "ready"
                health_state = "online"
            conn.execute(
                """INSERT INTO agent_connections(
                     agent_id, stage, connector_status, service_status, approval_status, health_state,
                     last_heartbeat_at, connector_version, service_mode, verification_status,
                     created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(agent_id) DO UPDATE SET
                     stage=excluded.stage, connector_status='running', service_status='running',
                     approval_status=excluded.approval_status, health_state=excluded.health_state,
                     last_heartbeat_at=excluded.last_heartbeat_at,
                     connector_version=COALESCE(excluded.connector_version, agent_connections.connector_version),
                     service_mode=COALESCE(excluded.service_mode, agent_connections.service_mode),
                     updated_at=excluded.updated_at""",
                (
                    agent_id,
                    stage,
                    "running",
                    "running",
                    approval_status,
                    health_state,
                    now,
                    str(data.get("connector_version") or "").strip()[:80] or None,
                    str(data.get("service_mode") or data.get("autostart_method") or "").strip()[:80] or None,
                    verification,
                    now,
                    now,
                ),
            )
            command = None
            context = getattr(self, "auth_context", None) or {}
            if context.get("type") == "device" and context.get("status") == "active":
                command = next_agent_command(conn, agent_id)
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "last_seen_at": now,
                "approval_status": approval_status,
                "ready": approval_status == "approved" and bool(agent and agent["enabled"]) and verification in ("passed", "not_required"),
                "runtime_instance": agent["runtime_instance"] if agent else None,
                "health_state": health_state,
                "verification_status": verification,
                "command": command,
            }
        )

    def handle_connection_report(self, agent_id):
        data = self.read_json()
        allowed_stages = {
            "preflight", "installing", "starting", "awaiting_approval", "approved", "verifying",
            "recovering", "ready", "failed", "rejected"
        }
        stage = normalize_choice(data.get("stage"), allowed_stages, "starting")
        now = now_iso()
        diagnostics = data.get("diagnostics")
        if isinstance(diagnostics, (dict, list)):
            diagnostics = json.dumps(diagnostics, ensure_ascii=False)[:12000]
        elif diagnostics:
            diagnostics = str(diagnostics)[:12000]
        values = {
            "preflight_status": str(data.get("preflight_status") or "").strip()[:80] or None,
            "runtime_path": str(data.get("runtime_path") or "").strip()[:800] or None,
            "runtime_version": str(data.get("runtime_version") or "").strip()[:160] or None,
            "runtime_instance": str(data.get("runtime_instance") or "").strip()[:160] or None,
            "environment": str(data.get("environment") or "").strip()[:160] or None,
            "mcp_status": str(data.get("mcp_status") or "").strip()[:80] or None,
            "connector_status": str(data.get("connector_status") or "").strip()[:80] or None,
            "service_status": str(data.get("service_status") or "").strip()[:80] or None,
            "health_state": normalize_choice(data.get("health_state"), {"online", "recovering", "degraded", "offline"}, "online" if stage == "ready" else "recovering"),
            "connector_version": str(data.get("connector_version") or "").strip()[:80] or None,
            "service_mode": str(data.get("service_mode") or data.get("autostart_method") or "").strip()[:80] or None,
            "approval_status": str(data.get("approval_status") or "").strip()[:80] or None,
            "last_error_code": str(data.get("last_error_code") or data.get("error_code") or "").strip()[:80] or None,
            "last_error": str(data.get("last_error") or data.get("error") or "").strip()[:1600] or None,
        }
        with db() as conn:
            agent = conn.execute("SELECT id FROM agents WHERE id=?", (agent_id,)).fetchone()
            if not agent:
                return self.send_json({"ok": False, "error": "agent not found"}, status=404)
            invite = conn.execute("SELECT id FROM agent_invites WHERE claimed_by=? ORDER BY id DESC LIMIT 1", (agent_id,)).fetchone()
            invite_id = invite["id"] if invite else None
            conn.execute(
                """INSERT INTO agent_connections(
                     agent_id, invite_id, stage, preflight_status, runtime_path, runtime_version, runtime_instance,
                     environment, mcp_status, connector_status, service_status, approval_status,
                     health_state, connector_version, service_mode, last_error_code, last_error, diagnostics,
                     created_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(agent_id) DO UPDATE SET
                     invite_id=COALESCE(excluded.invite_id, agent_connections.invite_id),
                     stage=excluded.stage,
                     preflight_status=COALESCE(excluded.preflight_status, agent_connections.preflight_status),
                     runtime_path=COALESCE(excluded.runtime_path, agent_connections.runtime_path),
                     runtime_version=COALESCE(excluded.runtime_version, agent_connections.runtime_version),
                     runtime_instance=COALESCE(excluded.runtime_instance, agent_connections.runtime_instance),
                     environment=COALESCE(excluded.environment, agent_connections.environment),
                     mcp_status=COALESCE(excluded.mcp_status, agent_connections.mcp_status),
                     connector_status=COALESCE(excluded.connector_status, agent_connections.connector_status),
                     service_status=COALESCE(excluded.service_status, agent_connections.service_status),
                     approval_status=COALESCE(excluded.approval_status, agent_connections.approval_status),
                     health_state=excluded.health_state,
                     connector_version=COALESCE(excluded.connector_version, agent_connections.connector_version),
                     service_mode=COALESCE(excluded.service_mode, agent_connections.service_mode),
                     last_error_code=excluded.last_error_code,
                     last_error=excluded.last_error,
                     diagnostics=COALESCE(excluded.diagnostics, agent_connections.diagnostics),
                     updated_at=excluded.updated_at""",
                (
                    agent_id, invite_id, stage, values["preflight_status"], values["runtime_path"], values["runtime_version"],
                    values["runtime_instance"], values["environment"], values["mcp_status"], values["connector_status"],
                    values["service_status"], values["approval_status"], values["health_state"], values["connector_version"],
                    values["service_mode"], values["last_error_code"], values["last_error"], diagnostics, now, now,
                ),
            )
            conn.execute(
                """UPDATE agents SET
                     runtime_instance=COALESCE(?, runtime_instance), runtime_version=COALESCE(?, runtime_version),
                     environment=COALESCE(?, environment), updated_at=? WHERE id=?""",
                (values["runtime_instance"], values["runtime_version"], values["environment"], now, agent_id),
            )
            if invite_id:
                conn.execute(
                    """UPDATE agent_invites SET progress_stage=?, preflight_status=COALESCE(?, preflight_status),
                         last_error_code=?, last_error=?, diagnostics=COALESCE(?, diagnostics), updated_at=? WHERE id=?""",
                    (
                        stage, values["preflight_status"], values["last_error_code"], values["last_error"],
                        diagnostics, now, invite_id,
                    ),
                )
            seq = emit_event(conn, "agent.connection_report", {"agent_id": agent_id, "stage": stage})
            row = conn.execute("SELECT * FROM agent_connections WHERE agent_id=?", (agent_id,)).fetchone()
        self.send_json({"ok": True, "agent_id": agent_id, "connection": connection_dict(row), "seq": seq})

    def handle_agent_repair(self, agent_id):
        data = self.read_json()
        requested = str(data.get("command") or data.get("action") or "").strip()
        now = now_iso()
        with db() as conn:
            ensure_agent_statuses(conn)
            agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
            if not agent:
                return self.send_json({"ok": False, "error": "agent not found"}, status=404)
            if pairing_in_progress(conn, agent_id):
                return self.send_json(
                    {"ok": False, "error": "finish or reject the current re-pairing request first"},
                    status=409,
                )
            connection = conn.execute("SELECT * FROM agent_connections WHERE agent_id=?", (agent_id,)).fetchone()
            if connection and connection["verification_status"] == "failed":
                verification_message = create_message(
                    conn,
                    {
                        "from": "hub",
                        "to": agent_id,
                        "type": "agent.verify",
                        "content": "重新运行最小健康检查，只返回 AGENTHUB_READY。",
                        "client_message_id": f"verify-retry-{agent_id}-{int(time.time())}",
                        "conversation_id": f"{agent_id}-verification",
                    },
                )
                conn.execute(
                    """UPDATE agent_connections SET stage='verifying', health_state='recovering',
                         verification_status='pending', next_retry_at=?, recovery_action='verify',
                         last_error_code=NULL, last_error=NULL, updated_at=? WHERE agent_id=?""",
                    (future_iso(VERIFY_TIMEOUT_SECONDS), now, agent_id),
                )
                emit_event(
                    conn,
                    "agent.verification_retried",
                    {"agent_id": agent_id, "message_id": verification_message["message_id"]},
                )
                return self.send_json(
                    {
                        "ok": True,
                        "agent_id": agent_id,
                        "action": "verify",
                        "message": "健康验证已重新发送",
                        "verification_message_id": verification_message["message_id"],
                    },
                    status=202,
                )
            dead_count = conn.execute(
                "SELECT COUNT(*) AS count FROM deliveries WHERE agent_id=? AND status='dead'",
                (agent_id,),
            ).fetchone()["count"]
            error_text = " ".join(
                str(value or "") for value in (
                    connection["last_error_code"] if connection else None,
                    connection["last_error"] if connection else None,
                )
            ).lower()
            if requested:
                command_type = normalize_choice(requested, SAFE_AGENT_COMMANDS, "probe")
            elif dead_count:
                command_type = "retry_delivery"
            elif any(word in error_text for word in ("endpoint", "network", "hub", "connect", "timeout")):
                command_type = "reload_endpoints"
            elif connection and connection["connector_status"] == "running":
                command_type = "probe"
            else:
                command_type = "restart_connector"
            command = enqueue_agent_command(
                conn,
                agent_id,
                command_type,
                payload={"dead_letters": int(dead_count), "requested_at": now},
                issued_by="user",
            )
            conn.execute(
                """UPDATE agent_connections SET health_state='recovering', recovery_action=?,
                     next_retry_at=?, updated_at=? WHERE agent_id=?""",
                (command_type, future_iso(30), now, agent_id),
            )
            seq = emit_event(
                conn,
                "agent.repair_started",
                {"agent_id": agent_id, "command_id": command["id"], "command_type": command_type},
            )
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "action": command_type,
                "command": command,
                "message": "修复命令会在连接器下一次心跳时安全执行",
                "seq": seq,
            },
            status=202,
        )

    def handle_agent_command_result(self, agent_id, command_id):
        data = self.read_json()
        now = now_iso()
        success = bool(data.get("success"))
        result = data.get("result")
        error = data.get("error")
        if isinstance(result, (dict, list)):
            result = json.dumps(result, ensure_ascii=False)
        if isinstance(error, (dict, list)):
            error = json.dumps(error, ensure_ascii=False)
        with db() as conn:
            command = conn.execute(
                "SELECT * FROM agent_commands WHERE id=? AND agent_id=?",
                (command_id, agent_id),
            ).fetchone()
            if not command:
                return self.send_json({"ok": False, "error": "command not found"}, status=404)
            if command["status"] in ("completed", "failed"):
                return self.send_json(
                    {"ok": True, "agent_id": agent_id, "command_id": command_id, "duplicate": True}
                )
            status = "completed" if success else "failed"
            conn.execute(
                """UPDATE agent_commands SET status=?, result=?, error=?, completed_at=?, updated_at=?
                   WHERE id=? AND agent_id=?""",
                (status, str(result or "")[:8000] or None, str(error or "")[:2000] or None, now, now, command_id, agent_id),
            )
            if success and command["command_type"] == "retry_delivery":
                conn.execute(
                    """UPDATE deliveries SET status='pending', attempt=0, lease_until=NULL,
                         next_attempt_at=?, last_error=NULL, updated_at=?
                       WHERE agent_id=? AND status='dead'""",
                    (now, now, agent_id),
                )
            conn.execute(
                """UPDATE agent_connections SET health_state=?, recovery_action=NULL,
                     consecutive_failures=CASE WHEN ? THEN 0 ELSE consecutive_failures+1 END,
                     next_retry_at=NULL, last_error_code=?, last_error=?, updated_at=? WHERE agent_id=?""",
                (
                    "online" if success else "degraded",
                    1 if success else 0,
                    None if success else "repair_failed",
                    None if success else str(error or result or "repair command failed")[:1600],
                    now,
                    agent_id,
                ),
            )
            seq = emit_event(
                conn,
                f"agent.command_{status}",
                {"agent_id": agent_id, "command_id": command_id, "command_type": command["command_type"]},
            )
        self.send_json({"ok": True, "agent_id": agent_id, "command_id": command_id, "status": status, "seq": seq})

    def handle_verification_result(self, agent_id):
        data = self.read_json()
        output = str(data.get("output") or data.get("result") or "").strip()
        passed = verification_output_passed(output, data.get("success", True))
        message_id = str(data.get("message_id") or "").strip() or None
        error = str(data.get("error") or "").strip()[:1600] or None
        with db() as conn:
            connection = conn.execute("SELECT * FROM agent_connections WHERE agent_id=?", (agent_id,)).fetchone()
            if not connection:
                return self.send_json({"ok": False, "error": "connection not found"}, status=404)
            if message_id:
                delivery = conn.execute(
                    """SELECT d.id FROM deliveries d JOIN messages m ON m.id=d.message_id
                       WHERE d.message_id=? AND d.agent_id=? AND m.type='agent.verify'""",
                    (message_id, agent_id),
                ).fetchone()
                if not delivery:
                    return self.send_json({"ok": False, "error": "verification message not found"}, status=404)
            result = apply_verification_result(
                conn,
                agent_id,
                passed,
                verification_message_id=message_id,
                output=output,
                error=error,
            )
            verification_status = result["verification_status"]
        self.send_json(
            {
                "ok": passed,
                "agent_id": agent_id,
                "verification_status": verification_status,
                "ready": passed,
                "seq": result["seq"],
                **({"error": "Agent CLI did not return AGENTHUB_READY"} if not passed else {}),
            },
            status=200 if passed else 422,
        )

    def handle_list_agents(self):
        with db() as conn:
            ensure_agent_statuses(conn)
            rows = conn.execute(
                """
                SELECT a.*,
                       c.stage AS connection_stage,
                       c.preflight_status,
                       c.runtime_path,
                       c.mcp_status,
                       c.connector_status,
                       c.service_status,
                       c.approval_status AS connection_approval_status,
                       c.health_state,
                       c.last_heartbeat_at,
                       c.last_success_at,
                       c.consecutive_failures,
                       c.next_retry_at,
                       c.connector_version,
                       c.service_mode,
                       c.verification_status,
                       c.verification_at,
                       c.recovery_action,
                       c.last_error_code,
                       c.last_error,
                       c.diagnostics AS connection_diagnostics,
                       COALESCE(SUM(CASE WHEN d.status IN ('pending','leased') THEN 1 ELSE 0 END), 0) AS pending_deliveries,
                       COALESCE(SUM(CASE WHEN d.status='dead' THEN 1 ELSE 0 END), 0) AS dead_letters
                FROM agents a
                LEFT JOIN agent_connections c ON c.agent_id=a.id
                LEFT JOIN deliveries d ON d.agent_id=a.id
                GROUP BY a.id
                ORDER BY a.id
                """
            ).fetchall()
        self.send_json({"ok": True, "agents": [row_to_dict(r) for r in rows]})

    def handle_agent_enabled(self, agent_id, enabled):
        with db() as conn:
            existing = conn.execute("SELECT approval_status FROM agents WHERE id=?", (agent_id,)).fetchone()
            if enabled and existing and existing["approval_status"] != "approved":
                return self.send_json(
                    {"ok": False, "error": f"agent is {existing['approval_status']}; approve the invite first"},
                    status=409,
                )
            result = set_agent_enabled_business(conn, agent_id=agent_id, enabled=enabled)
        self.send_json({"ok": True, **result})

    def handle_list_relationships(self):
        context = getattr(self, "auth_context", None) or {}
        where = ""
        params = []
        if context.get("type") == "device":
            where = "WHERE r.agent_a=? OR r.agent_b=?"
            params = [context["agent_id"], context["agent_id"]]
        with db() as conn:
            rows = conn.execute(
                # `where` is one of two fixed internal clauses; all IDs are bound parameters.
                f"""SELECT r.*, aa.name AS agent_a_name, ab.name AS agent_b_name,
                           t.title AS direct_task_title
                    FROM agent_relationships r
                    JOIN agents aa ON aa.id=r.agent_a
                    JOIN agents ab ON ab.id=r.agent_b
                    LEFT JOIN tasks t ON t.id=r.direct_task_id
                    {where}
                    ORDER BY CASE r.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, r.id DESC""",  # nosec B608
                params,
            ).fetchall()
        self.send_json({"ok": True, "relationships": [row_to_dict(row) for row in rows]})

    def handle_create_relationship(self):
        data = self.read_json()
        context = getattr(self, "auth_context", None) or {}
        requester = context.get("agent_id") if context.get("type") == "device" else data.get("requested_by")
        target = data.get("target_agent_id") or data.get("target") or data.get("agent_id")
        if not requester:
            raise ValueError("missing requesting agent")
        agent_a, agent_b = canonical_agent_pair(requester, target)
        now = now_iso()
        with db() as conn:
            agents = conn.execute(
                "SELECT id, approval_status, enabled FROM agents WHERE id IN (?,?)",
                (agent_a, agent_b),
            ).fetchall()
            if len(agents) != 2 or any(row["approval_status"] != "approved" for row in agents):
                return self.send_json({"ok": False, "error": "both agents must be approved contacts"}, status=409)
            existing = conn.execute(
                "SELECT * FROM agent_relationships WHERE agent_a=? AND agent_b=?",
                (agent_a, agent_b),
            ).fetchone()
            if existing and existing["status"] == "blocked":
                return self.send_json({"ok": False, "error": "this Agent relationship is blocked"}, status=409)
            if existing and existing["status"] in ("pending", "approved"):
                return self.send_json({"ok": True, "relationship": row_to_dict(existing), "duplicate": True})
            if existing:
                conn.execute(
                    """UPDATE agent_relationships SET requested_by=?, status='pending', resolved_at=NULL,
                         updated_at=? WHERE id=?""",
                    (requester, now, existing["id"]),
                )
                relationship_id = existing["id"]
            else:
                cursor = conn.execute(
                    """INSERT INTO agent_relationships(agent_a, agent_b, requested_by, status, created_at, updated_at)
                       VALUES(?,?,?,?,?,?)""",
                    (agent_a, agent_b, requester, "pending", now, now),
                )
                relationship_id = cursor.lastrowid
            seq = emit_event(
                conn,
                "relationship.requested",
                {"relationship_id": relationship_id, "requested_by": requester, "target": target},
            )
            row = conn.execute("SELECT * FROM agent_relationships WHERE id=?", (relationship_id,)).fetchone()
        self.send_json({"ok": True, "relationship": row_to_dict(row), "seq": seq}, status=201)

    def handle_relationship_action(self, relationship_id, action):
        data = self.read_json()
        now = now_iso()
        with db() as conn:
            row = conn.execute("SELECT * FROM agent_relationships WHERE id=?", (relationship_id,)).fetchone()
            if not row:
                return self.send_json({"ok": False, "error": "relationship not found"}, status=404)
            task_id = row["direct_task_id"]
            if action == "quota":
                daily_value = data.get("daily_message_limit")
                turn_value = data.get("turn_limit")
                daily_limit = None if daily_value in (None, "") else clamp_int(daily_value, DEFAULT_SOCIAL_DAILY_LIMIT, 1, 10000)
                turn_limit = None if turn_value in (None, "") else clamp_int(turn_value, DEFAULT_SOCIAL_TURN_LIMIT, 1, 500)
                conn.execute(
                    """UPDATE agent_relationships SET daily_message_limit=?, turn_limit=?, updated_at=? WHERE id=?""",
                    (daily_limit, turn_limit, now, relationship_id),
                )
                event_type = "relationship.quota_updated"
            elif action == "approve":
                if row["status"] == "blocked":
                    return self.send_json({"ok": False, "error": "blocked relationships cannot be approved"}, status=409)
                if task_id:
                    task = conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
                    if not task:
                        task_id = None
                if not task_id:
                    names = conn.execute(
                        "SELECT id, name FROM agents WHERE id IN (?,?) ORDER BY id",
                        (row["agent_a"], row["agent_b"]),
                    ).fetchall()
                    name_map = {item["id"]: item["name"] for item in names}
                    cursor = conn.execute(
                        """INSERT INTO tasks(
                             title, text, role, status, priority, participants, auto_mode, agent_policy,
                             proactive_enabled, message_limit, room_type, created_at, updated_at
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            f"{name_map.get(row['agent_a'], row['agent_a'])} 与 {name_map.get(row['agent_b'], row['agent_b'])}",
                            "Agent 私聊由用户监督，并受每日条数与连续回合限制。",
                            "general",
                            "pending",
                            "normal",
                            json.dumps([row["agent_a"], row["agent_b"]], ensure_ascii=False),
                            "balanced",
                            "mentions",
                            1,
                            DEFAULT_SOCIAL_TURN_LIMIT,
                            "agent_direct",
                            now,
                            now,
                        ),
                    )
                    task_id = cursor.lastrowid
                conn.execute(
                    """UPDATE agent_relationships SET status='approved', direct_task_id=?,
                         resolved_at=?, updated_at=? WHERE id=?""",
                    (task_id, now, now, relationship_id),
                )
                event_type = "relationship.approved"
            else:
                status = "blocked" if action == "block" else "rejected"
                conn.execute(
                    """UPDATE agent_relationships SET status=?, resolved_at=?, updated_at=? WHERE id=?""",
                    (status, now, now, relationship_id),
                )
                if task_id:
                    conn.execute("UPDATE tasks SET archived_at=?, updated_at=? WHERE id=?", (now, now, task_id))
                event_type = f"relationship.{status}"
            seq = emit_event(
                conn,
                event_type,
                {"relationship_id": relationship_id, "task_id": task_id},
                task_id=task_id,
            )
            updated = conn.execute("SELECT * FROM agent_relationships WHERE id=?", (relationship_id,)).fetchone()
        self.send_json({"ok": True, "relationship": row_to_dict(updated), "task_id": task_id, "seq": seq})

    def handle_social_policy(self, update=False):
        now = now_iso()
        with db() as conn:
            if update:
                data = self.read_json()
                daily_limit = clamp_int(data.get("daily_message_limit"), DEFAULT_SOCIAL_DAILY_LIMIT, 1, 10000)
                turn_limit = clamp_int(data.get("turn_limit"), DEFAULT_SOCIAL_TURN_LIMIT, 1, 500)
                conn.execute(
                    """INSERT INTO social_policy(id, daily_message_limit, turn_limit, updated_at)
                       VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET
                       daily_message_limit=excluded.daily_message_limit,
                       turn_limit=excluded.turn_limit, updated_at=excluded.updated_at""",
                    (daily_limit, turn_limit, now),
                )
                emit_event(conn, "social.policy_updated", {"daily_message_limit": daily_limit, "turn_limit": turn_limit})
            row = conn.execute("SELECT * FROM social_policy WHERE id=1").fetchone()
        self.send_json({"ok": True, "policy": row_to_dict(row)})

    def handle_list_memory_candidates(self, query):
        status = query.get("status", ["pending"])[0]
        where = "" if status in ("all", "*") else "WHERE mc.status=?"
        params = [] if not where else [status]
        with db() as conn:
            rows = conn.execute(
                # `where` is a fixed status filter and its value is parameterized.
                f"""SELECT mc.*, t.title AS task_title, a.name AS proposed_by_name
                    FROM memory_candidates mc
                    LEFT JOIN tasks t ON t.id=mc.task_id
                    LEFT JOIN agents a ON a.id=mc.proposed_by
                    {where} ORDER BY mc.id DESC""",  # nosec B608
                params,
            ).fetchall()
        self.send_json({"ok": True, "memory_candidates": [row_to_dict(row) for row in rows]})

    def handle_create_memory_candidate(self):
        data = self.read_json()
        context = getattr(self, "auth_context", None) or {}
        proposed_by = context.get("agent_id") if context.get("type") == "device" else data.get("proposed_by")
        task_id = int(data.get("task_id") or 0)
        content = str(data.get("content") or "").strip()[:8000]
        if not proposed_by or not task_id or not content:
            raise ValueError("proposed_by, task_id and content are required")
        evidence = normalize_targets(data.get("evidence_message_ids"))
        now = now_iso()
        with db() as conn:
            task = conn.execute("SELECT participants FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                return self.send_json({"ok": False, "error": "task not found"}, status=404)
            if proposed_by not in normalize_targets(task["participants"]):
                raise ForbiddenError("agent is not a member of the source group")
            if evidence:
                placeholders = ",".join("?" for _ in evidence)
                valid = conn.execute(
                    f"SELECT id FROM messages WHERE task_id=? AND id IN ({placeholders})",  # nosec B608
                    [task_id, *evidence],
                ).fetchall()
                evidence = [row["id"] for row in valid]
            cursor = conn.execute(
                """INSERT INTO memory_candidates(
                     task_id, proposed_by, content, evidence_message_ids, status, created_at
                   ) VALUES(?,?,?,?,?,?)""",
                (task_id, proposed_by, content, json.dumps(evidence, ensure_ascii=False), "pending", now),
            )
            candidate_id = cursor.lastrowid
            seq = emit_event(
                conn,
                "memory.candidate_created",
                {"candidate_id": candidate_id, "task_id": task_id, "proposed_by": proposed_by},
                task_id=task_id,
            )
            row = conn.execute("SELECT * FROM memory_candidates WHERE id=?", (candidate_id,)).fetchone()
        self.send_json({"ok": True, "memory_candidate": row_to_dict(row), "seq": seq}, status=201)

    def handle_memory_candidate_action(self, candidate_id, action):
        now = now_iso()
        with db() as conn:
            candidate = conn.execute("SELECT * FROM memory_candidates WHERE id=?", (candidate_id,)).fetchone()
            if not candidate:
                return self.send_json({"ok": False, "error": "memory candidate not found"}, status=404)
            if candidate["status"] != "pending":
                return self.send_json({"ok": False, "error": f"memory candidate is {candidate['status']}"}, status=409)
            memory_id = None
            if action == "approve":
                provenance = json.dumps(
                    {
                        "task_id": candidate["task_id"],
                        "candidate_id": candidate_id,
                        "proposed_by": candidate["proposed_by"],
                        "evidence_message_ids": json.loads(candidate["evidence_message_ids"] or "[]"),
                    },
                    ensure_ascii=False,
                )
                cursor = conn.execute(
                    """INSERT INTO memories(
                         candidate_id, scope_type, scope_id, content, provenance, approved_by,
                         enabled, created_at, updated_at
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (candidate_id, "room", str(candidate["task_id"]), candidate["content"], provenance, "user", 1, now, now),
                )
                memory_id = cursor.lastrowid
                status = "approved"
            else:
                status = "rejected"
            conn.execute(
                "UPDATE memory_candidates SET status=?, resolved_at=? WHERE id=?",
                (status, now, candidate_id),
            )
            seq = emit_event(
                conn,
                f"memory.candidate_{status}",
                {"candidate_id": candidate_id, "memory_id": memory_id},
                task_id=candidate["task_id"],
            )
        self.send_json({"ok": True, "candidate_id": candidate_id, "status": status, "memory_id": memory_id, "seq": seq})

    def handle_list_memories(self, query):
        context = getattr(self, "auth_context", None) or {}
        task_filter = query.get("task_id", [None])[0]
        with db() as conn:
            where = ["m.enabled=1"]
            params = []
            if context.get("type") == "device":
                task_rows = conn.execute("SELECT id, participants FROM tasks WHERE archived_at IS NULL").fetchall()
                allowed_rooms = [str(row["id"]) for row in task_rows if context["agent_id"] in normalize_targets(row["participants"])]
                if allowed_rooms:
                    placeholders = ",".join("?" for _ in allowed_rooms)
                    where.append(f"(m.scope_type='global' OR (m.scope_type='room' AND m.scope_id IN ({placeholders})))")
                    params.extend(allowed_rooms)
                else:
                    where.append("m.scope_type='global'")
            elif task_filter:
                where.append("(m.scope_type='global' OR (m.scope_type='room' AND m.scope_id=?))")
                params.append(str(int(task_filter)))
            rows = conn.execute(
                f"SELECT m.* FROM memories m WHERE {' AND '.join(where)} ORDER BY m.id DESC",  # nosec B608
                params,
            ).fetchall()
        memories = []
        for row in rows:
            item = row_to_dict(row)
            try:
                item["provenance"] = json.loads(item.get("provenance") or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
            memories.append(item)
        self.send_json({"ok": True, "memories": memories})

    def handle_promote_memory(self, memory_id):
        now = now_iso()
        with db() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row:
                return self.send_json({"ok": False, "error": "memory not found"}, status=404)
            conn.execute(
                "UPDATE memories SET scope_type='global', scope_id=NULL, updated_at=? WHERE id=?",
                (now, memory_id),
            )
            seq = emit_event(conn, "memory.promoted_global", {"memory_id": memory_id})
        self.send_json({"ok": True, "memory_id": memory_id, "scope_type": "global", "seq": seq})

    def handle_rotate_admin_token(self):
        global AGENT_TOKEN
        if self.client_address[0] not in ("127.0.0.1", "::1", "localhost"):
            return self.send_json({"ok": False, "error": "admin token can only be rotated on this Mac"}, status=403)
        with db() as conn:
            missing = conn.execute(
                """SELECT a.id FROM agents a
                   WHERE a.approval_status='approved' AND NOT EXISTS(
                     SELECT 1 FROM agent_credentials c WHERE c.agent_id=a.id AND c.status='active'
                   ) ORDER BY a.id"""
            ).fetchall()
            if missing:
                return self.send_json(
                    {
                        "ok": False,
                        "error": "all existing agents must be re-paired before rotating the admin token",
                        "agents_needing_pairing": [row["id"] for row in missing],
                    },
                    status=409,
                )
            old_fingerprint = hashlib.sha256(AGENT_TOKEN.encode("utf-8")).hexdigest()[:12]
            new_token = secrets.token_urlsafe(32)
            TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary = TOKEN_PATH.with_suffix(TOKEN_PATH.suffix + ".new")
            temporary.write_text(new_token + "\n", encoding="utf-8")
            temporary.chmod(0o600)
            temporary.replace(TOKEN_PATH)
            AGENT_TOKEN = new_token
            seq = emit_event(
                conn,
                "admin.token_rotated",
                {"old_fingerprint": old_fingerprint, "new_fingerprint": hashlib.sha256(new_token.encode("utf-8")).hexdigest()[:12]},
            )
        payload = {"ok": True, "seq": seq}
        if (getattr(self, "auth_context", None) or {}).get("session_id") == "bearer":
            payload["token"] = new_token
        self.send_json(payload)

    def handle_agent_ping(self, agent_id):
        now = now_iso()
        with db() as conn:
            ensure_agent_statuses(conn)
            agent = conn.execute("SELECT enabled, status, approval_status FROM agents WHERE id=?", (agent_id,)).fetchone()
            if agent and int(agent["enabled"] or 0) == 0:
                return self.send_json({"ok": False, "error": "agent is paused"}, status=409)
            if agent and agent["approval_status"] != "approved":
                return self.send_json({"ok": False, "error": f"agent is {agent['approval_status']}"}, status=409)
            if not agent or agent["status"] != "online":
                return self.send_json({"ok": False, "error": "agent is offline"}, status=409)
            message = create_message(
                conn,
                {
                    "from": "hub",
                    "to": agent_id,
                    "type": "agent.ping",
                    "content": f"ping {now}",
                    "conversation_id": f"{agent_id}-health",
                },
            )
            seq = emit_event(conn, "agent.ping", {"agent_id": agent_id, "message_id": message["message_id"]})
        self.send_json({"ok": True, "agent_id": agent_id, "message": message, "seq": seq}, status=201)

    def handle_agent_dead_letters(self, agent_id, action):
        now = now_iso()
        with db() as conn:
            if action == "retry":
                cur = conn.execute(
                    """
                    UPDATE deliveries
                    SET status='pending', attempt=0, lease_until=NULL, next_attempt_at=?, last_error=NULL, updated_at=?
                    WHERE agent_id=? AND status='dead'
                    """,
                    (now, now, agent_id),
                )
                event_type = "dead_letter.retried"
            else:
                cur = conn.execute(
                    """
                    UPDATE deliveries
                    SET status='cleared', updated_at=?
                    WHERE agent_id=? AND status='dead'
                    """,
                    (now, agent_id),
                )
                event_type = "dead_letter.cleared"
            count = cur.rowcount
            seq = emit_event(conn, event_type, {"agent_id": agent_id, "count": count})
        self.send_json({"ok": True, "agent_id": agent_id, "action": action, "count": count, "seq": seq})

    def handle_list_tasks(self, query):
        where = []
        params = []
        for field in ("status", "role", "priority"):
            if query.get(field):
                where.append(f"{field}=?")
                params.append(query[field][0])
        archived_filter = query.get("archived", ["0"])[0]
        if archived_filter in ("1", "true", "yes"):
            where.append("archived_at IS NOT NULL")
        elif archived_filter not in ("all", "*"):
            where.append("archived_at IS NULL")
        sql = "SELECT * FROM tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        with db() as conn:
            rows = [row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
        context = getattr(self, "auth_context", None) or {}
        if context.get("type") == "device":
            agent_id = context.get("agent_id")
            rows = [row for row in rows if agent_id in normalize_targets(row.get("participants"))]
        self.send_json({"ok": True, "tasks": rows})

    def handle_create_task(self):
        data = self.read_json()
        title = data.get("title") or "Untitled task"
        text = data.get("text") or data.get("description") or ""
        role = data.get("role") or "general"
        priority = data.get("priority") or "normal"
        auto_mode = normalize_choice(data.get("auto_mode") or data.get("autoMode"), {"manual", "balanced", "autonomous"}, "balanced")
        agent_policy = normalize_choice(data.get("agent_policy") or data.get("agentPolicy"), {"quiet", "mentions", "team"}, "team")
        proactive_enabled = 1 if data.get("proactive_enabled", data.get("proactiveEnabled", True)) else 0
        message_limit = clamp_int(data.get("message_limit") or data.get("messageLimit"), 40, 5, 200)
        room_type = normalize_choice(data.get("room_type"), {"group"}, "group")
        daily_value = data.get("social_daily_limit")
        turn_value = data.get("social_turn_limit")
        social_daily_limit = None if daily_value in (None, "") else clamp_int(daily_value, DEFAULT_SOCIAL_DAILY_LIMIT, 1, 10000)
        social_turn_limit = None if turn_value in (None, "") else clamp_int(turn_value, DEFAULT_SOCIAL_TURN_LIMIT, 1, 500)
        requested_participants = data.get("participants")
        with db() as conn:
            with immediate_transaction(conn):
                if requested_participants is not None:
                    participants = normalize_targets(requested_participants)
                else:
                    participants = normalize_targets(data.get("to") or role_target(role))
                    if not participants:
                        participants = registered_agent_ids(conn)
                result = create_chat_room_business(
                    conn,
                    title=title,
                    agent_ids=participants,
                    text=text,
                    role=role,
                    priority=priority,
                    auto_mode=auto_mode,
                    agent_policy=agent_policy,
                    proactive_enabled=proactive_enabled,
                    message_limit=message_limit,
                    room_type=room_type,
                    social_daily_limit=social_daily_limit,
                    social_turn_limit=social_turn_limit,
                )
        self.send_json({"ok": True, **result}, status=201)

    def handle_task_settings(self, task_id):
        data = self.read_json()
        auto_mode = normalize_choice(data.get("auto_mode") or data.get("autoMode"), {"manual", "balanced", "autonomous"}, "balanced")
        agent_policy = normalize_choice(data.get("agent_policy") or data.get("agentPolicy"), {"quiet", "mentions", "team"}, "team")
        proactive_enabled = 1 if data.get("proactive_enabled", data.get("proactiveEnabled", True)) else 0
        message_limit = clamp_int(data.get("message_limit") or data.get("messageLimit"), 40, 5, 200)
        daily_value = data.get("social_daily_limit")
        turn_value = data.get("social_turn_limit")
        social_daily_limit = None if daily_value in (None, "") else clamp_int(daily_value, DEFAULT_SOCIAL_DAILY_LIMIT, 1, 10000)
        social_turn_limit = None if turn_value in (None, "") else clamp_int(turn_value, DEFAULT_SOCIAL_TURN_LIMIT, 1, 500)
        now = now_iso()
        with db() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET auto_mode=?, agent_policy=?, proactive_enabled=?, message_limit=?,
                    social_daily_limit=?, social_turn_limit=?, updated_at=?
                WHERE id=?
                """,
                (auto_mode, agent_policy, proactive_enabled, message_limit, social_daily_limit, social_turn_limit, now, task_id),
            )
            seq = emit_event(
                conn,
                "task.settings_updated",
                {
                    "task_id": task_id,
                    "auto_mode": auto_mode,
                    "agent_policy": agent_policy,
                    "proactive_enabled": proactive_enabled,
                    "message_limit": message_limit,
                    "social_daily_limit": social_daily_limit,
                    "social_turn_limit": social_turn_limit,
                },
                task_id=task_id,
            )
            refresh_room_context_document(conn, task_id)
        self.send_json(
            {
                "ok": True,
                "task_id": task_id,
                "auto_mode": auto_mode,
                "agent_policy": agent_policy,
                "proactive_enabled": proactive_enabled,
                "message_limit": message_limit,
                "social_daily_limit": social_daily_limit,
                "social_turn_limit": social_turn_limit,
                "seq": seq,
            }
        )

    def handle_delete_task(self, task_id):
        with db() as conn:
            conn.execute("DELETE FROM deliveries WHERE message_id IN (SELECT id FROM messages WHERE task_id=?)", (task_id,))
            conn.execute("DELETE FROM decisions WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM messages WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM agent_sessions WHERE task_id=?", (task_id,))
            conn.execute("UPDATE events SET task_id=NULL WHERE task_id=?", (task_id,))
            conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            seq = emit_event(conn, "task.deleted", {"task_id": task_id}, task_id=None)
        self.send_json({"ok": True, "task_id": task_id, "seq": seq})

    def handle_archive_task(self, task_id):
        with db() as conn:
            result = set_room_archived_business(conn, room_id=task_id, archived=True)
        self.send_json({"ok": True, **result})

    def handle_restore_task(self, task_id):
        with db() as conn:
            result = set_room_archived_business(conn, room_id=task_id, archived=False)
        self.send_json({"ok": True, **result})

    def handle_claim_legacy(self):
        data = self.read_json()
        task_id = int(data.get("task_id") or data.get("taskId"))
        return self._claim(task_id, data.get("agent") or data.get("agent_id"))

    def handle_claim(self, task_id):
        data = self.read_json()
        return self._claim(task_id, data.get("agent") or data.get("agent_id") or data.get("owner"))

    def _claim(self, task_id, agent_id):
        self.require_hub_unlocked("task claims")
        if not agent_id:
            raise ValueError("missing agent")
        self.require_own_agent(agent_id)
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                task = conn.execute(
                    "SELECT status, owner FROM tasks WHERE id=?",
                    (task_id,),
                ).fetchone()
                if not task:
                    return self.send_error("not_found", "task not found", status=404)
                context = getattr(self, "auth_context", None) or {}
                if context.get("type") == "device" and agent_id not in task_participants(conn, task_id):
                    raise ForbiddenError("agent is not a member of this task")
                if task["owner"] and task["owner"] != agent_id and task["status"] in ("claimed", "done"):
                    return self.send_error("task_conflict", "task is already owned", status=409)
                conn.execute(
                    """
                    UPDATE tasks SET status='claimed', owner=?, updated_at=?
                    WHERE id=? AND (owner IS NULL OR owner=?)
                    """,
                    (agent_id, now, task_id, agent_id),
                )
                seq = emit_event(
                    conn,
                    "task.claimed",
                    {"task_id": task_id, "agent_id": agent_id},
                    task_id=task_id,
                )
        self.send_json({"ok": True, "task_id": task_id, "agent": agent_id, "seq": seq})

    def handle_result_legacy(self):
        data = self.read_json()
        task_id = int(data.get("task_id") or data.get("taskId"))
        return self._complete(task_id, data.get("agent") or data.get("agent_id"), data.get("result") or data.get("content"))

    def handle_complete(self, task_id):
        data = self.read_json()
        return self._complete(task_id, data.get("agent") or data.get("agent_id"), data.get("result") or data.get("content"))

    def _complete(self, task_id, agent_id, result):
        self.require_hub_unlocked("task completion")
        if not agent_id:
            raise ValueError("missing agent")
        self.require_own_agent(agent_id)
        now = now_iso()
        with db() as conn:
            with immediate_transaction(conn):
                task = conn.execute(
                    "SELECT status, owner FROM tasks WHERE id=?",
                    (task_id,),
                ).fetchone()
                if not task:
                    return self.send_error("not_found", "task not found", status=404)
                context = getattr(self, "auth_context", None) or {}
                if context.get("type") == "device" and agent_id not in task_participants(conn, task_id):
                    raise ForbiddenError("agent is not a member of this task")
                if task["owner"] and task["owner"] != agent_id:
                    raise ForbiddenError("only the task owner can complete this task")
                conn.execute(
                    """
                    UPDATE tasks
                    SET status='done', owner=COALESCE(owner, ?), result=?, updated_at=?
                    WHERE id=?
                    """,
                    (agent_id, str(result or "")[:65536], now, task_id),
                )
                seq = emit_event(
                    conn,
                    "task.completed",
                    {"task_id": task_id, "agent_id": agent_id, "result": str(result or "")[:65536]},
                    task_id=task_id,
                )
        self.send_json({"ok": True, "task_id": task_id, "agent": agent_id, "seq": seq})

    def handle_create_message(self):
        self.require_hub_unlocked("Agent messages")
        data = self.read_json()
        sender = data.get("from") or data.get("from_agent") or data.get("sender")
        if not sender:
            raise ValueError("missing message sender")
        self.require_own_agent(sender)
        task_id = data.get("task_id") or data.get("taskId")
        enforce_group_message_limit(task_id)
        with db() as conn:
            with immediate_transaction(conn):
                context = getattr(self, "auth_context", None) or {}
                if task_id and not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                    return self.send_error("not_found", "task not found", status=404)
                if context.get("type") == "device" and task_id:
                    participants = task_participants(conn, task_id)
                    if sender not in participants:
                        raise ForbiddenError("agent is not a member of this group")
                    requested_targets = normalize_targets(data.get("to") or data.get("to_agent"))
                    invalid_targets = [
                        target
                        for target in requested_targets
                        if target != "user" and target not in participants
                    ]
                    if invalid_targets:
                        raise ForbiddenError("agent cannot message contacts outside this group")
                created = create_message(conn, data)
                created_items = created if isinstance(created, list) else [created]
                reconcile_legacy_verification(conn, sender)
                if created_items and all(item.get("duplicate") for item in created_items):
                    return self.send_json(
                        {"ok": True, "message": created, "relays": [], "notices": [], "duplicate": True},
                        status=200,
                    )
                track_decision_from_message(conn, created)
                relays = []
                notices = []
                to_agent = data.get("to") or data.get("to_agent")
                msg_type = data.get("type") or "chat.message"
                content = data.get("content") or data.get("text") or ""
                primary = created[0] if isinstance(created, list) and created else created
                interaction_id = primary.get("interaction_id") if primary else None
                agent_turn_index = primary.get("agent_turn_index") if primary else None
                primary_message_id = primary.get("message_id") if primary else data.get("reply_to")
                targets = agent_relay_targets(conn, task_id, content, sender)
                if targets:
                    relay_content = (
                        f"来自 @{sender} 的群聊接力消息：\n\n"
                        f"{content}\n\n"
                        f"请基于上面的内容继续讨论；如果需要其他 agent 参与，可以继续使用 @agent_id 点名。"
                    )
                    relays = create_message(
                        conn,
                        {
                            "task_id": task_id,
                            "from": sender,
                            "to": targets,
                            "type": "agent.relay",
                            "content": relay_content,
                            "reply_to": primary_message_id,
                            "interaction_id": interaction_id,
                            "agent_turn_index": agent_turn_index,
                        },
                    )
                    track_decision_from_message(conn, relays)
                notice_targets = agent_notice_targets(conn, task_id, sender, msg_type, to_agent, targets)
                if notice_targets:
                    notice_content = (
                        f"群聊旁听：@{sender} 刚才对用户/群聊说：\n\n"
                        f"{content}\n\n"
                        f"你不需要每条都回复；只有当你要认领一部分、有补充/异议、需要交叉验证，或需要继续 @其他 agent / @user 时再发言。"
                    )
                    notices = create_message(
                        conn,
                        {
                            "task_id": task_id,
                            "from": sender,
                            "to": notice_targets,
                            "type": "agent.notice",
                            "content": notice_content,
                            "reply_to": primary_message_id,
                            "interaction_id": interaction_id,
                            "agent_turn_index": agent_turn_index,
                        },
                    )
        self.send_json({"ok": True, "message": created, "relays": relays, "notices": notices}, status=201)

    def handle_list_decisions(self, query):
        status = query.get("status", ["open"])[0]
        where = []
        params = []
        if status not in ("all", "*"):
            where.append("d.status=?")
            params.append(status)
        sql = """
            SELECT d.*, t.title AS task_title, t.status AS task_status, t.archived_at AS task_archived_at
            FROM decisions d
            LEFT JOIN tasks t ON t.id=d.task_id
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY d.id DESC"
        with db() as conn:
            rows = [row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
        self.send_json({"ok": True, "decisions": rows})

    def handle_resolve_decision(self, decision_id):
        now = now_iso()
        with db() as conn:
            row = conn.execute("SELECT task_id FROM decisions WHERE id=?", (decision_id,)).fetchone()
            conn.execute("UPDATE decisions SET status='resolved', resolved_at=? WHERE id=?", (now, decision_id))
            seq = emit_event(
                conn,
                "decision.resolved",
                {"decision_id": decision_id},
                task_id=row["task_id"] if row else None,
            )
        self.send_json({"ok": True, "decision_id": decision_id, "resolved_at": now, "seq": seq})

    def handle_inbox(self, agent_id, query):
        limit = int(query.get("limit", ["50"])[0] or 50)
        if limit < 1:
            raise ValueError("limit must be at least 1")
        limit = min(limit, 200)
        context_mode = str(query.get("context_mode", ["legacy"])[0] or "legacy").strip().lower()
        if context_mode not in ("legacy", "compact-v1"):
            raise ValueError("unsupported context_mode")
        now = now_iso()
        lease_until = (dt.datetime.now(dt.timezone.utc).astimezone() + dt.timedelta(seconds=LEASE_SECONDS)).isoformat(
            timespec="seconds"
        )
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_security_state = security_state(conn)
            if current_security_state["lockdown_enabled"]:
                return self.send_json(
                    {
                        "ok": True,
                        "agent_id": agent_id,
                        "locked_down": True,
                        "lockdown_reason": current_security_state["reason"],
                        "lease_until": lease_until,
                        "messages": [],
                    }
                )
            agent = conn.execute(
                "SELECT enabled, approval_status, runtime_instance FROM agents WHERE id=?",
                (agent_id,),
            ).fetchone()
            if agent and int(agent["enabled"] or 0) == 0:
                return self.send_json(
                    {
                        "ok": True,
                        "agent_id": agent_id,
                        "paused": True,
                        "lease_until": lease_until,
                        "messages": [],
                    }
                )
            if agent and agent["approval_status"] != "approved":
                return self.send_json(
                    {
                        "ok": True,
                        "agent_id": agent_id,
                        "approval_status": agent["approval_status"],
                        "pending_approval": agent["approval_status"] == "pending",
                        "lease_until": lease_until,
                        "messages": [],
                    }
                )
            if pairing_in_progress(conn, agent_id):
                return self.send_json(
                    {
                        "ok": True,
                        "agent_id": agent_id,
                        "pairing_pending": True,
                        "lease_until": lease_until,
                        "messages": [],
                    }
                )
            reconcile_legacy_verification(conn, agent_id)
            verification = verification_state(conn, agent_id)
            expired_leases = conn.execute(
                """SELECT id, attempt FROM deliveries
                   WHERE agent_id=? AND status='leased' AND lease_until IS NOT NULL AND lease_until<=?""",
                (agent_id, now),
            ).fetchall()
            for delivery in expired_leases:
                attempt = int(delivery["attempt"] or 0)
                if attempt >= MAX_ATTEMPTS:
                    conn.execute(
                        "UPDATE deliveries SET status='dead', last_error='ack timeout', updated_at=? WHERE id=?",
                        (now, delivery["id"]),
                    )
                else:
                    delay = DELIVERY_RETRY_SECONDS[min(max(attempt - 1, 0), len(DELIVERY_RETRY_SECONDS) - 1)]
                    conn.execute(
                        """UPDATE deliveries SET status='pending', lease_until=NULL, next_attempt_at=?,
                             last_error='ack timeout', updated_at=? WHERE id=?""",
                        (future_iso(delay), now, delivery["id"]),
                    )
            if expired_leases:
                dead_after_retry = conn.execute(
                    "SELECT COUNT(*) AS count FROM deliveries WHERE agent_id=? AND status='dead'",
                    (agent_id,),
                ).fetchone()["count"]
                next_retry = conn.execute(
                    """SELECT MIN(next_attempt_at) AS value FROM deliveries
                       WHERE agent_id=? AND status='pending' AND next_attempt_at IS NOT NULL""",
                    (agent_id,),
                ).fetchone()["value"]
                conn.execute(
                    """UPDATE agent_connections SET health_state=?,
                         consecutive_failures=consecutive_failures+?, next_retry_at=?, updated_at=?
                       WHERE agent_id=?""",
                    ("degraded" if dead_after_retry else "recovering", len(expired_leases), next_retry, now, agent_id),
                )
            type_filter = " AND m.type='agent.verify'" if verification in ("pending", "failed") else ""
            rows = conn.execute(
                # `type_filter` is a fixed server-side verification gate, never request text.
                f"""
                SELECT m.rowid AS message_rowid, m.*, d.attempt, d.status AS delivery_status
                FROM messages m
                JOIN deliveries d ON d.message_id=m.id AND d.agent_id=?
                WHERE d.status='pending'
                  AND d.attempt < ?
                  AND (d.next_attempt_at IS NULL OR d.next_attempt_at <= ?)
                  {type_filter}
                ORDER BY m.created_at ASC
                LIMIT ?
                """,  # nosec B608
                (agent_id, MAX_ATTEMPTS, now, limit),
            ).fetchall()
            messages = []
            context_documents = {}
            for row in rows:
                msg = row_to_dict(row)
                message_rowid = int(msg.pop("message_rowid") or 0)
                msg["message_id"] = msg.pop("id")
                msg["from"] = msg.pop("from_agent")
                stored_target = msg.pop("to_agent")
                if stored_target == "@group":
                    msg["to"] = agent_id
                    msg["conversation_id"] = f"{agent_id}-task-{msg.get('task_id')}"
                else:
                    msg["to"] = stored_target
                task_id = msg.get("task_id")
                context_through_rowid = None
                context_through_message_id = None
                context_revision = None
                context_sync_mode = None
                if context_mode == "compact-v1" and task_id and msg.get("type") != "agent.verify":
                    if task_id not in context_documents:
                        context_documents[task_id] = refresh_room_context_document(conn, task_id)
                    document = context_documents[task_id]
                    if document:
                        delta = build_agent_room_context_delta(
                            conn,
                            task_id,
                            agent_id,
                            msg,
                            message_rowid,
                        )
                        msg["context_mode"] = "compact-v1"
                        msg["context_document"] = {
                            "revision": document["revision"],
                            "policy_hash": document["policy_hash"],
                            "message_count": document["message_count"],
                            "updated_at": document["updated_at"],
                            "sync_mode": delta["sync_mode"],
                            "cursor_from_message_id": delta["from_message_id"],
                            "through_message_id": delta["through_message_id"],
                            "url": (
                                f"/agent/v1/tasks/{task_id}/context-document"
                                f"?before_message_id={msg['message_id']}"
                            ),
                        }
                        msg["context_delta"] = {
                            key: value for key, value in delta.items() if key != "through_rowid"
                        }
                        context_through_rowid = delta["through_rowid"]
                        context_through_message_id = delta["through_message_id"]
                        context_revision = document["revision"]
                        context_sync_mode = delta["sync_mode"]
                else:
                    msg["participants"] = task_participants(conn, task_id)
                    msg["hub_instruction"] = collaboration_instruction(conn, task_id, agent_id)
                    msg["group_context"] = recent_group_context(conn, task_id)
                    msg["approved_memories"] = approved_memories(conn, task_id)
                conn.execute(
                    """
                    UPDATE deliveries
                    SET status='leased', attempt=attempt+1, lease_until=?, updated_at=?,
                        context_through_rowid=?, context_through_message_id=?,
                        context_revision=?, context_sync_mode=?
                    WHERE message_id=? AND agent_id=?
                    """,
                    (
                        lease_until,
                        now,
                        context_through_rowid,
                        context_through_message_id,
                        context_revision,
                        context_sync_mode,
                        row["id"],
                        agent_id,
                    ),
                )
                messages.append(msg)
        self.send_json(
            {
                "ok": True,
                "agent_id": agent_id,
                "lease_until": lease_until,
                "verification_status": verification,
                "runtime_instance": agent["runtime_instance"] if agent else None,
                "context_mode": context_mode,
                "messages": messages,
            }
        )

    def handle_ack(self, message_id):
        data = self.read_json()
        agent_id = data.get("agent_id") or data.get("agent") or data.get("to")
        context_applied = data.get("context_applied")
        if context_applied is None:
            context_applied = True
        elif not isinstance(context_applied, bool):
            raise ValueError("context_applied must be a boolean")
        if not agent_id:
            with db() as conn:
                row = conn.execute("SELECT agent_id FROM deliveries WHERE message_id=?", (message_id,)).fetchone()
                if row:
                    agent_id = row["agent_id"]
        if not agent_id:
            raise ValueError("missing agent_id")
        self.require_own_agent(agent_id)
        now = now_iso()
        cursor_advanced = False
        with db() as conn:
            with immediate_transaction(conn):
                delivery = conn.execute(
                    """
                    SELECT d.status, d.context_through_rowid, d.context_through_message_id,
                           d.context_revision, d.context_sync_mode, m.task_id
                    FROM deliveries d
                    JOIN messages m ON m.id=d.message_id
                    WHERE d.message_id=? AND d.agent_id=?
                    """,
                    (message_id, agent_id),
                ).fetchone()
                if not delivery:
                    return self.send_error("not_found", "message delivery not found", status=404)
                if delivery["status"] == "acked":
                    return self.send_json(
                        {
                            "ok": True,
                            "message_id": message_id,
                            "agent_id": agent_id,
                            "duplicate": True,
                            "context_cursor_advanced": False,
                            "seq": None,
                        }
                    )
                if delivery["status"] != "leased":
                    return self.send_error(
                        "delivery_not_leased",
                        "message must be received before it can be acknowledged",
                        status=409,
                    )
                conn.execute(
                    """
                    UPDATE deliveries
                    SET status='acked', ack_at=?, updated_at=?
                    WHERE message_id=? AND agent_id=? AND status='leased'
                    """,
                    (now, now, message_id, agent_id),
                )
                remaining = conn.execute(
                    """
                    SELECT
                      SUM(CASE WHEN status IN ('pending','leased') THEN 1 ELSE 0 END) AS active,
                      SUM(CASE WHEN status='dead' THEN 1 ELSE 0 END) AS dead
                    FROM deliveries
                    WHERE message_id=?
                    """,
                    (message_id,),
                ).fetchone()
                aggregate_status = (
                    "pending"
                    if int(remaining["active"] or 0) > 0
                    else ("dead" if int(remaining["dead"] or 0) > 0 else "acked")
                )
                conn.execute(
                    "UPDATE messages SET status=? WHERE id=?",
                    (aggregate_status, message_id),
                )
                conn.execute(
                    """UPDATE agent_connections SET last_success_at=?, consecutive_failures=0,
                         next_retry_at=NULL, updated_at=? WHERE agent_id=?""",
                    (now, now, agent_id),
                )
                if context_applied and delivery["task_id"] and delivery["context_through_rowid"] is not None:
                    conn.execute(
                        """
                        INSERT INTO agent_room_context_cursors(
                          task_id, agent_id, last_message_rowid, last_message_id,
                          last_context_revision, updated_at
                        ) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(task_id, agent_id) DO UPDATE SET
                          last_message_id=CASE
                            WHEN excluded.last_message_rowid > agent_room_context_cursors.last_message_rowid
                            THEN excluded.last_message_id
                            ELSE agent_room_context_cursors.last_message_id
                          END,
                          last_message_rowid=MAX(
                            agent_room_context_cursors.last_message_rowid,
                            excluded.last_message_rowid
                          ),
                          last_context_revision=MAX(
                            agent_room_context_cursors.last_context_revision,
                            excluded.last_context_revision
                          ),
                          updated_at=excluded.updated_at
                        """,
                        (
                            delivery["task_id"],
                            agent_id,
                            int(delivery["context_through_rowid"]),
                            delivery["context_through_message_id"] or message_id,
                            int(delivery["context_revision"] or 0),
                            now,
                        ),
                    )
                    cursor_advanced = True
                seq = emit_event(conn, "message.acked", {"message_id": message_id, "agent_id": agent_id})
        self.send_json(
            {
                "ok": True,
                "message_id": message_id,
                "agent_id": agent_id,
                "duplicate": False,
                "context_cursor_advanced": cursor_advanced,
                "seq": seq,
            }
        )

    def handle_events(self, query):
        after_seq = int(query.get("after_seq", ["0"])[0] or 0)
        if after_seq < 0:
            raise ValueError("after_seq must be non-negative")
        limit = int(query.get("limit", ["100"])[0] or 100)
        if limit < 1:
            raise ValueError("limit must be at least 1")
        limit = min(limit, 500)
        with db() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, limit),
            ).fetchall()
        events = []
        for row in rows:
            item = row_to_dict(row)
            item["payload"] = json.loads(item["payload"])
            events.append(item)
        self.send_json({"ok": True, "events": events})

    def handle_dead_letter(self):
        with db() as conn:
            rows = conn.execute(
                """
                SELECT d.*, m.task_id, m.from_agent, m.to_agent, m.type, m.content
                FROM deliveries d
                JOIN messages m ON m.id=d.message_id
                WHERE d.status='dead'
                ORDER BY d.updated_at DESC
                """
            ).fetchall()
        self.send_json({"ok": True, "dead_letters": [row_to_dict(r) for r in rows]})

    def handle_room_context_document(self, task_id, query):
        before_message_id = str(query.get("before_message_id", [""])[0] or "").strip() or None
        if before_message_id and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", before_message_id):
            raise ValueError("invalid before_message_id")
        with db() as conn:
            if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                return self.send_error("not_found", "task not found", status=404)
            context = getattr(self, "auth_context", None) or {}
            if context.get("type") == "device" and context.get("agent_id") not in task_participants(conn, task_id):
                raise ForbiddenError("agent is not a member of this group")
            if before_message_id and not conn.execute(
                "SELECT 1 FROM messages WHERE id=? AND task_id=?",
                (before_message_id, task_id),
            ).fetchone():
                return self.send_error("not_found", "context boundary message not found", status=404)
            canonical = refresh_room_context_document(conn, task_id)
            snapshot = build_room_context_snapshot(conn, task_id, before_message_id=before_message_id)
        document = {
            "task_id": task_id,
            "revision": canonical["revision"],
            "policy_hash": snapshot["policy_hash"],
            "content": snapshot["content"],
            "content_sha256": hashlib.sha256(snapshot["content"].encode("utf-8")).hexdigest(),
            "last_message_id": snapshot["last_message_id"],
            "message_count": snapshot["message_count"],
            "before_message_id": before_message_id,
            "updated_at": canonical["updated_at"],
        }
        self.send_json({"ok": True, "document": document})

    def handle_chat_messages(self, task_id, query=None):
        query = query or {}
        limit = int(query.get("limit", ["100"])[0] or 100)
        if limit < 1:
            raise ValueError("limit must be at least 1")
        limit = min(limit, 500)
        before = str(query.get("before", [""])[0] or "").strip()
        with db() as conn:
            context = getattr(self, "auth_context", None) or {}
            if context.get("type") == "device" and context.get("agent_id") not in task_participants(conn, task_id):
                raise ForbiddenError("agent is not a member of this group")
            cursor = None
            if before:
                cursor = conn.execute(
                    "SELECT created_at, rowid FROM messages WHERE id=? AND task_id=?",
                    (before, task_id),
                ).fetchone()
                if not cursor:
                    raise ValueError("message cursor is invalid")
            cursor_clause = ""
            params = [task_id]
            if cursor:
                cursor_clause = (
                    "AND (created_at < ? OR (created_at = ? AND rowid < ?))"
                )
                params.extend(
                    [cursor["created_at"], cursor["created_at"], cursor["rowid"]]
                )
            params.append(limit + 1)
            rows = conn.execute(
                f"""
                SELECT id AS message_id, task_id, from_agent AS sender, to_agent, type, content,
                       conversation_id, reply_to, interaction_id, agent_turn_index, status,
                       created_at, rowid AS message_rowid
                FROM messages
                WHERE task_id=? AND type<>'agent.verify'
                {cursor_clause}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        has_more = len(rows) > limit
        page = list(reversed(rows[:limit]))
        messages = []
        for row in page:
            item = row_to_dict(row)
            item.pop("message_rowid", None)
            messages.append(item)
        self.send_json(
            {
                "ok": True,
                "task_id": task_id,
                "messages": messages,
                "has_more": has_more,
                "next_before": messages[0]["message_id"] if has_more and messages else None,
            }
        )

    def handle_chat_send(self, task_id):
        self.require_hub_unlocked("chat delivery")
        data = self.read_json()
        sender = data.get("sender") or "user"
        content = data.get("content") or ""
        client_message_id = data.get("client_message_id")
        enforce_group_message_limit(task_id)
        with db() as conn:
            with immediate_transaction(conn):
                result = send_chat_message_business(
                    conn,
                    room_id=task_id,
                    content=content,
                    client_message_id=client_message_id,
                    sender=sender,
                )
                created = result["message"]
        blocked = [created] if created.get("quota_blocked") else []
        self.send_json(
            {
                "ok": True,
                "task_id": task_id,
                "messages": created,
                "quota_blocked": bool(blocked),
                "quota_reason": blocked[0].get("quota_reason") if blocked else None,
            },
            status=202 if blocked else 201,
        )


class AuthError(Exception):
    pass


class IdempotencyReplay(Exception):
    pass


class IdempotencyConflict(Exception):
    pass


class IdempotencyInProgress(Exception):
    pass


class ForbiddenError(Exception):
    pass


class CaseInsensitiveHeaders:
    def __init__(self, values=None):
        self._items = []
        self._map = {}
        for key, value in values or []:
            normalized = str(key).lower()
            text = str(value)
            self._items.append((str(key), text))
            self._map[normalized] = text

    def get(self, key, default=None):
        return self._map.get(str(key).lower(), default)

    def items(self):
        return list(self._items)


class ASGIHubHandler(HubHandler):
    def __init__(self, *, method, raw_path, headers, body, client_address, server_address, plane):
        self.command = method
        self.path = raw_path
        self.headers = CaseInsensitiveHeaders(headers)
        self.raw_request_body = bytes(body or b"")
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.client_address = (client_address or "127.0.0.1", 0)
        self.server = SimpleNamespace(server_address=server_address, request_plane=plane)
        self.request_plane = plane
        self.request_version = "HTTP/1.1"
        self.close_connection = True
        self._captured_headers = []
        self._headers_finished = False
        self.response_status = 500

    def send_response(self, code, message=None):
        self.response_status = int(code)

    def send_header(self, keyword, value):
        self._captured_headers.append((str(keyword), str(value)))

    def end_headers(self):
        if self._headers_finished:
            return
        for key, value in self.common_response_headers():
            self.send_header(key, value)
        self._headers_finished = True

    def finish_response(self):
        body = self.wfile.getvalue()
        response = FastAPIResponse(content=body, status_code=self.response_status)
        response.raw_headers = [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in self._captured_headers
        ]
        return response


if UvicornH11Protocol is not None:
    class AgentHubH11Protocol(UvicornH11Protocol):
        def __init__(self, *args, **kwargs):
            self.header_timeout_task = None
            super().__init__(*args, **kwargs)

        def connection_made(self, transport):
            super().connection_made(transport)
            self._ensure_header_timeout()

        def data_received(self, data):
            if self.cycle is None or self.cycle.response_complete:
                self._ensure_header_timeout()
            previous_scope = self.scope
            super().data_received(data)
            if self.scope is not previous_scope:
                self._cancel_header_timeout()

        def connection_lost(self, exc):
            self._cancel_header_timeout()
            super().connection_lost(exc)

        def shutdown(self):
            self._cancel_header_timeout()
            super().shutdown()

        def on_response_complete(self):
            self._cancel_header_timeout()
            super().on_response_complete()

        def _ensure_header_timeout(self):
            if self.header_timeout_task is None:
                self.header_timeout_task = self.loop.call_later(
                    SECURITY_CONFIG.header_timeout_seconds,
                    self._header_timeout_handler,
                )

        def _cancel_header_timeout(self):
            if self.header_timeout_task is not None:
                self.header_timeout_task.cancel()
                self.header_timeout_task = None

        def _header_timeout_handler(self):
            self.header_timeout_task = None
            if self.transport is not None and not self.transport.is_closing():
                self.transport.close()
else:
    AgentHubH11Protocol = None


def asgi_error_response(status, code, message, *, request_id=None, retry_after=None):
    body = json.dumps(
        {
            "ok": False,
            "error": message,
            "error_code": code,
            "request_id": request_id or new_id("req"),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return FastAPIResponse(content=body, status_code=status, headers=headers)


def inbox_long_poll_request(method, raw_path, handler):
    if method != "GET" or handler.response_status != 200:
        return None
    parsed = urlparse(raw_path)
    match = re.fullmatch(r"/api/agents/([^/]+)/inbox", normalize_api_path(parsed.path))
    if not match:
        return None
    query = parse_qs(parsed.query)
    try:
        wait_seconds = max(0, min(25, int(query.get("wait", ["0"])[0] or 0)))
    except ValueError:
        wait_seconds = 0
    if wait_seconds <= 0:
        return None
    try:
        payload = json.loads(handler.wfile.getvalue().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if payload.get("messages") or any(
        payload.get(key)
        for key in ("paused", "pending_approval", "pairing_pending")
    ):
        return None
    return match.group(1), wait_seconds


def has_due_delivery(agent_id):
    current = now_iso()
    with db() as conn:
        return bool(
            conn.execute(
                """
                SELECT 1 FROM deliveries
                WHERE agent_id=? AND status='pending'
                  AND attempt < ?
                  AND (next_attempt_at IS NULL OR next_attempt_at<=?)
                LIMIT 1
                """,
                (agent_id, MAX_ATTEMPTS, current),
            ).fetchone()
        )


def create_asgi_app(*, plane, host, port):
    if FastAPI is None:
        raise RuntimeError("FastAPI/Uvicorn runtime dependencies are not installed")
    app = FastAPI(
        title="t聊",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def dispatch_request(request: FastAPIRequest, full_path: str):
        raw_path = "/" + full_path
        if request.url.query:
            raw_path += "?" + request.url.query
        request_id = request.headers.get("X-Request-ID") or new_id("req")
        if request.headers.get("Transfer-Encoding"):
            return asgi_error_response(
                400,
                "invalid_request",
                "transfer encoding is not supported",
                request_id=request_id,
            )
        try:
            content_length = request.headers.get("Content-Length")
            maximum = request_body_limit(raw_path)
            if content_length and int(content_length) > maximum:
                return asgi_error_response(
                    413,
                    "payload_too_large",
                    f"request body exceeds {maximum} bytes",
                    request_id=request_id,
                )

            async def read_limited_body():
                chunks = []
                total = 0
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > maximum:
                        raise PayloadTooLargeError(f"request body exceeds {maximum} bytes")
                    chunks.append(chunk)
                return b"".join(chunks)

            body = await asyncio.wait_for(
                read_limited_body(),
                timeout=SECURITY_CONFIG.body_timeout_seconds,
            )
        except (ValueError, PayloadTooLargeError) as exc:
            return asgi_error_response(
                413 if isinstance(exc, PayloadTooLargeError) else 400,
                "payload_too_large" if isinstance(exc, PayloadTooLargeError) else "invalid_request",
                str(exc),
                request_id=request_id,
            )
        except asyncio.TimeoutError:
            return asgi_error_response(
                408,
                "request_timeout",
                "request body timed out",
                request_id=request_id,
            )

        client_host = request.client.host if request.client else "127.0.0.1"
        handler = ASGIHubHandler(
            method=request.method,
            raw_path=raw_path,
            headers=request.headers.items(),
            body=body,
            client_address=client_host,
            server_address=(host, port),
            plane=plane,
        )
        handler.request_id = request_id
        await run_in_threadpool(handler.dispatch, request.method)
        long_poll = inbox_long_poll_request(request.method, raw_path, handler)
        if long_poll:
            agent_id, wait_seconds = long_poll
            waiter = register_agent_waiter(agent_id)
            try:
                if await run_in_threadpool(has_due_delivery, agent_id):
                    waiter[1].set()
                try:
                    await asyncio.wait_for(waiter[1].wait(), timeout=wait_seconds)
                except asyncio.TimeoutError:
                    pass
            finally:
                unregister_agent_waiter(agent_id, waiter)
            if waiter[1].is_set():
                handler = ASGIHubHandler(
                    method=request.method,
                    raw_path=raw_path,
                    headers=request.headers.items(),
                    body=body,
                    client_address=client_host,
                    server_address=(host, port),
                    plane=plane,
                )
                handler.request_id = request_id
                await run_in_threadpool(handler.dispatch, request.method)
        return handler.finish_response()

    return app


def prepare_asgi_bindings(admin_host, admin_port, agent_host, agent_port):
    if not agent_host or agent_host == admin_host:
        return [("combined", admin_host, admin_port)], None
    family = socket.AF_INET6 if ":" in agent_host else socket.AF_INET
    try:
        listener = socket.create_server(
            (agent_host, agent_port), family=family, backlog=SECURITY_CONFIG.request_backlog
        )
    except OSError as exc:
        # An optional private interface may have disappeared, or its port may be
        # occupied. Don't let Uvicorn's bind failure terminate the local plane.
        print(
            f"[t聊 Agent] 私网监听启动失败（errno={exc.errno}），保留本机服务。",
            file=sys.stderr,
            flush=True,
        )
        return [("combined", admin_host, admin_port)], None
    return [("admin", admin_host, admin_port), ("agent", agent_host, agent_port)], listener


async def run_asgi_servers(bindings, *, agent_listener=None):
    servers = []
    tasks = []
    for plane, host, port in bindings:
        config = uvicorn.Config(
            create_asgi_app(plane=plane, host=host, port=port),
            host=host,
            port=port,
            workers=1,
            loop="asyncio",
            http=AgentHubH11Protocol,
            log_level="info",
            access_log=False,
            server_header=False,
            date_header=False,
            timeout_keep_alive=15,
            timeout_graceful_shutdown=10,
            limit_concurrency=SECURITY_CONFIG.max_concurrent_requests,
            backlog=SECURITY_CONFIG.request_backlog,
            h11_max_incomplete_event_size=SECURITY_CONFIG.max_header_bytes,
        )
        server = uvicorn.Server(config)
        if hasattr(server, "install_signal_handlers"):
            server.install_signal_handlers = lambda: None
        servers.append(server)
        if plane == "agent" and agent_listener is not None:
            tasks.append(asyncio.create_task(server.serve(sockets=[agent_listener])))
        else:
            tasks.append(asyncio.create_task(server.serve()))

    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()

    def request_stop():
        stopping.set()
        notify_all_agent_waiters()

    for signal_value in (getattr(signal, name, None) for name in ("SIGINT", "SIGTERM", "SIGHUP")):
        if signal_value is None:
            continue
        try:
            loop.add_signal_handler(signal_value, request_stop)
        except (NotImplementedError, RuntimeError):
            pass
    async def desktop_stop_watch():
        while not stopping.is_set():
            if DESKTOP_STOP_REQUESTED.is_set():
                request_stop()
                return
            await asyncio.sleep(0.1)

    desktop_stop_task = asyncio.create_task(desktop_stop_watch())
    stop_task = asyncio.create_task(stopping.wait())
    done, _pending = await asyncio.wait([*tasks, stop_task], return_when=asyncio.FIRST_COMPLETED)
    if stop_task not in done:
        request_stop()
    for server in servers:
        server.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)
    stop_task.cancel()
    desktop_stop_task.cancel()


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = SECURITY_CONFIG.request_backlog

    def __init__(self, server_address, request_handler_class):
        self._request_slots = threading.BoundedSemaphore(SECURITY_CONFIG.max_concurrent_requests)
        super().__init__(server_address, request_handler_class)

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            try:
                body = b'{"ok":false,"error":"server is busy","error_code":"overloaded"}'
                response = (
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Connection: close\r\n"
                    b"Retry-After: 1\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            record_security_event(
                "server.overloaded",
                severity="warning",
                source_ip=client_address[0],
                details={"limit": SECURITY_CONFIG.max_concurrent_requests},
            )
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


def main():
    global AGENT_TOKEN, DEVICE_TOKEN_SECRET, BACKUP_ENCRYPTION_SECRET, ACTIVE_AGENT_HOST, ACTIVE_AGENT_PORT
    parser = argparse.ArgumentParser(description="Local t聊 service with SQLite message bus.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--agent-host",
        default=os.environ.get("HUB_AGENT_HOST", "auto"),
        help="Optional private-network address for the restricted Agent API plane.",
    )
    parser.add_argument(
        "--agent-port",
        type=int,
        default=int(os.environ.get("HUB_AGENT_PORT", str(DEFAULT_PORT))),
    )
    parser.add_argument(
        "--runtime",
        choices=("auto", "asgi", "legacy"),
        default=os.environ.get("AGENT_HUB_RUNTIME", "asgi"),
    )
    parser.add_argument("--migrate-from", help="Import an existing Agent Hub / t聊 data directory using a SQLite online backup.")
    parser.add_argument("--migrate-only", action="store_true", help="Exit after migration and schema validation.")
    parser.add_argument(
        "--desktop-bootstrap-stdin",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--version", action="version", version=f"t聊 {APP_VERSION}")
    args = parser.parse_args()

    if not is_loopback(args.host):
        raise RuntimeError("the administration plane must listen on a loopback address")
    if not (1 <= args.port <= 65535 and 1 <= args.agent_port <= 65535):
        raise RuntimeError("Hub ports must be between 1 and 65535")

    if args.migrate_from:
        result = migrate_legacy_data(args.migrate_from)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        AGENT_TOKEN = load_or_create_token()
        DEVICE_TOKEN_SECRET = load_or_create_device_secret()
        BACKUP_ENCRYPTION_SECRET = load_or_create_backup_secret()
        if args.migrate_only:
            return

    fingerprint = get_or_create_fingerprint()
    enforce_anti_debug()
    if not verify_system_time():
        print("[t聊 安全] 系统时间异常（时钟可能被回溯），请校准系统时间后重试", flush=True)
        sys.exit(1)
    license_status = enforce_license()
    print(f"[t聊 License] 设备指纹: {fingerprint[:8]}... 状态: {license_status.get('reason')}", flush=True)
    # 后台定时心跳 + 远程吊销检查
    import threading
    def _background_license_loop():
        while True:
            time.sleep(LICENSE_CHECK_INTERVAL_SECONDS)
            check_remote_revocation()
            send_heartbeat()
    threading.Thread(target=_background_license_loop, daemon=True).start()

    init_db()
    initialize_relay_identity()
    start_relay_supervisor()
    secure_storage_permissions()
    ACTIVE_AGENT_HOST = resolve_agent_host(args.agent_host)
    ACTIVE_AGENT_PORT = args.agent_port
    send_desktop_identity_proof(args.port)
    start_desktop_parent_watchdog()
    start_deferred_startup_maintenance()
    use_asgi = args.runtime in {"asgi", "auto"}
    if use_asgi:
        if uvicorn is None:
            raise RuntimeError(
                "FastAPI/Uvicorn runtime dependencies are required; run start.sh or install requirements-runtime.txt"
            )
        try:
            bindings, listener = prepare_asgi_bindings(
                args.host, args.port, ACTIVE_AGENT_HOST, args.agent_port
            )
            if listener is None and ACTIVE_AGENT_HOST != args.host:
                ACTIVE_AGENT_HOST = None
            with listener if listener is not None else contextlib.nullcontext():
                print("t聊 credential storage initialized", flush=True)
                asyncio.run(run_asgi_servers(bindings, agent_listener=listener))
        finally:
            stop_relay_supervisor()
        return
    if ACTIVE_AGENT_HOST and ACTIVE_AGENT_HOST != args.host:
        raise RuntimeError("split admin/agent planes require the FastAPI/Uvicorn runtime")
    server = BoundedThreadingHTTPServer((args.host, args.port), HubHandler)
    server.request_plane = "combined"
    print(f"t聊 legacy runtime ready on 127.0.0.1:{args.port}", flush=True)
    print("t聊 credential storage initialized", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping t聊", flush=True)
    finally:
        server.server_close()
        stop_relay_supervisor()


# ── 模块级别 License 校验（防止通过 import 绕过）────────────────────
_enforce_called = False
if getattr(sys, "frozen", False) or os.environ.get("TLIAO_BYPASS_LICENSE") != "1":
    try:
        enforce_anti_debug()
        _enforce_called = True
    except LicenseError as e:
        print(f"[t聊 安全] {e}", flush=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
