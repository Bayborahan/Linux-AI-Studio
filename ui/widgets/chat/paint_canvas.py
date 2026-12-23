"""Sohbet içi etkileşimli AI/Manuel Paint kanvası ve komut ayrıştırıcısı."""
import ast
import json
import os
import re
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QColorDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

_VALID_PAINT_OPS = {
    "bg", "background", "clear", "gradient", "sky",
    "line", "arrow", "rect", "rectangle", "box", "fillrect", "strokerect",
    "circle", "dot", "point", "ellipse", "oval", "arc",
    "path", "polyline", "polygon", "triangle", "star", "text", "label",
}


def _extract_op_name(d: dict) -> str:
    if not isinstance(d, dict):
        return ""
    return str(d.get("op") or d.get("type") or d.get("cmd") or d.get("shape") or d.get("tool") or "").strip().lower()


def _filter_paint_dicts(items: list) -> list:
    return [x for x in items if isinstance(x, dict) and _extract_op_name(x) in _VALID_PAINT_OPS]


def parse_paint_commands(raw_text: str) -> list:
    """JSON dizisi, kapsayıcı nesne, tek tırnaklı Python sözlüğü, NDJSON veya kesilmiş JSON'dan Paint hamlelerini okur."""
    if not raw_text or not raw_text.strip():
        return []

    cleaned = raw_text.strip()
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"(^|[\s,{}\[\]])//[^\n]*", r"\1", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)

    candidates = [cleaned]
    m_arr = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
    if m_arr and m_arr.group(0) != cleaned:
        candidates.append(m_arr.group(0))
    m_obj = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if m_obj and m_obj.group(0) != cleaned:
        candidates.append(m_obj.group(0))

    for cand in candidates:
        parsed = None
        try:
            parsed = json.loads(cand)
        except Exception:
            try:
                py_cand = re.sub(r"\btrue\b", "True", cand)
                py_cand = re.sub(r"\bfalse\b", "False", py_cand)
                py_cand = re.sub(r"\bnull\b", "None", py_cand)
                parsed = ast.literal_eval(py_cand)
            except Exception:
                parsed = None

        if isinstance(parsed, list):
            ops = _filter_paint_dicts(parsed)
            if ops:
                return ops
        elif isinstance(parsed, dict):
            for k in ("commands", "ops", "shapes", "draw", "elements", "items", "canvas", "instructions", "steps"):
                if isinstance(parsed.get(k), list):
                    ops = _filter_paint_dicts(parsed[k])
                    if ops:
                        return ops
            if _extract_op_name(parsed) in _VALID_PAINT_OPS:
                return [parsed]

    recovered = []
    for m in re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", cleaned):
        frag = re.sub(r",\s*\}", "}", m.group(0))
        obj = None
        try:
            obj = json.loads(frag)
        except Exception:
            try:
                py_f = re.sub(r"\btrue\b", "True", frag)
                py_f = re.sub(r"\bfalse\b", "False", py_f)
                py_f = re.sub(r"\bnull\b", "None", py_f)
                obj = ast.literal_eval(py_f)
            except Exception:
                obj = None
        if isinstance(obj, dict) and _extract_op_name(obj) in _VALID_PAINT_OPS:
            recovered.append(obj)

    return recovered


def split_unfenced_paint_segments(text: str) -> list:
    """
    Düz metin içindeki çitsiz 'paint [ {...}, ... ]' veya ham '[ {...}, ... ]' JSON dizilerini
    iç içe köşeli parantezleri (points: [[x,y],...]) dengeli sayarak ayırır.
    Dönüş: [("text", str), ("paint", ops_list, raw_json_str), ...]
    """
    segments = []
    n = len(text)
    pos = 0
    i = 0

    while i < n:
        ch = text[i]
        if ch == "[":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] == "{":
                depth = 0
                in_str = False
                str_q = ""
                esc = False
                end_idx = -1
                k = i
                while k < n:
                    c = text[k]
                    if in_str:
                        if esc:
                            esc = False
                        elif c == "\\":
                            esc = True
                        elif c == str_q:
                            in_str = False
                    else:
                        if c in ('"', "'"):
                            in_str = True
                            str_q = c
                        elif c == "[":
                            depth += 1
                        elif c == "]":
                            depth -= 1
                            if depth == 0:
                                end_idx = k
                                break
                    k += 1

                if end_idx != -1:
                    raw_arr = text[i:end_idx + 1]
                    ops = parse_paint_commands(raw_arr)
                    if ops:
                        before = text[pos:i]
                        before = re.sub(r"(?:^|\s)(?:paint|canvas|draw|json)\s*:?\s*$", "", before, flags=re.IGNORECASE)
                        if before.strip():
                            segments.append(("text", before.strip()))
                        segments.append(("paint", ops, raw_arr))
                        pos = end_idx + 1
                        i = pos
                        continue
        i += 1

    rem = text[pos:].strip()
    if rem:
        segments.append(("text", rem))
    return segments


