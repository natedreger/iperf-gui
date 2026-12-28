import csv
import json
import os
import re
import signal
import socket
import sys
import time
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QObject, QProcess, QProcessEnvironment, QSettings, QStandardPaths, Qt,
                            QTimer, Signal)
from PySide6.QtGui import QFontDatabase, QIcon
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget)

from . import __version__, discovery
from .chart import Chart
from .engine import (DEFAULT_PORT, Engine, Error, Final, JsonParser, Parser, Sample, ServerReady, TestConfig,
                     TestStarted, client_args, explain, find_iperf, child_env, fmt_bytes, fmt_rate,
                     probe, server_args)


def network_interfaces():
    """(address, prefix length) pairs and broadcast addresses of active IPv4 networks."""
    pairs, broadcasts = [], []
    for iface in QNetworkInterface.allInterfaces():
        flags = iface.flags()
        if not flags & QNetworkInterface.IsRunning or flags & QNetworkInterface.IsLoopBack:
            continue
        for e in iface.addressEntries():
            if e.ip().protocol() == QAbstractSocket.IPv4Protocol:
                pairs.append((e.ip().toString(), e.prefixLength()))
                if not e.broadcast().isNull():
                    broadcasts.append(e.broadcast().toString())
    return pairs, broadcasts


def port_taken(port):
    """Whether something on this computer answers at a port."""
    for address in ("127.0.0.1", "::1"):
        try:
            socket.create_connection((address, port), 0.3).close()
            return True
        except OSError:
            pass
    return False


class IperfProcess(QObject):
    """Runs iperf3 and turns its output into events."""
    line = Signal(str)
    event = Signal(object)
    done = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.proc = None
        self.stopping = False

    def running(self):
        return self.proc is not None

    def start(self, engine: Engine, args, parser):
        self.parser, self.buffer, self.stopping = parser, b"", False
        self.proc = QProcess(self)
        env = QProcessEnvironment()
        for k, v in child_env().items():
            env.insert(k, v)
        self.proc.setProcessEnvironment(env)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._failed)
        self.line.emit("$ iperf3 " + " ".join(args))
        self.proc.start(engine.path, args)

    def _read(self):
        self.buffer += self.proc.readAllStandardOutput().data()
        *lines, self.buffer = self.buffer.split(b"\n")
        for raw in lines:
            self._handle(raw)

    def _handle(self, raw):
        text = raw.decode("utf-8", "replace").rstrip()
        for line in self.parser.describe(text) if isinstance(self.parser, JsonParser) else [text]:
            self.line.emit(line)
        for e in self.parser.feed(text):
            self.event.emit(e)

    def _failed(self, error):
        if error == QProcess.FailedToStart and self.proc:
            self.event.emit(Error(f"iperf3 couldn't be started: {self.proc.errorString()}"))
            self._cleanup()

    def _finished(self, *_):
        self._read()
        if self.buffer:
            self._handle(self.buffer)
        self._cleanup()

    def _cleanup(self):
        self.proc.deleteLater()
        self.proc = None
        self.done.emit()

    def stop(self):
        if not self.proc:
            return
        self.stopping = True
        if sys.platform == "win32":     # console programs ignore polite requests there
            self.proc.kill()
        else:
            self.proc.terminate()
            proc = self.proc
            QTimer.singleShot(2000, proc, lambda: proc.kill())

    def shutdown(self):
        if self.proc:
            self.proc.blockSignals(True)
            self.proc.kill()
            self.proc.waitForFinished(2000)


class Tile(QFrame):
    def __init__(self, title, big=False):
        super().__init__()
        self.setObjectName("tile")
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(2)
        self.title, self.value = QLabel(title), QLabel("–")
        self.title.setObjectName("muted")
        font = self.value.font()
        font.setPointSizeF(font.pointSizeF() * (2.0 if big else 1.25))
        font.setBold(True)
        self.value.setFont(font)
        box.addWidget(self.title)
        box.addWidget(self.value)

    def set(self, value, title=None):
        self.value.setText(value)
        if title:
            self.title.setText(title)


