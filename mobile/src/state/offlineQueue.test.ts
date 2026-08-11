import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("expo", () => ({ requireOptionalNativeModule: () => null }));
const ids = vi.hoisted(() => ({ next: 0 }));
vi.mock("expo-crypto", () => ({
  randomUUID: () => `queue-test-${++ids.next}`,
}));

import { setEncryptedCacheForTests } from "@/storage/encryptedCache";
import { useOfflineQueue } from "./offlineQueue";

const syncStore = new Map<
  string,
  { found: boolean; cursor: number; payloadJson?: string }
>();
const queueStore = new Map<string, string>();
let rejectQueueSave = false;

function nativeCache() {
  return {
    load: vi.fn(async (workspaceId: string) =>
      syncStore.get(workspaceId) || { found: false, cursor: 0 },
    ),
    save: vi.fn(
      async (workspaceId: string, cursor: number, payloadJson: string) => {
        syncStore.set(workspaceId, { found: true, cursor, payloadJson });
      },
    ),
    clear: vi.fn(async (workspaceId: string) => {
      syncStore.delete(workspaceId);
      queueStore.delete(workspaceId);
    }),
    loadQueue: vi.fn(
      async (workspaceId: string) => queueStore.get(workspaceId) || "[]",
    ),
    saveQueue: vi.fn(async (workspaceId: string, payloadJson: string) => {
      if (rejectQueueSave) throw new Error("encrypted disk unavailable");
      queueStore.set(workspaceId, payloadJson);
    }),
  };
}

beforeEach(() => {
  syncStore.clear();
  queueStore.clear();
  rejectQueueSave = false;
  ids.next = 0;
  useOfflineQueue.getState().deactivate();
  setEncryptedCacheForTests(nativeCache());
});

afterEach(() => {
  useOfflineQueue.getState().deactivate();
  setEncryptedCacheForTests(undefined);
});

describe("encrypted offline queue", () => {
  it("restores a queued message after process restart", async () => {
    await useOfflineQueue.getState().activate("workspace-1");
    const queued = await useOfflineQueue.getState().enqueue("room-1", "离线消息");

    useOfflineQueue.getState().deactivate();
    await useOfflineQueue.getState().activate("workspace-1");

    expect(useOfflineQueue.getState().items).toEqual([queued]);
  });

  it("rolls back the visible queue when encrypted persistence fails", async () => {
    await useOfflineQueue.getState().activate("workspace-1");
    rejectQueueSave = true;

    await expect(
      useOfflineQueue.getState().enqueue("room-1", "不能假成功"),
    ).rejects.toThrow("encrypted disk unavailable");
    expect(useOfflineQueue.getState().items).toEqual([]);
  });

  it("returns an interrupted sending item to queued on restart", async () => {
    await useOfflineQueue.getState().activate("workspace-1");
    const item = await useOfflineQueue.getState().enqueue("room-1", "继续发送");
    await useOfflineQueue.getState().transition(item.id, "sending");

    useOfflineQueue.getState().deactivate();
    await useOfflineQueue.getState().activate("workspace-1");

    expect(useOfflineQueue.getState().items[0]).toMatchObject({
      id: item.id,
      status: "queued",
      attempts: 1,
    });
    expect(JSON.parse(queueStore.get("workspace-1") || "[]")[0].status).toBe(
      "queued",
    );
  });

  it("keeps a Relay-accepted message awaiting the Hub after restart", async () => {
    await useOfflineQueue.getState().activate("workspace-1");
    const item = await useOfflineQueue.getState().enqueue("room-1", "电脑离线");
    await useOfflineQueue.getState().transition(item.id, "awaiting");

    useOfflineQueue.getState().deactivate();
    await useOfflineQueue.getState().activate("workspace-1");

    expect(useOfflineQueue.getState().items[0]?.status).toBe("awaiting");
  });

  it("retries a failed operation with a new idempotency identity", async () => {
    await useOfflineQueue.getState().activate("workspace-1");
    const item = await useOfflineQueue.getState().enqueue("room-1", "重新执行");
    await useOfflineQueue.getState().transition(item.id, "failed", "电脑拒绝");

    const replacement = await useOfflineQueue.getState().retry(item.id);

    expect(replacement).not.toBeNull();
    expect(replacement?.id).not.toBe(item.id);
    expect(replacement?.content).toBe(item.content);
    expect(useOfflineQueue.getState().items).toEqual([replacement]);
  });
});
