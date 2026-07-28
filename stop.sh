#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -f agent-hub.pid ]]; then
  echo "No pid file."
  exit 0
fi
pid="$(cat agent-hub.pid)"
if kill -0 "$pid" 2>/dev/null; then
  kill "$pid"
  echo "Stopped t聊: $pid"
else
  echo "Process not running: $pid"
fi
rm -f agent-hub.pid
