#!/usr/bin/env python3
import collections
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from urllib.parse import urlparse


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ADMIN_COOKIE_NAME = "agenthub_session"


class SecurityError(Exception):
    status = 400
    code = "security_error"

    def __init__(self, message=None, *, retry_after=None):
        super().__init__(message or self.code)
        self.public_message = message or "request rejected"
        self.retry_after = retry_after


class InvalidHostError(SecurityError):
    status = 421
    code = "invalid_host"


class InvalidOriginError(SecurityError):
    status = 403
    code = "invalid_origin"


class PayloadTooLargeError(SecurityError):
    status = 413
    code = "payload_too_large"


class UnsupportedMediaTypeError(SecurityError):
    status = 415
    code = "unsupported_media_type"


class RateLimitError(SecurityError):
    status = 429
    code = "rate_limited"


class RequestTimeoutError(SecurityError):
    status = 408
    code = "request_timeout"


class HubLockedError(SecurityError):
    status = 423
    code = "hub_locked"


class SchemaValidationError(SecurityError):
    status = 400
    code = "invalid_request"


def _env_int(name, default, minimum=1):
    try:
        return max(minimum, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def _split_csv(value):
    return {item.strip().lower().rstrip(".") for item in str(value or "").split(",") if item.strip()}


def _host_only(value):
    raw = str(value or "").strip()
    if not raw:
        return ""
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in raw):
        return ""
    if any(character in raw for character in "/?#@\\,"):
        return ""
    try:
        parsed = urlparse(f"//{raw}")
        host = (parsed.hostname or "").lower().rstrip(".")
        supplied_port = parsed.port
    except (TypeError, ValueError):
        return ""
    if not host or parsed.username is not None or parsed.password is not None:
        return ""

    if raw.startswith("["):
        closing_bracket = raw.find("]")
        if closing_bracket < 0:
            return ""
        suffix = raw[closing_bracket + 1 :]
        if suffix and (not suffix.startswith(":") or not suffix[1:].isdigit()):
            return ""
    elif raw.count(":") > 1:
        return ""
    elif ":" in raw:
        raw_host, raw_port = raw.rsplit(":", 1)
        if not raw_host or not raw_port.isdigit():
            return ""

    if supplied_port is not None and not 1 <= supplied_port <= 65535:
        return ""
    return host


def _host_port(value):
    raw = str(value or "").strip()
    host = _host_only(raw)
    if not host:
        return "", None
    try:
        return host, urlparse(f"//{raw}").port
    except (TypeError, ValueError):
        return "", None


@dataclass(frozen=True)
class SecurityConfig:
    max_url_bytes: int = _env_int("AGENT_HUB_MAX_URL_BYTES", 4096)
    max_header_bytes: int = _env_int("AGENT_HUB_MAX_HEADER_BYTES", 16384)
    max_json_bytes: int = _env_int("AGENT_HUB_MAX_JSON_BYTES", 262144)
    max_message_bytes: int = _env_int("AGENT_HUB_MAX_MESSAGE_BYTES", 65536)
    max_diagnostic_bytes: int = _env_int("AGENT_HUB_MAX_DIAGNOSTIC_BYTES", 16384)
    header_timeout_seconds: int = _env_int("AGENT_HUB_HEADER_TIMEOUT_SECONDS", 5)
    body_timeout_seconds: int = _env_int("AGENT_HUB_BODY_TIMEOUT_SECONDS", 10)
    socket_timeout_seconds: int = _env_int("AGENT_HUB_SOCKET_TIMEOUT_SECONDS", 15)
    max_concurrent_requests: int = _env_int("AGENT_HUB_MAX_CONCURRENT_REQUESTS", 256)
    request_backlog: int = _env_int("AGENT_HUB_REQUEST_BACKLOG", 512)
    session_ttl_seconds: int = _env_int("AGENT_HUB_ADMIN_SESSION_TTL_SECONDS", 43200)
    bootstrap_ttl_seconds: int = _env_int("AGENT_HUB_BOOTSTRAP_TTL_SECONDS", 30)
    rate_limit_enabled: bool = os.environ.get("AGENT_HUB_RATE_LIMIT_DISABLED", "").lower() not in {
        "1",
        "true",
        "yes",
    }

    @property
    def extra_hosts(self):
        return _split_csv(os.environ.get("AGENT_HUB_ALLOWED_HOSTS"))

    @property
    def extra_origins(self):
        return {
            item.strip().lower().rstrip("/")
            for item in str(os.environ.get("AGENT_HUB_ALLOWED_ORIGINS") or "").split(",")
            if item.strip()
        }


