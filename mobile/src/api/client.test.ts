import { describe, expect, it, vi } from "vitest";
import { RelayApiClient, RelayApiError } from "@/api/client";
import type { SessionStore } from "@/storage/sessionStore";

const emptySession: SessionStore = {
  load: async () => null,
  save: async () => undefined,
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
});
