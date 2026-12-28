"""Run the app from source: python run.py
The first run sets up a private environment in .venv and fetches iperf3."""
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WIN = sys.platform == "win32"
PY = ROOT / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")
READY = ROOT / ".venv" / "ready"

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 or newer is needed.")
if not READY.exists():
    print("Setting up (first run only)...")
    venv.create(ROOT / ".venv", with_pip=True)
    subprocess.run([PY, "-m", "pip", "install", "-q", "PySide6-Essentials>=6.6"], check=True)
    READY.touch()
if not (ROOT / "vendor" / ("iperf3.exe" if WIN else "iperf3")).exists():
    if subprocess.run([PY, ROOT / "scripts" / "fetch_iperf.py"]).returncode:
        print("Couldn't prepare the built-in iperf3; the app will use an installed copy if there is one.")
sys.exit(subprocess.run([PY, "-m", "iperf_gui", *sys.argv[1:]], cwd=ROOT).returncode)
