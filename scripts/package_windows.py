"""Assembles a self-contained Windows app on a Linux machine. No Windows needed.

    pip install ziglang==0.17.1 lief PySide6-Essentials      (with Python 3.13)
    python scripts/package_windows.py [output folder]

The result is a zip holding "iperf GUI.exe" and a runtime folder with Python, Qt
and iperf3. Every download is pinned to a SHA-256. It isn't code-signed."""

import compileall
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import lief

from package_mac import ROOT, check_modules, checked, fetch
from fetch_iperf import WIN_SHA256, WIN_URL

PYTHON = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
          "cpython-3.13.18+20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
          "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932")
WHEELS = {
    "pyside6_essentials-6.11.3-cp310-abi3-win_amd64.whl":
        "ea61687d2c27f8cc7a851c259481be1001dbffa3bebacea4491d9905e7a5d0cf",
    "shiboken6-6.11.3-cp310-abi3-win_amd64.whl":
        "1d38919492d08417b7579ad077bc81110d05183d21eb21d66316bc556140a8a3",
}
QT = ("Core", "Gui", "Widgets", "Network")

LAUNCHER = r"""
#include <windows.h>
#include <wchar.h>
#include <io.h>
/* Runs the bundled Python inside this process, so Windows sees one normal app. */
static int fail(const wchar_t *text) {
    MessageBoxW(0, text, L"iperf GUI", MB_ICONERROR);
    return 1;
}
int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmd, int show) {
    static wchar_t home[32768], lib[32800];
    /* Don't use whatever console or pipe we were started from; messages go to the log. */
    DWORD std[] = {STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE};
    for (int i = 0; i < 3; i++) {
        if (_get_osfhandle(i) >= 0) _close(i);
        SetStdHandle(std[i], 0);
    }
    DWORD n = GetModuleFileNameW(0, home, 32700);
    if (!n || n >= 32700) return fail(L"The app's folder couldn't be found.");
    wcscpy(wcsrchr(home, L'\\'), L"\\runtime");
    wcscpy(lib, home);
    wcscat(lib, L"\\python313.dll");
    SetEnvironmentVariableW(L"PYTHONPATH", 0);
    SetEnvironmentVariableW(L"PYTHONHOME", home);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONSAFEPATH", L"1");
    SetEnvironmentVariableW(L"PYTHONDONTWRITEBYTECODE", L"1");
    HMODULE py = LoadLibraryExW(lib, 0, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!py) return fail(L"Part of the app is missing. Unzip the whole folder first, then open "
                         L"iperf GUI from inside it.");
    int (*run)(int, wchar_t **) = (int (*)(int, wchar_t **))(void *)GetProcAddress(py, "Py_Main");
    if (!run) return fail(L"The bundled Python is damaged.");
    wchar_t **args = calloc(__argc + 3, sizeof *args);
    args[0] = __wargv[0]; args[1] = L"-m"; args[2] = L"iperf_gui";
    for (int i = 1; i < __argc; i++) args[i + 2] = __wargv[i];
    int rc = run(__argc + 2, args);
    if (rc && __argc == 1)
        fail(L"iperf GUI stopped because of an error. Details are in iperf-gui-log.txt in your "
             L"temporary files folder (%TEMP%).");
    return rc;
}
"""
RESOURCES = """1 ICON "icon.ico"
1 VERSIONINFO FILEVERSION 0,1,0,0 PRODUCTVERSION 0,1,0,0
{ BLOCK "StringFileInfo" { BLOCK "040904b0" {
  VALUE "FileDescription", "iperf GUI" VALUE "ProductName", "iperf GUI" VALUE "ProductVersion", "0.1.0" } }
  BLOCK "VarFileInfo" { VALUE "Translation", 0x409, 1200 } }
"""


def python_tree(tmp, dest):
    with tarfile.open(tmp / "python.tgz") as t:
        t.extractall(tmp / "py", filter="data")
    src = tmp / "py" / "python"
    dest.mkdir(parents=True)
    for f in [*src.glob("python3*.dll"), *src.glob("vcruntime*.dll"), src / "LICENSE.txt"]:
        shutil.copy2(f, dest)
    shutil.copytree(src / "DLLs", dest / "DLLs",
                    ignore=shutil.ignore_patterns("_tkinter*", "tcl*", "tk*", "_test*", "*.ico", "*.pdb"))
    shutil.copytree(src / "Lib", dest / "Lib", ignore=shutil.ignore_patterns(
        "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages", "__pycache__"))


