import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import server


class WindowsSingleHostInvitationTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="tliao-local-invite-"))
        self.enterContext(patch.multiple(
            server,
            DB_PATH=Path(folder) / "hub.db",
            ACTIVE_AGENT_HOST="192.168.1.20",
            ACTIVE_AGENT_PORT=8766,
        ))
        server.init_db()

    def request(self, method, path, *, body=None, admin=False, plane="admin", ip="127.0.0.1"):
        host, port = ("127.0.0.1", 8765) if plane == "admin" else ("192.168.1.20", 8766)
        data = json.dumps(body).encode() if body is not None else b""
        headers = {"Host": f"{host}:{port}"}
        if body is not None:
            headers.update({"Content-Type": "application/json", "Content-Length": str(len(data))})
        if admin:
            headers["Authorization"] = f"Bearer {server.AGENT_TOKEN}"
        handler = server.ASGIHubHandler(
            method=method, raw_path=path, headers=headers.items(), body=data,
            client_address=ip, server_address=(host, port), plane=plane,
        )
        handler.dispatch(method)
        response = handler.finish_response()
        return response.status_code, json.loads(response.body)

    def create_invite(self, scope):
        status, reply = self.request("POST", "/admin/v1/invites", admin=True, body={
            "agent_kind": "codex", "platform": "windows", "connection_scope": scope,
        })
        self.assertEqual(status, 201, reply.get("error"))
        return reply["invite"]

    def test_local_invite_stays_on_loopback_after_claim_and_rejects_private_network(self):
        invite = self.create_invite("local")
        path = urlsplit(invite["invite_url"]).path
        local = "http://127.0.0.1:8765"
        self.assertEqual(invite["hub_url_candidates"], [local])
        self.assertTrue(invite["invite_url"].startswith(local + "/"))
        self.assertIn("-RawBase", invite["bootstrap"]["commands"]["windows_powershell"])

        for method, target, body in (
            ("GET", path, None),
            ("POST", path + "/progress", {"stage": "preflight"}),
            ("POST", path + "/claim", {"agent_id": "windows-local"}),
        ):
            with self.subTest(method=method, path=target):
                status, _ = self.request(method, target, body=body, plane="agent", ip="192.168.1.21")
                self.assertEqual(status, 404)

        status, readback = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(readback["invite"]["hub_url_candidates"], [local])
        status, claim = self.request("POST", path + "/claim", body={
            "agent_id": "windows-local", "installation_id": "windows-local-test",
            "agent_kind": "codex", "platform": "windows",
        })
        self.assertEqual(status, 201, claim.get("error"))
        self.assertEqual(claim["hub_url"], local)
        self.assertEqual(claim["hub_urls"], local)
        self.assertEqual(claim["approval_status"], "pending")
        status, result = self.request("POST", f"/admin/v1/invites/{invite['id']}/approve", admin=True, body={})
        self.assertEqual(status, 200, result.get("error"))
        with server.db() as conn:
            conn.execute("UPDATE agents SET enabled=0 WHERE id=?", (claim["agent_id"],))
        status, repaired = self.request(
            "POST", f"/admin/v1/agents/{claim['agent_id']}/pairing-invite", admin=True, body={}
        )
        self.assertEqual(status, 201, repaired.get("error"))
        self.assertEqual(repaired["invite"]["hub_url_candidates"], [local])

    def test_remote_invite_keeps_configured_private_origin(self):
        invite = self.create_invite("auto")
        self.assertEqual(invite["hub_url"], "http://192.168.1.20:8766")
        self.assertEqual(invite["hub_url_candidates"], ["http://192.168.1.20:8766", "http://127.0.0.1:8765"])
