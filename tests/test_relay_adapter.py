#!/usr/bin/env python3
import base64
import datetime as dt
import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path

import agenthub_relay
import server


def timestamp(offset_seconds=0):
    value = dt.datetime(2026, 7, 31, 8, 0, tzinfo=dt.timezone.utc)
    return (value + dt.timedelta(seconds=offset_seconds)).isoformat()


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
        server.DB_PATH = self.db_path
        server.RELAY_CONFIG = agenthub_relay.RelayConfig()
        server.init_db()

    def tearDown(self):
        server.DB_PATH = self.original_db_path
        server.RELAY_CONFIG = self.original_relay_config
        self.temp.cleanup()

    def connection(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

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
