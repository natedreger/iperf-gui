"""Builds the Linux app on a 64-bit Linux machine.

    pip install PySide6-Essentials pyinstaller
    python scripts/fetch_iperf.py
    python scripts/package_linux.py [output folder]

A Linux program file can't hold an icon, so the archive also has the icon and a
small script that adds the app, with its icon, to the applications menu."""

import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ADD_TO_MENU = """#!/bin/sh
# Shows iperf GUI, with its icon, in your applications menu.
# The app stays in this folder; run this again if you move it.
set -e
here="$(cd "$(dirname "$0")" && pwd)"
menu="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$menu"
sed -e "s|^Exec=.*|Exec=\\"$here/iperf-gui\\"|" -e "s|^Icon=.*|Icon=$here/iperf-gui.png|" \\
    "$here/iperf-gui.desktop" > "$menu/iperf-gui.desktop"
echo "Done. Look for iperf GUI in your applications menu."
"""


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist").resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "ERROR",
                        "--distpath", str(tmp), "--workpath", str(tmp / "work"), "iperf-gui.spec"],
                       cwd=ROOT, check=True)
        folder = tmp / "tar" / "iperf-gui"
        folder.mkdir(parents=True)
        shutil.copy2(tmp / "iperf-gui", folder)
        shutil.copy2(ROOT / "iperf_gui/icon.png", folder / "iperf-gui.png")
        for name in ("assets/iperf-gui.desktop", "LICENSE.txt", "LICENSE-iperf3.txt",
                     "LICENSE-LGPL-3.txt", "LICENSE-GPL-3.txt", "THIRD-PARTY.md"):
            shutil.copy2(ROOT / name, folder)
        script = folder / "add-to-menu.sh"
        script.write_text(ADD_TO_MENU)
        script.chmod(0o755)
        target = out / "iperf-gui-linux-x64.tar.gz"
        with tarfile.open(target, "w:gz", compresslevel=1) as tar:
            tar.add(folder, "iperf-gui")
        print(target, f"{target.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
