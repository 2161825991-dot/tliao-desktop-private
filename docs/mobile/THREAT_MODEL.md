# t聊 Mobile v1 Threat Model

## Assets

- account and refresh sessions;
- device identity and content-encryption keys;
- encrypted message and command envelopes;
- Hub and Agent availability;
- pairing and device-revocation authority.

The cloud Relay is not trusted with message plaintext, desktop administrator
credentials, Agent credentials, or content keys.

## Trust boundaries

```text
Mobile secure store
  | signed + encrypted envelope over TLS
Public Relay
  | signed + encrypted envelope over outbound TLS
Desktop Hub secure store and SQLite
```

Email delivery, push providers, cloud operators, load balancers, logs, and
database backups are outside the plaintext trust boundary.

## Required controls

| Threat | Control |
| --- | --- |
| Stolen QR | Five-minute single use, authenticated account claim, matching code, desktop confirmation |
| Relay database leak | XChaCha20-Poly1305 ciphertext only; no content keys |
| Envelope replay | Unique envelope ID, monotonic device counter, signature, durable dedup |
| Token theft | Short access token, rotating refresh token, secure-store persistence, device revocation |
| Token leakage through URL/proxy logs | WSS uses a per-connection signed challenge; no bearer token in query strings |
| Hub impersonation | Ed25519 identity established during pairing and signed challenge |
| Mobile impersonation | Device key signature and revoked-device deny list |
| Duplicate command | Idempotency key plus Hub `relay_command_dedup` transaction |
| Traffic analysis | Minimize metadata; generic push text; seven-day retention |
| Debug/source leak | Release-only build, no bundled source maps, no secrets, Hermes/R8, stripped symbols |
| Operator data leak | Structured redaction tests; never log payload, token, email, QR, or key |

## Explicit non-goals

- Hiding the existence, timing, size, sender device, or target workspace of
  Relay traffic from the Relay operator.
- Guaranteeing that a compromised unlocked endpoint cannot read messages.
- Claiming that a native mobile binary is impossible to reverse engineer.
- Reusing the legacy custom cipher-book implementation.

## Release blockers

- Any plaintext message or command content in Relay storage or logs.
- Any private key, refresh token, APNs key, email credential, or desktop admin
  token in the app bundle.
- Replayed or revoked-device commands being accepted.
- Pairing without explicit desktop confirmation.
- Unbounded offline retention.
