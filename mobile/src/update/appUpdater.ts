import { requireOptionalNativeModule } from "expo";
import { z } from "zod";
import { getRelayBaseUrl } from "@/config";
import { secureCore } from "@/crypto/secureCore";

const RELEASE_PUBLIC_KEY = "wupyIwZaslOGCrkyHaOp4Rv7rWH7MS9U-8o84pUbQwk";
const releaseManifestSchema = z.object({
  schema_version: z.literal(1),
  platform: z.literal("android"),
  package_name: z.literal("com.tliao.mobile"),
  version_name: z.string().min(1).max(64),
  version_code: z.number().int().positive(),
  apk_url: z.string().url(),
  size: z.number().int().positive().max(250 * 1024 * 1024),
  sha256: z.string().regex(/^[0-9a-f]{64}$/),
  mandatory: z.boolean(),
  notes: z.string().max(2_000),
  published_at: z.string().datetime(),
  key_id: z.literal("android-update-ed25519-v1"),
});

export type AndroidReleaseManifest = z.infer<typeof releaseManifestSchema>;

export interface AndroidRuntimeInfo {
  packageName: string;
  versionName: string;
  versionCode: number;
  canRequestPackageInstalls: boolean;
}

interface TliaoAppUpdaterNative {
  getRuntimeInfo(): Promise<AndroidRuntimeInfo>;
  openInstallPermissionSettings(): Promise<void>;
  downloadAndInstall(
    url: string,
    sha256: string,
    size: number,
    versionCode: number,
  ): Promise<{ openedInstaller: boolean }>;
}

let injectedForTests: TliaoAppUpdaterNative | null | undefined;

function nativeModule() {
  if (injectedForTests !== undefined) return injectedForTests;
  return requireOptionalNativeModule<TliaoAppUpdaterNative>("TliaoAppUpdater");
}

function requiredModule() {
  const module = nativeModule();
  if (!module) throw new Error("当前安装包不支持应用内更新");
  return module;
}

export async function checkForAndroidUpdate(
  fetchImpl: typeof fetch = fetch,
): Promise<{
  current: AndroidRuntimeInfo;
  release: AndroidReleaseManifest | null;
}> {
  const updater = requiredModule();
  const current = await updater.getRuntimeInfo();
  const base = getRelayBaseUrl();
  const manifestUrl = `${base}/releases/android/latest.json`;
  const [manifestResponse, signatureResponse] = await Promise.all([
    fetchImpl(manifestUrl, { cache: "no-store" }),
    fetchImpl(`${manifestUrl}.sig`, { cache: "no-store" }),
  ]);
  if (!manifestResponse.ok || !signatureResponse.ok) {
    throw new Error("更新服务器暂时不可用");
  }
  const manifestText = await manifestResponse.text();
  const signature = (await signatureResponse.text()).trim();
  const verified = await secureCore.verifyDetachedSignature(
    manifestText,
    signature,
    RELEASE_PUBLIC_KEY,
  );
  if (!verified) throw new Error("更新清单签名无效，已停止更新");
  const release = releaseManifestSchema.parse(JSON.parse(manifestText));
  const apk = new URL(release.apk_url);
  if (apk.protocol !== "https:") throw new Error("更新安装包必须使用HTTPS");
  if (release.version_code <= current.versionCode) {
    return { current, release: null };
  }
  return { current, release };
}

export async function beginAndroidUpdate(release: AndroidReleaseManifest) {
  const updater = requiredModule();
  const runtime = await updater.getRuntimeInfo();
  if (!runtime.canRequestPackageInstalls) {
    await updater.openInstallPermissionSettings();
    throw new Error("请允许t聊安装来自此来源的应用，然后返回并再次点击更新");
  }
  return updater.downloadAndInstall(
    release.apk_url,
    release.sha256,
    release.size,
    release.version_code,
  );
}

export function setAppUpdaterForTests(
  module: TliaoAppUpdaterNative | null | undefined,
) {
  if (process.env.NODE_ENV !== "test") {
    throw new Error("更新模块替换只允许在测试环境使用");
  }
  injectedForTests = module;
}
