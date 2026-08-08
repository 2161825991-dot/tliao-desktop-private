import * as SecureStore from "expo-secure-store";
import type { TokenBundle } from "@/types";

export interface SessionStore {
  load(): Promise<TokenBundle | null>;
  save(tokens: TokenBundle): Promise<void>;
  clear(): Promise<void>;
}

const TOKEN_KEY = "tliao.mobile.session.v1";

export const secureSessionStore: SessionStore = {
  async load() {
    const raw = await SecureStore.getItemAsync(TOKEN_KEY);
    if (!raw) return null;
    try {
      return JSON.parse(raw) as TokenBundle;
    } catch {
      await SecureStore.deleteItemAsync(TOKEN_KEY);
      return null;
    }
  },
  async save(tokens) {
    await SecureStore.setItemAsync(TOKEN_KEY, JSON.stringify(tokens), {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
  },
  async clear() {
    await SecureStore.deleteItemAsync(TOKEN_KEY);
  },
};

export function createMemorySessionStore(
  initial: TokenBundle | null = null,
): SessionStore {
  let value = initial;
  return {
    async load() {
      return value;
    },
    async save(tokens) {
      value = tokens;
    },
    async clear() {
      value = null;
    },
  };
}
