#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MOBILE_DIR="$ROOT_DIR/mobile"
ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/srv/tliao/build/android-sdk}}"
GRADLE_USER_HOME="${GRADLE_USER_HOME:-/srv/tliao/build/gradle-home}"
BUILD_TOOLS_VERSION="${TLIAO_ANDROID_BUILD_TOOLS_VERSION:-36.0.0}"
APP_VERSION="${TLIAO_ANDROID_APP_VERSION:-$(node -p "require('$MOBILE_DIR/app.json').expo.version")}"
OUTPUT_DIR="${TLIAO_ANDROID_OUTPUT_DIR:-$ROOT_DIR/artifacts/mobile/$APP_VERSION-internal}"
APK_NAME="${TLIAO_ANDROID_APK_NAME:-tliao-android-$APP_VERSION-internal-arm64.apk}"

: "${EXPO_PUBLIC_RELAY_URL:?EXPO_PUBLIC_RELAY_URL is required}"
: "${EXPO_PUBLIC_PRIVACY_URL:?EXPO_PUBLIC_PRIVACY_URL is required}"
: "${EXPO_PUBLIC_TERMS_URL:?EXPO_PUBLIC_TERMS_URL is required}"

for public_url in \
  "$EXPO_PUBLIC_RELAY_URL" \
  "$EXPO_PUBLIC_PRIVACY_URL" \
  "$EXPO_PUBLIC_TERMS_URL"; do
  case "$public_url" in
    https://*) ;;
    *)
      echo "Internal production build requires HTTPS public URLs: $public_url" >&2
      exit 1
      ;;
  esac
done

for required in \
  "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" \
  "$ANDROID_HOME/build-tools/$BUILD_TOOLS_VERSION/aapt" \
  "$ANDROID_HOME/build-tools/$BUILD_TOOLS_VERSION/apksigner"; do
  if [[ ! -x "$required" ]]; then
    echo "Missing Android tool: $required" >&2
    exit 1
  fi
done

export ANDROID_HOME
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export GRADLE_USER_HOME
export EXPO_NO_TELEMETRY=1
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/cmdline-tools/latest/bin:$PATH"

cd "$MOBILE_DIR"
# NODE_ENV=production is required for the final Metro bundle, but modern npm
# otherwise omits the typecheck/test toolchain. Keep the clean install
# deterministic and explicitly include the locked development dependencies.
npm ci --include=dev
npm run typecheck
NODE_ENV=test npm test -- --run
npx expo install --check
export NODE_ENV=production
npx expo prebuild --platform android --no-install

cd android
./gradlew \
  --no-daemon \
  --max-workers=1 \
  -Dorg.gradle.jvmargs="-Xmx2048m -XX:MaxMetaspaceSize=768m" \
  -Dkotlin.compiler.execution.strategy=in-process \
  -Dkotlin.incremental=false \
  :app:assembleRelease \
  -PreactNativeArchitectures=arm64-v8a \
  -Pandroid.enableMinifyInReleaseBuilds=true \
  -Pandroid.enableShrinkResourcesInReleaseBuilds=true

SOURCE_APK="$MOBILE_DIR/android/app/build/outputs/apk/release/app-release.apk"
MAPPING_FILE="$MOBILE_DIR/android/app/build/outputs/mapping/release/mapping.txt"
SEEDS_FILE="$MOBILE_DIR/android/app/build/outputs/mapping/release/seeds.txt"
AAPT="$ANDROID_HOME/build-tools/$BUILD_TOOLS_VERSION/aapt"
APKSIGNER="$ANDROID_HOME/build-tools/$BUILD_TOOLS_VERSION/apksigner"

"$APKSIGNER" verify --verbose "$SOURCE_APK"

if [[ ! -f "$MAPPING_FILE" || ! -f "$SEEDS_FILE" ]]; then
  echo "Missing R8 mapping or seeds file" >&2
  exit 1
fi

pointer_peer_target="$({
  awk '
    /^com\.sun\.jna\.Pointer -> / { in_pointer = 1; next }
    in_pointer && /^[^[:space:]]/ { exit }
    in_pointer && /long peer -> / { print $NF; exit }
  ' "$MAPPING_FILE"
} || true)"
if [[ -z "$pointer_peer_target" ]] &&
  grep -Fqx "com.sun.jna.Pointer: long peer" "$SEEDS_FILE"; then
  # R8 omits unchanged kept fields from mapping.txt and records them as seeds.
  pointer_peer_target="peer"
fi
if [[ "$pointer_peer_target" != "peer" ]]; then
  echo "R8 renamed JNA Pointer.peer to ${pointer_peer_target:-unknown}; the APK would crash on its first libsodium call" >&2
  exit 1
fi

apk_permissions="$("$AAPT" dump permissions "$SOURCE_APK")"
if grep -Eq 'RECORD_AUDIO|SYSTEM_ALERT_WINDOW|READ_EXTERNAL_STORAGE|WRITE_EXTERNAL_STORAGE' <<<"$apk_permissions"; then
  echo "Forbidden Android permission reached the APK" >&2
  exit 1
fi
if ! grep -Fq "android.permission.REQUEST_INSTALL_PACKAGES" <<<"$apk_permissions"; then
  echo "APK is missing the explicit in-app update permission" >&2
  exit 1
fi

apk_entries="$(unzip -Z1 "$SOURCE_APK")"
if grep -Eiq '\.(ts|tsx|jsx|py|map|env|sqlite|db-wal|pem|key)$' <<<"$apk_entries"; then
  echo "Raw source, source map, database, or secret-like file reached the APK" >&2
  exit 1
fi

mapfile -t apk_abis < <(
  printf '%s\n' "$apk_entries" |
    awk -F/ '/^lib\// {print $2}' |
    sort -u
)
if [[ "${#apk_abis[@]}" -ne 1 || "${apk_abis[0]}" != "arm64-v8a" ]]; then
  echo "Unexpected APK ABI set: ${apk_abis[*]:-none}" >&2
  exit 1
fi

for required_library in libsodium.so libsqlcipher.so libjnidispatch.so; do
  if ! grep -Fqx "lib/arm64-v8a/$required_library" <<<"$apk_entries"; then
    echo "Missing required native library: $required_library" >&2
    exit 1
  fi
done

mkdir -p "$OUTPUT_DIR"
install -m 0644 "$SOURCE_APK" "$OUTPUT_DIR/$APK_NAME"
(
  cd "$OUTPUT_DIR"
  sha256sum "$APK_NAME" > "$APK_NAME.sha256"
)

echo "Internal Android APK: $OUTPUT_DIR/$APK_NAME"
echo "This package uses the generated Android debug certificate and is not a store release."
