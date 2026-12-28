"""A small live line chart of speed over time."""

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from .engine import fmt_rate

LIGHT = dict(tx="#257de0", rx="#f47230", surface="#ffffff", text="#191919", muted="#666666", grid="#e6e6e6")
DARK = dict(tx="#338ced", rx="#e76624", surface="#191919", text="#efefef", muted="#9c9c9c", grid="#333333")


def colors(widget) -> dict:
    return DARK if widget.palette().window().color().lightness() < 128 else LIGHT


def nice_step(top: float, ticks: int = 4) -> float:
    raw = top / ticks
    mag = 10 ** math.floor(math.log10(raw))
    return next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw * 0.999)


class Chart(QWidget):
    def __init__(self, names: dict):
        super().__init__()
        self.names = names              # direction -> label
        self.data = {}                  # direction -> [(time, bps)]
        self.expected = 10
        self.note = ""
        self.hover = None
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def sizeHint(self):
        return QSize(560, 240)

    def minimumSizeHint(self):
        return QSize(300, 160)

    def clear(self, expected=10):
        self.data, self.expected = {}, expected
        self.update()

    def add(self, direction, t, bps):
        self.data.setdefault(direction, []).append((t, bps))
        self.update()

    def mouseMoveEvent(self, e):
        self.hover = e.position()
        self.update()

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def paintEvent(self, _):
        c = colors(self)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c["surface"]))
        p.drawRoundedRect(self.rect(), 8, 8)
        fm = p.fontMetrics()
        lh = fm.height()

        if not self.data:
            p.setPen(QColor(c["muted"]))
            p.drawText(self.rect(), Qt.AlignCenter, "Speed over time appears here during a test")
            return

        # One unit for the whole axis.
        peak = max(v for s in self.data.values() for _, v in s) or 1e6
        div, unit = next(((d, u) for d, u in ((1e9, "Gbit/s"), (1e6, "Mbit/s"), (1e3, "Kbit/s"))
                          if peak >= d), (1, "bit/s"))
        step = nice_step(peak / div * 1.05)
        n = math.ceil(peak / div * 1.05 / step)
        top = n * step
        labels = [f"{i * step:g}" for i in range(n + 1)]
        left = 20 + max(fm.horizontalAdvance(s) for s in labels)
        plot = QRectF(left, 20 + lh, self.width() - left - 20, self.height() - 2 * lh - 36)
        if plot.width() < 40 or plot.height() < 30:
            return
        tmax = max(self.expected, max(s[-1][0] for s in self.data.values()))
        tmin = min(1, *(s[0][0] for s in self.data.values()))

        def xy(t, v):
            return QPointF(plot.left() + (t - tmin) / max(tmax - tmin, 1) * plot.width(),
                           plot.bottom() - v / div / top * plot.height())

        for i, text in enumerate(labels):
            y = plot.bottom() - i / n * plot.height()
            p.setPen(QPen(QColor(c["grid"]), 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(QColor(c["muted"]))
            p.drawText(QRectF(0, y - lh / 2, left - 8, lh), Qt.AlignRight | Qt.AlignVCenter, text)
        p.drawText(QPointF(12, 8 + fm.ascent()), f"{unit}   {self.note}")
        tstep = max(1, math.ceil(nice_step(tmax, 6)))
        for t in range(tstep, int(tmax) + 1, tstep):
            x = xy(t, 0).x()
            p.drawText(QRectF(x - 40, plot.bottom() + 6, 80, lh), Qt.AlignCenter, f"{t} s")

        shown = [d for d in ("tx", "rx") if d in self.data]
        if len(shown) > 1:
            x = plot.right()
            for d in reversed(shown):
                w = fm.horizontalAdvance(self.names[d])
                p.setPen(QColor(c["text"]))
                p.drawText(QPointF(x - w, 8 + fm.ascent()), self.names[d])
                p.setPen(QPen(QColor(c[d]), 3))
                p.drawLine(QPointF(x - w - 22, 8 + lh / 2), QPointF(x - w - 7, 8 + lh / 2))
                x -= w + 40

        for d in shown:
            pts = [xy(t, v) for t, v in self.data[d]]
            p.setPen(QPen(QColor(c[d]), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(QPolygonF(pts))
            p.setPen(QPen(QColor(c["surface"]), 2))
            p.setBrush(QColor(c[d]))
            p.drawEllipse(pts[-1], 5, 5)

        if self.hover and plot.adjusted(-10, -10, 10, 10).contains(self.hover):
            self._tooltip(p, c, plot, xy, shown, fm, lh)

    def _tooltip(self, p, c, plot, xy, shown, fm, lh):
        t = min((t for d in shown for t, _ in self.data[d]),
                key=lambda t: abs(xy(t, 0).x() - self.hover.x()))
        x = xy(t, 0).x()
        p.setPen(QPen(QColor(c["muted"]), 1))
        p.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
        rows = []
        for d in shown:
            v = next((v for s, v in self.data[d] if abs(s - t) < 0.5), None)
            if v is not None:
                rows.append((d, f"{self.names[d]}  {' '.join(fmt_rate(v))}"))
                p.setPen(QPen(QColor(c["surface"]), 2))
                p.setBrush(QColor(c[d]))
                p.drawEllipse(xy(t, v), 5, 5)
        w = max(fm.horizontalAdvance(r[1]) for r in rows) + 38
        h = (len(rows) + 1) * (lh + 3) + 13
        bx = x + 12 if x + 12 + w < self.width() else x - 12 - w
        box = QRectF(bx, plot.top() + 4, w, h)
        p.setPen(QPen(QColor(c["grid"]), 1))
        p.setBrush(QColor(c["surface"]))
        p.drawRoundedRect(box, 6, 6)
        y = box.top() + 8 + fm.ascent()
        p.setPen(QColor(c["muted"]))
        p.drawText(QPointF(box.left() + 10, y), f"{t:.0f} s")
        for d, text in rows:
            y += lh + 3
            p.setPen(QPen(QColor(c[d]), 3))
            p.drawLine(QPointF(box.left() + 10, y - fm.ascent() / 3), QPointF(box.left() + 20, y - fm.ascent() / 3))
            p.setPen(QColor(c["text"]))
            p.drawText(QPointF(box.left() + 27, y), text)
