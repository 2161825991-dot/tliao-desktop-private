# t聊 Mobile Relay Deployment

This document describes the production target. Local development may use the
test backends documented in `relay/`, but a release build must not.

## Production topology

```text
Internet
  -> Tencent Cloud CLB (TLS, request limits)
  -> Relay node A / Relay node B (Docker, 2C4G each)
  -> TencentDB PostgreSQL (HA + PITR)
  -> TencentDB Redis (HA)
  -> background worker
  -> Tencent SES / APNs / Android push provider
```

The Relay nodes are stateless except for active WebSocket connections.
PostgreSQL is authoritative. Redis stores expiring verification codes,
rate-limit counters, presence, and cross-node connection hints.

## Required production settings

```text
TLIAO_ENV=production
TLIAO_PUBLIC_URL=https://api.<domain>
TLIAO_DATABASE_URL=postgresql+asyncpg://...
TLIAO_REDIS_URL=rediss://...
TLIAO_TOKEN_SIGNING_KEY=<from secret manager>
TLIAO_EMAIL_PROVIDER=tencent_ses
TLIAO_PUSH_IOS_PROVIDER=apns
TLIAO_PUSH_ANDROID_PROVIDER=getui
TLIAO_ENVELOPE_RETENTION_SECONDS=604800
```

Secrets are injected from a managed secret store at process start. They are not
stored in images, Compose files, source control, environment examples, command
arguments, crash reports, or diagnostic archives.

## Network rules

- CLB accepts only TCP 443.
- Relay nodes accept application traffic only from CLB security groups.
- PostgreSQL and Redis accept traffic only from Relay and worker groups.
- Administrative SSH is disabled by default; emergency access uses a bastion,
  named operators, MFA, and short-lived credentials.
- Outbound access is limited to email, push, time synchronization, package
  mirrors used during image build, and monitoring endpoints.

## Deployment order

1. Provision network, security groups, PostgreSQL, Redis, secret manager, log
   collection, backup policy, and CLB.
2. Apply database migration with a dedicated migration job.
3. Start one Relay node with readiness disabled from CLB.
4. Run schema, health, auth, WebSocket, redaction, and ciphertext-only smoke
   tests.
5. Add the node to CLB, repeat for the second node, then start workers.
6. Validate email and push using non-production test accounts.
7. Enable alarms and save the build manifest, image digest, migration version,
   and rollback command.

## Rollback

- Application rollback never runs a reverse migration automatically.
- Each version declares the minimum and maximum schema versions it supports.
- Remove new nodes from CLB, restore the previous image, and confirm readiness.
- Database restore is used only when an irreversible migration was committed;
  it requires a maintenance window and verified point-in-time backup.

## Alerts

Page immediately on:

- no healthy Relay node;
- PostgreSQL unavailable or replication/backup failure;
- envelope insert or ACK error rate above 1%;
- refresh-token reuse detection;
- revoked-device command acceptance;
- plaintext/redaction scanner violation.

Warn on:

- WSS reconnect rate above baseline;
- email or push provider failure above 5%;
- undelivered envelopes older than one hour;
- disk, connection pool, queue, or Redis memory above 80%.
