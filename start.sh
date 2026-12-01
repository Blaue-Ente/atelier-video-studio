#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

# Kokoro (default TTS) does not install on Python 3.13+. Prefer 3.12.
python_version() {
  "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true
}

is_supported_python() {
  case "$1" in
    3.10|3.11|3.12) return 0 ;;
    *) return 1 ;;
  esac
}

pick_python() {
  local candidates=()
  if [ -n "${PYTHON:-}" ]; then
    candidates+=("$PYTHON")
  fi
  candidates+=(python3.12 python3.11 python3.10 python3 python)
  local seen=""
  local c v
  for c in "${candidates[@]}"; do
    [ -n "$c" ] || continue
    case " $seen " in
      *" $c "*) continue ;;
    esac
    seen="$seen $c"
    if ! command -v "$c" >/dev/null 2>&1 && [ ! -x "$c" ]; then
      continue
    fi
    v="$(python_version "$c")"
    if is_supported_python "$v"; then
      echo "$c"
      return 0
    fi
    if [ -n "$v" ]; then
      echo "Skipping $c ($v). Atelier needs Python 3.10–3.12 (Kokoro does not install on 3.13+)." >&2
    fi
  done
  return 1
}

PYTHON="$(pick_python || true)"
if [ -z "$PYTHON" ]; then
  echo "Python 3.12 is required (3.10 or 3.11 also work). Kokoro TTS does not install on 3.13+." >&2
  echo "Install Python 3.12 and re-run. Example: sudo apt install python3.12 python3.12-venv" >&2
  exit 1
fi
echo "Using $($PYTHON -c 'import sys; print(sys.executable + " " + sys.version.split()[0])')"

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
  VENV_PY=".venv/bin/python"
  if [ ! -x "$VENV_PY" ]; then
    VENV_PY=".venv/Scripts/python.exe"
  fi
  VENV_VER="$(python_version "$VENV_PY")"
  if ! is_supported_python "$VENV_VER"; then
    echo "Existing .venv is Python ${VENV_VER:-unknown}. Delete it and re-run with Python 3.12 (not 3.13+)." >&2
    exit 1
  fi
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
# First start on this machine: check the hardware and offer the best local tools (once).
"${RUNPY[@]}" -m app onboard --first-run || true

exec "${RUNPY[@]}" -m app serve --host "$HOST" --port "$PORT" "${NO_BROWSER[@]}"
