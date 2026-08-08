import copy
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from app import models
from app.db import SessionLocal
from app.schemas import APIError, RelayEnvelopeIn
from app.security import canonical_envelope

from .helpers import (
    authenticate,
    b64,
    headers,
    make_envelope,
    pair_devices,
    raw_json,
    signed_headers,
)


def test_email_code_is_single_use_and_errors_follow_shared_schema(client, caplog):
    first = client.post(
        "/v1/auth/email/request-code",
        json={"email": "person@example.com"},
        headers=headers("code-1"),
    )
    code = first.json()["test_code"]
    assert first.json()["cooldown_seconds"] == 60
    assert code not in caplog.text
    ok = client.post(
        "/v1/auth/email/verify",
        json={"email": "person@example.com", "code": code},
        headers=headers("verify-1"),
    )
    assert ok.status_code == 200
    reused = client.post(
        "/v1/auth/email/verify",
        json={"email": "person@example.com", "code": code},
        headers=headers("verify-2"),
    )
    assert reused.status_code == 401
    APIError.model_validate(reused.json())
    schema_path = Path(__file__).parents[2] / "protocol" / "api-error-v1.schema.json"
    schema = json.loads(schema_path.read_text())
    Draft202012Validator(schema).validate(reused.json())
    assert reused.headers["X-Request-ID"] == reused.json()["request_id"]


def test_refresh_token_rotates_and_reuse_revokes_family(client):
    tokens = authenticate(client)
    first = client.post(
        "/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
        headers=headers("refresh-1"),
    )
    assert first.status_code == 200
    replay = client.post(
        "/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
        headers=headers("refresh-1"),
    )
    assert replay.status_code == 200
    assert replay.json() == first.json()
    reuse = client.post(
        "/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
        headers=headers("refresh-reuse"),
    )
    assert reuse.status_code == 401
    assert reuse.json()["error"]["code"] == "refresh_token_reuse"
    replacement = client.post(
        "/v1/auth/refresh",
        json={"refresh_token": first.json()["refresh_token"]},
        headers=headers("refresh-family-revoked"),
    )
    assert replacement.status_code == 401


