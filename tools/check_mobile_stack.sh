#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT_DIR/relay"
.venv/bin/pytest -q
.venv/bin/pip check

cd "$ROOT_DIR/mobile"
npm run typecheck
npm test
npx expo install --check
if npm ls @react-native-async-storage/async-storage --depth=0 >/dev/null 2>&1; then
  echo "AsyncStorage is forbidden for mobile plaintext state" >&2
  exit 1
fi

cd "$ROOT_DIR"
./tools/check_mobile_native_sources.sh

cd "$ROOT_DIR"
build/runtime-venv/bin/python -m unittest \
  tests.test_mobile_protocol_contract \
  tests.test_relay_adapter \
  tests.test_relay_crypto \
  tests.test_relay_transport
build/runtime-venv/bin/python -m py_compile \
  server.py agenthub_relay.py agenthub_relay_transport.py tliao_relay_crypto.py
git diff --check

if [[ "${1:-}" == "--full" ]]; then
  build/runtime-venv/bin/python -m unittest discover -s tests -q
  cd "$ROOT_DIR/mobile"
  npx expo-doctor
fi