CONFIG = SecurityConfig()


def normalize_api_path(path):
    normalized = str(path or "").split("?", 1)[0].rstrip("/") or "/"
    for prefix in ("/admin/v1", "/agent/v1"):
        if normalized == prefix:
            return "/api"
        if normalized.startswith(prefix + "/"):
            return "/api/" + normalized[len(prefix) + 1 :]
    return normalized


class SlidingWindowLimiter:
    def __init__(self, *, clock=None):
        self._events = {}
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic

    def check(self, key, limit, window_seconds=60):
        if not CONFIG.rate_limit_enabled:
            return
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._events.setdefault(key, collections.deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                raise RateLimitError("too many requests", retry_after=retry_after)
            bucket.append(now)
            if len(self._events) > 10000:
                stale = [item for item, values in self._events.items() if not values or values[-1] <= cutoff]
                for item in stale[:2000]:
                    self._events.pop(item, None)


RATE_LIMITER = SlidingWindowLimiter()


class AuthenticationFailureGuard:
    def __init__(
        self,
        *,
        threshold=5,
        failure_window_seconds=600,
        base_ban_seconds=5,
        max_ban_seconds=900,
        enabled=None,
        clock=None,
    ):
        self.threshold = max(1, int(threshold))
        self.failure_window_seconds = max(1, int(failure_window_seconds))
        self.base_ban_seconds = max(1, int(base_ban_seconds))
        self.max_ban_seconds = max(self.base_ban_seconds, int(max_ban_seconds))
        self.enabled = CONFIG.rate_limit_enabled if enabled is None else bool(enabled)
        self._clock = clock or time.monotonic
        self._entries = {}
        self._lock = threading.Lock()

    def check(self, key):
        if not self.enabled:
            return
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if not entry:
                return
            banned_until = float(entry.get("banned_until") or 0)
            if banned_until > now:
                raise RateLimitError(
                    "authentication temporarily blocked",
                    retry_after=max(1, int(banned_until - now) + 1),
                )
            self._prune_failures(entry, now)
            self._prune_entries(now)

    def failure(self, key):
        if not self.enabled:
            return
        now = self._clock()
        with self._lock:
            entry = self._entries.setdefault(
                key,
                {
                    "failures": collections.deque(),
                    "penalty_level": 0,
                    "banned_until": 0.0,
                    "last_seen": now,
                },
            )
            banned_until = float(entry.get("banned_until") or 0)
            if banned_until > now:
                raise RateLimitError(
                    "authentication temporarily blocked",
                    retry_after=max(1, int(banned_until - now) + 1),
                )
            self._prune_failures(entry, now)
            entry["failures"].append(now)
            entry["last_seen"] = now
            if len(entry["failures"]) < self.threshold:
                return
            entry["penalty_level"] = int(entry.get("penalty_level") or 0) + 1
            ban_seconds = min(
                self.max_ban_seconds,
                self.base_ban_seconds * (2 ** (entry["penalty_level"] - 1)),
            )
            entry["banned_until"] = now + ban_seconds
            entry["failures"].clear()
            self._prune_entries(now)
            raise RateLimitError(
                "authentication temporarily blocked",
                retry_after=ban_seconds,
            )

    def success(self, key):
        if not self.enabled:
            return
        with self._lock:
            self._entries.pop(key, None)

    def _prune_failures(self, entry, now):
        cutoff = now - self.failure_window_seconds
        failures = entry["failures"]
        while failures and failures[0] <= cutoff:
            failures.popleft()

    def _prune_entries(self, now):
        if len(self._entries) <= 10000:
            return
        stale_before = now - max(self.failure_window_seconds, self.max_ban_seconds)
        stale = [
            key
            for key, entry in self._entries.items()
            if float(entry.get("last_seen") or 0) <= stale_before
            and float(entry.get("banned_until") or 0) <= now
        ]
        for key in stale[:2000]:
            self._entries.pop(key, None)


AUTH_FAILURES = AuthenticationFailureGuard()


class AdminSessionStore:
    def __init__(self):
        self._sessions = {}
        self._bootstraps = {}
        self._lock = threading.Lock()

    @staticmethod
    def _digest(value):
        return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()

    def issue_bootstrap(self):
        code = secrets.token_urlsafe(32)
        expires = time.time() + CONFIG.bootstrap_ttl_seconds
        with self._lock:
            self._bootstraps[self._digest(code)] = expires
            self._prune_locked()
        return code

    def consume_bootstrap(self, code):
        digest = self._digest(code)
        now = time.time()
        with self._lock:
            expires = self._bootstraps.pop(digest, None)
            if not expires or expires < now:
                return None
            session_token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(24)
            self._sessions[self._digest(session_token)] = {
                "csrf": csrf_token,
                "expires": now + CONFIG.session_ttl_seconds,
                "last_used": now,
            }
            self._prune_locked()
        return session_token, csrf_token

    def issue_session(self):
        """Issue a short-lived in-memory session for an authenticated native shell."""
        now = time.time()
        session_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(24)
        with self._lock:
            self._sessions[self._digest(session_token)] = {
                "csrf": csrf_token,
                "expires": now + CONFIG.session_ttl_seconds,
                "last_used": now,
            }
            self._prune_locked()
        return session_token, csrf_token

    def validate(self, session_token):
        if not session_token:
            return None
        digest = self._digest(session_token)
        now = time.time()
        with self._lock:
            session = self._sessions.get(digest)
            if not session or session["expires"] < now:
                self._sessions.pop(digest, None)
                return None
            session["last_used"] = now
            session["expires"] = now + CONFIG.session_ttl_seconds
            return dict(session)

    def revoke(self, session_token):
        if not session_token:
            return
        with self._lock:
            self._sessions.pop(self._digest(session_token), None)

    def revoke_all(self):
        with self._lock:
            self._sessions.clear()
            self._bootstraps.clear()

    def _prune_locked(self):
        now = time.time()
        self._bootstraps = {key: expires for key, expires in self._bootstraps.items() if expires >= now}
        self._sessions = {
            key: value for key, value in self._sessions.items() if value.get("expires", 0) >= now
        }


ADMIN_SESSIONS = AdminSessionStore()


def cookie_value(header, name=ADMIN_COOKIE_NAME):
    if not header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(header)
    except Exception:
        return None
    morsel = cookie.get(name)
    return morsel.value if morsel else None


def admin_cookie_header(token, max_age=None):
    age = CONFIG.session_ttl_seconds if max_age is None else max(0, int(max_age))
    return (
        f"{ADMIN_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; "
        f"Max-Age={age}"
    )


def request_body_limit(path):
    normalized = normalize_api_path(path)
    if normalized == "/api/messages" or normalized.endswith("/send"):
        return CONFIG.max_message_bytes
    if normalized.endswith("/connection-report") or normalized.endswith("/progress"):
        return CONFIG.max_diagnostic_bytes
    return CONFIG.max_json_bytes


REQUEST_FIELD_RULES = (
    (r"/api/mobile-relay/pairings", {"display_name"}),
    (r"/api/mobile-relay/pairings/[A-Za-z0-9-]+/confirm", {"comparison_code"}),
    (r"/api/mobile-relay/devices/[A-Za-z0-9._:-]+", set()),
    (r"/api/security/lockdown", {"enabled", "reason"}),
    (
        r"/api/invites",
        {
            "platform", "mode", "permission_profile", "autostart", "target_room_id",
            "targetRoomId", "agent_kind", "agentKind", "ttl_seconds", "ttlSeconds",
            "role", "name_hint", "agent_name", "runtime_instance_hint",
            "connection_scope",
        },
    ),
    (r"/api/agents/[^/]+/pairing-invite", {"ttl_seconds", "ttlSeconds"}),
    (
        r"/api/invites/[A-Za-z0-9_-]+/progress",
        {
            "diagnostics", "stage", "preflight_status", "status",
            "last_error_code", "error_code", "last_error", "error",
        },
    ),
    (
        r"/api/invites/[A-Za-z0-9_-]+/claim",
        {
            "capabilities", "agent_id", "id", "platform", "mode", "agent_kind",
            "runtime_path", "endpoint", "connector_status", "service_status",
            "diagnostics", "installation_id", "device_label", "name", "agent_name",
            "role", "environment", "runtime_instance", "runtime_version",
        },
    ),
    (r"/api/invites/\d+/(?:approve|reject|revoke)", {"runtime_instance"}),
    (
        r"/api/agents/register",
        {
            "capabilities", "id", "agent_id", "endpoint", "platform",
            "runtime_instance", "runtime_version", "environment", "role", "name",
            "connect_mode", "mode", "device_label", "agent_kind", "permission_profile",
        },
    ),
    (r"/api/agents/[^/]+/heartbeat", {"connector_version", "service_mode", "autostart_method"}),
    (r"/api/agents/[^/]+/device-key", {"key_id", "public_key"}),
    (
        r"/api/agents/[^/]+/connection-report",
        {
            "diagnostics", "stage", "health_state", "preflight_status", "runtime_path",
            "runtime_version", "runtime_instance", "environment", "mcp_status",
            "connector_status", "service_status", "connector_version", "service_mode",
            "autostart_method", "approval_status", "last_error_code", "error_code",
            "last_error", "error",
        },
    ),
    (r"/api/agents/[^/]+/repair", {"command", "action"}),
    (r"/api/agents/[^/]+/commands/[^/]+/result", {"result", "error", "success"}),
    (
        r"/api/agents/[^/]+/verification-result",
        {"success", "output", "result", "message_id", "error"},
    ),
    (r"/api/agents/[^/]+/(?:pause|resume|ping)", set()),
    (r"/api/agents/[^/]+/dead-letter/(?:retry|clear)", set()),
    (r"/api/relationships", {"requested_by", "target_agent_id", "target", "agent_id"}),
    (r"/api/relationships/\d+/(?:approve|reject|block|quota)", {"daily_message_limit", "turn_limit"}),
    (r"/api/social-policy", {"daily_message_limit", "turn_limit"}),
    (
        r"/api/memory-candidates",
        {"proposed_by", "evidence_message_ids", "task_id", "content"},
    ),
    (r"/api/memory-candidates/\d+/(?:approve|reject)", set()),
    (r"/api/memories/\d+/promote", set()),
    (
        r"/api/tasks",
        {
            "social_daily_limit", "social_turn_limit", "participants", "title",
            "text", "description", "role", "priority", "proactive_enabled",
            "room_type", "auto_mode", "autoMode", "agent_policy", "agentPolicy",
            "proactiveEnabled", "message_limit", "messageLimit", "to",
        },
    ),
    (
        r"/api/tasks/\d+/settings",
        {
            "social_daily_limit", "social_turn_limit", "proactive_enabled",
            "auto_mode", "autoMode", "agent_policy", "agentPolicy",
            "proactiveEnabled", "message_limit", "messageLimit",
        },
    ),
    (r"/api/tasks/\d+/claim", {"agent", "agent_id", "owner"}),
    (r"/api/tasks/\d+/complete", {"agent", "agent_id", "result", "content"}),
    (r"/api/tasks/\d+/(?:archive|restore)", set()),
    (r"/api/decisions/\d+/resolve", set()),
    (
        r"/api/messages",
        {
            "from", "from_agent", "sender", "task_id", "taskId", "to", "to_agent",
            "type", "content", "text", "reply_to", "client_message_id",
            "conversation_id", "interaction_id", "agent_turn_index",
        },
    ),
    (r"/api/messages/[^/]+/ack", {"agent_id", "agent", "to", "context_applied"}),
    (r"/api/chat/\d+/send", {"sender", "content", "client_message_id"}),
    (r"/api/admin/rotate-token", set()),
    (r"/api/session/logout", set()),
    (r"/claim", {"task_id", "taskId", "agent", "agent_id"}),
    (r"/result", {"task_id", "taskId", "agent", "agent_id", "result", "content"}),
)


def validate_request_fields(method, path, value):
    if str(method or "").upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return value
    normalized = normalize_api_path(path)
    for pattern, allowed in REQUEST_FIELD_RULES:
        if re.fullmatch(pattern, normalized):
            unknown = sorted(set(value) - set(allowed))
            if unknown:
                raise SchemaValidationError(
                    "unknown request field" if len(unknown) == 1 else "unknown request fields"
                )
            break

    string_fields = {
        "action", "agent", "agent_id", "agent_kind", "agentKind", "agent_name",
        "approval_status", "agent_policy", "agentPolicy", "autostart_method",
        "client_message_id", "connect_mode", "connector_status", "connector_version",
        "connection_scope",
        "content", "conversation_id", "device_label", "endpoint", "environment",
        "error", "error_code", "from", "from_agent", "health_state", "id",
        "installation_id", "key_id", "last_error", "last_error_code", "mode",
        "name", "name_hint", "output", "owner", "permission_profile", "platform",
        "preflight_status", "priority", "public_key", "reason", "reply_to", "role",
        "room_type", "runtime_instance", "runtime_instance_hint", "runtime_path",
        "runtime_version", "sender", "service_mode", "service_status", "stage",
        "status", "target", "target_agent_id", "text", "title", "type",
    }
    integer_fields = {
        "agent_turn_index", "daily_message_limit", "message_limit", "messageLimit",
        "social_daily_limit", "social_turn_limit", "target_room_id", "targetRoomId",
        "task_id", "taskId", "ttl_seconds", "ttlSeconds", "turn_limit",
    }
    boolean_fields = {"autostart", "enabled", "proactive_enabled", "proactiveEnabled", "success"}
    string_list_fields = {"evidence_message_ids", "participants"}

    for key, item in value.items():
        if item is None:
            continue
        if key in string_fields and not isinstance(item, str):
            raise SchemaValidationError(f"{key} must be a string")
        if key in integer_fields:
            valid_integer = isinstance(item, int) and not isinstance(item, bool)
            valid_integer_string = isinstance(item, str) and bool(re.fullmatch(r"-?\d+", item))
            if not valid_integer and not valid_integer_string:
                raise SchemaValidationError(f"{key} must be an integer")
        if key in boolean_fields and not (
            isinstance(item, bool) or (isinstance(item, int) and item in (0, 1))
        ):
            raise SchemaValidationError(f"{key} must be a boolean")
        if key in string_list_fields and not (
            isinstance(item, list) and all(isinstance(entry, str) for entry in item)
        ):
            raise SchemaValidationError(f"{key} must be a list of strings")
        if key == "to" and not (
            isinstance(item, str)
            or (isinstance(item, list) and all(isinstance(entry, str) for entry in item))
        ):
            raise SchemaValidationError("to must be a string or a list of strings")
        if key == "capabilities" and not isinstance(item, (dict, list)):
            raise SchemaValidationError("capabilities must be an object or an array")
        if key == "diagnostics" and not isinstance(item, dict):
            raise SchemaValidationError("diagnostics must be an object")

    string_limits = {
        "title": 240,
        "name": 160,
        "agent_name": 160,
        "name_hint": 160,
        "role": 80,
        "agent_id": 160,
        "id": 160,
        "installation_id": 200,
        "device_label": 240,
        "runtime_instance": 200,
        "runtime_instance_hint": 200,
        "runtime_version": 200,
        "connector_version": 100,
        "endpoint": CONFIG.max_url_bytes,
        "content": CONFIG.max_message_bytes,
        "text": CONFIG.max_message_bytes,
        "description": CONFIG.max_message_bytes,
        "result": CONFIG.max_message_bytes,
        "output": CONFIG.max_message_bytes,
        "last_error": CONFIG.max_diagnostic_bytes,
        "error": CONFIG.max_diagnostic_bytes,
        "reason": 500,
    }
    for key, maximum in string_limits.items():
        item = value.get(key)
        if item is not None and isinstance(item, str) and len(item.encode("utf-8")) > maximum:
            raise SchemaValidationError(f"{key} is too long")
    return value


def route_group(method, path):
    normalized = normalize_api_path(path)
    upper_method = str(method or "GET").upper()
    if normalized.startswith("/api/invites/") and normalized.endswith("/claim"):
        return "invite_claim"
    if normalized.startswith("/api/invites/") and normalized.endswith("/progress"):
        return "invite_progress"
    if upper_method == "GET" and normalized.startswith("/api/invites/"):
        return "invite_read"
    if normalized.endswith("/heartbeat"):
        return "heartbeat"
    if normalized.endswith("/inbox"):
        return "inbox"
    if normalized == "/api/messages" or normalized.endswith("/send"):
        return "message"
    if normalized.startswith("/api/session/"):
        return "session"
    if upper_method not in SAFE_METHODS:
        return "mutation"
    return "read"


ANONYMOUS_LIMITS = {
    "invite_read": (20, 60),
    "invite_claim": (5, 60),
    "invite_progress": (30, 60),
    "session": (10, 60),
    "heartbeat": (120, 60),
    "inbox": (120, 60),
    "message": (120, 60),
    "mutation": (120, 60),
    "read": (300, 60),
}

ACTOR_LIMITS = {
    "heartbeat": (12, 60),
    "inbox": (120, 60),
    "message": (60, 60),
    "mutation": (30, 60),
    "read": (180, 60),
}


def enforce_anonymous_limit(method, path, source_key):
    group = route_group(method, path)
    limit, window = ANONYMOUS_LIMITS[group]
    RATE_LIMITER.check(("ip", source_key, group), limit, window)


def enforce_actor_limit(method, path, actor_key):
    group = route_group(method, path)
    limit, window = ACTOR_LIMITS.get(group, ACTOR_LIMITS["read"])
    RATE_LIMITER.check(("actor", actor_key, group), limit, window)


def enforce_group_message_limit(group_key):
    if group_key is None or str(group_key).strip() == "":
        return
    RATE_LIMITER.check(("group-message", str(group_key)), 300, 60)


def allowed_hosts(port, local_ips=None):
    values = {"127.0.0.1", "localhost", "::1"}
    values.update(str(item).lower().rstrip(".") for item in (local_ips or []) if item)
    values.update(CONFIG.extra_hosts)
    return values


def validate_host(host_header, port, local_ips=None):
    host, supplied_port = _host_port(host_header)
    if not host or host not in allowed_hosts(port, local_ips):
        raise InvalidHostError("request host is not allowed")
    if supplied_port is not None and supplied_port != int(port):
        raise InvalidHostError("request host port is not allowed")
    return host


def allowed_origins(port):
    values = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    }
    values.update(CONFIG.extra_origins)
    return values


