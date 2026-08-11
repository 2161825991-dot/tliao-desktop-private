import base64
import hashlib
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agenthub_relay import derive_relay_identity
from agenthub_relay_transport import (
    RelayHttpTransport,
    RelayRequestSigner,
    canonical_pairing,
    canonical_request,
    validate_relay_url,
    websocket_url,
)


class RecordingHandler(BaseHTTPRequestHandler):
    record = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).record = {
            "path": self.path,
            "body": body,
            "headers": dict(self.headers),
        }
        payload = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        return


class RelayTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.identity = derive_relay_identity("transport-test-master-" + "x" * 48)
        cls.signer = RelayRequestSigner(cls.identity)

    def test_only_loopback_http_or_https_is_accepted(self):
        self.assertEqual(validate_relay_url("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")
        self.assertEqual(validate_relay_url("https://relay.example.com"), "https://relay.example.com")
        self.assertEqual(websocket_url("https://relay.example.com"), "wss://relay.example.com/v1/hubs/connect")
        self.assertEqual(websocket_url("http://localhost:8080"), "ws://localhost:8080/v1/hubs/connect")
        for invalid in (
            "http://relay.example.com",
            "https://user:password@relay.example.com",
            "https://relay.example.com/path",
            "file:///tmp/relay",
        ):
            with self.assertRaises(ValueError, msg=invalid):
                validate_relay_url(invalid)

    def test_signed_http_headers_match_server_canonical_request(self):
        body = b'{"device_counter":7,"envelope_ids":["one"]}'
        signed = self.signer.request(
            "POST",
            "/v1/hubs/envelopes/ack",
            counter=7,
            body=body,
            idempotency_key="ack-one",
            request_id="req-fixed",
        )
        expected = "\n".join(
            (
                "POST",
                "/v1/hubs/envelopes/ack",
                "req-fixed",
                "ack-one",
                "7",
                hashlib.sha256(body).hexdigest(),
            )
        ).encode("utf-8")
        self.assertEqual(
            canonical_request(
                "POST",
                "/v1/hubs/envelopes/ack",
                "req-fixed",
                "ack-one",
                7,
                body,
            ),
            expected,
        )
        Ed25519PublicKey.from_public_bytes(self.identity.signing_public_key).verify(
            base64.b64decode(signed.headers["X-Device-Signature"]), expected
        )

    def test_pairing_request_contains_only_public_identity_and_valid_signature(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        try:
            client = RelayHttpTransport(
                f"http://127.0.0.1:{server.server_port}", self.signer
            )
            result = client.create_pairing(
                "Test Hub", "cGFpcmluZy1ub25jZS0xMjM0NTY=", "pairing-fixed"
            )
            self.assertTrue(result["ok"])
            thread.join(timeout=3)
            record = RecordingHandler.record
            self.assertIsNotNone(record)
            payload = json.loads(record["body"])
            self.assertNotIn("private", json.dumps(payload).lower())
            self.assertNotIn("key_id", payload)
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(payload["signing_public_key"])
            )
            public_key.verify(
                base64.b64decode(payload["hub_signature"]),
                canonical_pairing(
                    self.identity,
                    payload["display_name"],
                    payload["nonce"],
                ),
            )
        finally:
            server.server_close()

    def test_websocket_challenge_is_bound_to_device_id(self):
        challenge = "one-time-challenge"
        signature = base64.b64decode(self.signer.websocket_challenge(challenge))
        public = Ed25519PublicKey.from_public_bytes(self.identity.signing_public_key)
        public.verify(
            signature,
            ("tliao-ws-v1\n" + challenge + "\n" + self.identity.device_id).encode(),
        )
        with self.assertRaises(Exception):
            public.verify(
                signature,
                ("tliao-ws-v1\n" + challenge + "\nwrong-device").encode(),
            )


if __name__ == "__main__":
    unittest.main()
