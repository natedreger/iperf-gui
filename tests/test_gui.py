"""Drives the real window and the real iperf3, without needing a screen."""
import os
import socket
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings, QStandardPaths
from PySide6.QtWidgets import QApplication

from iperf_gui import discovery
from iperf_gui.app import MainWindow, udp_advice
from iperf_gui.engine import TestConfig, find_iperf

pytestmark = pytest.mark.skipif(not find_iperf(), reason="no iperf3 here")


@pytest.fixture(scope="module")
def app():
    QStandardPaths.setTestModeEnabled(True)
    a = QApplication.instance() or QApplication([])
    a.setOrganizationName("iperf-gui-test")
    a.setApplicationName("iperf-gui-test")
    return a


@pytest.fixture
def win(app):
    QSettings().clear()
    w = MainWindow()
    w.history.rows = []
    w.show()
    yield w
    w.close()


def wait(app, cond, seconds=20):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "timed out"
        app.processEvents()
        time.sleep(0.01)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(app, w):
    port = free_port()
    w.server.port.setValue(port)
    w.server.toggle()
    wait(app, lambda: w.beacon.serving)
    w.test.host.setEditText("127.0.0.1")
    w.test.port.setValue(port)
    w.test.seconds.setValue(2)
    return port


def run(app, w):
    w.test.toggle()
    wait(app, lambda: w.test.run.running())
    wait(app, lambda: not w.test.run.running())


@pytest.mark.parametrize("direction,udp,streams", [
    ("up", False, 1), ("down", False, 3), ("both", False, 2), ("up", True, 1), ("down", True, 2), ("both", True, 1)])
def test_full_run(app, win, direction, udp, streams):
    serve(app, win)
    t = win.test
    getattr(t, direction).setChecked(True)
    (t.udp if udp else t.tcp).setChecked(True)
    if udp:
        assert t.mbps.value() == 100
        # A Mac testing against itself would use packets too big for its own buffers.
        t.extra.setText("-l 1400")
    t.streams.setValue(streams)
    run(app, win)
    if sys.platform == "win32" and udp and (streams > 1 or direction == "both"):
        # iperf3 itself hangs here; the app has to notice and recover.
        assert "one UDP stream at a time" in t.status.text() and not win.history.rows
        t.tcp.setChecked(True)
        t.mbps.setValue(0)
        t.extra.clear()
        run(app, win)
        assert t.status.text().startswith("Done.")
        return
    assert t.status.text().startswith("Done.")
    row = win.history.rows[-1]
    assert bool(row["upload_mbps"]) == (direction != "down")
    assert bool(row["download_mbps"]) == (direction != "up")
    if udp:
        assert "speed limit" in t.status.text()
        assert ("arrived" in t.results.speed["tx"].title.text()) == (direction != "down")
        assert row["loss_pct"] is not None
        for k in ("upload_mbps", "download_mbps"):
            assert row[k] is None or 60 * streams < row[k] < 140 * streams
    # What the client uploads, the server receives.
    wait(app, lambda: "Last test" in win.server.status.text())
    s = win.server.results.summary()
    assert bool(s["rx"]) == (direction != "down") and bool(s["tx"]) == (direction != "up")


def test_refused_then_stop_then_reuse(app, win):
    win.test.host.setEditText("127.0.0.1")
    win.test.port.setValue(free_port())
    run(app, win)
    assert "Nothing is listening" in win.test.status.text()
    serve(app, win)
    win.test.seconds.setValue(60)
    win.test.toggle()
    wait(app, lambda: win.test.results.samples["tx"])
    win.test.toggle()
    wait(app, lambda: not win.test.run.running())
    assert win.test.status.text() == "Stopped." and not win.history.rows
    wait(app, lambda: "Running" in win.server.status.text())
    win.test.seconds.setValue(1)
    run(app, win)
    assert win.test.status.text() == "Done."
    win.server.toggle()
    wait(app, lambda: not win.server.run.running())
    assert win.server.status.text() == "Server stopped." and not win.beacon.serving


def test_retries_while_server_restarts(app, win, monkeypatch):
    port = free_port()
    win.test.host.setEditText("127.0.0.1")
    win.test.port.setValue(port)
    win.server.port.setValue(port)
    win.test.seconds.setValue(1)
    launch = win.test.launch

    def late_server():
        if win.test.tries == 1:         # refused once; the server is back for the next try
            win.server.toggle()
            wait(app, lambda: win.beacon.serving)
        launch()
    monkeypatch.setattr(win.test, "launch", late_server)
    run(app, win)
    assert win.test.status.text() == "Done." and win.test.tries == 2


def test_port_in_use(app, win):
    with socket.socket(socket.AF_INET6 if socket.has_dualstack_ipv6() else socket.AF_INET) as s:
        s.bind(("", 0))
        s.listen()
        win.server.port.setValue(s.getsockname()[1])
        win.server.toggle()
        wait(app, lambda: not win.server.run.running())
    assert "already in use" in win.server.status.text()


def test_server_autostart(app, win):
    win.server.port.setValue(free_port())
    win.autostart()                                 # on unless the user turns it off
    wait(app, lambda: win.beacon.serving)
    assert win.tabs.tabText(1) == "Server (running)"
    win.server.toggle()
    wait(app, lambda: not win.server.run.running())
    win.server.auto.setChecked(False)
    win.autostart()
    assert not win.server.run.running() and win.tabs.tabText(1) == "Server"
    again = MainWindow()                            # the choice is remembered
    assert not again.server.auto.isChecked()
    again.close()


def test_silent_server(app, win):
    with socket.create_server(("127.0.0.1", 0)) as s:       # accepts, then says nothing
        win.test.host.setEditText("127.0.0.1")
        win.test.port.setValue(s.getsockname()[1])
        win.test.silence.setInterval(1000)
        run(app, win)
    assert "stalled" in win.test.status.text() and win.test.start.text() == "Start test"


def test_dropdown(app, win):
    win.test.recent = ["10.0.0.7"]
    win.test.on_scanned([discovery.Peer("10.0.0.5", "studio", 5300), discovery.Peer("10.0.0.6", "den", serving=False)])
    h = win.test.host
    assert h.itemText(0) == "studio (10.0.0.5)" and "not started" in h.itemText(1)
    win.test.on_pick(0)
    assert win.test.config().host == "10.0.0.5" and win.test.port.value() == 5300
    win.test.on_pick(h.count() - 1)
    assert win.test.config().host == "10.0.0.7"


def test_udp_advice():
    c = TestConfig("h", udp=True, mbps=100, streams=2)
    assert "kept up" in udp_advice(c, 0, 199e6)
    assert "wasn't reached" in udp_advice(c, 0, 97e6)
    assert "more than your network" in udp_advice(c, 30, 140e6)
    assert udp_advice(TestConfig("h"), None, 1e9) == ""


def test_csv(app, win, tmp_path):
    win.history.rows = [dict(time="t", host="h", port=1, upload_mbps=5.0)]
    win.history.write_csv(tmp_path / "x.csv")
    assert "t,h,1,,,,5.0" in (tmp_path / "x.csv").read_text()
