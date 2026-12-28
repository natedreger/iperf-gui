"""Everything about the iperf3 program itself: finding it, building its
command line, and turning its text output into events. No GUI code here."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 5201
EXE = "iperf3.exe" if sys.platform == "win32" else "iperf3"


# ---------------------------------------------------------------- finding it

def bundled_path() -> Path:
    # PyInstaller unpacks data files under sys._MEIPASS.
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / "vendor" / EXE


def find_iperf(custom: str = "") -> str | None:
    """A path chosen by the user wins, then the bundled copy, then the system's."""
    # Apps started from the macOS Finder don't get Homebrew's folders on PATH.
    extra = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]
    for path in [custom, str(bundled_path()), shutil.which("iperf3"),
                 *(f"{d}/iperf3" for d in extra)]:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def child_env() -> dict:
    """PyInstaller points LD_LIBRARY_PATH at our own libraries on Linux; a
    system iperf3 must not pick those up."""
    env = dict(os.environ, LC_ALL="C")
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        env.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    return env


@dataclass(frozen=True)
class Engine:
    path: str
    version: str
    help: str = ""

    def supports(self, flag: str) -> bool:
        return flag in self.help


def probe(path: str) -> Engine | None:
    """Ask the program for its version and options. None if it isn't iperf3."""
    def run(arg):
        r = subprocess.run([path, arg], capture_output=True, text=True, timeout=10,
                           env=child_env(), stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout + r.stderr
    try:
        m = re.search(r"iperf (3\.\S+)", run("--version"))
        return Engine(path, m.group(1), run("--help")) if m else None
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


# -------------------------------------------------------------- command line

# These would change the output we have to read, or the mode we're running in.
RESERVED = {"-c", "--client", "-s", "--server", "-J", "--json", "--json-stream",
            "-D", "--daemon", "--logfile", "-f", "--format", "-i", "--interval",
            "-T", "--title", "-p", "--port", "--timestamps", "-V", "--verbose"}


@dataclass
class TestConfig:
    host: str
    port: int = DEFAULT_PORT
    udp: bool = False
    direction: str = "up"           # up | down | both
    seconds: int = 10
    streams: int = 1
    mbps: int = 0                   # per connection, 0 = unlimited
    omit: int = 0
    extra: str = ""
    __test__ = False                # the name is not a pytest class


def _common(engine: Engine, port: int) -> list[str]:
    args = ["-p", str(port), "-f", "k", "-i", "1"]
    if engine.supports("--forceflush"):
        args.append("--forceflush")
    return args


def client_args(cfg: TestConfig, engine: Engine) -> list[str]:
    host = cfg.host.strip()
    if not host:
        raise ValueError("Enter the address of the computer running the iperf3 server.")
    if host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError(f"“{host}” is not a valid host name or IP address.")
    args = ["-c", host, *_common(engine, cfg.port), "-t", str(cfg.seconds)]
    if engine.supports("--connect-timeout"):
        args += ["--connect-timeout", "5000"]
    if cfg.udp:
        args.append("-u")
    if cfg.udp or cfg.mbps:         # iperf3's own UDP default is only 1 Mbit/s
        args += ["-b", f"{cfg.mbps}M" if cfg.mbps else "0"]
    if cfg.streams > 1:
        args += ["-P", str(cfg.streams)]
    if cfg.omit:
        args += ["-O", str(cfg.omit)]
    if cfg.direction == "down":
        args.append("-R")
    elif cfg.direction == "both":
        if not engine.supports("--bidir"):
            raise ValueError(f"iperf3 {engine.version} can't test both directions at once. "
                             "Version 3.7 or newer is needed.")
        args.append("--bidir")
    try:
        extra = shlex.split(cfg.extra)
    except ValueError as e:
        raise ValueError(f"Extra options: {e}.") from None
    for a in extra:
        name = a.split("=")[0]
        short = name[:2] if re.match(r"-[a-zA-Z]", name) else name
        if name in RESERVED or short in RESERVED:
            raise ValueError(f"Extra options: {name} is controlled by the app and can't be used here.")
    return args + extra


def server_args(port: int, engine: Engine) -> list[str]:
    json_stream = ["--json-stream"] if engine.supports("--json-stream") else []
    return ["-s", *_common(engine, port), *json_stream]


# ------------------------------------------------------------ reading output

@dataclass
class TestStarted:
    peer: str


@dataclass
class Sample:
    """One second of traffic. direction is 'tx' or 'rx', seen from this machine."""
    direction: str
    time: float
    bps: float
    bytes: float
    retransmits: int | None = None
    jitter_ms: float | None = None
    loss_pct: float | None = None


@dataclass
class Final(Sample):
    """End-of-test average. measured_by is 'sender' or 'receiver'."""
    measured_by: str = "receiver"


@dataclass
class ServerReady:
    pass


@dataclass
class Error:
    message: str


_ROW = re.compile(
    r"^\[\s*(?P<id>SUM|\d+)\](?:\[(?P<role>TX|RX)-[CS]\])?\s+"
    r"(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"(?P<amount>[\d.]+) (?P<aunit>[KMGT]?)Bytes\s+"
    r"(?P<rate>[\d.]+) (?P<runit>[KMGT]?)bits/sec(?P<rest>.*)$")
_LOSS = re.compile(r"([\d.]+) ms\s+(-?\d+)/(-?\d+) \(([-\d.e+]+|-?nan)%\)")
_RETR = re.compile(r"^\s+(\d+)(?:\s+[\d.]+ [KMGT]?Bytes)?\s*(?:sender)?\s*$")
_POW = {"": 0, "K": 1, "M": 2, "G": 3, "T": 4}


class Parser:
    """Feed it lines, get events back. `reverse` says which way a client's
    traffic flows; a server works that out from the column headings."""

    def __init__(self, server: bool = False, udp: bool = False, reverse: bool = False):
        self.server, self.udp = server, udp
        self.default_dir = "rx" if reverse or server else "tx"
        self._reset()

    def _reset(self):
        self.streams = 0

    def feed(self, line: str) -> list:
        line = line.rstrip()
        if m := re.match(r"(?:.*: )?error - (.*)", line):
            # Our own network scan (or any port check) connects and hangs up.
            return [] if "receive cookie" in m[1] else [Error(m[1])]
        if line.startswith("Server listening"):
            return [ServerReady()]
        if m := re.match(r"Accepted connection from (.+), port \d+", line):
            self._reset()
            return [TestStarted(m[1])]
        if re.match(r"\[\s*\d+\] local .* connected to ", line):
            self.streams += 1
            return []
        if line.startswith("[ ID]"):
            if self.server and "[Role]" not in line and "Interval" in line:
                self.udp = "Datagrams" in line
                sending = "Retr" in line or "Total Datagrams" in line and "Jitter" not in line
                self.default_dir = "tx" if sending else "rx"
            return []
        m = _ROW.match(line)
        if not m or "(omitted)" in line:
            return []
        # With parallel connections only the [SUM] rows matter.
        per_direction = self.streams / (2 if m["role"] else 1)
        if per_direction > 1 and m["id"] != "SUM":
            return []

        start, end, rest = float(m["start"]), float(m["end"]), m["rest"]
        by = next((w for w in ("sender", "receiver") if rest.rstrip().endswith(w)), None)
        if not by and start == 0 and end > 1.9:
            by = "receiver"         # old versions leave the word off for UDP
        if not by and end - start < 0.25:
            return []               # the leftover sliver after the last second

        direction = m["role"].lower() if m["role"] else self.default_dir
        if self.server and by and not m["role"]:
            # A server only reports its own side, so this is certain.
            direction = "tx" if by == "sender" else "rx"
        values = dict(direction=direction, time=end,
                      bps=float(m["rate"]) * 1000 ** _POW[m["runit"]],
                      bytes=float(m["amount"]) * 1024 ** _POW[m["aunit"]])
        if loss := _LOSS.search(rest):
            values["jitter_ms"] = float(loss[1])
            total = int(loss[3])
            values["loss_pct"] = 100 * max(0, int(loss[2])) / total if total > 0 else 0.0
        elif not self.udp and (retr := _RETR.match(rest)):
            values["retransmits"] = int(retr[1])
        return [Final(**values, measured_by=by) if by else Sample(**values)]


class JsonParser:
    """Reads a server's --json-stream output. Unlike the text, it says outright
    whether this computer is sending or receiving."""

    def __init__(self):
        self.directions = {}            # name of a total -> 'tx' or 'rx'
        self.testing = False

    def feed(self, line: str) -> list:
        try:
            message = json.loads(line)
            kind, data = message["event"], message["data"]
            if kind == "start":
                self.directions, self.testing = {}, True
                return [TestStarted(data["accepted_connection"]["host"])]
            if kind == "error":
                return [] if "receive cookie" in data else [Error(str(data))]
            if kind == "interval":
                return self._interval(data)
            if kind == "end" and self.testing:      # also sent when the server itself quits
                self.testing = False
                return [*self._end(data), ServerReady()]
        except (ValueError, KeyError, TypeError):
            pass                        # warnings are plain text
        return []

    @staticmethod
    def _values(total, direction):
        return dict(direction=direction, time=total["end"], bps=total["bits_per_second"], bytes=total["bytes"],
                    retransmits=total.get("retransmits"),
                    jitter_ms=total.get("jitter_ms") if direction == "rx" else None,
                    loss_pct=total.get("lost_percent") if direction == "rx" else None)

    def _interval(self, data):
        out = []
        for name in ("sum", "sum_bidir_reverse"):
            total = data.get(name)
            if total and not total.get("omitted") and total["seconds"] >= 0.25:
                self.directions[name] = "tx" if total["sender"] else "rx"
                out.append(Sample(**self._values(total, self.directions[name])))
        return out

    def _end(self, data):
        out = []
        for name, direction in self.directions.items():
            side = "sent" if direction == "tx" else "received"
            total = data.get(name.replace("sum", f"sum_{side}", 1))
            if total and total["bytes"]:
                out.append(Final(**self._values(total, direction),
                                 measured_by="sender" if direction == "tx" else "receiver"))
        self.directions = {}
        return out

    @staticmethod
    def describe(line: str) -> list[str]:
        """The same line as readable text for the log."""
        try:
            message = json.loads(line)
            kind, data = message["event"], message["data"]
            if kind == "start":
                t = data["test_start"]
                way = "both directions" if t.get("bidir") else "sending" if t["reverse"] else "receiving"
                return [f"Test with {data['accepted_connection']['host']}: {t['protocol']}, "
                        f"{t['num_streams']} connection(s), {way}"]
            if kind == "error":
                return [] if "receive cookie" in data else [f"Error: {data}"]
            if kind == "end":
                return ["Test ended."] if data.get("streams") else []
            out = []
            for name in ("sum", "sum_bidir_reverse"):
                if t := data.get(name):
                    text = (f"{t['start']:7.2f}-{t['end']:.2f} s  {'sent' if t['sender'] else 'received':8}  "
                            f"{fmt_bytes(t['bytes']):>10}  {' '.join(fmt_rate(t['bits_per_second'])):>12}")
                    if "lost_packets" in t:
                        text += f"  lost {t['lost_packets']}/{t['packets']}"
                    out.append(text + ("  (skipped)" if t.get("omitted") else ""))
            return out
        except (ValueError, KeyError, TypeError):
            return [line]


def explain(error: str, host: str = "", port: int = DEFAULT_PORT) -> str:
    """Plain-language version of iperf3's common errors."""
    e = error.lower()
    where = f"{host}:{port}" if host else f"port {port}"
    if "connection refused" in e:
        return f"Nothing is listening on {where}. Start the iperf3 server on that computer first."
    if "busy" in e:
        return "The server is busy with another test. Try again in a moment."
    if "timed out" in e or "timeout" in e:
        return f"No answer from {where}. Check the address, and that a firewall isn't blocking the port."
    if "no route" in e or "unreachable" in e:
        return f"{host or 'That address'} can't be reached from this network."
    if "address already in use" in e or "address in use" in e:
        return f"Port {port} is already in use. Another iperf3 server may be running."
    if "resolve" in e or "name or service" in e or "nodename" in e or "getaddrinfo" in e:
        return f"Couldn't find a computer called “{host}”."
    return error


# ---------------------------------------------------------------- formatting

def fmt_rate(bps: float) -> tuple[str, str]:
    for limit, unit in ((1e9, "Gbit/s"), (1e6, "Mbit/s"), (1e3, "Kbit/s")):
        if bps >= limit:
            v = bps / limit
            return (f"{v:.0f}" if v >= 100 else f"{v:.1f}" if v >= 10 else f"{v:.2f}"), unit
    return f"{bps:.0f}", "bit/s"


def fmt_bytes(n: float) -> str:
    for p, unit in ((4, "TB"), (3, "GB"), (2, "MB"), (1, "KB")):
        if n >= 1024 ** p:
            return f"{n / 1024 ** p:.2f} {unit}"
    return f"{n:.0f} B"
