import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import RelayError


def utcnow():
    return datetime.now(timezone.utc)


def hash_token(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hmac_value(secret, value):
    return hmac.new(
        secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def create_access_token(settings, user_id):
    now = utcnow()
    return jwt.encode(
        {
            "sub": user_id,
            "typ": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=settings.access_ttl_seconds)).timestamp()),
            "jti": str(uuid.uuid4()),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def decode_access_token(settings, token):
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise RelayError(401, "invalid_access_token", "Access token is invalid or expired")
    if payload.get("typ") != "access" or not payload.get("sub"):
        raise RelayError(401, "invalid_access_token", "Access token is invalid or expired")
    return payload


def new_refresh_token():
    return secrets.token_urlsafe(48)


def canonical_request(method, path, request_id, idempotency_key, counter, body):
    return "\n".join(
        [
            method.upper(),
            path,
            request_id,
            idempotency_key,
            str(counter),
            hashlib.sha256(body).hexdigest(),
        ]
    ).encode("utf-8")


def canonical_pairing(device_id, display_name, signing_public_key, encryption_public_key, nonce):
    return json.dumps(
        {
            "device_id": device_id,
            "display_name": display_name,
            "encryption_public_key": encryption_public_key,
            "nonce": nonce,
            "signing_public_key": signing_public_key,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def verify_ed25519(public_key_b64, signature_b64, message):
    try:
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key_b64, validate=True)
        )
        public_key.verify(base64.b64decode(signature_b64, validate=True), message)
    except (ValueError, InvalidSignature):
        raise RelayError(401, "invalid_device_signature", "Device signature is invalid")


def canonical_envelope(envelope):
    data = envelope.model_dump(mode="json")
    data.pop("signature", None)
    data.pop("relay_seq", None)
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def verify_envelope(public_key_b64, envelope):
    verify_ed25519(public_key_b64, envelope.signature, canonical_envelope(envelope))


def encrypt_push_token(secret, token):
    key = hashlib.sha256(secret.encode("utf-8")).digest()
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, token.encode("utf-8"), b"tliao-push-v1")
