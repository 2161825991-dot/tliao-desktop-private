import { create } from "zustand";
import { api, RelayApiError } from "@/api";
import { getRelayBaseUrl } from "@/config";
import { secureCore } from "@/crypto/secureCore";
import type { MobileCommand } from "@/protocol";
import {
  type QueuedMessage,
  useOfflineQueue,
} from "@/state/offlineQueue";
import { encryptedCache } from "@/storage/encryptedCache";
import { activeWorkspaceStore } from "@/storage/workspaceStore";
import type { SyncSnapshot } from "./cache";
import { MobileSyncEngine, type ActiveRelayWorkspace } from "./engine";
import { PersistentSyncCache } from "./persistentCache";
import { MobileRealtimeClient, type RealtimeState } from "./realtime";

const EMPTY: SyncSnapshot = {
  cursor: 0,
  rooms: [],
  agents: [],
  messages: [],
  commandResults: {},
};

interface MobileDataState {
  active: boolean;
  syncing: boolean;
  error: string | null;
  realtime: RealtimeState;
  workspace: ActiveRelayWorkspace | null;
  snapshot: SyncSnapshot;
}

export const useMobileData = create<MobileDataState>(() => ({
  active: false,
  syncing: false,
  error: null,
  realtime: "disconnected",
  workspace: null,
  snapshot: EMPTY,
}));

let engine: MobileSyncEngine | null = null;
let stopCacheSubscription: (() => void) | null = null;
let activationVersion = 0;
let syncWorkflowInFlight: Promise<number> | null = null;
const retryInFlight = new Map<string, Promise<void>>();
let realtime: MobileRealtimeClient | null = null;

export async function activateMobileSync(workspace: ActiveRelayWorkspace) {
  const version = ++activationVersion;
  let cache: PersistentSyncCache;
  try {
    [cache] = await Promise.all([
      PersistentSyncCache.open(workspace.workspaceId),
      useOfflineQueue.getState().activate(workspace.workspaceId),
      activeWorkspaceStore.save(workspace.workspaceId),
    ]);
  } catch (cause) {
    if (version === activationVersion) {
      useOfflineQueue.getState().deactivate();
    }
    throw cause;
  }
  if (version !== activationVersion) return null;
  stopCacheSubscription?.();
  engine = new MobileSyncEngine(workspace, api, cache);
  stopCacheSubscription = cache.subscribe(() => {
    useMobileData.setState({ snapshot: cache.read() });
  });
  useMobileData.setState({
    active: true,
    syncing: false,
    error: null,
    realtime: "connecting",
    workspace,
    snapshot: cache.read(),
  });
  realtime?.stop();
  realtime = new MobileRealtimeClient({
    relayBaseUrl: getRelayBaseUrl(),
    workspaceId: workspace.workspaceId,
    deviceId: workspace.mobileDeviceId,
    getCursor: () => cache.getCursor(),
    onWake: () => void syncMobileData().catch(() => {}),
    onState: (state) => useMobileData.setState({ realtime: state }),
  });
  realtime.start();
  return engine;
}

export function clearMobileSync() {
  activationVersion += 1;
  stopCacheSubscription?.();
  stopCacheSubscription = null;
  engine = null;
  realtime?.stop();
  realtime = null;
  syncWorkflowInFlight = null;
  useOfflineQueue.getState().deactivate();
  useMobileData.setState({
    active: false,
    syncing: false,
    error: null,
    realtime: "disconnected",
    workspace: null,
    snapshot: EMPTY,
  });
}

export async function destroyCurrentMobileData() {
  const workspaceId = useMobileData.getState().workspace?.workspaceId;
  clearMobileSync();
  if (!workspaceId) return;
  await destroyWorkspaceData(workspaceId);
}

async function destroyWorkspaceData(workspaceId: string) {
  const results = await Promise.allSettled([
    encryptedCache.clear(workspaceId),
    secureCore.deleteWorkspaceKeys(workspaceId),
    activeWorkspaceStore.clear(),
  ]);
  const failure = results.find(
    (result): result is PromiseRejectedResult => result.status === "rejected",
  );
  if (failure) throw failure.reason;
}

