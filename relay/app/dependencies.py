import re
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from . import models
from .config import Settings, get_settings
from .db import get_db
from .errors import RelayError
from .security import canonical_request, decode_access_token, verify_ed25519


def bearer_token(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise RelayError(401, "authentication_required", "Bearer authentication is required")
    return authorization[7:].strip()


def current_user(
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    payload = decode_access_token(settings, bearer_token(authorization))
    user = db.get(models.User, payload["sub"])
    if not user or user.deleted_at:
        raise RelayError(401, "invalid_access_token", "Access token is invalid or expired")
    return user


@dataclass
class DeviceAuth:
    device: models.Device
    counter: int


async def device_auth(
    request: Request,
    user=Depends(current_user),
    db: Session = Depends(get_db),
    x_device_id: str = Header(default="", alias="X-Device-ID"),
    x_device_counter: str = Header(default="", alias="X-Device-Counter"),
    x_device_signature: str = Header(default="", alias="X-Device-Signature"),
):
    if not x_device_id or not x_device_counter or not x_device_signature:
        raise RelayError(
            401, "device_authentication_required", "Device authentication is required"
        )
    try:
        counter = int(x_device_counter)
    except ValueError:
        raise RelayError(400, "invalid_device_counter", "Device counter is invalid")
    device = db.get(models.Device, x_device_id)
    if (
        not device
        or not device.active
        or device.revoked_at
        or device.user_id != user.id
    ):
        raise RelayError(401, "invalid_device", "Device is not active")
    idempotency_key = request.headers.get("Idempotency-Key", "")
    message = canonical_request(
        request.method,
        request.url.path,
        request.state.request_id,
        idempotency_key,
        counter,
        await request.body(),
    )
    verify_ed25519(device.signing_public_key, x_device_signature, message)
    return DeviceAuth(device=device, counter=counter)


async def pairing_device_auth(
    request: Request,
    db: Session = Depends(get_db),
    x_device_id: str = Header(default="", alias="X-Device-ID"),
    x_device_counter: str = Header(default="", alias="X-Device-Counter"),
    x_device_signature: str = Header(default="", alias="X-Device-Signature"),
):
    """Authenticate an inactive Hub for the one-time pairing confirmation."""
    if not x_device_id or not x_device_counter or not x_device_signature:
        raise RelayError(401, "device_authentication_required", "Device authentication is required")
    try:
        counter = int(x_device_counter)
    except ValueError:
        raise RelayError(400, "invalid_device_counter", "Device counter is invalid")
    device = db.get(models.Device, x_device_id)
    if not device or device.device_type != "hub" or device.revoked_at:
        raise RelayError(401, "invalid_device", "Provisional Hub device is invalid")
    message = canonical_request(
        request.method,
        request.url.path,
        request.state.request_id,
        request.headers.get("Idempotency-Key", ""),
        counter,
        await request.body(),
    )
    verify_ed25519(device.signing_public_key, x_device_signature, message)
    return DeviceAuth(device=device, counter=counter)


async def hub_device_auth(
    request: Request,
    db: Session = Depends(get_db),
    x_device_id: str = Header(default="", alias="X-Device-ID"),
    x_device_counter: str = Header(default="", alias="X-Device-Counter"),
    x_device_signature: str = Header(default="", alias="X-Device-Signature"),
):
    """Authenticate an active Hub without exposing a user bearer token to it."""
    auth = await pairing_device_auth(
        request,
        db,
        x_device_id,
        x_device_counter,
        x_device_signature,
    )
    if not auth.device.active or not auth.device.user_id:
        raise RelayError(401, "invalid_device", "Hub device is not active")
    return auth


def idempotency_key(
    value: str = Header(default="", alias="Idempotency-Key"),
):
    if not value or len(value) > 160 or not re.match(r"^[A-Za-z0-9._:-]+$", value):
        raise RelayError(
            400, "invalid_idempotency_key", "A valid Idempotency-Key is required"
        )
    return value
