import { describe, expect, it } from "vitest";
import { canonicalJson, envelopeAad } from "./canonical";

const envelope = {
  version: 1,
  envelope_id: "12345678-1234-4234-8234-123456789abc",
  workspace_id: "workspace-vector-1",
  sender_device_id: "mobile-vector-1",
  recipient_device_id: "hub-vector-1",
  device_counter: 1,
  kind: "command",
  key_id: "pairwise-v1",
  created_at: "2026-08-11T00:00:00Z",
  expires_at: "2026-08-18T00:00:00Z",
  nonce: "not-part-of-aad",
  ciphertext: "not-part-of-aad",
};

describe("Relay Crypto v1 canonical JSON", () => {
  it("sorts nested object keys but preserves arrays and Unicode", () => {
    expect(
      canonicalJson({ z: [3, { y: "聊", x: true }], a: 1 }),
    ).toBe('{"a":1,"z":[3,{"x":true,"y":"聊"}]}');
  });

  it("matches the shared AAD test vector", () => {
    expect(envelopeAad(envelope)).toBe(
      '{"created_at":"2026-08-11T00:00:00Z","device_counter":1,"envelope_id":"12345678-1234-4234-8234-123456789abc","expires_at":"2026-08-18T00:00:00Z","key_id":"pairwise-v1","kind":"command","recipient_device_id":"hub-vector-1","sender_device_id":"mobile-vector-1","version":1,"workspace_id":"workspace-vector-1"}',
    );
  });

  it("rejects non-finite numbers and missing AAD fields", () => {
    expect(() => canonicalJson({ bad: Number.NaN })).toThrow();
    expect(() => envelopeAad({ version: 1 })).toThrow(/缺少字段/);
  });
});
