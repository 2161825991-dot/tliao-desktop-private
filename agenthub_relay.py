"""Local persistence primitives for the t聊 Mobile Relay protocol.

This module deliberately does not open sockets and never accepts an admin
token.  It provides the transaction-safe SQLite boundary used by the desktop
Hub adapter; transport, secure-store access, signing, and encryption live
outside this module.
"""

import base64
import binascii
import datetime as dt
import json
import os
import uuid
from dataclasses import dataclass


WIRE_FIELDS = (
    "version",
    "envelope_id",
    "workspace_id",
    "sender_device_id",
    "recipient_device_id",
    "device_counter",
    "kind",
    "key_id",
    "nonce",
    "ciphertext",
    "signature",
    "created_at",
    "expires_at",
)
STORED_WIRE_FIELDS = WIRE_FIELDS + ("relay_seq",)
RELAY_KINDS = frozenset({"command", "event", "snapshot"})
RELAY_ALLOWED_COMMANDS = frozenset(
    {
        "room.create",
        "message.send",
        "room.archive",
        "room.restore",
        "agent.pause",
        "agent.resume",
    }
)


class RelayEnvelopeError(ValueError):
    """Base error for an invalid or conflicting Relay envelope."""


class RelayEnvelopeValidationError(RelayEnvelopeError):
    """The envelope does not match protocol/relay-envelope-v1.schema.json."""


class RelayEnvelopeConflictError(RelayEnvelopeError):
    """An envelope id or Relay sequence was reused for different content."""


