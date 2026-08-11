"""Local persistence primitives for the t聊 Mobile Relay protocol.

This module deliberately does not open sockets and never accepts an admin
token.  It provides the transaction-safe SQLite boundary used by the desktop
Hub adapter; transport, secure-store access, signing, and encryption live
outside this module.
"""

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from tliao_relay_crypto import (
    canonical_json,
    decode_base64,
    derive_pairing_key,
    encode_base64,
    envelope_aad,
    open_payload,
    seal_payload,
    sign_envelope,
    verify_envelope_signature,
)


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
RELAY_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,160}$")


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


@dataclass(frozen=True)
class RelayIdentity:
    device_id: str
    key_id: str
    signing_private_key: bytes
    signing_public_key: bytes
    encryption_private_key: bytes
    encryption_public_key: bytes

    def public_record(self):
        return {
            "device_id": self.device_id,
            "key_id": self.key_id,
            "signing_public_key": encode_base64(self.signing_public_key),
            "encryption_public_key": encode_base64(self.encryption_public_key),
        }


def _derive_domain_key(master_secret, purpose):
    if not isinstance(master_secret, str) or len(master_secret) < 32:
        raise ValueError("Relay master secret is invalid")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=hashlib.sha256(b"tliao-relay-identity-v1").digest(),
        info=("tliao-relay-identity-v1:" + purpose).encode("utf-8"),
    ).derive(master_secret.encode("utf-8"))