def test_pairing_requires_matching_code_and_activates_mobile(client):
    tokens = authenticate(client)
    pair_devices(client, tokens["access_token"])
    devices = client.get(
        "/v1/devices",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert devices.status_code == 200
    assert {x["device_id"] for x in devices.json()["devices"]} == {
        "hub-1",
        "mobile-1",
    }
    assert all(x["active"] for x in devices.json()["devices"])


def test_ciphertext_envelope_matches_wire_schema_and_is_idempotent(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    envelope = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    body = raw_json(envelope)
    path = "/v1/rooms/room-opaque/messages"
    request_headers = signed_headers(
        paired["mobile_private"],
        "mobile-1",
        1,
        "POST",
        path,
        body,
        "message-one",
        tokens["access_token"],
    )
    created = client.post(path, content=body, headers=request_headers)
    assert created.status_code == 201, created.text
    duplicate = client.post(path, content=body, headers=request_headers)
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json() == created.json()
    assert duplicate.json()["item"]["envelope"]["relay_seq"] == 1

    schema_path = Path(__file__).parents[2] / "protocol" / "relay-envelope-v1.schema.json"
    schema = json.loads(schema_path.read_text())
    Draft202012Validator(
        schema, format_checker=FormatChecker()
    ).validate(created.json()["item"]["envelope"])

    db = SessionLocal()
    try:
        rows = db.query(models.RelayEnvelope).all()
        assert len(rows) == 1
        assert rows[0].ciphertext == envelope["ciphertext"]
        assert "opaque encrypted bytes only" not in rows[0].ciphertext
    finally:
        db.close()


def test_envelope_id_conflict_and_counter_replay_are_rejected(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    first = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    path = "/v1/rooms/r/messages"
    body = raw_json(first)
    assert client.post(
        path,
        content=body,
        headers=signed_headers(
            paired["mobile_private"], "mobile-1", 1, "POST", path, body, "m1", tokens["access_token"]
        ),
    ).status_code == 201

    second = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    body2 = raw_json(second)
    replay = client.post(
        path,
        content=body2,
        headers=signed_headers(
            paired["mobile_private"], "mobile-1", 1, "POST", path, body2, "m2", tokens["access_token"]
        ),
    )
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "device_counter_replay"

    conflict = copy.deepcopy(first)
    conflict["ciphertext"] = second["ciphertext"]
    conflict["device_counter"] = 2
    conflict["signature"] = b64(b"x" * 64)
    conflict["signature"] = b64(
        paired["mobile_private"].sign(
            canonical_envelope(RelayEnvelopeIn(**conflict))
        )
    )
    body3 = raw_json(conflict)
    changed = client.post(
        path,
        content=body3,
        headers=signed_headers(
            paired["mobile_private"], "mobile-1", 2, "POST", path, body3, "m3", tokens["access_token"]
        ),
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "envelope_id_conflict"


def test_cursor_events_and_hub_ack(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    envelope = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    body = raw_json(envelope)
    path = "/v1/rooms/r/messages"
    client.post(
        path,
        content=body,
        headers=signed_headers(
            paired["mobile_private"], "mobile-1", 1, "POST", path, body, "send", tokens["access_token"]
        ),
    )
    events = client.get(
        "/v1/events?after_seq=0",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert events.json()["latest_seq"] == 1
    assert len(events.json()["events"]) == 1
    ack_body = raw_json(
        {"envelope_ids": [envelope["envelope_id"]], "device_counter": 2}
    )
    ack_path = "/v1/hubs/envelopes/ack"
    ack_headers = signed_headers(
        paired["hub_private"], "hub-1", 2, "POST", ack_path, ack_body, "ack", tokens["access_token"]
    )
    ack = client.post(
        ack_path,
        content=ack_body,
        headers=ack_headers,
    )
    assert ack.status_code == 200, ack.text
    assert ack.json()["acknowledged"] == 1
    ack_retry = client.post(ack_path, content=ack_body, headers=ack_headers)
    assert ack_retry.status_code == 200
    assert ack_retry.json() == ack.json()


def test_account_delete_removes_ciphertext_and_devices(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    envelope = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    body = raw_json(envelope)
    path = "/v1/rooms/r/messages"
    client.post(
        path,
        content=body,
        headers=signed_headers(
            paired["mobile_private"], "mobile-1", 1, "POST", path, body, "send", tokens["access_token"]
        ),
    )
    deleted = client.delete(
        "/v1/account",
        headers=headers("delete-account", tokens["access_token"]),
    )
    assert deleted.status_code == 200
    db = SessionLocal()
    try:
        assert db.query(models.User).count() == 0
        assert db.query(models.Device).count() == 0
        assert db.query(models.RelayEnvelope).count() == 0
    finally:
        db.close()


def test_websocket_uses_one_time_device_challenge_not_url_token(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    with client.websocket_connect(
        "/v1/hubs/connect?after_seq=0&access_token=must-not-be-used"
    ) as websocket:
        challenge = websocket.receive_json()
        assert challenge["type"] == "auth.challenge"
        proof = (
            "tliao-ws-v1\n" + challenge["challenge"] + "\nhub-1"
        ).encode("utf-8")
        websocket.send_json(
            {
                "device_id": "hub-1",
                "signature": b64(paired["hub_private"].sign(proof)),
            }
        )
        ready = websocket.receive_json()
        assert ready == {
            "type": "ready",
            "workspace_id": paired["workspace_id"],
        }


def test_missing_idempotency_is_rejected(client):
    response = client.post(
        "/v1/auth/email/request-code", json={"email": "person@example.com"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_idempotency_key"