export async function hydrateMobileSync() {
  let rememberedWorkspaceId: string | null = null;
  try {
    rememberedWorkspaceId = await activeWorkspaceStore.load();
    const identity = await secureCore.ensureDeviceIdentity();
    const [bootstrap, devices] = await Promise.all([
      api.bootstrap(undefined, identity.deviceId),
      api.listDevices(),
    ]);
    const current = devices.find(
      (item) => item.device_id === identity.deviceId && item.active,
    );
    if (!current || !bootstrap.hub_device) {
      clearMobileSync();
      if (!current && rememberedWorkspaceId) {
        await destroyWorkspaceData(rememberedWorkspaceId);
      }
      return false;
    }
    const pairing = await secureCore.derivePairingKey({
      workspaceId: bootstrap.workspace_id,
      hubDeviceId: bootstrap.hub_device.device_id,
      mobileDeviceId: identity.deviceId,
      peerEncryptionPublicKey: bootstrap.hub_device.encryption_public_key,
      peerSigningPublicKey: bootstrap.hub_device.signing_public_key,
    });
    const activated = await activateMobileSync({
      workspaceId: bootstrap.workspace_id,
      hubDeviceId: bootstrap.hub_device.device_id,
      mobileDeviceId: identity.deviceId,
      keyId: pairing.keyId,
    });
    if (!activated) return false;
    await syncMobileData();
    return true;
  } catch (cause) {
    clearMobileSync();
    if (
      cause instanceof RelayApiError &&
      cause.code === "device_revoked" &&
      rememberedWorkspaceId
    ) {
      await destroyWorkspaceData(rememberedWorkspaceId);
    }
    useMobileData.setState({
      error: cause instanceof Error ? cause.message : "无法恢复手机安全连接",
    });
    return false;
  }
}

export async function syncMobileData() {
  if (!engine) throw new Error("请先连接并确认桌面 t聊");
  if (syncWorkflowInFlight) return syncWorkflowInFlight;
  useMobileData.setState({ syncing: true, error: null });
  const activeEngine = engine;
  syncWorkflowInFlight = (async () => {
    await useOfflineQueue.getState().expire();
    let cursor = await activeEngine.sync();
    await reconcileOfflineQueue();
    const dispatched = await dispatchQueuedMessages(activeEngine);
    if (dispatched > 0) {
      cursor = await activeEngine.sync();
      await reconcileOfflineQueue();
    }
    return cursor;
  })();
  try {
    return await syncWorkflowInFlight;
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : "同步失败";
    if (cause instanceof RelayApiError && cause.code === "device_revoked") {
      const workspaceId = useMobileData.getState().workspace?.workspaceId;
      clearMobileSync();
      if (workspaceId) await destroyWorkspaceData(workspaceId);
      useMobileData.setState({ error: "这台手机已被撤销，本机工作区密钥已删除" });
    } else {
      useMobileData.setState({ error: message });
    }
    throw cause;
  } finally {
    syncWorkflowInFlight = null;
    useMobileData.setState({ syncing: false });
  }
}

export function sendMobileCommand(command: MobileCommand) {
  if (!engine) return Promise.reject(new Error("请先连接并确认桌面 t聊"));
  return engine.sendCommand(command);
}

function messageCommand(item: QueuedMessage): MobileCommand {
  return {
    version: 1,
    operation_id: item.idempotencyKey,
    type: "message.send",
    sent_at: item.createdAt,
    payload: {
      room_id: item.roomId,
      content: item.content,
      client_message_id: item.clientMessageId,
    },
  };
}

function isTransientRelayFailure(cause: unknown) {
  if (!(cause instanceof RelayApiError)) return true;
  return (
    cause.status === 0 ||
    cause.status === 408 ||
    cause.status === 429 ||
    cause.status >= 500
  );
}

async function dispatchQueuedMessages(activeEngine: MobileSyncEngine) {
  const queue = useOfflineQueue.getState();
  let dispatched = 0;
  for (const candidate of queue.items) {
    const current = useOfflineQueue
      .getState()
      .items.find((item) => item.id === candidate.id);
    if (!current || current.status !== "queued") continue;
    await useOfflineQueue.getState().transition(current.id, "sending");
    try {
      await activeEngine.sendCommand(messageCommand(current));
      await useOfflineQueue.getState().transition(current.id, "awaiting");
      dispatched += 1;
    } catch (cause) {
      await useOfflineQueue.getState().transition(
        current.id,
        isTransientRelayFailure(cause) ? "queued" : "failed",
        cause instanceof Error ? cause.message : "消息发送失败，请重试",
      );
      if (!isTransientRelayFailure(cause)) continue;
      throw cause;
    }
  }
  return dispatched;
}

async function reconcileOfflineQueue() {
  const commandResults = useMobileData.getState().snapshot.commandResults;
  for (const item of useOfflineQueue.getState().items) {
    const result = commandResults[item.id];
    if (!result || typeof result !== "object") continue;
    const status = (result as { status?: unknown }).status;
    if (status === "succeeded" && item.status !== "delivered") {
      await useOfflineQueue.getState().transition(item.id, "delivered");
    } else if (status === "failed" && item.status !== "failed") {
      const failure = result as { error?: { message?: string } };
      await useOfflineQueue.getState().transition(
        item.id,
        "failed",
        failure.error?.message || "电脑执行失败",
      );
    }
  }
}

export async function retryQueuedMessage(id: string) {
  const existing = retryInFlight.get(id);
  if (existing) return existing;
  const operation = (async () => {
    const replacement = await useOfflineQueue.getState().retry(id);
    if (replacement) await syncMobileData();
  })().finally(() => retryInFlight.delete(id));
  retryInFlight.set(id, operation);
  return operation;
}
