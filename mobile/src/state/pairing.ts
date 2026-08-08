import { create } from "zustand";
import type { PairingQrPayload } from "@/protocol";
import type { PairingClaimResult } from "@/types";

interface PairingState {
  qr: PairingQrPayload | null;
  claim: PairingClaimResult | null;
  setQr(qr: PairingQrPayload | null): void;
  setClaim(claim: PairingClaimResult | null): void;
  reset(): void;
}

export const usePairingStore = create<PairingState>((set) => ({
  qr: null,
  claim: null,
  setQr: (qr) => set({ qr }),
  setClaim: (claim) => set({ claim }),
  reset: () => set({ qr: null, claim: null }),
}));
