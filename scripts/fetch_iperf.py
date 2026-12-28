"""Puts a copy of iperf3 in vendor/ so the app can bundle it.

Windows: downloads a prebuilt copy and checks it against a pinned SHA-256.
macOS and Linux: compiles the official source at a pinned commit
(needs git, make and a C compiler)."""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.22.2"
COMMIT = "ab79e91524349878e0aae209be436606a4676aa4"
SOURCE = "https://github.com/esnet/iperf"
WIN_URL = ("https://github.com/ar51an/iperf3-win-builds/releases/download/"
           f"{VERSION}/iperf-{VERSION}-win64.zip")
WIN_SHA256 = "9f72d0526ce9c8768a3ec5b3fc2e6ed4ec2a45412c5522a9e267941d429c25af"
VENDOR = Path(__file__).resolve().parent.parent / "vendor"


def windows():
    data = urllib.request.urlopen(WIN_URL, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != WIN_SHA256:
        sys.exit("The iperf3 download doesn't match its expected checksum; not using it.")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = Path(info.filename).name
            if name.lower().endswith((".exe", ".dll")):
                (VENDOR / name).write_bytes(z.read(info))


def unix():
    with tempfile.TemporaryDirectory() as tmp:
        def run(*cmd):
            subprocess.run(cmd, cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        run("git", "init", "-q")
        run("git", "fetch", "-q", "--depth", "1", SOURCE, f"refs/tags/{VERSION}")
        head = subprocess.check_output(["git", "rev-parse", "FETCH_HEAD^{commit}"], cwd=tmp, text=True).strip()
        if head != COMMIT:
            sys.exit(f"iperf3 {VERSION} is no longer the expected commit; not using it.")
        run("git", "checkout", "-q", COMMIT)
        # Static and without OpenSSL/SCTP: one self-contained file.
        run("./configure", "--disable-shared", "--enable-static", "--without-openssl", "--without-sctp")
        run("make", f"-j{os.cpu_count() or 2}")
        run("strip", "src/iperf3")
        shutil.copy2(Path(tmp, "src", "iperf3"), VENDOR / "iperf3")


if __name__ == "__main__":
    VENDOR.mkdir(exist_ok=True)
    windows() if sys.platform == "win32" else unix()
    exe = VENDOR / ("iperf3.exe" if sys.platform == "win32" else "iperf3")
    print(subprocess.check_output([str(exe), "--version"], text=True).splitlines()[0], "->", exe)
