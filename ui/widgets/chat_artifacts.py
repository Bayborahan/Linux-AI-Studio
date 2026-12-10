import os
import re
import sys
import ast
import csv
import html as _html
import json
import time
import shutil
import tempfile
import threading
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QTextEdit, QApplication, QFileDialog, QInputDialog,
    QLineEdit, QSlider, QColorDialog, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QHeaderView
)
from PyQt6.QtGui import QPixmap, QImage, QPainter, QPen, QColor, QPolygonF, QFont, QLinearGradient
from PyQt6.QtCore import Qt, QPoint, QPointF, QRectF, QByteArray, QThread, pyqtSignal, pyqtSlot, QTimer
from PyQt6.QtSvg import QSvgRenderer
from core.terminal_runner import TerminalRunner
from core.command_safety import should_auto_run
from core.chat_renderers import (
    render_mermaid_to_svg,
    parse_tabular_data,
    parse_unified_diff,
    pretty_format_latex,
    render_latex_png_bytes,
)
from core.local_tts import LocalTTSSpeaker
from core.i18n import i18n

DESTRUCTIVE_KEYWORDS = (
    "sudo", "rm ", "mkfs", "dd ", "reboot", "shutdown", "poweroff",
    "kill", "> /dev/", "chmod -R", "chown -R", "mv /", ":(){"
)

_PY_MPL_SHIM = """import os as _os
_os.environ.setdefault("MPLBACKEND", "Agg")
try:
    import matplotlib.pyplot as _plt
    _fig_counter = [0]
    def _studio_show(*_a, **_kw):
        for _num in _plt.get_fignums():
            _fig_counter[0] += 1
            _plt.figure(_num).savefig(f"_studio_plot_{_fig_counter[0]}.png", dpi=140, bbox_inches="tight")
        _plt.close("all")
    _plt.show = _studio_show
except Exception:
    pass
"""

_IMPORT_TO_PIP = {
    "cv2": "opencv-python",
    "PIL": "pillow",
    "sklearn": "scikit-learn",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "skimage": "scikit-image"
}

_VALID_PAINT_OPS = {
    "bg", "background", "clear", "gradient", "sky",
    "line", "arrow", "rect", "rectangle", "box", "fillrect", "strokerect",
    "circle", "dot", "point", "ellipse", "oval", "arc",
    "path", "polyline", "polygon", "triangle", "star", "text", "label"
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
            # Açılış '[' sonrası ilk boşluksuz karakter '{' olmalı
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
                        # Diziden hemen önce gelen tek başına 'paint', 'canvas', 'draw' veya 'json' etiketini temizle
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


class PythonExecWorker(QThread):
    finished_run = pyqtSignal(int, str, list)

    def __init__(self, code: str, parent=None):
        super().__init__(parent)
        self.code = code
        self._proc = None

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def run(self):
        out_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/chat_artifacts"))
        out_dir.mkdir(parents=True, exist_ok=True)
        saved_imgs = []
        try:
            with tempfile.TemporaryDirectory(prefix="studio_py_") as tmp:
                script_p = Path(tmp) / "run_snippet.py"
                script_p.write_text(_PY_MPL_SHIM + "\n" + self.code + "\n", encoding="utf-8")
                self._proc = subprocess.Popen(
                    [sys.executable, str(script_p)],
                    cwd=tmp,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True
                )
                try:
                    out, _ = self._proc.communicate(timeout=45)
                    rc = self._proc.returncode
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    out = "[!] Python kodu 45 saniye zaman aşımına uğradı ve durduruldu."
                    rc = 124

                ts = int(time.time() * 1000)
                for idx, img in enumerate(sorted(Path(tmp).glob("*.png"))):
                    dst = out_dir / f"py_plot_{ts}_{idx}.png"
                    shutil.copy2(img, dst)
                    saved_imgs.append(str(dst))

                self.finished_run.emit(rc, (out or "").strip(), saved_imgs)
        except Exception as e:
            self.finished_run.emit(-1, f"Çalıştırma hatası: {e}", saved_imgs)
        finally:
            self._proc = None


class PipInstallWorker(QThread):
    finished_install = pyqtSignal(bool, str, str)

    def __init__(self, pkg_name: str, parent=None):
        super().__init__(parent)
        self.pkg_name = pkg_name

    def run(self):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", self.pkg_name],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=180
            )
            ok = (proc.returncode == 0)
            self.finished_install.emit(ok, self.pkg_name, (proc.stdout or "").strip()[-600:])
        except Exception as e:
            self.finished_install.emit(False, self.pkg_name, str(e))


