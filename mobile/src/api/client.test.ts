import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("expo-crypto", () => ({
  randomUUID: () => "00000000-0000-4000-8000-000000000001",
  CryptoDigestAlgorithm: { SHA256: "SHA-256" },
  CryptoEncoding: { HEX: "hex" },
  digestStringAsync: async () => "0".repeat(64),
}));
vi.mock("expo", () => ({
  requireOptionalNativeModule: () => null,
}));

import { RelayApiClient, RelayApiError } from "@/api/client";
import { setSecureCoreForTests } from "@/crypto/secureCore";
import type { SessionStore } from "@/storage/sessionStore";

afterEach(() => setSecureCoreForTests(undefined));

const emptySession: SessionStore = {
  loadRefreshToken: async () => null,
  saveRefreshToken: async () => undefined,
  clear: async () => undefined,
};

describe("RelayApiClient fail-closed boundary", () => {
  it("does not send plaintext messages before native crypto exists", async () => {
    const fetchImpl = vi.fn(async () => new Response()) as unknown as typeof fetch;
    const client = new RelayApiClient(
      "https://api.tliao.example",
      emptySession,
      fetchImpl,
    );
    await expect(
      client.sendMessage("room", "plaintext", "message-1", {
        idempotencyKey: "message-1",
      }),
    ).rejects.toMatchObject({
      code: "native_crypto_required",
    });
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("persists only the refresh token after email verification", async () => {
    const saveRefreshToken = vi.fn(async () => undefined);
    const session: SessionStore = {
      loadRefreshToken: async () => null,
      saveRefreshToken,
      clear: async () => undefined,
    };
    const fetchImpl = vi.fn(async () =>
      new Response(
        JSON.stringify({
          access_token: "access-memory-only",
          refresh_token: "refresh-persisted",
          access_expires_in: 900,
          refresh_expires_in: 2_592_000,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    ) as unknown as typeof fetch;
    const client = new RelayApiClient(
      "https://api.tliao.example",
      session,
      fetchImpl,
    );

    await client.verifyEmail("person@example.com", "123456");

    expect(saveRefreshToken).toHaveBeenCalledWith("refresh-persisted");
    expect(saveRefreshToken).not.toHaveBeenCalledWith(
      expect.stringContaining("access-memory-only"),
    );
  });

  it("rotates a persisted refresh token during cold-start hydration", async () => {
    const saveRefreshToken = vi.fn(async () => undefined);
    const session: SessionStore = {
      loadRefreshToken: async () => "refresh-old",
      saveRefreshToken,
      clear: async () => undefined,
    };
    const fetchImpl = vi.fn(async (_url, init) => {
      expect(init?.headers && new Headers(init.headers).has("Authorization")).toBe(
        false,
      );
      return new Response(
        JSON.stringify({
          access_token: "access-new",
          refresh_token: "refresh-new",
          access_expires_in: 900,
          refresh_expires_in: 2_592_000,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as unknown as typeof fetch;
    const client = new RelayApiClient(
      "https://api.tliao.example",
      session,
      fetchImpl,
    );

    await expect(client.hasSession()).resolves.toBe(true);
    expect(saveRefreshToken).toHaveBeenCalledWith("refresh-new");
  });

  it("signs the exact encrypted request body before sending it", async () => {
    const signRequest = vi.fn(async () => "device-signature");
    setSecureCoreForTests({
      ensureDeviceIdentity: vi.fn(),
      getPublicIdentity: vi.fn(),
      signRequest,
      signWebSocketChallenge: vi.fn(),
      verifyDetachedSignature: vi.fn(),
      derivePairingKey: vi.fn(),
      sealEnvelope: vi.fn(),
      openEnvelope: vi.fn(),
      commitOpenedEnvelope: vi.fn(),
      deleteWorkspaceKeys: vi.fn(),
    });
    const envelope = {
      version: 1 as const,
      envelope_id: "00000000-0000-4000-8000-000000000010",
      workspace_id: "workspace-1",
      sender_device_id: "mobile-1",
      recipient_device_id: "hub-1",
      device_counter: 7,
      kind: "command" as const,
      key_id: "pairwise-v1",
      nonce: "bm9uY2Utbm9uY2Utbm9uY2U=",
      ciphertext: "Y2lwaGVydGV4dA==",
      signature:
        "c2lnbmF0dXJlLXNpZ25hdHVyZS1zaWduYXR1cmUtc2lnbmF0dXJlLXNpZ25hdHVyZQ==",
      created_at: "2026-08-11T00:00:00Z",
      expires_at: "2026-08-18T00:00:00Z",
    };
    const fetchImpl = vi.fn(async (url, init) => {
      if (String(url).endsWith("/v1/auth/email/verify")) {
        return new Response(
          JSON.stringify({
            access_token: "access",
            refresh_token: "refresh",
            access_expires_in: 900,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      const headers = new Headers(init?.headers);
      expect(init?.body).toBe(JSON.stringify(envelope));
      expect(headers.get("X-Device-ID")).toBe("mobile-1");
      expect(headers.get("X-Device-Counter")).toBe("7");
      expect(headers.get("X-Device-Signature")).toBe("device-signature");
      return new Response(
        JSON.stringify({
          ok: true,
          created: true,
          item: {
            route_type: "message",
            route_key: "room-1",
            status: "queued",
            envelope: { ...envelope, relay_seq: 1 },
          },
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      );
    }) as unknown as typeof fetch;
    const client = new RelayApiClient(
      "https://api.tliao.example",
      emptySession,
      fetchImpl,
    );
    await client.verifyEmail("person@example.com", "123456");
    await client.sendEncryptedEnvelope("/v1/rooms/room-1/messages", envelope, {
      idempotencyKey: "message.send.1",
      requestId: "request-1",
    });
    expect(signRequest).toHaveBeenCalledWith({
      method: "POST",
      path: "/v1/rooms/room-1/messages",
      requestId: "request-1",
      idempotencyKey: "message.send.1",
      deviceCounter: 7,
      bodySha256: "0".repeat(64),
    });
  });

  it("binds event recovery to the current mobile device", async () => {
    const fetchImpl = vi.fn(async (url) => {
      if (String(url).endsWith("/v1/auth/email/verify")) {
        return new Response(
          JSON.stringify({
            access_token: "access",
            refresh_token: "refresh",
            access_expires_in: 900,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      expect(String(url)).toBe(
        "https://api.tliao.example/v1/events?after_seq=7&device_id=mobile%2F1",
      );
      return new Response(
        JSON.stringify({ events: [], next_seq: 9, latest_seq: 9 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as unknown as typeof fetch;
    const client = new RelayApiClient(
      "https://api.tliao.example",
      emptySession,
      fetchImpl,
    );
    await client.verifyEmail("person@example.com", "123456");
    await expect(client.listEvents(7, "mobile/1")).resolves.toMatchObject({
      next_seq: 9,
      latest_seq: 9,
    });
  });
});
