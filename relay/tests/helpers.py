import base64
import json
import uuid
from datetime import timedelta, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.schemas import RelayEnvelopeIn
from app.security import canonical_envelope, canonical_pairing, canonical_request, utcnow


def b64(data):
    return base64.b64encode(data).decode("ascii")


def wire_time(value):
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def new_identity():
    private = Ed25519PrivateKey.generate()
    signing_public = b64(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    )
    encryption_public = b64(bytes(range(32)))
    return private, signing_public, encryption_public


def headers(key, token=None, request_id=None):
    result = {
        "Idempotency-Key": key,
        "X-Request-ID": request_id or "req-" + str(uuid.uuid4()),
    }
    if token:
        result["Authorization"] = "Bearer " + token
    return result


def signed_headers(private, device_id, counter, method, path, body, key, token):
    request_id = "req-" + str(uuid.uuid4())
    signature = private.sign(
        canonical_request(method, path, request_id, key, counter, body)
    )
    result = {
        "Idempotency-Key": key,
        "X-Request-ID": request_id,
        "X-Device-ID": device_id,
        "X-Device-Counter": str(counter),
        "X-Device-Signature": b64(signature),
        "Content-Type": "application/json",
    }
    if token:
        result["Authorization"] = "Bearer " + token
    return result


def make_envelope(
    private,
    workspace_id,
    sender_id,
    counter,
    kind="command",
    recipient_id="workspace",
):
    now = utcnow()
    unsigned = {
        "version": 1,
        "envelope_id": str(uuid.uuid4()),
        "workspace_id": workspace_id,
        "sender_device_id": sender_id,
        "recipient_device_id": recipient_id,
        "device_counter": counter,
        "kind": kind,
        "key_id": "key-1",
        "nonce": b64(b"0123456789abcdef01234567"),
        "ciphertext": b64(b"opaque encrypted bytes only"),
        "signature": b64(b"x" * 64),
        "created_at": wire_time(now),
        "expires_at": wire_time(now + timedelta(days=7)),
    }
    model = RelayEnvelopeIn(**unsigned)
    unsigned["signature"] = b64(private.sign(canonical_envelope(model)))
    return unsigned


def raw_json(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def authenticate(client, email="person@example.com"):
    first = client.post(
        "/v1/auth/email/request-code",
        json={"email": email},
        headers=headers("request-code"),
    )
    assert first.status_code == 200, first.text
    code = first.json()["test_code"]
    verified = client.post(
        "/v1/auth/email/verify",
        json={"email": email, "code": code},
        headers=headers("verify-code"),
    )
    assert verified.status_code == 200, verified.text
    return verified.json()


def pair_devices(client, access_token):
    hub_private, hub_signing, hub_encryption = new_identity()
    mobile_private, mobile_signing, mobile_encryption = new_identity()
    nonce = b64(b"pairing-nonce-123456789")
    pairing_body = {
        "device_id": "hub-1",
        "display_name": "Test Hub",
        "signing_public_key": hub_signing,
        "encryption_public_key": hub_encryption,
        "nonce": nonce,
        "hub_signature": b64(
            hub_private.sign(
                canonical_pairing(
                    "hub-1", "Test Hub", hub_signing, hub_encryption, nonce
                )
            )
        ),
    }
    created = client.post(
        "/v1/hubs/pairings",
        json=pairing_body,
        headers=headers("pairing-create"),
    )
    assert created.status_code == 201, created.text
    pairing_id = created.json()["pairing"]["pairing_id"]
    claim = client.post(
        "/v1/pairings/claim",
        json={
            "pairing_id": pairing_id,
            "nonce": nonce,
            "hub_signature": pairing_body["hub_signature"],
            "device_id": "mobile-1",
            "display_name": "Test Phone",
            "signing_public_key": mobile_signing,
            "encryption_public_key": mobile_encryption,
        },
        headers=headers("pairing-claim", access_token),
    )
    assert claim.status_code == 200, claim.text
    assert claim.json()["workspace_id"] == created.json()["workspace_id"]
    assert claim.json()["hub_device_id"] == "hub-1"
    comparison_code = claim.json()["comparison_code"]
    status_path = "/v1/hubs/pairings/" + pairing_id
    status = client.get(
        status_path,
        headers=signed_headers(
            hub_private,
            "hub-1",
            1,
            "GET",
            status_path,
            b"",
            "pairing-status",
            None,
        ),
    )
    assert status.status_code == 200, status.text
    assert status.json()["comparison_code"] == comparison_code
    assert status.json()["mobile_device"] == {
        "device_id": "mobile-1",
        "display_name": "Test Phone",
        "signing_public_key": mobile_signing,
        "encryption_public_key": mobile_encryption,
    }
    confirm_body = raw_json(
        {"comparison_code": comparison_code, "device_counter": 1}
    )
    confirm = client.post(
        "/v1/pairings/" + pairing_id + "/confirm",
        content=confirm_body,
        headers=signed_headers(
            hub_private,
            "hub-1",
            1,
            "POST",
            "/v1/pairings/" + pairing_id + "/confirm",
            confirm_body,
            "pairing-confirm",
            None,
        ),
    )
    assert confirm.status_code == 200, confirm.text
    return {
        "workspace_id": confirm.json()["workspace_id"],
        "hub_device_id": claim.json()["hub_device_id"],
        "pairing_id": pairing_id,
        "hub_private": hub_private,
        "mobile_private": mobile_private,
        "mobile_signing_public": mobile_signing,
        "mobile_encryption_public": mobile_encryption,
    }
