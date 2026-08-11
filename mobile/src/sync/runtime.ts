import { create } from "zustand";
import { api } from "@/api";
import { secureCore } from "@/crypto/secureCore";
import type { MobileCommand } from "@/protocol";
import type { SyncSnapshot } from "./cache";
import { MemorySyncCache } from "./cache";
import { MobileSyncEngine, type ActiveRelayWorkspace } from "./engine";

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
  workspace: ActiveRelayWorkspace | null;
  snapshot: SyncSnapshot;
}

export const useMobileData = create<MobileDataState>(() => ({
  active: false,
  syncing: false,
  error: null,
  workspace: null,
  snapshot: EMPTY,
}));

let engine: MobileSyncEngine | null = null;
let stopCacheSubscription: (() => void) | null = null;

export function activateMobileSync(workspace: ActiveRelayWorkspace) {
  stopCacheSubscription?.();
  const cache = new MemorySyncCache();
  engine = new MobileSyncEngine(workspace, api, cache);
  stopCacheSubscription = cache.subscribe(() => {
    useMobileData.setState({ snapshot: cache.read() });
  });
  useMobileData.setState({
    active: true,
    syncing: false,
    error: null,
    workspace,
    snapshot: cache.read(),
  });
  return engine;
}

export function clearMobileSync() {
  stopCacheSubscription?.();
  stopCacheSubscription = null;
  engine = null;
  useMobileData.setState({
    active: false,
    syncing: false,
    error: null,
    workspace: null,
    snapshot: EMPTY,
  });
}

export async function hydrateMobileSync() {
  try {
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
      return false;
    }
    const pairing = await secureCore.derivePairingKey({
      workspaceId: bootstrap.workspace_id,
      hubDeviceId: bootstrap.hub_device.device_id,
      mobileDeviceId: identity.deviceId,
      peerEncryptionPublicKey: bootstrap.hub_device.encryption_public_key,
      peerSigningPublicKey: bootstrap.hub_device.signing_public_key,
    });
    activateMobileSync({
      workspaceId: bootstrap.workspace_id,
      hubDeviceId: bootstrap.hub_device.device_id,
      mobileDeviceId: identity.deviceId,
      keyId: pairing.keyId,
    });
    await syncMobileData();
    return true;
  } catch (cause) {
    clearMobileSync();
    useMobileData.setState({
      error: cause instanceof Error ? cause.message : "无法恢复手机安全连接",
    });
    return false;
  }
}

export async function syncMobileData() {
  if (!engine) throw new Error("请先连接并确认桌面 t聊");
  useMobileData.setState({ syncing: true, error: null });
  try {
    return await engine.sync();
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : "同步失败";
    useMobileData.setState({ error: message });
    throw cause;
  } finally {
    useMobileData.setState({ syncing: false });
  }
}

export function sendMobileCommand(command: MobileCommand) {
  if (!engine) return Promise.reject(new Error("请先连接并确认桌面 t聊"));
  return engine.sendCommand(command);
}
