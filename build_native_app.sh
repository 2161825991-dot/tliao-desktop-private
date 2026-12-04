#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION="${AGENT_HUB_BUILD_VERSION:-2.0.0}"
BUILD_ROOT="$ROOT/build/product"
VENV="$BUILD_ROOT/pyinstaller-venv"
BUILD_PYTHON="${AGENT_HUB_BUILD_PYTHON:-}"
PYINSTALLER_WORK="$BUILD_ROOT/pyinstaller"
APP_BUILD="$BUILD_ROOT/t聊.app"
APP_TARGET="${AGENT_HUB_APP_TARGET:-$HOME/Desktop/t聊.app}"
DIST="$ROOT/dist"
DMG="$DIST/t聊-$VERSION-macOS-arm64.dmg"
ICON_SOURCE="$ROOT/assets/tliao-icon.png"
ICONSET="$BUILD_ROOT/TLiao.iconset"
SECRET_STORE="$ROOT/assets/AgentHubSecretStore"
SECRET_STORE_CHECKSUM="$ROOT/assets/AgentHubSecretStore.sha256"

mkdir -p "$BUILD_ROOT" "$DIST"
if [[ ! -x "$SECRET_STORE" || ! -f "$SECRET_STORE_CHECKSUM" ]]; then
  echo "Stable Keychain helper is missing. Run ./build_secret_store.sh once." >&2
  exit 1
fi
(
  cd "$ROOT/assets"
  shasum -a 256 -c "$(basename "$SECRET_STORE_CHECKSUM")"
)
codesign --verify --strict "$SECRET_STORE"
SECRET_STORE_REQUIREMENT="$(codesign -dr - "$SECRET_STORE" 2>&1)"
if [[ "$SECRET_STORE_REQUIREMENT" != *'designated => identifier "local.agenthub.secret-store"'* ]]; then
  echo "Stable Keychain helper has an unexpected code requirement." >&2
  exit 1
fi
if [[ -z "$BUILD_PYTHON" ]]; then
  for candidate in "$HOME/.local/bin/python3.12" \
                   "/Users/mhc/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3" \
                   python3.12 python3.11; do
    if [[ -x "$candidate" ]]; then resolved="$candidate";
    elif command -v "$candidate" >/dev/null 2>&1; then resolved="$(command -v "$candidate")";
    else continue; fi
    if "$resolved" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
      BUILD_PYTHON="$resolved"
      break
    fi
  done
fi
if [[ -z "$BUILD_PYTHON" ]]; then
  echo "Building t聊 requires an arm64 Python 3.10+ runtime." >&2
  exit 1
fi
if [[ -x "$VENV/bin/python" ]] && ! "$VENV/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
  rm -rf "$VENV"
fi
if [[ ! -x "$VENV/bin/python" ]]; then
  "$BUILD_PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --disable-pip-version-check --require-hashes -r "$ROOT/requirements-build.lock"
# 安装 PyArmor（代码混淆加固）用于防反编译
"$VENV/bin/python" -m pip install --disable-pip-version-check pyarmor 2>/dev/null || echo "[t聊] pyarmor not available, skipping encryption"

rm -rf "$PYINSTALLER_WORK" "$APP_BUILD"
mkdir -p "$PYINSTALLER_WORK/spec" "$PYINSTALLER_WORK/work" "$PYINSTALLER_WORK/dist"
"$VENV/bin/python" "$ROOT/tools/prepare_connector_bundle.py" "$PYINSTALLER_WORK/connector-release"

# PyArmor 加密核心模块（反反编译）
if "$VENV/bin/python" -m pyarmor version >/dev/null 2>&1; then
  echo "[t聊] 正在加密核心安全模块..."
  "$VENV/bin/python" -m pyarmor gen \
    --output "$PYINSTALLER_WORK/obfuscated" \
    --enable-jit \
    --mix-str \
    "$ROOT/agenthub_license.py" \
    "$ROOT/agenthub_security.py" \
    "$ROOT/server.py" 2>&1 | tail -3
  OBF_SERVER="$PYINSTALLER_WORK/obfuscated/server.py"
else
  OBF_SERVER="$ROOT/server.py"
fi

"$VENV/bin/python" -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --name AgentHubServer \
  --target-architecture arm64 \
  --osx-bundle-identifier local.agenthub.server \
  --specpath "$PYINSTALLER_WORK/spec" \
  --workpath "$PYINSTALLER_WORK/work" \
  --distpath "$PYINSTALLER_WORK/dist" \
  --add-data "$ROOT/public:public" \
  --add-data "$PYINSTALLER_WORK/connector-release:github-release" \
  --collect-submodules fastapi \
  --collect-submodules nacl \
  --collect-submodules starlette \
  --collect-submodules uvicorn \
  --collect-submodules websockets \
  "$OBF_SERVER"

