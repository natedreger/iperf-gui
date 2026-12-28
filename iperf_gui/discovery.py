"""Finds computers to test against on the local network, two ways at once:

1. A UDP broadcast that other copies of this app answer with their name.
2. A quick check of every local address for an open iperf3 port, which also
   finds plain iperf3 servers.

Only private addresses on networks this computer belongs to are checked."""

import ipaddress
import json
import queue
import socket
import threading
import time
from dataclasses import dataclass

BEACON_PORT = 52011
QUERY = b"IPERF-GUI?1"
MAX_HOSTS = 1024


@dataclass
class Peer:
    ip: str
    name: str = ""
    port: int = 5201
    serving: bool = True

    def label(self) -> str:
        text = f"{self.name} ({self.ip})" if self.name else self.ip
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


def _ask_apps(broadcasts, own, beacon_port, wait=1.5) -> dict[str, Peer]:
    peers = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.2)
        deadline = time.monotonic() + wait
        for _ in range(2):          # broadcasts can get lost, especially on Wi-Fi
            for b in broadcasts:
                try:
                    s.sendto(QUERY, (b, beacon_port))
                except OSError:
                    pass
        while time.monotonic() < deadline:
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
    """Blocking; run it off the GUI thread. Takes two to eight seconds."""
    own = {ip for ip, _ in interfaces}
    apps: dict[str, Peer] = {}
    asker = threading.Thread(
        target=lambda: apps.update(_ask_apps(broadcasts, own, beacon_port)), daemon=True)
    asker.start()
    found = queue.Queue()
    _check_ports(scan_targets(interfaces), port, found)
    asker.join()
    peers = dict(apps)
    plain = []
    while not found.empty():
        ip = found.get()
        if ip not in peers:
            plain.append(ip)
        elif not peers[ip].serving:     # a separate iperf3 server on that machine
            peers[ip].serving, peers[ip].port = True, port
    names = _names(plain)
    for ip in plain:
        peers[ip] = Peer(ip, names.get(ip, ""), port)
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
                if data == QUERY and ipaddress.ip_address(addr[0]).is_private:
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
