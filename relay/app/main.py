import asyncio
import hashlib
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Optional

from fastapi import Depends, FastAPI, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import models
from .code_store import (
    DevelopmentEmailProvider,
    MemoryVerificationCodeStore,
    OperatorEmailProvider,
    RedisVerificationCodeStore,
    UnavailableEmailProvider,
)
from .config import Settings, get_settings
from .db import Base, SessionLocal, engine, get_db
from .dependencies import (
    DeviceAuth,
    current_user,
    device_auth,
    hub_device_auth,
    idempotency_key,
    pairing_device_auth,
)
from .errors import RelayError, error_response
from .schemas import (
    ClaimPairingBody,
    ConfirmPairingBody,
    CreatePairingBody,
    EnvelopeAckBody,
    PushTokenBody,
    RefreshBody,
    RelayEnvelopeIn,
    RequestCodeBody,
    VerifyCodeBody,
)
from .security import (
    canonical_pairing,
    create_access_token,
    encrypt_push_token,
    hash_token,
    hmac_value,
    new_refresh_token,
    utcnow,
    verify_ed25519,
)
from .services import (
    acknowledge,
    expire_envelopes,
    get_workspace_for_user,
    idempotency_replay,
    query_events,
    routed_dict,
    save_idempotency,
    store_envelope,
)

logger = logging.getLogger("tliao.relay")
settings = get_settings()
code_store = (
    RedisVerificationCodeStore(settings.redis_url, settings.code_pepper)
    if settings.redis_url
    else MemoryVerificationCodeStore(settings.code_pepper)
)
if settings.operator_email_mode:
    email_provider = OperatorEmailProvider(
        code_store.redis,
        settings.email_code_ttl_seconds,
    )
elif settings.env in {"development", "test"}:
    email_provider = DevelopmentEmailProvider()
else:
    email_provider = UnavailableEmailProvider()


@asynccontextmanager
async def lifespan(_app):
    if settings.env in {"development", "test"}:
        Base.metadata.create_all(engine)
    yield


production = settings.env == "production"
app = FastAPI(
    title="t聊 Relay",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None if production else "/docs",
    redoc_url=None if production else "/redoc",
    openapi_url=None if production else "/openapi.json",
)
if settings.cors_origin_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Request-ID",
            "X-Device-ID",
            "X-Device-Counter",
            "X-Device-Signature",
        ],
    )


@app.middleware("http")
async def protocol_headers(request: Request, call_next):
    supplied = request.headers.get("X-Request-ID", "")
    rid = supplied if supplied and len(supplied) <= 128 else str(uuid.uuid4())
    request.state.request_id = rid
    if request.method in {"POST", "DELETE"}:
        key = request.headers.get("Idempotency-Key", "")
        if not key:
            return error_response(
                request,
                400,
                "invalid_idempotency_key",
                "Idempotency-Key is required",
            )
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if production:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


@app.exception_handler(RelayError)
async def relay_error_handler(request, exc):
    return error_response(request, exc.status_code, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request, _exc):
    return error_response(
        request, 422, "validation_error", "Request data is invalid"
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request, exc):
    logger.exception("request failed request_id=%s", request.state.request_id)
    return error_response(
        request, 500, "internal_error", "The service could not process the request"
    )


def payload_response(payload, request, status_code=200):
    response = JSONResponse(status_code=status_code, content=payload)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


async def raw_body(request):
    return await request.body()


def normalize_email(email):
    return str(email).strip().lower()


def issue_tokens(db, user, family_id=None):
    raw = new_refresh_token()
    refresh = models.RefreshToken(
        family_id=family_id or str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hash_token(raw),
        expires_at=utcnow() + timedelta(seconds=settings.refresh_ttl_seconds),
    )
    db.add(refresh)
    db.flush()
    return {
        "access_token": create_access_token(settings, user.id),
        "refresh_token": raw,
        "token_type": "bearer",
        "access_expires_in": settings.access_ttl_seconds,
        "refresh_expires_in": settings.refresh_ttl_seconds,
    }, refresh


@app.get("/healthz")
def healthz():
    return {
        "ok": True,
        "service": "tliao-relay",
        "version": "0.1.0",
        "release": settings.release,
    }


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        if settings.redis_url:
            code_store.redis.ping()
    except Exception:
        logger.warning("readiness dependency check failed", exc_info=False)
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "service": "tliao-relay",
                "release": settings.release,
            },
        )
    return {
        "ok": True,
        "service": "tliao-relay",
        "release": settings.release,
    }


