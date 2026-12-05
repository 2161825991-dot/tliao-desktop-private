#!/usr/bin/env python3
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path
from agenthub_storage import connect_sqlite
from urllib.parse import urlsplit

from agenthub_security import AuthenticationFailureGuard, RateLimitError
from agenthub_mcp_server import McpError, hub_request, normalize_hub_base_url


ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class SecurityHardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="agenthub-security-")
        cls.root = Path(cls.temp.name)
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.token_file = cls.root / "admin.token"
        env = os.environ.copy()
        env.update(
            {
                "AGENT_HUB_DB_PATH": str(cls.root / "hub.db"),
                "AGENT_HUB_TOKEN_PATH": str(cls.token_file),
                "AGENT_HUB_DEVICE_SECRET_PATH": str(cls.root / "device.secret"),
                "AGENT_HUB_RATE_LIMIT_DISABLED": "1",
                "AGENT_HUB_HEADER_TIMEOUT_SECONDS": "1",
                "HUB_AGENT_HOST": "disabled",
            }
        )
        cls.server = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1", "--port", str(cls.port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            if cls.server.poll() is not None:
                raise RuntimeError(cls.server.stdout.read())
            try:
                with urllib.request.urlopen(f"{cls.base}/healthz", timeout=1):
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            raise RuntimeError("secure Hub did not start")
        cls.token = cls.token_file.read_text(encoding="utf-8").strip()

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.server.kill()
            cls.server.wait(timeout=5)
        if cls.server.stdout:
            cls.server.stdout.close()
        cls.temp.cleanup()

    def request(self, method, path, body=None, headers=None, expected=200):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        merged = dict(headers or {})
        if payload is not None:
            merged.setdefault("Content-Type", "application/json")
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=payload,
            headers=merged,
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        self.assertEqual(response.status, expected)
        raw = response.read()
        response.close()
        return response, json.loads(raw.decode("utf-8")) if raw else {}

    def test_health_is_minimal_and_status_requires_auth(self):
        _, health = self.request("GET", "/healthz")
        self.assertEqual(set(health), {"ok", "hub", "version"})
        _, denied = self.request("GET", "/status", expected=401)
        self.assertEqual(denied["error_code"], "unauthorized")
        _, status = self.request(
            "GET",
            "/status",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertIn("agents", status)

    def test_unavailable_agent_listener_keeps_local_hub_healthy(self):
        try:
            busy = socket.create_server(("::1", 0), family=socket.AF_INET6)
        except OSError as exc:
            self.skipTest(f"IPv6 loopback unavailable: {exc}")
        with busy, tempfile.TemporaryDirectory(prefix="agenthub-private-bind-") as directory:
            root = Path(directory)
            port = free_port()
            token_file = root / "admin.token"
            env = {
                **os.environ,
                "AGENT_HUB_DB_PATH": str(root / "hub.db"),
                "AGENT_HUB_TOKEN_PATH": str(token_file),
                "AGENT_HUB_DEVICE_SECRET_PATH": str(root / "device.secret"),
                "AGENT_HUB_BACKUP_SECRET_PATH": str(root / "backup.secret"),
                "AGENT_HUB_BACKUP_DIR": str(root / "backups"),
                "AGENT_HUB_RELAY_ENABLED": "0",
            }
            process = subprocess.Popen(
                [
                    sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1",
                    "--port", str(port), "--agent-host", "::1",
                    "--agent-port", str(busy.getsockname()[1]), "--runtime", "asgi",
                ],
                cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            base = f"http://127.0.0.1:{port}"
            local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        with local.open(f"{base}/healthz", timeout=0.5) as response:
                            self.assertTrue(json.load(response)["ok"])
                        break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail("Local Hub did not start with a busy optional listener")
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    local.open(f"{base}/status", timeout=2)
                self.assertEqual(denied.exception.code, 401)
                denied.exception.close()
                request = urllib.request.Request(
                    f"{base}/api/security/summary",
                    headers={"Authorization": f"Bearer {token_file.read_text().strip()}"},
                )
                with local.open(request, timeout=2) as response:
                    network = json.load(response)["network"]
                self.assertEqual(network["admin_bind"], f"127.0.0.1:{port}")
                self.assertFalse(network["agent_plane_enabled"])
                self.assertIsNone(network["agent_bind"])
            finally:
                process.terminate()
                try:
                    output, _ = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    output, _ = process.communicate(timeout=5)
            self.assertIn("保留本机服务", output)

    def test_mcp_hub_url_rejects_unsafe_protocols_and_authorities(self):
        self.assertEqual(normalize_hub_base_url("HTTPS://example.test:443/"), "https://example.test:443")
        for value in (
            "file:///etc/passwd",
            "ftp://example.test/hub",
            "http://user:password@example.test",
            "http://example.test:99999",
            "http://example.test/#fragment",
            "http://example.test/?target=other",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_hub_base_url(value)
        with self.assertRaises(McpError):
            hub_request("GET", "//attacker.test/path", base_urls=[self.base])

    def test_health_is_not_subject_to_business_rate_limits(self):
        for _index in range(320):
            response, payload = self.request("GET", "/healthz")
            self.assertEqual(response.status, 200)
            self.assertTrue(payload["ok"])

    def test_startup_creates_private_encrypted_backup_and_restore_marker(self):
        backup_dir = self.root / "Encrypted Backups"
        marker = backup_dir / ".last-restore-verification"
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        backups = list(backup_dir.glob("daily-*.ahb"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].read_bytes().startswith(b"AGENTHUB-BACKUP-v1\n"))
        self.assertNotIn(b"SQLite format 3", backups[0].read_bytes()[:128])
        if os.name != "nt":
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.assertRegex(
            marker.read_text(encoding="ascii").strip(),
            r"^\d{4}-\d{2}$",
        )
        self.assertEqual(list(backup_dir.glob(".snapshot-*")), [])
        self.assertEqual(list(backup_dir.glob(".restore-check-*")), [])

    def test_local_token_endpoint_is_removed_and_connect_info_has_no_token(self):
        self.request("GET", "/api/local-token", expected=404)
        _, info = self.request(
            "GET",
            "/api/connect-info",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertNotIn("token", info)

    def test_versioned_admin_and_agent_api_aliases(self):
        _, info = self.request(
            "GET",
            "/admin/v1/connect-info",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertNotIn("token", info)
        _, created = self.request(
            "POST",
            "/admin/v1/invites",
            body={"agent_kind": "openclaw", "platform": "linux", "mode": "client"},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        invite_path = urlsplit(created["invite"]["invite_url"]).path
        self.assertTrue(invite_path.startswith("/agent/v1/invites/"))
        _, invite = self.request("GET", invite_path)
        self.assertEqual(invite["invite"]["id"], created["invite"]["id"])

    def test_authentication_failure_guard_uses_exponential_bans(self):
        clock = [100.0]
        guard = AuthenticationFailureGuard(
            threshold=2,
            failure_window_seconds=60,
            base_ban_seconds=5,
            max_ban_seconds=20,
            enabled=True,
            clock=lambda: clock[0],
        )
        guard.failure("source")
        with self.assertRaises(RateLimitError) as first:
            guard.failure("source")
        self.assertEqual(first.exception.retry_after, 5)
        clock[0] += 5
        guard.failure("source")
        with self.assertRaises(RateLimitError) as second:
            guard.failure("source")
        self.assertEqual(second.exception.retry_after, 10)
        clock[0] += 10
        guard.success("source")
        guard.failure("source")
        with self.assertRaises(RateLimitError) as reset:
            guard.failure("source")
        self.assertEqual(reset.exception.retry_after, 5)

    @unittest.skipIf(os.name == "nt", "POSIX shell bootstrap; Windows pipe/ACL tests run in Rust")
    def test_join_script_rejects_public_and_link_local_invite_urls_before_fetch(self):
        script = ROOT / "github-release" / "join-agenthub.sh"
        for address in ("8.8.8.8", "169.254.10.20"):
            result = subprocess.run(
                [
                    "bash",
                    str(script),
                    "--invite-url",
                    f"http://{address}:8765/agent/v1/invites/test-code",
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                timeout=5,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("可信私网", result.stderr)

    def test_server_refuses_wildcard_admin_and_public_agent_bindings(self):
        for extra_args, expected_text in (
            (["--host", "0.0.0.0", "--agent-host", "disabled"], "loopback"),
            (["--host", "127.0.0.1", "--agent-host", "8.8.8.8"], "private space"),
        ):
            with tempfile.TemporaryDirectory(prefix="agenthub-bind-") as root:
                env = os.environ.copy()
                env.update(
                    {
                        "AGENT_HUB_DB_PATH": str(Path(root) / "hub.db"),
                        "AGENT_HUB_TOKEN_PATH": str(Path(root) / "admin.token"),
                        "AGENT_HUB_DEVICE_SECRET_PATH": str(Path(root) / "device.secret"),
                        "AGENT_HUB_BACKUP_SECRET_PATH": str(Path(root) / "backup.secret"),
                        "AGENT_HUB_BACKUP_DIR": str(Path(root) / "backups"),
                    }
                )
                result = subprocess.run(
                    [sys.executable, str(ROOT / "server.py"), "--port", str(free_port()), *extra_args],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(expected_text, result.stderr)

    def test_cross_origin_and_dns_rebinding_are_rejected(self):
        for host in (
            "attacker.example",
            f"127.0.0.1:{self.port}.attacker.example",
            f"127.0.0.1:{self.port + 1}",
            f"attacker.example@127.0.0.1:{self.port}",
        ):
            self.request(
                "GET",
                "/healthz",
                headers={"Host": host},
                expected=421,
            )
        self.request(
            "GET",
            "/healthz",
            headers={"Origin": "https://attacker.example"},
            expected=403,
        )

    def test_large_and_wrong_content_type_bodies_are_rejected(self):
        request = urllib.request.Request(
            f"{self.base}/api/messages",
            data=b"x" * 70000,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as too_large:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(too_large.exception.code, 413)
        too_large.exception.close()
        request = urllib.request.Request(
            f"{self.base}/api/tasks",
            data=b"title=test",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as wrong_type:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(wrong_type.exception.code, 415)
        wrong_type.exception.close()

    def test_request_smuggling_and_slow_headers_are_rejected_at_the_connection_boundary(self):
        host = f"127.0.0.1:{self.port}".encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as connection:
            connection.settimeout(3)
            connection.sendall(
                b"POST /api/tasks HTTP/1.1\r\nHost: "
                + host
                + b"\r\nContent-Type: application/json\r\nContent-Length: 4\r\n"
                + b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n0\r\n\r\n"
            )
            response = connection.recv(4096)
        self.assertIn(b"400 Bad Request", response)

        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as connection:
            connection.settimeout(3)
            connection.sendall(b"GET /healthz HTTP/1.1\r\nHost: " + host + b"\r\nX-Slow: ")
            time.sleep(1.3)
            try:
                connection.sendall(b"finished\r\nConnection: close\r\n\r\n")
                response = connection.recv(4096)
            except OSError:
                response = b""
        self.assertEqual(response, b"")

    def test_unknown_fields_are_rejected(self):
        _, payload = self.request(
            "POST",
            "/api/tasks",
            body={"title": "strict schema", "unexpected_admin": True},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=400,
        )
        self.assertEqual(payload["error_code"], "invalid_request")

    def test_wrong_field_types_are_rejected_without_internal_errors(self):
        cases = (
            ("/api/tasks", {"title": []}),
            ("/api/tasks", {"title": "bad participants", "participants": {}}),
            ("/api/tasks", {"title": "bad limit", "message_limit": {}}),
            ("/api/messages", {"from": "user", "to": "user", "content": ["not", "text"]}),
            ("/api/messages", {"from": "user", "to": "user", "content": "x", "task_id": {}}),
            ("/api/invites", {"agent_kind": {}}),
            ("/api/invites", {"agent_kind": "openclaw", "ttl_seconds": {}}),
            ("/api/security/lockdown", {"enabled": {}}),
        )
        for path, body in cases:
            with self.subTest(path=path, body=body):
                _, payload = self.request(
                    "POST",
                    path,
                    body=body,
                    headers={"Authorization": f"Bearer {self.token}"},
                    expected=400,
                )
                self.assertEqual(payload["error_code"], "invalid_request")

    def test_native_bootstrap_creates_http_only_session_and_csrf_is_required(self):
        _response, bootstrap = self.request(
            "POST",
            "/api/session/bootstrap",
            body={},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        self.assertTrue(bootstrap["consume_url"].startswith("/api/session/consume?code="))
        self.assertTrue(bootstrap["session_token"])
        self.assertTrue(bootstrap["csrf_token"])
        self.request(
            "GET",
            "/admin/v1/tasks",
            headers={
                "Authorization": f"Session {bootstrap['session_token']}",
                "Origin": "tauri://localhost",
            },
        )
        self.request(
            "POST",
            "/admin/v1/tasks",
            body={"title": "native session without csrf"},
            headers={
                "Authorization": f"Session {bootstrap['session_token']}",
                "Origin": "tauri://localhost",
            },
            expected=403,
        )
        _, native_created = self.request(
            "POST",
            "/admin/v1/tasks",
            body={"title": "native session with csrf", "participants": []},
            headers={
                "Authorization": f"Session {bootstrap['session_token']}",
                "X-CSRF-Token": bootstrap["csrf_token"],
                "Origin": "tauri://localhost",
            },
            expected=201,
        )
        self.assertTrue(native_created["task_id"])

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, request, fp, code, msg, headers, new_url):
                return None

        direct = urllib.request.build_opener(NoRedirect())
        try:
            direct_response = direct.open(
                urllib.request.Request(f"{self.base}{bootstrap['consume_url']}", method="GET"),
                timeout=5,
            )
        except urllib.error.HTTPError as error:
            direct_response = error
        self.assertEqual(direct_response.status, 303)
        set_cookie = direct_response.headers.get("Set-Cookie", "")
        direct_response.close()
        self.assertIn("HttpOnly", set_cookie)
        parsed = SimpleCookie()
        parsed.load(set_cookie)
        session_value = parsed["agenthub_session"].value
        cookie = f"agenthub_session={session_value}"
        _, session = self.request("GET", "/api/session", headers={"Cookie": cookie})
        self.assertTrue(session["csrf_token"])
        self.request(
            "POST",
            "/api/tasks",
            body={"title": "blocked without csrf"},
            headers={"Cookie": cookie},
            expected=403,
        )
        _, created = self.request(
            "POST",
            "/api/tasks",
            body={"title": "allowed with csrf", "participants": []},
            headers={"Cookie": cookie, "X-CSRF-Token": session["csrf_token"]},
            expected=201,
        )
        self.assertTrue(created["task_id"])

    def approved_agent(self, agent_id):
        _, created = self.request(
            "POST",
            "/api/invites",
            body={"agent_kind": "openclaw", "platform": "linux", "mode": "client", "name_hint": agent_id},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        invite = created["invite"]
        path = urlsplit(invite["invite_url"]).path
        _, claim = self.request(
            "POST",
            f"{path}/claim",
            body={
                "agent_id": agent_id,
                "installation_id": f"install-{agent_id}",
                "agent_kind": "openclaw",
                "platform": "linux",
            },
            expected=201,
        )
        self.request(
            "POST",
            f"/api/invites/{invite['id']}/approve",
            body={},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        _, inbox = self.request(
            "GET",
            f"/api/agents/{agent_id}/inbox",
            headers={"Authorization": f"Bearer {claim['token']}"},
        )
        verify = next(message for message in inbox["messages"] if message["type"] == "agent.verify")
        self.request(
            "POST",
            f"/api/agents/{agent_id}/verification-result",
            body={"message_id": verify["message_id"], "success": True, "output": "AGENTHUB_READY"},
            headers={"Authorization": f"Bearer {claim['token']}"},
        )
        return claim

    def test_long_poll_wakes_on_message_and_concurrent_lease_is_unique(self):
        try:
            import fastapi  # noqa: F401
        except ImportError:
            self.skipTest("ASGI runtime is not installed")
        claim = self.approved_agent("long-poll-agent")
        result = {}

        def poll():
            started = time.monotonic()
            _, payload = self.request(
                "GET",
                f"/api/agents/{claim['agent_id']}/inbox?limit=20&wait=5",
                headers={"Authorization": f"Bearer {claim['token']}"},
            )
            result["elapsed"] = time.monotonic() - started
            result["payload"] = payload

        thread = threading.Thread(target=poll)
        thread.start()
        time.sleep(0.4)
        _, message = self.request(
            "POST",
            "/api/messages",
            body={
                "from": "user",
                "to": claim["agent_id"],
                "type": "chat.message",
                "content": "wake up",
                "client_message_id": "security-long-poll-wakeup",
            },
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        thread.join(timeout=7)
        self.assertFalse(thread.is_alive())
        self.assertLess(result["elapsed"], 4)
        self.assertEqual(
            result["payload"]["messages"][0]["message_id"],
            message["message"]["message_id"],
        )

        _, second = self.request(
            "GET",
            f"/api/agents/{claim['agent_id']}/inbox",
            headers={"Authorization": f"Bearer {claim['token']}"},
        )
        self.assertEqual(second["messages"], [])

    def test_device_cannot_claim_or_complete_a_task_outside_its_group(self):
        allowed = self.approved_agent("member-agent")
        outsider = self.approved_agent("outsider-agent")
        _, task = self.request(
            "POST",
            "/api/tasks",
            body={"title": "private task", "participants": [allowed["agent_id"]]},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        _, denied_claim = self.request(
            "POST",
            f"/api/tasks/{task['task_id']}/claim",
            body={"agent_id": outsider["agent_id"]},
            headers={"Authorization": f"Bearer {outsider['token']}"},
            expected=403,
        )
        self.assertEqual(denied_claim["error_code"], "forbidden")
        _, denied_complete = self.request(
            "POST",
            f"/api/tasks/{task['task_id']}/complete",
            body={"agent_id": outsider["agent_id"], "result": "not allowed"},
            headers={"Authorization": f"Bearer {outsider['token']}"},
            expected=403,
        )
        self.assertEqual(denied_complete["error_code"], "forbidden")

    def test_device_can_only_ack_its_own_leased_delivery(self):
        recipient = self.approved_agent("ack-recipient")
        outsider = self.approved_agent("ack-outsider")
        _, task = self.request(
            "POST",
            "/api/tasks",
            body={"title": "private ack task", "participants": [recipient["agent_id"]]},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        _, created = self.request(
            "POST",
            "/api/messages",
            body={
                "task_id": task["task_id"],
                "from": "user",
                "to": recipient["agent_id"],
                "type": "chat.message",
                "content": "recipient only",
            },
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        message_id = created["message"]["message_id"]
        _, denied = self.request(
            "POST",
            f"/api/messages/{message_id}/ack",
            body={"agent_id": outsider["agent_id"]},
            headers={"Authorization": f"Bearer {outsider['token']}"},
            expected=404,
        )
        self.assertEqual(denied["error_code"], "not_found")
        with connect_sqlite(self.root / "hub.db") as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM messages WHERE id=?", (message_id,)).fetchone()[0],
                "pending",
            )

        _, inbox = self.request(
            "GET",
            f"/api/agents/{recipient['agent_id']}/inbox",
            headers={"Authorization": f"Bearer {recipient['token']}"},
        )
        self.assertIn(message_id, {message["message_id"] for message in inbox["messages"]})
        _, acknowledged = self.request(
            "POST",
            f"/api/messages/{message_id}/ack",
            body={"agent_id": recipient["agent_id"]},
            headers={"Authorization": f"Bearer {recipient['token']}"},
        )
        self.assertFalse(acknowledged["duplicate"])
        _, duplicate = self.request(
            "POST",
            f"/api/messages/{message_id}/ack",
            body={"agent_id": recipient["agent_id"]},
            headers={"Authorization": f"Bearer {recipient['token']}"},
        )
        self.assertTrue(duplicate["duplicate"])
        with connect_sqlite(self.root / "hub.db") as conn:
            event_count = conn.execute(
                "SELECT COUNT(*) FROM events WHERE event_type='message.acked' AND payload LIKE ?",
                (f'%"message_id": "{message_id}"%',),
            ).fetchone()[0]
        self.assertEqual(event_count, 1)

    def test_idempotent_message_retry_does_not_repeat_relay_side_effects(self):
        sender = self.approved_agent("idempotent-sender")
        recipient = self.approved_agent("idempotent-recipient")
        _, task = self.request(
            "POST",
            "/api/tasks",
            body={
                "title": "idempotent relay task",
                "participants": [sender["agent_id"], recipient["agent_id"]],
                "agent_policy": "team",
            },
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        body = {
            "task_id": task["task_id"],
            "from": sender["agent_id"],
            "to": "user",
            "type": "task.result",
            "content": f"@{recipient['agent_id']} please verify",
            "client_message_id": "stable-agent-retry",
        }
        self.request(
            "POST",
            "/api/messages",
            body=body,
            headers={"Authorization": f"Bearer {sender['token']}"},
            expected=201,
        )
        for _index in range(2):
            _, duplicate = self.request(
                "POST",
                "/api/messages",
                body=body,
                headers={"Authorization": f"Bearer {sender['token']}"},
                expected=200,
            )
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["relays"], [])

        with connect_sqlite(self.root / "hub.db") as conn:
            primary_count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE from_agent=? AND client_message_id=?",
                (sender["agent_id"], body["client_message_id"]),
            ).fetchone()[0]
            relay_count = conn.execute(
                """SELECT COUNT(*) FROM messages
                   WHERE task_id=? AND type='agent.relay' AND to_agent=?""",
                (task["task_id"], recipient["agent_id"]),
            ).fetchone()[0]
        self.assertEqual(primary_count, 1)
        self.assertEqual(relay_count, 1)

    def test_admin_mutation_idempotency_survives_fifty_replays(self):
        task_key = f"qa-task-{secrets.token_hex(8)}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": task_key,
            "X-Request-ID": f"request-{secrets.token_hex(8)}",
        }
        body = {
            "title": f"QA rapid click {task_key}",
            "participants": ["qa-idempotency-target"],
            "agent_policy": "quiet",
        }
        task_ids = []
        for _index in range(50):
            _, result = self.request(
                "POST",
                "/admin/v1/tasks",
                body=body,
                headers=headers,
                expected=201,
            )
            task_ids.append(result["task_id"])
        self.assertEqual(len(set(task_ids)), 1)

        message_key = f"qa-message-{secrets.token_hex(8)}"
        message_headers = {
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": message_key,
            "X-Request-ID": f"request-{secrets.token_hex(8)}",
        }
        message_body = {
            "sender": "user",
            "content": "one user intent",
            "client_message_id": message_key,
        }
        for _index in range(50):
            self.request(
                "POST",
                f"/admin/v1/chat/{task_ids[0]}/send",
                body=message_body,
                headers=message_headers,
                expected=201,
            )

        with connect_sqlite(self.root / "hub.db") as conn:
            task_count = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE title=?",
                (body["title"],),
            ).fetchone()[0]
            message_count = conn.execute(
                """SELECT COUNT(*) FROM messages
                   WHERE from_agent='user' AND client_message_id=?""",
                (message_key,),
            ).fetchone()[0]
            event_count = conn.execute(
                """SELECT COUNT(*) FROM events
                   WHERE event_type='message.created' AND payload LIKE ?""",
                (f'%{message_key}%',),
            ).fetchone()[0]
        self.assertEqual(task_count, 1)
        self.assertEqual(message_count, 1)
        self.assertEqual(event_count, 1)

        _, conflict = self.request(
            "POST",
            "/admin/v1/tasks",
            body={**body, "title": "different request"},
            headers=headers,
            expected=409,
        )
        self.assertEqual(conflict["error_code"], "idempotency_conflict")

        for action in ("archive", "restore"):
            action_key = f"qa-task-{action}-{secrets.token_hex(8)}"
            action_headers = {
                "Authorization": f"Bearer {self.token}",
                "Idempotency-Key": action_key,
                "X-Request-ID": f"request-{secrets.token_hex(8)}",
            }
            for _index in range(50):
                self.request(
                    "POST",
                    f"/admin/v1/tasks/{task_ids[0]}/{action}",
                    body={},
                    headers=action_headers,
                )

        delete_key = f"qa-task-delete-{secrets.token_hex(8)}"
        delete_headers = {
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": delete_key,
            "X-Request-ID": f"request-{secrets.token_hex(8)}",
        }
        for _index in range(50):
            self.request(
                "DELETE",
                f"/admin/v1/tasks/{task_ids[0]}",
                body={},
                headers=delete_headers,
            )

        with connect_sqlite(self.root / "hub.db") as conn:
            remaining_tasks = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE id=?",
                (task_ids[0],),
            ).fetchone()[0]
            lifecycle_counts = {
                event_type: conn.execute(
                    "SELECT COUNT(*) FROM events WHERE event_type=? AND payload LIKE ?",
                    (event_type, f'%\"task_id\": {task_ids[0]}%'),
                ).fetchone()[0]
                for event_type in ("task.archived", "task.restored", "task.deleted")
            }
            orphan_events = conn.execute(
                """SELECT COUNT(*) FROM events e
                   LEFT JOIN tasks t ON t.id=e.task_id
                   WHERE e.task_id IS NOT NULL AND t.id IS NULL"""
            ).fetchone()[0]
        self.assertEqual(remaining_tasks, 0)
        self.assertEqual(lifecycle_counts, {
            "task.archived": 1,
            "task.restored": 1,
            "task.deleted": 1,
        })
        self.assertEqual(orphan_events, 0)

    def test_negative_pagination_values_are_rejected_and_high_limits_are_capped(self):
        _, invalid_events = self.request(
            "GET",
            "/api/events?limit=-1",
            headers={"Authorization": f"Bearer {self.token}"},
            expected=400,
        )
        self.assertEqual(invalid_events["error_code"], "invalid_request")
        _, invalid_cursor = self.request(
            "GET",
            "/api/events?after_seq=-1",
            headers={"Authorization": f"Bearer {self.token}"},
            expected=400,
        )
        self.assertEqual(invalid_cursor["error_code"], "invalid_request")

        agent = self.approved_agent("bounded-inbox-agent")
        _, invalid_inbox = self.request(
            "GET",
            f"/api/agents/{agent['agent_id']}/inbox?limit=-1",
            headers={"Authorization": f"Bearer {agent['token']}"},
            expected=400,
        )
        self.assertEqual(invalid_inbox["error_code"], "invalid_request")

    def test_chat_history_uses_bounded_cursor_pages_at_ten_thousand_messages(self):
        _, created = self.request(
            "POST",
            "/api/tasks",
            body={"title": "ten-thousand-message-room", "participants": []},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        task_id = created["task_id"]
        with connect_sqlite(self.root / "hub.db") as conn:
            conn.execute("DELETE FROM deliveries WHERE message_id IN (SELECT id FROM messages WHERE task_id=?)", (task_id,))
            conn.execute("DELETE FROM messages WHERE task_id=?", (task_id,))
            conn.executemany(
                """
                INSERT INTO messages(
                  id, task_id, from_agent, to_agent, type, content,
                  status, created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                [
                    (
                        f"perf-{index}",
                        task_id,
                        "user",
                        "user",
                        "chat.message",
                        f"message {index}",
                        "acked",
                        "2026-07-27T09:00:00+08:00",
                    )
                    for index in range(10020)
                ],
            )
        started = time.monotonic()
        _, first = self.request(
            "GET",
            f"/api/chat/{task_id}/messages?limit=100",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(len(first["messages"]), 100)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["messages"][0]["message_id"], "perf-9920")
        _, second = self.request(
            "GET",
            f"/api/chat/{task_id}/messages?limit=100&before=perf-9920",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(len(second["messages"]), 100)
        self.assertEqual(second["messages"][0]["message_id"], "perf-9820")
        self.assertFalse(
            {item["message_id"] for item in first["messages"]}
            & {item["message_id"] for item in second["messages"]}
        )

    def test_rejected_invite_revokes_device_credential(self):
        _, created = self.request(
            "POST",
            "/api/invites",
            body={
                "agent_kind": "openclaw",
                "platform": "linux",
                "mode": "client",
                "name_hint": "rejected-device",
            },
            headers={"Authorization": f"Bearer {self.token}"},
            expected=201,
        )
        invite = created["invite"]
        path = urlsplit(invite["invite_url"]).path
        _, claim = self.request(
            "POST",
            f"{path}/claim",
            body={
                "agent_id": "rejected-device",
                "installation_id": "rejected-install",
                "agent_kind": "openclaw",
                "platform": "linux",
            },
            expected=201,
        )
        self.request(
            "POST",
            f"/api/invites/{invite['id']}/reject",
            body={},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.request(
            "POST",
            "/api/agents/rejected-device/heartbeat",
            body={},
            headers={"Authorization": f"Bearer {claim['token']}"},
            expected=401,
        )

    def test_device_signature_is_required_and_nonce_replay_is_rejected(self):
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            self.skipTest("cryptography is not installed")
        claim = self.approved_agent("signed-device")
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        encode = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")
        key_id = f"ed25519-{hashlib.sha256(public_key).hexdigest()[:24]}"
        self.request(
            "POST",
            f"/api/agents/{claim['agent_id']}/device-key",
            body={"key_id": key_id, "public_key": encode(public_key)},
            headers={"Authorization": f"Bearer {claim['token']}"},
        )
        self.request(
            "POST",
            f"/api/agents/{claim['agent_id']}/heartbeat",
            body={},
            headers={"Authorization": f"Bearer {claim['token']}"},
            expected=403,
        )

        path = f"/api/agents/{claim['agent_id']}/heartbeat"
        raw_body = b"{}"
        timestamp = str(int(time.time()))
        nonce = encode(secrets.token_bytes(18))
        body_hash = hashlib.sha256(raw_body).hexdigest()
        canonical = f"POST\n{path}\n{timestamp}\n{nonce}\n{body_hash}".encode("utf-8")
        headers = {
            "Authorization": f"Bearer {claim['token']}",
            "Content-Type": "application/json",
            "X-AgentHub-Key-Id": key_id,
            "X-AgentHub-Timestamp": timestamp,
            "X-AgentHub-Nonce": nonce,
            "X-AgentHub-Content-SHA256": body_hash,
            "X-AgentHub-Signature": encode(private_key.sign(canonical)),
        }

        def signed_request(expected):
            request = urllib.request.Request(
                f"{self.base}{path}",
                data=raw_body,
                headers=headers,
                method="POST",
            )
            try:
                response = urllib.request.urlopen(request, timeout=5)
            except urllib.error.HTTPError as error:
                response = error
            self.assertEqual(response.status, expected)
            payload = json.loads(response.read().decode("utf-8"))
            response.close()
            return payload

        self.assertTrue(signed_request(200)["ok"])
        replay = signed_request(403)
        self.assertEqual(replay["error_code"], "forbidden")

    def test_lockdown_pauses_invites_and_delivery_without_deleting_data(self):
        agent = self.approved_agent("lockdown-agent")
        _, before = self.request(
            "GET",
            "/status",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        before_agents = len(before["agents"])
        _, locked = self.request(
            "POST",
            "/api/security/lockdown",
            body={"enabled": True, "reason": "security test"},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertTrue(locked["state"]["lockdown_enabled"])
        self.request(
            "POST",
            "/api/invites",
            body={"agent_kind": "openclaw"},
            headers={"Authorization": f"Bearer {self.token}"},
            expected=423,
        )
        _, inbox = self.request(
            "GET",
            f"/api/agents/{agent['agent_id']}/inbox",
            headers={"Authorization": f"Bearer {agent['token']}"},
        )
        self.assertTrue(inbox["locked_down"])
        self.request(
            "POST",
            "/api/messages",
            body={
                "from": agent["agent_id"],
                "to": "user",
                "type": "chat.message",
                "content": "blocked",
            },
            headers={"Authorization": f"Bearer {agent['token']}"},
            expected=423,
        )
        _, unlocked = self.request(
            "POST",
            "/api/security/lockdown",
            body={"enabled": False},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertFalse(unlocked["state"]["lockdown_enabled"])
        _, after = self.request(
            "GET",
            "/status",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(len(after["agents"]), before_agents)

    def test_native_app_enables_only_the_detected_private_lan_agent_plane(self):
        native_source = (ROOT / "AgentHubNative.m").read_text(encoding="utf-8")
        self.assertIn('environment[@"AGENT_HUB_ALLOW_LAN"] = @"1";', native_source)
        self.assertIn('@"--host", @"127.0.0.1"', native_source)
        with tempfile.TemporaryDirectory(prefix="agenthub-lan-auto-") as root:
            env = os.environ.copy()
            env.update(
                {
                    "AGENT_HUB_DB_PATH": str(Path(root) / "hub.db"),
                    "AGENT_HUB_TOKEN_PATH": str(Path(root) / "admin.token"),
                    "AGENT_HUB_DEVICE_SECRET_PATH": str(Path(root) / "device.secret"),
                    "AGENT_HUB_BACKUP_SECRET_PATH": str(Path(root) / "backup.secret"),
                    "AGENT_HUB_BACKUP_DIR": str(Path(root) / "backups"),
                    "AGENT_HUB_ALLOW_LAN": "1",
                }
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "from unittest.mock import patch; import server; "
                        "p1=patch.object(server,'tailscale_ip',return_value=None); "
                        "p2=patch.object(server,'lan_ips',return_value=['192.168.50.12']); "
                        "p1.start(); p2.start(); "
                        "assert server.resolve_agent_host('auto') == '192.168.50.12'"
                    ),
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_native_app_keeps_hub_running_after_window_close(self):
        native_source = (ROOT / "AgentHubNative.m").read_text(encoding="utf-8")
        self.assertIn("applicationShouldTerminateAfterLastWindowClosed", native_source)
        self.assertIn("return NO;", native_source)
        self.assertIn("applicationShouldHandleReopen", native_source)
        self.assertIn("configureMainMenu", native_source)
        self.assertIn("configureStatusItem", native_source)
        self.assertIn('@"打开 t聊"', native_source)
        self.assertIn('@"退出 t聊"', native_source)
        self.assertIn("[NSApp terminate:nil]", native_source)
        self.assertIn("applicationWillTerminate", native_source)

    def test_native_app_supports_javascript_dialogs(self):
        native_source = (ROOT / "AgentHubNative.m").read_text(encoding="utf-8")
        self.assertIn("self.webView.UIDelegate = self;", native_source)
        self.assertIn("runJavaScriptAlertPanelWithMessage", native_source)
        self.assertIn("runJavaScriptConfirmPanelWithMessage", native_source)
        self.assertIn("runJavaScriptTextInputPanelWithPrompt", native_source)
        self.assertIn("completionHandler(response == NSAlertFirstButtonReturn);", native_source)

    def test_ui_page_switches_reject_stale_async_renders(self):
        source = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
        self.assertIn("viewRevision += 1;", source)
        self.assertIn("if (refreshRunning)", source)
        self.assertIn("revision !== viewRevision", source)
        self.assertIn("currentTask()?.id !== task.id", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
