#!/usr/bin/env bash
set -euo pipefail

ROOT="/Users/mhc/Documents/Codex/2026-05-29/agent-open-claw-hermes/agent-hub-local"
URL="http://127.0.0.1:8765/"
LOG="$ROOT/agenthub-app-launcher.log"

cd "$ROOT"

{
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] launching t聊 app"
  ./start.sh || true

  for _ in {1..30}; do
    if /usr/bin/curl -fsS "$URL/status" >/dev/null 2>&1; then
      echo "Hub is ready: $URL"
      break
    fi
    sleep 0.3
  done

  CHROME="/Applications/Google Chrome.app"
  PROFILE="$ROOT/.agenthub-chrome-profile"
  if [[ -d "$CHROME" ]]; then
    /usr/bin/open -na "$CHROME" --args \
      --app="$URL" \
      --user-data-dir="$PROFILE" \
      --no-first-run \
      --no-default-browser-check
    exit 0
  fi

  ATLAS="/Applications/ChatGPT Atlas.app"
  if [[ -d "$ATLAS" ]]; then
    /usr/bin/open -na "$ATLAS" --args --app="$URL"
    exit 0
  fi

  /usr/bin/open "$URL"
} >> "$LOG" 2>&1
