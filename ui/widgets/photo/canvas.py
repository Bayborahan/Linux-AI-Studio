import os
from PyQt6.QtWidgets import QWidget, QPushButton, QHBoxLayout, QSizePolicy
from PyQt6.QtGui import QPolygonF, QPainter, QPixmap, QImage, QColor, QPen, QFont
from PyQt6.QtCore import Qt, QPointF, QRectF, QSize, pyqtSignal
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class InteractivePhotoCanvas(QWidget):
    """
    Profesyonel etkileşimli görsel tuvali:
      - Fare tekerleği ile akıcı imleç odaklı zoom (%10 - %800)
      - Sol tıkla sürükleyip kaydırma (pan), çift tıkla ekrana sığdırma
      - Sürükle-bırak ile dışarıdan görsel açma
      - Sağ altta SVG yüzen butonlar: Ekrana Sığdır, Kaydet, Orijinal/Filtreli Karşılaştır, Sil
    """
    zoom_changed = pyqtSignal(int)
    file_dropped = pyqtSignal(str)
    save_clicked = pyqtSignal()
    compare_toggled = pyqtSignal(bool)
    delete_clicked = pyqtSignal()
    mask_changed = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(340)

        self._pixmap = QPixmap()
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._dragging = False
        self._drag_last = QPointF()
        self._auto_fit = True
        self._show_grid = False
        self._bg_mode = "dark"
        self._compare_active = False
        self._is_live_preview = False
        self._live_preview_text = ""
        self._mask_mode = False
        self._brush_size = 48
        self._painting_mask = False
        self._erasing_mask = False
        self._last_img_pt = None
        self._mask_img = QImage()
        self._mask_overlay_img = QImage()
        self._before_pixmap = QPixmap()
        self._split_enabled = False
        self._split_pos = 0.5
        self._dragging_split = False
        self._has_mask = False

        # Sağ altta SVG yüzen aksiyon çubuğu
        self._overlay = QWidget(self)
        self._overlay.setStyleSheet("background: transparent;")
        ol = QHBoxLayout(self._overlay)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(6)

        self.btn_fit = self._make_fab("photo_fit.svg", "#cbd5e1", "Ekrana Sığdır (Zoom Sıfırla)")
        self.btn_fit.clicked.connect(self.fit_to_view)

        self.btn_save = self._make_fab("music_download.svg", "#3fb950", "Görseli Dışa Aktar / Kaydet (Aktif filtreler dahil)")
        self.btn_save.clicked.connect(self.save_clicked.emit)

        self.btn_compare = self._make_fab("photo_eye.svg", "#38bdf8", "Orijinal ile Karşılaştır (Aktifken filtreler geçici gizlenir)")
        self.btn_compare.setCheckable(True)
        self.btn_compare.toggled.connect(self._on_compare_toggled)

        self.btn_del = self._make_fab("music_trash.svg", "#f85149", "Aktif Görseli Sil")
        self.btn_del.clicked.connect(self.delete_clicked.emit)

        for b in (self.btn_fit, self.btn_save, self.btn_compare, self.btn_del):
            ol.addWidget(b)
        self._overlay.adjustSize()
        self._overlay.setVisible(False)
        i18n.language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()

    def retranslate_ui(self):
        self.btn_fit.setToolTip(i18n.tr("photo.fab_fit_tip", "Ekrana Sığdır (Zoom Sıfırla)"))
        self.btn_save.setToolTip(i18n.tr("photo.fab_save_tip", "Görseli Dışa Aktar / Kaydet (Aktif filtreler dahil)"))
        self.btn_compare.setToolTip(i18n.tr("photo.fab_compare_tip", "Orijinal ile Karşılaştır (Aktifken filtreler geçici gizlenir)"))
        self.btn_del.setToolTip(i18n.tr("photo.fab_del_tip", "Aktif Görseli Sil"))
        self.update()

    def _make_fab(self, svg_name: str, color_hex: str, tip: str) -> QPushButton:
        b = QPushButton(self._overlay)
        b.setProperty("class", "photo-fab-btn")
        b.setFixedSize(36, 36)
        b.setIcon(load_svg_icon(svg_name, color_hex, 16))
        b.setIconSize(QSize(16, 16))
        b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def _on_compare_toggled(self, checked: bool):
        self._compare_active = checked
        self.btn_compare.setIcon(load_svg_icon("photo_eye.svg", "#ffffff" if checked else "#38bdf8", 16))
        self.compare_toggled.emit(checked)
        self.update()

    def set_compare_active(self, active: bool):
        self._compare_active = bool(active)
        self.btn_compare.blockSignals(True)
        self.btn_compare.setChecked(self._compare_active)
        self.btn_compare.setIcon(load_svg_icon("photo_eye.svg", "#ffffff" if self._compare_active else "#38bdf8", 16))
        self.btn_compare.blockSignals(False)
        self.update()

    def set_grid_visible(self, visible: bool):
        self._show_grid = bool(visible)
        self.update()

    def set_mask_mode(self, enabled: bool):
        self._mask_mode = bool(enabled)
        if self._mask_mode and not self._pixmap.isNull():
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor if not self._pixmap.isNull() else Qt.CursorShape.ArrowCursor)
        self.update()

    def set_brush_size(self, px: int):
        self._brush_size = max(8, min(220, int(px)))

    def has_mask(self) -> bool:
        return bool(self._has_mask and not self._mask_img.isNull())

    def clear_mask(self):
        if not self._pixmap.isNull():
            self._mask_img = QImage(self._pixmap.size(), QImage.Format.Format_Grayscale8)
            self._mask_img.fill(0)
            self._mask_overlay_img = QImage(self._pixmap.size(), QImage.Format.Format_ARGB32)
            self._mask_overlay_img.fill(Qt.GlobalColor.transparent)
        else:
            self._mask_img = QImage()
            self._mask_overlay_img = QImage()
        self._has_mask = False
        self.mask_changed.emit(False)
        self.update()

    def set_before_pixmap(self, pm_or_path):
        """Karşılaştırma için önceki görseli atar."""
        if isinstance(pm_or_path, str) and os.path.isfile(pm_or_path):
            self._before_pixmap = QPixmap(pm_or_path)
        elif isinstance(pm_or_path, QPixmap):
            self._before_pixmap = QPixmap(pm_or_path)
        else:
            self._before_pixmap = QPixmap()
        if self._before_pixmap.isNull():
            self._split_enabled = False
        self.update()

    def set_split_mode(self, enabled: bool):
        self._split_enabled = bool(enabled) and not self._before_pixmap.isNull()
        if not self._split_enabled:
            self._dragging_split = False
        self.update()

    def is_split_mode(self) -> bool:
        return bool(self._split_enabled)

    def invert_mask(self) -> bool:
        """Maskeyi tersine çevirir (PyQt6 uyumlu: boyanan yerler korunur, boyanmayanlar seçilir)."""
        if self._pixmap.isNull():
            return False
        if self._mask_img.isNull() or self._mask_img.size() != self._pixmap.size():
            self._mask_img = QImage(self._pixmap.size(), QImage.Format.Format_Grayscale8)
            self._mask_img.fill(0)
        self._mask_img.invertPixels()

        w, h = self._mask_img.width(), self._mask_img.height()
        alpha_img = QImage(
            self._mask_img.constBits(), w, h, self._mask_img.bytesPerLine(), QImage.Format.Format_Alpha8
        ).copy()
        overlay = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        overlay.fill(QColor(192, 132, 252, 135))
        p = QPainter(overlay)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        p.drawImage(0, 0, alpha_img)
        p.end()
        self._mask_overlay_img = overlay
        self._has_mask = True
        self.mask_changed.emit(True)
        self.update()
        return True

    def export_mask_png(self, dst_path: str) -> bool:
        if not self.has_mask():
            return False
        return bool(self._mask_img.save(dst_path, "PNG"))

    def _widget_to_img_pt(self, wpt: QPointF):
        if self._pixmap.isNull():
            return None
        dw = self._pixmap.width() * self._zoom
        dh = self._pixmap.height() * self._zoom
        dx = (self.width() - dw) / 2.0 + self._pan.x()
        dy = (self.height() - dh) / 2.0 + self._pan.y()
        ix = (wpt.x() - dx) / max(self._zoom, 1e-4)
        iy = (wpt.y() - dy) / max(self._zoom, 1e-4)
        if ix < -self._brush_size or iy < -self._brush_size or ix > self._pixmap.width() + self._brush_size or iy > self._pixmap.height() + self._brush_size:
            return None
        return QPointF(max(0.0, min(float(self._pixmap.width()), ix)), max(0.0, min(float(self._pixmap.height()), iy)))

    def _paint_mask_stroke(self, p1: QPointF, p2: QPointF, erase: bool = False):
        if self._pixmap.isNull():
            return
        if self._mask_img.isNull() or self._mask_img.size() != self._pixmap.size():
            self._mask_img = QImage(self._pixmap.size(), QImage.Format.Format_Grayscale8)
            self._mask_img.fill(0)
            self._mask_overlay_img = QImage(self._pixmap.size(), QImage.Format.Format_ARGB32)
            self._mask_overlay_img.fill(Qt.GlobalColor.transparent)

        bw = max(4.0, float(self._brush_size) / max(self._zoom, 0.2))
        pm = QPainter(self._mask_img)
        pm.setRenderHint(QPainter.RenderHint.Antialiasing)
        pm.setPen(QPen(Qt.GlobalColor.black if erase else Qt.GlobalColor.white, bw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        pm.drawLine(p1, p2)
        pm.end()

        po = QPainter(self._mask_overlay_img)
        po.setRenderHint(QPainter.RenderHint.Antialiasing)
        if erase:
            po.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            po.setPen(QPen(Qt.GlobalColor.transparent, bw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        else:
            po.setPen(QPen(QColor(168, 85, 247, 135), bw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        po.drawLine(p1, p2)
        po.end()

        if not erase and not self._has_mask:
            self._has_mask = True
            self.mask_changed.emit(True)
        self.update()

    def set_bg_mode(self, mode: str):
        if mode in ("dark", "checker", "light"):
            self._bg_mode = mode
            self.update()

    def set_pixmap(self, pixmap: QPixmap, reset_view: bool = True):
        self._is_live_preview = False
        self._live_preview_text = ""
        self._pixmap = pixmap if (pixmap and not pixmap.isNull()) else QPixmap()
        has_img = not self._pixmap.isNull()
        self._overlay.setVisible(has_img)
        if not has_img:
            self.set_compare_active(False)
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
            self.zoom_changed.emit(100)
        elif reset_view:
            self.set_compare_active(False)
            self.clear_mask()
            self.fit_to_view()
        self.update()

    def set_live_preview(self, pixmap: QPixmap, status_text: str = ""):
        if not pixmap or pixmap.isNull():
            return
        self._is_live_preview = True
        self._live_preview_text = status_text or "CANLI ÖNİZLEME • Üretim sürüyor..."
        self._pixmap = pixmap
        self._overlay.setVisible(False)
        self.set_compare_active(False)
        self.fit_to_view()
        self.update()

    def update_live_preview_text(self, status_text: str):
        if self._is_live_preview:
            self._live_preview_text = status_text
            self.update()

    def clear(self):
        self.set_pixmap(QPixmap(), reset_view=True)

    def fit_to_view(self):
        if self._pixmap.isNull():
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
            self.zoom_changed.emit(100)
            return
        pad = 32
        aw = max(60, self.width() - pad)
        ah = max(60, self.height() - pad)
        max_cap = 8.0 if self._is_live_preview else 1.0
        scale = min(aw / float(self._pixmap.width()), ah / float(self._pixmap.height()), max_cap)
        self._zoom = max(0.1, scale)
        self._pan = QPointF(0.0, 0.0)
        self._auto_fit = True
        self.zoom_changed.emit(int(round(self._zoom * 100)))
        self.update()

    def _reposition_overlay(self):
        self._overlay.adjustSize()
        ow, oh = self._overlay.width(), self._overlay.height()
        self._overlay.move(max(8, self.width() - ow - 16), max(8, self.height() - oh - 16))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_overlay()
        if self._auto_fit and not self._pixmap.isNull():
            self.fit_to_view()

    def wheelEvent(self, event):
        if self._pixmap.isNull():
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.14 if delta > 0 else (1.0 / 1.14)
        old_z = self._zoom
        new_z = max(0.10, min(8.0, old_z * factor))
        if abs(new_z - old_z) < 1e-4:
            return
        cursor = event.position()
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        rel = cursor - (center + self._pan)
        self._pan -= rel * ((new_z / old_z) - 1.0)
        self._zoom = new_z
        self._auto_fit = False
        self.zoom_changed.emit(int(round(self._zoom * 100)))
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if self._split_enabled and not self._before_pixmap.isNull() and not self._pixmap.isNull():
            dw = self._pixmap.width() * self._zoom
            dx = (self.width() - dw) / 2.0 + self._pan.x()
            split_x = dx + dw * self._split_pos
            if abs(event.position().x() - split_x) <= 22:
                self._dragging_split = True
                event.accept()
                return
        if self._pixmap.isNull():
            return
        if self._mask_mode and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            ipt = self._widget_to_img_pt(event.position())
            if ipt is not None:
                self._painting_mask = True
                self._erasing_mask = (event.button() == Qt.MouseButton.RightButton)
                self._last_img_pt = ipt
                self._paint_mask_stroke(ipt, ipt, erase=self._erasing_mask)
                event.accept()
                return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._dragging = True
            self._drag_last = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._split_enabled and self._dragging_split:
            dw = self._pixmap.width() * self._zoom
            dx = (self.width() - dw) / 2.0 + self._pan.x()
            rel = (event.position().x() - dx) / max(dw, 1.0)
            self._split_pos = max(0.03, min(0.97, rel))
            self.update()
            event.accept()
            return
        elif self._split_enabled and not self._before_pixmap.isNull() and not self._pixmap.isNull():
            dw = self._pixmap.width() * self._zoom
            dx = (self.width() - dw) / 2.0 + self._pan.x()
            split_x = dx + dw * self._split_pos
            if abs(event.position().x() - split_x) <= 14:
                self.setCursor(Qt.CursorShape.SplitHCursor)
            elif self.cursor().shape() == Qt.CursorShape.SplitHCursor:
                self.unsetCursor()
        if self._painting_mask and self._mask_mode:
            ipt = self._widget_to_img_pt(event.position())
            if ipt is not None and self._last_img_pt is not None:
                self._paint_mask_stroke(self._last_img_pt, ipt, erase=self._erasing_mask)
                self._last_img_pt = ipt
            event.accept()
            return
        if self._dragging:
            cur = event.position()
            self._pan += (cur - self._drag_last)
            self._drag_last = cur
            self._auto_fit = False
            self.update()

    def mouseReleaseEvent(self, event):
        if self._dragging_split:
            self._dragging_split = False
            event.accept()
            return
        if self._painting_mask:
            self._painting_mask = False
            self._erasing_mask = False
            self._last_img_pt = None
            event.accept()
            return
        if self._dragging:
            self._dragging = False
            if self._mask_mode and not self._pixmap.isNull():
                self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.setCursor(Qt.CursorShape.OpenHandCursor if not self._pixmap.isNull() else Qt.CursorShape.ArrowCursor)

    def mouseDoubleClickEvent(self, event):
        if not self._pixmap.isNull():
            self.fit_to_view()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                fp = u.toLocalFile()
                if os.path.isfile(fp) and fp.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
                    self.file_dropped.emit(fp)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        if self._bg_mode == "light":
            p.fillRect(0, 0, w, h, QColor("#e8ebf0"))
            dot_col = QColor(140, 150, 168, 90)
        elif self._bg_mode == "checker":
            tile = 16
            c1, c2 = QColor("#252832"), QColor("#1b1e26")
            for y in range(0, h, tile):
                for x in range(0, w, tile):
                    p.fillRect(x, y, tile, tile, c1 if ((x // tile + y // tile) % 2 == 0) else c2)
            dot_col = None
        else:
            p.fillRect(0, 0, w, h, QColor("#111318"))
            dot_col = QColor(255, 255, 255, 22)

        if dot_col is not None:
            p.setPen(QPen(dot_col, 1.4))
            step = 22
            for y in range(11, h, step):
                for x in range(11, w, step):
                    p.drawPoint(x, y)

        if self._pixmap.isNull():
            cx, cy = w / 2.0, h / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 16 if self._bg_mode != "light" else 35))
            p.drawEllipse(QPointF(cx, cy - 26), 28, 28)

            pix_ic = load_svg_icon("photo_import.svg", "#8f98a8", 22).pixmap(26, 26)
            p.drawPixmap(int(cx - 13), int(cy - 39), pix_ic)

            f_t = QFont(); f_t.setPointSize(11); f_t.setBold(True)
            p.setFont(f_t)
            p.setPen(QColor("#cbd5e1" if self._bg_mode != "light" else "#334155"))
            p.drawText(QRectF(0, cy + 12, w, 22), Qt.AlignmentFlag.AlignCenter, i18n.pick("Tuval Boş", "Canvas Empty"))

            f_s = QFont(); f_s.setPointSize(9)
            p.setFont(f_s)
            p.setPen(QColor("#64748b"))
            p.drawText(QRectF(0, cy + 34, w, 20), Qt.AlignmentFlag.AlignCenter, i18n.pick("Bir görsel üretin veya düzenlemek için buraya sürükleyip bırakın.", "Generate an image or drag & drop one here to edit."))
            p.end()
            return

        dw = self._pixmap.width() * self._zoom
        dh = self._pixmap.height() * self._zoom
        dx = (w - dw) / 2.0 + self._pan.x()
        dy = (h - dh) / 2.0 + self._pan.y()
        target = QRectF(dx, dy, dw, dh)

        p.setPen(QPen(QColor(53, 132, 228, 120), 1.2))
        p.drawRect(target.adjusted(-1, -1, 1, 1))
        if self._split_enabled and not self._before_pixmap.isNull() and not self._is_live_preview:
            split_x = dx + dw * self._split_pos
            p.save()
            p.setClipRect(QRectF(dx, dy, dw * self._split_pos, dh))
            p.drawPixmap(target, self._before_pixmap, QRectF(0, 0, self._before_pixmap.width(), self._before_pixmap.height()))
            p.restore()
            p.save()
            p.setClipRect(QRectF(split_x, dy, dw * (1.0 - self._split_pos), dh))
            p.drawPixmap(target, self._pixmap, QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))
            p.restore()
            p.setPen(QPen(QColor("#c084fc"), 2.0))
            p.drawLine(QPointF(split_x, dy), QPointF(split_x, dy + dh))
            mid_y = dy + dh / 2.0
            p.setBrush(QColor("#18181b"))
            p.setPen(QPen(QColor("#c084fc"), 2.0))
            p.drawEllipse(QPointF(split_x, mid_y), 14, 14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#f8fafc"))
            p.drawPolygon(QPolygonF([
                QPointF(split_x - 8, mid_y),
                QPointF(split_x - 3, mid_y - 4.5),
                QPointF(split_x - 3, mid_y + 4.5),
            ]))
            p.drawPolygon(QPolygonF([
                QPointF(split_x + 8, mid_y),
                QPointF(split_x + 3, mid_y - 4.5),
                QPointF(split_x + 3, mid_y + 4.5),
            ]))
            p.setBrush(QColor(0, 0, 0, 165))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(dx + 10, dy + 10, 66, 22), 4, 4)
            p.drawRoundedRect(QRectF(dx + dw - 76, dy + 10, 66, 22), 4, 4)
            p.setPen(QColor("#e4e4e7"))
            p.drawText(QRectF(dx + 10, dy + 10, 66, 22), Qt.AlignmentFlag.AlignCenter, i18n.pick("ÖNCESİ", "BEFORE"))
            p.drawText(QRectF(dx + dw - 76, dy + 10, 66, 22), Qt.AlignmentFlag.AlignCenter, i18n.pick("SONRASI", "AFTER"))
        else:
            p.drawPixmap(target, self._pixmap, QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))
        if self._has_mask and not self._mask_overlay_img.isNull() and not self._is_live_preview and not self._compare_active:
            p.drawImage(target, self._mask_overlay_img, QRectF(0, 0, self._mask_overlay_img.width(), self._mask_overlay_img.height()))

        if self._show_grid:
            p.setPen(QPen(QColor(255, 255, 255, 75), 1.0, Qt.PenStyle.DashLine))
            for k in (1, 2):
                gx = dx + dw * (k / 3.0)
                gy = dy + dh * (k / 3.0)
                p.drawLine(QPointF(gx, dy), QPointF(gx, dy + dh))
                p.drawLine(QPointF(dx, gy), QPointF(dx + dw, gy))

        if self._is_live_preview:
            txt = f"⚡ {self._live_preview_text}"
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(22, 27, 42, 225))
            rect_b = QRectF(14, 14, min(w - 28, max(240, len(txt) * 7.6 + 24)), 28)
            p.drawRoundedRect(rect_b, 7, 7)
            p.setPen(QPen(QColor("#a371f7"), 1.2))
            p.drawRoundedRect(rect_b, 7, 7)
            p.setPen(QColor("#d2a8ff"))
            f_lp = QFont(); f_lp.setPointSize(9); f_lp.setBold(True)
            p.setFont(f_lp)
            p.drawText(rect_b, Qt.AlignmentFlag.AlignCenter, txt)
        elif self._compare_active:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 18, 26, 215))
            p.drawRoundedRect(QRectF(14, 14, 152, 26), 6, 6)
            p.setPen(QColor("#38bdf8"))
            f_b = QFont(); f_b.setPointSize(9); f_b.setBold(True)
            p.setFont(f_b)
            p.drawText(QRectF(14, 14, 152, 26), Qt.AlignmentFlag.AlignCenter, i18n.pick("ORİJİNAL ÖNİZLEME", "ORIGINAL PREVIEW"))

        p.end()
