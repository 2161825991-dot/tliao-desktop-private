import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("expo", () => ({
  requireOptionalNativeModule: () => null,
}));
vi.mock("expo-crypto", () => ({
  randomUUID: () => "10000000-0000-4000-8000-000000000001",
}));

import type { HubEvent, MobileCommand, RelayEnvelope } from "@/protocol";
import { MemorySyncCache } from "./cache";
import {
  MobileSyncEngine,
  SnapshotUnavailableError,
  type ActiveRelayWorkspace,
} from "./engine";

const workspace: ActiveRelayWorkspace = {
  workspaceId: "workspace-1",
  hubDeviceId: "hub-1",
  mobileDeviceId: "mobile-1",
  keyId: "pairwise-v1",
};

const sentAt = "2026-08-11T00:00:00Z";
const expiresAt = "2099-08-18T00:00:00Z";

function envelope(
  relaySeq: number,
  id = `10000000-0000-4000-8000-${String(relaySeq).padStart(12, "0")}`,
): RelayEnvelope {
  return {
    version: 1,
    envelope_id: id,
    workspace_id: workspace.workspaceId,
    sender_device_id: workspace.hubDeviceId,
    recipient_device_id: workspace.mobileDeviceId,
    device_counter: relaySeq,
    kind: "event",
    key_id: workspace.keyId,
    nonce: "bm9uY2Utbm9uY2Utbm9uY2U=",
    ciphertext: "Y2lwaGVydGV4dA==",
    signature: "c2lnbmF0dXJlLXNpZ25hdHVyZS1zaWduYXR1cmUtc2lnbmF0dXJlLXNpZ25hdHVyZQ==",
    created_at: sentAt,
    expires_at: expiresAt,
    relay_seq: relaySeq,
  };
}

function routed(item: RelayEnvelope) {
  return {
    route_type: "device",
    route_key: workspace.mobileDeviceId,
    status: "queued" as const,
    envelope: item,
  };
}

function messageEvent(operationId = "event.message.00000001"): HubEvent {
  return {
    version: 1,
    operation_id: operationId,
    type: "message.upsert",
    sent_at: sentAt,
    payload: {
      message: {
        message_id: "message-1",
        task_id: "room-1",
        from: "agent-1",
        content: "secret reply",
        created_at: sentAt,
      },
    },
  };
}

function command(): MobileCommand {
  return {
    version: 1,
    operation_id: "message.send.00000001",
    type: "message.send",
    sent_at: sentAt,
    payload: {
      room_id: "room-1",
      content: "top secret plaintext",
      client_message_id: "message.send.00000001",
    },
  };
}

function api(overrides: Record<string, unknown> = {}) {
  return {
    sendEncryptedEnvelope: vi.fn(async (_path, item) => routed(item)),
    listEvents: vi.fn(async () => ({ events: [], next_seq: 0, latest_seq: 0 })),
    bootstrap: vi.fn(async () => ({
      workspace_id: workspace.workspaceId,
      latest_seq: 0,
      snapshot: null,
    })),
    ...overrides,
  };
}

function crypto(overrides: Record<string, unknown> = {}) {
  return {
    sealEnvelope: vi.fn(async () => ({
      ...envelope(1),
      sender_device_id: workspace.mobileDeviceId,
      recipient_device_id: workspace.hubDeviceId,
      kind: "command" as const,
      relay_seq: undefined,
    })),
    openEnvelope: vi.fn(async (item: RelayEnvelope) => ({
      plaintextJson: JSON.stringify(messageEvent()),
      senderDeviceId: item.sender_device_id,
      deviceCounter: item.device_counter,
    })),
    commitOpenedEnvelope: vi.fn(async () => undefined),
    ...overrides,
  };
}

