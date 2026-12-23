"""Sohbet içi çalışan Python/Kod bloğu ve canlı SVG önizleme kartları."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import QByteArray, QRectF, QThread, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from core.i18n import i18n
from ui.widgets.chat.syntax_highlighter import CodeSyntaxHighlighter
from ui.widgets.music.icons import load_svg_icon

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
    "skimage": "scikit-image",
}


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
                    text=True,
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
                timeout=180,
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

            self.run_py_btn = QPushButton(i18n.tr("chat.code_run_py", "Çalıştır (Python)"))
            self.run_py_btn.setProperty("class", "primary-btn")
            self.run_py_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
            self.run_py_btn.clicked.connect(self._run_python)
            hdr.addWidget(self.run_py_btn)

        if self.language in ("html", "htm", "xhtml"):
            self.preview_html_btn = QPushButton(i18n.tr("chat.code_preview_html", "Canlı Önizle"))
            self.preview_html_btn.setProperty("class", "primary-btn")
            self.preview_html_btn.setIcon(load_svg_icon("ui_globe.svg", "#ffffff", 13))
            self.preview_html_btn.setToolTip(i18n.tr("chat.code_preview_html_tip", "HTML/CSS/JS kodunu sistem tarayıcısında canlı olarak aç"))
            self.preview_html_btn.clicked.connect(self._open_html_preview)
            hdr.addWidget(self.preview_html_btn)

        self.save_btn = QPushButton(i18n.tr("chat.code_save", "Kaydet"))
        self.save_btn.setProperty("class", "mini-btn")
        self.save_btn.setIcon(load_svg_icon("photo_save.svg", "#cbd5e1", 12))
        self.save_btn.clicked.connect(self._save_file)
        hdr.addWidget(self.save_btn)

        self.copy_btn = QPushButton(i18n.tr("chat.btn_copy", "Kopyala"))
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 12))
        self.copy_btn.clicked.connect(self._copy)
        hdr.addWidget(self.copy_btn)
        layout.addLayout(hdr)

        self.code_view = QTextEdit()
        self.code_view.setObjectName("TerminalBox")
        self.code_view.setReadOnly(True)
        self._highlighter = CodeSyntaxHighlighter(self.code_view.document(), self.language)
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
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1500, lambda: self.copy_btn.setText(i18n.tr("chat.btn_copy", "Kopyala")))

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
                self.preview_html_btn.setText(i18n.tr("chat.code_opened", "Açıldı ✓"))
                QTimer.singleShot(1600, lambda: self.preview_html_btn.setText(i18n.tr("chat.code_preview_html", "Canlı Önizle")))
        except Exception:
            pass

    def _save_file(self):
        ext_map = {
            "python": "py", "py": "py", "bash": "sh", "sh": "sh",
            "cpp": "cpp", "c": "c", "json": "json", "html": "html",
            "css": "css", "js": "js", "rust": "rs", "yaml": "yaml",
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

        b_zout = QPushButton("−")
        b_zout.setProperty("class", "mini-btn")
        b_zout.setFixedWidth(26)
        b_zout.clicked.connect(lambda: self._change_zoom(0.8))
        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setProperty("role", "model-meta")
        b_zin = QPushButton("+")
        b_zin.setProperty("class", "mini-btn")
        b_zin.setFixedWidth(26)
        b_zin.clicked.connect(lambda: self._change_zoom(1.25))
        self.bg_btn = QPushButton("Arka Plan: Dama")
        self.bg_btn.setProperty("class", "mini-btn")
        self.bg_btn.clicked.connect(self._cycle_bg)
        self.edit_btn = QPushButton("Kodu Düzenle")
        self.edit_btn.setProperty("class", "mini-btn")
        self.edit_btn.clicked.connect(self._toggle_editor)
        b_svg = QPushButton("SVG")
        b_svg.setProperty("class", "mini-btn")
        b_svg.clicked.connect(self._export_svg)
        b_png = QPushButton("PNG")
        b_png.setProperty("class", "mini-btn")
        b_png.clicked.connect(self._export_png)
        self.copy_btn = QPushButton("Kopyala")
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy_svg)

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
