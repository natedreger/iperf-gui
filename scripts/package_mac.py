"""Assembles "iperf GUI.app" for macOS on a Linux x86-64 machine. No Mac needed.

    pip install ziglang==0.17.1 lief PySide6-Essentials      (with Python 3.13)
    python scripts/package_mac.py [output folder]

The app holds its own Python, Qt and iperf3 and runs on Apple silicon and Intel
Macs. Every download is pinned to a SHA-256. It gets a local ("ad hoc")
signature, which Apple silicon requires, but it isn't notarized by Apple."""

import compileall
import hashlib
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lief

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from fetch_iperf import COMMIT, SOURCE, VERSION as IPERF_VERSION   # noqa: E402
from iperf_gui import __version__                                  # noqa: E402

PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18+20261215-{}-apple-darwin-install_only_stripped.tar.gz"
DOWNLOADS = {
    "py-aarch64.tgz": (PBS.format("aarch64"), "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8"),
    "py-x86_64.tgz": (PBS.format("x86_64"), "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0"),
    "rcodesign.tgz": ("https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F0.29.0/"
                      "apple-codesign-0.29.0-x86_64-unknown-linux-musl.tar.gz",
                      "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002"),
}
WHEELS = {      # PyPI file name -> SHA-256
    "pyside6_essentials-6.11.3-cp310-abi3-macosx_13_0_universal2.whl":
        "e153290e03ef5bae4b29c584db0193e14d291a21c32030f6953fe98879b3202c",
    "shiboken6-6.11.3-cp310-abi3-macosx_13_0_universal2.whl":
        "9287279112201e18a7820d29ce9dc4ceca4148c681f4189aff6f4cea652d43af",
}
QT = ("Core", "Gui", "Widgets", "Network", "DBus")
PLUGINS = ("platforms/libqcocoa.dylib", "platforms/libqoffscreen.dylib", "styles", "tls")
CPUS = {"x86_64": (0x01000007, 3), "aarch64": (0x0100000C, 0)}
MACHO = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")

LAUNCHER = r"""
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* Runs the bundled Python inside this process, so macOS sees one normal app. */
int main(int argc, char **argv) {
    char raw[PATH_MAX], exe[PATH_MAX], home[PATH_MAX + 64], lib[PATH_MAX + 128];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) || !realpath(raw, exe)) return 1;
    *strrchr(exe, '/') = 0;                 /* .../Contents/MacOS */
    *strrchr(exe, '/') = 0;                 /* .../Contents */
    snprintf(home, sizeof home, "%s/Resources/python", exe);
    snprintf(lib, sizeof lib, "%s/lib/libpython3.13.dylib", home);
    unsetenv("PYTHONPATH");
    setenv("PYTHONHOME", home, 1);
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONSAFEPATH", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);  /* writing inside the app breaks its signature */
    void *py = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    int (*run)(int, char **) = py ? (int (*)(int, char **))dlsym(py, "Py_BytesMain") : 0;
    if (!run) { fprintf(stderr, "%s\n", dlerror()); return 1; }
    char **args = calloc(argc + 3, sizeof *args);
    args[0] = argv[0]; args[1] = "-m"; args[2] = "iperf_gui";
    memcpy(args + 3, argv + 1, (argc - 1) * sizeof *args);
    return run(argc + 2, args);
}
"""


def checked(path, digest):
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        sys.exit(f"{path.name} doesn't match its expected checksum; not using it.")
    return path


def fetch(item):
    path, (url, digest) = item
    with urllib.request.urlopen(url, timeout=60) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)
    checked(path, digest)


def is_macho(p):
    if p.is_symlink() or not p.is_file():
        return False
    with open(p, "rb") as f:
        return f.read(4) in MACHO


def fat(slices: dict, out: Path):
    """Join single-CPU programs into one universal file."""
    align, pos = 14, 1 << 14
    header, body = struct.pack(">II", 0xCAFEBABE, len(slices)), []
    for arch, data in slices.items():
        header += struct.pack(">IIIII", *CPUS[arch], pos, len(data), align)
        body.append((pos, data))
        pos = (pos + len(data) + (1 << align) - 1) & ~((1 << align) - 1)
    with open(out, "wb") as f:
        f.write(header)
        for at, data in body:
            f.seek(at)
            f.write(data)
    out.chmod(0o755)


def zig(arch):
    return [sys.executable, "-m", "ziglang", "cc", "-target", f"{arch}-macos.13.0"]


