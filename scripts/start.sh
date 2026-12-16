#!/usr/bin/env bash
# AUDIO FUSION - start in the background (Linux / macOS).
#   ./scripts/start.sh [port]        default port 8765; logs in jobs/server.log
# Needs python3 (3.11+), ffmpeg, mkvmerge and npm. Creates .venv on first run, reinstalls Python packages
# when a requirements file changed, and rebuilds the web app when its source changed (e.g. after git pull).
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${1:-8765}"
URL="http://127.0.0.1:$PORT"
mkdir -p jobs

up() { curl -fsS -m 2 "$URL/api/v1/health" >/dev/null 2>&1; }

if up; then echo "AUDIO FUSION is already running at $URL"; exit 0; fi

for t in python3 ffmpeg mkvmerge npm curl; do
  command -v "$t" >/dev/null || { echo "Missing: $t. Install it first (see README)."; exit 1; }
done

if [ ! -x .venv/bin/fusion ]; then
  echo "First start: creating the Python environment..."
  python3 -m venv .venv
  .venv/bin/python -m pip install -q --upgrade pip
  rm -f .venv/.audio-fusion-installed
fi
if [ ! -f .venv/.audio-fusion-installed ] || [ -n "$(find requirements*.txt pyproject.toml -newer .venv/.audio-fusion-installed 2>/dev/null)" ]; then
  echo "Installing Python packages..."
  .venv/bin/python -m pip install -q -r requirements.txt
  touch .venv/.audio-fusion-installed
fi

if [ ! -f web/dist/index.html ] || [ -n "$(find web/src web/index.html web/package.json -newer web/dist/index.html 2>/dev/null | head -1)" ]; then
  echo "Building the web app..."
  (cd web && { [ -d node_modules ] && [ ! package-lock.json -nt node_modules ] || npm ci --no-audit --no-fund; } && npm run build)
fi

echo "Starting AUDIO FUSION..."
nohup .venv/bin/fusion serve --port "$PORT" > jobs/server.log 2>&1 &
echo $! > jobs/server.pid
for _ in $(seq 1 60); do
  if up; then
    echo "AUDIO FUSION is running at $URL  (stop it with ./scripts/stop.sh)"
    if command -v open >/dev/null && [ "$(uname)" = Darwin ]; then open "$URL"; elif command -v xdg-open >/dev/null && [ -n "${DISPLAY:-}" ]; then xdg-open "$URL" >/dev/null 2>&1 || true; fi
    exit 0
  fi
  kill -0 "$(cat jobs/server.pid)" 2>/dev/null || break
  sleep 0.5
done
echo "AUDIO FUSION did not start. Last lines of jobs/server.log:"; tail -20 jobs/server.log; exit 1
