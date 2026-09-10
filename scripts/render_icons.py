"""Derive PNG/Windows ICO and the AppImage icon from the editable SVG master."""

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    icons = ROOT / "src/pharmvalidate/resources/icons"
    svg = (icons / "pharmvalidate.svg").read_bytes()
    renderer = QSvgRenderer(QByteArray(svg))
    if not renderer.isValid():
        raise ValueError("Invalid SVG icon master")
    canvas = QImage(512, 512, QImage.Format.Format_ARGB32)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    renderer.render(painter)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not canvas.save(buffer, "PNG"):
        raise RuntimeError("Could not render the application icon")
    content = bytes(buffer.data())
    (icons / "pharmvalidate.png").write_bytes(content)
    with Image.open(io.BytesIO(content)) as image:
        image.save(
            icons / "pharmvalidate.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)]
        )
    (ROOT / "packaging/linux/pharmvalidate.svg").write_bytes(svg)
    app.processEvents()


if __name__ == "__main__":
    main()