def derive_relay_identity(master_secret):
    """Derive a stable Relay identity from the Keychain-backed device secret."""

    signing_seed = _derive_domain_key(master_secret, "ed25519")
    encryption_seed = _derive_domain_key(master_secret, "x25519")
    signing_private = Ed25519PrivateKey.from_private_bytes(signing_seed)
    encryption_private = X25519PrivateKey.from_private_bytes(encryption_seed)
    signing_public = signing_private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    encryption_public = encryption_private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    fingerprint = hashlib.sha256(signing_public + encryption_public).hexdigest()[:32]
    return RelayIdentity(
        device_id="hub-" + fingerprint,
        key_id="relay-identity-v1",
        signing_private_key=signing_seed,
        signing_public_key=signing_public,
        encryption_private_key=encryption_seed,
        encryption_public_key=encryption_public,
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


def _wire_timestamp(value, field):
    parsed = _parse_timestamp(value, field)
    return (
        parsed.astimezone(dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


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


def validate_mobile_command(command):
    """Validate decrypted mobile command v1 before business dispatch.

    This mirrors ``protocol/mobile-command-v1.schema.json`` at the Hub trust
    boundary without adding a runtime JSON Schema dependency.
    """

    if not isinstance(command, dict):
        raise RelayEnvelopeValidationError("command must be an object")
    expected = {"version", "operation_id", "type", "sent_at", "payload"}
    if set(command) != expected:
        raise RelayEnvelopeValidationError("command fields do not match protocol v1")
    if command["version"] != 1:
        raise RelayEnvelopeValidationError("command version must be 1")
    operation_id = command["operation_id"]
    if not isinstance(operation_id, str) or not RELAY_OPERATION_ID_RE.fullmatch(operation_id):
        raise RelayEnvelopeValidationError("operation_id is invalid")
    command_type = command["type"]
    if command_type not in RELAY_ALLOWED_COMMANDS:
        raise RelayEnvelopeValidationError("command type is not allowed")
    _parse_timestamp(command["sent_at"], "sent_at")
    payload = command["payload"]
    if not isinstance(payload, dict):
        raise RelayEnvelopeValidationError("command payload must be an object")

    def exact(fields):
        if set(payload) != set(fields):
            raise RelayEnvelopeValidationError(
                f"{command_type} payload fields do not match protocol v1"
            )

    def text(field, minimum=1, maximum=128):
        _validate_text(payload.get(field), field, minimum=minimum, maximum=maximum)

    if command_type == "room.create":
        exact({"title", "agent_ids"})
        text("title", maximum=200)
        agent_ids = payload["agent_ids"]
        if not isinstance(agent_ids, list) or len(agent_ids) > 32:
            raise RelayEnvelopeValidationError("agent_ids must be an array of at most 32 items")
        if any(not isinstance(value, str) or not 1 <= len(value) <= 128 for value in agent_ids):
            raise RelayEnvelopeValidationError("agent_ids contains an invalid id")
        if len(set(agent_ids)) != len(agent_ids):
            raise RelayEnvelopeValidationError("agent_ids must be unique")
    elif command_type == "message.send":
        exact({"room_id", "content", "client_message_id"})
        text("room_id")
        text("content", maximum=200_000)
        client_message_id = payload.get("client_message_id")
        if not isinstance(client_message_id, str) or not RELAY_OPERATION_ID_RE.fullmatch(
            client_message_id
        ):
            raise RelayEnvelopeValidationError("client_message_id is invalid")
    elif command_type in {"room.archive", "room.restore"}:
        exact({"room_id"})
        text("room_id")
    else:
        exact({"agent_id"})
        text("agent_id")
    return command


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
          ack_counter INTEGER,
          ack_idempotency_key TEXT,
          acknowledged_at TEXT,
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
          last_counter INTEGER NOT NULL DEFAULT 0 CHECK(last_counter>=0),
          revoke_counter INTEGER,
          revoke_idempotency_key TEXT,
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

        CREATE TABLE IF NOT EXISTS relay_pairings (
          pairing_id TEXT PRIMARY KEY,
          workspace_id TEXT,
          status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','claimed','confirmed','expired','failed')),
          qr_json TEXT NOT NULL,
          comparison_code TEXT,
          mobile_device_id TEXT,
          confirm_counter INTEGER,
          confirm_idempotency_key TEXT,
          expires_at TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          confirmed_at TEXT,
          last_error TEXT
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
        CREATE INDEX IF NOT EXISTS idx_relay_pairings_status
          ON relay_pairings(status, expires_at);
        """
    )
    paired_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(paired_mobile_devices)")
    }
    if "last_counter" not in paired_columns:
        conn.execute(
            "ALTER TABLE paired_mobile_devices ADD COLUMN last_counter INTEGER NOT NULL DEFAULT 0"
        )
    for name, definition in (
        ("revoke_counter", "INTEGER"),
        ("revoke_idempotency_key", "TEXT"),
    ):
        if name not in paired_columns:
            conn.execute(
                f"ALTER TABLE paired_mobile_devices ADD COLUMN {name} {definition}"
            )
    inbox_columns = {row[1] for row in conn.execute("PRAGMA table_info(relay_inbox)")}
    for name, definition in (
        ("ack_counter", "INTEGER"),
        ("ack_idempotency_key", "TEXT"),
        ("acknowledged_at", "TEXT"),
    ):
        if name not in inbox_columns:
            conn.execute(f"ALTER TABLE relay_inbox ADD COLUMN {name} {definition}")


def ensure_relay_identity(
    conn, master_secret, relay_url="", workspace_id="", enabled=False, now=None
):
    identity = derive_relay_identity(master_secret)
    timestamp = now or dt.datetime.now(dt.timezone.utc).isoformat()
    existing = conn.execute("SELECT * FROM relay_identity WHERE id=1").fetchone()
    if existing is not None and existing["device_id"] not in {None, identity.device_id}:
        raise RelayEnvelopeConflictError("stored Relay identity does not match device secret")
    conn.execute(
        """
        INSERT INTO relay_identity(
          id, device_id, workspace_id, key_id, ed25519_public_key, x25519_public_key,
          enabled, relay_url, created_at, updated_at
        ) VALUES(1,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
          device_id=excluded.device_id,
          workspace_id=CASE
            WHEN excluded.workspace_id<>'' THEN excluded.workspace_id
            ELSE relay_identity.workspace_id END,
          key_id=excluded.key_id,
          ed25519_public_key=excluded.ed25519_public_key,
          x25519_public_key=excluded.x25519_public_key,
          enabled=excluded.enabled,
          relay_url=excluded.relay_url,
          updated_at=excluded.updated_at
        """,
        (
            identity.device_id,
            workspace_id,
            identity.key_id,
            encode_base64(identity.signing_public_key),
            encode_base64(identity.encryption_public_key),
            1 if enabled else 0,
            relay_url,
            timestamp,
            timestamp,
        ),
    )
    return identity


def _next_device_counter(conn):
    updated = conn.execute(
        "UPDATE relay_identity SET device_counter=device_counter+1 WHERE id=1"
    )
    if updated.rowcount != 1:
        raise ValueError("Relay identity is not initialized")
    return conn.execute(
        "SELECT device_counter FROM relay_identity WHERE id=1"
    ).fetchone()["device_counter"]


def allocate_relay_device_counter(conn):
    """Allocate the next Hub counter in the caller's transaction."""

    return _next_device_counter(conn)


def _outbox_row_as_envelope(row):
    return {field: row[field] for field in WIRE_FIELDS}


def _operation_envelope_id(workspace_id, recipient_device_id, operation_id):
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"tliao-relay-v1:{workspace_id}:{recipient_device_id}:{operation_id}",
        )
    )


def seal_outbound_payload(
    conn,
    *,
    master_secret,
    workspace_id,
    recipient_device_id,
    operation_id,
    kind,
    payload,
    event_seq=None,
    created_at=None,
    expires_at=None,
):
    """Encrypt, sign and stage one recipient-specific envelope atomically.

    The caller owns the surrounding SQLite transaction. A retry with the same
    operation id returns the original nonce, counter and ciphertext.
    """

    if kind not in {"event", "snapshot"}:
        raise ValueError("desktop outbound payload must be an event or snapshot")
    identity = derive_relay_identity(master_secret)
    envelope_id = _operation_envelope_id(
        workspace_id, recipient_device_id, operation_id
    )
    existing = conn.execute(
        "SELECT * FROM relay_outbox WHERE envelope_id=?", (envelope_id,)
    ).fetchone()
    if existing is not None:
        return _outbox_row_as_envelope(existing), False
    mobile = conn.execute(
        """
        SELECT * FROM paired_mobile_devices
        WHERE device_id=? AND workspace_id=? AND status='active'
        """,
        (recipient_device_id, workspace_id),
    ).fetchone()
    if mobile is None:
        raise ValueError("recipient mobile device is not active")
    counter = _next_device_counter(conn)
    created = _wire_timestamp(
        created_at
        or dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "created_at",
    )
    expires = _wire_timestamp(
        expires_at
        or (
            dt.datetime.fromisoformat(created.replace("Z", "+00:00"))
            + dt.timedelta(days=7)
        ).isoformat(),
        "expires_at",
    )
    key_id = str(mobile["key_id"])
    envelope = {
        "version": 1,
        "envelope_id": envelope_id,
        "workspace_id": workspace_id,
        "sender_device_id": identity.device_id,
        "recipient_device_id": recipient_device_id,
        "device_counter": counter,
        "kind": kind,
        "key_id": key_id,
        "created_at": created,
        "expires_at": expires,
    }
    content_key = derive_pairing_key(
        identity.encryption_private_key,
        decode_base64(str(mobile["x25519_public_key"]), expected_length=32),
        workspace_id=workspace_id,
        hub_device_id=identity.device_id,
        mobile_device_id=recipient_device_id,
    )
    nonce = os.urandom(24)
    envelope["nonce"] = encode_base64(nonce)
    envelope["ciphertext"] = encode_base64(
        seal_payload(
            canonical_json(payload),
            content_key=content_key,
            nonce=nonce,
            aad=envelope_aad(envelope),
        )
    )
    envelope["signature"] = sign_envelope(
        envelope, identity.signing_private_key
    )
    stage_outbound_envelope(
        conn, envelope, event_seq=event_seq, inserted_at=created
    )
    return envelope, True


def open_inbound_command(conn, envelope, *, master_secret, received_at=None):
    """Verify, persist and decrypt one mobile command inside the caller transaction."""

    item = validate_relay_envelope(envelope, require_relay_seq=True)
    if item["kind"] != "command":
        raise RelayEnvelopeValidationError("Hub inbound envelope must be a command")
    accepted_at = (
        _parse_timestamp(received_at, "received_at")
        if received_at
        else dt.datetime.now(dt.timezone.utc)
    )
    if _parse_timestamp(item["expires_at"], "expires_at") <= accepted_at:
        raise RelayEnvelopeValidationError("command envelope is expired")
    identity = derive_relay_identity(master_secret)
    if item["recipient_device_id"] not in {identity.device_id, "workspace"}:
        raise RelayEnvelopeValidationError("envelope is not addressed to this Hub")
    mobile = conn.execute(
        """
        SELECT * FROM paired_mobile_devices
        WHERE device_id=? AND workspace_id=? AND status='active'
        """,
        (item["sender_device_id"], item["workspace_id"]),
    ).fetchone()
    if mobile is None:
        raise RelayEnvelopeValidationError("sender mobile device is not active")
    verify_envelope_signature(
        item,
        decode_base64(str(mobile["ed25519_public_key"]), expected_length=32),
    )
    existing = conn.execute(
        "SELECT envelope_id FROM relay_inbox WHERE envelope_id=?",
        (item["envelope_id"],),
    ).fetchone()
    if existing is not None:
        result = ingest_inbound_envelope(conn, item, received_at=received_at)
        return None, result
    if item["device_counter"] <= int(mobile["last_counter"] or 0):
        raise RelayEnvelopeConflictError("mobile device counter replayed")
    result = ingest_inbound_envelope(conn, item, received_at=received_at)
    content_key = derive_pairing_key(
        identity.encryption_private_key,
        decode_base64(str(mobile["x25519_public_key"]), expected_length=32),
        workspace_id=item["workspace_id"],
        hub_device_id=identity.device_id,
        mobile_device_id=item["sender_device_id"],
    )
    plaintext = open_payload(
        decode_base64(item["ciphertext"]),
        content_key=content_key,
        nonce=decode_base64(item["nonce"], expected_length=24),
        aad=envelope_aad(item),
    )
    try:
        command = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RelayEnvelopeValidationError("command plaintext is invalid JSON") from exc
    validate_mobile_command(command)
    conn.execute(
        "UPDATE paired_mobile_devices SET last_counter=?, last_seen_at=? WHERE device_id=?",
        (
            item["device_counter"],
            received_at or item["created_at"],
            item["sender_device_id"],
        ),
    )
    return command, result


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


def relay_command_result(conn, envelope_id):
    row = conn.execute(
        "SELECT command_type, status, result_json FROM relay_command_dedup WHERE envelope_id=?",
        (envelope_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        result = json.loads(row["result_json"]) if row["result_json"] else None
    except (TypeError, ValueError, json.JSONDecodeError):
        result = None
    return {
        "command_type": row["command_type"],
        "status": row["status"],
        "result": result,
    }


def pending_relay_ack(conn):
    row = conn.execute(
        """
        SELECT ack_counter, ack_idempotency_key
        FROM relay_inbox
        WHERE acknowledged_at IS NULL AND ack_counter IS NOT NULL
        ORDER BY ack_counter ASC LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    ids = [
        item["envelope_id"]
        for item in conn.execute(
            """
            SELECT envelope_id FROM relay_inbox
            WHERE acknowledged_at IS NULL AND ack_counter=? AND ack_idempotency_key=?
            ORDER BY relay_seq ASC
            """,
            (row["ack_counter"], row["ack_idempotency_key"]),
        ).fetchall()
    ]
    return {
        "counter": int(row["ack_counter"]),
        "idempotency_key": row["ack_idempotency_key"],
        "envelope_ids": ids,
    }


def prepare_relay_ack(conn, *, limit=100):
    """Persist a retry-stable ACK request and counter before network I/O."""

    existing = pending_relay_ack(conn)
    if existing:
        return existing
    rows = conn.execute(
        """
        SELECT envelope_id FROM relay_inbox
        WHERE status='applied' AND acknowledged_at IS NULL AND ack_counter IS NULL
        ORDER BY relay_seq ASC LIMIT ?
        """,
        (max(1, min(int(limit), 500)),),
    ).fetchall()
    ids = [row["envelope_id"] for row in rows]
    if not ids:
        return None
    counter = allocate_relay_device_counter(conn)
    digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:32]
    key = f"ack.{counter}.{digest}"
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        f"UPDATE relay_inbox SET ack_counter=?, ack_idempotency_key=? "
        f"WHERE envelope_id IN ({placeholders})",  # nosec B608 - placeholders are generated only
        (counter, key, *ids),
    )
    return {"counter": counter, "idempotency_key": key, "envelope_ids": ids}


def complete_relay_ack(conn, ack, acknowledged_at):
    ids = list(ack.get("envelope_ids") or [])
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cursor = conn.execute(
        f"""
        UPDATE relay_inbox SET acknowledged_at=?
        WHERE ack_counter=? AND ack_idempotency_key=?
          AND envelope_id IN ({placeholders})
        """,  # nosec B608 - placeholders are generated only
        (
            acknowledged_at,
            int(ack["counter"]),
            str(ack["idempotency_key"]),
            *ids,
        ),
    )
    return cursor.rowcount
