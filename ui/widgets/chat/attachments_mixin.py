"""ChatView Mixin — Çoklu ekler, sürükle-bırak, ekran yakalama, sohbet içi arama, RAG ve dışa aktarma."""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSlot
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox, QPushButton

from core.i18n import i18n
from ui.widgets.chat.paint_canvas import InlinePaintCanvas
from ui.widgets.music.icons import load_svg_icon

ATTACHABLE_TEXT_EXTS = {
    ".txt", ".md", ".py", ".c", ".cpp", ".h", ".hpp", ".rs", ".go",
    ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".toml", ".xml", ".sql",
    ".sh", ".bash", ".zsh", ".ini", ".cfg", ".conf", ".csv", ".tsv", ".log", ".svg",
    ".html", ".css", ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
    ".epub", ".fb2", ".rtf", ".torrent",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class ChatAttachmentsAndSearchMixin:
    """Dosya/görsel ekleme, Paint kanvası, ekran yakalama, Ctrl+F arama, RAG ve bağlam özeti."""

    def _on_template_changed(self, idx: int):
        if idx == 1 and not self.agent_term_btn.isChecked():
            self.agent_term_btn.setChecked(True)

    def _on_agent_btn_toggled(self, checked: bool):
        self.chk_autopilot.blockSignals(True)
        self.chk_autopilot.setChecked(checked)
        self.chk_autopilot.blockSignals(False)
        self.agent_term_btn.setText(
            i18n.tr("chat.agent_terminal_on", "Ajan Terminali: AÇIK")
            if checked
            else i18n.tr("chat.agent_terminal", "Ajan Terminali")
        )

    def _sync_agent_toggle_from_drawer(self, checked: bool):
        self.agent_term_btn.setChecked(checked)

    def _is_agent_terminal_enabled(self) -> bool:
        return self.agent_term_btn.isChecked() or self.template_combo.currentIndex() == 1

    def _open_paint_canvas(self):
        canvas = InlinePaintCanvas(parent=self.messages_widget)
        canvas.attach_sketch_requested.connect(self._on_sketch_attached)
        self.messages_layout.addWidget(canvas)
        self._scroll_to_bottom()

    @pyqtSlot(str)
    def _on_sketch_attached(self, png_path: str):
        self._attach_image(png_path)
        self.input_field.setFocus()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                fp = url.toLocalFile()
                if fp and os.path.isfile(fp):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile() and os.path.isfile(url.toLocalFile())]
            if paths:
                self._attach_multiple_paths(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _pick_any_file(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            i18n.pick("Görsel, Kod veya Belge Seç (Çoklu Seçim)", "Select Images, Code or Documents (Multi-Select)"),
            os.path.expanduser("~"),
            "Desteklenenler (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.py *.c *.cpp *.h *.rs *.go *.js *.ts *.sh *.md *.txt *.json *.yaml *.yml *.csv *.tsv *.log *.svg *.html *.css *.pdf *.docx *.xlsx *.pptx *.odt *.ods *.epub *.torrent);;Görseller (*.png *.jpg *.jpeg *.webp *.bmp *.gif);;Belgeler & Kod (*.pdf *.docx *.xlsx *.pptx *.epub *.txt *.md *.py *.json *.csv);;Tümü (*)",
        )
        if files:
            self._attach_multiple_paths(files)

    def _attach_multiple_paths(self, paths: list):
        for fp in (paths or []):
            if not fp or not os.path.isfile(fp):
                continue
            ext = Path(fp).suffix.lower()
            if ext in IMAGE_EXTS:
                self._attach_image(fp)
            else:
                self._attach_text_file(fp)

    def _attach_pasted_qimage(self, qimg):
        try:
            cap_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_captures"))
            cap_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            cap_dir = Path(tempfile.gettempdir())
        dst = cap_dir / f"paste_{int(time.time() * 1000)}.png"
        try:
            if hasattr(qimg, "save") and qimg.save(str(dst), "PNG") and dst.is_file():
                self._attach_image(str(dst))
        except Exception:
            pass

    def _capture_screen_to_chat(self):
        """Masaüstü ekran görüntüsünü yakalayıp Vision LLM için sohbete ekler (Qt + Wayland/X11 yedekleri)."""
        try:
            cap_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_captures"))
            cap_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            cap_dir = Path(tempfile.gettempdir())
        dst = cap_dir / f"screen_{int(time.time() * 1000)}.png"

        captured = False
        try:
            scr = QApplication.primaryScreen()
            if scr is not None:
                pix = scr.grabWindow(0)
                if not pix.isNull() and pix.width() > 32 and pix.height() > 32:
                    captured = pix.save(str(dst), "PNG")
        except Exception:
            captured = False

        if not captured:
            for tool_cmd in (
                (["grim", str(dst)] if shutil.which("grim") else None),
                (["gnome-screenshot", "-f", str(dst)] if shutil.which("gnome-screenshot") else None),
                (["spectacle", "-b", "-n", "-o", str(dst)] if shutil.which("spectacle") else None),
                (["scrot", str(dst)] if shutil.which("scrot") else None),
            ):
                if not tool_cmd:
                    continue
                try:
                    rc = subprocess.run(tool_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8).returncode
                    if rc == 0 and dst.is_file() and dst.stat().st_size > 256:
                        captured = True
                        break
                except Exception:
                    continue

        if captured and dst.is_file():
            self._attach_image(str(dst))
            self.input_field.setFocus()
        else:
            QMessageBox.information(
                self,
                i18n.tr("chat.screen_capture_err_title", "Ekran Görüntüsü Alınamadı"),
                i18n.tr("chat.screen_capture_err_msg", "Masaüstü ekran görüntüsü alınamadı (grim / gnome-screenshot / scrot / Qt)."),
            )

    def _open_chat_search(self):
        self.chat_search_bar.setVisible(True)
        self.chat_search_input.setFocus()
        self.chat_search_input.selectAll()
        self._run_chat_search(self.chat_search_input.text())

    def _close_chat_search(self):
        self.chat_search_bar.setVisible(False)
        self.chat_search_input.clear()
        self._search_matches = []
        self._search_idx = -1
        for i in range(self.messages_layout.count()):
            it = self.messages_layout.itemAt(i)
            w = it.widget() if it else None
            if w is not None:
                w.setStyleSheet("")
        self.input_field.setFocus()

    def _run_chat_search(self, query: str):
        q = (query or "").strip().lower()
        self._search_matches = []
        self._search_idx = -1
        for i in range(self.messages_layout.count()):
            it = self.messages_layout.itemAt(i)
            w = it.widget() if it else None
            if w is None and it and it.layout() and it.layout().count() > 0:
                w = it.layout().itemAt(0).widget()
            if w is None:
                continue
            w.setStyleSheet("")
            if not q:
                continue
            txt = getattr(w, "_answer_text", "") or getattr(w, "_text", "") or getattr(w, "command", "")
            if q in str(txt).lower():
                self._search_matches.append(w)
        if self._search_matches:
            self._search_idx = 0
            self._highlight_search_target()
        else:
            self.chat_search_count_lbl.setText("0/0")

    def _step_chat_search(self, delta: int):
        if not self._search_matches:
            return
        self._search_idx = (self._search_idx + delta) % len(self._search_matches)
        self._highlight_search_target()

    def _highlight_search_target(self):
        if not (0 <= self._search_idx < len(self._search_matches)):
            return
        for idx, w in enumerate(self._search_matches):
            if idx == self._search_idx:
                w.setStyleSheet("border: 2px solid #38bdf8; border-radius: 10px;")
                self.scroll_area.ensureWidgetVisible(w, 20, 60)
            else:
                w.setStyleSheet("border: 1px solid rgba(56,189,248,0.35); border-radius: 10px;")
        self.chat_search_count_lbl.setText(f"{self._search_idx + 1}/{len(self._search_matches)}")

    @property
    def _attached_image(self):
        return self._attached_images[0] if self._attached_images else None

    @_attached_image.setter
    def _attached_image(self, val):
        if val is None:
            self._attached_images = []
        else:
            self._attached_images = [val]

    def _attach_image(self, fp: str):
        if not os.path.isfile(fp):
            return
        ext = Path(fp).suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext == "jpg" else f"image/{ext or 'png'}"
        norm_p = os.path.abspath(fp)
        try:
            b64 = base64.b64encode(Path(fp).read_bytes()).decode("utf-8")
            self._attached_images = [im for im in self._attached_images if os.path.abspath(im["path"]) != norm_p]
            self._attached_images.append({"path": norm_p, "mime": mime, "b64": b64, "name": Path(fp).name})
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Görsel Hatası", str(e))

    def _remove_attached_image(self, path_str: str):
        norm_p = os.path.abspath(path_str)
        self._attached_images = [im for im in self._attached_images if os.path.abspath(im["path"]) != norm_p]
        self._rebuild_attach_bar()

    def _attach_text_file(self, fp: str):
        if not os.path.isfile(fp):
            return
        p = Path(fp)
        ext = p.suffix.lower()
        norm_p = os.path.abspath(fp)
        try:
            if ext in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"):
                from core.library.parsers import extract_office_text
                info = extract_office_text(fp, max_chars=36000)
                content = str(info.get("text") or "")
            elif ext in (".epub", ".fb2", ".rtf", ".pdf"):
                from core.library.parsers import extract_ebook_text
                info = extract_ebook_text(fp, max_chars=36000)
                content = str(info.get("text") or "")
                if not content and ext == ".pdf":
                    content = subprocess.check_output(["pdftotext", fp, "-"], stderr=subprocess.DEVNULL, text=True, timeout=15)
            elif ext == ".torrent":
                from core.library.parsers import parse_torrent_file
                info = parse_torrent_file(fp)
                content = json.dumps(info, ensure_ascii=False, indent=2)
            else:
                content = p.read_text(encoding="utf-8", errors="ignore")
            content = content[:36000]
            self._attached_files = [f for f in self._attached_files if f.get("path", f["name"]) != norm_p]
            self._attached_files.append({"name": p.name, "path": norm_p, "content": content})
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Dosya Okuma Hatası", str(e))

    def _clear_all_attachments(self):
        self._attached_images = []
        self._attached_files = []
        self._rebuild_attach_bar()

    def _remove_attached_file(self, key: str):
        self._attached_files = [f for f in self._attached_files if f.get("path", f["name"]) != key and f["name"] != key]
        self._rebuild_attach_bar()

    def _rebuild_attach_bar(self):
        while self.attach_bar_layout.count():
            it = self.attach_bar_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        total_cnt = len(self._attached_images) + len(self._attached_files)
        self.attach_bar.setVisible(total_cnt > 0)
        if total_cnt == 0:
            return
        if total_cnt >= 2:
            clr_all = QPushButton(i18n.pick(f"✖ Tümü ({total_cnt})", f"✖ All ({total_cnt})"))
            clr_all.setProperty("class", "mini-btn")
            clr_all.setToolTip(i18n.pick("Tüm ekli görsel ve dosyaları kaldır", "Clear all attached images and files"))
            clr_all.clicked.connect(self._clear_all_attachments)
            self.attach_bar_layout.addWidget(clr_all)
        for im in self._attached_images:
            im_path = im["path"]
            thumb = QLabel()
            thumb.setFixedSize(36, 36)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setStyleSheet("border: 1px solid #334155; border-radius: 4px; background: #0f172a;")
            pix = QPixmap(im_path)
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.attach_bar_layout.addWidget(thumb)
            chip = QPushButton(f"🖼 {im['name'][:26]} ✖")
            chip.setProperty("class", "mini-btn")
            chip.setFixedHeight(32)
            chip.setToolTip(im_path)
            chip.clicked.connect(lambda _c=False, p=im_path: self._remove_attached_image(p))
            self.attach_bar_layout.addWidget(chip)
        for af in self._attached_files:
            fn = af["name"]
            fk = af.get("path", fn)
            chip = QPushButton(f"{fn[:26]} ({len(af['content']) // 1024 or 1} KB) ×")
            chip.setProperty("class", "mini-btn")
            chip.setIcon(load_svg_icon("ui_attach.svg", "#60a5fa", 13))
            chip.setFixedHeight(32)
            chip.setToolTip(fk)
            chip.clicked.connect(lambda _c=False, key=fk: self._remove_attached_file(key))
            self.attach_bar_layout.addWidget(chip)
        self.attach_bar_layout.addStretch()

    def _update_context_bar(self):
        total_chars = 0
        for m in self._messages:
            c = m.get("content", "")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            total_chars += len(str(c))
        est_tok = total_chars // 4
        max_ctx = max(2048, int(self.llm_engine.ctx_size or 8192))
        pct = min(100, int((est_tok / float(max_ctx)) * 100))
        self.ctx_bar.setValue(pct)
        tok_s = f"{est_tok / 1000:.1f}K" if est_tok >= 1000 else str(est_tok)
        ctx_s = f"{max_ctx // 1024}K" if max_ctx >= 1024 else str(max_ctx)
        self.ctx_bar.setFormat(i18n.pick(f"Ctx: {tok_s}/{ctx_s} (%{pct})", f"Ctx: {tok_s}/{ctx_s} ({pct}%)"))

    def _compact_context(self):
        if self._is_generating or not self.llm_engine.is_running():
            QMessageBox.information(
                self,
                i18n.pick("Bağlam Özetle", "Summarize Context"),
                i18n.pick(
                    "Özetleme için bellekte aktif bir model olmalı ve üretim devam etmemelidir.",
                    "An active model must be loaded and idle to summarize context.",
                ),
            )
            return
        if len(self._messages) < 3:
            QMessageBox.information(
                self,
                i18n.pick("Bağlam Özetle", "Summarize Context"),
                i18n.pick("Özetlenecek kadar mesaj henüz birikmedi.", "Not enough messages yet to summarize."),
            )
            return
        transcript = []
        for m in self._messages:
            c = m.get("display") or m.get("content", "")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            role = "Kullanıcı" if m.get("role") == "user" else ("Terminal" if m.get("role") == "tool" else "Asistan")
            transcript.append(f"{role}: {str(c)[:1200]}")
        compact_prompt = (
            "Aşağıdaki sohbet geçmişini sonraki sorularda bağlam olarak kullanılmak üzere "
            "tüm önemli teknik kararları, dosya yollarını ve sonuçları koruyarak kısa maddeler halinde özetle:\n\n"
            + "\n".join(transcript[-24:])
        )
        self._compact_mode = True
        self._start_llm_request(
            payload_msgs=[{"role": "system", "content": "Kısa ve eksiksiz teknik özet çıkar."}, {"role": "user", "content": compact_prompt}],
            placeholder_text="Sohbet geçmişi özetleniyor...",
            allow_tools=False,
        )

    def _refresh_rag_summary(self):
        rows, chunks = self.rag_mgr.get_summary()
        self.lbl_rag_stat.setText(i18n.pick(f"{len(rows)} belge ({chunks} parça)", f"{len(rows)} docs ({chunks} chunks)"))

    def _rag_add_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            i18n.pick("RAG Belge/Kod Ekle", "Add RAG Documents/Code"),
            os.path.expanduser("~"),
            "Documents (*.pdf *.md *.txt *.py *.c *.cpp *.h *.json *.yaml *.sh *.csv *.log)",
        )
        for f in files:
            self.rag_mgr.add_file(f)
        self._refresh_rag_summary()

    def _rag_add_folder(self):
        d = QFileDialog.getExistingDirectory(self, i18n.pick("RAG Klasörü Seç", "Select RAG Folder"), os.path.expanduser("~"))
        if d:
            self.rag_mgr.add_directory(d)
            self._refresh_rag_summary()

    def _rag_clear(self):
        self.rag_mgr.clear_all()
        self._refresh_rag_summary()

    def _export_markdown(self):
        if not self._messages:
            return
        fp, _ = QFileDialog.getSaveFileName(self, i18n.pick("Sohbeti Kaydet", "Export Chat"), os.path.expanduser("~/chat.md"), "Markdown (*.md)")
        if not fp:
            return
        lines = [f"# Linux AI Studio Sohbet Günlüğü\n- Tarih: {time.strftime('%Y-%m-%d %H:%M')}\n- Model: {self.llm_engine.current_model_name or '—'}\n\n---\n"]
        for m in self._messages:
            r = m.get("role")
            if r == "tool":
                lines.append(f"### 🤖 Ajan Terminali (`{m.get('command', '')}`)\n```text\n{m.get('content', '')}\n```\n")
                continue
            role = "Kullanıcı" if r == "user" else "Asistan"
            content = m.get("display") or m.get("content", "")
            if isinstance(content, list):
                content = " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
            if m.get("thinking"):
                lines.append(f"### {role} (Düşünce)\n> {m['thinking']}\n")
            lines.append(f"### {role}\n{content}\n")
        Path(fp).write_text("\n".join(lines), encoding="utf-8")
