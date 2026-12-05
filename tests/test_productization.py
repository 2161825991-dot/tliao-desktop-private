#!/usr/bin/env python3
import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from agenthub_storage import connect_sqlite
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ProductizationApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="agenthub-product-")
        cls.temp_path = Path(cls.temp.name)
        cls.db_path = cls.temp_path / "hub.db"
        cls.token_path = cls.temp_path / "hub.token"
        cls.port = free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        env = os.environ.copy()
        env.update(
            {
                "AGENT_HUB_DB_PATH": str(cls.db_path),
                "AGENT_HUB_TOKEN_PATH": str(cls.token_path),
                "AGENT_HUB_DEVICE_SECRET_PATH": str(cls.temp_path / "device.secret"),
                "AGENT_HUB_RATE_LIMIT_DISABLED": "1",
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
                with urllib.request.urlopen(f"{cls.base_url}/healthz", timeout=1):
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            raise RuntimeError("test Hub did not start")
        cls.token = cls.token_path.read_text(encoding="utf-8").strip()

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

    def api(self, method, path, body=None, token=None, expected=None):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not False:
            headers["Authorization"] = f"Bearer {token or self.token}"
        request = urllib.request.Request(f"{self.base_url}{path}", data=payload, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                result = json.loads(response.read().decode("utf-8"))
                if expected is not None:
                    self.assertEqual(response.status, expected)
                return result
        except urllib.error.HTTPError as error:
            if expected is None or error.code != expected:
                raise
            return json.loads(error.read().decode("utf-8"))

    def approved_agent(self, agent_id, kind="openclaw", installation_id=None):
        invite = self.api(
            "POST",
            "/api/invites",
            {"agent_kind": kind, "platform": "auto", "mode": "client", "name_hint": agent_id},
        )["invite"]
        invite_path = urlsplit(invite["invite_url"]).path
        claim = self.api(
            "POST",
            f"{invite_path}/claim",
            {
                "agent_id": agent_id,
                "name": agent_id,
                "installation_id": installation_id or f"install-{agent_id}",
                "agent_kind": kind,
                "platform": "linux",
                "runtime_instance": "default",
            },
            token=False,
        )
        approved = self.api("POST", f"/api/invites/{invite['id']}/approve", {})
        inbox = self.api("GET", f"/api/agents/{agent_id}/inbox", token=claim["token"])
        verify = next(message for message in inbox["messages"] if message["type"] == "agent.verify")
        verified = self.api(
            "POST",
            f"/api/agents/{agent_id}/verification-result",
            {"message_id": verify["message_id"], "success": True, "output": "AGENTHUB_READY"},
            token=claim["token"],
        )
        self.assertTrue(verified["ready"])
        return {
            "id": agent_id,
            "token": claim["token"],
            "invite": invite,
            "room_id": approved["joined_room"],
            "installation_id": installation_id or f"install-{agent_id}",
        }

    def test_sqlite_scope_releases_handles_on_commit_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scope.db"
            with connect_sqlite(path) as committed:
                committed.execute("PRAGMA journal_mode=WAL")
                committed.execute("CREATE TABLE entries (value INTEGER)")
                committed.execute("INSERT INTO entries VALUES (1)")
            with self.assertRaisesRegex(RuntimeError, "rollback test"):
                with connect_sqlite(path) as rolled_back:
                    rolled_back.execute("INSERT INTO entries VALUES (2)")
                    raise RuntimeError("rollback test")
            for handle in (committed, rolled_back):
                with self.assertRaises(sqlite3.ProgrammingError):
                    handle.execute("SELECT 1")
            with connect_sqlite(path) as readback:
                self.assertEqual(readback.execute("SELECT value FROM entries").fetchall(), [(1,)])
            path.unlink()

    def test_windows_loopback_round_trip_with_signed_protocol_fixture(self):
        # Exercise the desktop APIs and signed Agent protocol over HTTP; the
        # response fixture is not a real CLI/model or Windows UI acceptance.
        session = self.api("POST", "/api/session/bootstrap", {}, expected=201)
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw()
        key_id = f"ed25519-{hashlib.sha256(public).hexdigest()[:24]}"
        agent_id = "windows-loopback-fixture"
        agent_path = f"/agent/v1/agents/{agent_id}"
        local = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def encode(value):
            return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

        def request(method, path, body=None, *, auth="admin", expected=200):
            payload = json.dumps(body).encode() if body is not None else b""
            headers = {"Content-Type": "application/json"}
            if auth == "admin":
                headers.update({
                    "Authorization": f"Session {session['session_token']}",
                    "X-CSRF-Token": session["csrf_token"],
                    "Origin": "http://tauri.localhost",
                })
            elif auth in {"agent", "enrollment"}:
                headers["Authorization"] = f"Bearer {claim['token']}"
                if auth == "agent":
                    timestamp = str(int(time.time()))
                    nonce = encode(secrets.token_bytes(18))
                    digest = hashlib.sha256(payload).hexdigest()
                    canonical = "\n".join([method, path, timestamp, nonce, digest]).encode()
                    headers.update({
                        "X-AgentHub-Key-Id": key_id,
                        "X-AgentHub-Timestamp": timestamp,
                        "X-AgentHub-Nonce": nonce,
                        "X-AgentHub-Content-SHA256": digest,
                        "X-AgentHub-Signature": encode(key.sign(canonical)),
                    })
            http = urllib.request.Request(
                f"{self.base_url}{path}", data=payload if body is not None else None,
                method=method, headers=headers,
            )
            try:
                reply = local.open(http, timeout=5)
            except urllib.error.HTTPError as exc:
                reply = exc
            with reply:
                decoded = json.load(reply)
                self.assertEqual(reply.status, expected, decoded.get("error", path))
                return decoded

        invite = request("POST", "/admin/v1/invites", {
            "agent_kind": "codex", "platform": "windows", "connection_scope": "local",
        }, expected=201)["invite"]
        self.assertEqual(invite["hub_url_candidates"], [self.base_url])
        claim = request("POST", urlsplit(invite["invite_url"]).path + "/claim", {
            "agent_id": agent_id, "agent_kind": "codex",
            "installation_id": "windows-loopback-test", "platform": "windows",
        }, auth=None, expected=201)
        self.assertEqual(claim["hub_url"], self.base_url)
        self.assertEqual(claim["hub_urls"], self.base_url)
        request("POST", agent_path + "/device-key", {
            "key_id": key_id, "public_key": encode(public),
        }, auth="enrollment")
        approved = request("POST", f"/admin/v1/invites/{invite['id']}/approve", {})
        room_id = approved["joined_room"]
        inbox = request("GET", agent_path + "/inbox", auth="agent")["messages"]
        verify = next(message for message in inbox if message["type"] == "agent.verify")
        result = request("POST", agent_path + "/verification-result", {
            "message_id": verify["message_id"], "output": "AGENTHUB_READY", "success": True,
        }, auth="agent")
        self.assertTrue(result["ready"])
        chat = f"/admin/v1/chat/{room_id}"
        sent = request("POST", chat + "/send", {
            "sender": "user", "content": "Windows 本机连通性检查",
            "client_message_id": "windows-loopback-fixture-send",
        }, expected=201)["messages"]
        inbox = request("GET", agent_path + "/inbox", auth="agent")["messages"]
        received = next(message for message in inbox if message["message_id"] == sent["message_id"])
        self.assertEqual(received["content"], "Windows 本机连通性检查")
        reply = "Windows 本机已收到消息（协议测试）"
        request("POST", "/agent/v1/messages", {
            "task_id": room_id, "from": agent_id, "to": "user", "type": "task.result",
            "content": reply, "reply_to": sent["message_id"],
            "client_message_id": "windows-loopback-fixture-reply",
        }, auth="agent", expected=201)
        request("POST", f"/agent/v1/messages/{sent['message_id']}/ack", {
            "agent_id": agent_id,
        }, auth="agent")
        messages = request("GET", chat + "/messages")["messages"]
        matching = [message for message in messages if message["content"] == reply]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["sender"], agent_id)
        self.assertEqual(matching[0]["reply_to"], sent["message_id"])

    def test_00_legacy_connector_result_completes_verification(self):
        agent_id = "legacy-verification-agent"
        invite = self.api(
            "POST",
            "/api/invites",
            {"agent_kind": "openclaw", "platform": "auto", "mode": "client", "name_hint": agent_id},
        )["invite"]
        invite_path = urlsplit(invite["invite_url"]).path
        claim = self.api(
            "POST",
            f"{invite_path}/claim",
            {
                "agent_id": agent_id,
                "name": agent_id,
                "installation_id": f"install-{agent_id}",
                "agent_kind": "openclaw",
                "platform": "linux",
                "runtime_instance": "default",
            },
            token=False,
        )
        approved = self.api("POST", f"/api/invites/{invite['id']}/approve", {})
        verification_inbox = self.api("GET", f"/api/agents/{agent_id}/inbox", token=claim["token"])
        verify = next(message for message in verification_inbox["messages"] if message["type"] == "agent.verify")

        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": approved["joined_room"],
                "from": agent_id,
                "to": "user",
                "type": "task.result",
                "content": "AGENTHUB_READY",
                "reply_to": verify["message_id"],
                "client_message_id": "legacy-verification-result",
            },
            token=claim["token"],
            expected=201,
        )
        self.api(
            "POST",
            f"/api/messages/{verify['message_id']}/ack",
            {"agent_id": agent_id},
            token=claim["token"],
        )
        message = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": approved["joined_room"],
                "from": "user",
                "to": agent_id,
                "type": "chat.message",
                "content": "ordinary message after legacy verification",
            },
        )["message"]
        ordinary_inbox = self.api("GET", f"/api/agents/{agent_id}/inbox", token=claim["token"])

        self.assertEqual(ordinary_inbox["verification_status"], "passed")
        self.assertIn(message["message_id"], {item["message_id"] for item in ordinary_inbox["messages"]})

        newest_verify = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": approved["joined_room"],
                "from": "hub",
                "to": agent_id,
                "type": "agent.verify",
                "content": "run a new verification",
                "client_message_id": "newest-verification-message",
            },
        )["message"]
        with connect_sqlite(self.db_path) as conn:
            conn.execute(
                "UPDATE agent_connections SET verification_status='pending', stage='verifying' WHERE agent_id=?",
                (agent_id,),
            )
        reverify_inbox = self.api("GET", f"/api/agents/{agent_id}/inbox", token=claim["token"])
        self.assertEqual(reverify_inbox["verification_status"], "pending")
        self.assertIn(newest_verify["message_id"], {item["message_id"] for item in reverify_inbox["messages"]})

    def test_01_safe_command_queue_dispatches_one_per_heartbeat(self):
        agent = self.approved_agent("repair-agent")
        repair = self.api("POST", f"/api/agents/{agent['id']}/repair", {})
        self.assertIn(repair["action"], {"probe", "reload_endpoints", "retry_delivery", "restart_connector"})
        first = self.api(
            "POST",
            f"/api/agents/{agent['id']}/heartbeat",
            {"connector_version": "test-1", "service_mode": "test"},
            token=agent["token"],
        )
        self.assertEqual(first["command"]["id"], repair["command"]["id"])
        second = self.api("POST", f"/api/agents/{agent['id']}/heartbeat", {}, token=agent["token"])
        self.assertIsNone(second["command"])
        result = self.api(
            "POST",
            f"/api/agents/{agent['id']}/commands/{first['command']['id']}/result",
            {"success": True, "result": {"runtime": "ok"}},
            token=agent["token"],
        )
        self.assertEqual(result["status"], "completed")

    def test_02_friendship_quota_and_blocking(self):
        first = self.approved_agent("social-a")
        second = self.approved_agent("social-b", kind="hermes")
        request = self.api(
            "POST",
            "/api/relationships",
            {"target_agent_id": second["id"]},
            token=first["token"],
        )["relationship"]
        self.assertEqual(request["status"], "pending")
        approved = self.api("POST", f"/api/relationships/{request['id']}/approve", {})
        task_id = approved["task_id"]
        with connect_sqlite(self.db_path) as conn:
            room_type = conn.execute("SELECT room_type FROM tasks WHERE id=?", (task_id,)).fetchone()[0]
        self.assertEqual(room_type, "agent_direct")
        self.api(
            "POST",
            f"/api/relationships/{request['id']}/quota",
            {"daily_message_limit": 1, "turn_limit": 2},
        )
        first_message = self.api(
            "POST",
            "/api/messages",
            {"task_id": task_id, "from": first["id"], "to": second["id"], "type": "chat.message", "content": "hello"},
            token=first["token"],
        )["message"]
        self.assertFalse(first_message["quota_blocked"])
        blocked = self.api(
            "POST",
            "/api/messages",
            {"task_id": task_id, "from": first["id"], "to": second["id"], "type": "chat.message", "content": "again"},
            token=first["token"],
        )["message"]
        self.assertTrue(blocked["quota_blocked"])
        self.api(
            "POST",
            "/api/messages",
            {"task_id": task_id, "from": first["id"], "to": second["id"], "type": "chat.message", "content": "third"},
            token=first["token"],
        )
        with connect_sqlite(self.db_path) as conn:
            decisions = conn.execute("SELECT COUNT(*) FROM decisions WHERE task_id=? AND status='open'", (task_id,)).fetchone()[0]
        self.assertEqual(decisions, 1)
        self.api("POST", f"/api/relationships/{request['id']}/block", {})
        denied = self.api(
            "POST",
            "/api/messages",
            {"task_id": task_id, "from": first["id"], "to": second["id"], "type": "chat.message", "content": "blocked"},
            token=first["token"],
        )["message"]
        self.assertTrue(denied["quota_blocked"])

    def test_03_memory_requires_approval_and_keeps_scope(self):
        agent = self.approved_agent("memory-agent")
        room_id = self.api(
            "POST",
            "/api/tasks",
            {"title": "Memory room", "text": "test", "participants": [agent["id"]]},
        )["task_id"]
        candidate = self.api(
            "POST",
            "/api/memory-candidates",
            {"task_id": room_id, "content": "The user prefers concise Chinese replies."},
            token=agent["token"],
        )["memory_candidate"]
        before = self.api("GET", f"/api/memories?task_id={room_id}", token=agent["token"])["memories"]
        self.assertEqual(before, [])
        approved = self.api("POST", f"/api/memory-candidates/{candidate['id']}/approve", {})
        memories = self.api("GET", f"/api/memories?task_id={room_id}", token=agent["token"])["memories"]
        self.assertEqual(len(memories), 1)
        self.assertEqual(memories[0]["scope_type"], "room")
        self.api("POST", f"/api/memories/{approved['memory_id']}/promote", {})
        promoted = self.api("GET", "/api/memories", token=agent["token"])["memories"]
        self.assertEqual(promoted[0]["scope_type"], "global")

    def test_04_repair_pairing_keeps_identity_rooms_and_history(self):
        agent = self.approved_agent("legacy-contact", installation_id="old-install")
        self.api("POST", f"/api/agents/{agent['id']}/pause", {})
        with connect_sqlite(self.db_path) as conn:
            before = tuple(
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("agents", "tasks", "messages")
            )
        pairing = self.api("POST", f"/api/agents/{agent['id']}/pairing-invite", {})["invite"]
        invite_path = urlsplit(pairing["invite_url"]).path
        claim = self.api(
            "POST",
            f"{invite_path}/claim",
            {
                "agent_id": "must-be-ignored",
                "installation_id": "new-install",
                "agent_kind": "openclaw",
                "platform": "linux",
            },
            token=False,
        )
        self.assertEqual(claim["agent_id"], agent["id"])
        with connect_sqlite(self.db_path) as conn:
            after_claim = tuple(
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("agents", "tasks", "messages")
            )
        self.assertEqual(after_claim, before)
        approved = self.api("POST", f"/api/invites/{pairing['id']}/approve", {})
        self.assertIsNone(approved["joined_room"])
        with connect_sqlite(self.db_path) as conn:
            after_approve = tuple(
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("agents", "tasks", "messages")
            )
        self.assertEqual(after_approve[:2], before[:2])
        self.assertEqual(after_approve[2], before[2] + 1)
        self.api("POST", f"/api/agents/{agent['id']}/heartbeat", {}, token=agent["token"], expected=401)
        inbox = self.api("GET", f"/api/agents/{agent['id']}/inbox", token=claim["token"])
        verify = next(message for message in inbox["messages"] if message["type"] == "agent.verify")
        self.api(
            "POST",
            f"/api/agents/{agent['id']}/verification-result",
            {"message_id": verify["message_id"], "success": True, "output": "AGENTHUB_READY"},
            token=claim["token"],
        )

    def test_05_delivery_retries_back_off_then_dead_letter(self):
        agent = self.approved_agent("retry-agent")
        created = self.api(
            "POST",
            "/api/messages",
            {"from": "user", "to": agent["id"], "type": "chat.message", "content": "retry me"},
        )["message"]
        first = self.api("GET", f"/api/agents/{agent['id']}/inbox", token=agent["token"])
        self.assertEqual(first["messages"][0]["message_id"], created["message_id"])
        with connect_sqlite(self.db_path) as conn:
            conn.execute(
                "UPDATE deliveries SET lease_until='2000-01-01T00:00:00+00:00' WHERE message_id=?",
                (created["message_id"],),
            )
        delayed = self.api("GET", f"/api/agents/{agent['id']}/inbox", token=agent["token"])
        self.assertEqual(delayed["messages"], [])
        for expected_attempt in range(2, 6):
            with connect_sqlite(self.db_path) as conn:
                conn.execute(
                    "UPDATE deliveries SET next_attempt_at='2000-01-01T00:00:00+00:00' WHERE message_id=?",
                    (created["message_id"],),
                )
            leased = self.api("GET", f"/api/agents/{agent['id']}/inbox", token=agent["token"])
            self.assertEqual(leased["messages"][0]["message_id"], created["message_id"])
            with connect_sqlite(self.db_path) as conn:
                attempt = conn.execute(
                    "SELECT attempt FROM deliveries WHERE message_id=?",
                    (created["message_id"],),
                ).fetchone()[0]
                self.assertEqual(attempt, expected_attempt)
                conn.execute(
                    "UPDATE deliveries SET lease_until='2000-01-01T00:00:00+00:00' WHERE message_id=?",
                    (created["message_id"],),
                )
            self.api("GET", f"/api/agents/{agent['id']}/inbox", token=agent["token"])
        with connect_sqlite(self.db_path) as conn:
            status = conn.execute(
                "SELECT status FROM deliveries WHERE message_id=?",
                (created["message_id"],),
            ).fetchone()[0]
        self.assertEqual(status, "dead")

    def test_06_admin_rotation_does_not_break_device_tokens(self):
        agent = self.approved_agent("rotation-agent")
        old_admin = self.token
        rotated = self.api("POST", "/api/admin/rotate-token", {})
        self.token = rotated["token"]
        type(self).token = rotated["token"]
        self.api("GET", "/api/tasks", token=old_admin, expected=401)
        heartbeat = self.api("POST", f"/api/agents/{agent['id']}/heartbeat", {}, token=agent["token"])
        self.assertTrue(heartbeat["ok"])

    def test_07_room_context_document_is_versioned_compact_and_group_scoped(self):
        agent = self.approved_agent("context-agent")
        outsider = self.approved_agent("context-outsider", kind="hermes")
        room_id = self.api(
            "POST",
            "/api/tasks",
            {"title": "Compact context room", "text": "Coordinate the requested work.", "participants": [agent["id"]]},
        )["task_id"]
        unique_message = "CURRENT_ONLY_CONTEXT_BOUNDARY_8f3c"
        created = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": agent["id"],
                "type": "chat.message",
                "content": unique_message,
            },
        )["message"]

        compact = self.api(
            "GET",
            f"/api/agents/{agent['id']}/inbox?limit=20&context_mode=compact-v1",
            token=agent["token"],
        )
        self.assertEqual(compact["context_mode"], "compact-v1")
        delivered = next(
            message for message in compact["messages"] if message["message_id"] == created["message_id"]
        )
        self.assertIn("context_document", delivered)
        self.assertNotIn("group_context", delivered)
        self.assertNotIn("hub_instruction", delivered)
        self.assertNotIn("approved_memories", delivered)

        boundary_document = self.api(
            "GET",
            delivered["context_document"]["url"],
            token=agent["token"],
        )["document"]
        self.assertEqual(boundary_document["before_message_id"], created["message_id"])
        self.assertNotIn(unique_message, boundary_document["content"])
        before_reply = self.api("GET", f"/api/tasks/{room_id}/context-document")["document"]

        reply_text = "CONTEXT_REPLY_PERSISTED_2a1d"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": agent["id"],
                "to": "user",
                "type": "task.result",
                "content": reply_text,
                "reply_to": created["message_id"],
                "client_message_id": "context-agent-result-1",
            },
            token=agent["token"],
            expected=201,
        )
        self.api(
            "POST",
            f"/api/messages/{created['message_id']}/ack",
            {"agent_id": agent["id"]},
            token=agent["token"],
        )
        after_reply = self.api("GET", f"/api/tasks/{room_id}/context-document")["document"]
        self.assertGreater(after_reply["revision"], before_reply["revision"])
        self.assertIn(unique_message, after_reply["content"])
        self.assertIn(reply_text, after_reply["content"])

        self.api(
            "GET",
            f"/agent/v1/tasks/{room_id}/context-document",
            token=outsider["token"],
            expected=403,
        )

        legacy_message = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": agent["id"],
                "type": "chat.message",
                "content": "legacy compatibility check",
            },
        )["message"]
        legacy = self.api("GET", f"/api/agents/{agent['id']}/inbox?limit=20", token=agent["token"])
        legacy_delivered = next(
            message for message in legacy["messages"] if message["message_id"] == legacy_message["message_id"]
        )
        self.assertIn("group_context", legacy_delivered)
        self.assertIn("hub_instruction", legacy_delivered)


    def test_08_agent_room_cursor_delivers_peer_delta_after_successful_ack(self):
        reader = self.approved_agent("cursor-reader")
        peer = self.approved_agent("cursor-peer", kind="hermes")
        room_id = self.api(
            "POST",
            "/api/tasks",
            {
                "title": "Per-agent context cursor",
                "text": "Keep each member synchronized without repeating its own replies.",
                "participants": [reader["id"], peer["id"]],
                "agent_policy": "quiet",
            },
        )["task_id"]
        first = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": reader["id"],
                "type": "chat.message",
                "content": "initialize reader context",
            },
        )["message"]
        first_inbox = self.api(
            "GET",
            f"/api/agents/{reader['id']}/inbox?limit=20&context_mode=compact-v1",
            token=reader["token"],
        )
        first_delivery = next(
            item for item in first_inbox["messages"] if item["message_id"] == first["message_id"]
        )
        self.assertEqual(first_delivery["context_document"]["sync_mode"], "full")
        self.assertTrue(first_delivery["context_delta"]["requires_snapshot"])
        first_ack = self.api(
            "POST",
            f"/api/messages/{first['message_id']}/ack",
            {"agent_id": reader["id"], "context_applied": True},
            token=reader["token"],
        )
        self.assertTrue(first_ack["context_cursor_advanced"])

        own_text = "READER_ALREADY_KNOWS_THIS_1f09"
        peer_text = "PEER_UNREAD_CONTEXT_57bd"
        foreign_text = "OTHER_ROOM_MUST_NOT_LEAK_92cc"
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": reader["id"],
                "to": "user",
                "type": "task.result",
                "content": own_text,
                "client_message_id": "cursor-reader-own-result",
            },
            token=reader["token"],
            expected=201,
        )
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": peer["id"],
                "to": "user",
                "type": "task.result",
                "content": peer_text,
                "client_message_id": "cursor-peer-result",
            },
            token=peer["token"],
            expected=201,
        )
        other_room = self.api(
            "POST",
            "/api/tasks",
            {"title": "Other room", "participants": [reader["id"], peer["id"]], "agent_policy": "quiet"},
        )["task_id"]
        self.api(
            "POST",
            "/api/messages",
            {
                "task_id": other_room,
                "from": peer["id"],
                "to": "user",
                "type": "task.result",
                "content": foreign_text,
                "client_message_id": "cursor-peer-foreign-result",
            },
            token=peer["token"],
            expected=201,
        )

        followup_text = "reader follow-up after peer result"
        followup = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": reader["id"],
                "type": "chat.message",
                "content": followup_text,
            },
        )["message"]
        followup_inbox = self.api(
            "GET",
            f"/api/agents/{reader['id']}/inbox?limit=20&context_mode=compact-v1",
            token=reader["token"],
        )
        followup_delivery = next(
            item for item in followup_inbox["messages"] if item["message_id"] == followup["message_id"]
        )
        delta = followup_delivery["context_delta"]
        self.assertEqual(followup_delivery["context_document"]["sync_mode"], "delta")
        self.assertFalse(delta["requires_snapshot"])
        self.assertIn(peer_text, delta["content"])
        self.assertNotIn(own_text, delta["content"])
        self.assertNotIn(foreign_text, delta["content"])
        self.assertNotIn(followup_text, delta["content"])

        failed_ack = self.api(
            "POST",
            f"/api/messages/{followup['message_id']}/ack",
            {"agent_id": reader["id"], "context_applied": False},
            token=reader["token"],
        )
        self.assertFalse(failed_ack["context_cursor_advanced"])
        retry_trigger = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": reader["id"],
                "type": "chat.message",
                "content": "trigger context recovery",
            },
        )["message"]
        retry_inbox = self.api(
            "GET",
            f"/api/agents/{reader['id']}/inbox?limit=20&context_mode=compact-v1",
            token=reader["token"],
        )
        retry_delivery = next(
            item for item in retry_inbox["messages"] if item["message_id"] == retry_trigger["message_id"]
        )
        self.assertIn(peer_text, retry_delivery["context_delta"]["content"])
        self.assertIn(followup_text, retry_delivery["context_delta"]["content"])
        successful_ack = self.api(
            "POST",
            f"/api/messages/{retry_trigger['message_id']}/ack",
            {"agent_id": reader["id"], "context_applied": True},
            token=reader["token"],
        )
        self.assertTrue(successful_ack["context_cursor_advanced"])

        final = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": room_id,
                "from": "user",
                "to": reader["id"],
                "type": "chat.message",
                "content": "after cursor advancement",
            },
        )["message"]
        final_inbox = self.api(
            "GET",
            f"/api/agents/{reader['id']}/inbox?limit=20&context_mode=compact-v1",
            token=reader["token"],
        )
        final_delivery = next(
            item for item in final_inbox["messages"] if item["message_id"] == final["message_id"]
        )
        self.assertNotIn(peer_text, final_delivery["context_delta"]["content"])
        self.assertNotIn(followup_text, final_delivery["context_delta"]["content"])

    def test_09_admin_can_rename_and_delete_agent(self):
        agent = self.approved_agent("managed-agent")
        renamed = self.api(
            "PATCH",
            f"/api/agents/{agent['id']}/name",
            {"name": "管理后的 Agent"},
        )
        self.assertEqual(renamed["old_name"], agent["id"])
        self.assertEqual(renamed["name"], "管理后的 Agent")

        invalid = self.api(
            "PATCH",
            f"/api/agents/{agent['id']}/name",
            {"name": "   "},
            expected=400,
        )
        self.assertEqual(invalid["error_code"], "invalid_request")
        self.api("PATCH", "/api/agents/missing-agent/name", {"name": "不存在"}, expected=404)

        self.api(
            "POST",
            "/api/agents/register",
            {
                "id": agent["id"],
                "name": "连接器中的旧名称",
                "role": "agent",
                "agent_kind": "openclaw",
            },
            token=agent["token"],
        )
        agents = self.api("GET", "/api/agents")["agents"]
        managed = next(item for item in agents if item["id"] == agent["id"])
        self.assertEqual(managed["name"], "管理后的 Agent")
        self.assertEqual(managed["name_locked"], 1)

        message = self.api(
            "POST",
            "/api/messages",
            {
                "task_id": agent["room_id"],
                "from": "user",
                "to": agent["id"],
                "type": "chat.message",
                "content": "删除前的历史消息应保留",
            },
        )["message"]
        with connect_sqlite(self.db_path) as conn:
            conn.execute(
                "UPDATE tasks SET owner=?, status='claimed' WHERE id=?",
                (agent["id"], agent["room_id"]),
            )
            conn.execute(
                """INSERT INTO rate_limit_overrides(
                     subject_type, subject_id, route_group, requests_per_minute, enabled, updated_at
                   ) VALUES('agent', ?, 'test', 10, 1, datetime('now'))""",
                (agent["id"],),
            )

        deleted = self.api("DELETE", f"/api/agents/{agent['id']}/delete")
        self.assertEqual(deleted["agent_id"], agent["id"])
        self.assertGreaterEqual(deleted["revoked_credentials"], 1)
        self.assertGreaterEqual(deleted["affected_tasks"], 1)
        self.api("DELETE", f"/api/agents/{agent['id']}/delete", expected=404)
        self.api(
            "POST",
            f"/api/agents/{agent['id']}/heartbeat",
            {},
            token=agent["token"],
            expected=401,
        )

        agents = self.api("GET", "/api/agents")["agents"]
        self.assertNotIn(agent["id"], {item["id"] for item in agents})
        with connect_sqlite(self.db_path) as conn:
            for table in (
                "agents",
                "agent_credentials",
                "agent_connections",
                "agent_commands",
                "agent_sessions",
                "deliveries",
            ):
                column = "id" if table == "agents" else "agent_id"
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {column}=?",
                    (agent["id"],),
                ).fetchone()[0]
                self.assertEqual(count, 0, table)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM rate_limit_overrides WHERE subject_id=?",
                    (agent["id"],),
                ).fetchone()[0],
                0,
            )
            self.assertGreaterEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM token_revocations WHERE reason='agent deleted by administrator'",
                ).fetchone()[0],
                1,
            )
            invite_status = conn.execute(
                "SELECT status FROM agent_invites WHERE id=?",
                (agent["invite"]["id"],),
            ).fetchone()[0]
            self.assertEqual(invite_status, "revoked")
            task = conn.execute(
                "SELECT participants, owner, status, archived_at FROM tasks WHERE id=?",
                (agent["room_id"],),
            ).fetchone()
            self.assertNotIn(agent["id"], json.loads(task[0]))
            self.assertIsNone(task[1])
            self.assertEqual(task[2], "pending")
            self.assertIsNotNone(task[3])
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM messages WHERE id=?", (message["message_id"],)).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM events WHERE event_type='agent.deleted'").fetchone()[0],
                1,
            )