clang "$ROOT/AgentHubNative.m" \
  -fobjc-arc \
  -arch arm64 \
  -mmacosx-version-min=13.0 \
  -framework Cocoa \
  -framework Security \
  -framework WebKit \
  -o "$BUILD_ROOT/AgentHubNative"

mkdir -p "$APP_BUILD/Contents/MacOS" "$APP_BUILD/Contents/Resources"
install -m 755 "$BUILD_ROOT/AgentHubNative" "$APP_BUILD/Contents/MacOS/AgentHubNative"
install -m 755 "$PYINSTALLER_WORK/dist/AgentHubServer" "$APP_BUILD/Contents/Resources/AgentHubServer"
install -m 755 "$SECRET_STORE" "$APP_BUILD/Contents/Resources/AgentHubSecretStore"

if [[ -f "$ICON_SOURCE" ]]; then
  rm -rf "$ICONSET"
  mkdir -p "$ICONSET"
  sips -z 16 16 "$ICON_SOURCE" --out "$ICONSET/icon_16x16.png" >/dev/null
  sips -z 32 32 "$ICON_SOURCE" --out "$ICONSET/icon_16x16@2x.png" >/dev/null
  sips -z 32 32 "$ICON_SOURCE" --out "$ICONSET/icon_32x32.png" >/dev/null
  sips -z 64 64 "$ICON_SOURCE" --out "$ICONSET/icon_32x32@2x.png" >/dev/null
  sips -z 128 128 "$ICON_SOURCE" --out "$ICONSET/icon_128x128.png" >/dev/null
  sips -z 256 256 "$ICON_SOURCE" --out "$ICONSET/icon_128x128@2x.png" >/dev/null
  sips -z 256 256 "$ICON_SOURCE" --out "$ICONSET/icon_256x256.png" >/dev/null
  sips -z 512 512 "$ICON_SOURCE" --out "$ICONSET/icon_256x256@2x.png" >/dev/null
  sips -z 512 512 "$ICON_SOURCE" --out "$ICONSET/icon_512x512.png" >/dev/null
  sips -z 1024 1024 "$ICON_SOURCE" --out "$ICONSET/icon_512x512@2x.png" >/dev/null
  iconutil -c icns "$ICONSET" -o "$APP_BUILD/Contents/Resources/TLiao.icns"
fi

cat > "$APP_BUILD/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>zh_CN</string>
  <key>CFBundleExecutable</key><string>AgentHubNative</string>
  <key>CFBundleIdentifier</key><string>local.agenthub.native</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>t聊</string>
  <key>CFBundleDisplayName</key><string>t聊</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleIconFile</key><string>TLiao</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>${VERSION//./}</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSMultipleInstancesProhibited</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSDocumentsFolderUsageDescription</key><string>首次启动时读取旧版 Agent Hub / t聊数据，并迁移到独立 App 数据目录。</string>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
PLIST
printf 'APPL????' > "$APP_BUILD/Contents/PkgInfo"

codesign --force \
  --sign - \
  --identifier local.agenthub.server \
  --requirements '=designated => identifier "local.agenthub.server"' \
  "$APP_BUILD/Contents/Resources/AgentHubServer" >/dev/null
codesign --force \
  --sign - \
  --requirements '=designated => identifier "local.agenthub.native"' \
  "$APP_BUILD" >/dev/null
cmp "$SECRET_STORE" "$APP_BUILD/Contents/Resources/AgentHubSecretStore"
codesign --verify --deep --strict "$APP_BUILD"

rm -rf "$APP_TARGET.new"
ditto "$APP_BUILD" "$APP_TARGET.new"
rm -rf "$APP_TARGET"
mv "$APP_TARGET.new" "$APP_TARGET"

DMG_STAGE="$BUILD_ROOT/dmg"
rm -rf "$DMG_STAGE" "$DMG"
mkdir -p "$DMG_STAGE"
ditto "$APP_BUILD" "$DMG_STAGE/t聊.app"
ln -s /Applications "$DMG_STAGE/Applications"
hdiutil create -volname "t聊" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG" >/dev/null
shasum -a 256 "$DMG" > "$DIST/SHA256SUMS"

# 生成防篡改校验清单（用于客户端自检）
MANIFEST="$BUILD_ROOT/manifest.sha256"
{
  shasum -a 256 "$PYINSTALLER_WORK/dist/AgentHubServer" | sed "s|$ROOT/||"
  shasum -a 256 "$SECRET_STORE" | sed "s|$ROOT/assets/|assets/|"
} > "$MANIFEST"
echo "[t聊 防篡改] 校验清单已生成: $MANIFEST"

LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [[ -x "$LSREGISTER" ]]; then
  "$LSREGISTER" -f "$APP_TARGET" >/dev/null 2>&1 || true
fi

file "$APP_TARGET/Contents/MacOS/AgentHubNative"
file "$APP_TARGET/Contents/Resources/AgentHubServer"
echo "Built independent app: $APP_TARGET"
echo "Built local-signature DMG: $DMG"
