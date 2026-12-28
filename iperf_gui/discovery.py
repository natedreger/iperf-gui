"""Finds computers to test against, two ways at once:

1. A UDP question that other copies of this app answer with their name.
2. A quick check of every local address for an open iperf3 port, which also
   finds plain iperf3 servers.

It covers private addresses on networks this computer belongs to and, if
Tailscale is running, the devices that are online in the user's tailnet."""

import ipaddress
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from .engine import child_env

BEACON_PORT = 52011
QUERY = b"IPERF-GUI?1"
MAX_HOSTS = 1024
TAILNET = ipaddress.ip_network("100.64.0.0/10")


@dataclass
class Peer:
    ip: str
    name: str = ""
    port: int = 5201
    serving: bool = True
    tailscale: bool = False

    def label(self) -> str:
        text = f"{self.name} ({self.ip})" if self.name else self.ip
        if self.tailscale:
            text += " via Tailscale"
        return text if self.serving else f"{text}: server not started"


def scan_targets(interfaces: list[tuple[str, int]]) -> list[str]:
    """Addresses to check, given this computer's (address, prefix length) pairs."""
    own = {ip for ip, _ in interfaces}
    out: dict[str, None] = {}
    for ip, prefix in interfaces:
        addr = ipaddress.ip_address(ip)
        if addr.version != 4 or not addr.is_private or addr.is_loopback or addr.is_link_local:
            continue
        # On very large networks look only at the nearest 256 addresses.
        net = ipaddress.ip_network(f"{ip}/{prefix if prefix >= 22 else 24}", strict=False)
        out.update((str(h), None) for h in net.hosts() if str(h) not in own)
    return list(out)[:MAX_HOSTS]


def parse_tailnet(status: str) -> dict[str, str]:
    """Address -> name of the other devices online, from `tailscale status --json`."""
    out = {}
    try:
        data = json.loads(status)
        if data.get("BackendState") != "Running":
            return {}
        for peer in (data.get("Peer") or {}).values():
            dns = peer.get("DNSName") or ""
            if not peer.get("Online") or dns.rstrip(".").endswith(".mullvad.ts.net"):
                continue                # Mullvad's public VPN servers aren't the user's devices
            name = dns.split(".")[0] or peer.get("HostName") or ""
            for ip in peer.get("TailscaleIPs") or []:
                if ":" not in ip and ipaddress.ip_address(ip) in TAILNET:
                    out[ip] = "".join(c for c in name[:64] if c.isprintable())
    except (ValueError, AttributeError, TypeError):
        pass
    return dict(list(out.items())[:MAX_HOSTS])


def tailnet_devices() -> dict[str, str]:
    """Empty when Tailscale isn't installed or isn't connected."""
    places = [shutil.which("tailscale"), "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
              os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")]
    program = next((p for p in places if p and os.path.isfile(p)), None)
    if not program:
        return {}
    try:
        # The variable makes the Mac app act as the command-line tool instead of opening.
        r = subprocess.run([program, "status", "--json"], capture_output=True, timeout=5,
                           stdin=subprocess.DEVNULL, env=dict(child_env(), TAILSCALE_BE_CLI="1"),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return parse_tailnet(r.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError):
        return {}


def _port_open(ip: str, port: int, timeout: float) -> bool:
    try:
        socket.create_connection((ip, port), timeout).close()
        return True
    except OSError:
        return False


def _check_ports(targets, port, found: queue.Queue, timeout=0.8, workers=128):
    todo = queue.SimpleQueue()
    for t in targets:
        todo.put(t)

    def work():
        while True:
            try:
                ip = todo.get_nowait()
            except queue.Empty:
                return
            if _port_open(ip, port, timeout):
                found.put(ip)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(workers, len(targets)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def _ask_apps(addresses, own, beacon_port, wait=1.5) -> dict[str, Peer]:
    peers = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.2)
        start = time.monotonic()
        # Ask more than once: Wi-Fi loses broadcasts, and a Tailscale connection
        # may need a moment to wake up.
        rounds = [0, wait / 4, wait / 2]
        while (elapsed := time.monotonic() - start) < wait:
            if rounds and elapsed >= rounds[0]:
                rounds.pop(0)
                for a in addresses:
                    try:
                        s.sendto(QUERY, (a, beacon_port))
                    except OSError:
                        pass
            try:
                data, (ip, _) = s.recvfrom(1024)
                info = json.loads(data)
                if info.get("app") != "iperf-gui" or ip in own:
                    continue
                name = "".join(c for c in str(info["name"])[:64] if c.isprintable())
                port = int(info["port"])
                if 0 < port < 65536:
                    peers[ip] = Peer(ip, name, port, info["serving"] is True)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    return peers


def _names(ips: list[str], wait=2.0) -> dict[str, str]:
    """Reverse lookups can hang for ages, so give up on slow ones."""
    names = {}

    def look(ip):
        try:
            names[ip] = socket.gethostbyaddr(ip)[0]
        except OSError:
            pass

    threads = [threading.Thread(target=look, args=(ip,), daemon=True) for ip in ips]
    for t in threads:
        t.start()
    deadline = time.monotonic() + wait
    for t in threads:
        t.join(max(0, deadline - time.monotonic()))
    return dict(names)


def scan(interfaces, broadcasts, port=5201, beacon_port=BEACON_PORT) -> list[Peer]:
    """Blocking; run it off the GUI thread. Takes two to ten seconds."""
    own = {ip for ip, _ in interfaces}
    tailnet = {ip: name for ip, name in tailnet_devices().items() if ip not in own}
    apps: dict[str, Peer] = {}
    found = queue.Queue()
    jobs = [threading.Thread(target=job, daemon=True) for job in (
        lambda: apps.update(_ask_apps([*broadcasts, *tailnet], own, beacon_port, 2.5 if tailnet else 1.5)),
        lambda: _check_ports(scan_targets(interfaces), port, found),
        # Devices in a tailnet can be far away, so give them longer.
        lambda: _check_ports(list(tailnet), port, found, timeout=2.5))]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    peers = dict(apps)
    plain = []
    while not found.empty():
        ip = found.get()
        if ip not in peers:
            plain.append(ip)
        elif not peers[ip].serving:     # a separate iperf3 server on that machine
            peers[ip].serving, peers[ip].port = True, port
    names = _names([ip for ip in plain if ip not in tailnet]) | tailnet
    for ip in plain:
        peers[ip] = Peer(ip, names.get(ip, ""), port)
    for ip in tailnet.keys() & peers.keys():
        peers[ip].tailscale = True
    return sorted(peers.values(), key=lambda p: (not p.serving, ipaddress.ip_address(p.ip)))


class Beacon:
    """Answers other copies of the app that are looking for computers."""

    def __init__(self, port=BEACON_PORT):
        self.serving, self.server_port = False, 5201
        self.sock = None
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind(("", port))
        except OSError:                 # a second copy is running; it will answer
            if self.sock:
                self.sock.close()
            self.sock = None
            return
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(64)
                asker = ipaddress.ip_address(addr[0])
                if data == QUERY and (asker.is_private or asker in TAILNET):
                    self.sock.sendto(json.dumps({
                        "app": "iperf-gui", "name": socket.gethostname(),
                        "port": self.server_port, "serving": self.serving}).encode(), addr)
            except ConnectionResetError:    # Windows reports a vanished asker here
                continue
            except OSError:
                return

    def close(self):
        if self.sock:
            self.sock.close()
