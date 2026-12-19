#!/usr/bin/env bash
# Starts Outlet Insights. The first run creates a private Python environment and takes a few minutes.
set -euo pipefail
cd "$(dirname "$0")"

find_python() {
  for candidate in python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if ! .venv/bin/python -c '' >/dev/null 2>&1; then
  if ! PYTHON="$(find_python)"; then
    echo "Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and run this again."
    exit 1
  fi
  echo "Setting up for the first time. This takes a few minutes..."
  rm -rf .venv
  "$PYTHON" -m venv .venv
fi

# Install only when requirements.txt has changed since the last successful install.
if ! cmp -s requirements.txt .venv/installed-requirements.txt; then
  echo "Installing the required packages..."
  if ! .venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt; then
    echo "The packages could not be installed. Check your internet connection and run this again."
    exit 1
  fi
  cp requirements.txt .venv/installed-requirements.txt
fi

echo "Opening Outlet Insights in your browser. Keep this window open. Press Ctrl+C here to stop."
exec .venv/bin/python -m streamlit run app.py
