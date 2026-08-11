import { create } from "zustand";
import type { PairingQrPayload } from "@/protocol";
import type { PairingClaimResult } from "@/types";
import type { ActiveRelayWorkspace } from "@/sync/engine";

interface PairingState {
  qr: PairingQrPayload | null;
  claim: PairingClaimResult | null;
  workspace: ActiveRelayWorkspace | null;
  setQr(qr: PairingQrPayload | null): void;
  setClaim(claim: PairingClaimResult | null): void;
  setWorkspace(workspace: ActiveRelayWorkspace | null): void;
  reset(): void;
}

export const usePairingStore = create<PairingState>((set) => ({
  qr: null,
  claim: null,
  workspace: null,
  setQr: (qr) => set({ qr }),
  setClaim: (claim) => set({ claim }),
  setWorkspace: (workspace) => set({ workspace }),
  reset: () => set({ qr: null, claim: null, workspace: null }),
}));
