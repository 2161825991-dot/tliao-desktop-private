"""Cryptographic primitives shared by the desktop Relay adapter and tests.

The public wire contract is intentionally small and deterministic. Private
keys are supplied by the caller's secure-store boundary and are never logged
or persisted by this module.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any, Mapping

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nacl.bindings import (
    crypto_aead_xchacha20poly1305_ietf_ABYTES,
    crypto_aead_xchacha20poly1305_ietf_KEYBYTES,
    crypto_aead_xchacha20poly1305_ietf_NPUBBYTES,
    crypto_aead_xchacha20poly1305_ietf_decrypt,
    crypto_aead_xchacha20poly1305_ietf_encrypt,
)
from nacl.exceptions import CryptoError


PROTOCOL_VERSION = 1
HKDF_SALT_PREFIX = b"tliao-relay-v1\x00"
HKDF_INFO_PREFIX = b"pairwise-content-key\x00"
ENVELOPE_AAD_FIELDS = (
    "version",
    "envelope_id",
    "workspace_id",
    "sender_device_id",
    "recipient_device_id",
    "device_counter",
    "kind",
    "key_id",
    "created_at",
    "expires_at",
)
ENVELOPE_SIGNED_FIELDS = ENVELOPE_AAD_FIELDS + ("nonce", "ciphertext")


class RelayCryptoError(ValueError):
    """Raised when encrypted Relay data is invalid or cannot be verified."""


def canonical_json(value: Any) -> bytes:
    """Encode protocol JSON as stable UTF-8 without optional whitespace."""

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _selected_mapping(source: Mapping[str, Any], fields: tuple[str, ...]) -> dict:
    missing = [field for field in fields if field not in source]
    if missing:
        raise RelayCryptoError("missing cryptographic fields: " + ", ".join(missing))
    return {field: source[field] for field in fields}


def envelope_aad(envelope: Mapping[str, Any]) -> bytes:
    return canonical_json(_selected_mapping(envelope, ENVELOPE_AAD_FIELDS))


def envelope_signing_bytes(envelope: Mapping[str, Any]) -> bytes:
    return canonical_json(_selected_mapping(envelope, ENVELOPE_SIGNED_FIELDS))


def derive_pairing_key(
    local_private_key: bytes,
    peer_public_key: bytes,
    *,
    workspace_id: str,
    hub_device_id: str,
    mobile_device_id: str,
) -> bytes:
    """Derive one 32-byte content key for one Hub/mobile pairing."""

    try:
        shared_secret = X25519PrivateKey.from_private_bytes(local_private_key).exchange(
            X25519PublicKey.from_public_bytes(peer_public_key)
        )
    except (TypeError, ValueError) as exc:
        raise RelayCryptoError("invalid X25519 key material") from exc
    salt = hashlib.sha256(HKDF_SALT_PREFIX + workspace_id.encode("utf-8")).digest()
    info = HKDF_INFO_PREFIX + b"\x00".join(
        part.encode("utf-8")
        for part in (workspace_id, hub_device_id, mobile_device_id)
    )
    return HKDF(
        algorithm=hashes.SHA256(),
        length=crypto_aead_xchacha20poly1305_ietf_KEYBYTES,
        salt=salt,
        info=info,
    ).derive(shared_secret)


def seal_payload(
    plaintext: bytes,
    *,
    content_key: bytes,
    nonce: bytes,
    aad: bytes,
) -> bytes:
    if len(content_key) != crypto_aead_xchacha20poly1305_ietf_KEYBYTES:
        raise RelayCryptoError("content key must be 32 bytes")
    if len(nonce) != crypto_aead_xchacha20poly1305_ietf_NPUBBYTES:
        raise RelayCryptoError("XChaCha20 nonce must be 24 bytes")
    return crypto_aead_xchacha20poly1305_ietf_encrypt(
        plaintext, aad, nonce, content_key
    )


def open_payload(
    ciphertext: bytes,
    *,
    content_key: bytes,
    nonce: bytes,
    aad: bytes,
) -> bytes:
    if len(ciphertext) < crypto_aead_xchacha20poly1305_ietf_ABYTES:
        raise RelayCryptoError("ciphertext is too short")
    try:
        return crypto_aead_xchacha20poly1305_ietf_decrypt(
            ciphertext, aad, nonce, content_key
        )
    except (CryptoError, ValueError) as exc:
        raise RelayCryptoError("ciphertext authentication failed") from exc


def sign_envelope(envelope: Mapping[str, Any], private_key: bytes) -> str:
    try:
        signature = Ed25519PrivateKey.from_private_bytes(private_key).sign(
            envelope_signing_bytes(envelope)
        )
    except (TypeError, ValueError) as exc:
        raise RelayCryptoError("invalid Ed25519 private key") from exc
    return base64.b64encode(signature).decode("ascii")


def verify_envelope_signature(envelope: Mapping[str, Any], public_key: bytes) -> None:
    try:
        signature = base64.b64decode(str(envelope["signature"]), validate=True)
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, envelope_signing_bytes(envelope)
        )
    except Exception as exc:
        raise RelayCryptoError("envelope signature verification failed") from exc


def decode_base64(value: str, *, expected_length: int | None = None) -> bytes:
    try:
        decoded = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise RelayCryptoError("invalid base64") from exc
    if expected_length is not None and len(decoded) != expected_length:
        raise RelayCryptoError(f"decoded value must be {expected_length} bytes")
    return decoded


def encode_base64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")
