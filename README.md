<img src="iperf_gui/icon.png" width="96" alt="">

# iperf GUI

A desktop app for measuring network speed with iperf3, on Windows, macOS and Linux.
iperf3 is built in, so there is nothing else to install.

## Download and first start

Get the app for your system from [Releases](https://github.com/natedreger/iperf-gui/releases) and unpack it.

The apps aren't signed with a paid certificate, and the Mac app isn't notarized by Apple. Windows and macOS may
therefore block the app or warn you the first time you open it. If you downloaded it from the Releases page above and
want to go ahead:

- **Windows:** in the "Windows protected your PC" message, choose **More info → Run anyway**.
- **macOS:** try to open the app once and close the message. Then go to **System Settings → Privacy & Security**, scroll
  down and choose **Open Anyway**.
- **Linux:** there is normally no warning. Run `iperf-gui` from the unpacked folder.

Work or school computers may not allow this.

## Using it

1. Open the app on **both** computers.
2. On one, press **Scan network**, pick the other from the list, and press **Start test**.

The app starts its server when it opens, so either computer can test against the other, even at the same time.
To change that, untick **Start server when the app opens** on the **Server** tab.

The other side can also be any ordinary iperf3 server (`iperf3 -s`), and you can type an address by hand.
Finished tests are kept in the **History** tab and can be exported as CSV.

### What the scan finds

- Computers running this app, with their names, even if their server isn't started yet.
- Any iperf3 server listening on the port shown in the form.

If Tailscale is connected on this computer, devices that are online in your tailnet are checked too and are
marked "via Tailscale". Your tailnet's access rules must allow the ports below.

Beyond that it only looks at private networks this computer is on. On networks larger than 1,024 addresses it checks
the nearest 256. The app answers scans on UDP port 52011 and tests use port 5201 (TCP and UDP); allow
both if a firewall asks. Guest Wi-Fi often stops devices from seeing each other.

iperf3 on Windows can only handle one UDP stream at a time, so for UDP tests involving a Windows computer use
1 connection and test upload and download separately. TCP has no such limit.

iperf3 servers have no password here, so anyone on your network can run tests against
a computer while its server is on. Stop the server or close the app when you don't want that.

While the app is open, it also tells other devices on your network or tailnet that ask your computer's name and whether
its server is running. That is how the scan shows names.

## Running from source

Needs Python 3.10+. macOS and Linux also need git and a C compiler (`xcode-select --install` on a Mac).

    python run.py

## Building the Linux app

`scripts/package_linux.py` makes a `.tar.gz` with the app. After unpacking it, run `add-to-menu.sh` if you
want the app and its icon in your applications menu.

## Building the Windows app

`scripts/package_windows.py` assembles a self-contained Windows 10/11 (64-bit) app on a Linux machine, with
Python, Qt and iperf3 inside. If it fails to start, look in `%TEMP%\iperf-gui-log.txt`.

## Building the Mac app

`scripts/package_mac.py` assembles a complete app on a Linux machine, for both Apple silicon and Intel
Macs, with Python, Qt and iperf3 inside.

Or build it on a Mac with Python 3.10+ ([python.org](https://www.python.org/downloads/)), in Terminal:

    bash build_mac.sh

The app appears in `dist`. That one suits only the kind of Mac it was built on (Apple silicon or Intel).

## Building apps to share

`.github/workflows/build.yml` runs the tests on Windows, macOS and Linux, builds the three apps, and starts each
one on its own system. The apps are under **Actions → latest run → Artifacts**. To build with PyInstaller for
the system you're on instead:

    pip install PySide6-Essentials pyinstaller
    python scripts/fetch_iperf.py
    pyinstaller iperf-gui.spec

The icon is drawn by `scripts/make_icons.py`.

Tests: `pip install pytest`, then `python -m pytest`.

## Licence

MIT, see `LICENSE.txt`. The bundled software has its own licences, listed in `THIRD-PARTY.md`.