describe("MobileSyncEngine", () => {
  beforeEach(() => vi.clearAllMocks());

  it("fails before networking when native encryption cannot seal", async () => {
    const relay = api();
    const core = crypto({
      sealEnvelope: vi.fn(async () => {
        throw new Error("native_crypto_required");
      }),
    });
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      new MemorySyncCache(),
      core as never,
    );
    await expect(engine.sendCommand(command())).rejects.toThrow(
      "native_crypto_required",
    );
    expect(relay.sendEncryptedEnvelope).not.toHaveBeenCalled();
  });

  it("sends only an encrypted envelope and coalesces 50 identical operations", async () => {
    const relay = api();
    const core = crypto();
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      new MemorySyncCache(),
      core as never,
    );
    await Promise.all(Array.from({ length: 50 }, () => engine.sendCommand(command())));
    expect(core.sealEnvelope).toHaveBeenCalledTimes(1);
    expect(relay.sendEncryptedEnvelope).toHaveBeenCalledTimes(1);
    const requestEnvelope = relay.sendEncryptedEnvelope.mock.calls[0]?.[1];
    expect(JSON.stringify(requestEnvelope)).not.toContain("top secret plaintext");
    expect(requestEnvelope.ciphertext).toBe("Y2lwaGVydGV4dA==");
  });

  it("advances the global cursor, ignores other recipients and deduplicates envelopes", async () => {
    const mine = envelope(2);
    const other = {
      ...envelope(1),
      recipient_device_id: "mobile-2",
    };
    const relay = api({
      listEvents: vi.fn(async () => ({
        events: [routed(other), routed(mine), routed(mine)],
        next_seq: 2,
        latest_seq: 2,
      })),
    });
    const core = crypto();
    const cache = new MemorySyncCache();
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      cache,
      core as never,
    );
    await engine.sync();
    expect(relay.listEvents).toHaveBeenCalledWith(0, "mobile-1");
    expect(cache.read().cursor).toBe(2);
    expect(cache.read().messages).toHaveLength(1);
    expect(cache.read().messages[0]?.content).toBe("secret reply");
    expect(core.openEnvelope).toHaveBeenCalledTimes(1);
    expect(core.commitOpenedEnvelope).toHaveBeenCalledTimes(1);
  });

  it("recovers an out-of-retention cursor from an encrypted snapshot", async () => {
    const snapshotEnvelope = { ...envelope(10), kind: "snapshot" as const };
    const snapshot: HubEvent & { type: "snapshot" } = {
      version: 1,
      operation_id: "snapshot.full.00000001",
      type: "snapshot",
      sent_at: sentAt,
      payload: {
        latest_local_seq: 9,
        rooms: [
          {
            room_id: "room-9",
            title: "Recovered",
            status: "open",
            agent_ids: [],
            created_at: sentAt,
            updated_at: sentAt,
          },
        ],
        agents: [],
        messages: [],
      },
    };
    let first = true;
    const relay = api({
      listEvents: vi.fn(async () => {
        if (first) {
          first = false;
          throw { code: "snapshot_required" };
        }
        return { events: [], next_seq: 10, latest_seq: 10 };
      }),
      bootstrap: vi.fn(async () => ({
        workspace_id: workspace.workspaceId,
        latest_seq: 10,
        snapshot: routed(snapshotEnvelope),
      })),
    });
    const core = crypto({
      openEnvelope: vi.fn(async (item: RelayEnvelope) => ({
        plaintextJson: JSON.stringify(snapshot),
        senderDeviceId: item.sender_device_id,
        deviceCounter: item.device_counter,
      })),
    });
    const cache = new MemorySyncCache();
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      cache,
      core as never,
    );
    await engine.sync();
    expect(cache.read().cursor).toBe(10);
    expect(cache.read().rooms[0]?.title).toBe("Recovered");
    expect(core.commitOpenedEnvelope).toHaveBeenCalledTimes(1);
  });

  it("commits replay protection only after the decrypted event is durable", async () => {
    const mine = envelope(3);
    const relay = api({
      listEvents: vi.fn(async () => ({
        events: [routed(mine)],
        next_seq: 3,
        latest_seq: 3,
      })),
    });
    const core = crypto();
    const cache = new MemorySyncCache();
    const originalApply = cache.applyEvent.bind(cache);
    let failOnce = true;
    cache.applyEvent = vi.fn(async (...args: Parameters<typeof originalApply>) => {
      if (failOnce) {
        failOnce = false;
        throw new Error("simulated durable cache failure");
      }
      return originalApply(...args);
    });
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      cache,
      core as never,
    );

    await expect(engine.sync()).rejects.toThrow("simulated durable cache failure");
    expect(core.openEnvelope).toHaveBeenCalledTimes(1);
    expect(core.commitOpenedEnvelope).not.toHaveBeenCalled();

    await engine.sync();
    expect(core.openEnvelope).toHaveBeenCalledTimes(2);
    expect(core.commitOpenedEnvelope).toHaveBeenCalledTimes(1);
    expect(cache.read().cursor).toBe(3);
  });

  it("refuses cursor recovery when no encrypted snapshot exists", async () => {
    const relay = api({
      listEvents: vi.fn(async () => {
        throw { code: "snapshot_required" };
      }),
    });
    const engine = new MobileSyncEngine(
      workspace,
      relay as never,
      new MemorySyncCache(),
      crypto() as never,
    );
    await expect(engine.sync()).rejects.toBeInstanceOf(SnapshotUnavailableError);
  });
});
