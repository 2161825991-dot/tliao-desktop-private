#!/usr/bin/env python3
import base64
import datetime as dt
import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from agenthub_storage import connect_sqlite

import agenthub_relay
import agenthub_relay_transport
import server
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from tliao_relay_crypto import (
    canonical_json,
    derive_pairing_key,
    encode_base64,
    envelope_aad,
    open_payload,
    seal_payload,
    sign_envelope,
)


TEST_EPOCH = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def timestamp(offset_seconds=0):
    return (TEST_EPOCH + dt.timedelta(seconds=offset_seconds)).isoformat()


def envelope(envelope_id=None, relay_seq=None, counter=1, kind="command"):
    item = {
        "version": 1,
        "envelope_id": envelope_id or str(uuid.uuid4()),
        "workspace_id": "workspace-test",
        "sender_device_id": "mobile-test",
        "recipient_device_id": "workspace",
        "device_counter": counter,
        "kind": kind,
        "key_id": "mobile-key-1",
        "nonce": base64.b64encode(b"n" * 24).decode("ascii"),
        "ciphertext": base64.b64encode(b"encrypted payload").decode("ascii"),
        "signature": base64.b64encode(b"s" * 64).decode("ascii"),
        "created_at": timestamp(),
        "expires_at": timestamp(3600),
    }
    if relay_seq is not None:
        item["relay_seq"] = relay_seq
    return item


class RelayAdapterTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agenthub-relay-")
        self.db_path = Path(self.temp.name) / "hub.db"
        self.original_db_path = server.DB_PATH
        self.original_relay_config = server.RELAY_CONFIG
        self.original_device_secret = server.DEVICE_TOKEN_SECRET
        server.DB_PATH = self.db_path
        server.RELAY_CONFIG = agenthub_relay.RelayConfig()
        server.init_db()

    def tearDown(self):
        server.DB_PATH = self.original_db_path
        server.RELAY_CONFIG = self.original_relay_config
        server.DEVICE_TOKEN_SECRET = self.original_device_secret
        self.temp.cleanup()

    def connection(self):
        connection = connect_sqlite(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def add_mobile(self, conn, master_secret, workspace="workspace-test"):
        hub = agenthub_relay.ensure_relay_identity(
            conn, master_secret, relay_url="http://127.0.0.1:8080", enabled=True
        )
        mobile_x_private = X25519PrivateKey.from_private_bytes(bytes(range(33, 65)))
        mobile_x_public = mobile_x_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        mobile_sign_private = Ed25519PrivateKey.from_private_bytes(bytes(range(97, 129)))
        mobile_sign_public = mobile_sign_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        now = timestamp()
        conn.execute(
            """
            INSERT INTO paired_mobile_devices(
              device_id, workspace_id, display_name, key_id,
              ed25519_public_key, x25519_public_key, status,
              created_at, updated_at
            ) VALUES(?,?,?,?,?,?,'active',?,?)
            """,
            (
                "mobile-test",
                workspace,
                "Test mobile",
                "pairwise-v1",
                encode_base64(mobile_sign_public),
                encode_base64(mobile_x_public),
                now,
                now,
            ),
        )
        return hub, mobile_x_private, mobile_sign_private

    def test_schema_migration_is_idempotent_and_preserves_existing_data(self):
        expected = {
            "relay_identity",
            "relay_outbox",
            "relay_inbox",
            "relay_cursor",
            "paired_mobile_devices",
            "relay_command_dedup",
        }
        with self.connection() as conn:
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertTrue(expected.issubset(tables))
            conn.execute(
                """
                INSERT INTO tasks(title, status, created_at, updated_at)
                VALUES('legacy room','pending',?,?)
                """,
                (timestamp(), timestamp()),
            )
        server.init_db()
        with self.connection() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM tasks WHERE title='legacy room'").fetchone()[0],
                1,
            )
            index_names = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_relay_%'"
                )
            }
            self.assertIn("idx_relay_outbox_due", index_names)
            self.assertIn("idx_relay_inbox_cursor", index_names)

    def test_mobile_command_schema_rejects_plaintext_bypass_fields(self):
        command = {
            "version": 1,
            "operation_id": "message.valid-0001",
            "type": "message.send",
            "sent_at": timestamp(),
            "payload": {
                "room_id": "1",
                "content": "safe",
                "client_message_id": "message.valid-0001",
            },
            "admin_token": "must-not-pass",
        }
        with self.assertRaises(agenthub_relay.RelayEnvelopeValidationError):
            agenthub_relay.validate_mobile_command(command)

    def test_same_mobile_send_command_fifty_times_executes_once(self):
        room_envelope = envelope(relay_seq=1, counter=1)
        message_envelope = envelope(relay_seq=2, counter=2)
        room_command = {
            "version": 1,
            "operation_id": "room.create-0001",
            "type": "room.create",
            "sent_at": timestamp(),
            "payload": {"title": "手机房间", "agent_ids": ["agent-test"]},
        }
        with self.connection() as conn:
            now = timestamp()
            conn.execute(
                """
                INSERT INTO agents(
                  id, name, role, status, enabled, approval_status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                ("agent-test", "Test Agent", "agent", "online", 1, "approved", now, now),
            )
            agenthub_relay.ingest_inbound_envelope(conn, room_envelope)
            created = server.apply_relay_command(
                conn, room_envelope["envelope_id"], room_command
            )
            self.assertEqual(created["status"], "succeeded")
            room_id = created["result"]["room_id"]

            message_command = {
                "version": 1,
                "operation_id": "message.send-0001",
                "type": "message.send",
                "sent_at": timestamp(),
                "payload": {
                    "room_id": room_id,
                    "content": "只发送一次",
                    "client_message_id": "message.send-0001",
                },
            }
            agenthub_relay.ingest_inbound_envelope(conn, message_envelope)
            results = [
                server.apply_relay_command(
                    conn, message_envelope["envelope_id"], message_command
                )
                for _ in range(50)
            ]
            self.assertEqual(results[0]["status"], "succeeded")
            self.assertTrue(all(item.get("duplicate") for item in results[1:]))
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE client_message_id='message.send-0001'"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM events WHERE event_type='message.created'"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 1)
            self.assertEqual(
                conn.execute(
                    "SELECT last_applied_seq FROM relay_cursor WHERE workspace_id='workspace-test' AND direction='inbound'"
                ).fetchone()[0],
                2,
            )

    def test_supervisor_pulls_applies_and_acknowledges_with_retry_stable_state(self):
        master = "desktop-keychain-device-secret-" + "s" * 48
        server.DEVICE_TOKEN_SECRET = master
        server.RELAY_CONFIG = agenthub_relay.RelayConfig(
            enabled=True,
            relay_url="http://127.0.0.1:9999",
            workspace_id="workspace-test",
        )
        command = {
            "version": 1,
            "operation_id": "message.supervisor-0001",
            "type": "message.send",
            "sent_at": timestamp(),
            "payload": {
                "room_id": "1",
                "content": "supervisor message",
                "client_message_id": "message.supervisor-0001",
            },
        }
        with self.connection() as conn:
            hub, mobile_x_private, mobile_sign_private = self.add_mobile(conn, master)
            conn.execute(
                "UPDATE relay_identity SET workspace_id='workspace-test' WHERE id=1"
            )
            now = timestamp()
            conn.execute(
                """
                INSERT INTO agents(
                  id, name, role, status, enabled, approval_status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                ("agent-test", "Test Agent", "agent", "online", 1, "approved", now, now),
            )
            conn.execute(
                """
                INSERT INTO tasks(
                  title, role, status, participants, created_at, updated_at
                ) VALUES(?,?,?,?,?,?)
                """,
                ("Relay room", "general", "pending", '["agent-test"]', now, now),
            )
            key = derive_pairing_key(
                mobile_x_private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                ),
                hub.encryption_public_key,
                workspace_id="workspace-test",
                hub_device_id=hub.device_id,
                mobile_device_id="mobile-test",
            )
            inbound = envelope(relay_seq=7, counter=1)
            inbound["recipient_device_id"] = hub.device_id
            inbound["created_at"] = timestamp()
            inbound["expires_at"] = timestamp(3600)
            nonce = b"q" * 24
            inbound["nonce"] = encode_base64(nonce)
            inbound["ciphertext"] = encode_base64(
                seal_payload(
                    canonical_json(command),
                    content_key=key,
                    nonce=nonce,
                    aad=envelope_aad(inbound),
                )
            )
            inbound["signature"] = sign_envelope(
                inbound,
                mobile_sign_private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                ),
            )

        class FakeTransport:
            def __init__(self, identity, item):
                self.signer = agenthub_relay_transport.RelayRequestSigner(identity)
                self.base_url = "http://127.0.0.1:9999"
                self.item = item
                self.acks = []
                self.sent = []

            def pull_envelopes(self, after_seq, counter):
                self.after_seq = after_seq
                self.pull_counter = counter
                item, self.item = self.item, None
                return {
                    "items": ([{"route_type": "room", "route_key": "1", "status": "queued", "envelope": item}] if item else []),
                    "latest_seq": 7,
                }

            def acknowledge(self, envelope_ids, counter, idempotency_key):
                self.acks.append((list(envelope_ids), counter, idempotency_key))
                return {"ok": True, "acknowledged": len(envelope_ids)}

            def send_envelope(self, outbound, counter):
                self.sent.append((dict(outbound), counter))
                return {
                    "item": {
                        "envelope": {**outbound, "relay_seq": 100 + len(self.sent)}
                    }
                }

        transport = FakeTransport(hub, inbound)
        supervisor = agenthub_relay_transport.RelaySupervisor(
            self.connection,
            transport,
            master_secret=master,
            command_processor=server.apply_relay_command,
        )
        first = supervisor.run_once()
        second = supervisor.run_once()
        self.assertEqual(first["applied"], 1)
        self.assertEqual(first["acknowledged"], 1)
        self.assertEqual(first["delivered"], 2)
        self.assertEqual(second["applied"], 0)
        self.assertEqual(len(transport.acks), 1)
        self.assertEqual([counter for _item, counter in transport.sent], [1, 2])
        decrypted_types = []
        for outbound, _counter in transport.sent:
            self.assertNotIn("supervisor message", outbound["ciphertext"])
            plaintext = open_payload(
                base64.b64decode(outbound["ciphertext"]),
                content_key=key,
                nonce=base64.b64decode(outbound["nonce"]),
                aad=envelope_aad(outbound),
            )
            decrypted_types.append(json.loads(plaintext)["type"])
        self.assertEqual(decrypted_types, ["message.upsert", "command.result"])
        with self.connection() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE client_message_id='message.supervisor-0001'"
                ).fetchone()[0],
                1,
            )
            row = conn.execute(
                "SELECT acknowledged_at FROM relay_inbox WHERE envelope_id=?",
                (inbound["envelope_id"],),
            ).fetchone()
            self.assertIsNotNone(row["acknowledged_at"])

    def test_ack_retry_reuses_the_original_counter_body_and_idempotency_key(self):
        with self.connection() as conn:
            agenthub_relay.ensure_relay_identity(
                conn,
                "desktop-keychain-device-secret-" + "a" * 48,
                workspace_id="workspace-test",
                enabled=True,
            )
            item = envelope(relay_seq=1, counter=1)
            agenthub_relay.ingest_inbound_envelope(conn, item)
            conn.execute(
                "UPDATE relay_inbox SET status='applied', applied_at=? WHERE envelope_id=?",
                (timestamp(), item["envelope_id"]),
            )
            first = agenthub_relay.prepare_relay_ack(conn)
            second = agenthub_relay.prepare_relay_ack(conn)
            self.assertEqual(first, second)
            self.assertEqual(first["counter"], 1)
            self.assertEqual(first["envelope_ids"], [item["envelope_id"]])
            self.assertEqual(
                conn.execute("SELECT device_counter FROM relay_identity WHERE id=1").fetchone()[0],
                1,
            )
            agenthub_relay.complete_relay_ack(conn, first, timestamp(10))
            self.assertIsNone(agenthub_relay.pending_relay_ack(conn))

    def test_desktop_pairing_confirm_and_revoke_persist_only_public_mobile_identity(self):
        master = "desktop-keychain-device-secret-" + "p" * 48
        server.DEVICE_TOKEN_SECRET = master
        server.RELAY_CONFIG = agenthub_relay.RelayConfig(
            enabled=True,
            relay_url="http://127.0.0.1:9999",
            workspace_id="",
        )
        mobile_sign = Ed25519PrivateKey.from_private_bytes(bytes(range(65, 97)))
        mobile_x = X25519PrivateKey.from_private_bytes(bytes(range(33, 65)))
        mobile_sign_public = encode_base64(
            mobile_sign.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
        )
        mobile_x_public = encode_base64(
            mobile_x.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
        )
        pairing_id = "12345678-1234-4234-8234-123456789abc"

        class FakeTransport:
            def create_pairing(self, display_name, nonce, idempotency_key):
                self.created = (display_name, nonce, idempotency_key)
                return {
                    "ok": True,
                    "workspace_id": "workspace-test",
                    "pairing": {
                        "version": 1,
                        "relay_url": "http://127.0.0.1:9999",
                        "pairing_id": pairing_id,
                        "hub_public_key": "public-only",
                        "nonce": nonce,
                        "expires_at": timestamp(3600),
                    },
                }

            def pairing_status(self, requested_id, counter):
                self.status_request = (requested_id, counter)
                return {
                    "pairing_id": pairing_id,
                    "workspace_id": "workspace-test",
                    "status": "claimed",
                    "expires_at": timestamp(3600),
                    "comparison_code": "123456",
                    "mobile_device": {
                        "device_id": "mobile-pairing-test",
                        "display_name": "测试手机",
                        "signing_public_key": mobile_sign_public,
                        "encryption_public_key": mobile_x_public,
                    },
                }

            def confirm_pairing(self, requested_id, code, counter, idempotency_key):
                self.confirmed = (requested_id, code, counter, idempotency_key)
                return {
                    "ok": True,
                    "workspace_id": "workspace-test",
                    "device_id": "mobile-pairing-test",
                    "status": "active",
                }

            def revoke_mobile_device(self, device_id, counter, idempotency_key):
                self.revoked = (device_id, counter, idempotency_key)
                return {"device_id": device_id, "status": "revoked"}

        transport = FakeTransport()
        original_transport = server.relay_transport_client
        original_start = server.start_relay_supervisor
        server.relay_transport_client = lambda: transport
        server.start_relay_supervisor = lambda: None

        class FakeHandler:
            headers = {"Idempotency-Key": "pairing.create.test-0001"}
            response = None

            def __init__(self):
                self.body = {"display_name": "Test Hub"}

            def read_json(self):
                return self.body

            def send_json(self, payload, status=200, **_kwargs):
                self.response = (status, payload)
                return payload

        for name in (
            "_mobile_relay_counter",
            "_sync_mobile_relay_pairing",
            "handle_create_mobile_relay_pairing",
            "handle_mobile_relay_pairing_status",
            "handle_confirm_mobile_relay_pairing",
            "handle_revoke_mobile_relay_device",
        ):
            setattr(FakeHandler, name, getattr(server.HubHandler, name))

        handler = FakeHandler()
        try:
            handler.handle_create_mobile_relay_pairing()
            self.assertEqual(handler.response[0], 201)
            handler.handle_mobile_relay_pairing_status(pairing_id)
            handler.body = {"comparison_code": "123456"}
            handler.handle_confirm_mobile_relay_pairing(pairing_id)
            with self.connection() as conn:
                conn.execute(
                    "UPDATE relay_outbox SET status='delivered', acknowledged_at=?, updated_at=?",
                    (timestamp(), timestamp()),
                )
                conn.commit()
            handler.handle_revoke_mobile_relay_device("mobile-pairing-test")
        finally:
            server.relay_transport_client = original_transport
            server.start_relay_supervisor = original_start

        with self.connection() as conn:
            pairing = conn.execute(
                "SELECT status, workspace_id FROM relay_pairings WHERE pairing_id=?",
                (pairing_id,),
            ).fetchone()
            mobile = conn.execute(
                "SELECT * FROM paired_mobile_devices WHERE device_id='mobile-pairing-test'"
            ).fetchone()
            self.assertEqual(pairing["status"], "confirmed")
            self.assertEqual(pairing["workspace_id"], "workspace-test")
            self.assertEqual(mobile["status"], "revoked")
            self.assertEqual(mobile["ed25519_public_key"], mobile_sign_public)
            self.assertEqual(mobile["x25519_public_key"], mobile_x_public)
            self.assertNotIn("private", mobile.keys())
            self.assertEqual(
                conn.execute("SELECT device_counter FROM relay_identity WHERE id=1").fetchone()[0],
                3,
            )

    def test_desktop_status_expires_stale_pairing_and_stops_returning_qr(self):
        pairing_id = "expired-pairing-test"
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO relay_pairings(
                  pairing_id, workspace_id, status, qr_json, expires_at,
                  created_at, updated_at
                ) VALUES(?,?, 'pending', ?,?,?,?)
                """,
                (
                    pairing_id,
                    "workspace-expired",
                    json.dumps({"pairing_id": pairing_id}),
                    timestamp(-60),
                    timestamp(-360),
                    timestamp(-360),
                ),
            )
            conn.commit()

        class FakeHandler:
            response = None

            def send_json(self, payload, status=200, **_kwargs):
                self.response = (status, payload)
                return payload

        handler = FakeHandler()
        handler.handle_mobile_relay_status = server.HubHandler.handle_mobile_relay_status.__get__(
            handler, FakeHandler
        )
        handler.handle_mobile_relay_status()

        self.assertEqual(handler.response[0], 200)
        self.assertIsNone(handler.response[1]["pairing"])
        with self.connection() as conn:
            row = conn.execute(
                "SELECT status, last_error FROM relay_pairings WHERE pairing_id=?",
                (pairing_id,),
            ).fetchone()
        self.assertEqual(row["status"], "expired")
        self.assertIn("已过期", row["last_error"])

    def test_keychain_master_secret_derives_stable_domain_separated_identity(self):
        first = agenthub_relay.derive_relay_identity("m" * 64)
        second = agenthub_relay.derive_relay_identity("m" * 64)
        other = agenthub_relay.derive_relay_identity("n" * 64)
        self.assertEqual(first, second)
        self.assertNotEqual(first.device_id, other.device_id)
        self.assertNotEqual(first.signing_private_key, first.encryption_private_key)
        self.assertNotIn("private", first.public_record())

    def test_outbound_envelope_is_pairwise_encrypted_and_retry_is_identical(self):
        master = "desktop-keychain-device-secret-" + "x" * 48
        payload = {
            "version": 1,
            "operation_id": "event.message-1",
            "type": "message.upsert",
            "sent_at": timestamp(),
            "payload": {"message": {"content": "secret message"}},
        }
        with self.connection() as conn:
            hub, mobile_x_private, _mobile_sign_private = self.add_mobile(conn, master)
            first, created = agenthub_relay.seal_outbound_payload(
                conn,
                master_secret=master,
                workspace_id="workspace-test",
                recipient_device_id="mobile-test",
                operation_id="event.message-1",
                kind="event",
                payload=payload,
                event_seq=None,
                created_at=timestamp(),
                expires_at=timestamp(3600),
            )
            retried, retry_created = agenthub_relay.seal_outbound_payload(
                conn,
                master_secret=master,
                workspace_id="workspace-test",
                recipient_device_id="mobile-test",
                operation_id="event.message-1",
                kind="event",
                payload=payload,
                created_at=timestamp(30),
                expires_at=timestamp(7200),
            )
            self.assertTrue(created)
            self.assertFalse(retry_created)
            self.assertEqual(first, retried)
            self.assertEqual(
                conn.execute("SELECT device_counter FROM relay_identity").fetchone()[0],
                1,
            )
            content_key = derive_pairing_key(
                mobile_x_private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                ),
                hub.encryption_public_key,
                workspace_id="workspace-test",
                hub_device_id=hub.device_id,
                mobile_device_id="mobile-test",
            )
            plaintext = open_payload(
                base64.b64decode(first["ciphertext"]),
                content_key=content_key,
                nonce=base64.b64decode(first["nonce"]),
                aad=envelope_aad(first),
            )
            self.assertEqual(json.loads(plaintext), payload)
            self.assertNotIn("secret message", first["ciphertext"])

    def test_initial_mobile_snapshot_is_bounded_encrypted_and_retry_safe(self):
        master = "desktop-keychain-device-secret-" + "q" * 48
        server.DEVICE_TOKEN_SECRET = master
        server.RELAY_CONFIG = agenthub_relay.RelayConfig(
            enabled=True,
            relay_url="http://127.0.0.1:8080",
            workspace_id="workspace-test",
        )
        with self.connection() as conn:
            hub, mobile_x_private, _mobile_sign_private = self.add_mobile(conn, master)
            conn.execute(
                "UPDATE relay_identity SET workspace_id='workspace-test' WHERE id=1"
            )
            conn.execute(
                """
                INSERT INTO tasks(title, status, participants, created_at, updated_at)
                VALUES('Snapshot room','pending','[]',?,?)
                """,
                (timestamp(), timestamp()),
            )
            room_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO messages(
                  id, task_id, from_agent, to_agent, type, content,
                  status, created_at
                ) VALUES('snapshot-message',?,'agent-1','user','chat.message',
                         'snapshot secret','sent',?)
                """,
                (room_id, timestamp()),
            )
            first = server.queue_relay_snapshot_for_mobile(
                conn, "mobile-test", sent_at=timestamp()
            )
            second = server.queue_relay_snapshot_for_mobile(
                conn, "mobile-test", sent_at=timestamp()
            )
            self.assertEqual((first, second), (1, 0))
            outbound = conn.execute(
                "SELECT * FROM relay_outbox WHERE kind='snapshot'"
            ).fetchone()
            self.assertNotIn("snapshot secret", outbound["ciphertext"])
            key = derive_pairing_key(
                mobile_x_private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                ),
                hub.encryption_public_key,
                workspace_id="workspace-test",
                hub_device_id=hub.device_id,
                mobile_device_id="mobile-test",
            )
            plaintext = open_payload(
                base64.b64decode(outbound["ciphertext"]),
                content_key=key,
                nonce=base64.b64decode(outbound["nonce"]),
                aad=envelope_aad(dict(outbound)),
            )
            snapshot = json.loads(plaintext)
            self.assertEqual(snapshot["type"], "snapshot")
            self.assertEqual(snapshot["payload"]["rooms"][0]["title"], "Snapshot room")
            self.assertEqual(
                snapshot["payload"]["messages"][0]["content"], "snapshot secret"
            )
            self.assertEqual(
                snapshot["payload"]["messages"][0]["room_id"], str(room_id)
            )
            self.assertNotIn("task_id", snapshot["payload"]["messages"][0])

            projected = server.relay_hub_event(
                conn,
                99,
                "message.created",
                {
                    "message_id": "snapshot-message",
                    "task_id": room_id,
                    "from": "agent-1",
                    "content": "snapshot secret",
                },
                room_id,
                timestamp(),
            )
            self.assertEqual(projected["payload"]["message"]["room_id"], str(room_id))
            self.assertNotIn("task_id", projected["payload"]["message"])

    def test_inbound_command_is_verified_decrypted_and_replay_safe(self):
        master = "desktop-keychain-device-secret-" + "y" * 48
        command = {
            "version": 1,
            "operation_id": "message.mobile-1",
            "type": "message.send",
            "sent_at": timestamp(),
            "payload": {
                "room_id": "room-1",
                "content": "from mobile",
                "client_message_id": "message.mobile-1",
            },
        }
        with self.connection() as conn:
            hub, mobile_x_private, mobile_sign_private = self.add_mobile(conn, master)
            mobile_x_raw = mobile_x_private.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
            key = derive_pairing_key(
                mobile_x_raw,
                hub.encryption_public_key,
                workspace_id="workspace-test",
                hub_device_id=hub.device_id,
                mobile_device_id="mobile-test",
            )
            inbound = {
                "version": 1,
                "envelope_id": str(uuid.uuid4()),
                "workspace_id": "workspace-test",
                "sender_device_id": "mobile-test",
                "recipient_device_id": hub.device_id,
                "device_counter": 1,
                "kind": "command",
                "key_id": "pairwise-v1",
                "created_at": timestamp(),
                "expires_at": timestamp(3600),
                "relay_seq": 8,
            }
            nonce = b"z" * 24
            inbound["nonce"] = encode_base64(nonce)
            inbound["ciphertext"] = encode_base64(
                seal_payload(
                    canonical_json(command),
                    content_key=key,
                    nonce=nonce,
                    aad=envelope_aad(inbound),
                )
            )
            signing_private_raw = mobile_sign_private.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
            inbound["signature"] = sign_envelope(inbound, signing_private_raw)
            opened, result = agenthub_relay.open_inbound_command(
                conn, inbound, master_secret=master, received_at=timestamp(1)
            )
            self.assertTrue(result["inserted"])
            self.assertEqual(opened, command)
            duplicate, duplicate_result = agenthub_relay.open_inbound_command(
                conn, inbound, master_secret=master, received_at=timestamp(2)
            )
            self.assertIsNone(duplicate)
            self.assertTrue(duplicate_result["duplicate"])

            replay = dict(inbound)
            replay["envelope_id"] = str(uuid.uuid4())
            replay["signature"] = sign_envelope(replay, signing_private_raw)
            with self.assertRaises(agenthub_relay.RelayEnvelopeConflictError):
                agenthub_relay.open_inbound_command(
                    conn, replay, master_secret=master, received_at=timestamp(3)
                )

    def test_outbox_delivery_is_strictly_ordered_and_crash_retry_safe(self):
        master = "desktop-keychain-device-secret-" + "q" * 48
        with self.connection() as conn:
            self.add_mobile(conn, master)
            for index in (1, 2):
                agenthub_relay.seal_outbound_payload(
                    conn,
                    master_secret=master,
                    workspace_id="workspace-test",
                    recipient_device_id="mobile-test",
                    operation_id=f"event-{index}",
                    kind="event",
                    payload={
                        "version": 1,
                        "operation_id": f"event-{index}",
                        "type": "agent.upsert",
                        "sent_at": timestamp(),
                        "payload": {"agent": {"id": f"agent-{index}"}},
                    },
                    created_at=timestamp(index),
                    expires_at=timestamp(3600),
                )

        class SuccessfulTransport:
            counters = []

            def send_envelope(self, item, counter):
                self.counters.append(counter)
                return {"item": {"envelope": {"relay_seq": 100 + counter}}}

        transport = SuccessfulTransport()
        result = agenthub_relay_transport.flush_outbox(
            self.connection, transport, now=timestamp(10)
        )
        self.assertEqual(result["delivered"], 2)
        self.assertEqual(transport.counters, [1, 2])
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT status, relay_seq FROM relay_outbox ORDER BY device_counter"
            ).fetchall()
            self.assertEqual(
                [(row["status"], row["relay_seq"]) for row in rows],
                [("delivered", 101), ("delivered", 102)],
            )

    def test_outbox_stops_after_first_failure_so_counters_cannot_overtake(self):
        master = "desktop-keychain-device-secret-" + "r" * 48
        with self.connection() as conn:
            self.add_mobile(conn, master)
            for index in (1, 2):
                agenthub_relay.seal_outbound_payload(
                    conn,
                    master_secret=master,
                    workspace_id="workspace-test",
                    recipient_device_id="mobile-test",
                    operation_id=f"failed-event-{index}",
                    kind="event",
                    payload={
                        "version": 1,
                        "operation_id": f"failed-event-{index}",
                        "type": "agent.upsert",
                        "sent_at": timestamp(),
                        "payload": {"agent": {"id": f"agent-{index}"}},
                    },
                    created_at=timestamp(index),
                    expires_at=timestamp(3600),
                )

        class FailingTransport:
            counters = []

            def send_envelope(self, _item, counter):
                self.counters.append(counter)
                raise ConnectionError("simulated outage")

        transport = FailingTransport()
        result = agenthub_relay_transport.flush_outbox(
            self.connection, transport, now=timestamp(10)
        )
        self.assertEqual(result["failed"], 1)
        self.assertEqual(transport.counters, [1])
        with self.connection() as conn:
            states = conn.execute(
                "SELECT status FROM relay_outbox ORDER BY device_counter"
            ).fetchall()
            self.assertEqual([row["status"] for row in states], ["failed", "queued"])

    def test_relay_is_disabled_by_default_and_does_not_stage_side_effects(self):
        self.assertFalse(agenthub_relay.RelayConfig.from_environment({}).enabled)
        with self.connection() as conn:
            result = server.emit_event_with_relay_outbox(
                conn,
                "message.created",
                {"message_id": "local-only"},
                relay_envelope=envelope(kind="event"),
            )
            self.assertFalse(result["relay_queued"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM relay_outbox").fetchone()[0], 0)

    def test_server_initializes_only_public_relay_identity_when_enabled(self):
        original_secret = server.DEVICE_TOKEN_SECRET
        try:
            server.DEVICE_TOKEN_SECRET = "test-keychain-secret-" + "s" * 48
            server.RELAY_CONFIG = agenthub_relay.RelayConfig(
                enabled=True,
                relay_url="http://127.0.0.1:8080",
                workspace_id="",
            )
            public = server.initialize_relay_identity()
            self.assertEqual(public["device_id"], public["device_id"])
            self.assertNotIn("private", public)
            with self.connection() as conn:
                row = conn.execute("SELECT * FROM relay_identity WHERE id=1").fetchone()
                self.assertEqual(row["device_id"], public["device_id"])
                self.assertNotIn("private", row.keys())
                self.assertEqual(row["relay_url"], "http://127.0.0.1:8080")
        finally:
            server.DEVICE_TOKEN_SECRET = original_secret

    def test_local_event_and_outbox_share_the_callers_transaction(self):
        server.RELAY_CONFIG = agenthub_relay.RelayConfig(
            enabled=True,
            relay_url="wss://relay.invalid",
            workspace_id="workspace-test",
        )
        outbound = envelope(kind="event")
        with self.connection() as conn:
            with self.assertRaises(RuntimeError):
                with server.immediate_transaction(conn):
                    result = server.emit_event_with_relay_outbox(
                        conn,
                        "message.created",
                        {"message_id": "rolled-back"},
                        relay_envelope=outbound,
                    )
                    self.assertTrue(result["relay_queued"])
                    raise RuntimeError("force rollback")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM relay_outbox").fetchone()[0], 0)

            with server.immediate_transaction(conn):
                result = server.emit_event_with_relay_outbox(
                    conn,
                    "message.created",
                    {"message_id": "committed"},
                    relay_envelope=outbound,
                )
            outbox = conn.execute("SELECT * FROM relay_outbox").fetchone()
            self.assertEqual(outbox["event_seq"], result["event_seq"])
            self.assertEqual(outbox["ciphertext"], outbound["ciphertext"])
            self.assertNotIn("admin_token", outbox.keys())

    def test_inbound_duplicate_is_ignored_and_conflict_is_rejected(self):
        inbound = envelope(relay_seq=17)
        with self.connection() as conn:
            first = agenthub_relay.ingest_inbound_envelope(conn, inbound, timestamp(1))
            duplicate = agenthub_relay.ingest_inbound_envelope(conn, inbound, timestamp(2))
            self.assertTrue(first["inserted"])
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM relay_inbox").fetchone()[0], 1)

            changed = dict(inbound)
            changed["ciphertext"] = base64.b64encode(b"different ciphertext").decode("ascii")
            with self.assertRaises(agenthub_relay.RelayEnvelopeConflictError):
                agenthub_relay.ingest_inbound_envelope(conn, changed, timestamp(3))

            reused_sequence = envelope(relay_seq=17, counter=2)
            with self.assertRaises(agenthub_relay.RelayEnvelopeConflictError):
                agenthub_relay.ingest_inbound_envelope(conn, reused_sequence, timestamp(3))

    def test_cursor_is_monotonic_and_command_claim_is_idempotent(self):
        inbound = envelope(relay_seq=23)
        with self.connection() as conn:
            agenthub_relay.ingest_inbound_envelope(conn, inbound, timestamp(1))
            self.assertTrue(
                agenthub_relay.claim_relay_command(
                    conn,
                    inbound["envelope_id"],
                    "message.send",
                    timestamp(2),
                )
            )
            self.assertFalse(
                agenthub_relay.claim_relay_command(
                    conn,
                    inbound["envelope_id"],
                    "message.send",
                    timestamp(3),
                )
            )
            with self.assertRaises(ValueError):
                agenthub_relay.claim_relay_command(
                    conn,
                    inbound["envelope_id"],
                    "agent.delete",
                    timestamp(3),
                )
            self.assertTrue(
                agenthub_relay.complete_relay_command(
                    conn,
                    inbound["envelope_id"],
                    23,
                    "workspace-test",
                    True,
                    {"message_id": "message-1"},
                    timestamp(4),
                )
            )
            self.assertEqual(
                agenthub_relay.advance_relay_cursor(
                    conn, "workspace-test", 9, timestamp(5)
                ),
                23,
            )
            cursor = conn.execute(
                """
                SELECT last_applied_seq FROM relay_cursor
                WHERE workspace_id='workspace-test' AND direction='inbound'
                """
            ).fetchone()
            self.assertEqual(cursor["last_applied_seq"], 23)
            self.assertEqual(
                conn.execute("SELECT status FROM relay_inbox").fetchone()["status"],
                "applied",
            )

    def test_wire_validation_matches_v1_contract(self):
        valid = envelope(relay_seq=1)
        self.assertEqual(
            set(agenthub_relay.validate_relay_envelope(valid, require_relay_seq=True)),
            set(agenthub_relay.STORED_WIRE_FIELDS),
        )
        invalid = dict(valid)
        invalid["plaintext"] = "must never be accepted"
        with self.assertRaises(agenthub_relay.RelayEnvelopeValidationError):
            agenthub_relay.validate_relay_envelope(invalid, require_relay_seq=True)

        with self.connection() as conn:
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(relay_inbox)")
            }
            self.assertTrue(set(agenthub_relay.STORED_WIRE_FIELDS).issubset(columns))
            self.assertFalse(
                {"admin_token", "agent_token", "plaintext", "private_key"}.intersection(columns)
            )

    def test_legacy_emit_event_contract_is_unchanged(self):
        with self.connection() as conn:
            sequence = server.emit_event(conn, "legacy.event", {"ok": True}, task_id=None)
            row = conn.execute("SELECT * FROM events WHERE seq=?", (sequence,)).fetchone()
            self.assertEqual(row["event_type"], "legacy.event")
            self.assertEqual(json.loads(row["payload"]), {"ok": True})


if __name__ == "__main__":
    unittest.main()
