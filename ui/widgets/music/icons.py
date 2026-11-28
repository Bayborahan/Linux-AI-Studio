from pathlib import Path
from PyQt6.QtWidgets import QLabel, QSizePolicy
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QFontMetrics
from PyQt6.QtCore import Qt, QRectF, QByteArray
from PyQt6.QtSvg import QSvgRenderer

ICONS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "assets" / "icons"


def load_svg_icon(name: str, color_hex: str = "#cbd5e1", size: int = 18) -> QIcon:
    p = ICONS_DIR / name
    if not p.is_file():
        return QIcon()
    try:
        raw = p.read_text(encoding="utf-8").replace("currentColor", color_hex)
        renderer = QSvgRenderer(QByteArray(raw.encode("utf-8")))
        pix = QPixmap(size * 2, size * 2)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, size * 2, size * 2))
        painter.end()
        return QIcon(pix)
    except Exception:
        return QIcon(str(p))


def fmt_mmss(seconds: float) -> str:
    s = max(0, int(round(seconds or 0)))
    return f"{s // 60:02d}:{s % 60:02d}"


class ElidedLabel(QLabel):
    """Uzun başlık/alt yazıyı 2. satıra kırmadan zarifçe '...' ile kısaltan tek satır etiket."""
    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = text
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.setText(text)

    def setFullText(self, text: str):
        self._full_text = text or ""
        self._apply_elide()

    def fullText(self) -> str:
        return self._full_text

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self):
        fm = QFontMetrics(self.font())
        avail = max(40, self.width() - 4)
        super().setText(fm.elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail))
