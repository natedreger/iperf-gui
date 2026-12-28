#!/bin/bash
# Builds "iperf GUI.app" on a Mac. In Terminal:  bash build_mac.sh
set -euo pipefail
cd "$(dirname "$0")"

[ "$(uname)" = Darwin ] || { echo "This script only works on a Mac."; exit 1; }
if ! xcode-select -p >/dev/null 2>&1; then
  xcode-select --install || true
  echo "Apple's command line tools are needed. Finish the installer that just opened, then run this again."
  exit 1
fi

# Apple's own python3 is too old, so look for a newer one first.
PY=""
for p in python3.13 python3.12 python3.11 python3.10 python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$p"; break
  fi
done
[ -n "$PY" ] || { echo "Python 3.10 or newer is needed. Get it from https://www.python.org/downloads/ and run this again."; exit 1; }

echo "1/4 Getting the build tools..."
"$PY" -m venv .venv-build
.venv-build/bin/python -m pip install -q PySide6-Essentials pyinstaller
echo "2/4 Building iperf3..."
.venv-build/bin/python scripts/fetch_iperf.py
echo "3/4 Building the app..."
.venv-build/bin/pyinstaller --noconfirm --log-level WARN iperf-gui.spec
echo "4/4 Checking the app..."
"dist/iperf GUI.app/Contents/MacOS/iperf-gui" --self-check
echo "Done: $PWD/dist/iperf GUI.app  (drag it into Applications)"
open dist
