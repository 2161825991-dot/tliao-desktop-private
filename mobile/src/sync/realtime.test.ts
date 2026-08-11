import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { signWebSocketChallenge } = vi.hoisted(() => ({
  signWebSocketChallenge: vi.fn(async () => "signed-challenge"),
}));
vi.mock("@/crypto/secureCore", () => ({
  secureCore: { signWebSocketChallenge },
}));

import {
  MobileRealtimeClient,
  realtimeInternalsForTests,
  type RealtimeState,
} from "./realtime";

class FakeSocket {
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  sent: string[] = [];
  closed: number[] = [];

  send(data: string) {
    this.sent.push(data);
  }

  close(code = 1000) {
    this.closed.push(code);
  }

  message(value: unknown) {
    this.onmessage?.({ data: JSON.stringify(value) });
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  signWebSocketChallenge.mockClear();
});

afterEach(() => vi.useRealTimers());

describe("mobile realtime wake channel", () => {
  it("uses WSS and keeps credentials out of the URL", () => {
    const url = realtimeInternalsForTests.websocketUrl(
      "https://relay.example.com/base/",
      12,
    );
    expect(url).toBe("wss://relay.example.com/base/v1/stream?after_seq=12");
    expect(url).not.toContain("token");
  });

  it("signs the one-time challenge then uses events only as an HTTP sync wake", async () => {
    const socket = new FakeSocket();
    const states: RealtimeState[] = [];
    const wake = vi.fn();
    const client = new MobileRealtimeClient(
      {
        relayBaseUrl: "https://relay.example.com",
        workspaceId: "workspace-1",
        deviceId: "mobile-1",
        getCursor: async () => 7,
        onWake: wake,
        onState: (state) => states.push(state),
      },
      () => socket,
    );

    client.start();
    await vi.runAllTicks();
    socket.onopen?.();
    socket.message({
      type: "auth.challenge",
      challenge: "a".repeat(32),
      expires_in: 10,
    });
    await vi.runAllTicks();
    expect(signWebSocketChallenge).toHaveBeenCalledWith(
      "a".repeat(32),
      "mobile-1",
    );
    expect(JSON.parse(socket.sent[0] || "{}")).toEqual({
      device_id: "mobile-1",
      signature: "signed-challenge",
    });

    socket.message({ type: "ready", workspace_id: "workspace-1" });
    socket.message({ type: "events", items: [{ ciphertext: "ignored" }], latest_seq: 8 });
    await vi.runAllTicks();

    expect(states).toContain("connected");
    expect(wake).toHaveBeenCalledTimes(1);
    client.stop();
  });

  it("rejects a ready message for another workspace", async () => {
    const socket = new FakeSocket();
    const client = new MobileRealtimeClient(
      {
        relayBaseUrl: "https://relay.example.com",
        workspaceId: "workspace-1",
        deviceId: "mobile-1",
        getCursor: async () => 0,
        onWake: vi.fn(),
        onState: vi.fn(),
      },
      () => socket,
    );
    client.start();
    await vi.runAllTicks();
    socket.message({ type: "ready", workspace_id: "workspace-2" });
    await vi.runAllTicks();
    expect(socket.closed).toContain(4400);
    client.stop();
  });
});
