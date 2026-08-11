"""Authenticated HTTP/WSS transport for the desktop t聊 Relay adapter."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import socket
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agenthub_relay import RelayIdentity
from tliao_relay_crypto import canonical_json


class RelayTransportError(RuntimeError):
    def __init__(self, message, *, status=0, code="relay_transport_error"):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class SignedRelayRequest:
    method: str
    path: str
    body: bytes
    headers: dict[str, str]
    query: str = ""


def validate_relay_url(value):
    parsed = urlparse(str(value).strip())
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Relay URL must not contain credentials, query or fragment")
    if not parsed.hostname or parsed.path not in {"", "/"}:
        raise ValueError("Relay URL must be an origin without a path")
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValueError("Relay URL must use HTTPS except on loopback development hosts")
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", "")).rstrip("/")


def websocket_url(base_url, path="/v1/hubs/connect"):
    parsed = urlparse(validate_relay_url(base_url))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunparse((scheme, parsed.netloc, path, "", "", ""))


def canonical_request(method, path, request_id, idempotency_key, counter, body):
    return "\n".join(
        (
            method.upper(),
            path,
            request_id,
            idempotency_key,
            str(counter),
            hashlib.sha256(body).hexdigest(),
        )
    ).encode("utf-8")


def canonical_pairing(identity, display_name, nonce):
    return canonical_json(
        {
            "device_id": identity.device_id,
            "display_name": display_name,
            "encryption_public_key": base64.b64encode(
                identity.encryption_public_key
            ).decode("ascii"),
            "nonce": nonce,
            "signing_public_key": base64.b64encode(
                identity.signing_public_key
            ).decode("ascii"),
        }
    )


class RelayRequestSigner:
    def __init__(self, identity: RelayIdentity):
        self.identity = identity
        self._signing_key = Ed25519PrivateKey.from_private_bytes(
            identity.signing_private_key
        )

    def sign_bytes(self, value):
        return base64.b64encode(self._signing_key.sign(value)).decode("ascii")

    def request(
        self,
        method,
        path,
        *,
        counter,
        body=b"",
        idempotency_key="",
        request_id=None,
        query="",
    ):
        request_id = request_id or "req-" + str(uuid.uuid4())
        headers = {
            "Accept": "application/json",
            "X-Request-ID": request_id,
            "X-Device-ID": self.identity.device_id,
            "X-Device-Counter": str(counter),
            "X-Device-Signature": self.sign_bytes(
                canonical_request(
                    method, path, request_id, idempotency_key, counter, body
                )
            ),
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if body:
            headers["Content-Type"] = "application/json"
        return SignedRelayRequest(
            method=method.upper(),
            path=path,
            body=body,
            headers=headers,
            query=query,
        )

    def websocket_challenge(self, challenge):
        proof = (
            "tliao-ws-v1\n" + challenge + "\n" + self.identity.device_id
        ).encode("utf-8")
        return self.sign_bytes(proof)


class RelayHttpTransport:
    def __init__(self, base_url, signer: RelayRequestSigner, timeout=10):
        self.base_url = validate_relay_url(base_url)
        self.signer = signer
        self.timeout = max(1, min(int(timeout), 60))

    def execute(self, signed: SignedRelayRequest):
        target = self.base_url + signed.path
        if signed.query:
            target += "?" + signed.query
        request = Request(
            target,
            data=signed.body if signed.method not in {"GET", "HEAD"} else None,
            headers=signed.headers,
            method=signed.method,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise RelayTransportError("Relay response is too large")
                return json.loads(raw.decode("utf-8")) if raw else None
        except HTTPError as exc:
            raw = exc.read(64 * 1024)
            try:
                error = json.loads(raw.decode("utf-8"))["error"]
                code = str(error.get("code") or "relay_http_error")
                message = str(error.get("message") or "Relay rejected the request")
            except Exception:
                code = "relay_http_error"
                message = f"Relay returned HTTP {exc.code}"
            raise RelayTransportError(message, status=exc.code, code=code) from exc
        except (URLError, TimeoutError, socket.timeout) as exc:
            raise RelayTransportError("Relay is unreachable", code="relay_unreachable") from exc

    def create_pairing(self, display_name, nonce, idempotency_key):
        identity = self.signer.identity
        body_record = {
            **identity.public_record(),
            "display_name": display_name,
            "nonce": nonce,
            "hub_signature": self.signer.sign_bytes(
                canonical_pairing(identity, display_name, nonce)
            ),
        }
        body_record.pop("key_id", None)
        body = canonical_json(body_record)
        signed = SignedRelayRequest(
            method="POST",
            path="/v1/hubs/pairings",
            body=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Idempotency-Key": idempotency_key,
                "X-Request-ID": "req-" + str(uuid.uuid4()),
            },
        )
        return self.execute(signed)

    def pairing_status(self, pairing_id, counter):
        path = "/v1/hubs/pairings/" + str(pairing_id)
        return self.execute(self.signer.request("GET", path, counter=counter))

    def confirm_pairing(self, pairing_id, comparison_code, counter, idempotency_key):
        path = "/v1/pairings/" + str(pairing_id) + "/confirm"
        body = canonical_json(
            {"comparison_code": comparison_code, "device_counter": counter}
        )
        return self.execute(
            self.signer.request(
                "POST",
                path,
                counter=counter,
                body=body,
                idempotency_key=idempotency_key,
            )
        )

    def pull_envelopes(self, after_seq, counter):
        query = urlencode({"after_seq": max(0, int(after_seq))})
        return self.execute(
            self.signer.request(
                "GET",
                "/v1/hubs/envelopes",
                counter=counter,
                query=query,
            )
        )

    def send_envelope(self, envelope, counter):
        body = canonical_json(envelope)
        return self.execute(
            self.signer.request(
                "POST",
                "/v1/hubs/envelopes",
                counter=counter,
                body=body,
                idempotency_key=str(envelope["envelope_id"]),
            )
        )

    def acknowledge(self, envelope_ids, counter, idempotency_key):
        body = canonical_json(
            {
                "device_counter": counter,
                "envelope_ids": [str(value) for value in envelope_ids],
            }
        )
        return self.execute(
            self.signer.request(
                "POST",
                "/v1/hubs/envelopes/ack",
                counter=counter,
                body=body,
                idempotency_key=idempotency_key,
            )
        )


async def run_websocket_once(
    base_url,
    signer: RelayRequestSigner,
    after_seq,
    on_events: Callable[[list[dict[str, Any]], int], Awaitable[None]],
    *,
    stop_event: asyncio.Event | None = None,
):
    """Run one authenticated WSS session; HTTP remains the recovery source."""

    from websockets.asyncio.client import connect

    url = websocket_url(base_url) + "?" + urlencode(
        {"after_seq": max(0, int(after_seq))}
    )
    async with connect(
        url,
        open_timeout=10,
        close_timeout=5,
        ping_interval=20,
        ping_timeout=20,
        max_size=4 * 1024 * 1024,
        compression=None,
    ) as websocket:
        challenge = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        if challenge.get("type") != "auth.challenge" or not challenge.get("challenge"):
            raise RelayTransportError("Relay WebSocket challenge is invalid")
        await websocket.send(
            json.dumps(
                {
                    "device_id": signer.identity.device_id,
                    "signature": signer.websocket_challenge(challenge["challenge"]),
                },
                separators=(",", ":"),
            )
        )
        ready = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        if ready.get("type") != "ready":
            raise RelayTransportError("Relay WebSocket authentication failed")
        while stop_event is None or not stop_event.is_set():
            try:
                message = json.loads(await asyncio.wait_for(websocket.recv(), timeout=30))
            except asyncio.TimeoutError:
                await websocket.send('{"type":"ping"}')
                continue
            if message.get("type") == "events":
                await on_events(
                    list(message.get("items") or []), int(message.get("latest_seq") or 0)
                )


def recover_interrupted_outbox(conn, now):
    """Return crash-interrupted sends to the queue without changing counters."""

    return conn.execute(
        """
        UPDATE relay_outbox
        SET status='queued', next_attempt_at=?, updated_at=?
        WHERE status='sending'
        """,
        (now, now),
    ).rowcount


def flush_outbox(connection_factory, transport: RelayHttpTransport, *, now=None, limit=100):
    """Deliver encrypted Hub envelopes in strict device-counter order.

    Delivery stops at the first failure so a later counter can never overtake an
    earlier envelope. Network I/O occurs outside SQLite transactions.
    """

    timestamp = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    delivered = 0
    failed = 0
    expired = 0
    for _ in range(max(1, min(int(limit), 500))):
        with connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE relay_outbox
                SET status='expired', updated_at=?
                WHERE status IN ('queued','failed') AND expires_at<=?
                """,
                (timestamp, timestamp),
            )
            row = conn.execute(
                """
                SELECT * FROM relay_outbox
                WHERE status IN ('queued','failed')
                  AND (next_attempt_at IS NULL OR next_attempt_at<=?)
                ORDER BY device_counter ASC, inserted_at ASC
                LIMIT 1
                """,
                (timestamp,),
            ).fetchone()
            if row is None:
                conn.commit()
                break
            conn.execute(
                """
                UPDATE relay_outbox
                SET status='sending', attempts=attempts+1, updated_at=?
                WHERE envelope_id=?
                """,
                (timestamp, row["envelope_id"]),
            )
            conn.commit()
            envelope = {
                field: row[field]
                for field in (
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
            }
            attempts = int(row["attempts"] or 0) + 1
        try:
            response = transport.send_envelope(envelope, envelope["device_counter"])
            relay_seq = int(response["item"]["envelope"]["relay_seq"])
        except Exception as exc:
            delay = min(300, 2 ** min(attempts, 8))
            retry_at = time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + delay)
            )
            with connection_factory() as conn:
                conn.execute(
                    """
                    UPDATE relay_outbox
                    SET status='failed', next_attempt_at=?, last_error=?, updated_at=?
                    WHERE envelope_id=? AND status='sending'
                    """,
                    (
                        retry_at,
                        type(exc).__name__[:120],
                        timestamp,
                        envelope["envelope_id"],
                    ),
                )
                conn.commit()
            failed += 1
            break
        with connection_factory() as conn:
            conn.execute(
                """
                UPDATE relay_outbox
                SET status='delivered', relay_seq=?, acknowledged_at=?,
                    next_attempt_at=NULL, last_error=NULL, updated_at=?
                WHERE envelope_id=? AND status='sending'
                """,
                (relay_seq, timestamp, timestamp, envelope["envelope_id"]),
            )
            conn.commit()
        delivered += 1
    with connection_factory() as conn:
        expired = conn.execute(
            "SELECT COUNT(*) FROM relay_outbox WHERE status='expired'"
        ).fetchone()[0]
    return {"delivered": delivered, "failed": failed, "expired": expired}
