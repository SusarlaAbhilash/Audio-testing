#!/usr/bin/env bash
# AUDIO FUSION - first-time setup and start on macOS or Linux.
# Run from the repository folder:   ./scripts/start-local.sh
# Needs: Python 3.11+, Node.js 20+, FFmpeg and MKVToolNix
#   macOS:  brew install python ffmpeg mkvtoolnix node
#   Linux:  sudo apt install python3-venv ffmpeg mkvtoolnix nodejs npm
set -euo pipefail
cd "$(dirname "$0")/.."

missing=0
for tool in python3 ffmpeg ffprobe mkvmerge mkvextract; do
  if ! command -v "$tool" >/dev/null 2>&1 && [ ! -x "bin/$tool" ]; then
    echo "Missing: $tool (see the comment at the top of this script)"; missing=1
  fi
done
[ "$missing" = 0 ] || exit 1

[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt

if [ ! -f web/dist/index.html ]; then
  if command -v npm >/dev/null 2>&1; then (cd web && npm install && npm run build)
  else echo "Node.js not found: the web UI is not built."; fi
fi

( sleep 2; command -v open >/dev/null && open http://127.0.0.1:8765 || xdg-open http://127.0.0.1:8765 ) >/dev/null 2>&1 &
exec .venv/bin/fusion serve --port 8765