class _PaintSurface(QWidget):
    ai_draw_progress = pyqtSignal(int, int)

    def __init__(self, width=680, height=320, parent=None):
        super().__init__(parent)
        self.setFixedSize(width, height)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.tool = "brush"
        self.pen_color = QColor("#38bdf8")
        self.pen_width = 4
        self.bg_color = QColor("#161820")
        self._canvas = QImage(width, height, QImage.Format.Format_ARGB32)
        self._canvas.fill(self.bg_color)
        self._history = []
        self._drawing = False
        self._start_pt = QPoint()
        self._last_pt = QPoint()
        self._preview_pt = QPoint()

        self._ai_queue = []
        self._ai_total = 0
        self._ai_done = 0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(85)
        self._anim_timer.timeout.connect(self._step_ai_draw)

    def push_undo(self):
        self._history.append(self._canvas.copy())
        if len(self._history) > 25:
            self._history.pop(0)

    def undo(self):
        if self._history:
            self._canvas = self._history.pop()
            self.update()

    def clear_canvas(self):
        self._anim_timer.stop()
        self.push_undo()
        self._canvas.fill(self.bg_color)
        self.update()

    def toggle_bg(self):
        self.push_undo()
        self.bg_color = QColor("#ffffff") if self.bg_color == QColor("#161820") else QColor("#161820")
        self._canvas.fill(self.bg_color)
        self.update()

    def export_image(self) -> QImage:
        return self._canvas.copy()

    def play_ai_commands(self, commands: list, animated: bool = True):
        if not commands:
            return
        self._anim_timer.stop()
        self.push_undo()
        self._canvas.fill(self.bg_color)
        self._ai_queue = list(commands)
        self._ai_total = len(commands)
        self._ai_done = 0
        self.update()
        if animated and len(commands) <= 140:
            self._anim_timer.start()
        else:
            while self._ai_queue:
                self._execute_ai_op(self._ai_queue.pop(0))
                self._ai_done += 1
            self.ai_draw_progress.emit(self._ai_done, self._ai_total)
            self.update()

    def _step_ai_draw(self):
        if not self._ai_queue:
            self._anim_timer.stop()
            return
        op = self._ai_queue.pop(0)
        self._execute_ai_op(op)
        self._ai_done += 1
        self.ai_draw_progress.emit(self._ai_done, self._ai_total)
        self.update()
        if not self._ai_queue:
            self._anim_timer.stop()

    @staticmethod
    def _num(d: dict, *keys, default=0.0) -> float:
        for k in keys:
            if k in d and d[k] is not None:
                try:
                    return float(d[k])
                except Exception:
                    pass
        return float(default)

    @staticmethod
    def _parse_color(val, fallback: str = "#38bdf8") -> QColor:
        s = str(val or "").strip()
        if s.lower().startswith("rgba(") and s.endswith(")"):
            try:
                parts = [float(x.strip()) for x in s[5:-1].split(",")]
                if len(parts) == 4:
                    a = int(parts[3] * 255) if parts[3] <= 1.0 else int(parts[3])
                    return QColor(int(parts[0]), int(parts[1]), int(parts[2]), max(0, min(255, a)))
            except Exception:
                pass
        if s.lower().startswith("rgb(") and s.endswith(")"):
            try:
                parts = [int(float(x.strip())) for x in s[4:-1].split(",")]
                if len(parts) == 3:
                    return QColor(parts[0], parts[1], parts[2])
            except Exception:
                pass
        c = QColor(s)
        return c if c.isValid() else QColor(fallback)

    def _execute_ai_op(self, d: dict):
        op = _extract_op_name(d)
        col_raw = d.get("color") or d.get("stroke") or d.get("stroke_color") or d.get("fill") or "#38bdf8"
        pen_col = self._parse_color(col_raw, "#38bdf8")

        fill_val = d.get("fill", False)
        fill_col = None
        if isinstance(fill_val, str) and fill_val.lower() not in ("", "none", "false", "transparent"):
            fill_col = self._parse_color(fill_val, pen_col.name())
        elif fill_val is True or op == "fillrect":
            fill_col = QColor(pen_col)
        elif isinstance(d.get("fill_color"), str) and d["fill_color"]:
            fill_col = self._parse_color(d["fill_color"], pen_col.name())

        explicit_stroke = any(k in d for k in ("stroke", "stroke_color", "stroke_width", "line_width", "lineWidth", "thickness", "lw"))
        stroke_w = max(1.0, self._num(d, "stroke_width", "line_width", "lineWidth", "thickness", "lw", default=3.0))
        alpha = d.get("alpha", d.get("opacity", None))

        p = QPainter(self._canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if alpha is not None:
            try:
                p.setOpacity(max(0.05, min(1.0, float(alpha))))
            except Exception:
                pass

        if str(d.get("stroke", "")).lower() == "none":
            p.setPen(Qt.PenStyle.NoPen)
        elif fill_col and fill_col.isValid() and (not explicit_stroke) and op not in ("line", "arrow", "text", "label"):
            p.setPen(Qt.PenStyle.NoPen)
        else:
            p.setPen(QPen(pen_col, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

        if fill_col and fill_col.isValid():
            p.setBrush(fill_col)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)

        try:
            if op in ("bg", "background", "clear"):
                bgc = self._parse_color(d.get("color") or d.get("fill") or "#161820", "#161820")
                self.bg_color = bgc
                self._canvas.fill(bgc)
            elif op in ("gradient", "sky"):
                c1 = self._parse_color(d.get("from") or d.get("color1") or d.get("top") or "#090d1f", "#090d1f")
                c2 = self._parse_color(d.get("to") or d.get("color2") or d.get("bottom") or "#1e293b", "#1e293b")
                x, y = self._num(d, "x", default=0.0), self._num(d, "y", default=0.0)
                w = self._num(d, "w", "width", default=float(self.width()))
                h = self._num(d, "h", "height", default=float(self.height()))
                grad = QLinearGradient(x, y, x, y + h)
                grad.setColorAt(0.0, c1)
                grad.setColorAt(1.0, c2)
                p.fillRect(QRectF(x, y, w, h), grad)
            elif op == "line":
                x1, y1 = self._num(d, "x1", "x"), self._num(d, "y1", "y")
                x2, y2 = self._num(d, "x2"), self._num(d, "y2")
                p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            elif op == "arrow":
                x1, y1 = self._num(d, "x1", "x"), self._num(d, "y1", "y")
                x2, y2 = self._num(d, "x2"), self._num(d, "y2")
                p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
                dx, dy = x2 - x1, y2 - y1
                length = max(1.0, (dx * dx + dy * dy) ** 0.5)
                ux, uy = dx / length, dy / length
                ah = max(10.0, stroke_w * 3.0)
                left = QPointF(x2 - ah * ux + ah * 0.5 * uy, y2 - ah * uy - ah * 0.5 * ux)
                right = QPointF(x2 - ah * ux - ah * 0.5 * uy, y2 - ah * uy + ah * 0.5 * ux)
                p.setBrush(pen_col)
                p.drawPolygon(QPolygonF([QPointF(x2, y2), left, right]))
            elif op in ("rect", "rectangle", "box", "fillrect", "strokerect"):
                x, y = self._num(d, "x", "x1"), self._num(d, "y", "y1")
                if "w" in d or "width" in d:
                    w = self._num(d, "w", "width", default=80.0)
                    h = self._num(d, "h", "height", default=50.0)
                elif "x2" in d and "y2" in d:
                    w = self._num(d, "x2") - x
                    h = self._num(d, "y2") - y
                else:
                    w, h = 80.0, 50.0
                rad = self._num(d, "rx", "radius", default=0.0)
                rect = QRectF(x, y, w, h).normalized()
                if rad > 0:
                    p.drawRoundedRect(rect, rad, rad)
                else:
                    p.drawRect(rect)
            elif op in ("circle", "dot", "point"):
                cx, cy = self._num(d, "x", "cx"), self._num(d, "y", "cy")
                r = self._num(d, "r", "radius", default=(2.0 if op in ("dot", "point") else 20.0))
                if op in ("dot", "point") and not fill_col:
                    p.setBrush(pen_col)
                p.drawEllipse(QPointF(cx, cy), r, r)
            elif op in ("ellipse", "oval"):
                cx, cy = self._num(d, "x", "cx"), self._num(d, "y", "cy")
                rx = self._num(d, "rx", "w", "width", default=40.0)
                ry = self._num(d, "ry", "h", "height", default=25.0)
                p.drawEllipse(QPointF(cx, cy), rx, ry)
            elif op == "arc":
                cx, cy = self._num(d, "x", "cx"), self._num(d, "y", "cy")
                r = self._num(d, "r", "radius", default=30.0)
                start_deg = self._num(d, "start", "start_angle", default=0.0)
                span_deg = self._num(d, "span", "sweep", default=180.0)
                p.drawArc(QRectF(cx - r, cy - r, r * 2, r * 2), int(start_deg * 16), int(span_deg * 16))
            elif op in ("path", "polyline", "polygon", "triangle", "star"):
                pts_raw = d.get("points") or d.get("pts") or []
                qpts = []
                if isinstance(pts_raw, list) and pts_raw and all(isinstance(v, (int, float)) for v in pts_raw):
                    for idx in range(0, len(pts_raw) - 1, 2):
                        qpts.append(QPointF(float(pts_raw[idx]), float(pts_raw[idx + 1])))
                else:
                    for pt in pts_raw:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            qpts.append(QPointF(float(pt[0]), float(pt[1])))
                        elif isinstance(pt, dict) and "x" in pt and "y" in pt:
                            qpts.append(QPointF(float(pt["x"]), float(pt["y"])))
                if len(qpts) >= 2:
                    if op in ("polygon", "triangle", "star") or d.get("closed"):
                        p.drawPolygon(QPolygonF(qpts))
                    else:
                        p.drawPolyline(QPolygonF(qpts))
            elif op in ("text", "label"):
                x, y = self._num(d, "x", "cx"), self._num(d, "y", "cy")
                txt = str(d.get("text") or d.get("label") or "")
                fs = int(max(8, min(72, self._num(d, "size", "font_size", default=15))))
                f = QFont()
                f.setPointSize(fs)
                if d.get("bold", True):
                    f.setBold(True)
                p.setFont(f)
                p.setPen(pen_col)
                p.drawText(QPointF(x, y), txt)
        except Exception:
            pass
        finally:
            p.end()

    def _draw_shape(self, painter: QPainter, p1: QPoint, p2: QPoint):
        col = self.bg_color if self.tool == "eraser" else self.pen_color
        w = self.pen_width * 3 if self.tool == "eraser" else self.pen_width
        pen = QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.tool in ("brush", "eraser", "line"):
            painter.drawLine(p1, p2)
        elif self.tool == "rect":
            painter.drawRect(QRectF(QPointF(p1), QPointF(p2)).normalized())
        elif self.tool == "arrow":
            painter.drawLine(p1, p2)
            dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
            length = max(1.0, (dx * dx + dy * dy) ** 0.5)
            ux, uy = dx / length, dy / length
            ah = max(10.0, w * 3.0)
            left = QPointF(p2.x() - ah * ux + ah * 0.5 * uy, p2.y() - ah * uy - ah * 0.5 * ux)
            right = QPointF(p2.x() - ah * ux - ah * 0.5 * uy, p2.y() - ah * uy + ah * 0.5 * ux)
            painter.setBrush(col)
            painter.drawPolygon(QPolygonF([QPointF(p2), left, right]))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.push_undo()
            self._drawing = True
            self._start_pt = event.position().toPoint()
            self._last_pt = self._start_pt
            self._preview_pt = self._start_pt
            if self.tool in ("brush", "eraser"):
                p = QPainter(self._canvas)
                self._draw_shape(p, self._last_pt, self._last_pt)
                p.end()
                self.update()

    def mouseMoveEvent(self, event):
        if self._drawing:
            cur = event.position().toPoint()
            if self.tool in ("brush", "eraser"):
                p = QPainter(self._canvas)
                self._draw_shape(p, self._last_pt, cur)
                p.end()
                self._last_pt = cur
            else:
                self._preview_pt = cur
            self.update()

    def mouseReleaseEvent(self, event):
        if self._drawing and event.button() == Qt.MouseButton.LeftButton:
            end_pt = event.position().toPoint()
            if self.tool in ("line", "rect", "arrow"):
                p = QPainter(self._canvas)
                self._draw_shape(p, self._start_pt, end_pt)
                p.end()
            self._drawing = False
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.drawImage(0, 0, self._canvas)
        if self._drawing and self.tool in ("line", "rect", "arrow"):
            self._draw_shape(p, self._start_pt, self._preview_pt)
        p.end()


class InlinePaintCanvas(QFrame):
    attach_sketch_requested = pyqtSignal(str)

    def __init__(self, ai_commands: list = None, raw_json: str = "", parent=None):
        super().__init__(parent)
        self.setProperty("class", "paint-card")
        self._tool_btns = {}
        self._ai_commands = list(ai_commands or [])
        self._raw_json = raw_json.strip() or (json.dumps(self._ai_commands, indent=2, ensure_ascii=False) if self._ai_commands else "")
        self._init_ui()
        if self._ai_commands:
            QTimer.singleShot(120, lambda: self.surface.play_ai_commands(self._ai_commands, animated=True))

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(5)
        title_txt = "🎨 AI Paint Kanvası (Düzenlenebilir)" if self._ai_commands else "🎨 Sohbet İçi Paint & Eskiz Kanvası"
        self.title_lbl = QLabel(title_txt)
        self.title_lbl.setProperty("role", "section-title")
        top.addWidget(self.title_lbl)
        top.addStretch()

        if self._ai_commands:
            replay_b = QPushButton("▶ Tekrar İzle")
            replay_b.setProperty("class", "mini-btn")
            replay_b.clicked.connect(lambda: self.surface.play_ai_commands(self._ai_commands, animated=True))
            top.addWidget(replay_b)

            self.code_btn = QPushButton("Kodu Gör")
            self.code_btn.setProperty("class", "mini-btn")
            self.code_btn.clicked.connect(self._toggle_code_editor)
            top.addWidget(self.code_btn)

        for t_id, t_lbl_txt in [("brush", "✏ Fırça"), ("line", "╱ Çizgi"), ("rect", "▭ Kutu"), ("arrow", "➜ Ok"), ("eraser", "⌫ Silgi")]:
            b = QPushButton(t_lbl_txt)
            b.setProperty("class", "mini-btn")
            b.setCheckable(True)
            b.setChecked(t_id == "brush")
            b.clicked.connect(lambda _c, k=t_id: self._select_tool(k))
            self._tool_btns[t_id] = b
            top.addWidget(b)

        if not self._ai_commands:
            close_b = QPushButton("✖")
            close_b.setProperty("class", "mini-btn")
            close_b.setFixedWidth(26)
            close_b.clicked.connect(self.deleteLater)
            top.addWidget(close_b)
        layout.addLayout(top)

        bar2 = QHBoxLayout()
        bar2.setSpacing(4)
        for hx in ("#ffffff", "#111111", "#ef4444", "#f59e0b", "#22c55e", "#38bdf8", "#a855f7", "#ec4899"):
            cb = QPushButton()
            cb.setFixedSize(20, 20)
            cb.setStyleSheet(f"background-color: {hx}; border: 1px solid #666; border-radius: 10px;")
            cb.clicked.connect(lambda _c, h=hx: self._set_color(QColor(h)))
            bar2.addWidget(cb)

        pick_c = QPushButton("Renk...")
        pick_c.setProperty("class", "mini-btn")
        pick_c.clicked.connect(self._pick_color)
        bar2.addWidget(pick_c)
        bar2.addSpacing(8)
        bar2.addWidget(QLabel("Kalınlık:"))
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(1, 24)
        self.size_slider.setValue(4)
        self.size_slider.setFixedWidth(85)
        self.size_slider.valueChanged.connect(lambda v: setattr(self.surface, "pen_width", v))
        bar2.addWidget(self.size_slider)
        bar2.addStretch()

        b_undo = QPushButton("↶ Geri Al")
        b_undo.setProperty("class", "mini-btn")
        b_undo.clicked.connect(lambda: self.surface.undo())
        b_bg = QPushButton("Zemin")
        b_bg.setProperty("class", "mini-btn")
        b_bg.clicked.connect(lambda: self.surface.toggle_bg())
        b_clr = QPushButton("Temizle")
        b_clr.setProperty("class", "mini-btn")
        b_clr.clicked.connect(lambda: self.surface.clear_canvas())
        for w in (b_undo, b_bg, b_clr):
            bar2.addWidget(w)
        layout.addLayout(bar2)

        self.surface = _PaintSurface(680, 320, self)
        self.surface.ai_draw_progress.connect(self._on_ai_draw_progress)
        surf_scroll = QScrollArea()
        surf_scroll.setWidgetResizable(False)
        surf_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        surf_scroll.setMinimumHeight(334)
        surf_scroll.setMaximumHeight(346)
        surf_scroll.setWidget(self.surface)
        layout.addWidget(surf_scroll)

        self.code_wrap = QWidget()
        self.code_wrap.setVisible(False)
        cl = QVBoxLayout(self.code_wrap)
        cl.setContentsMargins(0, 4, 0, 0)
        cl.setSpacing(4)
        self.json_edit = QTextEdit()
        self.json_edit.setObjectName("TerminalBox")
        self.json_edit.setFixedHeight(140)
        self.json_edit.setPlainText(self._raw_json)
        cl.addWidget(self.json_edit)
        c_row = QHBoxLayout()
        c_row.addStretch()
        redraw_btn = QPushButton("Yeniden Çiz ✓")
        redraw_btn.setProperty("class", "primary-btn")
        redraw_btn.clicked.connect(self._apply_edited_json)
        c_row.addWidget(redraw_btn)
        cl.addLayout(c_row)
        layout.addWidget(self.code_wrap)

        foot = QHBoxLayout()
        self.progress_lbl = QLabel("")
        self.progress_lbl.setProperty("role", "model-meta")
        save_btn = QPushButton("PNG Kaydet")
        save_btn.clicked.connect(self._save_png)
        send_btn = QPushButton("Modele Gönder (Vision Eki) →")
        send_btn.setProperty("class", "primary-btn")
        send_btn.clicked.connect(self._send_to_chat)
        foot.addWidget(save_btn)
        foot.addWidget(self.progress_lbl, 1)
        foot.addWidget(send_btn)
        layout.addLayout(foot)

    def _toggle_code_editor(self):
        vis = not self.code_wrap.isVisible()
        self.code_wrap.setVisible(vis)
        if hasattr(self, "code_btn"):
            self.code_btn.setText("Kodu Gizle" if vis else "Kodu Gör")

    def _apply_edited_json(self):
        ops = parse_paint_commands(self.json_edit.toPlainText())
        if ops:
            self._ai_commands = ops
            self.surface.play_ai_commands(ops, animated=True)
        else:
            self.progress_lbl.setText("⚠ Geçerli Paint JSON komutu bulunamadı.")

    @pyqtSlot(int, int)
    def _on_ai_draw_progress(self, done: int, total: int):
        if done < total:
            self.progress_lbl.setText(f"✏ Model çiziyor... ({done}/{total} hamle)")
        else:
            self.progress_lbl.setText(f"✓ Çizim tamamlandı ({total} hamle) — Fırçayla düzenleyebilirsiniz")

    def _select_tool(self, key: str):
        self.surface.tool = key
        for k, btn in self._tool_btns.items():
            btn.setChecked(k == key)

    def _set_color(self, col: QColor):
        self.surface.pen_color = col
        if self.surface.tool == "eraser":
            self._select_tool("brush")

    def _pick_color(self):
        c = QColorDialog.getColor(self.surface.pen_color, self, "Fırça Rengi")
        if c.isValid():
            self._set_color(c)

    def _save_png(self):
        fp, _ = QFileDialog.getSaveFileName(self, "Eskizi Kaydet", os.path.expanduser("~/paint_cizim.png"), "PNG (*.png)")
        if fp:
            self.surface.export_image().save(fp, "PNG")

    def _send_to_chat(self):
        out_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/chat_artifacts"))
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = str(out_dir / f"sketch_{int(time.time() * 1000)}.png")
        self.surface.export_image().save(fp, "PNG")
        self.attach_sketch_requested.emit(fp)
