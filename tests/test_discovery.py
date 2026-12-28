import socket

from iperf_gui import discovery
from iperf_gui.discovery import Beacon, scan_targets


def test_targets_stay_on_private_local_networks():
    t = scan_targets([("192.168.1.10", 24)])
    assert len(t) == 253 and "192.168.1.10" not in t
    assert scan_targets([("8.8.8.8", 24), ("127.0.0.1", 8), ("169.254.1.1", 16)]) == []
    assert all(ip.startswith("10.1.2.") for ip in scan_targets([("10.1.2.3", 8)]))
    assert len(scan_targets([(f"10.0.{i}.1", 24) for i in range(9)])) == discovery.MAX_HOSTS


def test_beacon_answers():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    b = Beacon(port)
    b.serving, b.server_port = True, 5300
    peers = discovery._ask_apps(["127.0.0.1"], set(), port, wait=0.5)
    b.close()
    assert peers["127.0.0.1"].port == 5300 and peers["127.0.0.1"].serving


def test_tailnet_devices_online():
    status = """{"BackendState": "Running", "Self": {"TailscaleIPs": ["100.64.0.1"]}, "Peer": {
      "a": {"DNSName": "studio.tail1.ts.net.", "HostName": "Studio", "Online": true,
            "TailscaleIPs": ["100.64.0.2", "fd7a:115c:a1e0::2"]},
      "b": {"DNSName": "old.tail1.ts.net.", "Online": false, "TailscaleIPs": ["100.64.0.3"]},
      "c": {"DNSName": "se-1.mullvad.ts.net.", "Online": true, "TailscaleIPs": ["100.64.0.4"]},
      "d": {"HostName": "bad", "Online": true, "TailscaleIPs": ["8.8.8.8"]}}}"""
    assert discovery.parse_tailnet(status) == {"100.64.0.2": "studio"}
    for junk in ("", "[]", '{"BackendState": "Stopped"}', '{"BackendState": "Running", "Peer": null}'):
        assert discovery.parse_tailnet(junk) == {}
