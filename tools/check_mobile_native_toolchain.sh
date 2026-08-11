#!/usr/bin/env bash
set -euo pipefail

failures=0

check() {
  local label="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    echo "OK   $label"
  else
    echo "MISS $label"
    failures=$((failures + 1))
  fi
}

check "Full Xcode" xcodebuild -version
check "CocoaPods" pod --version
check "Java 17+" java -version
check "Android SDK manager" sh -c 'command -v sdkmanager >/dev/null || test -x "$HOME/Library/Android/sdk/cmdline-tools/latest/bin/sdkmanager"'
check "Android adb" sh -c 'command -v adb >/dev/null || test -x "$HOME/Library/Android/sdk/platform-tools/adb"'

if (( failures > 0 )); then
  echo "$failures native toolchain requirements are missing; Development Builds are blocked." >&2
  exit 1
fi

echo "Mobile native toolchain is ready."
