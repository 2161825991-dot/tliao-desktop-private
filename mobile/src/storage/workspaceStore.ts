import * as SecureStore from "expo-secure-store";

const WORKSPACE_KEY = "tliao.mobile.active-workspace.v1";

function validateWorkspaceId(value: string | null) {
  if (
    value !== null &&
    (!value || new TextEncoder().encode(value).length > 128)
  ) {
    throw new Error("本机工作区标记已损坏");
  }
  return value;
}

export const activeWorkspaceStore = {
  async load() {
    return validateWorkspaceId(await SecureStore.getItemAsync(WORKSPACE_KEY));
  },
  async save(workspaceId: string) {
    validateWorkspaceId(workspaceId);
    await SecureStore.setItemAsync(WORKSPACE_KEY, workspaceId, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
  },
  async clear() {
    await SecureStore.deleteItemAsync(WORKSPACE_KEY);
  },
};