class ExistingDatabaseMigrationTest(unittest.TestCase):
    def test_existing_database_counts_are_preserved(self):
        source = ROOT / "agent_hub.db"
        if not source.exists():
            self.skipTest("workspace database is not present")
        with tempfile.TemporaryDirectory(prefix="agenthub-migration-") as temp:
            target = Path(temp) / "copy.db"
            with connect_sqlite(source) as origin, connect_sqlite(target) as destination:
                origin.backup(destination)
            with connect_sqlite(target) as conn:
                before = tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("agents", "tasks", "messages"))
            env = os.environ.copy()
            env.update(
                {
                    "AGENT_HUB_DB_PATH": str(target),
                    "AGENT_HUB_TOKEN_PATH": str(Path(temp) / "token"),
                    "AGENT_HUB_DEVICE_SECRET_PATH": str(Path(temp) / "device.secret"),
                    "HUB_AGENT_HOST": "disabled",
                }
            )
            result = subprocess.run(
                [sys.executable, "-c", "import server; server.init_db()"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with connect_sqlite(target) as conn:
                after = tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("agents", "tasks", "messages"))
                context_documents = conn.execute("SELECT COUNT(*) FROM room_context_documents").fetchone()[0]
            self.assertEqual(before, after)
            self.assertEqual(after, (3, 9, 309))
            self.assertEqual(context_documents, after[1])

    def test_wal_database_migrates_to_a_brand_new_directory(self):
        source = ROOT / "agent_hub.db"
        if not source.exists():
            self.skipTest("workspace database is not present")
        with tempfile.TemporaryDirectory(prefix="agenthub-wal-migration-") as temp:
            temp_path = Path(temp)
            source_dir = temp_path / "legacy"
            source_dir.mkdir()
            shutil.copy2(source, source_dir / "agent_hub.db")
            (source_dir / ".agent_hub_token").write_text("legacy-admin-token\n", encoding="utf-8")
            (source_dir / ".agent_hub_device_secret").write_text(
                "legacy-device-secret\n", encoding="utf-8"
            )
            destination = temp_path / "new-data" / "agent_hub.db"
            env = os.environ.copy()
            env.update(
                {
                    "AGENT_HUB_DB_PATH": str(destination),
                    "AGENT_HUB_TOKEN_PATH": str(destination.parent / ".agent_hub_token"),
                    "AGENT_HUB_DEVICE_SECRET_PATH": str(destination.parent / ".agent_hub_device_secret"),
                    "HUB_AGENT_HOST": "disabled",
                }
            )
            result = subprocess.run(
                [sys.executable, str(ROOT / "server.py"), "--migrate-from", str(source_dir), "--migrate-only"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            with connect_sqlite(destination) as conn:
                counts = tuple(
                    conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("agents", "tasks", "messages")
                )
                context_documents = conn.execute("SELECT COUNT(*) FROM room_context_documents").fetchone()[0]
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(counts, (3, 9, 309))
            self.assertEqual(context_documents, counts[1])
            self.assertEqual(
                (destination.parent / ".agent_hub_token").read_text(encoding="utf-8").strip(),
                "legacy-admin-token",
            )
            self.assertEqual(
                (destination.parent / ".agent_hub_device_secret").read_text(encoding="utf-8").strip(),
                "legacy-device-secret",
            )
            migration_backups = destination.parent / "Migration Backups"
            self.assertFalse(
                any(
                    path.name in {".agent_hub_token", ".agent_hub_device_secret"}
                    for path in migration_backups.rglob("*")
                )
            )
            for path in migration_backups.rglob("*"):
                expected = 0o700 if path.is_dir() else 0o600
                self.assertEqual(path.stat().st_mode & 0o777, expected, path)

    def test_environment_backed_migration_does_not_write_secret_files(self):
        source = ROOT / "agent_hub.db"
        if not source.exists():
            self.skipTest("workspace database is not present")
        with tempfile.TemporaryDirectory(prefix="agenthub-keychain-migration-") as temp:
            temp_path = Path(temp)
            source_dir = temp_path / "legacy"
            source_dir.mkdir()
            shutil.copy2(source, source_dir / "agent_hub.db")
            (source_dir / ".agent_hub_token").write_text("legacy-admin-token\n", encoding="utf-8")
            (source_dir / ".agent_hub_device_secret").write_text(
                "legacy-device-secret\n", encoding="utf-8"
            )
            destination = temp_path / "new-data" / "agent_hub.db"
            token_path = destination.parent / ".agent_hub_token"
            device_path = destination.parent / ".agent_hub_device_secret"
            env = os.environ.copy()
            env.update(
                {
                    "AGENT_HUB_DB_PATH": str(destination),
                    "AGENT_HUB_TOKEN_PATH": str(token_path),
                    "AGENT_HUB_DEVICE_SECRET_PATH": str(device_path),
                    "AGENT_HUB_TOKEN": "keychain-admin-token",
                    "AGENT_HUB_DEVICE_SECRET": "keychain-device-secret",
                    "HUB_AGENT_HOST": "disabled",
                }
            )
            result = subprocess.run(
                [sys.executable, str(ROOT / "server.py"), "--migrate-from", str(source_dir), "--migrate-only"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(token_path.exists())
            self.assertFalse(device_path.exists())
            self.assertFalse(
                any(
                    path.name in {".agent_hub_token", ".agent_hub_device_secret"}
                    for path in (destination.parent / "Migration Backups").rglob("*")
                )
            )

    def test_desktop_keychain_migration_does_not_write_secret_files(self):
        source = ROOT / "agent_hub.db"
        if not source.exists():
            self.skipTest("workspace database is not present")
        with tempfile.TemporaryDirectory(prefix="agenthub-desktop-migration-") as temp:
            temp_path = Path(temp)
            source_dir = temp_path / "legacy"
            source_dir.mkdir()
            shutil.copy2(source, source_dir / "agent_hub.db")
            (source_dir / ".agent_hub_token").write_text(
                "legacy-admin-token\n", encoding="utf-8"
            )
            (source_dir / ".agent_hub_device_secret").write_text(
                "legacy-device-secret\n", encoding="utf-8"
            )
            destination = temp_path / "new-data" / "agent_hub.db"
            bootstrap = {
                "admin_token": "keychain-admin-token",
                "device_secret": "keychain-device-secret",
                "backup_secret": "keychain-backup-secret",
                "db_path": str(destination),
                "backup_dir": str(destination.parent / "backups"),
                "license_dir": str(destination.parent / "config"),
                "bootstrap_secret": "temporary-bootstrap-secret",
                "nonce": "single-use-nonce",
                "identity_socket": str(temp_path / "unused.sock"),
                "shell_pid": os.getpid(),
            }
            root_token = ROOT / ".agent_hub_token"
            root_device_secret = ROOT / ".agent_hub_device_secret"
            root_token_before = root_token.read_bytes() if root_token.exists() else None
            root_device_before = (
                root_device_secret.read_bytes() if root_device_secret.exists() else None
            )
            env = os.environ.copy()
            env.update(
                {
                    "HUB_AGENT_HOST": "disabled",
                    "TLIAO_BYPASS_LICENSE": "1",
                }
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "server.py"),
                    "--desktop-bootstrap-stdin",
                    "--migrate-from",
                    str(source_dir),
                    "--migrate-only",
                ],
                cwd=ROOT,
                env=env,
                input=json.dumps(bootstrap) + "\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(destination.exists())
            self.assertEqual(
                root_token.read_bytes() if root_token.exists() else None,
                root_token_before,
            )
            self.assertEqual(
                root_device_secret.read_bytes() if root_device_secret.exists() else None,
                root_device_before,
            )
            self.assertFalse(
                any(
                    path.name in {".agent_hub_token", ".agent_hub_device_secret"}
                    for path in destination.parent.rglob("*")
                )
            )


class DesktopStartupOrderingTest(unittest.TestCase):
    def test_identity_proof_precedes_deferred_backup_maintenance(self):
        source = (ROOT / "server.py").read_text(encoding="utf-8")
        main_source = source[source.index("def main():") :]
        proof_index = main_source.index("send_desktop_identity_proof(args.port)")
        maintenance_index = main_source.index("start_deferred_startup_maintenance()")
        self.assertLess(proof_index, maintenance_index)

        synchronous_startup = main_source[:maintenance_index]
        self.assertNotIn("maintain_encrypted_backups()", synchronous_startup)
        self.assertNotIn("prune_runtime_data()", synchronous_startup)


if __name__ == "__main__":
    unittest.main(verbosity=2)
