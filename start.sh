#!/usr/bin/env bash
# One-click start for macOS / Linux: sets everything up the first time, then opens the dashboard.
set -e
cd "$(dirname "$0")"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/ and run this again."
  exit 1
fi

if [ ! -d .venv ]; then
  echo "First run: setting up (takes 1-3 minutes)..."
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
. .venv/bin/activate
if ! python -c "import shopstock, streamlit" >/dev/null 2>&1; then
  python -m pip install --upgrade pip >/dev/null
  python -m pip install -e . 
fi
[ -f .env ] || cp .env.example .env

echo ""
echo "  shop-stock-pilot is starting → http://localhost:8501"
echo "  (first time? click 'Load the demo store' or 'Add my data')"
echo "  Press Ctrl+C to stop."
echo ""
exec ssp dashboard
