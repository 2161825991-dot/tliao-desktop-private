import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("expo", () => ({ requireOptionalNativeModule: () => null }));
vi.mock("@/config", () => ({ getRelayBaseUrl: () => "https://relay.example" }));

import { secureCore, setSecureCoreForTests } from "@/crypto/secureCore";
import {
  checkForAndroidUpdate,
  setAppUpdaterForTests,
} from "./appUpdater";

afterEach(() => {
  setAppUpdaterForTests(undefined);
  setSecureCoreForTests(undefined);
});

function manifest(versionCode: number) {
  return JSON.stringify({
    schema_version: 1,
    platform: "android",
    package_name: "com.tliao.mobile",
    version_name: "0.1.6",
    version_code: versionCode,
    apk_url: "https://relay.example/releases/android/tliao.apk",
    size: 123,
    sha256: "a".repeat(64),
    mandatory: false,
    notes: "修复与改进",
    published_at: "2026-09-03T00:00:00Z",
    key_id: "android-update-ed25519-v1",
  });
}

function configure(signatureValid = true) {
  setAppUpdaterForTests({
    getRuntimeInfo: vi.fn(async () => ({
      packageName: "com.tliao.mobile",
      versionName: "0.1.5",
      versionCode: 6,
      canRequestPackageInstalls: true,
    })),
    openInstallPermissionSettings: vi.fn(),
    downloadAndInstall: vi.fn(),
  });
  setSecureCoreForTests({
    ensureDeviceIdentity: vi.fn(),
    getPublicIdentity: vi.fn(),
    signRequest: vi.fn(),
    signWebSocketChallenge: vi.fn(),
    verifyDetachedSignature: vi.fn(async () => signatureValid),
    derivePairingKey: vi.fn(),
    sealEnvelope: vi.fn(),
    openEnvelope: vi.fn(),
    commitOpenedEnvelope: vi.fn(),
    deleteWorkspaceKeys: vi.fn(),
  });
}

describe("Android updater", () => {
  it("returns only a release newer than the installed version", async () => {
    configure();
    const body = manifest(7);
    const fetchImpl = vi.fn(async (url: string | URL | Request) =>
      new Response(String(url).endsWith(".sig") ? "signature" : body),
    ) as typeof fetch;
    const result = await checkForAndroidUpdate(fetchImpl);
    expect(result.release?.version_code).toBe(7);
    expect(secureCore.verifyDetachedSignature).toBeDefined();
  });

  it("fails closed when the release signature is invalid", async () => {
    configure(false);
    const body = manifest(7);
    const fetchImpl = vi.fn(async (url: string | URL | Request) =>
      new Response(String(url).endsWith(".sig") ? "bad" : body),
    ) as typeof fetch;
    await expect(checkForAndroidUpdate(fetchImpl)).rejects.toThrow("签名无效");
  });
});