class Results(QWidget):
    """Tiles, chart and raw log. Used by both the Test and Server tabs."""

    def __init__(self, names):
        super().__init__()
        self.names = names
        self.chart = Chart(names)
        self.speed = {d: Tile(names[d], big=True) for d in ("tx", "rx")}
        self.moved, self.retr = Tile("Transferred"), Tile("Retransmits")
        self.jitter, self.loss = Tile("Jitter"), Tile("Packet loss")
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setMinimumHeight(140)
        self.log.hide()
        toggle = QPushButton("Show details", checkable=True)
        toggle.toggled.connect(self.log.setVisible)
        toggle.toggled.connect(lambda on: toggle.setText("Hide details" if on else "Show details"))

        big, small, foot = QHBoxLayout(), QHBoxLayout(), QHBoxLayout()
        for t in self.speed.values():
            big.addWidget(t)
        for t in (self.moved, self.retr, self.jitter, self.loss):
            small.addWidget(t)
        foot.addWidget(toggle)
        foot.addStretch()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addLayout(big)
        box.addLayout(small)
        box.addWidget(self.chart, 1)
        box.addLayout(foot)
        box.addWidget(self.log, 1)
        self.reset(("tx", "rx"))

    def reset(self, directions, udp=None, expected=10):
        self.samples = {"tx": [], "rx": []}
        self.finals = {}
        self.chart.clear(expected)
        for d, t in self.speed.items():
            t.setVisible(d in directions)
            t.set("–", self.names[d])
        for t in (self.moved, self.retr, self.jitter, self.loss):
            t.set("–")
        # During a UDP upload iperf3 only knows what it sends, which is simply
        # the speed limit. What arrived is known once the test is over.
        self.sending = bool(udp) and "tx" in directions
        self.chart.note = "(upload: sending rate)" if self.sending else ""
        if self.sending:
            self.speed["tx"].set("–", f"{self.names['tx']} (sending rate)")
        self.retr.setVisible(not udp)
        self.jitter.setVisible(udp is not False)
        self.loss.setVisible(udp is not False)

    def feed(self, e: Sample):
        self.speed[e.direction].show()
        if isinstance(e, Final):
            self.finals.setdefault(e.direction, {})[e.measured_by] = e
        else:
            self.samples[e.direction].append(e)
            self.chart.add(e.direction, e.time, e.bps)
            self.speed[e.direction].set(" ".join(fmt_rate(e.bps)))
        self._small_tiles()

    def _small_tiles(self):
        s = self.summary()
        self.moved.set(fmt_bytes(s["bytes"]))
        if s["retransmits"] is not None:
            self.retr.set(str(s["retransmits"]))
        if s["jitter_ms"] is not None:
            self.jitter.set(f"{s['jitter_ms']:.2f} ms")
        if s["loss_pct"] is not None:
            self.loss.set(f"{s['loss_pct']:.2g}%")

    def finish(self):
        """Swap the live speed for the average over the whole test."""
        s = self.summary()
        for d, t in self.speed.items():
            if s[d] is not None:
                arrived = d == "tx" and self.sending and "receiver" in self.finals.get(d, {})
                kind = "arrived, average" if arrived else "average"
                t.set(" ".join(fmt_rate(s[d])), f"{self.names[d]} ({kind})")
        return s

    def summary(self) -> dict:
        out = dict(tx=None, rx=None, bytes=0, retransmits=None, jitter_ms=None, loss_pct=None)

        def worst(key, v):
            if v is not None:
                out[key] = v if out[key] is None else max(out[key], v)
        for d in ("tx", "rx"):
            live, final = self.samples[d], self.finals.get(d, {})
            # What arrived is the true speed, so the receiver's figure wins.
            best = final.get("receiver") or final.get("sender")
            if best:
                out[d] = best.bps
                out["bytes"] += best.bytes
                worst("jitter_ms", best.jitter_ms)
                worst("loss_pct", best.loss_pct)
            elif live:
                out[d] = sum(x.bps for x in live) / len(live)
                out["bytes"] += sum(x.bytes for x in live)
                worst("jitter_ms", live[-1].jitter_ms)
                losses = [x.loss_pct for x in live if x.loss_pct is not None]
                worst("loss_pct", sum(losses) / len(losses) if losses else None)
            sent = final.get("sender")
            retr = [x.retransmits for x in live if x.retransmits is not None]
            n = sent.retransmits if sent and sent.retransmits is not None else sum(retr) if retr else None
            if n is not None:
                out["retransmits"] = (out["retransmits"] or 0) + n
        return out