@dataclass(frozen=True)
class RelayConfig:
    enabled: bool = False
    relay_url: str = ""
    workspace_id: str = ""

    @classmethod
    def from_environment(cls, environment=None):
        values = os.environ if environment is None else environment
        enabled = str(values.get("AGENT_HUB_RELAY_ENABLED", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        return cls(
            enabled=enabled,
            relay_url=str(values.get("AGENT_HUB_RELAY_URL", "")).strip(),
            workspace_id=str(values.get("AGENT_HUB_RELAY_WORKSPACE_ID", "")).strip(),
        )


def _parse_timestamp(value, field):
    if not isinstance(value, str) or not value:
        raise RelayEnvelopeValidationError(f"{field} must be an RFC 3339 timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RelayEnvelopeValidationError(f"{field} must be an RFC 3339 timestamp") from exc
    if parsed.tzinfo is None:
        raise RelayEnvelopeValidationError(f"{field} must include a timezone")
    return parsed


def _validate_text(value, field, minimum=1, maximum=128):
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        raise RelayEnvelopeValidationError(
            f"{field} must be a string between {minimum} and {maximum} characters"
        )


def _validate_base64(value, field, minimum, maximum):
    _validate_text(value, field, minimum=minimum, maximum=maximum)
    try:
        base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise RelayEnvelopeValidationError(f"{field} must be valid base64") from exc


def validate_relay_envelope(envelope, require_relay_seq=False):
    """Validate and normalize a RelayEnvelope without decrypting its content."""

    if not isinstance(envelope, dict):
        raise RelayEnvelopeValidationError("envelope must be an object")
    allowed = set(STORED_WIRE_FIELDS if require_relay_seq else WIRE_FIELDS)
    required = set(WIRE_FIELDS)
    if require_relay_seq:
        required.add("relay_seq")
    missing = required.difference(envelope)
    extra = set(envelope).difference(allowed)
    if missing:
        raise RelayEnvelopeValidationError(
            "envelope is missing required fields: " + ", ".join(sorted(missing))
        )
    if extra:
        raise RelayEnvelopeValidationError(
            "envelope contains unsupported fields: " + ", ".join(sorted(extra))
        )
    if envelope["version"] != 1:
        raise RelayEnvelopeValidationError("version must be 1")
    try:
        uuid.UUID(str(envelope["envelope_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise RelayEnvelopeValidationError("envelope_id must be a UUID") from exc
    for field in (
        "workspace_id",
        "sender_device_id",
        "recipient_device_id",
        "key_id",
    ):
        _validate_text(envelope[field], field)
    counter = envelope["device_counter"]
    if isinstance(counter, bool) or not isinstance(counter, int) or counter < 1:
        raise RelayEnvelopeValidationError("device_counter must be a positive integer")
    if envelope["kind"] not in RELAY_KINDS:
        raise RelayEnvelopeValidationError("kind is not supported")
    _validate_base64(envelope["nonce"], "nonce", 16, 128)
    _validate_base64(envelope["ciphertext"], "ciphertext", 1, 2_097_152)
    _validate_base64(envelope["signature"], "signature", 32, 512)
    created_at = _parse_timestamp(envelope["created_at"], "created_at")
    expires_at = _parse_timestamp(envelope["expires_at"], "expires_at")
    if expires_at <= created_at:
        raise RelayEnvelopeValidationError("expires_at must be later than created_at")
    if "relay_seq" in envelope:
        relay_seq = envelope["relay_seq"]
        if isinstance(relay_seq, bool) or not isinstance(relay_seq, int) or relay_seq < 1:
            raise RelayEnvelopeValidationError("relay_seq must be a positive integer")
    return {field: envelope[field] for field in STORED_WIRE_FIELDS if field in envelope}


def ensure_relay_schema(conn):
    """Create the Relay v1 tables and indexes without modifying existing data."""

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS relay_identity (
          id INTEGER PRIMARY KEY CHECK(id=1),
          device_id TEXT UNIQUE,
          workspace_id TEXT,
          key_id TEXT,
          ed25519_public_key TEXT,
          x25519_public_key TEXT,
          device_counter INTEGER NOT NULL DEFAULT 0 CHECK(device_counter>=0),
          enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
          relay_url TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS relay_outbox (
          envelope_id TEXT PRIMARY KEY,
          version INTEGER NOT NULL CHECK(version=1),
          workspace_id TEXT NOT NULL,
          sender_device_id TEXT NOT NULL,
          recipient_device_id TEXT NOT NULL,
          device_counter INTEGER NOT NULL CHECK(device_counter>=1),
          kind TEXT NOT NULL CHECK(kind IN ('command','event','snapshot')),
          key_id TEXT NOT NULL,
          nonce TEXT NOT NULL,
          ciphertext TEXT NOT NULL,
          signature TEXT NOT NULL,
          created_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          event_seq INTEGER,
          relay_seq INTEGER,
          status TEXT NOT NULL DEFAULT 'queued'
            CHECK(status IN ('queued','sending','delivered','expired','failed')),
          attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
          next_attempt_at TEXT,
          acknowledged_at TEXT,
          last_error TEXT,
          inserted_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          UNIQUE(workspace_id, sender_device_id, device_counter),
          UNIQUE(workspace_id, relay_seq),
          FOREIGN KEY(event_seq) REFERENCES events(seq) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS relay_inbox (
          envelope_id TEXT PRIMARY KEY,
          relay_seq INTEGER NOT NULL,
          version INTEGER NOT NULL CHECK(version=1),
          workspace_id TEXT NOT NULL,
          sender_device_id TEXT NOT NULL,
          recipient_device_id TEXT NOT NULL,
          device_counter INTEGER NOT NULL CHECK(device_counter>=1),
          kind TEXT NOT NULL CHECK(kind IN ('command','event','snapshot')),
          key_id TEXT NOT NULL,
          nonce TEXT NOT NULL,
          ciphertext TEXT NOT NULL,
          signature TEXT NOT NULL,
          created_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'received'
            CHECK(status IN ('received','applying','applied','rejected','expired')),
          received_at TEXT NOT NULL,
          applied_at TEXT,
          last_error TEXT,
          UNIQUE(workspace_id, relay_seq)
        );

        CREATE TABLE IF NOT EXISTS relay_cursor (
          workspace_id TEXT NOT NULL,
          direction TEXT NOT NULL CHECK(direction IN ('inbound','outbound')),
          last_applied_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_applied_seq>=0),
          updated_at TEXT NOT NULL,
          PRIMARY KEY(workspace_id, direction)
        );

        CREATE TABLE IF NOT EXISTS paired_mobile_devices (
          device_id TEXT PRIMARY KEY,
          workspace_id TEXT NOT NULL,
          account_id TEXT,
          display_name TEXT,
          key_id TEXT NOT NULL,
          ed25519_public_key TEXT NOT NULL,
          x25519_public_key TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active'
            CHECK(status IN ('pending','active','revoked')),
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          last_seen_at TEXT,
          revoked_at TEXT
        );

        CREATE TABLE IF NOT EXISTS relay_command_dedup (
          envelope_id TEXT PRIMARY KEY,
          command_type TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'claimed'
            CHECK(status IN ('claimed','succeeded','failed')),
          result_json TEXT,
          created_at TEXT NOT NULL,
          completed_at TEXT,
          FOREIGN KEY(envelope_id) REFERENCES relay_inbox(envelope_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_relay_outbox_due
          ON relay_outbox(status, next_attempt_at, inserted_at);
        CREATE INDEX IF NOT EXISTS idx_relay_outbox_event
          ON relay_outbox(event_seq);
        CREATE INDEX IF NOT EXISTS idx_relay_inbox_cursor
          ON relay_inbox(workspace_id, relay_seq);
        CREATE INDEX IF NOT EXISTS idx_relay_inbox_status
          ON relay_inbox(status, received_at);
        CREATE INDEX IF NOT EXISTS idx_paired_mobile_workspace
          ON paired_mobile_devices(workspace_id, status);
        CREATE INDEX IF NOT EXISTS idx_relay_command_dedup_created
          ON relay_command_dedup(created_at);
        """
    )


def _same_wire_payload(row, envelope, include_relay_seq=False):
    fields = STORED_WIRE_FIELDS if include_relay_seq else WIRE_FIELDS
    return all(row[field] == envelope[field] for field in fields)


def stage_outbound_envelope(conn, envelope, event_seq=None, inserted_at=None):
    """Insert one encrypted outbound envelope in the caller's transaction.

    Returns ``True`` on first insertion and ``False`` for an identical retry.
    Reusing the id with different content is rejected.
    """

    item = validate_relay_envelope(envelope)
    timestamp = inserted_at or item["created_at"]
    existing = conn.execute(
        "SELECT * FROM relay_outbox WHERE envelope_id=?",
        (item["envelope_id"],),
    ).fetchone()
    if existing is not None:
        if not _same_wire_payload(existing, item):
            raise RelayEnvelopeConflictError("envelope_id already exists with different content")
        return False
    conn.execute(
        """
        INSERT INTO relay_outbox(
          envelope_id, version, workspace_id, sender_device_id,
          recipient_device_id, device_counter, kind, key_id, nonce,
          ciphertext, signature, created_at, expires_at, event_seq,
          inserted_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            item["envelope_id"],
            item["version"],
            item["workspace_id"],
            item["sender_device_id"],
            item["recipient_device_id"],
            item["device_counter"],
            item["kind"],
            item["key_id"],
            item["nonce"],
            item["ciphertext"],
            item["signature"],
            item["created_at"],
            item["expires_at"],
            event_seq,
            timestamp,
            timestamp,
        ),
    )
    return True


def ingest_inbound_envelope(conn, envelope, received_at=None):
    """Persist an inbound StoredRelayEnvelope once.

    The caller must verify its signature before applying the encrypted command.
    Duplicate delivery is harmless; conflicting reuse is rejected.
    """

    item = validate_relay_envelope(envelope, require_relay_seq=True)
    existing = conn.execute(
        "SELECT * FROM relay_inbox WHERE envelope_id=?",
        (item["envelope_id"],),
    ).fetchone()
    if existing is not None:
        if not _same_wire_payload(existing, item, include_relay_seq=True):
            raise RelayEnvelopeConflictError("envelope_id already exists with different content")
        return {"inserted": False, "duplicate": True, "envelope_id": item["envelope_id"]}
    sequence_owner = conn.execute(
        "SELECT envelope_id FROM relay_inbox WHERE workspace_id=? AND relay_seq=?",
        (item["workspace_id"], item["relay_seq"]),
    ).fetchone()
    if sequence_owner is not None:
        raise RelayEnvelopeConflictError("relay_seq already belongs to another envelope")
    timestamp = received_at or item["created_at"]
    conn.execute(
        """
        INSERT INTO relay_inbox(
          envelope_id, relay_seq, version, workspace_id, sender_device_id,
          recipient_device_id, device_counter, kind, key_id, nonce,
          ciphertext, signature, created_at, expires_at, received_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            item["envelope_id"],
            item["relay_seq"],
            item["version"],
            item["workspace_id"],
            item["sender_device_id"],
            item["recipient_device_id"],
            item["device_counter"],
            item["kind"],
            item["key_id"],
            item["nonce"],
            item["ciphertext"],
            item["signature"],
            item["created_at"],
            item["expires_at"],
            timestamp,
        ),
    )
    return {"inserted": True, "duplicate": False, "envelope_id": item["envelope_id"]}


def claim_relay_command(conn, envelope_id, command_type, created_at):
    """Claim one decrypted command, enforcing the protocol v1 whitelist."""

    if command_type not in RELAY_ALLOWED_COMMANDS:
        raise ValueError("unsupported Relay command")
    inbox = conn.execute(
        "SELECT kind FROM relay_inbox WHERE envelope_id=?",
        (envelope_id,),
    ).fetchone()
    if inbox is None or inbox["kind"] != "command":
        raise ValueError("Relay command envelope is missing")
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO relay_command_dedup(
          envelope_id, command_type, status, created_at
        ) VALUES(?,?,'claimed',?)
        """,
        (envelope_id, command_type, created_at),
    )
    if cursor.rowcount == 1:
        return True
    existing = conn.execute(
        "SELECT command_type FROM relay_command_dedup WHERE envelope_id=?",
        (envelope_id,),
    ).fetchone()
    if existing["command_type"] != command_type:
        raise RelayEnvelopeConflictError("envelope command type changed on retry")
    return False


def advance_relay_cursor(conn, workspace_id, relay_seq, updated_at, direction="inbound"):
    """Advance a cursor monotonically; older replays never move it backwards."""

    _validate_text(workspace_id, "workspace_id")
    if direction not in {"inbound", "outbound"}:
        raise ValueError("unsupported Relay cursor direction")
    if isinstance(relay_seq, bool) or not isinstance(relay_seq, int) or relay_seq < 0:
        raise ValueError("relay_seq must be a non-negative integer")
    conn.execute(
        """
        INSERT INTO relay_cursor(workspace_id, direction, last_applied_seq, updated_at)
        VALUES(?,?,?,?)
        ON CONFLICT(workspace_id, direction) DO UPDATE SET
          last_applied_seq=MAX(relay_cursor.last_applied_seq, excluded.last_applied_seq),
          updated_at=CASE
            WHEN excluded.last_applied_seq>=relay_cursor.last_applied_seq
            THEN excluded.updated_at ELSE relay_cursor.updated_at END
        """,
        (workspace_id, direction, relay_seq, updated_at),
    )
    return conn.execute(
        "SELECT last_applied_seq FROM relay_cursor WHERE workspace_id=? AND direction=?",
        (workspace_id, direction),
    ).fetchone()["last_applied_seq"]


def complete_relay_command(conn, envelope_id, relay_seq, workspace_id, succeeded, result, completed_at):
    """Atomically complete a claimed command and advance the inbound cursor."""

    status = "succeeded" if succeeded else "failed"
    result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
    updated = conn.execute(
        """
        UPDATE relay_command_dedup
        SET status=?, result_json=?, completed_at=?
        WHERE envelope_id=? AND status='claimed'
        """,
        (status, result_json, completed_at, envelope_id),
    )
    if updated.rowcount != 1:
        return False
    conn.execute(
        """
        UPDATE relay_inbox
        SET status='applied', applied_at=?, last_error=?
        WHERE envelope_id=?
        """,
        (completed_at, None if succeeded else "command_failed", envelope_id),
    )
    advance_relay_cursor(conn, workspace_id, relay_seq, completed_at, direction="inbound")
    return True
