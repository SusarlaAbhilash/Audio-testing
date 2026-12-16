#!/usr/bin/env bash
# AUDIO FUSION - stop the server started by start.sh (Linux / macOS).
#   ./scripts/stop.sh [port] [--force]   asks first if jobs are still running, unless --force
set -uo pipefail
cd "$(dirname "$0")/.."
PORT=8765; FORCE=0
for a in "$@"; do case "$a" in --force) FORCE=1 ;; *) PORT="$a" ;; esac; done
URL="http://127.0.0.1:$PORT"

if [ "$FORCE" = 0 ]; then
  busy=$(curl -fsS -m 3 "$URL/api/v1/jobs" 2>/dev/null | python3 -c 'import json,sys
try: print("\n".join("  - "+j["title"] for j in json.load(sys.stdin) if j.get("status") in ("running","queued")))
except Exception: pass' || true)
  if [ -n "$busy" ]; then
    echo "Jobs still running or queued:"; echo "$busy"
    read -r -p "Stop anyway? They can be restarted later (y/N) " ans
    case "$ans" in y|Y*) ;; *) echo "Not stopped."; exit 0 ;; esac
  fi
fi

pid=""
[ -f jobs/server.pid ] && pid=$(cat jobs/server.pid)
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
  pid=$(lsof -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true)
fi
if [ -z "$pid" ]; then echo "AUDIO FUSION is not running."; rm -f jobs/server.pid; exit 0; fi

pkill -TERM -P "$pid" 2>/dev/null   # FFmpeg and other programs it started
kill -TERM "$pid" 2>/dev/null
for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
kill -0 "$pid" 2>/dev/null && { pkill -KILL -P "$pid" 2>/dev/null; kill -KILL "$pid" 2>/dev/null; }
rm -f jobs/server.pid
echo "AUDIO FUSION stopped."
