import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./runtime", () => ({
  beginAdminSession: vi.fn(async () => ({
    session_token: "test-session",
    csrf_token: "test-csrf",
    session_expires_in: 300,
  })),
}));

import {
  adminApi,
  confirmMobileRelayPairing,
  createMobileRelayPairing,
  revokeMobileRelayDevice,
  sendMessage,
} from "./api";

describe("admin API mutation protection", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("sends one stable idempotency key as both header and message id", async () => {
    await sendMessage(7, "hello", "message.fixed-1234");
    const fetchMock = vi.mocked(fetch);
    const [url, init] = fetchMock.mock.calls[0];
    const headers = new Headers(init?.headers);
    const body = JSON.parse(String(init?.body));

    expect(String(url)).toContain("/admin/v1/chat/7/send");
    expect(headers.get("Idempotency-Key")).toBe("message.fixed-1234");
    expect(headers.get("X-Request-ID")).toMatch(/^request\./);
    expect(body.client_message_id).toBe("message.fixed-1234");
  });

  it("uses fixed admin routes and caller idempotency for mobile pairing lifecycle", async () => {
    await createMobileRelayPairing("Test Hub", "pairing.create.fixed-1");
    await confirmMobileRelayPairing(
      "12345678-1234-4234-8234-123456789abc",
      "123456",
      "pairing.confirm.fixed-1",
    );
    await revokeMobileRelayDevice("mobile-1", "device.revoke.fixed-1");
    const calls = vi.mocked(fetch).mock.calls;
    expect(calls.map(([url]) => String(url))).toEqual([
      expect.stringContaining("/admin/v1/mobile-relay/pairings"),
      expect.stringContaining(
        "/admin/v1/mobile-relay/pairings/12345678-1234-4234-8234-123456789abc/confirm",
      ),
      expect.stringContaining("/admin/v1/mobile-relay/devices/mobile-1"),
    ]);
    expect(
      calls.map(([, init]) => new Headers(init?.headers).get("Idempotency-Key")),
    ).toEqual([
      "pairing.create.fixed-1",
      "pairing.confirm.fixed-1",
      "device.revoke.fixed-1",
    ]);
  });

  it("reuses request and idempotency identifiers across one 401 retry", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: false }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await adminApi("/tasks", {
      method: "POST",
      body: "{}",
      idempotencyKey: "task.fixed-1234",
      requestId: "request.fixed-1234",
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const [, init] of fetchMock.mock.calls) {
      const headers = new Headers(init.headers);
      expect(headers.get("Idempotency-Key")).toBe("task.fixed-1234");
      expect(headers.get("X-Request-ID")).toBe("request.fixed-1234");
    }
  });

  it("aborts a stalled request with a clear timeout error", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(
      (_url: string | URL | Request, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("aborted", "AbortError")),
            { once: true },
          );
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const request = adminApi("/tasks", { timeoutMs: 25 });
    const assertion = expect(request).rejects.toThrow("Hub 请求超时，请重试");
    await vi.advanceTimersByTimeAsync(25);
    await assertion;
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    [429, "操作过于频繁，请稍后再试"],
    [500, "本地服务暂时无法处理请求，请稍后重试"],
  ])("turns HTTP %i into a user-facing message", async (status, message) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: false, error: "internal detail" }), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    await expect(adminApi("/tasks")).rejects.toThrow(message);
  });
});
