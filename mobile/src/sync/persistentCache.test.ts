import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("expo", () => ({ requireOptionalNativeModule: () => null }));

import {
  EncryptedCacheUnavailableError,
  encryptedCache,
  setEncryptedCacheForTests,
} from "@/storage/encryptedCache";
import { PersistentSyncCache } from "./persistentCache";

const store = new Map<
  string,
  { found: boolean; cursor: number; payloadJson?: string }
>();
const queueStore = new Map<string, string>();
let rejectSave = false;

beforeEach(() => {
  store.clear();
  queueStore.clear();
  rejectSave = false;
  setEncryptedCacheForTests({
    load: vi.fn(async (workspaceId) =>
      store.get(workspaceId) || { found: false, cursor: 0 },
    ),
    save: vi.fn(async (workspaceId, cursor, payloadJson) => {
      if (rejectSave) throw new Error("disk unavailable");
      store.set(workspaceId, { found: true, cursor, payloadJson });
    }),
    clear: vi.fn(async (workspaceId) => {
      store.delete(workspaceId);
      queueStore.delete(workspaceId);
    }),
    loadQueue: vi.fn(async (workspaceId) => queueStore.get(workspaceId) || "[]"),
    saveQueue: vi.fn(async (workspaceId, payloadJson) => {
      queueStore.set(workspaceId, payloadJson);
    }),
  });
});

afterEach(() => setEncryptedCacheForTests(undefined));

describe("SQLCipher-backed sync cache bridge", () => {
  it("fails closed when the native encrypted cache is absent", async () => {
    setEncryptedCacheForTests(null);
    expect(encryptedCache.isAvailable()).toBe(false);
    await expect(encryptedCache.load("workspace-1")).rejects.toBeInstanceOf(
      EncryptedCacheUnavailableError,
    );
  });

  it("restores rooms, messages, agents and cursor after process restart", async () => {
    const cache = await PersistentSyncCache.open("workspace-1");
    await cache.replaceFromSnapshot(5, "envelope-snapshot", {
      version: 1,
      operation_id: "snapshot-1",
      type: "snapshot",
      sent_at: "2026-08-11T00:00:00Z",
      payload: {
        latest_local_seq: 5,
        rooms: [
          {
            room_id: "room-1",
            title: "手机会话",
            status: "open",
            agent_ids: ["agent-1"],
            archived_at: null,
            created_at: "2026-08-11T00:00:00Z",
            updated_at: "2026-08-11T00:00:00Z",
          },
        ],
        agents: [
          {
            agent_id: "agent-1",
            name: "Agent 1",
            status: "online",
            enabled: true,
          },
        ],
        messages: [
          {
            message_id: "message-1",
            // Legacy Hub snapshots used SQLite's numeric task_id here.
            task_id: 1,
            from: "agent-1",
            to: "user",
            type: "chat.message",
            content: "已加密保存",
            status: "acked",
            created_at: "2026-08-11T00:00:00Z",
          },
        ],
      },
    });

    const restarted = await PersistentSyncCache.open("workspace-1");
    expect(await restarted.getCursor()).toBe(5);
    expect(restarted.read().rooms[0]?.title).toBe("手机会话");
    expect(restarted.read().messages[0]?.content).toBe("已加密保存");
    expect(restarted.read().messages[0]?.room_id).toBe("1");
    expect(restarted.read().agents[0]?.status).toBe("online");
  });

  it("rolls back in-memory cursor when encrypted persistence fails", async () => {
    const cache = await PersistentSyncCache.open("workspace-1");
    await cache.advanceCursor(3);
    rejectSave = true;
    await expect(cache.advanceCursor(4)).rejects.toThrow("disk unavailable");
    expect(await cache.getCursor()).toBe(3);
  });
});
