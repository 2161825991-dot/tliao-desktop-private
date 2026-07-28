#!/usr/bin/env bash
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP="$DESKTOP_DIR/src-tauri/target/release/bundle/macos/t聊.app"
VERSION="$(node -p 'require(process.argv[1]).version' "$DESKTOP_DIR/package.json")"
DMG="$DESKTOP_DIR/src-tauri/target/release/bundle/dmg/t聊_${VERSION}_aarch64.dmg"
RUNTIME="$APP/Contents/Resources/resources/runtime"
IDENTITY="${TLIAO_CODESIGN_IDENTITY:--}"

if [[ ! -d "$APP" || ! -x "$RUNTIME/AgentHubServer" || ! -x "$RUNTIME/AgentHubSecretStore" ]]; then
  echo "无法完成 macOS 包：App 或内置运行时不完整。" >&2
  exit 1
fi

codesign --force --sign "$IDENTITY" \
  --identifier local.agenthub.server \
  --requirements '=designated => identifier "local.agenthub.server"' \
  "$RUNTIME/AgentHubServer"
codesign --force --sign "$IDENTITY" \
  --identifier local.agenthub.secret-store \
  --requirements '=designated => identifier "local.agenthub.secret-store"' \
  "$RUNTIME/AgentHubSecretStore"
node "$DESKTOP_DIR/scripts/update-bundled-runtime-manifest.mjs" "$APP"
codesign --force --sign "$IDENTITY" \
  --identifier com.tliao.desktop \
  --requirements '=designated => identifier "com.tliao.desktop"' \
  --options runtime \
  "$APP"
codesign --verify --deep --strict "$APP"

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/tliao-dmg.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/t聊.app"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "t聊" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null

echo "已完成带固定身份的内部签名 App 和 DMG。"
