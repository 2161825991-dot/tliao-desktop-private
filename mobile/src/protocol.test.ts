import { describe, expect, it } from "vitest";
import { parsePairingQr, relayEnvelopeSchema } from "@/protocol";

const b64 = (value: string) => btoa(value);

describe("mobile protocol", () => {
  it("parses a signed, unexpired pairing deep link exactly once", () => {
    const payload = {
      version: 1,
      relay_url: "https://api.tliao.example",
      pairing_id: "pairing-1",
      hub_public_key: b64("x".repeat(32)),
      hub_signing_public_key: b64("y".repeat(32)),
      nonce: b64("nonce-0123456789"),
      expires_at: "2030-01-01T00:00:00Z",
      hub_signature: b64("s".repeat(64)),
    };
    const link = `tliao://pair?payload=${encodeURIComponent(JSON.stringify(payload))}`;
    expect(parsePairingQr(link, Date.parse("2029-01-01T00:00:00Z"))).toEqual(
      payload,
    );
  });

  it("rejects unknown plaintext fields in a relay envelope", () => {
    const parsed = relayEnvelopeSchema.safeParse({
      version: 1,
      envelope_id: "00000000-0000-4000-8000-000000000001",
      workspace_id: "workspace",
      sender_device_id: "phone",
      recipient_device_id: "workspace",
      device_counter: 1,
      kind: "command",
      key_id: "key-1",
      nonce: b64("n".repeat(24)),
      ciphertext: b64("opaque"),
      signature: b64("s".repeat(64)),
      created_at: "2029-01-01T00:00:00Z",
      expires_at: "2029-01-02T00:00:00Z",
      content: "must not reach Relay",
    });
    expect(parsed.success).toBe(false);
  });
});
