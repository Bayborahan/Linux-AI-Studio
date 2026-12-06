"""
Linux AI Studio — Yan Panel Canlı Mini-Uygulama / Artifact Stüdyosu (Live Artifact Drawer)
Sohbetin sağında açılır; modelin ürettiği etkileşimli HTML+CSS+JS mini uygulamaları,
SVG tasarımları veya Markdown belgelerini sürüm geçmişiyle (v1, v2...) tutar,
canlı düzenleme, tek tıkla tarayıcıda çalıştırma ve bağımsız HTML olarak dışa aktarma sunar.
"""
import os
import subprocess
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from core.i18n import i18n


class LiveArtifactDrawer(QFrame):
    """Sohbetin sağında açılan etkileşimli Mini-Uygulama / Artifact yan paneli."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "settings-group")
        self.setMinimumWidth(340)
        self.setMaximumWidth(520)
        self.setVisible(False)
        self._versions = []  # [{"title", "kind", "code", "ts"}]
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        self.title_lbl = QLabel(i18n.pick("🧩 Canlı Uygulama Stüdyosu", "🧩 Live Artifact Studio"))
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        hdr.addWidget(self.title_lbl, 1)

        self.ver_combo = QComboBox()
        self.ver_combo.setMaximumWidth(110)
        self.ver_combo.currentIndexChanged.connect(self._on_version_selected)
        hdr.addWidget(self.ver_combo)

        b_close = QPushButton("✖")
        b_close.setProperty("class", "mini-btn")
        b_close.setFixedSize(26, 26)
        b_close.clicked.connect(lambda: self.setVisible(False))
        hdr.addWidget(b_close)
        lay.addLayout(hdr)

        self.meta_lbl = QLabel(i18n.pick(
            "Model bir HTML uygulaması, hesaplayıcı, oyun veya SVG ürettiğinde burada canlı sürüm geçmişiyle açılır.",
            "When the model builds an HTML app, calculator, game, or SVG, it opens here with version history.",
        ))
        self.meta_lbl.setProperty("role", "muted")
        self.meta_lbl.setWordWrap(True)
        lay.addWidget(self.meta_lbl)

        self.tabs = QTabWidget()

        # Sekme 1: Önizleme (SVG için gerçek görsel, HTML/MD için zengin önizleme)
        self.preview_wrap = QWidget()
        pv = QVBoxLayout(self.preview_wrap)
        pv.setContentsMargins(4, 4, 4, 4)
        self.svg_preview_lbl = QLabel()
        self.svg_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.svg_preview_lbl.setVisible(False)
        self.text_preview = QTextBrowser()
        self.text_preview.setOpenExternalLinks(True)
        pv.addWidget(self.svg_preview_lbl)
        pv.addWidget(self.text_preview, 1)
        self.tabs.addTab(self.preview_wrap, i18n.pick("👁 Önizleme", "👁 Preview"))

        # Sekme 2: Canlı Düzenlenebilir Kod
        self.code_edit = QPlainTextEdit()
        self.code_edit.setPlaceholderText("<!-- HTML / CSS / JS / SVG -->")
        self.tabs.addTab(self.code_edit, i18n.pick("💻 Kaynak Kod", "💻 Source Code"))
        lay.addWidget(self.tabs, 1)

        # Alt aksiyon çubuğu
        act = QHBoxLayout()
        act.setSpacing(6)
        self.run_browser_btn = QPushButton(i18n.pick("🌐 Tarayıcıda Canlı Çalıştır", "🌐 Run Live in Browser"))
        self.run_browser_btn.setProperty("class", "primary-btn")
        self.run_browser_btn.clicked.connect(self.launch_in_browser)

        self.copy_btn = QPushButton(i18n.pick("📋 Kopyala", "📋 Copy"))
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.code_edit.toPlainText()))

        self.export_btn = QPushButton(i18n.pick("💾 Kaydet", "💾 Export"))
        self.export_btn.setProperty("class", "mini-btn")
        self.export_btn.clicked.connect(self.export_artifact)

        act.addWidget(self.run_browser_btn, 1)
        act.addWidget(self.copy_btn)
        act.addWidget(self.export_btn)
        lay.addLayout(act)

    def load_artifact(self, title: str, code: str, kind: str = "html", show_panel: bool = True):
        rec = {
            "title": (title or "Mini Uygulama").strip(),
            "kind": (kind or "html").strip().lower(),
            "code": code or "",
            "ts": time.strftime("%H:%M:%S"),
        }
        self._versions.append(rec)
        self.ver_combo.blockSignals(True)
        self.ver_combo.addItem(f"v{len(self._versions)} • {rec['ts']}")
        self.ver_combo.setCurrentIndex(len(self._versions) - 1)
        self.ver_combo.blockSignals(False)
        self._render_record(rec)
        if show_panel:
            self.setVisible(True)

    def _on_version_selected(self, idx: int):
        if 0 <= idx < len(self._versions):
            self._render_record(self._versions[idx])

    def _render_record(self, rec: dict):
        kind = rec.get("kind", "html")
        code = rec.get("code", "")
        self.title_lbl.setText(f"🧩 {rec.get('title', 'Artifact')}")
        self.meta_lbl.setText(f"{kind.upper()} • {len(code)} karakter • {rec.get('ts', '')}")
        self.code_edit.setPlainText(code)

        if kind == "svg":
            pix = QPixmap()
            if pix.loadFromData(code.encode("utf-8")):
                self.svg_preview_lbl.setPixmap(pix.scaled(360, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                self.svg_preview_lbl.setVisible(True)
                self.text_preview.setVisible(False)
                return
        self.svg_preview_lbl.setVisible(False)
        self.text_preview.setVisible(True)
        if kind == "markdown":
            self.text_preview.setMarkdown(code)
        else:
            # HTML: temel görsel önizleme + interaktif JS için Tarayıcıda Çalıştır ipucu
            self.text_preview.setHtml(code)

    def _current_kind(self) -> str:
        idx = self.ver_combo.currentIndex()
        if 0 <= idx < len(self._versions):
            return self._versions[idx].get("kind", "html")
        return "html"

    def launch_in_browser(self) -> str:
        code = self.code_edit.toPlainText().strip()
        if not code:
            return ""
        kind = self._current_kind()
        ext = ".svg" if kind == "svg" else ".html"
        out_dir = Path(tempfile.gettempdir()) / "linux_ai_studio_artifacts"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_f = out_dir / f"artifact_{int(time.time() * 1000)}{ext}"
        out_f.write_text(code, encoding="utf-8")
        try:
            subprocess.Popen(["xdg-open", str(out_f)], start_new_session=True)
        except Exception:
            pass
        return str(out_f)

    def export_artifact(self):
        code = self.code_edit.toPlainText()
        if not code.strip():
            return
        kind = self._current_kind()
        ext = "svg" if kind == "svg" else ("md" if kind == "markdown" else "html")
        dst, _ = QFileDialog.getSaveFileName(
            self,
            i18n.pick("Mini Uygulamayı Kaydet", "Export Live Artifact"),
            os.path.join(os.path.expanduser("~"), f"mini_app.{ext}"),
        )
        if dst:
            Path(dst).write_text(code, encoding="utf-8")
