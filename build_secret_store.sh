#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
SOURCE="$ROOT/AgentHubSecretStore.m"
TARGET="$ROOT/assets/AgentHubSecretStore"
CHECKSUM="$ROOT/assets/AgentHubSecretStore.sha256"
TEMP="$TARGET.new"

mkdir -p "$ROOT/assets"
rm -f "$TEMP"
clang "$SOURCE" \
  -fobjc-arc \
  -arch arm64 \
  -mmacosx-version-min=13.0 \
  -Wl,-no_uuid \
  -framework Foundation \
  -framework Security \
  -o "$TEMP"
codesign --force \
  --sign - \
  --identifier local.agenthub.secret-store \
  --requirements '=designated => identifier "local.agenthub.secret-store"' \
  "$TEMP" >/dev/null
codesign --verify --strict "$TEMP"
chmod 755 "$TEMP"
mv "$TEMP" "$TARGET"
(
  cd "$ROOT/assets"
  shasum -a 256 AgentHubSecretStore > AgentHubSecretStore.sha256
)
echo "Built stable Keychain helper: $TARGET"
echo "Checksum: $(cut -d' ' -f1 "$CHECKSUM")"