def udp_advice(cfg, loss, bps) -> str:
    """UDP never goes faster than the limit, so say what the result means."""
    if not cfg.udp or not cfg.mbps or loss is None:
        return ""
    if loss < 1 and bps < 0.9e6 * cfg.mbps * cfg.streams:
        return " The speed limit wasn't reached, so this is about the most this connection can send."
    if loss < 1:
        return (" Your network kept up with the speed limit, so this isn't its maximum. "
                "Raise the limit to find that, or use TCP.")
    return f" {loss:.2g}% of the data was lost, so the speed limit is more than your network can carry."


def status_label():
    label = QLabel(wordWrap=True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


def set_status(label, text, error=False):
    label.setText(("⚠ " if error else "") + text)
    label.setObjectName("error" if error else "")
    label.style().unpolish(label)
    label.style().polish(label)


class TestTab(QWidget):
    finished = Signal(dict)
    scanned = Signal(object)

    def __init__(self, win):
        super().__init__()
        self.win, self.settings = win, win.settings
        self.run = IperfProcess(self)
        self.run.event.connect(self.on_event)
        self.run.done.connect(self.on_done)
        self.scanned.connect(self.on_scanned)
        self.peers, self.error = [], ""
        self.silence = QTimer(self, singleShot=True, interval=10_000)
        self.silence.timeout.connect(self.on_silence)
        self.run.line.connect(self.on_line)

        self.host = QComboBox(editable=True, insertPolicy=QComboBox.NoInsert)
        self.host.lineEdit().setPlaceholderText("Pick a computer or type an address")
        self.host.setMinimumWidth(230)
        self.host.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.host.activated.connect(self.on_pick)
        self.host.lineEdit().returnPressed.connect(self.toggle)
        self.scan_btn = QPushButton("Scan network")
        self.scan_btn.clicked.connect(self.scan)
        self.port = QSpinBox(minimum=1, maximum=65535, value=DEFAULT_PORT)
        self.tcp, self.udp = QRadioButton("TCP"), QRadioButton("UDP")
        self.up, self.down, self.both = (QRadioButton(t) for t in ("Upload", "Download", "Both"))
        self.groups = []
        for buttons in ((self.tcp, self.udp), (self.up, self.down, self.both)):
            g = QButtonGroup(self)
            for b in buttons:
                g.addButton(b)
            self.groups.append(g)
        self.seconds = QSpinBox(minimum=1, maximum=86400, suffix=" s")
        self.streams = QSpinBox(minimum=1, maximum=128)
        self.mbps = QSpinBox(minimum=0, maximum=400000, suffix=" Mbit/s", specialValueText="Unlimited")
        self.mbps.setToolTip("Speed limit for each connection")
        self.omit = QSpinBox(minimum=0, maximum=60, suffix=" s", specialValueText="Off")
        self.omit.setToolTip("Ignore the first seconds, while the connection gets up to speed")
        self.extra = QLineEdit(placeholderText="e.g. -w 512K")
        self.extra.setToolTip("Any other iperf3 command-line options")

        form = QFormLayout(fieldGrowthPolicy=QFormLayout.AllNonFixedFieldsGrow)
        form.addRow("Test against", self.host)
        form.addRow("", self.scan_btn)
        form.addRow("Port", self.port)
        form.addRow("Direction", self._row(self.up, self.down, self.both))
        form.addRow("Protocol", self._row(self.tcp, self.udp))
        form.addRow("Duration", self.seconds)
        form.addRow("Connections", self.streams)
        form.addRow("Speed limit", self.mbps)
        form.addRow("Skip start", self.omit)
        form.addRow("Extra options", self.extra)
        self.form = QGroupBox("Settings")
        self.form.setLayout(form)
        self.start = QPushButton("Start test")
        self.start.setObjectName("primary")
        self.start.clicked.connect(self.toggle)
        self.status = status_label()

        side = QWidget()
        side.setFixedWidth(370)
        left = QVBoxLayout(side)
        left.setContentsMargins(0, 0, 8, 0)
        left.addWidget(self.form)
        left.addWidget(self.start)
        left.addWidget(self.status)
        left.addStretch()
        self.results = Results({"tx": "Upload", "rx": "Download"})
        self.run.line.connect(self.results.log.appendPlainText)
        row = QHBoxLayout(self)
        row.addWidget(side)
        row.addWidget(self.results, 1)
        self.load()
        self.udp.toggled.connect(self.on_udp)

    @staticmethod
    def _row(*widgets):
        w = QWidget()
        box = QHBoxLayout(w)
        box.setContentsMargins(0, 0, 0, 0)
        for x in widgets:
            box.addWidget(x)
        box.addStretch()
        return w

    # ---- remembered settings
    def load(self):
        s = self.settings
        num = lambda k, d: s.value(f"test/{k}", d, type=int)
        self.port.setValue(num("port", DEFAULT_PORT))
        self.seconds.setValue(num("seconds", 10))
        self.streams.setValue(num("streams", 1))
        self.mbps.setValue(num("mbps", 0))
        self.omit.setValue(num("omit", 0))
        self.extra.setText(s.value("test/extra", "", type=str))
        (self.udp if s.value("test/udp", False, type=bool) else self.tcp).setChecked(True)
        d = s.value("test/direction", "up", type=str)
        {"down": self.down, "both": self.both}.get(d, self.up).setChecked(True)
        self.recent = [h for h in s.value("test/recent", "", type=str).split("\n") if h]
        self.fill_hosts()
        self.host.setEditText(self.recent[0] if self.recent else "")

    def save(self, cfg):
        s = self.settings
        for k in ("port", "seconds", "streams", "mbps", "omit", "extra", "udp", "direction"):
            s.setValue(f"test/{k}", getattr(cfg, k))
        self.recent = [cfg.host, *(h for h in self.recent if h != cfg.host)][:8]
        s.setValue("test/recent", "\n".join(self.recent))
        self.fill_hosts()
        self.host.setEditText(cfg.host)

    # ---- the drop-down
    def fill_hosts(self):
        text = self.host.currentText()
        self.host.clear()
        for p in self.peers:
            self.host.addItem(p.label(), p)
        found = {p.ip for p in self.peers}
        recent = [h for h in self.recent if h not in found]
        if self.peers and recent:
            self.host.insertSeparator(self.host.count())
        for h in recent:
            self.host.addItem(f"{h} (recent)", h)
        self.host.setCurrentIndex(-1)
        self.host.setEditText(text)
        view = self.host.view()         # let the list be wider than the field
        view.setMinimumWidth(view.sizeHintForColumn(0) + 30)

    def on_pick(self, i):
        data = self.host.itemData(i)
        if isinstance(data, discovery.Peer):
            self.host.setEditText(data.ip)
            self.port.setValue(data.port)
            if data.serving:
                set_status(self.status, f"Ready to test against {data.name or data.ip}.")
            else:
                set_status(self.status, f"On {data.name or data.ip}, open the Server tab and press "
                                        "Start server first.")
        elif data:
            self.host.setEditText(data)

    def scan(self):
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("Scanning…")
        set_status(self.status, "Looking for computers on this network…")
        pairs, broadcasts = network_interfaces()
        port = self.port.value()

        def work():
            try:
                result = discovery.scan(pairs, broadcasts, port)
            except Exception as e:
                result = e
            try:
                self.scanned.emit(result)
            except RuntimeError:        # the window was closed meanwhile
                pass
        threading.Thread(target=work, daemon=True).start()

    def on_scanned(self, result):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("Scan network")
        busy = self.run.running()       # don't talk over a running test
        if isinstance(result, Exception):
            if not busy:
                set_status(self.status, f"The scan failed: {result}", True)
            return
        self.peers = result
        self.fill_hosts()
        if busy:
            return
        if not result:
            set_status(self.status, "No computers found. On the other computer, open this app and start "
                                    f"its server, or run “iperf3 -s -p {self.port.value()}”.")
            return
        n = len(result)
        set_status(self.status, f"Found {n} computer{'s' * (n > 1)}. Pick one from the list.")
        if self.isVisible():
            self.host.showPopup()

    # ---- running a test
    def on_udp(self, on):
        if on and self.mbps.value() == 0:
            self.mbps.setValue(100)     # unlimited UDP mostly just floods the network

    def config(self):
        return TestConfig(
            host=self.host.currentText().strip().removesuffix(" (recent)"), port=self.port.value(),
            udp=self.udp.isChecked(),
            direction="down" if self.down.isChecked() else "both" if self.both.isChecked() else "up",
            seconds=self.seconds.value(), streams=self.streams.value(), mbps=self.mbps.value(),
            omit=self.omit.value(), extra=self.extra.text().strip())

    def toggle(self):
        if self.run.running():
            self.start.setEnabled(False)
            self.run.stop()
            return
        if not self.win.engine:
            set_status(self.status, "iperf3 is missing. Use “Choose iperf3” above.", True)
            return
        cfg = self.config()
        try:
            args = client_args(cfg, self.win.engine)
        except ValueError as e:
            set_status(self.status, str(e), True)
            return
        self.cfg, self.error, self.stalled = cfg, "", ""
        self.save(cfg)
        dirs = {"up": ("tx",), "down": ("rx",), "both": ("tx", "rx")}[cfg.direction]
        self.results.reset(dirs, cfg.udp, cfg.seconds)
        self.results.log.clear()
        self.form.setEnabled(False)
        self.start.setText("Stop")
        set_status(self.status, f"Connecting to {cfg.host}…")
        self.args, self.tries = args, 0
        self.launch()

    def launch(self):
        self.tries += 1
        self.error = ""
        self.run.start(self.win.engine, self.args, Parser(udp=self.cfg.udp, reverse=self.cfg.direction == "down"))
        if self.win.engine.supports("--forceflush"):    # older versions stay quiet until the end
            self.silence.start()

    def on_line(self, text):
        if re.match(r"\[.*\bsec\b", text) and self.silence.isActive():
            self.silence.start()        # results are arriving, so start counting again

    def on_silence(self):
        c = self.cfg
        several = c.udp and (c.streams > 1 or c.direction == "both")
        self.stalled = "The test stalled: no data for 10 seconds. " + (
            "iperf3 on Windows can only handle one UDP stream at a time. If either computer runs Windows, "
            "use 1 connection and only Upload or Download." if several else
            "The connection may have dropped, or a firewall may be blocking the test.")
        self.run.stop()

    def on_event(self, e):
        if isinstance(e, Error):
            self.error = self.error or e.message
        elif isinstance(e, Sample) and not (self.run.stopping and isinstance(e, Final)):
            self.results.feed(e)
            set_status(self.status, f"Testing against {self.cfg.host}…")

    def on_done(self):
        self.silence.stop()
        # An iperf3 server stops listening for a moment after each test, so one
        # refusal doesn't mean that there is no server.
        if "connection refused" in self.error.lower() and self.tries < 4 and not self.run.stopping:
            time.sleep(0.1)             # too short to notice in the window
            self.launch()
            return
        self.form.setEnabled(True)
        self.start.setEnabled(True)
        self.start.setText("Start test")
        s = self.results.finish()
        if self.stalled:
            set_status(self.status, self.stalled, True)
        elif self.run.stopping:
            set_status(self.status, "Stopped.")
        elif self.error:
            set_status(self.status, explain(self.error, self.cfg.host, self.cfg.port), True)
        elif not self.results.finals:
            set_status(self.status, "iperf3 ended without a result. See “Show details”.", True)
        else:
            c = self.cfg
            set_status(self.status, "Done." + udp_advice(
                c, s["loss_pct"], min(s[d] for d in ("tx", "rx") if s[d] is not None)))
            self.finished.emit(dict(
                time=datetime.now().isoformat(sep=" ", timespec="seconds"), host=c.host, port=c.port,
                protocol="UDP" if c.udp else "TCP", seconds=c.seconds, connections=c.streams,
                upload_mbps=None if s["tx"] is None else round(s["tx"] / 1e6, 3),
                download_mbps=None if s["rx"] is None else round(s["rx"] / 1e6, 3),
                transferred_bytes=round(s["bytes"]), retransmits=s["retransmits"],
                jitter_ms=s["jitter_ms"],
                loss_pct=None if s["loss_pct"] is None else round(s["loss_pct"], 3)))


class ServerTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.run = IperfProcess(self)
        self.run.event.connect(self.on_event)
        self.run.done.connect(self.on_done)
        self.peer, self.error = "", ""
        self.starting = QTimer(self, interval=300)
        self.starting.timeout.connect(self.check_started)
        self.port = QSpinBox(minimum=1, maximum=65535,
                             value=win.settings.value("server/port", DEFAULT_PORT, type=int))
        self.button = QPushButton("Start server")
        self.button.setObjectName("primary")
        self.button.clicked.connect(self.toggle)
        self.auto = QCheckBox("Start server when the app opens")
        self.auto.setChecked(win.settings.value("server/autostart", True, type=bool))
        self.auto.toggled.connect(lambda on: win.settings.setValue("server/autostart", on))
        self.status = status_label()
        top = QHBoxLayout()
        top.addWidget(QLabel("Port"))
        top.addWidget(self.port)
        top.addWidget(self.button)
        top.addSpacing(10)
        top.addWidget(self.status, 1)
        self.results = Results({"tx": "Sent", "rx": "Received"})
        self.run.line.connect(self.results.log.appendPlainText)
        box = QVBoxLayout(self)
        box.addLayout(top)
        box.addWidget(self.auto)
        box.addWidget(self.results, 1)
        set_status(self.status, "Start the server so other computers can test against this one.")

    def toggle(self):
        if self.run.running():
            self.button.setEnabled(False)
            self.run.stop()
            return
        if not self.win.engine:
            set_status(self.status, "iperf3 is missing. Use “Choose iperf3” above.", True)
            return
        # Windows lets a second server share a port without complaint, and then
        # neither works properly.
        if sys.platform == "win32" and port_taken(self.port.value()):
            set_status(self.status, explain("address already in use", port=self.port.value()), True)
            return
        self.error = ""
        self.win.settings.setValue("server/port", self.port.value())
        self.port.setEnabled(False)
        self.button.setText("Stop server")
        set_status(self.status, "Starting…")
        self.peer = ""
        args = server_args(self.port.value(), self.win.engine)
        if "--json-stream" in args:     # this format doesn't announce when the server is ready
            self.run.start(self.win.engine, args, JsonParser())
            self.starting.start()
        else:
            self.run.start(self.win.engine, args, Parser(server=True))

    def check_started(self):
        if port_taken(self.port.value()):
            self.starting.stop()
            if self.run.running():
                self.on_event(ServerReady())

    def on_event(self, e):
        if isinstance(e, ServerReady):
            if self.peer:
                self.results.finish()
            ips = [ip for ip, _ in network_interfaces()[0]] or ["this computer"]
            last = f" Last test: {self.peer}." if self.peer else ""
            set_status(self.status, f"Running. Connect to {' or '.join(ips)}.{last}")
            self.error = ""
            self.win.set_serving(True, self.port.value())
        elif isinstance(e, TestStarted):
            self.peer = e.peer.removeprefix("::ffff:")
            self.results.reset(())
            set_status(self.status, f"Testing with {self.peer}…")
        elif isinstance(e, Error):
            self.error = e.message
        elif isinstance(e, Final) and self.run.stopping:
            pass
        elif isinstance(e, Sample):
            r = self.results
            other = "rx" if e.direction == "tx" else "tx"
            if isinstance(e, Final) and r.samples[other] and not r.samples[e.direction]:
                # Only the summary reveals the direction on systems without
                # a Retr column (Windows), so relabel what was drawn.
                old = r.samples[other]
                r.reset(())
                for s in old:
                    s.direction = e.direction
                    r.feed(s)
            r.feed(e)

    def on_done(self):
        self.starting.stop()
        self.win.set_serving(False, self.port.value())
        self.port.setEnabled(True)
        self.button.setEnabled(True)
        self.button.setText("Start server")
        if self.error and not self.run.stopping:
            set_status(self.status, explain(self.error, port=self.port.value()), True)
        else:
            set_status(self.status, "Server stopped.")


class HistoryTab(QWidget):
    COLUMNS = [("time", "When"), ("host", "Computer"), ("protocol", "Protocol"),
               ("upload_mbps", "Upload"), ("download_mbps", "Download"),
               ("transferred_bytes", "Transferred"), ("retransmits", "Retransmits"),
               ("jitter_ms", "Jitter"), ("loss_pct", "Loss")]
    FIELDS = ["time", "host", "port", "protocol", "seconds", "connections", "upload_mbps", "download_mbps",
              "transferred_bytes", "retransmits", "jitter_ms", "loss_pct"]

    def __init__(self):
        super().__init__()
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation))
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / "history.json"
        try:
            self.rows = [r for r in json.loads(self.file.read_text("utf-8")) if isinstance(r, dict)]
        except (OSError, ValueError, TypeError):
            self.rows = []
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([c[1] for c in self.COLUMNS])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.export_btn, self.clear_btn = QPushButton("Export CSV…"), QPushButton("Clear history")
        self.export_btn.clicked.connect(self.export)
        self.clear_btn.clicked.connect(self.clear)
        bar = QHBoxLayout()
        bar.addWidget(self.export_btn)
        bar.addWidget(self.clear_btn)
        bar.addStretch()
        box = QVBoxLayout(self)
        box.addWidget(self.table)
        box.addLayout(bar)
        self.refresh()

    @staticmethod
    def text(key, v):
        if v is None:
            return "–"
        if key in ("upload_mbps", "download_mbps"):
            return " ".join(fmt_rate(v * 1e6))
        return {"transferred_bytes": fmt_bytes, "jitter_ms": lambda x: f"{x:.2f} ms",
                "loss_pct": lambda x: f"{x:.2g}%"}.get(key, str)(v)

    def refresh(self):
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(reversed(self.rows)):
            for j, (key, _) in enumerate(self.COLUMNS):
                self.table.setItem(i, j, QTableWidgetItem(self.text(key, row.get(key))))
        for b in (self.export_btn, self.clear_btn):
            b.setEnabled(bool(self.rows))

    def add(self, row):
        self.rows = [*self.rows, row][-1000:]
        self.store()

    def store(self):
        self.refresh()
        try:
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.rows, indent=1), "utf-8")
            os.replace(tmp, self.file)
        except OSError as e:
            QMessageBox.warning(self, "History", f"History couldn't be saved: {e}")

    def clear(self):
        if QMessageBox.question(self, "Clear history", "Delete all saved results?") == QMessageBox.Yes:
            self.rows = []
            self.store()

    def write_csv(self, path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, self.FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(self.rows)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export results", "iperf-results.csv", "CSV (*.csv)")
        if path:
            try:
                self.write_csv(path)
            except OSError as e:
                QMessageBox.warning(self, "Export", f"Couldn't write the file: {e}")


STYLE = """
QFrame#tile { background: palette(base); border: 1px solid palette(midlight); border-radius: 8px; }
QLabel#muted { color: palette(placeholder-text); }
QLabel#error { color: #dc3c3d; }
QPushButton { padding: 5px 14px; }
QPushButton#primary { background: #2370cd; color: white; border: none; border-radius: 6px;
                      padding: 9px 18px; font-weight: bold; }
QPushButton#primary:hover { background: #1b64be; }
QPushButton#primary:disabled { background: #8a8a8a; }
"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("iperf GUI")
        self.settings = QSettings()
        self.engine = None
        self.beacon = discovery.Beacon()
        self.test, self.server, self.history = TestTab(self), ServerTab(self), HistoryTab()
        self.test.finished.connect(self.history.add)
        tabs = QTabWidget()
        for w, name in ((self.test, "Test"), (self.server, "Server"), (self.history, "History")):
            tabs.addTab(w, name)
        self.tabs = tabs
        self.engine_label = QLabel()
        self.engine_label.setObjectName("muted")
        choose = QPushButton("Choose iperf3…", flat=True)
        choose.setToolTip("Use a different iperf3 program instead of the built-in one")
        choose.clicked.connect(self.choose_engine)
        page = QWidget()
        grid = QGridLayout(page)
        grid.addWidget(tabs, 0, 0, 1, 3)
        grid.addWidget(self.engine_label, 1, 0)
        grid.setColumnStretch(1, 1)
        grid.addWidget(choose, 1, 2)
        self.setCentralWidget(page)
        self.resize(1080, 720)
        self.load_engine()

    def load_engine(self):
        path = find_iperf(self.settings.value("engine", "", type=str))
        self.engine = probe(path) if path else None
        if self.engine:
            self.engine_label.setText(f"iperf GUI {__version__} · iperf3 {self.engine.version}")
            self.engine_label.setToolTip(self.engine.path)
        else:
            self.engine_label.setText("⚠ iperf3 wasn't found. Run scripts/fetch_iperf.py, or choose a copy.")

    def choose_engine(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose the iperf3 program")
        if not path:
            return
        if not probe(path):
            QMessageBox.warning(self, "iperf3", "That file isn't a working copy of iperf3.")
            return
        self.settings.setValue("engine", path)
        self.load_engine()

    def set_serving(self, on, port):
        self.beacon.serving, self.beacon.server_port = on, port
        self.tabs.setTabText(1, "Server (running)" if on else "Server")

    def autostart(self):
        if self.engine and self.server.auto.isChecked() and not self.server.run.running():
            self.server.toggle()

    def closeEvent(self, e):
        self.test.run.shutdown()
        self.server.run.shutdown()
        self.beacon.close()
        e.accept()


def apply_style(app):
    """Styled widgets keep their old colours after a light/dark switch unless
    the stylesheet is applied afresh."""
    app.setStyleSheet("")
    app.setStyleSheet(STYLE)


def main():
    app = QApplication(sys.argv)
    app.setOrganizationName("iperf-gui")
    app.setApplicationName("iperf-gui")
    app.setStyle("Fusion")
    if sys.platform != "darwin":        # a Mac takes the icon from the app itself
        app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.png"))))
        app.setDesktopFileName("iperf-gui")
    apply_style(app)
    app.styleHints().colorSchemeChanged.connect(lambda _: apply_style(app))
    if "--self-check" in sys.argv:      # used by the build to prove the bundle works
        from .engine import bundled_path
        engine = probe(str(bundled_path()))
        print("bundled iperf3:", engine.version if engine else "MISSING")
        sys.exit(0 if engine else 1)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    win = MainWindow()
    win.show()
    QTimer.singleShot(0, win.autostart)
    sys.exit(app.exec())
