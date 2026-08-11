import hashlib
import json
from datetime import datetime, timedelta, timezone

from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from . import models
from .errors import RelayError
from .schemas import RelayEnvelopeIn
from .security import canonical_envelope, utcnow, verify_envelope


def aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def wire_datetime(value):
    """Return the one timestamp spelling covered by Relay signatures/AAD."""

    return (
        aware(value)
        .astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def envelope_dict(row):
    return {
        "version": row.version,
        "envelope_id": row.envelope_id,
        "workspace_id": row.workspace_id,
        "sender_device_id": row.sender_device_id,
        "recipient_device_id": row.recipient_device_id,
        "device_counter": row.device_counter,
        "kind": row.kind,
        "key_id": row.key_id,
        "nonce": row.nonce,
        "ciphertext": row.ciphertext,
        "signature": row.signature,
        "created_at": wire_datetime(row.created_at),
        "expires_at": wire_datetime(row.expires_at),
        "relay_seq": row.relay_seq,
    }


def routed_dict(row):
    return {
        "route_type": row.route_type,
        "route_key": row.route_key,
        "status": row.status,
        "envelope": envelope_dict(row),
    }


def expire_envelopes(db, workspace_id=None):
    query = db.query(models.RelayEnvelope).filter(
        models.RelayEnvelope.status == "queued",
        models.RelayEnvelope.expires_at <= utcnow(),
    )
    if workspace_id:
        query = query.filter(models.RelayEnvelope.workspace_id == workspace_id)
    changed = query.update(
        {"status": "expired"}, synchronize_session=False
    )
    if changed:
        db.commit()
    return changed


def store_envelope(
    db,
    envelope: RelayEnvelopeIn,
    route_type,
    route_key,
    max_ttl_seconds,
):
    envelope_id = str(envelope.envelope_id)
    existing = db.get(models.RelayEnvelope, envelope_id)
    incoming_fingerprint = hashlib.sha256(canonical_envelope(envelope)).hexdigest()
    if existing:
        existing_payload = envelope_dict(existing)
        existing_payload.pop("relay_seq", None)
        existing_model = RelayEnvelopeIn(**existing_payload)
        existing_fingerprint = hashlib.sha256(
            canonical_envelope(existing_model)
        ).hexdigest()
        if existing_fingerprint != incoming_fingerprint:
            raise RelayError(
                409,
                "envelope_id_conflict",
                "Envelope ID was already used with different content",
            )
        return existing, False

    device = db.get(models.Device, envelope.sender_device_id)
    if not device or not device.active or device.revoked_at:
        raise RelayError(401, "invalid_device", "Sender device is not active")
    if device.workspace_id != envelope.workspace_id:
        raise RelayError(403, "workspace_mismatch", "Device is not in this workspace")
    verify_envelope(device.signing_public_key, envelope)
    if envelope.device_counter <= device.last_counter:
        raise RelayError(
            409, "device_counter_replay", "Device counter has already been used"
        )
    created_at = envelope.created_at.astimezone(timezone.utc)
    expires_at = envelope.expires_at.astimezone(timezone.utc)
    if (expires_at - created_at).total_seconds() > max_ttl_seconds:
        raise RelayError(422, "invalid_expiry", "Envelope retention exceeds seven days")
    if expires_at <= utcnow():
        raise RelayError(422, "envelope_expired", "Envelope is already expired")

    workspace = (
        db.execute(
            select(models.Workspace)
            .where(models.Workspace.id == envelope.workspace_id)
            .with_for_update()
        )
        .scalars()
        .first()
    )
    if not workspace:
        raise RelayError(404, "workspace_not_found", "Workspace was not found")
    relay_seq = workspace.next_relay_seq
    workspace.next_relay_seq += 1
    row = models.RelayEnvelope(
        envelope_id=envelope_id,
        workspace_id=envelope.workspace_id,
        relay_seq=relay_seq,
        version=envelope.version,
        sender_device_id=envelope.sender_device_id,
        recipient_device_id=envelope.recipient_device_id,
        device_counter=envelope.device_counter,
        kind=envelope.kind,
        key_id=envelope.key_id,
        nonce=envelope.nonce,
        ciphertext=envelope.ciphertext,
        signature=envelope.signature,
        route_type=route_type,
        route_key=route_key,
        status="queued",
        created_at=created_at,
        expires_at=expires_at,
    )
    device.last_counter = envelope.device_counter
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.get(models.RelayEnvelope, envelope_id)
        if winner:
            return winner, False
        raise
    db.refresh(row)
    return row, True


def get_workspace_for_user(db, user_id):
    workspace = (
        db.query(models.Workspace)
        .filter(models.Workspace.owner_user_id == user_id)
        .order_by(models.Workspace.created_at.asc())
        .first()
    )
    if not workspace:
        raise RelayError(404, "workspace_not_found", "No workspace is paired")
    return workspace


def query_events(db, workspace_id, after_seq=0, route_type=None, route_key=None, limit=200):
    expire_envelopes(db, workspace_id)
    minimum = (
        db.query(func.min(models.RelayEnvelope.relay_seq))
        .filter(
            models.RelayEnvelope.workspace_id == workspace_id,
            models.RelayEnvelope.status != "expired",
        )
        .scalar()
    )
    latest = (
        db.query(func.max(models.RelayEnvelope.relay_seq))
        .filter(models.RelayEnvelope.workspace_id == workspace_id)
        .scalar()
        or 0
    )
    if minimum is not None and after_seq < minimum - 1:
        raise RelayError(
            409,
            "snapshot_required",
            "Event cursor is outside the retention window",
        )
    query = db.query(models.RelayEnvelope).filter(
        models.RelayEnvelope.workspace_id == workspace_id,
        models.RelayEnvelope.relay_seq > after_seq,
        models.RelayEnvelope.status != "expired",
    )
    if route_type:
        query = query.filter(models.RelayEnvelope.route_type == route_type)
    if route_key:
        query = query.filter(models.RelayEnvelope.route_key == route_key)
    rows = query.order_by(models.RelayEnvelope.relay_seq.asc()).limit(limit).all()
    return rows, latest


def idempotency_replay(db, actor_scope, endpoint, key, body):
    row = (
        db.query(models.IdempotencyRecord)
        .filter_by(actor_scope=actor_scope, endpoint=endpoint, key=key)
        .first()
    )
    if not row:
        return None
    digest = hashlib.sha256(body).hexdigest()
    if row.request_hash != digest:
        raise RelayError(
            409,
            "idempotency_conflict",
            "Idempotency key was reused with a different request",
        )
    return JSONResponse(status_code=row.status_code, content=json.loads(row.response_json))


def save_idempotency(db, actor_scope, endpoint, key, body, status_code, payload):
    row = models.IdempotencyRecord(
        actor_scope=actor_scope,
        endpoint=endpoint,
        key=key,
        request_hash=hashlib.sha256(body).hexdigest(),
        status_code=status_code,
        response_json=json.dumps(payload, separators=(",", ":"), sort_keys=True),
        expires_at=utcnow() + timedelta(days=7),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def acknowledge(db, workspace_id, envelope_ids):
    now = utcnow()
    rows = (
        db.query(models.RelayEnvelope)
        .filter(
            models.RelayEnvelope.workspace_id == workspace_id,
            models.RelayEnvelope.envelope_id.in_([str(x) for x in envelope_ids]),
        )
        .all()
    )
    for row in rows:
        if row.status == "queued":
            row.status = "delivered"
            row.delivered_at = now
    db.commit()
    return len(rows)
