import copy
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app import models
from app.db import SessionLocal
from app.schemas import APIError, RelayEnvelopeIn
from app.security import canonical_envelope, canonical_pairing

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


def test_liveness_and_dependency_readiness_are_safe(client):
    live = client.get("/healthz")
    assert live.status_code == 200
    assert live.json()["ok"] is True
    assert live.json()["service"] == "tliao-relay"
    assert "database_url" not in live.text
    assert live.headers["Cache-Control"] == "no-store"
    assert live.headers["X-Content-Type-Options"] == "nosniff"

    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["ok"] is True
    assert ready.json()["service"] == "tliao-relay"
    assert "redis" not in ready.text.lower()
    assert "postgres" not in ready.text.lower()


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


def test_active_hub_can_create_another_mobile_pairing_in_same_workspace(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    hub_signing = b64(
        paired["hub_private"].public_key().public_bytes(
            encoding=Encoding.Raw,
            format=PublicFormat.Raw,
        )
    )
    hub_encryption = b64(bytes(range(32)))
    nonce = b64(b"second-pairing-nonce-123")
    signature = b64(
        paired["hub_private"].sign(
            canonical_pairing(
                "hub-1", "Test Hub", hub_signing, hub_encryption, nonce
            )
        )
    )
    created = client.post(
        "/v1/hubs/pairings",
        json={
            "device_id": "hub-1",
            "display_name": "Test Hub",
            "signing_public_key": hub_signing,
            "encryption_public_key": hub_encryption,
            "nonce": nonce,
            "hub_signature": signature,
        },
        headers=headers("pairing-create-second"),
    )
    assert created.status_code == 201, created.text
    assert created.json()["workspace_id"] == paired["workspace_id"]
    assert created.json()["pairing"]["pairing_id"] != paired["pairing_id"]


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


def test_room_archive_and_restore_are_opaque_command_routes(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    for counter, action, expected_route in (
        (1, "archive", "room_archive"),
        (2, "restore", "room_restore"),
    ):
        item = make_envelope(
            paired["mobile_private"], paired["workspace_id"], "mobile-1", counter
        )
        body = raw_json(item)
        path = f"/v1/rooms/room-1/{action}"
        response = client.post(
            path,
            content=body,
            headers=signed_headers(
                paired["mobile_private"],
                "mobile-1",
                counter,
                "POST",
                path,
                body,
                f"room-{action}",
                tokens["access_token"],
            ),
        )
        assert response.status_code == 201, response.text
        assert response.json()["item"]["route_type"] == expected_route
        assert response.json()["item"]["route_key"] == "room-1"
        assert "room-1" not in response.json()["item"]["envelope"]["ciphertext"]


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
        "/v1/events?after_seq=0&device_id=mobile-1",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert events.json()["latest_seq"] == 1
    assert events.json()["next_seq"] == 1
    assert events.json()["events"] == []
    ack_body = raw_json(
        {"envelope_ids": [envelope["envelope_id"]], "device_counter": 2}
    )
    ack_path = "/v1/hubs/envelopes/ack"
    ack_headers = signed_headers(
        paired["hub_private"], "hub-1", 2, "POST", ack_path, ack_body, "ack", None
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


def test_mobile_event_pull_requires_a_device_identity(client):
    tokens = authenticate(client)
    missing = client.get(
        "/v1/events?after_seq=0",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert missing.status_code == 422


def test_hub_can_pull_with_device_signature_without_user_bearer(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    envelope = make_envelope(
        paired["mobile_private"], paired["workspace_id"], "mobile-1", 1
    )
    body = raw_json(envelope)
    message_path = "/v1/rooms/r/messages"
    created = client.post(
        message_path,
        content=body,
        headers=signed_headers(
            paired["mobile_private"],
            "mobile-1",
            1,
            "POST",
            message_path,
            body,
            "send-no-hub-bearer",
            tokens["access_token"],
        ),
    )
    assert created.status_code == 201, created.text

    path = "/v1/hubs/envelopes"
    pulled = client.get(
        path + "?after_seq=0",
        headers=signed_headers(
            paired["hub_private"],
            "hub-1",
            2,
            "GET",
            path,
            b"",
            "hub-pull",
            None,
        ),
    )
    assert pulled.status_code == 200, pulled.text
    assert [item["envelope"]["envelope_id"] for item in pulled.json()["items"]] == [
        envelope["envelope_id"]
    ]


def test_hub_can_send_encrypted_event_without_user_bearer(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    outbound = make_envelope(
        paired["hub_private"],
        paired["workspace_id"],
        "hub-1",
        2,
        kind="event",
        recipient_id="mobile-1",
    )
    body = raw_json(outbound)
    path = "/v1/hubs/envelopes"
    created = client.post(
        path,
        content=body,
        headers=signed_headers(
            paired["hub_private"],
            "hub-1",
            2,
            "POST",
            path,
            body,
            "hub-event-1",
            None,
        ),
    )
    assert created.status_code == 201, created.text
    assert created.json()["item"]["route_type"] == "device"
    assert created.json()["item"]["route_key"] == "mobile-1"
    assert created.json()["item"]["envelope"]["ciphertext"] == outbound["ciphertext"]

    mobile_events = client.get(
        "/v1/events?after_seq=0&device_id=mobile-1",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert mobile_events.status_code == 200
    assert any(
        item["envelope"]["envelope_id"] == outbound["envelope_id"]
        for item in mobile_events.json()["events"]
    )


def test_bootstrap_returns_only_the_requested_mobiles_latest_snapshot(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    snapshot = make_envelope(
        paired["hub_private"],
        paired["workspace_id"],
        "hub-1",
        2,
        kind="snapshot",
        recipient_id="mobile-1",
    )
    body = raw_json(snapshot)
    path = "/v1/hubs/envelopes"
    created = client.post(
        path,
        content=body,
        headers=signed_headers(
            paired["hub_private"],
            "hub-1",
            2,
            "POST",
            path,
            body,
            "hub-snapshot-1",
            None,
        ),
    )
    assert created.status_code == 201, created.text
    response = client.get(
        "/v1/bootstrap?device_id=mobile-1",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["snapshot"]["envelope"]["envelope_id"] == snapshot["envelope_id"]
    assert response.json()["hub_device"]["device_id"] == "hub-1"
    assert "private" not in json.dumps(response.json()).lower()


def test_hub_can_revoke_its_mobile_with_retry_stable_device_signature(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    path = "/v1/hubs/devices/mobile-1"
    request_headers = signed_headers(
        paired["hub_private"],
        "hub-1",
        2,
        "DELETE",
        path,
        b"",
        "device.revoke.mobile-1",
        None,
    )
    revoked = client.delete(path, headers=request_headers)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"
    retried = client.delete(path, headers=request_headers)
    assert retried.status_code == 200
    assert retried.json() == revoked.json()
    db = SessionLocal()
    try:
        mobile = db.get(models.Device, "mobile-1")
        assert not mobile.active
        assert mobile.revoked_at is not None
    finally:
        db.close()
    denied = client.get(
        "/v1/events?after_seq=0&device_id=mobile-1",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "device_revoked"
    denied_bootstrap = client.get(
        "/v1/bootstrap?device_id=mobile-1",
        headers={"Authorization": "Bearer " + tokens["access_token"]},
    )
    assert denied_bootstrap.status_code == 403
    assert denied_bootstrap.json()["error"]["code"] == "device_revoked"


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


def test_mobile_websocket_skips_other_recipients_and_wakes_for_its_event(client):
    tokens = authenticate(client)
    paired = pair_devices(client, tokens["access_token"])
    mobile_command = make_envelope(
        paired["mobile_private"],
        paired["workspace_id"],
        "mobile-1",
        1,
        recipient_id="hub-1",
    )
    command_body = raw_json(mobile_command)
    command_path = "/v1/rooms/room-1/messages"
    assert client.post(
        command_path,
        content=command_body,
        headers=signed_headers(
            paired["mobile_private"],
            "mobile-1",
            1,
            "POST",
            command_path,
            command_body,
            "mobile-command-before-event",
            tokens["access_token"],
        ),
    ).status_code == 201

    hub_event = make_envelope(
        paired["hub_private"],
        paired["workspace_id"],
        "hub-1",
        2,
        kind="event",
        recipient_id="mobile-1",
    )
    event_body = raw_json(hub_event)
    event_path = "/v1/hubs/envelopes"
    assert client.post(
        event_path,
        content=event_body,
        headers=signed_headers(
            paired["hub_private"],
            "hub-1",
            2,
            "POST",
            event_path,
            event_body,
            "hub-event-after-command",
            None,
        ),
    ).status_code == 201

    with client.websocket_connect("/v1/stream?after_seq=0") as websocket:
        challenge = websocket.receive_json()
        proof = (
            "tliao-ws-v1\n" + challenge["challenge"] + "\nmobile-1"
        ).encode("utf-8")
        websocket.send_json(
            {
                "device_id": "mobile-1",
                "signature": b64(paired["mobile_private"].sign(proof)),
            }
        )
        assert websocket.receive_json()["type"] == "ready"
        wake = websocket.receive_json()
        assert wake["type"] == "events"
        assert [item["envelope"]["envelope_id"] for item in wake["items"]] == [
            hub_event["envelope_id"]
        ]


def test_missing_idempotency_is_rejected(client):
    response = client.post(
        "/v1/auth/email/request-code", json={"email": "person@example.com"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_idempotency_key"


def test_encrypted_business_payload_schemas_are_strict_and_versioned():
    protocol_dir = Path(__file__).parents[2] / "protocol"
    command_schema = json.loads(
        (protocol_dir / "mobile-command-v1.schema.json").read_text()
    )
    command_validator = Draft202012Validator(
        command_schema, format_checker=FormatChecker()
    )
    base = {
        "version": 1,
        "operation_id": "message.00000000-0000-4000-8000-000000000001",
        "sent_at": "2026-08-11T12:00:00Z",
    }
    samples = [
        {
            **base,
            "type": "room.create",
            "payload": {"title": "测试会话", "agent_ids": ["agent-1"]},
        },
        {
            **base,
            "type": "message.send",
            "payload": {
                "room_id": "room-1",
                "content": "密文解开后的消息",
                "client_message_id": "message.00000000-0000-4000-8000-000000000001",
            },
        },
        {**base, "type": "room.archive", "payload": {"room_id": "room-1"}},
        {**base, "type": "room.restore", "payload": {"room_id": "room-1"}},
        {**base, "type": "agent.pause", "payload": {"agent_id": "agent-1"}},
        {**base, "type": "agent.resume", "payload": {"agent_id": "agent-1"}},
    ]
    assert all(command_validator.is_valid(sample) for sample in samples)
    assert not command_validator.is_valid(
        {**samples[1], "payload": {**samples[1]["payload"], "admin_token": "no"}}
    )
    assert not command_validator.is_valid(
        {**base, "type": "agent.delete", "payload": {"agent_id": "agent-1"}}
    )

    event_schema = json.loads(
        (protocol_dir / "hub-event-v1.schema.json").read_text()
    )
    event_validator = Draft202012Validator(
        event_schema, format_checker=FormatChecker()
    )
    event = {
        **base,
        "type": "command.result",
        "payload": {
            "command_operation_id": base["operation_id"],
            "status": "succeeded",
            "result": {"message_id": "message-1"},
        },
    }
    assert event_validator.is_valid(event)
    assert not event_validator.is_valid({**event, "plaintext": "not allowed"})
