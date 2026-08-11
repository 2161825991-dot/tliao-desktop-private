import { describe, expect, it, vi } from "vitest";

vi.mock("expo-crypto", () => ({
  randomUUID: () => "00000000-0000-4000-8000-000000000001",
}));

import { RelayApiClient, RelayApiError } from "@/api/client";
import type { SessionStore } from "@/storage/sessionStore";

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
});
