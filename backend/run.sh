#!/bin/bash
# Start the analysis backend on 127.0.0.1 (never exposed to the network).
# The desktop app runs this automatically; run it yourself during development.
set -euo pipefail
cd "$(dirname "$0")"
# GUI apps don't inherit your shell PATH: include the usual install locations for uv.
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ ! -x .venv/bin/python ]; then
  if command -v uv >/dev/null 2>&1; then
    uv sync --python 3.12
  else
    echo "uv is required to create the Python environment: https://docs.astral.sh/uv/" >&2
    exit 1
  fi
fi

PORT="${TIA_PORT:-8000}"
if [ "${TIA_LOG_TO_FILE:-0}" = "1" ]; then
  mkdir -p data
  exec .venv/bin/python -m uvicorn tia.main:app --host 127.0.0.1 --port "$PORT" >> data/backend.log 2>&1
fi
exec .venv/bin/python -m uvicorn tia.main:app --host 127.0.0.1 --port "$PORT"