@app.post("/v1/auth/email/request-code")
async def request_code(
    body: RequestCodeBody,
    request: Request,
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    email = normalize_email(body.email)
    raw = await raw_body(request)
    scope = "email:" + hashlib.sha256(email.encode()).hexdigest()
    replay = idempotency_replay(db, scope, request.url.path, key, raw)
    if replay:
        return replay
    code = code_store.issue(email, settings.email_code_ttl_seconds)
    email_provider.deliver(email, code)
    payload = {
        "ok": True,
        "expires_in": settings.email_code_ttl_seconds,
        "cooldown_seconds": 60,
    }
    if settings.env in {"development", "test"} and settings.dev_expose_email_code:
        payload["test_code"] = code
    save_idempotency(db, scope, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/auth/email/verify")
async def verify_code(
    body: VerifyCodeBody,
    request: Request,
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    email = normalize_email(body.email)
    raw = await raw_body(request)
    scope = "email:" + hashlib.sha256(email.encode()).hexdigest()
    replay = idempotency_replay(db, scope, request.url.path, key, raw)
    if replay:
        return replay
    if not code_store.consume(email, body.code):
        raise RelayError(401, "invalid_verification_code", "Verification code is invalid or expired")
    user = db.query(models.User).filter_by(email_normalized=email).first()
    if not user:
        user = models.User(email_normalized=email)
        db.add(user)
        db.commit()
        db.refresh(user)
    payload, _token = issue_tokens(db, user)
    save_idempotency(db, scope, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/auth/refresh")
async def refresh(
    body: RefreshBody,
    request: Request,
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    digest = hash_token(body.refresh_token)
    scope = "refresh:" + digest
    replay = idempotency_replay(db, scope, request.url.path, key, raw)
    if replay:
        return replay
    token = db.query(models.RefreshToken).filter_by(token_hash=digest).first()
    if not token or token.revoked_at or token.expires_at.replace(tzinfo=token.expires_at.tzinfo or utcnow().tzinfo) <= utcnow():
        raise RelayError(401, "invalid_refresh_token", "Refresh token is invalid or expired")
    if token.used_at:
        db.query(models.RefreshToken).filter_by(family_id=token.family_id).update(
            {"revoked_at": utcnow()}, synchronize_session=False
        )
        db.commit()
        raise RelayError(401, "refresh_token_reuse", "Refresh token reuse was detected")
    token.used_at = utcnow()
    user = db.get(models.User, token.user_id)
    payload, replacement = issue_tokens(db, user, token.family_id)
    token.replaced_by_id = replacement.id
    save_idempotency(db, scope, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/auth/logout")
async def logout(
    body: RefreshBody,
    request: Request,
    user=Depends(current_user),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, user.id, request.url.path, key, raw)
    if replay:
        return replay
    token = db.query(models.RefreshToken).filter_by(
        token_hash=hash_token(body.refresh_token), user_id=user.id
    ).first()
    if token and not token.revoked_at:
        token.revoked_at = utcnow()
        db.commit()
    payload = {"ok": True}
    save_idempotency(db, user.id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.delete("/v1/account")
async def delete_account(
    request: Request,
    user=Depends(current_user),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, user.id, request.url.path, key, raw)
    if replay:
        return replay
    actor_id = user.id
    db.delete(user)
    db.commit()
    payload = {"ok": True, "deleted": True}
    save_idempotency(db, actor_id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/hubs/pairings")
async def create_pairing(
    body: CreatePairingBody,
    request: Request,
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    scope = "pending-hub:" + body.device_id
    replay = idempotency_replay(db, scope, request.url.path, key, raw)
    if replay:
        return replay
    verify_ed25519(
        body.signing_public_key,
        body.hub_signature,
        canonical_pairing(
            body.device_id,
            body.display_name,
            body.signing_public_key,
            body.encryption_public_key,
            body.nonce,
        ),
    )
    hub = db.get(models.Device, body.device_id)
    if hub:
        if (
            hub.device_type != "hub"
            or hub.revoked_at
            or hub.signing_public_key != body.signing_public_key
            or hub.encryption_public_key != body.encryption_public_key
        ):
            raise RelayError(409, "device_id_conflict", "Device ID is already registered")
        workspace = db.get(models.Workspace, hub.workspace_id)
        hub.display_name = body.display_name
    else:
        workspace = models.Workspace(owner_user_id=None)
        db.add(workspace)
        db.flush()
        hub = models.Device(
            id=body.device_id,
            user_id=None,
            workspace_id=workspace.id,
            device_type="hub",
            display_name=body.display_name,
            signing_public_key=body.signing_public_key,
            encryption_public_key=body.encryption_public_key,
            active=False,
        )
        db.add(hub)
    pairing = models.Pairing(
        workspace_id=workspace.id,
        hub_device_id=hub.id,
        nonce=body.nonce,
        hub_signature=body.hub_signature,
        expires_at=utcnow() + timedelta(minutes=5),
    )
    db.add(pairing)
    db.commit()
    qr = {
        "version": 1,
        "relay_url": settings.public_url,
        "pairing_id": pairing.id,
        "hub_public_key": body.encryption_public_key,
        "hub_signing_public_key": body.signing_public_key,
        "nonce": body.nonce,
        "expires_at": pairing.expires_at.isoformat(),
        "hub_signature": body.hub_signature,
    }
    payload = {"ok": True, "workspace_id": workspace.id, "pairing": qr}
    save_idempotency(db, scope, request.url.path, key, raw, 201, payload)
    return payload_response(payload, request, 201)


@app.post("/v1/pairings/claim")
async def claim_pairing(
    body: ClaimPairingBody,
    request: Request,
    user=Depends(current_user),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    pairing_id = body.pairing_id
    replay = idempotency_replay(db, user.id, request.url.path + ":" + pairing_id, key, raw)
    if replay:
        return replay
    pairing = db.get(models.Pairing, pairing_id)
    if not pairing or pairing.status != "pending" or pairing.expires_at.replace(tzinfo=pairing.expires_at.tzinfo or utcnow().tzinfo) <= utcnow():
        raise RelayError(410, "pairing_expired", "Pairing is invalid or expired")
    if body.nonce != pairing.nonce or body.hub_signature != pairing.hub_signature:
        raise RelayError(403, "pairing_proof_mismatch", "Pairing QR proof does not match")
    workspace = db.get(models.Workspace, pairing.workspace_id)
    if workspace.owner_user_id not in {None, user.id}:
        raise RelayError(403, "pairing_forbidden", "Pairing belongs to another account")
    if db.get(models.Device, body.device_id):
        raise RelayError(409, "device_id_conflict", "Device ID is already registered")
    comparison_code = f"{int(hmac_value(settings.code_pepper, pairing.id + body.signing_public_key)[:12], 16) % 1_000_000:06d}"
    hub = db.get(models.Device, pairing.hub_device_id)
    workspace.owner_user_id = user.id
    hub.user_id = user.id
    device = models.Device(
        id=body.device_id,
        user_id=user.id,
        workspace_id=workspace.id,
        device_type="mobile",
        display_name=body.display_name,
        signing_public_key=body.signing_public_key,
        encryption_public_key=body.encryption_public_key,
        active=False,
    )
    db.add(device)
    pairing.mobile_device_id = device.id
    pairing.comparison_code_hash = hmac_value(settings.code_pepper, pairing.id + comparison_code)
    pairing.status = "claimed"
    pairing.claimed_at = utcnow()
    db.commit()
    payload = {
        "ok": True,
        "pairing_id": pairing.id,
        "comparison_code": comparison_code,
        "status": "pending_confirmation",
        "workspace_id": pairing.workspace_id,
        "hub_device_id": pairing.hub_device_id,
    }
    save_idempotency(db, user.id, request.url.path + ":" + pairing_id, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/pairings/{pairing_id}/confirm")
async def confirm_pairing(
    pairing_id: str,
    body: ConfirmPairingBody,
    request: Request,
    auth: DeviceAuth = Depends(pairing_device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    scope = auth.device.id
    replay = idempotency_replay(db, scope, request.url.path, key, raw)
    if replay:
        return replay
    pairing = db.get(models.Pairing, pairing_id)
    if (
        not pairing
        or pairing.status != "claimed"
        or pairing.hub_device_id != auth.device.id
        or pairing.expires_at.replace(tzinfo=pairing.expires_at.tzinfo or utcnow().tzinfo) <= utcnow()
    ):
        raise RelayError(410, "pairing_expired", "Pairing is invalid or expired")
    expected = hmac_value(settings.code_pepper, pairing.id + body.comparison_code)
    if not secrets.compare_digest(expected, pairing.comparison_code_hash):
        raise RelayError(403, "comparison_code_mismatch", "Comparison code does not match")
    if body.device_counter != auth.counter or auth.counter <= auth.device.last_counter:
        raise RelayError(409, "device_counter_replay", "Device counter has already been used")
    mobile = db.get(models.Device, pairing.mobile_device_id)
    auth.device.active = True
    mobile.active = True
    pairing.status = "confirmed"
    pairing.confirmed_at = utcnow()
    auth.device.last_counter = auth.counter
    db.commit()
    payload = {
        "ok": True,
        "workspace_id": pairing.workspace_id,
        "device_id": mobile.id,
        "status": "active",
    }
    save_idempotency(db, scope, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.get("/v1/hubs/pairings/{pairing_id}")
def pairing_status(
    pairing_id: str,
    auth: DeviceAuth = Depends(pairing_device_auth),
    db: Session = Depends(get_db),
):
    pairing = db.get(models.Pairing, pairing_id)
    if not pairing or pairing.hub_device_id != auth.device.id:
        raise RelayError(404, "pairing_not_found", "Pairing was not found")
    expired = (
        pairing.expires_at.replace(
            tzinfo=pairing.expires_at.tzinfo or utcnow().tzinfo
        )
        <= utcnow()
    )
    if expired and pairing.status != "confirmed":
        raise RelayError(410, "pairing_expired", "Pairing is invalid or expired")
    mobile = db.get(models.Device, pairing.mobile_device_id) if pairing.mobile_device_id else None
    comparison_code = None
    if mobile and pairing.status in {"claimed", "confirmed"}:
        comparison_code = (
            f"{int(hmac_value(settings.code_pepper, pairing.id + mobile.signing_public_key)[:12], 16) % 1_000_000:06d}"
        )
    return {
        "pairing_id": pairing.id,
        "workspace_id": pairing.workspace_id,
        "status": pairing.status,
        "expires_at": pairing.expires_at.isoformat(),
        "comparison_code": comparison_code,
        "mobile_device": (
            {
                "device_id": mobile.id,
                "display_name": mobile.display_name,
                "signing_public_key": mobile.signing_public_key,
                "encryption_public_key": mobile.encryption_public_key,
            }
            if mobile
            else None
        ),
    }


@app.get("/v1/devices")
def devices(user=Depends(current_user), db: Session = Depends(get_db)):
    rows = db.query(models.Device).filter_by(user_id=user.id).all()
    return {
        "devices": [
            {
                "device_id": row.id,
                "type": row.device_type,
                "display_name": row.display_name,
                "active": row.active and row.revoked_at is None,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@app.delete("/v1/devices/{device_id}")
async def revoke_device(
    device_id: str,
    request: Request,
    user=Depends(current_user),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, user.id, request.url.path, key, raw)
    if replay:
        return replay
    device = db.get(models.Device, device_id)
    if not device or device.user_id != user.id:
        raise RelayError(404, "device_not_found", "Device was not found")
    device.active = False
    device.revoked_at = utcnow()
    db.commit()
    payload = {"ok": True, "device_id": device.id}
    save_idempotency(db, user.id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.post("/v1/push-tokens")
async def register_push_token(
    body: PushTokenBody,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, auth.device.id, request.url.path, key, raw)
    if replay:
        return replay
    if body.device_id != auth.device.id or body.device_counter != auth.counter:
        raise RelayError(403, "device_mismatch", "Push token device does not match")
    if auth.counter <= auth.device.last_counter:
        raise RelayError(409, "device_counter_replay", "Device counter has already been used")
    token_hash = hash_token(body.token)
    row = db.query(models.PushToken).filter_by(token_hash=token_hash).first()
    if not row:
        row = models.PushToken(
            device_id=auth.device.id,
            provider=body.provider,
            token_hash=token_hash,
            token_encrypted=encrypt_push_token(settings.push_secret, body.token),
        )
        db.add(row)
    auth.device.last_counter = auth.counter
    db.commit()
    payload = {"ok": True}
    save_idempotency(db, auth.device.id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


def workspace_id_for(user, db):
    return get_workspace_for_user(db, user.id).id


@app.get("/v1/bootstrap")
def bootstrap(
    device_id: Optional[str] = Query(default=None, min_length=1, max_length=128),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    workspace = get_workspace_for_user(db, user.id)
    hub = (
        db.query(models.Device)
        .filter_by(workspace_id=workspace.id, device_type="hub", active=True)
        .filter(models.Device.revoked_at.is_(None))
        .order_by(models.Device.created_at.asc())
        .first()
    )
    expire_envelopes(db, workspace.id)
    snapshot_query = db.query(models.RelayEnvelope).filter_by(
        workspace_id=workspace.id, kind="snapshot"
    ).filter(models.RelayEnvelope.status != "expired")
    if device_id:
        mobile = db.get(models.Device, device_id)
        if (
            not mobile
            or mobile.user_id != user.id
            or mobile.workspace_id != workspace.id
            or mobile.device_type != "mobile"
        ):
            raise RelayError(404, "device_not_found", "Mobile device was not found")
        if not mobile.active or mobile.revoked_at:
            raise RelayError(403, "device_revoked", "Mobile device has been revoked")
        snapshot_query = snapshot_query.filter_by(recipient_device_id=device_id)
    snapshot = snapshot_query.order_by(models.RelayEnvelope.relay_seq.desc()).first()
    latest = (
        db.query(models.RelayEnvelope.relay_seq)
        .filter_by(workspace_id=workspace.id)
        .order_by(models.RelayEnvelope.relay_seq.desc())
        .limit(1)
        .scalar()
        or 0
    )
    return {
        "workspace_id": workspace.id,
        "latest_seq": latest,
        "snapshot": routed_dict(snapshot) if snapshot else None,
        "hub_device": (
            {
                "device_id": hub.id,
                "signing_public_key": hub.signing_public_key,
                "encryption_public_key": hub.encryption_public_key,
            }
            if hub
            else None
        ),
    }


@app.get("/v1/events")
def events(
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    device_id: str = Query(min_length=1, max_length=128),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    workspace = get_workspace_for_user(db, user.id)
    rows, latest = query_events(db, workspace.id, after_seq, limit=limit)
    mobile = db.get(models.Device, device_id)
    if (
        not mobile
        or mobile.user_id != user.id
        or mobile.workspace_id != workspace.id
        or mobile.device_type != "mobile"
    ):
        raise RelayError(404, "device_not_found", "Mobile device was not found")
    if not mobile.active or mobile.revoked_at:
        raise RelayError(403, "device_revoked", "Mobile device has been revoked")
    eligible = [row for row in rows if row.recipient_device_id == mobile.id]
    next_seq = max((row.relay_seq for row in rows), default=latest)
    return {
        "events": [routed_dict(x) for x in eligible],
        "next_seq": next_seq,
        "latest_seq": latest,
    }


def route_list(route_type, route_key, after_seq, user, db):
    workspace = get_workspace_for_user(db, user.id)
    rows, latest = query_events(
        db, workspace.id, after_seq, route_type=route_type, route_key=route_key
    )
    return {"items": [routed_dict(x) for x in rows], "latest_seq": latest}


@app.get("/v1/rooms")
def rooms(
    after_seq: int = Query(default=0, ge=0),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    return route_list("room", None, after_seq, user, db)


@app.get("/v1/rooms/{room_id}/messages")
def messages(
    room_id: str,
    before: Optional[int] = Query(default=None, ge=1),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    workspace = get_workspace_for_user(db, user.id)
    query = db.query(models.RelayEnvelope).filter_by(
        workspace_id=workspace.id, route_type="message", route_key=room_id
    )
    if before:
        query = query.filter(models.RelayEnvelope.relay_seq < before)
    rows = query.order_by(models.RelayEnvelope.relay_seq.desc()).limit(100).all()
    return {"items": [routed_dict(x) for x in reversed(rows)]}


async def store_route(
    request, envelope, route_type, route_key, user, auth, key, db
):
    raw = await raw_body(request)
    replay = idempotency_replay(
        db, auth.device.id, request.url.path, key, raw
    )
    if replay:
        return replay
    workspace = get_workspace_for_user(db, user.id)
    if envelope.workspace_id != workspace.id:
        raise RelayError(403, "workspace_mismatch", "Envelope workspace does not match")
    row, created = store_envelope(
        db, envelope, route_type, route_key, settings.envelope_ttl_seconds
    )
    payload = {"ok": True, "created": created, "item": routed_dict(row)}
    status_code = 201 if created else 200
    save_idempotency(
        db,
        auth.device.id,
        request.url.path,
        key,
        raw,
        status_code,
        payload,
    )
    return payload_response(payload, request, status_code)


def ensure_envelope_counter(envelope, auth):
    if envelope.sender_device_id != auth.device.id or envelope.device_counter != auth.counter:
        raise RelayError(
            403, "device_mismatch", "Envelope sender or counter does not match request"
        )


@app.post("/v1/hubs/envelopes")
async def hub_send_envelope(
    body: RelayEnvelopeIn,
    request: Request,
    auth: DeviceAuth = Depends(hub_device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    """Accept one opaque Hub event for one active mobile device."""
    ensure_envelope_counter(body, auth)
    raw = await raw_body(request)
    replay = idempotency_replay(db, auth.device.id, request.url.path, key, raw)
    if replay:
        return replay
    if body.workspace_id != auth.device.workspace_id:
        raise RelayError(403, "workspace_mismatch", "Envelope workspace does not match")
    if body.kind not in {"event", "snapshot"}:
        raise RelayError(422, "invalid_hub_envelope", "Hub may only send events or snapshots")
    recipient = db.get(models.Device, body.recipient_device_id)
    if (
        not recipient
        or recipient.device_type != "mobile"
        or recipient.workspace_id != auth.device.workspace_id
        or not recipient.active
        or recipient.revoked_at
    ):
        raise RelayError(403, "invalid_recipient", "Recipient mobile device is not active")
    row, created = store_envelope(
        db,
        body,
        "device",
        recipient.id,
        settings.envelope_ttl_seconds,
    )
    payload = {"ok": True, "created": created, "item": routed_dict(row)}
    status_code = 201 if created else 200
    save_idempotency(
        db,
        auth.device.id,
        request.url.path,
        key,
        raw,
        status_code,
        payload,
    )
    return payload_response(payload, request, status_code)


@app.post("/v1/rooms")
async def create_room(
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(request, body, "room", None, user, auth, key, db)


@app.post("/v1/rooms/{room_id}/messages")
async def send_message(
    room_id: str,
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(request, body, "message", room_id, user, auth, key, db)


@app.post("/v1/rooms/{room_id}/archive")
async def archive_room(
    room_id: str,
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(
        request, body, "room_archive", room_id, user, auth, key, db
    )


@app.post("/v1/rooms/{room_id}/restore")
async def restore_room(
    room_id: str,
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(
        request, body, "room_restore", room_id, user, auth, key, db
    )


@app.get("/v1/agents")
def agents(
    after_seq: int = Query(default=0, ge=0),
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    return route_list("agent", None, after_seq, user, db)


@app.post("/v1/agents/{agent_id}/pause")
async def pause_agent(
    agent_id: str,
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(
        request, body, "agent_pause", agent_id, user, auth, key, db
    )


@app.post("/v1/agents/{agent_id}/resume")
async def resume_agent(
    agent_id: str,
    body: RelayEnvelopeIn,
    request: Request,
    user=Depends(current_user),
    auth: DeviceAuth = Depends(device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    ensure_envelope_counter(body, auth)
    return await store_route(
        request, body, "agent_resume", agent_id, user, auth, key, db
    )


@app.get("/v1/hubs/envelopes")
def hub_envelopes(
    after_seq: int = Query(default=0, ge=0),
    auth: DeviceAuth = Depends(hub_device_auth),
    db: Session = Depends(get_db),
):
    rows, latest = query_events(db, auth.device.workspace_id, after_seq)
    rows = [
        x
        for x in rows
        if x.kind == "command"
        and x.recipient_device_id in {auth.device.id, "workspace"}
    ]
    return {"items": [routed_dict(x) for x in rows], "latest_seq": latest}


@app.post("/v1/hubs/envelopes/ack")
async def hub_ack(
    body: EnvelopeAckBody,
    request: Request,
    auth: DeviceAuth = Depends(hub_device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, auth.device.id, request.url.path, key, raw)
    if replay:
        return replay
    if auth.device.device_type != "hub" or body.device_counter != auth.counter:
        raise RelayError(403, "hub_device_required", "An active Hub device is required")
    if auth.counter <= auth.device.last_counter:
        raise RelayError(409, "device_counter_replay", "Device counter has already been used")
    count = acknowledge(db, auth.device.workspace_id, body.envelope_ids)
    auth.device.last_counter = auth.counter
    db.commit()
    payload = {"ok": True, "acknowledged": count}
    save_idempotency(db, auth.device.id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


@app.delete("/v1/hubs/devices/{device_id}")
async def hub_revoke_mobile_device(
    device_id: str,
    request: Request,
    auth: DeviceAuth = Depends(hub_device_auth),
    key=Depends(idempotency_key),
    db: Session = Depends(get_db),
):
    raw = await raw_body(request)
    replay = idempotency_replay(db, auth.device.id, request.url.path, key, raw)
    if replay:
        return replay
    if auth.counter <= auth.device.last_counter:
        raise RelayError(409, "device_counter_replay", "Device counter has already been used")
    mobile = db.get(models.Device, device_id)
    if (
        not mobile
        or mobile.device_type != "mobile"
        or mobile.workspace_id != auth.device.workspace_id
    ):
        raise RelayError(404, "device_not_found", "Mobile device was not found")
    mobile.active = False
    mobile.revoked_at = utcnow()
    auth.device.last_counter = auth.counter
    db.commit()
    payload = {"ok": True, "device_id": mobile.id, "status": "revoked"}
    save_idempotency(db, auth.device.id, request.url.path, key, raw, 200, payload)
    return payload_response(payload, request)


async def websocket_identity(websocket, expected_type=None):
    """Authenticate an active device without placing credentials in the URL."""
    await websocket.accept()
    challenge = secrets.token_urlsafe(32)
    await websocket.send_json(
        {"type": "auth.challenge", "challenge": challenge, "expires_in": 10}
    )
    try:
        response = await asyncio.wait_for(websocket.receive_json(), timeout=10.0)
        device_id = str(response.get("device_id", ""))
        signature = str(response.get("signature", ""))
    except (asyncio.TimeoutError, WebSocketDisconnect, ValueError, TypeError):
        await websocket.close(code=4401)
        return None
    db = SessionLocal()
    device = db.get(models.Device, device_id)
    if (
        not device
        or not device.active
        or device.revoked_at
        or (expected_type and device.device_type != expected_type)
    ):
        db.close()
        await websocket.close(code=4403)
        return None
    try:
        verify_ed25519(
            device.signing_public_key,
            signature,
            ("tliao-ws-v1\n" + challenge + "\n" + device_id).encode("utf-8"),
        )
    except RelayError:
        db.close()
        await websocket.close(code=4401)
        return None
    return db, device


async def stream_loop(websocket, expected_type=None):
    identity = await websocket_identity(websocket, expected_type)
    if not identity:
        return
    db, device = identity
    cursor = int(websocket.query_params.get("after_seq", "0"))
    try:
        await websocket.send_json({"type": "ready", "workspace_id": device.workspace_id})
        while True:
            rows, latest = query_events(db, device.workspace_id, cursor, limit=100)
            eligible = [row for row in rows if row.recipient_device_id == device.id]
            if expected_type == "hub":
                eligible.extend(
                    row for row in rows if row.recipient_device_id == "workspace"
                )
            if eligible:
                await websocket.send_json(
                    {
                        "type": "events",
                        "items": [routed_dict(x) for x in eligible],
                        "latest_seq": latest,
                    }
                )
            if rows:
                cursor = max(row.relay_seq for row in rows)
            try:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=2.0)
                if message.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, RelayError):
        pass
    finally:
        db.close()


@app.websocket("/v1/stream")
async def mobile_stream(websocket: WebSocket):
    await stream_loop(websocket, "mobile")


@app.websocket("/v1/hubs/connect")
async def hub_stream(websocket: WebSocket):
    await stream_loop(websocket, "hub")
