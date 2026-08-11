function trimTrailingSlash(value: string) {
  return value.replace(/\/+$/, "");
}

export function getRelayBaseUrl() {
  const configured =
    process.env.EXPO_PUBLIC_RELAY_URL?.trim() || "http://127.0.0.1:8080";
  const url = new URL(configured);
  const isLocal =
    url.hostname === "127.0.0.1" ||
    url.hostname === "localhost" ||
    url.hostname === "::1";
  const isAndroidEmulator =
    process.env.NODE_ENV !== "production" && url.hostname === "10.0.2.2";
  if (process.env.NODE_ENV === "production" && url.protocol !== "https:") {
    throw new Error("生产环境 Relay 必须使用 HTTPS");
  }
  if (
    !["https:", "http:"].includes(url.protocol) ||
    (!isLocal && !isAndroidEmulator && url.protocol === "http:")
  ) {
    throw new Error("Relay 地址无效：非本机地址必须使用 HTTPS");
  }
  return trimTrailingSlash(url.toString());
}

function requiredPublicLink(value: string | undefined, fallback: string) {
  const result = value?.trim() || fallback;
  const url = new URL(result);
  if (
    process.env.NODE_ENV === "production" &&
    (url.protocol !== "https:" || url.hostname.endsWith(".invalid"))
  ) {
    throw new Error("生产构建必须配置真实的HTTPS隐私政策和用户协议地址");
  }
  return result;
}

export const publicLinks = {
  privacy: requiredPublicLink(
    process.env.EXPO_PUBLIC_PRIVACY_URL,
    "https://example.invalid/privacy",
  ),
  terms: requiredPublicLink(
    process.env.EXPO_PUBLIC_TERMS_URL,
    "https://example.invalid/terms",
  ),
};
