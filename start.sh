#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  PYTHON=python
fi

if [ ! -x .venv/bin/python ] && [ ! -x .venv/Scripts/python.exe ]; then
  echo "Creating virtualenv…"
  rm -rf .venv
  if ! "$PYTHON" -m venv .venv; then
    echo "python -m venv failed (install python3-venv if you want an isolated env)."
    echo "Falling back to this interpreter + --user packages."
    rm -rf .venv
    "$PYTHON" -m pip install --user -r requirements.txt
    RUNPY=("$PYTHON")
  fi
fi

if [ -z "${RUNPY:-}" ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
  python -m pip install --upgrade pip >/dev/null
  python -m pip install -r requirements.txt
  RUNPY=(python)
fi

if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "Wrote .env from .env.example — add OPENROUTER_API_KEY before generating."
fi

HOST="${ATELIER_HOST:-127.0.0.1}"
PORT="${ATELIER_PORT:-8765}"
NO_BROWSER=()
if [ "${1:-}" = "--no-browser" ]; then
  NO_BROWSER=(--no-browser)
fi

echo "Starting Atelier at http://${HOST}:${PORT}/"
exec "${RUNPY[@]}" -m app serve --host "$HOST" --port "$PORT" "${NO_BROWSER[@]}"
