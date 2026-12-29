# Build with: pyinstaller iperf-gui.spec   (after scripts/fetch_iperf.py)
import sys
from pathlib import Path

vendor = [(str(p), "vendor") for p in Path("vendor").iterdir()]
if not any(Path(p).stem == "iperf3" for p, _ in vendor):
    raise SystemExit("Run scripts/fetch_iperf.py first.")
a = Analysis(["iperf_gui/__main__.py"], pathex=["."],
             datas=vendor + [("iperf_gui/icon.png", "iperf_gui"), ("THIRD-PARTY.md", ".")]
             + [(str(p), ".") for p in Path(".").glob("LICENSE*.txt")])
pyz = PYZ(a.pure)
if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, exclude_binaries=True, name="iperf-gui", console=False)
    app = BUNDLE(COLLECT(exe, a.binaries, a.datas, name="iperf-gui"),
                 name="iperf GUI.app", icon="assets/icon.icns", bundle_identifier="io.github.iperf-gui",
                 info_plist={"NSHighResolutionCapable": True,
                             "NSLocalNetworkUsageDescription":
                             "Used to find and run speed tests with computers on your network."})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="iperf-gui", console=False,
              icon="assets/icon.ico" if sys.platform == "win32" else None)
