# t聊 Relay

FastAPI implementation of `docs/mobile/PROTOCOL_V1.md`. The Relay stores only
opaque ciphertext envelopes and routing metadata. It must never receive message
plaintext, Agent credentials, desktop admin tokens, or content keys.

## Local development

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload --port 8080
pytest
```

Development defaults use SQLite and an in-memory verification-code store. The
development email provider logs only the recipient hash and, only when
`TLIAO_DEV_EXPOSE_EMAIL_CODE=true`, returns a test code in the response. This
flag is rejected outside development.

## Production

- Set `TLIAO_ENV=production`.
- Use PostgreSQL in `TLIAO_DATABASE_URL` and Redis in `TLIAO_REDIS_URL`.
- Inject unique `TLIAO_JWT_SECRET` and `TLIAO_CODE_PEPPER` values from a secret
  manager. Startup fails if they are missing or weak.
- Run `alembic upgrade head` before starting the API.
- Terminate TLS at the load balancer and forward only trusted proxy headers.
- Run the cleanup worker periodically:
  `python -m app.cleanup`.

For a controlled internal test before SES/SMTP is connected, set
`TLIAO_OPERATOR_EMAIL_MODE=true`. The public request still never returns or
logs a code. After the phone requests one, retrieve it once from the private
server console:

```bash
docker compose --env-file .env exec -T api \
  python -m app.operator_codes owner@tliao.internal
```

Keep this mode disabled for customer production after a real mail provider is
connected.

`docker compose up --build` is a local production-shape example, not a
production deployment manifest.

## Request signing

Device-authenticated writes provide:

```text
X-Device-ID
X-Device-Counter
X-Device-Signature
Idempotency-Key
X-Request-ID
```

The Ed25519 signature is base64 over UTF-8:

```text
METHOD\nPATH\nX-Request-ID\nIdempotency-Key\nCOUNTER\nSHA256(raw-body)
```

Envelope submission additionally verifies the signature embedded in the
envelope. Its canonical bytes are compact, sorted-key JSON of every
sender-controlled envelope field except `relay_seq` and `signature`.

## First pairing and WebSocket authentication

An unpaired Hub has no user Access Token. It creates a provisional pairing by
self-signing all Hub pairing fields. A logged-in phone claims the QR proof;
only then is the provisional workspace bound to that account. The inactive Hub
signs the six-digit confirmation request before both devices become active.

WSS URLs never contain Access Tokens. Relay accepts the TLS WebSocket, sends a
random ten-second `auth.challenge`, and accepts only an active device signature
over `tliao-ws-v1\n<challenge>\n<device_id>`.

## Implementation boundary

The service currently implements local/test email delivery, encrypted push
token storage, ciphertext routing and cleanup. Tencent SES, APNs, Getui/vendor
push Workers, cloud KMS/CLS wiring and production deployment are still release
blockers; see `../docs/mobile/IMPLEMENTATION_STATUS.md`.
