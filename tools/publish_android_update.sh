#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage: $0 APK PUBLIC_BASE_URL [RELEASE_NOTES]" >&2
  exit 2
fi

apk_path="$1"
public_base_url="${2%/}"
release_notes="${3:-修复已知问题并提升连接稳定性。}"
private_key="${TLIAO_ANDROID_UPDATE_PRIVATE_KEY:-/srv/tliao/secrets/android-update/ed25519-private.pem}"
site_root="${TLIAO_ANDROID_UPDATE_SITE_ROOT:-/srv/tliao/apps/tliao/relay/deploy/site}"
android_home="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/srv/tliao/build/android-sdk}}"
aapt="${TLIAO_ANDROID_AAPT:-$android_home/build-tools/36.0.0/aapt}"
apksigner="${TLIAO_ANDROID_APKSIGNER:-$android_home/build-tools/36.0.0/apksigner}"

[[ -f "$apk_path" ]] || { echo "APK not found: $apk_path" >&2; exit 1; }
[[ -f "$private_key" ]] || { echo "Update signing key not found" >&2; exit 1; }
[[ -x "$aapt" ]] || { echo "aapt not found: $aapt" >&2; exit 1; }
[[ -x "$apksigner" ]] || { echo "apksigner not found: $apksigner" >&2; exit 1; }
[[ "$public_base_url" == https://* ]] || { echo "Public update URL must use HTTPS" >&2; exit 1; }

"$apksigner" verify --verbose "$apk_path" >/dev/null
badging="$($aapt dump badging "$apk_path")"
badging="${badging%%$'\n'*}"
package_name="$(sed -n "s/.*package: name='\([^']*\)'.*/\1/p" <<<"$badging")"
version_code="$(sed -n "s/.*versionCode='\([^']*\)'.*/\1/p" <<<"$badging")"
version_name="$(sed -n "s/.*versionName='\([^']*\)'.*/\1/p" <<<"$badging")"
[[ "$package_name" == "com.tliao.mobile" ]] || { echo "Unexpected package: $package_name" >&2; exit 1; }
[[ "$version_code" =~ ^[0-9]+$ ]] || { echo "Invalid version code" >&2; exit 1; }
[[ -n "$version_name" ]] || { echo "Invalid version name" >&2; exit 1; }

release_dir="$site_root/releases/android"
mkdir -p "$release_dir"
work_dir="$(mktemp -d "$release_dir/.publish.XXXXXX")"
trap 'rm -rf "$work_dir"' EXIT

apk_name="tliao-android-${version_name}-internal-arm64.apk"
install -m 0644 "$apk_path" "$work_dir/$apk_name"
sha256="$(sha256sum "$work_dir/$apk_name" | awk '{print $1}')"
size="$(stat -c '%s' "$work_dir/$apk_name")"
published_at="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"

python3 - \
  "$work_dir/latest.json" \
  "$version_name" \
  "$version_code" \
  "$public_base_url/releases/android/$apk_name" \
  "$size" \
  "$sha256" \
  "$release_notes" \
  "$published_at" <<'PY'
import json
import sys

path, version_name, version_code, apk_url, size, sha256, notes, published_at = sys.argv[1:]
payload = {
    "schema_version": 1,
    "platform": "android",
    "package_name": "com.tliao.mobile",
    "version_name": version_name,
    "version_code": int(version_code),
    "apk_url": apk_url,
    "size": int(size),
    "sha256": sha256,
    "mandatory": False,
    "notes": notes,
    "published_at": published_at,
    "key_id": "android-update-ed25519-v1",
}
with open(path, "w", encoding="utf-8", newline="\n") as handle:
    json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    handle.write("\n")
PY

openssl pkeyutl -sign -rawin \
  -inkey "$private_key" \
  -in "$work_dir/latest.json" \
  -out "$work_dir/latest.json.sig.bin"
base64 < "$work_dir/latest.json.sig.bin" | tr '+/' '-_' | tr -d '=\n' \
  > "$work_dir/latest.json.sig"
printf '\n' >> "$work_dir/latest.json.sig"
openssl pkey -in "$private_key" -pubout > "$work_dir/update-public.pem"
openssl pkeyutl -verify -rawin \
  -pubin -inkey "$work_dir/update-public.pem" \
  -in "$work_dir/latest.json" \
  -sigfile "$work_dir/latest.json.sig.bin" >/dev/null

install -m 0644 "$work_dir/$apk_name" "$release_dir/$apk_name"
install -m 0644 "$work_dir/latest.json.sig" "$release_dir/latest.json.sig"
# Publish the signed manifest last so clients never observe a manifest whose APK is absent.
install -m 0644 "$work_dir/latest.json" "$release_dir/latest.json"

echo "Published $package_name $version_name ($version_code)"
echo "APK: $public_base_url/releases/android/$apk_name"
echo "SHA256: $sha256"
