"""Render the app icon (blue circle + water drop) to assets/icon.icns (macOS) and assets/icon.ico (Windows)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath  # noqa: E402

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1f6fbf"))
    p.drawRoundedRect(3, 3, 58, 58, 13, 13)
    drop = QPainterPath()
    drop.moveTo(32, 10)
    drop.cubicTo(32, 10, 15, 31, 15, 40)
    drop.cubicTo(15, 50, 23, 55, 32, 55)
    drop.cubicTo(41, 55, 49, 50, 49, 40)
    drop.cubicTo(49, 31, 32, 10, 32, 10)
    p.setBrush(QColor("white"))
    p.drawPath(drop)
    p.setBrush(QColor("#1f6fbf"))            # lightning bolt = power
    bolt = QPainterPath()
    for i, (x, y) in enumerate([(34, 25), (25, 41), (31, 41), (29, 51), (39, 35), (33, 35), (34, 25)]):
        bolt.moveTo(x, y) if i == 0 else bolt.lineTo(x, y)
    p.drawPath(bolt)
    p.end()
    return img


def main():
    QGuiApplication(sys.argv)
    ASSETS.mkdir(exist_ok=True)
    render(256).save(str(ASSETS / "icon.ico"))
    render(1024).save(str(ASSETS / "icon.png"))
    if sys.platform == "darwin":
        iconset = ASSETS / "icon.iconset"
        iconset.mkdir(exist_ok=True)
        for s in (16, 32, 128, 256, 512):
            render(s).save(str(iconset / f"icon_{s}x{s}.png"))
            render(s * 2).save(str(iconset / f"icon_{s}x{s}@2x.png"))
        subprocess.check_call(["iconutil", "-c", "icns", str(iconset), "-o", str(ASSETS / "icon.icns")])
        shutil.rmtree(iconset)


if __name__ == "__main__":
    main()
