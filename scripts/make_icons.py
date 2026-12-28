"""Draws the app icon and writes it in every format the platforms need.

    pip install PySide6-Essentials pillow
    python scripts/make_icons.py

Only needed after changing the design; the results are kept in the repository."""

import io
import math
import os
import struct
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PIL import Image                                       # noqa: E402
from PySide6.QtCore import QBuffer, QByteArray, QRectF     # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer                      # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


def svg(small=False, mac=False):
    """A speed gauge in the chart's blue and orange. Small sizes get a bolder,
    simpler drawing; Mac icons sit inside a margin, as Apple's do."""
    cx, cy, r = 512, 580, 300
    width = 124 if small else 88

    def at(deg, radius):
        a = math.radians(deg)
        return f"{cx + radius * math.cos(a):.1f} {cy - radius * math.sin(a):.1f}"

    def arc(a, b, color):
        big = int(abs(a - b) > 180)
        return (f'<path d="M {at(a, r)} A {r} {r} 0 {big} 1 {at(b, r)}" fill="none" stroke="{color}" '
                f'stroke-width="{width}" stroke-linecap="round"/>')

    needle, half = 48, 40 if small else 27
    tip, hub = 232 if small else 226, 78 if small else 58
    a = math.radians(needle)
    dx, dy = half * math.sin(a), half * math.cos(a)
    tx, ty = cx + tip * math.cos(a), cy - tip * math.sin(a)
    parts = [
        '<rect width="1024" height="1024" rx="228" fill="url(#bg)"/>',
        arc(210, 72 if small else 66, "#ffffff"),
        arc(24 if small else 32, -30, "#ff8a3d"),
        f'<path d="M {cx - dx:.1f} {cy - dy:.1f} L {tx:.1f} {ty:.1f} L {cx + dx:.1f} {cy + dy:.1f} Z" '
        f'fill="#ffffff" stroke="#ffffff" stroke-width="16" stroke-linejoin="round"/>',
        f'<circle cx="{cx}" cy="{cy}" r="{hub}" fill="#ffffff"/>',
    ]
    if not small:
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="24" fill="#1757ac"/>')
    body = "".join(parts)
    if mac:
        body = f'<g transform="translate(100 100) scale({824 / 1024})">{body}</g>'
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024"><defs>'
            '<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#338ced"/>'
            f'<stop offset="1" stop-color="#0f4a96"/></linearGradient></defs>{body}</svg>\n')


def png(size, mac=False) -> bytes:
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(0)
    p = QPainter(image)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    QSvgRenderer(QByteArray(svg(size <= 32, mac).encode())).render(p, QRectF(0, 0, size, size))
    p.end()
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


def main():
    app = QGuiApplication([])                               # noqa: F841
    ASSETS.mkdir(exist_ok=True)
    (ASSETS / "icon.svg").write_text(svg())
    (ROOT / "iperf_gui" / "icon.png").write_bytes(png(256))
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = [Image.open(io.BytesIO(png(s))) for s in sizes]
    images[-1].save(ASSETS / "icon.ico", sizes=[(s, s) for s in sizes], append_images=images[:-1],
                    bitmap_format="bmp")
    kinds = {b"ic11": 32, b"ic12": 64, b"ic07": 128, b"ic13": 256, b"ic08": 256, b"ic14": 512, b"ic09": 512,
             b"ic10": 1024}
    chunks = b"".join(k + struct.pack(">I", len(d) + 8) + d for k, s in kinds.items() for d in [png(s, mac=True)])
    (ASSETS / "icon.icns").write_bytes(b"icns" + struct.pack(">I", len(chunks) + 8) + chunks)


if __name__ == "__main__":
    main()