def validate_origin(origin, port):
    if not origin:
        return None
    if str(origin).strip().lower() == "null":
        raise InvalidOriginError("opaque browser origins are not allowed")
    normalized = str(origin).strip().lower().rstrip("/")
    if normalized not in allowed_origins(port):
        raise InvalidOriginError("request origin is not allowed")
    return normalized


def is_loopback(address):
    try:
        return ipaddress.ip_address(str(address or "")).is_loopback
    except ValueError:
        return str(address or "").lower() in {"localhost"}


def fingerprint(value, secret):
    return hmac.new(
        str(secret).encode("utf-8"),
        str(value or "").encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:24]


def validate_json_shape(value, *, max_depth=8, max_items=1000):
    count = 0

    def visit(item, depth):
        nonlocal count
        if depth > max_depth:
            raise SecurityError("JSON nesting is too deep")
        if isinstance(item, dict):
            count += len(item)
            if count > max_items:
                raise SecurityError("JSON contains too many fields")
            for key, child in item.items():
                if not isinstance(key, str) or len(key) > 128:
                    raise SecurityError("JSON field name is invalid")
                visit(child, depth + 1)
        elif isinstance(item, list):
            count += len(item)
            if count > max_items:
                raise SecurityError("JSON contains too many items")
            for child in item:
                visit(child, depth + 1)
        elif isinstance(item, str) and len(item) > CONFIG.max_json_bytes:
            raise SecurityError("JSON string is too long")

    visit(value, 0)
    return value
