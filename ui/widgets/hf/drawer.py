from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QFrame,
    QPushButton, QLineEdit, QCheckBox, QTextBrowser, QSizePolicy, QSplitter, QComboBox
)
from PyQt6.QtCore import Qt, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QTextDocument
from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector
from core.i18n import i18n
from core.hf.search import HFRepoDetailWorker
from core.hf.file_roles import describe_hf_file, get_format_guide_md
from core.hf.readme_renderer import render_hf_readme_html, HFReadmeImageLoader
from core.hf.translator import TRANSLATE_LANGUAGES, HFReadmeTranslatorWorker, get_cached_translation
from ui.widgets.hf.cards import _fmt_num, HFFileRow
from ui.widgets.music.icons import load_svg_icon


class HFModelDetailDrawer(QFrame):
    close_requested = pyqtSignal()
    download_requested = pyqtSignal(str, str, dict, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HFModelDetailDrawer")
        self.setProperty("class", "settings-drawer")
        self.config = ConfigManager()
        self._worker = None
        self._img_loader = None
        self._tr_worker = None
        self._current_item = None
        self._all_files = []
        self._mmproj_files = []
        self._web_url = ""
        self._raw_readme = ""
        self._translated_readme = ""
        self._showing_translated = False
        self._translated_lang_active = ""
        self._loaded_img_keys = set()
        self._role_filter = "all"
        self._role_filter_btns = {}
        self._init_ui()

    def _is_dark_theme(self) -> bool:
        return str(self.config.get("theme", "dark")).lower() != "light"

    def _active_readme_md(self) -> str:
        return self._translated_readme if (self._showing_translated and self._translated_readme) else self._raw_readme

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.repo_title = QLabel(i18n.pick("Model Detayı", "Model Details"))
        self.repo_title.setProperty("role", "section-title")
        self.repo_title.setWordWrap(True)
        hdr.addWidget(self.repo_title, 1)

        self.open_web_btn = QPushButton(i18n.tr("hf.open_web", "HF'de Aç"))
        self.open_web_btn.setProperty("class", "mini-btn")
        self.open_web_btn.setIcon(load_svg_icon("ui_globe.svg", "#60a5fa", 13))
        self.open_web_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._web_url)) if self._web_url else None)
        hdr.addWidget(self.open_web_btn)

        close_btn = QPushButton()
        close_btn.setProperty("class", "music-icon-btn")
        close_btn.setFixedSize(28, 28)
        close_btn.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 14))
        close_btn.clicked.connect(self.close_requested.emit)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self.repo_meta_lbl = QLabel("")
        self.repo_meta_lbl.setProperty("role", "model-meta")
        self.repo_meta_lbl.setWordWrap(True)
        root.addWidget(self.repo_meta_lbl)

        splitter = QSplitter(Qt.Orientation.Vertical)

        # ---- ÜST BÖLÜM: Dosyalar & Quant ----
        files_box = QFrame()
        files_box.setProperty("class", "settings-group")
        fl = QVBoxLayout(files_box)
        fl.setContentsMargins(8, 8, 8, 8)
        fl.setSpacing(6)

        f_top = QHBoxLayout()
        self.f_lbl = QLabel()
        self.f_lbl.setProperty("role", "section-title")
        f_top.addWidget(self.f_lbl, 1)

        self.guide_btn = QPushButton()
        self.guide_btn.setProperty("class", "mini-btn")
        self.guide_btn.setCheckable(True)
        self.guide_btn.setIcon(load_svg_icon("music_info.svg", "#38bdf8", 13))
        f_top.addWidget(self.guide_btn)

        self.file_filter = QLineEdit()
        self.file_filter.setFixedWidth(140)
        self.file_filter.textChanged.connect(self._render_file_rows)
        f_top.addWidget(self.file_filter)
        fl.addLayout(f_top)

        self.guide_lbl = QLabel(get_format_guide_md())
        self.guide_lbl.setTextFormat(Qt.TextFormat.MarkdownText)
        self.guide_lbl.setProperty("role", "model-meta")
        self.guide_lbl.setWordWrap(True)
        self.guide_lbl.setVisible(False)
        self.guide_btn.toggled.connect(self.guide_lbl.setVisible)
        fl.addWidget(self.guide_lbl)

        rf_row = QHBoxLayout()
        rf_row.setSpacing(4)
        for rk in ("all", "main", "encoder", "vae", "lora"):
            rb = QPushButton()
            rb.setProperty("class", "quick-filter-pill")
            rb.setCheckable(True)
            rb.setChecked(rk == "all")
            rb.clicked.connect(lambda _c, k=rk: self._set_role_filter(k))
            self._role_filter_btns[rk] = rb
            rf_row.addWidget(rb)
        rf_row.addStretch()
        fl.addLayout(rf_row)

        self.mmproj_chk = QCheckBox()
        self.mmproj_chk.setChecked(True)
        self.mmproj_chk.setVisible(False)
        fl.addWidget(self.mmproj_chk)

        self.files_status_lbl = QLabel("")
        self.files_status_lbl.setProperty("role", "muted")
        fl.addWidget(self.files_status_lbl)

        self.files_scroll = QScrollArea()
        self.files_scroll.setWidgetResizable(True)
        self.files_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.files_scroll.setMinimumHeight(170)
        self.files_container = QWidget()
        self.files_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.files_layout = QVBoxLayout(self.files_container)
        self.files_layout.setContentsMargins(0, 0, 0, 0)
        self.files_layout.setSpacing(5)
        self.files_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.files_scroll.setWidget(self.files_container)
        fl.addWidget(self.files_scroll, 1)
        splitter.addWidget(files_box)

        # ---- ALT BÖLÜM: Model Kartı (README) + Çoklu Dil Çeviri ----
        card_box = QFrame()
        card_box.setProperty("class", "settings-group")
        cl = QVBoxLayout(card_box)
        cl.setContentsMargins(8, 8, 8, 8)
        cl.setSpacing(5)

        c_hdr = QHBoxLayout()
        self.c_lbl = QLabel()
        self.c_lbl.setProperty("role", "section-title")
        c_hdr.addWidget(self.c_lbl, 1)
        self.img_stat_lbl = QLabel("")
        self.img_stat_lbl.setProperty("role", "model-meta")
        c_hdr.addWidget(self.img_stat_lbl)
        cl.addLayout(c_hdr)

        tr_row = QHBoxLayout()
        tr_row.setSpacing(5)

        self.tr_lang_combo = QComboBox()
        for code, lbl in TRANSLATE_LANGUAGES:
            self.tr_lang_combo.addItem(lbl, code)
        saved_tl = str(self.config.get("hf_translate_lang") or ("tr" if i18n.current_lang == "tr" else "en"))
        if (idx_tl := self.tr_lang_combo.findData(saved_tl)) >= 0:
            self.tr_lang_combo.setCurrentIndex(idx_tl)
        self.tr_lang_combo.currentIndexChanged.connect(self._on_tr_pref_changed)

        self.tr_engine_combo = QComboBox()
        self.tr_engine_combo.addItem("Web (Edge/Google)", "google")
        self.tr_engine_combo.addItem(i18n.pick("Yerel LLM", "Local LLM"), "llm")
        saved_eng = str(self.config.get("hf_translate_engine") or "google")
        if (idx_te := self.tr_engine_combo.findData(saved_eng)) >= 0:
            self.tr_engine_combo.setCurrentIndex(idx_te)
        self.tr_engine_combo.currentIndexChanged.connect(self._on_tr_pref_changed)

        self.translate_btn = QPushButton()
        self.translate_btn.setProperty("class", "mini-btn")
        self.translate_btn.setIcon(load_svg_icon("ui_globe.svg", "#38bdf8", 13))
        self.translate_btn.clicked.connect(self._on_translate_clicked)

        tr_row.addWidget(self.tr_lang_combo, 1)
        tr_row.addWidget(self.tr_engine_combo)
        tr_row.addWidget(self.translate_btn)
        cl.addLayout(tr_row)

        self.tr_status_lbl = QLabel("")
        self.tr_status_lbl.setProperty("role", "model-meta")
        self.tr_status_lbl.setWordWrap(True)
        self.tr_status_lbl.setVisible(False)
        cl.addWidget(self.tr_status_lbl)

        self.readme_view = QTextBrowser()
        self.readme_view.setOpenExternalLinks(True)
        cl.addWidget(self.readme_view, 1)
        splitter.addWidget(card_box)

        splitter.setSizes([295, 355])
        root.addWidget(splitter, 1)
        self.retranslate_ui()

    def _sync_translate_btn_label(self):
        self.translate_btn.setText(i18n.pick("↩ Orijinal", "↩ Original") if self._showing_translated else i18n.pick("Çevir", "Translate"))

    def _on_tr_pref_changed(self):
        tl = self.tr_lang_combo.currentData() or "tr"
        eng = self.tr_engine_combo.currentData() or "google"
        self.config.set("hf_translate_lang", tl)
        self.config.set("hf_translate_engine", eng)
        if self._showing_translated and tl != self._translated_lang_active:
            self._showing_translated = False
            self._sync_translate_btn_label()
            if self._current_item and self._raw_readme:
                self._start_translation()

    def _on_translate_clicked(self):
        if not self._current_item or not self._raw_readme.strip():
            return
        if self._showing_translated:
            self._showing_translated = False
            self._sync_translate_btn_label()
            self.tr_status_lbl.setVisible(False)
            self._rerender_active_readme(keep_scroll=True)
            return
        self._start_translation()

    def _start_translation(self):
        if not self._current_item or not self._raw_readme.strip():
            return
        repo_id = self._current_item["id"]
        tl = self.tr_lang_combo.currentData() or "tr"
        eng = self.tr_engine_combo.currentData() or "google"
        cached = get_cached_translation(repo_id, tl, eng)
        if cached:
            self._translated_readme = cached
            self._translated_lang_active = tl
            self._showing_translated = True
            self._sync_translate_btn_label()
            self.tr_status_lbl.setText(f"✓ {self.tr_lang_combo.currentText()} ({eng.upper()})")
            self.tr_status_lbl.setVisible(True)
            self._rerender_active_readme(keep_scroll=False)
            return

        self.translate_btn.setEnabled(False)
        self.translate_btn.setText("⏳ ...")
        self.tr_status_lbl.setText(i18n.pick("⏳ Model kartı çevriliyor...", "⏳ Translating model card..."))
        self.tr_status_lbl.setVisible(True)

        self._tr_worker = HFReadmeTranslatorWorker(repo_id, self._raw_readme, tl, engine=eng, parent=self)
        self._tr_worker.progress.connect(self.tr_status_lbl.setText, Qt.ConnectionType.QueuedConnection)
        self._tr_worker.finished_translation.connect(self._on_translation_ready, Qt.ConnectionType.QueuedConnection)
        self._tr_worker.start()

    @pyqtSlot(str, str, str, str, str)
    def _on_translation_ready(self, repo_id: str, target_lang: str, used_engine: str, translated_md: str, err: str):
        self.translate_btn.setEnabled(True)
        if not self._current_item or self._current_item["id"] != repo_id:
            self._sync_translate_btn_label()
            return
        if err or not translated_md:
            self._showing_translated = False
            self._sync_translate_btn_label()
            self.tr_status_lbl.setText(f"⚠ {err or 'Çeviri tamamlanamadı.'}")
            self.tr_status_lbl.setVisible(True)
            return

        self._translated_readme = translated_md
        self._translated_lang_active = target_lang
        self._showing_translated = True
        self._sync_translate_btn_label()
        eng_lbl = used_engine
        self.tr_status_lbl.setText(f"✓ {self.tr_lang_combo.currentText()} ({eng_lbl})")
        self.tr_status_lbl.setVisible(True)
        self._rerender_active_readme(keep_scroll=False)

    def _rerender_active_readme(self, keep_scroll: bool = True):
        if not self._current_item or not self._raw_readme:
            return
        sb = self.readme_view.verticalScrollBar()
        pos = sb.value() if keep_scroll else 0
        html_str, _ = render_hf_readme_html(
            self._active_readme_md(), self._current_item["id"], self._loaded_img_keys, is_dark=self._is_dark_theme()
        )
        self.readme_view.setHtml(html_str)
        sb.setValue(pos)

    def retranslate_ui(self):
        self.open_web_btn.setText(i18n.tr("hf.open_web", "HF'de Aç"))
        self.guide_btn.setText(i18n.tr("hf.guide_btn", "Rehber"))
        self.guide_lbl.setText(get_format_guide_md())
        self.f_lbl.setText(i18n.pick("📦 Dosyalar & Quant Seçenekleri", "📦 Files & Quantization Options"))
        self.c_lbl.setText(i18n.pick("📄 Model Kartı & Bilgilendirme (README)", "📄 Model Card & Info (README)"))
        self.file_filter.setPlaceholderText(i18n.pick("Quant ara (Q4_K_M...)", "Filter quant (Q4_K_M...)"))
        self.tr_engine_combo.setItemText(1, i18n.pick("Yerel LLM", "Local LLM"))
        self._sync_translate_btn_label()

        role_labels = {
            "all": i18n.pick("Tümü", "All"),
            "main": i18n.pick("Ana Model", "Main Model"),
            "encoder": "Encoder / LLM",
            "vae": "VAE / Codec",
            "lora": i18n.pick("LoRA / Ek", "LoRA / Add-on"),
        }
        for rk, btn in self._role_filter_btns.items():
            btn.setText(role_labels.get(rk, rk))

        if self._current_item:
            self._update_repo_meta_label()
            self._render_file_rows()
            if self._raw_readme:
                self._rerender_active_readme(keep_scroll=True)

    def _get_hw_budget(self, category: str) -> tuple:
        try:
            alloc = self.config.get("hardware_allocation", {}).get(category, {})
            res = HardwareDetector.resolve_allocated_gpu(alloc)
            prim = res.get("primary") or {}
            vram = 0.0 if prim.get("is_cpu") else float(prim.get("effective_vram_gb") or 0.0)
            ram = float(res.get("ram_total_gb") or 16.0)
            return vram, ram
        except Exception:
            return 0.0, 32.0

    def _update_repo_meta_label(self):
        item = self._current_item
        if not item:
            return
        upd_lbl = i18n.pick("Güncelleme", "Updated")
        self.repo_meta_lbl.setText(
            f"⬇ {_fmt_num(item.get('downloads', 0))}  •  ❤ {_fmt_num(item.get('likes', 0))}  •  "
            f"{upd_lbl}: {item.get('last_modified') or '—'}  •  {item.get('pipeline_tag') or item.get('category', '').upper()}"
        )

    def load_repo(self, item: dict):
        self._current_item = item
        self._all_files = []
        self._mmproj_files = []
        self._raw_readme = ""
        self._translated_readme = ""
        self._showing_translated = False
        self._translated_lang_active = ""
        self._loaded_img_keys = set()
        self.translate_btn.setEnabled(False)
        self._sync_translate_btn_label()
        self.tr_status_lbl.setVisible(False)
        self.file_filter.clear()
        self.mmproj_chk.setVisible(False)
        self.repo_title.setText(item["id"])
        self._update_repo_meta_label()
        self.files_status_lbl.setText(i18n.pick("⏳ Depo dosya ağacı ve quant listesi çekiliyor...", "⏳ Fetching repository file tree and quants..."))
        self.files_status_lbl.setVisible(True)
        self.img_stat_lbl.setText("")
        self.readme_view.setPlainText(i18n.pick("Model kartı (README.md) yükleniyor...", "Loading model card (README.md)..."))
        self._clear_file_rows()

        self._worker = HFRepoDetailWorker(item["id"], item["category"], item["subtab"], parent=self)
        self._worker.detail_ready.connect(self._on_detail_ready, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    def _clear_file_rows(self):
        while self.files_layout.count():
            it = self.files_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    @pyqtSlot(str, dict, str)
    def _on_detail_ready(self, repo_id: str, detail: dict, err: str):
        if not self._current_item or self._current_item["id"] != repo_id:
            return
        if err:
            self.files_status_lbl.setText(f"{i18n.pick('Hata', 'Error')}: {err}")
            self.files_status_lbl.setVisible(True)
            self.readme_view.setPlainText(f"{i18n.pick('Depo bilgisi alınamadı', 'Could not load repository info')}:\n{err}")
            return

        self._web_url = detail.get("web_url", "")
        self._all_files = detail.get("files") or []
        self._mmproj_files = detail.get("mmproj_files") or []

        if self._mmproj_files:
            mm_best = self._mmproj_files[0]
            self.mmproj_chk.setText(
                i18n.pick(
                    f"👁 Vision adaptörünü birlikte indir ({mm_best['filename']} • {mm_best['size_str']})",
                    f"👁 Download Vision projector together ({mm_best['filename']} • {mm_best['size_str']})"
                )
            )
            self.mmproj_chk.setVisible(True)
        else:
            self.mmproj_chk.setVisible(False)

        self._render_file_rows()

        self._raw_readme = detail.get("readme") or ""
        self._loaded_img_keys = set()
        self.translate_btn.setEnabled(bool(self._raw_readme.strip()))
        self._sync_translate_btn_label()
        html_str, img_tasks = render_hf_readme_html(self._raw_readme, repo_id, set(), is_dark=self._is_dark_theme())
        self.readme_view.setHtml(html_str)

        if img_tasks:
            self.img_stat_lbl.setText(i18n.pick(f"🖼 {len(img_tasks)} görsel yükleniyor...", f"🖼 Loading {len(img_tasks)} images..."))
            self._img_loader = HFReadmeImageLoader(repo_id, img_tasks, max_width=430, parent=self)
            self._img_loader.images_ready.connect(self._on_readme_images_ready, Qt.ConnectionType.QueuedConnection)
            self._img_loader.start()
        else:
            self.img_stat_lbl.setText("")

    @pyqtSlot(str, dict)
    def _on_readme_images_ready(self, repo_id: str, loaded_imgs: dict):
        if not self._current_item or self._current_item["id"] != repo_id:
            return
        doc = self.readme_view.document()
        for res_key, qimg in loaded_imgs.items():
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(res_key), qimg)
            self._loaded_img_keys.add(res_key)
        self._rerender_active_readme(keep_scroll=True)
        self.img_stat_lbl.setText(i18n.pick(f"✓ {len(self._loaded_img_keys)} görsel yüklendi", f"✓ {len(self._loaded_img_keys)} images loaded"))

    def _set_role_filter(self, key: str):
        self._role_filter = key
        for k, b in self._role_filter_btns.items():
            b.blockSignals(True); b.setChecked(k == key); b.blockSignals(False)
        self._render_file_rows()

    def _render_file_rows(self):
        self._clear_file_rows()
        if not self._current_item:
            return
        q = self.file_filter.text().strip().lower()
        cat = self._current_item.get("category", "llm")
        shown = []
        for f in self._all_files:
            if q and (q not in f["display_name"].lower() and q not in (f.get("quant") or "").lower()):
                continue
            if self._role_filter != "all":
                rg = describe_hf_file(f["display_name"], f.get("rpath", ""), cat, f.get("quant", ""), f.get("format", ""))["role_group"]
                if rg != self._role_filter:
                    continue
            shown.append(f)

        if not shown:
            self.files_status_lbl.setText(i18n.pick("Bu filtreye uygun indirilebilir dosya bulunamadı.", "No downloadable files matching this filter."))
            self.files_status_lbl.setVisible(True)
            return

        self.files_status_lbl.setText(i18n.pick(f"{len(shown)} indirilebilir dosya / quant bulundu:", f"{len(shown)} downloadable files / quants found:"))
        self.files_status_lbl.setVisible(True)
        hw_budget = self._get_hw_budget(cat)
        for f_info in shown:
            row = HFFileRow(f_info, cat, self._current_item["id"], hw_budget, parent=self.files_container)
            row.download_clicked.connect(self._on_file_dl_clicked)
            self.files_layout.addWidget(row)

    def _on_file_dl_clicked(self, f_info: dict):
        if not self._current_item:
            return
        mm_obj = None
        if self._mmproj_files and self.mmproj_chk.isVisible() and self.mmproj_chk.isChecked():
            if f_info.get("format") == "GGUF":
                mm_obj = self._mmproj_files[0]
        self.download_requested.emit(self._current_item["id"], self._current_item["category"], f_info, mm_obj)
