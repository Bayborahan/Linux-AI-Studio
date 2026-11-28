from PyQt6.QtWidgets import QWidget
from PyQt6.QtGui import QPainter, QColor, QLinearGradient, QPen, QFont
from PyQt6.QtCore import Qt, QRectF, pyqtSignal
from ui.widgets.music.icons import fmt_mmss


class InteractiveWaveformWidget(QWidget):
    """
    Zarif, ince ayrıntılı SoundCloud / Pro DAW tarzı etkileşimli ses dalga formu:
    - 240 ince çubuk + üst (%64 parlak) / alt (%36 yansıma) asimetrik çizim
    - Tıkla / Sürükle -> anlık sarma, Shift + Sürükle -> A-B döngü bölgesi
    """
    seek_requested = pyqtSignal(float)
    ab_region_selected = pyqtSignal(float, float)

    def __init__(self, peaks: list = None, duration_sec: float = 0.0, parent=None):
        super().__init__(parent)
        self.setFixedHeight(46)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.peaks = list(peaks or [0.2] * 240)
        self.duration_sec = float(duration_sec or 0.0)
        self.progress = 0.0
        self.is_active = False
        self.ab_start = -1.0
        self.ab_end = -1.0
        self._hover_ratio = -1.0
        self._dragging_seek = False
        self._dragging_ab = False
        self._ab_anchor = 0.0

    def set_peaks(self, peaks: list, duration_sec: float = None):
        if peaks:
            self.peaks = list(peaks)
        if duration_sec is not None:
            self.duration_sec = float(duration_sec)
        self.update()

    def set_progress(self, ratio: float, active: bool = True):
        self.progress = max(0.0, min(1.0, float(ratio)))
        self.is_active = active
        self.update()

    def clear_ab_loop(self):
        self.ab_start = -1.0
        self.ab_end = -1.0
        self.update()

    def _ratio_at(self, x: float) -> float:
        return max(0.0, min(1.0, x / max(1.0, float(self.width()))))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            r = self._ratio_at(event.position().x())
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._dragging_ab = True
                self._ab_anchor = r
                self.ab_start = r
                self.ab_end = r
            else:
                self._dragging_seek = True
                self.progress = r
                self.seek_requested.emit(r)
            self.update()

    def mouseMoveEvent(self, event):
        r = self._ratio_at(event.position().x())
        self._hover_ratio = r
        if self._dragging_ab:
            self.ab_start = min(self._ab_anchor, r)
            self.ab_end = max(self._ab_anchor, r)
        elif self._dragging_seek:
            self.progress = r
            self.seek_requested.emit(r)
        self.update()

    def mouseReleaseEvent(self, event):
        if self._dragging_ab:
            self._dragging_ab = False
            if (self.ab_end - self.ab_start) >= 0.02:
                self.ab_region_selected.emit(self.ab_start, self.ab_end)
            else:
                self.clear_ab_loop()
        self._dragging_seek = False
        self.update()

    def leaveEvent(self, event):
        self._hover_ratio = -1.0
        self.update()

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w <= 12 or h <= 12:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(16, 19, 26, 115))
        p.drawRoundedRect(QRectF(0, 0, w, h), 6, 6)

        if self.ab_start >= 0.0 and self.ab_end > self.ab_start:
            x1, x2 = self.ab_start * w, self.ab_end * w
            p.setBrush(QColor(163, 113, 247, 50))
            p.drawRect(QRectF(x1, 2, x2 - x1, h - 4))
            p.setPen(QPen(QColor("#a371f7"), 1.2))
            p.drawLine(int(x1), 2, int(x1), h - 2)
            p.drawLine(int(x2), 2, int(x2), h - 2)
            p.setPen(Qt.PenStyle.NoPen)

        baseline = h * 0.64
        pad_x = 6.0
        usable_w = max(10.0, w - 2.0 * pad_x)

        target_pitch = 3.1
        draw_count = max(48, min(len(self.peaks), int(usable_w / target_pitch)))
        step = usable_w / float(draw_count)
        bar_w = max(1.3, min(2.0, step * 0.56))
        max_up = baseline - 5.0
        max_dn = (h - baseline) - 4.0

        played_top = QLinearGradient(0, 0, w, 0)
        played_top.setColorAt(0.0, QColor("#38bdf8"))
        played_top.setColorAt(0.55, QColor("#60a5fa"))
        played_top.setColorAt(1.0, QColor("#a855f7"))

        played_bot = QLinearGradient(0, 0, w, 0)
        played_bot.setColorAt(0.0, QColor(56, 189, 248, 95))
        played_bot.setColorAt(1.0, QColor(168, 85, 247, 95))

        unplayed_top = QColor(125, 142, 168, 165) if self.is_active else QColor(105, 118, 142, 145)
        unplayed_bot = QColor(105, 118, 142, 65)
        hover_top = QColor(165, 185, 215, 200)
        hover_bot = QColor(145, 165, 195, 85)

        src_n = len(self.peaks)
        for i in range(draw_count):
            idx_src = int((i / float(draw_count)) * src_n)
            amp = self.peaks[min(src_n - 1, idx_src)]
            ratio = (i + 0.5) / float(draw_count)
            x = pad_x + i * step
            up_h = max(2.0, amp * max_up)
            dn_h = max(1.2, amp * max_dn)

            is_played = self.is_active and (ratio <= self.progress)
            is_hov = (not is_played) and (self._hover_ratio >= 0.0 and ratio <= self._hover_ratio)

            p.setBrush(played_top if is_played else (hover_top if is_hov else unplayed_top))
            p.drawRoundedRect(QRectF(x, baseline - up_h - 0.5, bar_w, up_h), bar_w * 0.45, bar_w * 0.45)

            p.setBrush(played_bot if is_played else (hover_bot if is_hov else unplayed_bot))
            p.drawRoundedRect(QRectF(x, baseline + 1.0, bar_w, dn_h), bar_w * 0.45, bar_w * 0.45)

        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawLine(int(pad_x), int(baseline), int(w - pad_x), int(baseline))

        if self.is_active:
            px = pad_x + self.progress * usable_w
            p.setPen(QPen(QColor("#ffffff"), 1.6))
            p.drawLine(int(px), 3, int(px), h - 3)

        if self._hover_ratio >= 0.0 and self.duration_sec > 0.0:
            hx = max(24, min(w - 44, int(self._hover_ratio * w)))
            t_str = fmt_mmss(self._hover_ratio * self.duration_sec)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 18, 26, 225))
            p.drawRoundedRect(QRectF(hx - 20, 2, 40, 15), 4, 4)
            p.setPen(QColor("#e2e8f0"))
            f = QFont()
            f.setPointSize(8)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRectF(hx - 20, 2, 40, 15), Qt.AlignmentFlag.AlignCenter, t_str)

        p.end()
