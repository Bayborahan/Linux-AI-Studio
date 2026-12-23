"""Sohbet içi zengin önizleme kartları: Mermaid, Tablo, Diff, LaTeX ve Stüdyo Köprüsü."""
import csv
import html as _html
import os
from pathlib import Path

from PyQt6.QtCore import QByteArray, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from core.chat_renderers import (
    parse_unified_diff,
    pretty_format_latex,
    render_latex_png_bytes,
    render_mermaid_to_svg,
)
from core.i18n import i18n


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
        self.code_toggle_btn.setText(
            i18n.tr("chat.btn_hide_code", "Kodu Gizle") if checked else i18n.tr("chat.btn_edit_code", "Kodu Düzenle")
        )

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
        fp, _ = QFileDialog.getSaveFileName(
            self, i18n.pick("Diyagramı Kaydet", "Save Diagram"), os.path.expanduser("~/diagram.svg"), "SVG (*.svg);;PNG (*.png)"
        )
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
        fp, _ = QFileDialog.getSaveFileName(
            self, i18n.pick("Tabloyu CSV Olarak Kaydet", "Save Table as CSV"), os.path.expanduser("~/table.csv"), "CSV (*.csv)"
        )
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
            '<pre style="margin:0; font-family:monospace; white-space:pre-wrap;">'
            + "".join(html_lines)
            + "</pre>"
        )
        n_ln = min(18, max(3, len(self.parsed["lines"]) + 1))
        view.setFixedHeight(min(320, n_ln * 19 + 18))
        layout.addWidget(view)

    def _save_patch(self):
        fp, _ = QFileDialog.getSaveFileName(
            self, i18n.pick("Yamayı Kaydet", "Save Patch"), os.path.expanduser("~/changes.patch"), "Patch (*.patch *.diff)"
        )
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
        txt_lbl.setProperty("role", "math-body")
        txt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        txt_lbl.setWordWrap(True)
        txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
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
        title, btn_txt = meta.get(
            category, (i18n.pick("Studio Köprüsü", "Studio Bridge"), i18n.pick("Stüdyoda Aç →", "Open in Studio →"))
        )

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
