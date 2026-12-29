# Bundled software

iperf GUI's own code is under the MIT licence in `LICENSE.txt`. The apps also contain the software below, under its own
licences. The LGPL v3 is in `LICENSE-LGPL-3.txt`; it builds on the GPL v3, in `LICENSE-GPL-3.txt`.

- **iperf3** 3.22.2, © The Regents of the University of California. BSD licence, see
  `LICENSE-iperf3.txt`. Source: https://github.com/esnet/iperf
- **Windows builds only:** iperf3.exe compiled by https://github.com/ar51an/iperf3-win-builds, with
  `cygwin1.dll` from Cygwin (LGPL v3 with linking exception). Source: https://cygwin.com
- **Qt / PySide6** (LGPL v3). Source: https://code.qt.io
- **Python** (PSF licence). Source: https://www.python.org. Apps made by the `scripts/package_*.py` scripts use
  https://github.com/astral-sh/python-build-standalone