def build_iperf(tmp, arch):
    src = tmp / f"iperf-{arch}"
    src.mkdir()

    def run(*cmd, **kw):
        subprocess.run(cmd, cwd=src, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    run("git", "init", "-q")
    run("git", "fetch", "-q", "--depth", "1", SOURCE, f"refs/tags/{IPERF_VERSION}")
    run("git", "checkout", "-q", COMMIT)    # fails if the tag no longer holds this commit
    cc = src / "cc.sh"
    cc.write_text('#!/bin/sh\nexec "%s" -m ziglang cc -target %s-macos.13.0 "$@"\n' % (sys.executable, arch))
    cc.chmod(0o755)
    tool = f"{sys.executable} -m ziglang "
    run("./configure", f"--host={arch}-apple-darwin", "--disable-shared", "--enable-static", "--without-openssl",
        "--without-sctp", env=dict(os.environ, CC=str(cc), AR=tool + "ar", RANLIB=tool + "ranlib"))
    run("make", "-j2", "-C", "src", "iperf3")
    return (src / "src" / "iperf3").read_bytes()


def python_tree(tmp, dest):
    trees = {}
    for arch in CPUS:
        with tarfile.open(tmp / f"py-{arch}.tgz") as t:
            t.extractall(tmp / arch, filter="tar")
        trees[arch] = tmp / arch / "python"
    lib = trees["aarch64"] / "lib"
    (dest / "lib").mkdir(parents=True)
    skip = shutil.ignore_patterns("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages",
                                  "__pycache__", "_tkinter*", "config-3*")
    shutil.copy2(lib / "libpython3.13.dylib", dest / "lib")
    shutil.copytree(lib / "python3.13", dest / "lib/python3.13", symlinks=True, ignore=skip)
    shutil.copy2(lib / "python3.13/LICENSE.txt", dest / "LICENSE.txt")
    for f in [p for p in dest.rglob("*") if is_macho(p)]:
        rel = f.relative_to(dest)
        fat({a: (trees[a] / rel).read_bytes() for a in CPUS}, f)


def qt_tree(tmp, site):
    full = tmp / "wheels"
    for name in WHEELS:
        with zipfile.ZipFile(tmp / name) as z:
            z.extractall(full)
    src, dst = full / "PySide6", site / "PySide6"
    (dst / "Qt/lib").mkdir(parents=True)
    keep = ["__init__.py", "_config.py", "_git_pyside_version.py", *(f"Qt{m}.abi3.so" for m in QT[:4])]
    for f in [*(src / k for k in keep), *src.glob("libpyside6.abi3*.dylib")]:
        shutil.copy2(f, dst)
    shutil.copytree(src / "support", dst / "support", ignore=shutil.ignore_patterns("*.pyi"))
    for m in QT:
        fw = dst / f"Qt/lib/Qt{m}.framework"
        shutil.copytree(src / f"Qt/lib/Qt{m}.framework/Versions/A", fw / "Versions/A",
                        ignore=shutil.ignore_patterns("Headers"))
        # Wheels can't hold links, but Apple's framework layout needs them.
        (fw / "Versions/Current").symlink_to("A")
        (fw / "Resources").symlink_to("Versions/Current/Resources")
        (fw / f"Qt{m}").symlink_to(f"Versions/Current/Qt{m}")
    for p in PLUGINS:
        s, d = src / "Qt/plugins" / p, dst / "Qt/plugins" / p
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(s, d) if s.is_dir() else shutil.copy2(s, d)
    shutil.copytree(full / "shiboken6", site / "shiboken6",
                    ignore=shutil.ignore_patterns("include", "lib", "*.pyi"))
    for f in full.glob("*.dist-info"):
        shutil.copytree(f, site / f.name, ignore=shutil.ignore_patterns("RECORD"))


def check(app):
    """Every program file must suit both kinds of Mac and find its libraries."""
    problems, count = [], 0
    for f in [p for p in app.rglob("*") if is_macho(p)]:
        count += 1
        binary = lief.MachO.parse(str(f))
        archs = {str(b.header.cpu_type).split(".")[-1] for b in binary}
        if archs != {"ARM64", "X86_64"}:
            problems.append(f"{f.name}: only {archs}")
        for b in binary:
            for l in b.libraries:
                name = l.name
                if name.startswith(("/usr/lib/", "/System/")) or l.command == lief.MachO.LoadCommand.TYPE.ID_DYLIB:
                    continue
                if name.startswith("@rpath/"):
                    options = [r.path + "/" + name[7:] for r in b.rpaths]
                else:
                    options = [name]
                paths = [Path(o.replace("@loader_path", str(f.parent))) for o in options]
                if not any(p.is_absolute() and app in p.resolve().parents and p.exists() for p in paths):
                    problems.append(f"{f.relative_to(app)} needs {name}")
    if problems:
        sys.exit("Broken app:\n" + "\n".join(sorted(set(problems))))
    print(f"{count} program files checked: all universal, all libraries found")


def check_modules(lib, dynload, suffix, builtin=()):
    """Load the app here and make sure each Python module it uses is in the bundle."""
    code = ("import sys, iperf_gui.app, runpy\n"
            "print(*(n for n, m in sys.modules.items() if (getattr(m, '__file__', '') or '').startswith('/')))")
    names = subprocess.check_output([sys.executable, "-c", code], cwd=ROOT, text=True,
                                    env=dict(os.environ, QT_QPA_PLATFORM="offscreen")).split()
    # Built into Python itself, or only used on Linux.
    local = {"_frozen_importlib", "_frozen_importlib_external", "os.path", "collections.abc", "sitecustomize"}
    missing = []
    for n in names:
        path, top = n.replace(".", "/"), n.split(".")[0]
        if n in local or n in builtin or not (top in sys.stdlib_module_names or top in ("PySide6", "shiboken6", "iperf_gui")):
            continue
        if not any(p.exists() for base in (lib, lib / "site-packages", dynload)
                   for p in (base / f"{path}.py", base / path / "__init__.py", base / f"{path}{suffix}",
                             base / f"{path}.abi3.so")):
            missing.append(n)
    if missing:
        sys.exit(f"Python modules missing from the app: {missing}")
    print(f"{len(names)} Python modules checked")


def main():
    if sys.version_info[:2] != (3, 13):
        sys.exit("Use Python 3.13, the version inside the app.")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist").resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t, ThreadPoolExecutor() as pool:
        tmp = Path(t)
        app = tmp / "iperf GUI.app"
        contents = app / "Contents"
        resources = contents / "Resources"
        (contents / "MacOS").mkdir(parents=True)
        iperf = {a: pool.submit(build_iperf, tmp, a) for a in CPUS}
        list(pool.map(fetch, [(tmp / n, v) for n, v in DOWNLOADS.items()]))
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:",
                        "--platform", "macosx_13_0_universal2", "--python-version", "3.13", "-d", str(tmp),
                        "PySide6-Essentials==6.11.3", "shiboken6==6.11.3"], check=True)
        for name, digest in WHEELS.items():
            checked(tmp / name, digest)

        python_tree(tmp, resources / "python")
        site = resources / "python/lib/python3.13/site-packages"
        site.mkdir()
        qt_tree(tmp, site)
        shutil.copytree(ROOT / "iperf_gui", site / "iperf_gui", ignore=shutil.ignore_patterns("__pycache__"))
        (site / "vendor").mkdir()
        fat({a: f.result() for a, f in iperf.items()}, site / "vendor/iperf3")
        for name in ("LICENSE.txt", "LICENSE-iperf3.txt", "LICENSE-LGPL-3.txt",
                     "LICENSE-GPL-3.txt", "THIRD-PARTY.md", "assets/icon.icns"):
            shutil.copy2(ROOT / name, resources)

        (tmp / "launcher.c").write_text(LAUNCHER)
        slices = {}
        for a in CPUS:
            subprocess.run([*zig(a), "-Os", "-o", str(tmp / f"launch-{a}"), str(tmp / "launcher.c")], check=True)
            slices[a] = (tmp / f"launch-{a}").read_bytes()
        fat(slices, contents / "MacOS/iperf-gui")
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleName": "iperf GUI", "CFBundleDisplayName": "iperf GUI",
            "CFBundleIdentifier": "io.github.iperf-gui", "CFBundleExecutable": "iperf-gui",
            "CFBundlePackageType": "APPL", "CFBundleIconFile": "icon.icns", "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleVersion": __version__, "CFBundleShortVersionString": __version__,
            "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True,
            "NSPrincipalClass": "NSApplication",
            "NSLocalNetworkUsageDescription":
                "Used to find and run speed tests with computers on your network."}))
        if not compileall.compile_dir(resources / "python/lib/python3.13", quiet=2, workers=0, stripdir=str(app),
                                      invalidation_mode=compileall.py_compile.PycInvalidationMode.UNCHECKED_HASH):
            sys.exit("Some Python files didn't compile.")

        check(app)
        stdlib = resources / "python/lib/python3.13"
        check_modules(stdlib, stdlib / "lib-dynload", ".cpython-313-darwin.so")
        with tarfile.open(tmp / "rcodesign.tgz") as tar:
            tar.extractall(tmp / "rc", filter="data")
        signer = next((tmp / "rc").rglob("rcodesign"))
        subprocess.run([signer, "sign", str(app)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        check(app)
        target = out / "iperf-gui-mac.zip"
        target.unlink(missing_ok=True)
        subprocess.run(["zip", "-qry", str(target), app.name], cwd=tmp, check=True)   # -y keeps links
        print(target, f"{target.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
