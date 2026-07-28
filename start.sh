#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

# 防篡改自检
if [[ -f verify-integrity.sh ]]; then
  bash verify-integrity.sh || { echo "[t聊] 防篡改自检失败，拒绝启动" >&2; exit 1; }
fi

VENV="$PWD/build/runtime-venv"
PYTHON="${AGENT_HUB_PYTHON:-}"
if [[ -z "$PYTHON" ]]; then
  for candidate in "$HOME/.local/bin/python3.12" python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      resolved="$(command -v "$candidate")"
      if "$resolved" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
        PYTHON="$resolved"
        break
      fi
    fi
  done
fi
if [[ -z "$PYTHON" ]]; then
  echo "t聊安全运行时需要 Python 3.10+；请使用桌面 App 或安装 Python 3.12。" >&2
  exit 1
fi
if [[ -x "$VENV/bin/python" ]] && ! "$VENV/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
  rm -rf "$VENV"
fi
if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON" -m venv "$VENV"
fi
if ! "$VENV/bin/python" -c 'import fastapi, uvicorn' >/dev/null 2>&1; then
  "$VENV/bin/python" -m pip install --disable-pip-version-check --require-hashes -r requirements-runtime.lock
fi
if [[ -f agent-hub.pid ]] && kill -0 "$(cat agent-hub.pid)" 2>/dev/null; then
  echo "t聊 already running: $(cat agent-hub.pid)"
  exit 0
fi
ADMIN_HOST="${HUB_HOST:-127.0.0.1}"
AGENT_HOST="${HUB_AGENT_HOST:-auto}"
PORT="${HUB_PORT:-8765}"
export AGENT_HUB_ALLOW_LAN="${AGENT_HUB_ALLOW_LAN:-1}"
if command -v screen >/dev/null 2>&1; then
  screen -dmS agent-hub-local bash -lc "cd '$PWD' && exec '$VENV/bin/python' server.py --runtime asgi --host '$ADMIN_HOST' --agent-host '$AGENT_HOST' --port '$PORT' > agent-hub.log 2>&1"
  sleep 0.8
  lsof -tiTCP:"$PORT" -sTCP:LISTEN -n -P | head -n 1 > agent-hub.pid
else
  nohup "$VENV/bin/python" server.py --runtime asgi --host "$ADMIN_HOST" --agent-host "$AGENT_HOST" --port "$PORT" > agent-hub.log 2>&1 &
  echo "$!" > agent-hub.pid
fi
for _ in $(seq 1 50); do
  if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then break; fi
  sleep 0.1
done
TOKEN="$(tr -d '\\r\\n' < .agent_hub_token)"
BOOTSTRAP_JSON="$(curl -fsS -X POST "http://127.0.0.1:$PORT/api/session/bootstrap" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{}')"
CONSUME_PATH="$("$VENV/bin/python" -c 'import json,sys; print(json.load(sys.stdin)["consume_url"])' <<<"$BOOTSTRAP_JSON")"
echo "t聊 started: $(cat agent-hub.pid)"
echo "Log: $(pwd)/agent-hub.log"
echo "Admin URL: http://127.0.0.1:$PORT$CONSUME_PATH"
echo "Remote Agent plane: Tailscale or the current trusted private LAN interface; set AGENT_HUB_ALLOW_LAN=0 to disable LAN binding."
