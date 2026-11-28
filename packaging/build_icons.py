#!/usr/bin/env python3
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon, QImage, QPainter
from PyQt6.QtCore import Qt

ROOT = Path(__file__).resolve().parent.parent
SVG_SRC = ROOT / "assets" / "icons" / "app_logo.svg"
HICOLOR = ROOT / "packaging" / "icons" / "hicolor"
SIZES = (16, 24, 32, 48, 64, 128, 256, 512)

def main():
    if not SVG_SRC.is_file():
        print(f"[!] Kaynak logo bulunamadı: {SVG_SRC}", file=sys.stderr)
        sys.exit(1)

    app = QApplication(sys.argv)
    icon = QIcon(str(SVG_SRC))

    scalable_dst = HICOLOR / "scalable" / "apps" / "linux-ai-studio.svg"
    scalable_dst.parent.mkdir(parents=True, exist_ok=True)
    scalable_dst.write_bytes(SVG_SRC.read_bytes())

    for sz in SIZES:
        out_dir = HICOLOR / f"{sz}x{sz}" / "apps"
        out_dir.mkdir(parents=True, exist_ok=True)
        pix = icon.pixmap(sz, sz)
        img = QImage(sz, sz, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawPixmap(0, 0, pix)
        painter.end()
        img.save(str(out_dir / "linux-ai-studio.png"), "PNG")

    print(f"[✓] Tüm Linux uygulama simgeleri üretildi ({', '.join(str(s) for s in SIZES)} px + scalable SVG).")

if __name__ == "__main__":
    main()
