import { create } from "zustand";
import { api } from "@/api";

interface AuthState {
  hydrated: boolean;
  authenticated: boolean;
  busy: boolean;
  error: string | null;
  hydrate(): Promise<void>;
  requestCode(email: string): Promise<number>;
  verify(email: string, code: string): Promise<void>;
  logout(): Promise<void>;
}

export const useAuthStore = create<AuthState>((set) => ({
  hydrated: false,
  authenticated: false,
  busy: false,
  error: null,
  async hydrate() {
    const authenticated = await api.hasSession();
    set({ authenticated, hydrated: true });
  },
  async requestCode(email) {
    set({ busy: true, error: null });
    try {
      const result = await api.requestEmailCode(email);
      return result.cooldown_seconds;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "验证码发送失败" });
      throw error;
    } finally {
      set({ busy: false });
    }
  },
  async verify(email, code) {
    set({ busy: true, error: null });
    try {
      await api.verifyEmail(email, code);
      set({ authenticated: true });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "登录失败" });
      throw error;
    } finally {
      set({ busy: false });
    }
  },
  async logout() {
    set({ busy: true, error: null });
    try {
      await api.logout();
      set({ authenticated: false });
    } finally {
      set({ busy: false });
    }
  },
}));