class CodeBlockCard(QFrame):
    def __init__(self, language: str, code: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "code-card")
        self.language = (language or "text").strip().lower()
        self.code = code.rstrip("\n")
        self._py_worker = None
        self._pip_worker = None
        self._missing_pkg = ""
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        lang_lbl = QLabel(f"💻 {self.language.upper()}")
        lang_lbl.setProperty("class", "badge")
        hdr.addWidget(lang_lbl)
        hdr.addStretch()

        if self.language in ("python", "py"):
            self.install_pkg_btn = QPushButton("")
            self.install_pkg_btn.setProperty("class", "mini-btn")
            self.install_pkg_btn.setVisible(False)
            self.install_pkg_btn.clicked.connect(self._install_missing_pkg)
            hdr.addWidget(self.install_pkg_btn)

            self.run_py_btn = QPushButton("▶ Çalıştır (Python)")
            self.run_py_btn.setProperty("class", "primary-btn")
            self.run_py_btn.clicked.connect(self._run_python)
            hdr.addWidget(self.run_py_btn)

        if self.language in ("html", "htm", "xhtml"):
            self.preview_html_btn = QPushButton("🌐 Canlı Önizle")
            self.preview_html_btn.setProperty("class", "primary-btn")
            self.preview_html_btn.setToolTip("HTML/CSS/JS kodunu sistem tarayıcısında canlı olarak aç")
            self.preview_html_btn.clicked.connect(self._open_html_preview)
            hdr.addWidget(self.preview_html_btn)

        self.save_btn = QPushButton("Kaydet")
        self.save_btn.setProperty("class", "mini-btn")
        self.save_btn.clicked.connect(self._save_file)
        hdr.addWidget(self.save_btn)

        self.copy_btn = QPushButton("Kopyala")
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy)
        hdr.addWidget(self.copy_btn)
        layout.addLayout(hdr)

        self.code_view = QTextEdit()
        self.code_view.setObjectName("TerminalBox")
        self.code_view.setReadOnly(True)
        self.code_view.setPlainText(self.code)
        lines = min(18, max(3, self.code.count("\n") + 2))
        self.code_view.setFixedHeight(min(320, lines * 20 + 18))
        layout.addWidget(self.code_view)

        self.py_out_box = QTextEdit()
        self.py_out_box.setObjectName("TerminalBox")
        self.py_out_box.setReadOnly(True)
        self.py_out_box.setFixedHeight(110)
        self.py_out_box.setVisible(False)
        layout.addWidget(self.py_out_box)

        self.plots_layout = QVBoxLayout()
        self.plots_layout.setSpacing(6)
        layout.addLayout(self.plots_layout)

    def _copy(self):
        QApplication.clipboard().setText(self.code)
        self.copy_btn.setText("Kopyalandı ✓")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Kopyala"))

    def _open_html_preview(self):
        try:
            prev_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_previews"))
            prev_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            prev_dir = Path(tempfile.gettempdir())
        fp = prev_dir / f"preview_{int(time.time() * 1000)}.html"
        fp.write_text(self.code, encoding="utf-8")
        try:
            subprocess.Popen(["xdg-open", str(fp)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if hasattr(self, "preview_html_btn"):
                self.preview_html_btn.setText("🌐 Açıldı ✓")
                QTimer.singleShot(1600, lambda: self.preview_html_btn.setText("🌐 Canlı Önizle"))
        except Exception:
            pass

    def _save_file(self):
        ext_map = {
            "python": "py", "py": "py", "bash": "sh", "sh": "sh",
            "cpp": "cpp", "c": "c", "json": "json", "html": "html",
            "css": "css", "js": "js", "rust": "rs", "yaml": "yaml"
        }
        ext = ext_map.get(self.language, "txt")
        fp, _ = QFileDialog.getSaveFileName(self, "Kodu Kaydet", os.path.expanduser(f"~/kod.{ext}"), f"*.{ext};;All (*)")
        if fp:
            Path(fp).write_text(self.code, encoding="utf-8")

    def _run_python(self):
        if self._py_worker and self._py_worker.isRunning():
            self._py_worker.stop()
            return
        self.run_py_btn.setText("⏳ Çalışıyor...")
        self.run_py_btn.setEnabled(False)
        self.install_pkg_btn.setVisible(False)
        self.py_out_box.setVisible(True)
        self.py_out_box.setPlainText("Python kodu yürütülüyor...")
        while self.plots_layout.count():
            it = self.plots_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        self._py_worker = PythonExecWorker(self.code, parent=self)
        self._py_worker.finished_run.connect(self._on_py_finished, Qt.ConnectionType.QueuedConnection)
        self._py_worker.start()

    @pyqtSlot(int, str, list)
    def _on_py_finished(self, rc: int, out_txt: str, imgs: list):
        self.run_py_btn.setEnabled(True)
        self.run_py_btn.setText("▶ Tekrar Çalıştır")
        header = f"[Çıkış Kodu: {rc}]\n" if rc != 0 else ""
        self.py_out_box.setPlainText(header + (out_txt or "(Metin çıktısı yok)"))

        m_mod = re.search(r"No module named ['\"]([A-Za-z0-9_.\-]+)['\"]", out_txt)
        if m_mod:
            raw_mod = m_mod.group(1).split(".")[0]
            pkg = _IMPORT_TO_PIP.get(raw_mod, raw_mod)
            if re.match(r"^[A-Za-z0-9_.\-]+$", pkg):
                self._missing_pkg = pkg
                self.install_pkg_btn.setText(f"⬇ Kur: {pkg}")
                self.install_pkg_btn.setEnabled(True)
                self.install_pkg_btn.setVisible(True)

        for img_p in imgs:
            if os.path.isfile(img_p):
                pix = QPixmap(img_p)
                if not pix.isNull():
                    lbl = QLabel()
                    lbl.setPixmap(pix.scaledToWidth(min(540, pix.width()), Qt.TransformationMode.SmoothTransformation))
                    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.plots_layout.addWidget(lbl)

    def _install_missing_pkg(self):
        if not self._missing_pkg:
            return
        self.install_pkg_btn.setEnabled(False)
        self.install_pkg_btn.setText(f"⏳ {self._missing_pkg} kuruluyor...")
        self.py_out_box.setPlainText(f"venv içine 'pip install {self._missing_pkg}' çalıştırılıyor...")
        self._pip_worker = PipInstallWorker(self._missing_pkg, parent=self)
        self._pip_worker.finished_install.connect(self._on_pip_finished, Qt.ConnectionType.QueuedConnection)
        self._pip_worker.start()

    @pyqtSlot(bool, str, str)
    def _on_pip_finished(self, ok: bool, pkg: str, log_txt: str):
        if ok:
            self.install_pkg_btn.setVisible(False)
            self.py_out_box.setPlainText(f"[✓] '{pkg}' kuruldu! Kod yeniden çalıştırılıyor...")
            self._run_python()
        else:
            self.install_pkg_btn.setEnabled(True)
            self.install_pkg_btn.setText(f"⬇ Tekrar Dene: {pkg}")
            self.py_out_box.setPlainText(f"[HATA] '{pkg}' kurulamadı:\n{log_txt}")


class InlineSvgCard(QFrame):
    def __init__(self, svg_code: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "svg-card")
        self.svg_code = svg_code.strip()
        self._zoom = 1.0
        self._bg_mode = "checker"
        self._init_ui()
        self._render_svg()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(5)
        t_lbl = QLabel("✦ Canlı SVG Önizleme")
        t_lbl.setProperty("role", "section-title")
        hdr.addWidget(t_lbl)
        hdr.addStretch()

        b_zout = QPushButton("−"); b_zout.setProperty("class", "mini-btn"); b_zout.setFixedWidth(26); b_zout.clicked.connect(lambda: self._change_zoom(0.8))
        self.zoom_lbl = QLabel("100%"); self.zoom_lbl.setProperty("role", "model-meta")
        b_zin = QPushButton("+"); b_zin.setProperty("class", "mini-btn"); b_zin.setFixedWidth(26); b_zin.clicked.connect(lambda: self._change_zoom(1.25))
        self.bg_btn = QPushButton("Arka Plan: Dama"); self.bg_btn.setProperty("class", "mini-btn"); self.bg_btn.clicked.connect(self._cycle_bg)
        self.edit_btn = QPushButton("Kodu Düzenle"); self.edit_btn.setProperty("class", "mini-btn"); self.edit_btn.clicked.connect(self._toggle_editor)
        b_svg = QPushButton("SVG"); b_svg.setProperty("class", "mini-btn"); b_svg.clicked.connect(self._export_svg)
        b_png = QPushButton("PNG"); b_png.setProperty("class", "mini-btn"); b_png.clicked.connect(self._export_png)
        self.copy_btn = QPushButton("Kopyala"); self.copy_btn.setProperty("class", "mini-btn"); self.copy_btn.clicked.connect(self._copy_svg)

        for w in (b_zout, self.zoom_lbl, b_zin, self.bg_btn, self.edit_btn, b_svg, b_png, self.copy_btn):
            hdr.addWidget(w)
        layout.addLayout(hdr)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setMinimumHeight(220)
        self.preview_scroll.setMaximumHeight(420)
        self.preview_lbl = QLabel()
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_scroll.setWidget(self.preview_lbl)
        layout.addWidget(self.preview_scroll)

        self.editor_wrap = QWidget()
        self.editor_wrap.setVisible(False)
        el = QVBoxLayout(self.editor_wrap)
        el.setContentsMargins(0, 4, 0, 0)
        el.setSpacing(4)
        self.code_edit = QTextEdit()
        self.code_edit.setObjectName("TerminalBox")
        self.code_edit.setFixedHeight(150)
        self.code_edit.setPlainText(self.svg_code)
        el.addWidget(self.code_edit)

        apply_row = QHBoxLayout()
        apply_row.addStretch()
        apply_btn = QPushButton("Değişikliği Uygula ✓")
        apply_btn.setProperty("class", "primary-btn")
        apply_btn.clicked.connect(self._apply_edited_svg)
        apply_row.addWidget(apply_btn)
        el.addLayout(apply_row)
        layout.addWidget(self.editor_wrap)

    def _change_zoom(self, mult: float):
        self._zoom = max(0.25, min(4.0, self._zoom * mult))
        self.zoom_lbl.setText(f"{int(round(self._zoom * 100))}%")
        self._render_svg()

    def _cycle_bg(self):
        order = ["checker", "dark", "light"]
        labels = {"checker": "Dama", "dark": "Koyu", "light": "Açık"}
        self._bg_mode = order[(order.index(self._bg_mode) + 1) % len(order)]
        self.bg_btn.setText(f"Arka Plan: {labels[self._bg_mode]}")
        self._render_svg()

    def _toggle_editor(self):
        vis = not self.editor_wrap.isVisible()
        self.editor_wrap.setVisible(vis)
        self.edit_btn.setText("Kodu Gizle" if vis else "Kodu Düzenle")

    def _apply_edited_svg(self):
        self.svg_code = self.code_edit.toPlainText().strip()
        self._render_svg()

    def _render_svg(self):
        renderer = QSvgRenderer(QByteArray(self.svg_code.encode("utf-8", errors="ignore")))
        if not renderer.isValid():
            self.preview_lbl.setPixmap(QPixmap())
            self.preview_lbl.setText("⚠ SVG kodu geçersiz veya eksik. 'Kodu Düzenle' ile kontrol edebilirsiniz.")
            return
        def_sz = renderer.defaultSize()
        base_w = max(120, min(640, def_sz.width() if def_sz.width() > 0 else 400))
        base_h = max(120, min(480, def_sz.height() if def_sz.height() > 0 else 280))
        w, h = int(base_w * self._zoom), int(base_h * self._zoom)

        img = QImage(w, h, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._bg_mode == "dark":
            p.fillRect(0, 0, w, h, QColor("#181a20"))
        elif self._bg_mode == "light":
            p.fillRect(0, 0, w, h, QColor("#ffffff"))
        else:
            tile = 14
            c1, c2 = QColor("#2a2d36"), QColor("#20232b")
            for y in range(0, h, tile):
                for x in range(0, w, tile):
                    p.fillRect(x, y, tile, tile, c1 if ((x // tile + y // tile) % 2 == 0) else c2)

        renderer.render(p, QRectF(0, 0, w, h))
        p.end()
        self.preview_lbl.setPixmap(QPixmap.fromImage(img))

    def _export_svg(self):
        fp, _ = QFileDialog.getSaveFileName(self, "SVG Kaydet", os.path.expanduser("~/cizim.svg"), "SVG (*.svg)")
        if fp:
            Path(fp).write_text(self.svg_code, encoding="utf-8")

    def _export_png(self):
        renderer = QSvgRenderer(QByteArray(self.svg_code.encode("utf-8", errors="ignore")))
        if not renderer.isValid():
            return
        fp, _ = QFileDialog.getSaveFileName(self, "PNG Kaydet", os.path.expanduser("~/cizim.png"), "PNG (*.png)")
        if not fp:
            return
        def_sz = renderer.defaultSize()
        w = max(512, def_sz.width() * 2 if def_sz.width() > 0 else 1024)
        h = max(512, def_sz.height() * 2 if def_sz.height() > 0 else 768)
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(p, QRectF(0, 0, w, h))
        p.end()
        img.save(fp, "PNG")

    def _copy_svg(self):
        QApplication.clipboard().setText(self.svg_code)
        self.copy_btn.setText("Kopyalandı ✓")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Kopyala"))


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
            # Dolgulu şekillerde fazladan 3px kontur şişmesini önle (yıldızlar, ay, ateş çok net çıkar)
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

        pick_c = QPushButton("Renk..."); pick_c.setProperty("class", "mini-btn"); pick_c.clicked.connect(self._pick_color)
        bar2.addWidget(pick_c)
        bar2.addSpacing(8)
        bar2.addWidget(QLabel("Kalınlık:"))
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(1, 24); self.size_slider.setValue(4); self.size_slider.setFixedWidth(85)
        self.size_slider.valueChanged.connect(lambda v: setattr(self.surface, "pen_width", v))
        bar2.addWidget(self.size_slider)
        bar2.addStretch()

        b_undo = QPushButton("↶ Geri Al"); b_undo.setProperty("class", "mini-btn"); b_undo.clicked.connect(lambda: self.surface.undo())
        b_bg = QPushButton("Zemin"); b_bg.setProperty("class", "mini-btn"); b_bg.clicked.connect(lambda: self.surface.toggle_bg())
        b_clr = QPushButton("Temizle"); b_clr.setProperty("class", "mini-btn"); b_clr.clicked.connect(lambda: self.surface.clear_canvas())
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


class InlineMermaidCard(QFrame):
    """Çevrimdışı Mermaid (flowchart / graph / sequenceDiagram) canlı SVG önizleme ve düzenleme kartı."""
    def __init__(self, mermaid_code: str, svg_code: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "svg-card")
        self.mermaid_code = (mermaid_code or "").strip()
        self.svg_code = svg_code or ""
        self._init_ui()
        self._render_svg()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        b_lbl = QLabel("📊 MERMAID DİYAGRAM")
        b_lbl.setProperty("class", "badge")
        hdr.addWidget(b_lbl)
        hdr.addStretch()

        self.code_toggle_btn = QPushButton("Kodu Düzenle")
        self.code_toggle_btn.setProperty("class", "mini-btn")
        self.code_toggle_btn.setCheckable(True)
        self.code_toggle_btn.toggled.connect(self._toggle_code)
        hdr.addWidget(self.code_toggle_btn)

        save_btn = QPushButton("SVG Kaydet")
        save_btn.setProperty("class", "mini-btn")
        save_btn.clicked.connect(self._save_svg)
        hdr.addWidget(save_btn)

        self.copy_btn = QPushButton("Kopyala")
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy)
        hdr.addWidget(self.copy_btn)
        layout.addLayout(hdr)

        self.preview_lbl = QLabel()
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setMinimumHeight(140)
        layout.addWidget(self.preview_lbl)

        self.code_edit = QTextEdit()
        self.code_edit.setObjectName("TerminalBox")
        self.code_edit.setPlainText(self.mermaid_code)
        self.code_edit.setFixedHeight(130)
        self.code_edit.setVisible(False)
        self.code_edit.textChanged.connect(self._on_code_edited)
        layout.addWidget(self.code_edit)

    def _toggle_code(self, checked: bool):
        self.code_edit.setVisible(checked)
        self.code_toggle_btn.setText(i18n.tr("chat.btn_hide_code", "Kodu Gizle") if checked else i18n.tr("chat.btn_edit_code", "Kodu Düzenle"))

    def _on_code_edited(self):
        self.mermaid_code = self.code_edit.toPlainText().strip()
        new_svg = render_mermaid_to_svg(self.mermaid_code)
        if new_svg:
            self.svg_code = new_svg
            self._render_svg()

    def _render_svg(self):
        if not self.svg_code:
            return
        renderer = QSvgRenderer(QByteArray(self.svg_code.encode("utf-8")))
        if not renderer.isValid():
            return
        ds = renderer.defaultSize()
        w = max(240, min(680, ds.width() or 520))
        h = max(120, min(460, int(w * (ds.height() / float(max(1, ds.width())))) if ds.width() else 260))
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(p)
        p.end()
        self.preview_lbl.setPixmap(QPixmap.fromImage(img))

    def _save_svg(self):
        fp, _ = QFileDialog.getSaveFileName(self, i18n.pick("Diyagramı Kaydet", "Save Diagram"), os.path.expanduser("~/diagram.svg"), "SVG (*.svg);;PNG (*.png)")
        if not fp:
            return
        if fp.lower().endswith(".png"):
            pix = self.preview_lbl.pixmap()
            if pix and not pix.isNull():
                pix.save(fp, "PNG")
        else:
            Path(fp).write_text(self.svg_code, encoding="utf-8")

    def _copy(self):
        QApplication.clipboard().setText(self.mermaid_code)
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1400, lambda: self.copy_btn.setText(i18n.tr("chat.btn_copy", "Kopyala")))


class InlineTableCard(QFrame):
    """CSV / TSV / JSON verileri için aranabilir, sıralanabilir etkileşimli tablo ve dışa aktarma kartı."""
    def __init__(self, lang: str, raw_code: str, headers: list, rows: list, parent=None):
        super().__init__(parent)
        self.setProperty("class", "code-card")
        self.lang = (lang or "csv").lower()
        self.raw_code = raw_code
        self.headers = list(headers)
        self.rows = list(rows)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        b_lbl = QLabel(
            i18n.pick(
                f"📋 TABLO ({len(self.rows)} satır × {len(self.headers)} sütun)",
                f"📋 TABLE ({len(self.rows)} rows × {len(self.headers)} cols)",
            )
        )
        b_lbl.setProperty("class", "badge")
        hdr.addWidget(b_lbl)

        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText(i18n.pick("Tabloda filtrele...", "Filter table..."))
        self.filter_input.setFixedWidth(160)
        self.filter_input.textChanged.connect(self._filter_rows)
        hdr.addWidget(self.filter_input)
        hdr.addStretch()

        self.raw_btn = QPushButton(i18n.pick("Ham Kod", "Raw Code"))
        self.raw_btn.setProperty("class", "mini-btn")
        self.raw_btn.setCheckable(True)
        self.raw_btn.toggled.connect(self._toggle_raw)
        hdr.addWidget(self.raw_btn)

        exp_btn = QPushButton(i18n.tr("chat.btn_export_csv", "CSV İndir"))
        exp_btn.setProperty("class", "primary-btn")
        exp_btn.clicked.connect(self._export_csv)
        hdr.addWidget(exp_btn)
        layout.addLayout(hdr)

        self.table = QTableWidget(len(self.rows), len(self.headers))
        self.table.setHorizontalHeaderLabels(self.headers)
        self.table.setSortingEnabled(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for ri, row in enumerate(self.rows):
            for ci, val in enumerate(row):
                self.table.setItem(ri, ci, QTableWidgetItem(str(val)))
        self.table.resizeColumnsToContents()
        self.table.setFixedHeight(min(280, max(110, (len(self.rows) + 1) * 28 + 18)))
        layout.addWidget(self.table)

        self.raw_box = QTextEdit()
        self.raw_box.setObjectName("TerminalBox")
        self.raw_box.setReadOnly(True)
        self.raw_box.setPlainText(self.raw_code)
        self.raw_box.setFixedHeight(160)
        self.raw_box.setVisible(False)
        layout.addWidget(self.raw_box)

    def _filter_rows(self, text: str):
        q = (text or "").strip().lower()
        for r in range(self.table.rowCount()):
            if not q:
                self.table.setRowHidden(r, False)
                continue
            matched = any(
                (self.table.item(r, c) and q in self.table.item(r, c).text().lower())
                for c in range(self.table.columnCount())
            )
            self.table.setRowHidden(r, not matched)

    def _toggle_raw(self, checked: bool):
        self.table.setVisible(not checked)
        self.raw_box.setVisible(checked)
        self.raw_btn.setText(i18n.pick("Tabloyu Gör", "View Table") if checked else i18n.pick("Ham Kod", "Raw Code"))

    def _export_csv(self):
        fp, _ = QFileDialog.getSaveFileName(self, i18n.pick("Tabloyu CSV Olarak Kaydet", "Save Table as CSV"), os.path.expanduser("~/table.csv"), "CSV (*.csv)")
        if not fp:
            return
        with open(fp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(self.headers)
            w.writerows(self.rows)


class InlineDiffCard(QFrame):
    """Unified diff / patch blokları için renkli (+ yeşil / - kırmızı) kod farkı önizleme kartı."""
    def __init__(self, diff_code: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "code-card")
        self.diff_code = (diff_code or "").rstrip("\n")
        self.parsed = parse_unified_diff(self.diff_code)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        files_s = (" • " + ", ".join(self.parsed["files"][:2])) if self.parsed["files"] else ""
        b_lbl = QLabel(f"± DIFF{files_s}  (+{self.parsed['added']} / -{self.parsed['removed']})")
        b_lbl.setProperty("class", "badge")
        hdr.addWidget(b_lbl)
        hdr.addStretch()

        save_btn = QPushButton(i18n.pick(".patch Kaydet", "Save .patch"))
        save_btn.setProperty("class", "mini-btn")
        save_btn.clicked.connect(self._save_patch)
        hdr.addWidget(save_btn)

        self.copy_btn = QPushButton(i18n.tr("chat.btn_copy", "Kopyala"))
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy)
        hdr.addWidget(self.copy_btn)
        layout.addLayout(hdr)

        view = QTextEdit()
        view.setObjectName("TerminalBox")
        view.setReadOnly(True)
        html_lines = []
        for kind, ln in self.parsed["lines"]:
            esc = _html.escape(ln)
            if kind == "add":
                html_lines.append(f'<div style="background:rgba(34,197,94,0.16); color:#4ade80;">{esc}</div>')
            elif kind == "del":
                html_lines.append(f'<div style="background:rgba(248,113,113,0.16); color:#f87171;">{esc}</div>')
            elif kind == "hunk":
                html_lines.append(f'<div style="color:#38bdf8; font-weight:600;">{esc}</div>')
            elif kind == "hdr":
                html_lines.append(f'<div style="color:#fbbf24; font-weight:700;">{esc}</div>')
            else:
                html_lines.append(f'<div style="color:#cbd5e1;">{esc}</div>')
        view.setHtml(
            '<pre style="margin:0; font-family:monospace; font-size:12px; white-space:pre-wrap;">'
            + "".join(html_lines)
            + "</pre>"
        )
        n_ln = min(18, max(3, len(self.parsed["lines"]) + 1))
        view.setFixedHeight(min(320, n_ln * 19 + 18))
        layout.addWidget(view)

    def _save_patch(self):
        fp, _ = QFileDialog.getSaveFileName(self, i18n.pick("Yamayı Kaydet", "Save Patch"), os.path.expanduser("~/changes.patch"), "Patch (*.patch *.diff)")
        if fp:
            Path(fp).write_text(self.diff_code + "\n", encoding="utf-8")

    def _copy(self):
        QApplication.clipboard().setText(self.diff_code)
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1400, lambda: self.copy_btn.setText(i18n.tr("chat.btn_copy", "Kopyala")))


class InlineMathCard(QFrame):
    """LaTeX $$...$$ blokları için yüksek DPI (matplotlib) veya Unicode matematik kartı."""
    def __init__(self, raw_latex: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "code-card")
        self.raw_latex = (raw_latex or "").strip()
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 8)
        layout.setSpacing(4)

        hdr = QHBoxLayout()
        lbl = QLabel(i18n.tr("chat.card_latex_title", "∑ MATEMATİK / LATEX FORMÜL"))
        lbl.setProperty("class", "badge")
        hdr.addWidget(lbl)
        hdr.addStretch()
        self.copy_btn = QPushButton(i18n.pick("LaTeX Kopyala", "Copy LaTeX"))
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy)
        hdr.addWidget(self.copy_btn)
        layout.addLayout(hdr)

        png_bytes = render_latex_png_bytes(self.raw_latex)
        if png_bytes:
            pix = QPixmap()
            if pix.loadFromData(png_bytes, "PNG"):
                img_lbl = QLabel()
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                img_lbl.setPixmap(pix.scaledToWidth(min(560, pix.width()), Qt.TransformationMode.SmoothTransformation))
                layout.addWidget(img_lbl)
                return

        txt_lbl = QLabel(pretty_format_latex(self.raw_latex))
        txt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        txt_lbl.setWordWrap(True)
        txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        txt_lbl.setStyleSheet("font-size: 16px; font-weight: 600; padding: 6px 8px; color: #f8fafc;")
        layout.addWidget(txt_lbl)

    def _copy(self):
        QApplication.clipboard().setText(self.raw_latex)
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1400, lambda: self.copy_btn.setText(i18n.pick("LaTeX Kopyala", "Copy LaTeX")))


class StudioBridgeCard(QFrame):
    open_studio_requested = pyqtSignal(str, str)

    def __init__(self, category: str, prompt_text: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.category = category
        self.prompt_text = prompt_text.strip()

        meta = {
            "photo": (
                i18n.pick("🎨 Görsel Studio Köprüsü", "🎨 Photo Studio Bridge"),
                i18n.pick("Görsel Studio'da Aç & Doldur →", "Open & Fill in Photo Studio →"),
            ),
            "music": (
                i18n.pick("🎵 Müzik Studio Köprüsü", "🎵 Music Studio Bridge"),
                i18n.pick("Müzik Studio'da Aç & Doldur →", "Open & Fill in Music Studio →"),
            ),
            "video": (
                i18n.pick("🎬 Video Studio Köprüsü", "🎬 Video Studio Bridge"),
                i18n.pick("Video Studio'da Aç & Doldur →", "Open & Fill in Video Studio →"),
            ),
        }
        title, btn_txt = meta.get(category, (i18n.pick("Studio Köprüsü", "Studio Bridge"), i18n.pick("Stüdyoda Aç →", "Open in Studio →")))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        tl = QLabel(title)
        tl.setProperty("role", "section-title")
        hdr.addWidget(tl)
        hdr.addStretch()
        go_btn = QPushButton(btn_txt)
        go_btn.setProperty("class", "primary-btn")
        go_btn.clicked.connect(lambda: self.open_studio_requested.emit(self.category, self.prompt_text))
        hdr.addWidget(go_btn)
        layout.addLayout(hdr)

        p_lbl = QLabel(self.prompt_text)
        p_lbl.setWordWrap(True)
        p_lbl.setProperty("role", "model-meta")
        p_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(p_lbl)


class InlineTerminalCard(QFrame):
    command_completed = pyqtSignal(str, int, str, str)
    feed_to_model_requested = pyqtSignal(str, str)
    state_changed = pyqtSignal(str, str)

    def __init__(
        self,
        command: str,
        auto_run: bool = False,
        auto_feed: bool = False,
        is_agent: bool = False,
        cwd: str = "",
        permission_mode: str = "safe",
        step_label: str = "",
        replay_output: str = None,
        replay_exit_code: int = 0,
        parent=None
    ):
        super().__init__(parent)
        self.setProperty("class", "agent-terminal-card" if is_agent else "terminal-card")
        self.command = command.strip()
        self.is_agent = is_agent
        self.cwd = cwd or os.path.expanduser("~")
        self.step_label = step_label
        self.is_sudo = self.command.startswith("sudo ") or " sudo " in f" {self.command} "
        self._auto_feed = auto_feed
        self._full_output = replay_output or ""
        self._is_replay = replay_output is not None
        self.runner = TerminalRunner(self)
        self.runner.output_received.connect(self._on_output, Qt.ConnectionType.QueuedConnection)
        self.runner.command_finished.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        self._is_running = False
        self._collapsed = self._is_replay

        will_auto, self._safety = should_auto_run(
            self.command,
            permission_mode=permission_mode,
            auto_run=(not self._is_replay) and auto_run,
        )
        self.is_sudo = self._safety.is_sudo

        self._init_ui(will_auto, replay_exit_code)
        if will_auto:
            QTimer.singleShot(70, self._start_execution)

    def _short_cwd(self) -> str:
        home = os.path.expanduser("~")
        if self.cwd.startswith(home):
            return "~" + self.cwd[len(home):]
        return self.cwd

    def _init_ui(self, auto_run: bool, replay_exit_code: int = 0):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        prefix = f"🤖 Ajan Terminali{f' ({self.step_label})' if self.step_label else ''}" if self.is_agent else ">_ Linux Terminal"
        title = QLabel(prefix)
        title.setProperty("role", "section-title")
        header.addWidget(title)

        self.cwd_lbl = QLabel(f"[{self._short_cwd()}]")
        self.cwd_lbl.setProperty("role", "model-meta")
        header.addWidget(self.cwd_lbl)

        self.cmd_lbl = QLabel(f"$ {self.command}")
        self.cmd_lbl.setProperty("role", "mono-path")
        self.cmd_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd_lbl.setWordWrap(True)
        header.addWidget(self.cmd_lbl, 1)

        if self.is_sudo:
            sudo_b = QLabel("sudo")
            sudo_b.setProperty("class", "badge")
            header.addWidget(sudo_b)

        if self._is_replay:
            st_txt = "Tamamlandı (0) ✓" if replay_exit_code == 0 else f"Çıkış Kodu: {replay_exit_code}"
        else:
            st_txt = "Otonom Çalışıyor..." if auto_run else "Onay Bekliyor"
        self.status_badge = QLabel(st_txt)
        self.status_badge.setProperty("class", "badge")
        if getattr(self, "_safety", None) and self._safety.reasons and not auto_run and not self._is_replay:
            self.status_badge.setToolTip("Güvenlik Onayı Nedeni:\n• " + "\n• ".join(self._safety.reasons))
        header.addWidget(self.status_badge)
        layout.addLayout(header)

        self.output_box = QTextEdit()
        self.output_box.setObjectName("TerminalBox")
        self.output_box.setReadOnly(True)
        self.output_box.setMinimumHeight(80)
        self.output_box.setMaximumHeight(220)
        if self._is_replay:
            self.output_box.setPlainText(self._full_output)
            self.output_box.setVisible(False)
        else:
            self.output_box.setVisible(auto_run)
        layout.addWidget(self.output_box)

        btn_row = QHBoxLayout()
        self.run_btn = QPushButton("Onayla ve Çalıştır ▶"); self.run_btn.setProperty("class", "primary-btn"); self.run_btn.clicked.connect(self._start_execution); self.run_btn.setVisible((not auto_run) and (not self._is_replay))
        self.reject_btn = QPushButton("Reddet ✖"); self.reject_btn.clicked.connect(self._reject); self.reject_btn.setVisible((not auto_run) and (not self._is_replay))
        self.stop_btn = QPushButton("Durdur ■"); self.stop_btn.clicked.connect(self.runner.stop); self.stop_btn.setVisible(auto_run)
        self.feed_btn = QPushButton("Çıktıyı Modele Gönder →"); self.feed_btn.setProperty("class", "primary-btn"); self.feed_btn.setVisible(False); self.feed_btn.clicked.connect(self._emit_feed)
        self.toggle_btn = QPushButton("Çıktıyı Göster" if self._is_replay else "Çıktıyı Gizle"); self.toggle_btn.setProperty("class", "mini-btn"); self.toggle_btn.clicked.connect(self._toggle_output); self.toggle_btn.setVisible(auto_run or self._is_replay)
        self.copy_btn = QPushButton("Kopyala"); self.copy_btn.setProperty("class", "mini-btn"); self.copy_btn.clicked.connect(self._copy_output); self.copy_btn.setVisible(auto_run or self._is_replay)

        for w in (self.run_btn, self.reject_btn, self.stop_btn, self.feed_btn):
            btn_row.addWidget(w)
        btn_row.addStretch()
        btn_row.addWidget(self.toggle_btn)
        btn_row.addWidget(self.copy_btn)
        layout.addLayout(btn_row)

    def _start_execution(self):
        if self._is_running:
            return
        sudo_pass = None
        if self.command.startswith("sudo "):
            pw, ok = QInputDialog.getText(
                self, "Yönetici Yetkisi (sudo)",
                f"Ajan şu komutu sudo yetkisiyle çalıştırmak istiyor:\n{self.command}\n\nLinux parolanızı girin:",
                QLineEdit.EchoMode.Password
            )
            if not ok or not pw:
                self._reject()
                return
            sudo_pass = pw

        self._is_running = True
        self.run_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.toggle_btn.setVisible(True)
        self.copy_btn.setVisible(True)
        self.output_box.setVisible(True)
        self.output_box.clear()
        self.status_badge.setText("Çalışıyor...")
        self.state_changed.emit("active", self.command)

        threading.Thread(target=self.runner.execute_command, args=(self.command, sudo_pass, self.cwd), daemon=True).start()

    def _reject(self):
        self.run_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        self.status_badge.setText("Reddedildi")
        self._full_output = "[Kullanıcı bu komutun çalıştırılmasını reddetti.]"
        if self.is_agent:
            self.command_completed.emit(self.command, -1, self._full_output, self.cwd)

    def _toggle_output(self):
        self._collapsed = not self._collapsed
        self.output_box.setVisible(not self._collapsed)
        self.toggle_btn.setText("Çıktıyı Göster" if self._collapsed else "Çıktıyı Gizle")

    def _copy_output(self):
        QApplication.clipboard().setText(self.output_box.toPlainText() or self.command)
        self.copy_btn.setText("Kopyalandı ✓")

    def _emit_feed(self):
        self.feed_btn.setEnabled(False)
        self.feed_btn.setText("Modele İletildi ✓")
        self.feed_to_model_requested.emit(self.command, self._full_output)

    @pyqtSlot(str)
    def _on_output(self, chunk: str):
        self.output_box.moveCursor(self.output_box.textCursor().MoveOperation.End)
        self.output_box.insertPlainText(chunk)

    @pyqtSlot(int, str, str)
    def _on_finished(self, exit_code: int, full_out: str, new_cwd: str):
        self._is_running = False
        self.cwd = new_cwd or self.cwd
        self.cwd_lbl.setText(f"[{self._short_cwd()}]")
        self._full_output = full_out.strip() or "[Çıktı yok]"
        self.stop_btn.setVisible(False)
        self.status_badge.setText("Tamamlandı (0) ✓" if exit_code == 0 else f"Çıkış Kodu: {exit_code}")
        self.state_changed.emit("done", self.command)
        self.command_completed.emit(self.command, exit_code, self._full_output, self.cwd)

        if not self.is_agent:
            if self._auto_feed:
                self.feed_btn.setVisible(True)
                self.feed_btn.setEnabled(False)
                self.feed_btn.setText("İletildi ✓")
                QTimer.singleShot(300, lambda: self.feed_to_model_requested.emit(self.command, self._full_output))
            else:
                self.feed_btn.setVisible(True)


class ThinkingCard(QFrame):
    def __init__(self, initial_text: str = "", stats_text: str = "", expanded: bool = True, parent=None):
        super().__init__(parent)
        self.setProperty("class", "thinking-card")
        self._text = initial_text
        self._expanded = expanded

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.title_lbl = QLabel("🧠 Düşünce Süreci (Reasoning)")
        self.title_lbl.setProperty("role", "thinking-title")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()

        self.toggle_btn = QPushButton("Gizle ▲" if expanded else "Göster ▼")
        self.toggle_btn.setProperty("class", "mini-btn")
        self.toggle_btn.clicked.connect(self._toggle)
        hdr.addWidget(self.toggle_btn)
        layout.addLayout(hdr)

        self.body_lbl = QLabel(initial_text)
        self.body_lbl.setProperty("role", "thinking-body")
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setVisible(expanded)
        layout.addWidget(self.body_lbl)

        self.stats_lbl = QLabel(stats_text or "Düşünüyor...")
        self.stats_lbl.setProperty("role", "bubble-stats")
        layout.addWidget(self.stats_lbl)

    def _toggle(self):
        self._expanded = not self._expanded
        self.body_lbl.setVisible(self._expanded)
        self.toggle_btn.setText("Gizle ▲" if self._expanded else "Göster ▼")

    def collapse(self):
        if self._expanded:
            self._toggle()

    def append_text(self, chunk: str):
        self._text += chunk
        self.body_lbl.setText(self._text)

    def set_stats(self, text: str):
        self.stats_lbl.setText(text)


class UserTurnWidget(QWidget):
    delete_requested = pyqtSignal(str)
    edit_requested = pyqtSignal(str)
    fork_requested = pyqtSignal(str)

    def __init__(self, msg_id: str, display_text: str, img_path: str = None, attachments: list = None, timestamp: str = "", img_paths: list = None, parent=None):
        super().__init__(parent)
        self.msg_id = msg_id

        wl = QVBoxLayout(self)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(3)

        bubble_frame = QFrame()
        bubble_frame.setProperty("class", "user-bubble-frame")
        bf = QVBoxLayout(bubble_frame)
        bf.setContentsMargins(12, 9, 12, 9)
        bf.setSpacing(6)

        all_imgs = []
        for p in (img_paths or []):
            if p and os.path.isfile(p) and p not in all_imgs:
                all_imgs.append(p)
        if img_path and os.path.isfile(img_path) and img_path not in all_imgs:
            all_imgs.insert(0, img_path)

        if len(all_imgs) == 1:
            pix = QPixmap(all_imgs[0])
            if not pix.isNull():
                im_lbl = QLabel()
                im_lbl.setPixmap(pix.scaledToWidth(220, Qt.TransformationMode.SmoothTransformation))
                im_lbl.setToolTip(os.path.basename(all_imgs[0]))
                bf.addWidget(im_lbl)
        elif len(all_imgs) > 1:
            img_grid = QGridLayout()
            img_grid.setContentsMargins(0, 0, 0, 0)
            img_grid.setSpacing(6)
            for idx, ip in enumerate(all_imgs):
                pix = QPixmap(ip)
                if not pix.isNull():
                    im_lbl = QLabel()
                    im_lbl.setPixmap(pix.scaled(140, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    im_lbl.setToolTip(os.path.basename(ip))
                    img_grid.addWidget(im_lbl, idx // 3, idx % 3)
            bf.addLayout(img_grid)

        if attachments:
            att_grid = QGridLayout()
            att_grid.setContentsMargins(0, 0, 0, 0)
            att_grid.setSpacing(4)
            for idx, fn in enumerate(attachments):
                c = QLabel(f"📎 {fn}")
                c.setProperty("class", "file-chip")
                att_grid.addWidget(c, idx // 3, idx % 3)
            bf.addLayout(att_grid)

        txt_lbl = QLabel(display_text)
        txt_lbl.setWordWrap(True)
        txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        txt_lbl.setStyleSheet("color: #ffffff; background: transparent;")
        bf.addWidget(txt_lbl)
        bubble_frame.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

        h = QHBoxLayout()
        h.addStretch()
        h.addWidget(bubble_frame)
        wl.addLayout(h)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 14, 0)
        foot.setSpacing(5)
        foot.addStretch()

        est_tok = max(1, len(display_text) // 4)
        ts = timestamp or time.strftime("%H:%M")
        u_stat = QLabel(f"~{est_tok} token • {ts}")
        u_stat.setProperty("role", "bubble-stats")
        foot.addWidget(u_stat)

        b_edit = QPushButton("✎"); b_edit.setProperty("class", "msg-action-btn"); b_edit.setToolTip("Mesajı düzenle ve buradan yeniden gönder"); b_edit.clicked.connect(lambda: self.edit_requested.emit(self.msg_id))
        b_fork = QPushButton("⑂"); b_fork.setProperty("class", "msg-action-btn"); b_fork.setToolTip("Bu mesajdan yeni sohbet dallandır (Fork)"); b_fork.clicked.connect(lambda: self.fork_requested.emit(self.msg_id))
        b_del = QPushButton("🗑"); b_del.setProperty("class", "msg-action-btn"); b_del.setToolTip("Bu mesajı sil"); b_del.clicked.connect(lambda: self.delete_requested.emit(self.msg_id))

        for b in (b_edit, b_fork, b_del):
            foot.addWidget(b)
        wl.addLayout(foot)


class AssistantTurnWidget(QWidget):
    delete_requested = pyqtSignal(str)
    regenerate_requested = pyqtSignal(str)
    fork_requested = pyqtSignal(str)
    studio_bridge_requested = pyqtSignal(str, str)
    sketch_attached = pyqtSignal(str)

    def __init__(self, msg_id: str, initial_answer: str = "", initial_thinking: str = "", stats: dict = None, render_rich: bool = False, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(0)
        self.msg_id = msg_id
        self._answer_text = initial_answer
        self._thinking_text = initial_thinking
        self.thinking_card = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.think_slot = QVBoxLayout()
        self.think_slot.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self.think_slot)

        if initial_thinking:
            self._ensure_thinking_card(expanded=False)
            self.thinking_card.append_text(initial_thinking)
            if (stats or {}).get("think_stats_str"):
                self.thinking_card.set_stats(stats["think_stats_str"])

        self.answer_frame = QFrame()
        self.answer_frame.setProperty("class", "assistant-bubble-frame")
        self.answer_layout = QVBoxLayout(self.answer_frame)
        self.answer_layout.setContentsMargins(13, 10, 13, 10)
        self.answer_layout.setSpacing(8)

        self.stream_label = QLabel(initial_answer or "...")
        self.stream_label.setWordWrap(True)
        self.stream_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.stream_label.setProperty("role", "chat-body")
        self.answer_layout.addWidget(self.stream_label)
        root.addWidget(self.answer_frame)

        foot = QHBoxLayout()
        foot.setContentsMargins(14, 0, 14, 2)
        foot.setSpacing(5)

        self.stats_lbl = QLabel((stats or {}).get("answer_stats_str", ""))
        self.stats_lbl.setProperty("role", "bubble-stats")
        foot.addWidget(self.stats_lbl, 1)

        self.tts_btn = QPushButton("🔊")
        self.tts_btn.setProperty("class", "msg-action-btn")
        self.tts_btn.setToolTip(i18n.tr("chat.tts_speak_tip", "Yanıtı yerel TTS ile sesli oku / durdur"))
        self.tts_btn.clicked.connect(self._toggle_tts)
        self._is_speaking_here = False

        self.copy_btn = QPushButton(i18n.tr("chat.btn_copy", "Kopyala")); self.copy_btn.setProperty("class", "mini-btn"); self.copy_btn.clicked.connect(self._copy)
        self.regen_btn = QPushButton("↻"); self.regen_btn.setProperty("class", "msg-action-btn"); self.regen_btn.setToolTip("Bu yanıtı yeniden üret"); self.regen_btn.clicked.connect(lambda: self.regenerate_requested.emit(self.msg_id))
        self.fork_btn = QPushButton("⑂"); self.fork_btn.setProperty("class", "msg-action-btn"); self.fork_btn.setToolTip("Bu yanıttan yeni sohbet dallandır (Fork)"); self.fork_btn.clicked.connect(lambda: self.fork_requested.emit(self.msg_id))
        self.del_btn = QPushButton("🗑"); self.del_btn.setProperty("class", "msg-action-btn"); self.del_btn.setToolTip("Bu yanıtı sil"); self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.msg_id))

        for b in (self.tts_btn, self.copy_btn, self.regen_btn, self.fork_btn, self.del_btn):
            foot.addWidget(b)
        root.addLayout(foot)

        if render_rich and initial_answer and initial_answer != "...":
            self._render_rich_blocks(initial_answer)

    def _ensure_thinking_card(self, expanded: bool = True):
        if self.thinking_card is None:
            self.thinking_card = ThinkingCard(expanded=expanded, parent=self)
            self.think_slot.addWidget(self.thinking_card)

    def append_thinking(self, chunk: str, live_stats: str = ""):
        self._thinking_text += chunk
        self._ensure_thinking_card(expanded=True)
        self.thinking_card.append_text(chunk)
        if live_stats:
            self.thinking_card.set_stats(live_stats)

    def append_answer(self, chunk: str, live_stats: str = ""):
        if self._answer_text in ("", "..."):
            self._answer_text = chunk
        else:
            self._answer_text += chunk
        if self.stream_label is not None:
            self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
            self.stream_label.setText(self._answer_text)
        if live_stats:
            self.stats_lbl.setText(live_stats)

    def set_answer_text(self, text: str):
        self._answer_text = text
        if self.stream_label is not None:
            self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
            self.stream_label.setText(text)

    def _clear_answer_layout(self):
        self.stream_label = None
        while self.answer_layout.count():
            it = self.answer_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _add_paint_card(self, raw_json: str, pre_parsed_ops: list = None) -> bool:
        ops = pre_parsed_ops if pre_parsed_ops is not None else parse_paint_commands(raw_json)
        if ops:
            pcard = InlinePaintCanvas(ai_commands=ops, raw_json=raw_json, parent=self.answer_frame)
            pcard.attach_sketch_requested.connect(self.sketch_attached.emit)
            self.answer_layout.addWidget(pcard)
            return True
        return False

    def _add_prose_or_unfenced_paint(self, prose_chunk: str) -> bool:
        """Düz metin içindeki çitsiz paint bloklarını ve $$...$$ LaTeX matematik ifadelerini ayıklayıp kart olarak ekler."""
        added = False
        math_re = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
        for seg in split_unfenced_paint_segments(prose_chunk):
            if seg[0] == "paint":
                self._add_paint_card(seg[2], pre_parsed_ops=seg[1])
                added = True
            else:
                txt_piece = seg[1]
                if not txt_piece:
                    continue
                m_pos = 0
                for mm in math_re.finditer(txt_piece):
                    before = txt_piece[m_pos:mm.start()].strip()
                    if before:
                        lbl = QLabel(before)
                        lbl.setWordWrap(True)
                        lbl.setTextFormat(Qt.TextFormat.MarkdownText)
                        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                        lbl.setProperty("role", "chat-body")
                        self.answer_layout.addWidget(lbl)
                        added = True
                    expr = mm.group(1).strip()
                    if expr:
                        self.answer_layout.addWidget(InlineMathCard(expr, parent=self.answer_frame))
                        added = True
                    m_pos = mm.end()
                rem = txt_piece[m_pos:].strip()
                if rem:
                    lbl = QLabel(rem)
                    lbl.setWordWrap(True)
                    lbl.setTextFormat(Qt.TextFormat.MarkdownText)
                    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    lbl.setProperty("role", "chat-body")
                    self.answer_layout.addWidget(lbl)
                    added = True
        return added

    def _render_rich_blocks(self, text: str):
        """Yanıtı Markdown, Canlı SVG, AI Canlı Paint Kanvası (çitli/çitsiz), Ayrı Kod/Python ve Stüdyo Köprülerine böler."""
        self._clear_answer_layout()

        studio_tags = []
        cleaned = text
        for tag, cat in (("GEN_PHOTO", "photo"), ("GEN_MUSIC", "music"), ("GEN_VIDEO", "video")):
            for m in re.findall(rf"\[{tag}\](.*?)\[/{tag}\]", cleaned, flags=re.DOTALL | re.IGNORECASE):
                if m.strip():
                    studio_tags.append((cat, m.strip()))
            cleaned = re.sub(rf"\[{tag}\].*?\[/{tag}\]", "", cleaned, flags=re.DOTALL | re.IGNORECASE)

        paint_tag_blocks = re.findall(r"\[PAINT_DRAW\](.*?)\[/PAINT_DRAW\]", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"\[PAINT_DRAW\].*?\[/PAINT_DRAW\]", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = cleaned.replace("[OPEN_CANVAS]", "").strip()

        # Fenced bloklar (dil sonrası satır sonu VEYA boşluk) + ham <svg>...</svg>
        pattern = re.compile(r"```\s*([a-zA-Z0-9_+\-]*)[ \t]*(?:\r?\n|\s+)(.*?)```|(<svg\b[^>]*>.*?</svg>)", re.DOTALL | re.IGNORECASE)
        pos = 0
        added_any = False

        for match in pattern.finditer(cleaned):
            prose = cleaned[pos:match.start()].strip()
            if prose:
                if self._add_prose_or_unfenced_paint(prose):
                    added_any = True

            if match.group(3):
                self.answer_layout.addWidget(InlineSvgCard(match.group(3), parent=self.answer_frame))
                added_any = True
            else:
                lang = (match.group(1) or "").strip().lower()
                code = match.group(2) or ""
                if lang in ("paint", "canvas", "draw", "json", ""):
                    if self._add_paint_card(code):
                        added_any = True
                        pos = match.end()
                        continue
                if lang == "svg" or ("<svg" in code.lower() and "</svg>" in code.lower()):
                    m_svg = re.search(r"<svg\b[^>]*>.*?</svg>", code, flags=re.DOTALL | re.IGNORECASE)
                    self.answer_layout.addWidget(InlineSvgCard(m_svg.group(0) if m_svg else code, parent=self.answer_frame))
                elif lang == "mermaid":
                    m_svg = render_mermaid_to_svg(code)
                    if m_svg:
                        self.answer_layout.addWidget(InlineMermaidCard(code, m_svg, parent=self.answer_frame))
                    else:
                        self.answer_layout.addWidget(CodeBlockCard("mermaid", code, parent=self.answer_frame))
                elif lang in ("diff", "patch"):
                    self.answer_layout.addWidget(InlineDiffCard(code, parent=self.answer_frame))
                elif lang in ("csv", "tsv", "json"):
                    headers, rows = parse_tabular_data(lang, code)
                    if headers and rows:
                        self.answer_layout.addWidget(InlineTableCard(lang, code, headers, rows, parent=self.answer_frame))
                    else:
                        self.answer_layout.addWidget(CodeBlockCard(lang, code, parent=self.answer_frame))
                else:
                    self.answer_layout.addWidget(CodeBlockCard(lang or "text", code, parent=self.answer_frame))
                added_any = True
            pos = match.end()

        tail = cleaned[pos:].strip()
        # Kapanmamış ```paint / ```json bloğunu da temizleyip kurtar
        if tail.startswith("```"):
            m_open = re.match(r"^```\s*([a-zA-Z0-9_+\-]*)\s*(.*)$", tail, flags=re.DOTALL)
            if m_open and m_open.group(1).lower() in ("paint", "canvas", "draw", "json", ""):
                if self._add_paint_card(m_open.group(2)):
                    added_any = True
                    tail = ""

        if tail:
            if self._add_prose_or_unfenced_paint(tail):
                added_any = True

        for pb in paint_tag_blocks:
            if self._add_paint_card(pb):
                added_any = True

        if not added_any:
            lbl = QLabel(cleaned or "—")
            lbl.setWordWrap(True)
            lbl.setTextFormat(Qt.TextFormat.MarkdownText)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setProperty("role", "chat-body")
            self.answer_layout.addWidget(lbl)

        for cat, sprompt in studio_tags:
            scard = StudioBridgeCard(cat, sprompt, parent=self.answer_frame)
            scard.open_studio_requested.connect(self.studio_bridge_requested.emit)
            self.answer_layout.addWidget(scard)

    def mark_tool_invoked(self, cmd_preview: str):
        if not self._answer_text or self._answer_text == "...":
            self._answer_text = ""
            if self.stream_label is not None:
                self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
                self.stream_label.setText(f"🤖 Terminal aracı çağrıldı: $ {cmd_preview[:90]}")

    def finalize_markdown_and_stats(self, think_stats: str, answer_stats: str):
        if self._answer_text and self._answer_text != "...":
            self._render_rich_blocks(self._answer_text)
        if self.thinking_card is not None:
            if think_stats:
                self.thinking_card.set_stats(think_stats)
            self.thinking_card.collapse()
        if answer_stats:
            self.stats_lbl.setText(answer_stats)

    def _toggle_tts(self):
        if self._is_speaking_here and LocalTTSSpeaker.is_speaking():
            LocalTTSSpeaker.stop()
            self._is_speaking_here = False
            self.tts_btn.setText("🔊")
            return
        ok, msg = LocalTTSSpeaker.speak(
            self._answer_text or "",
            lang=i18n.current_lang,
            on_done=lambda: QTimer.singleShot(0, self._on_tts_done),
        )
        if ok:
            self._is_speaking_here = True
            self.tts_btn.setText("⏹")
        else:
            self.tts_btn.setToolTip(msg)
            self.tts_btn.setText("🔇")
            QTimer.singleShot(2500, lambda: self.tts_btn.setText("🔊"))

    def _on_tts_done(self):
        self._is_speaking_here = False
        if hasattr(self, "tts_btn"):
            self.tts_btn.setText("🔊")

    def _copy(self):
        QApplication.clipboard().setText(self._answer_text or "")
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1500, lambda: self.copy_btn.setText(i18n.tr("chat.btn_copy", "Kopyala")))