def qt_tree(tmp, site):
    full = tmp / "wheels"
    for name in WHEELS:
        with zipfile.ZipFile(tmp / name) as z:
            z.extractall(full)
    src, dst = full / "PySide6", site / "PySide6"
    dst.mkdir(parents=True)
    for f in [*(src / f"Qt6{m}.dll" for m in QT), *(src / f"Qt{m}.pyd" for m in QT), src / "pyside6.abi3.dll",
              *src.glob("msvcp140*.dll"), *src.glob("vcruntime140*.dll"), *src.glob("*.py")]:
        shutil.copy2(f, dst)
    shutil.copytree(src / "support", dst / "support", ignore=shutil.ignore_patterns("*.pyi"))
    for p in ("platforms/qwindows.dll", "platforms/qoffscreen.dll", "styles/qmodernwindowsstyle.dll",
              "tls/qschannelbackend.dll"):
        (dst / "plugins" / p).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "plugins" / p, dst / "plugins" / p)
    shutil.copytree(full / "shiboken6", site / "shiboken6",
                    ignore=shutil.ignore_patterns("include", "lib", "*.pyi", "*.lib",
                                                  "vcamp*", "vccorlib*", "vcomp*", "concrt*"))
    for f in full.glob("*.dist-info"):
        shutil.copytree(f, site / f.name, ignore=shutil.ignore_patterns("RECORD"))


def check(app):
    """Every library a program file needs must be in the app or part of Windows."""
    files = [p for p in app.rglob("*") if p.suffix.lower() in (".exe", ".dll", ".pyd")]
    ours = {p.name.lower() for p in files}
    windows = set("""advapi32 api-ms-win authz bcrypt bcryptprimitives comctl32 comdlg32 crypt32 cryptbase d3d11 d3d12
        d3d9 dbghelp dcomp dnsapi dwmapi dwrite dxgi gdi32 icuuc imm32 iphlpapi kernel32 mpr msvcrt ncrypt netapi32 ntdll ole32
        oleaut32 propsys psapi rpcrt4 secur32 setupapi shcore shell32 shlwapi ucrtbase user32 userenv uiautomationcore
        uxtheme version winhttp winmm winspool.drv ws2_32 wtsapi32 d2d1 powrprof""".split())
    outside, wrong = set(), []
    for f in files:
        pe = lief.PE.parse(str(f))
        if pe.header.machine != lief.PE.Header.MACHINE_TYPES.AMD64:
            wrong.append(f.name)
        for i in pe.imports:
            name = i.name.lower()
            if name not in ours and not name.startswith("api-ms-win") and name.removesuffix(".dll") not in windows:
                outside.add(f"{f.name} needs {i.name}")
    if outside or wrong:
        sys.exit("Broken app:\n" + "\n".join([*sorted(outside), *wrong]))
    print(f"{len(files)} program files checked: all 64-bit, all libraries found")


def main():
    if sys.version_info[:2] != (3, 13):
        sys.exit("Use Python 3.13, the version inside the app.")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist").resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        app = tmp / "iperf GUI"
        runtime = app / "runtime"
        site = runtime / "Lib" / "site-packages"
        fetch((tmp / "python.tgz", PYTHON))
        fetch((tmp / "iperf.zip", (WIN_URL, WIN_SHA256)))
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:",
                        "--platform", "win_amd64", "--python-version", "3.13", "-d", str(tmp),
                        "PySide6-Essentials==6.11.3", "shiboken6==6.11.3"], check=True)
        for name, digest in WHEELS.items():
            checked(tmp / name, digest)
        python_tree(tmp, runtime)
        qt_tree(tmp, site)
        shutil.copytree(ROOT / "iperf_gui", site / "iperf_gui", ignore=shutil.ignore_patterns("__pycache__"))
        (site / "vendor").mkdir()
        with zipfile.ZipFile(tmp / "iperf.zip") as z:
            for info in z.infolist():
                name = Path(info.filename).name
                if name.lower().endswith((".exe", ".dll")):
                    (site / "vendor" / name).write_bytes(z.read(info))
        for name in ("LICENSE.txt", "LICENSE-iperf3.txt", "LICENSE-LGPL-3.txt", "LICENSE-GPL-3.txt", "THIRD-PARTY.md"):
            shutil.copy2(ROOT / name, app)
        (tmp / "launcher.c").write_text("#include <stdlib.h>\n" + LAUNCHER)
        shutil.copy2(ROOT / "assets/icon.ico", tmp)
        (tmp / "app.rc").write_text(RESOURCES)
        subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu", "-municode", "-Os",
                        "-s", "-Wl,--subsystem,windows", "-o", str(app / "iperf GUI.exe"),
                        str(tmp / "launcher.c"), str(tmp / "app.rc"), "-luser32"], check=True, cwd=tmp)
        if not compileall.compile_dir(runtime / "Lib", quiet=2, workers=0, stripdir=str(app),
                                      invalidation_mode=compileall.py_compile.PycInvalidationMode.UNCHECKED_HASH):
            sys.exit("Some Python files didn't compile.")
        check(app)
        # Windows keeps many modules inside python313.dll, and has no use for these three.
        core = (runtime / "python313.dll").read_bytes()
        builtin = {n for n in sys.stdlib_module_names if b"\0" + n.encode() + b"\0" in core}
        check_modules(runtime / "Lib", runtime / "DLLs", ".pyd", builtin | {"grp", "fcntl", "_posixsubprocess"})
        target = out / "iperf-gui-windows.zip"
        target.unlink(missing_ok=True)
        subprocess.run(["zip", "-qr", str(target), app.name], cwd=tmp, check=True)
        print(target, f"{target.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
