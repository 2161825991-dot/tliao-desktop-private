import * as SecureStore from "expo-secure-store";
export interface SessionStore {
  loadRefreshToken(): Promise<string | null>;
  saveRefreshToken(refreshToken: string): Promise<void>;
  clear(): Promise<void>;
}

const TOKEN_KEY = "tliao.mobile.session.v1";

export const secureSessionStore: SessionStore = {
  async loadRefreshToken() {
    return SecureStore.getItemAsync(TOKEN_KEY);
  },
  async saveRefreshToken(refreshToken) {
    await SecureStore.setItemAsync(TOKEN_KEY, refreshToken, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
  },
  async clear() {
    await SecureStore.deleteItemAsync(TOKEN_KEY);
  },
};

export function createMemorySessionStore(
  initialRefreshToken: string | null = null,
): SessionStore {
  let value = initialRefreshToken;
  return {
    async loadRefreshToken() {
      return value;
    },
    async saveRefreshToken(refreshToken) {
      value = refreshToken;
    },
    async clear() {
      value = null;
    },
  };
}
