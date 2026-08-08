# Shared protocol artifacts

These JSON Schemas are the source of truth for wire-level validation shared by
the mobile client, cloud Relay, and desktop Hub adapter.

- `relay-envelope-v1.schema.json` validates sender-controlled envelope fields.
- `api-error-v1.schema.json` fixes the public error shape.

The Relay may add `relay_seq` to a stored or delivered envelope. Clients must
reject unknown protocol versions and unknown envelope fields instead of
silently interpreting them.
