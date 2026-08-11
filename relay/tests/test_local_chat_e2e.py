"""One-process proof of the encrypted mobile -> Relay -> Hub chat loop.

This test deliberately uses the real Relay HTTP routes, the desktop Relay
supervisor, the Hub's production chat business functions, and the shared wire
crypto.  No plaintext shortcut or /admin/v1 mobile access is involved.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from app.db import engine
from app.security import utcnow

from .helpers import authenticate, headers, raw_json, signed_headers


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agenthub_relay  # noqa: E402
import agenthub_relay_transport  # noqa: E402
import server  # noqa: E402
from tliao_relay_crypto import (  # noqa: E402
    canonical_json,
    derive_pairing_key,
    encode_base64,
    envelope_aad,
    open_payload,
    seal_payload,
    sign_envelope,
    verify_envelope_signature,
)


MOBILE_MESSAGE = "手机端到真实 Agent 的加密测试消息"
AGENT_REPLY = "真实 Agent 回复已通过加密链路返回手机"


class ClientRelayTransport(agenthub_relay_transport.RelayHttpTransport):
    """Run the production desktop HTTP transport against FastAPI TestClient."""

    def __init__(self, client, signer):
        super().__init__("http://127.0.0.1:8080", signer)
        self.client = client

    def execute(self, signed):
        target = signed.path + (("?" + signed.query) if signed.query else "")
        response = self.client.request(
            signed.method,
            target,
            content=(signed.body or None),
            headers=signed.headers,
        )
        if response.status_code >= 400:
            try:
                error = response.json()["error"]
                code = str(error.get("code") or "relay_http_error")
                message = str(error.get("message") or "Relay rejected the request")
            except Exception:
                code = "relay_http_error"
                message = f"Relay returned HTTP {response.status_code}"
            raise agenthub_relay_transport.RelayTransportError(
                message, status=response.status_code, code=code
            )
        return response.json() if response.content else None


def _mobile_envelope(
    *,
    workspace_id,
    hub_device_id,
    mobile_device_id,
    counter,
    command,
    content_key,
    signing_private,
):
    now = utcnow().replace(microsecond=0)
    outer = {
        "version": 1,
        "envelope_id": str(uuid.uuid4()),
        "workspace_id": workspace_id,
        "sender_device_id": mobile_device_id,
        "recipient_device_id": hub_device_id,
        "device_counter": counter,
        "kind": "command",
        "key_id": "pairwise-v1",
        "nonce": encode_base64(b"mobile-to-hub-nonce-v1!!"),
        "ciphertext": "",
        "signature": "",
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": "",
    }
    outer["expires_at"] = (now + timedelta(hours=1)).isoformat().replace(
        "+00:00", "Z"
    )
    outer["ciphertext"] = encode_base64(
        seal_payload(
            canonical_json(command),
            content_key=content_key,
            nonce=base64.b64decode(outer["nonce"]),
            aad=envelope_aad(outer),
        )
    )
    outer["signature"] = sign_envelope(
        outer,
        signing_private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        ),
    )
    return outer


def _open_hub_events(items, *, content_key, hub_signing_public):
    opened = []
    for routed in items:
        envelope = routed["envelope"]
        if envelope["kind"] not in {"event", "snapshot"}:
            continue
        verify_envelope_signature(envelope, hub_signing_public)
        plaintext = open_payload(
            base64.b64decode(envelope["ciphertext"]),
            content_key=content_key,
            nonce=base64.b64decode(envelope["nonce"]),
            aad=envelope_aad(envelope),
        )
        opened.append(json.loads(plaintext))
    return opened


def test_mobile_can_chat_with_agent_through_ciphertext_only_local_relay(
    client, tmp_path, caplog
):
    master_secret = "desktop-keychain-device-secret-" + "e" * 48
    desktop_db = tmp_path / "desktop-hub.db"
    original = (
        server.DB_PATH,
        server.RELAY_CONFIG,
        server.DEVICE_TOKEN_SECRET,
    )
    server.DB_PATH = desktop_db
    server.DEVICE_TOKEN_SECRET = master_secret
    server.RELAY_CONFIG = agenthub_relay.RelayConfig(
        enabled=True,
        relay_url="http://127.0.0.1:8080",
        workspace_id="",
    )
    try:
        server.init_db()

        def connection():
            conn = sqlite3.connect(desktop_db)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            return conn

        with connection() as conn:
            hub = agenthub_relay.ensure_relay_identity(
                conn,
                master_secret,
                relay_url="http://127.0.0.1:8080",
                enabled=True,
            )
        transport = ClientRelayTransport(
            client, agenthub_relay_transport.RelayRequestSigner(hub)
        )

        tokens = authenticate(client, "mobile-chat-e2e@example.com")
        mobile_signing = Ed25519PrivateKey.generate()
        mobile_exchange = X25519PrivateKey.generate()
        mobile_device_id = "mobile-e2e"
        mobile_signing_public = mobile_signing.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        mobile_exchange_public = mobile_exchange.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

        pairing = transport.create_pairing(
            "E2E Hub", encode_base64(b"pairing-nonce-e2e-00001"), "pairing-e2e"
        )
        workspace_id = pairing["workspace_id"]
        pairing_id = pairing["pairing"]["pairing_id"]
        claimed = client.post(
            "/v1/pairings/claim",
            json={
                "pairing_id": pairing_id,
                "nonce": pairing["pairing"]["nonce"],
                "hub_signature": pairing["pairing"]["hub_signature"],
                "device_id": mobile_device_id,
                "display_name": "E2E Phone",
                "signing_public_key": encode_base64(mobile_signing_public),
                "encryption_public_key": encode_base64(mobile_exchange_public),
            },
            headers=headers("claim-e2e", tokens["access_token"]),
        )
        assert claimed.status_code == 200, claimed.text
        status = transport.pairing_status(pairing_id, 1)
        assert status["comparison_code"] == claimed.json()["comparison_code"]
        confirmed = transport.confirm_pairing(
            pairing_id,
            status["comparison_code"],
            1,
            "confirm-e2e",
        )
        assert confirmed["status"] == "active"

        with connection() as conn:
            now = utcnow().isoformat()
            conn.execute(
                """
                UPDATE relay_identity
                SET workspace_id=?, device_counter=1, enabled=1
                WHERE id=1
                """,
                (workspace_id,),
            )
            conn.execute(
                """
                INSERT INTO paired_mobile_devices(
                  device_id, workspace_id, display_name, key_id,
                  ed25519_public_key, x25519_public_key, status,
                  created_at, updated_at
                ) VALUES(?,?,?,?,?,?,'active',?,?)
                """,
                (
                    mobile_device_id,
                    workspace_id,
                    "E2E Phone",
                    "pairwise-v1",
                    encode_base64(mobile_signing_public),
                    encode_base64(mobile_exchange_public),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO agents(
                  id, name, role, status, enabled, approval_status,
                  created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    "agent-e2e",
                    "E2E Agent",
                    "agent",
                    "online",
                    1,
                    "approved",
                    now,
                    now,
                ),
            )
            cursor = conn.execute(
                """
                INSERT INTO tasks(
                  title, role, status, participants, created_at, updated_at
                ) VALUES(?,?,?,?,?,?)
                """,
                (
                    "手机真实聊天",
                    "general",
                    "pending",
                    '["agent-e2e"]',
                    now,
                    now,
                ),
            )
            room_id = str(cursor.lastrowid)

        content_key = derive_pairing_key(
            mobile_exchange.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            ),
            hub.encryption_public_key,
            workspace_id=workspace_id,
            hub_device_id=hub.device_id,
            mobile_device_id=mobile_device_id,
        )
        command = {
            "version": 1,
            "operation_id": "message.e2e-0001",
            "type": "message.send",
            "sent_at": utcnow().isoformat(),
            "payload": {
                "room_id": room_id,
                "content": MOBILE_MESSAGE,
                "client_message_id": "message.e2e-0001",
            },
        }
        inbound = _mobile_envelope(
            workspace_id=workspace_id,
            hub_device_id=hub.device_id,
            mobile_device_id=mobile_device_id,
            counter=1,
            command=command,
            content_key=content_key,
            signing_private=mobile_signing,
        )
        body = raw_json(inbound)
        message_path = f"/v1/rooms/{room_id}/messages"
        sent = client.post(
            message_path,
            content=body,
            headers=signed_headers(
                mobile_signing,
                mobile_device_id,
                1,
                "POST",
                message_path,
                body,
                "message.e2e-0001",
                tokens["access_token"],
            ),
        )
        assert sent.status_code == 201, sent.text
        first_response = sent.json()
        for _ in range(49):
            repeated = client.post(
                message_path,
                content=body,
                headers=signed_headers(
                    mobile_signing,
                    mobile_device_id,
                    1,
                    "POST",
                    message_path,
                    body,
                    "message.e2e-0001",
                    tokens["access_token"],
                ),
            )
            assert repeated.status_code == 201, repeated.text
            assert repeated.json() == first_response

        supervisor = agenthub_relay_transport.RelaySupervisor(
            connection,
            transport,
            master_secret=master_secret,
            command_processor=server.apply_relay_command,
        )
        first = supervisor.run_once()
        assert first == {
            "pulled": 1,
            "applied": 1,
            "acknowledged": 1,
            "delivered": 2,
        }

        with connection() as conn:
            stored = conn.execute(
                "SELECT * FROM messages WHERE client_message_id='message.e2e-0001'"
            ).fetchall()
            assert len(stored) == 1
            assert stored[0]["content"] == MOBILE_MESSAGE
            delivery = conn.execute(
                "SELECT * FROM deliveries WHERE message_id=? AND agent_id='agent-e2e'",
                (stored[0]["id"],),
            ).fetchone()
            assert delivery is not None and delivery["status"] == "pending"

        first_mobile_pull = client.get(
            "/v1/events?after_seq=0&device_id=mobile-e2e",
            headers={"Authorization": "Bearer " + tokens["access_token"]},
        )
        assert first_mobile_pull.status_code == 200, first_mobile_pull.text
        first_payloads = _open_hub_events(
            first_mobile_pull.json()["events"],
            content_key=content_key,
            hub_signing_public=hub.signing_public_key,
        )
        assert [payload["type"] for payload in first_payloads] == [
            "message.upsert",
            "command.result",
        ]
        first_latest_seq = first_mobile_pull.json()["latest_seq"]

        # Model the production Connector's reply at the exact Hub business
        # boundary it uses: one agent message, event and per-device Relay copy.
        with connection() as conn:
            reply = server.create_message(
                conn,
                {
                    "task_id": int(room_id),
                    "from": "agent-e2e",
                    "to": "user",
                    "type": "chat.message",
                    "content": AGENT_REPLY,
                },
            )
            assert reply["content"] == AGENT_REPLY

        reply_cycle = supervisor.run_once()
        assert reply_cycle["delivered"] == 1
        reply_pull = client.get(
            f"/v1/events?after_seq={first_latest_seq}&device_id=mobile-e2e",
            headers={"Authorization": "Bearer " + tokens["access_token"]},
        )
        assert reply_pull.status_code == 200, reply_pull.text
        reply_payloads = _open_hub_events(
            reply_pull.json()["events"],
            content_key=content_key,
            hub_signing_public=hub.signing_public_key,
        )
        assert [payload["type"] for payload in reply_payloads] == ["message.upsert"]
        assert reply_payloads[0]["payload"]["message"]["content"] == AGENT_REPLY

        # Retrying all recovery loops must not duplicate either message.
        supervisor.run_once()
        with connection() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM messages WHERE content IN (?,?)",
                (MOBILE_MESSAGE, AGENT_REPLY),
            ).fetchone()[0] == 2
            assert conn.execute(
                "SELECT COUNT(*) FROM messages WHERE client_message_id='message.e2e-0001'"
            ).fetchone()[0] == 1

        # Relay and its logs must remain blind to both message bodies.
        all_relay_events = client.get(
            "/v1/events?after_seq=0&device_id=mobile-e2e",
            headers={"Authorization": "Bearer " + tokens["access_token"]},
        ).json()["events"]
        opaque_wire = json.dumps(all_relay_events, ensure_ascii=False)
        assert MOBILE_MESSAGE not in opaque_wire
        assert AGENT_REPLY not in opaque_wire
        with engine.begin() as relay_db:
            relay_db.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        relay_database = Path(engine.url.database).resolve()
        raw_relay_database = relay_database.read_bytes()
        assert MOBILE_MESSAGE.encode("utf-8") not in raw_relay_database
        assert AGENT_REPLY.encode("utf-8") not in raw_relay_database
        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert MOBILE_MESSAGE not in logged
        assert AGENT_REPLY not in logged
    finally:
        (
            server.DB_PATH,
            server.RELAY_CONFIG,
            server.DEVICE_TOKEN_SECRET,
        ) = original
