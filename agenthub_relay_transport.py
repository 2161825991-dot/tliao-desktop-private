"""Authenticated HTTP/WSS transport for the desktop t聊 Relay adapter."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import socket
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agenthub_relay import (
    RelayIdentity,
    complete_relay_ack,
    open_inbound_command,
    pending_relay_ack,
    prepare_relay_ack,
)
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

    def revoke_mobile_device(self, device_id, counter, idempotency_key):
        path = "/v1/hubs/devices/" + str(device_id)
        return self.execute(
            self.signer.request(
                "DELETE",
                path,
                counter=counter,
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


class RelaySupervisor:
    """Single-flight desktop Relay recovery and notification supervisor.

    HTTP is the durable source of truth. WSS only wakes the pull loop, so a
    dropped notification or reconnect never skips persisted envelopes.
    """

    def __init__(
        self,
        connection_factory,
        transport,
        *,
        master_secret,
        command_processor,
        poll_interval=5.0,
    ):
        self.connection_factory = connection_factory
        self.transport = transport
        self.master_secret = master_secret
        self.command_processor = command_processor
        self.poll_interval = max(1.0, min(float(poll_interval), 60.0))
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self._status_lock = threading.Lock()
        self._status = {
            "state": "stopped",
            "last_error_type": None,
            "last_success_at": None,
        }
        self._thread = None
        self._websocket_thread = None

    @property
    def status(self):
        with self._status_lock:
            return dict(self._status)

    def _set_status(self, state, error=None):
        with self._status_lock:
            self._status["state"] = state
            self._status["last_error_type"] = type(error).__name__ if error else None
            if state == "running":
                self._status["last_success_at"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
                )

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return False
        self.stop_event.clear()
        self._thread = threading.Thread(
            target=self.run_forever,
            name="tliao-relay-supervisor",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self, timeout=5):
        self.stop_event.set()
        self.wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0, timeout))

    def _current_cursor_and_counter(self):
        with self.connection_factory() as conn:
            identity = conn.execute(
                "SELECT workspace_id, device_counter FROM relay_identity WHERE id=1"
            ).fetchone()
            if identity is None or not identity["workspace_id"]:
                raise RelayTransportError(
                    "Relay workspace is not configured", code="relay_not_paired"
                )
            cursor = conn.execute(
                """
                SELECT last_applied_seq FROM relay_cursor
                WHERE workspace_id=? AND direction='inbound'
                """,
                (identity["workspace_id"],),
            ).fetchone()
            return (
                str(identity["workspace_id"]),
                int(cursor["last_applied_seq"] if cursor else 0),
                max(1, int(identity["device_counter"] or 0)),
            )

    def _has_pending_outbox(self):
        with self.connection_factory() as conn:
            return bool(
                conn.execute(
                    """
                    SELECT 1 FROM relay_outbox
                    WHERE status IN ('queued','sending','failed') LIMIT 1
                    """
                ).fetchone()
            )

    def _send_pending_ack(self):
        with self.connection_factory() as conn:
            ack = pending_relay_ack(conn)
        if not ack:
            return 0
        self.transport.acknowledge(
            ack["envelope_ids"], ack["counter"], ack["idempotency_key"]
        )
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.connection_factory() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                count = complete_relay_ack(conn, ack, timestamp)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return count

    def _prepare_and_send_ack(self):
        with self.connection_factory() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ack = prepare_relay_ack(conn)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        if not ack:
            return 0
        return self._send_pending_ack()

    def _apply_items(self, routed_items):
        applied = 0
        ordered = sorted(
            routed_items,
            key=lambda item: int((item.get("envelope") or {}).get("relay_seq") or 0),
        )
        for routed in ordered:
            envelope = routed.get("envelope") if isinstance(routed, dict) else None
            if not isinstance(envelope, dict):
                raise RelayTransportError("Relay item is invalid", code="invalid_relay_item")
            with self.connection_factory() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    command, ingestion = open_inbound_command(
                        conn, envelope, master_secret=self.master_secret
                    )
                    if command is not None:
                        self.command_processor(conn, envelope["envelope_id"], command)
                    elif ingestion.get("duplicate"):
                        existing = conn.execute(
                            """
                            SELECT status FROM relay_command_dedup
                            WHERE envelope_id=? AND status IN ('succeeded','failed')
                            """,
                            (envelope["envelope_id"],),
                        ).fetchone()
                        if existing is None:
                            raise RelayTransportError(
                                "Duplicate Relay command is incomplete",
                                code="incomplete_relay_command",
                            )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            applied += 1
        return applied

    def run_once(self):
        # A persisted ACK owns an earlier request counter than any work staged
        # after it, so it must always be replayed first.
        self._send_pending_ack()
        flushed = flush_outbox(self.connection_factory, self.transport)
        if flushed["failed"] or self._has_pending_outbox():
            raise RelayTransportError(
                "Relay outbox is waiting for retry", code="relay_outbox_pending"
            )
        _workspace_id, after_seq, request_counter = self._current_cursor_and_counter()
        response = self.transport.pull_envelopes(after_seq, request_counter)
        items = list((response or {}).get("items") or [])
        applied = self._apply_items(items)
        # Command execution may stage encrypted result/events. Deliver them in
        # counter order before allocating the ACK request counter.
        flushed_after = flush_outbox(self.connection_factory, self.transport)
        if flushed_after["failed"] or self._has_pending_outbox():
            raise RelayTransportError(
                "Relay result outbox is waiting for retry", code="relay_outbox_pending"
            )
        acknowledged = self._prepare_and_send_ack()
        self._set_status("running")
        return {
            "pulled": len(items),
            "applied": applied,
            "acknowledged": acknowledged,
            "delivered": flushed["delivered"] + flushed_after["delivered"],
        }

    def _websocket_loop(self):
        backoff = 1.0
        while not self.stop_event.is_set():
            try:
                _workspace_id, after_seq, _counter = self._current_cursor_and_counter()

                async def notify(_items, _latest_seq):
                    self.wake_event.set()

                asyncio.run(
                    run_websocket_once(
                        self.transport.base_url,
                        self.transport.signer,
                        after_seq,
                        notify,
                        stop_event=self.stop_event,
                    )
                )
                backoff = 1.0
            except Exception as exc:
                self._set_status("degraded", exc)
                if self.stop_event.wait(backoff):
                    return
                backoff = min(60.0, backoff * 2)

    def run_forever(self):
        self._set_status("starting")
        self._websocket_thread = threading.Thread(
            target=self._websocket_loop,
            name="tliao-relay-websocket",
            daemon=True,
        )
        self._websocket_thread.start()
        backoff = 1.0
        while not self.stop_event.is_set():
            try:
                self.run_once()
                backoff = 1.0
                delay = self.poll_interval
            except Exception as exc:
                self._set_status("degraded", exc)
                delay = backoff
                backoff = min(60.0, backoff * 2)
            self.wake_event.wait(delay)
            self.wake_event.clear()
        self._set_status("stopped")
