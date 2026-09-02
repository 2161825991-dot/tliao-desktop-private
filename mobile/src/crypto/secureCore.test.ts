import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("expo", () => ({
  requireOptionalNativeModule: () => null,
}));

import {
  SecureCoreUnavailableError,
  secureCore,
  setSecureCoreForTests,
} from "./secureCore";

afterEach(() => setSecureCoreForTests(undefined));

describe("TliaoSecureCore bridge", () => {
  it("fails closed when the native module is absent", () => {
    setSecureCoreForTests(null);
    expect(secureCore.isAvailable()).toBe(false);
    expect(() => secureCore.ensureDeviceIdentity()).toThrow(
      SecureCoreUnavailableError,
    );
  });

  it("exposes public identity without a private-key field", async () => {
    const ensureDeviceIdentity = vi.fn(async () => ({
      deviceId: "mobile-1",
      keyId: "identity-v1",
      signingPublicKey: "signing-public",
      encryptionPublicKey: "encryption-public",
    }));
    setSecureCoreForTests({
      ensureDeviceIdentity,
      getPublicIdentity: ensureDeviceIdentity,
      signRequest: vi.fn(),
      signWebSocketChallenge: vi.fn(),
      verifyDetachedSignature: vi.fn(),
      derivePairingKey: vi.fn(),
      sealEnvelope: vi.fn(),
      openEnvelope: vi.fn(),
      commitOpenedEnvelope: vi.fn(),
      deleteWorkspaceKeys: vi.fn(),
    });
    const identity = await secureCore.ensureDeviceIdentity();
    expect(identity).not.toHaveProperty("privateKey");
    expect(identity.signingPublicKey).toBe("signing-public");
  });
});
