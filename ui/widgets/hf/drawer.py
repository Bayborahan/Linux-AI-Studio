import os
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QFrame,
    QPushButton, QLineEdit, QCheckBox, QTextBrowser, QSizePolicy, QSplitter, QComboBox
)
from PyQt6.QtCore import Qt, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QTextDocument
from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector
from core.i18n import i18n
from core.gguf_metadata import format_size_bytes
from core.hf.catalog import resolve_download_target_dir
from core.hf.search import HFRepoDetailWorker
from core.hf.file_roles import describe_hf_file, get_format_guide_md
from core.hf.readme_renderer import render_hf_readme_html, HFReadmeImageLoader
from core.hf.smart_helper import (
    check_disk_space_for_download,
    find_existing_local_companion,
    link_local_companion_to_bundle,
    parse_human_size_to_bytes,
    pick_ideal_quant_file,
)
from core.hf.translator import TRANSLATE_LANGUAGES, HFReadmeTranslatorWorker, get_cached_translation
from core.media_bundle_analyzer import get_recommended_companions_for_repo
from ui.widgets.hf.cards import _fmt_num, HFFileRow
from ui.widgets.music.icons import load_svg_icon


class _HFRecommendedCompanionCard(QFrame):
    """
    HF model çekmecesinde ilgili mimari ailesi için harici/önerilen Encoder, VAE ve LoRA
    varyasyonlarını (Standart + Sansürsüz/Uncensored + farklı quant'lar) doğrudan ana modelin
    paket klasörüne tek tıkla indirmeyi veya diskte başka klasörde varsa 0 MB sembolik bağla
    eklemeyi sağlayan kart.
    """
    download_variation = pyqtSignal(dict)  # variation dict
    linked_locally = pyqtSignal(str)       # target_file_path

    def __init__(
        self, group: dict, target_dir: Path, prefer_uncensored: bool = False,
        search_roots: list = None, parent=None,
    ):
        super().__init__(parent)
        self.setProperty("class", "bundle-file-row")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumWidth(0)
        self.group = group
        self.target_dir = target_dir
        self._search_roots = list(search_roots or [])
        self._prefer_uncensored = prefer_uncensored
        self._all_vars = list(group.get("variations") or [])
        self._mode = "all"
        self._mode_btns = {}
        self._existing_reuse_path = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        icon_tag = "🧠" if group.get("role_group") == "encoder" else ("🎨" if group.get("role_group") == "vae" else "✨")
        t_lbl = QLabel(f"{icon_tag} {group.get('role_label', '')}")
        t_lbl.setProperty("role", "meter-device-name")
        t_lbl.setWordWrap(True)
        t_lbl.setMinimumWidth(0)
        t_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        hdr.addWidget(t_lbl, 1)

        if group.get("optional"):
            opt_b = QLabel(i18n.tr("hf.comp_optional", "İsteğe Bağlı"))
            opt_b.setProperty("class", "badge")
            hdr.addWidget(opt_b)
        else:
            req_b = QLabel(i18n.tr("hf.comp_required", "Önerilen / Gerekli"))
            req_b.setProperty("class", "cap-chip-vision")
            hdr.addWidget(req_b)
        lay.addLayout(hdr)

        desc = QLabel(group.get("desc_en", ""))
        desc.setProperty("role", "model-meta")
        desc.setWordWrap(True)
        desc.setMinimumWidth(0)
        desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(desc)

        if group.get("has_uncensored"):
            mrow = QHBoxLayout()
            mrow.setSpacing(4)
            for mk, ml in (
                ("all", i18n.tr("hf.enc_filter_all", "Tümü")),
                ("standard", i18n.tr("hf.enc_filter_std", "Standart")),
                ("uncensored", i18n.tr("hf.enc_filter_unc", "🔓 Sansürsüz (Uncensored)")),
            ):
                b = QPushButton(ml)
                b.setProperty("class", "quick-filter-pill")
                b.setCheckable(True)
                b.setFixedHeight(26)
                b.clicked.connect(lambda _c, k=mk: self._set_mode(k))
                self._mode_btns[mk] = b
                mrow.addWidget(b)
            mrow.addStretch()
            lay.addLayout(mrow)
            self._mode = "uncensored" if prefer_uncensored else "all"
            for mk, b in self._mode_btns.items():
                b.setChecked(mk == self._mode)

        dl_row = QHBoxLayout()
        dl_row.setSpacing(8)
        self.var_combo = QComboBox()
        self.var_combo.setMinimumWidth(0)
        self.var_combo.setFixedHeight(32)
        self.var_combo.setMinimumContentsLength(14)
        self.var_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.var_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.var_combo.currentIndexChanged.connect(self._sync_btn_state)
        dl_row.addWidget(self.var_combo, 1)

        self.dl_btn = QPushButton(i18n.tr("hf.comp_dl_btn", "Pakete İndir"))
        self.dl_btn.setProperty("class", "primary-btn")
        self.dl_btn.setIcon(load_svg_icon("music_download.svg", "#ffffff", 13))
        self.dl_btn.setFixedHeight(32)
        self.dl_btn.setMinimumWidth(116)
        self.dl_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.dl_btn.clicked.connect(self._on_download)
        dl_row.addWidget(self.dl_btn)
        lay.addLayout(dl_row)

        self.src_lbl = QLabel("")
        self.src_lbl.setProperty("role", "muted")
        self.src_lbl.setWordWrap(True)
        self.src_lbl.setMinimumWidth(0)
        self.src_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(self.src_lbl)

        self._populate_combo()

    def _set_mode(self, mode: str):
        self._mode = mode
        for mk, b in self._mode_btns.items():
            b.blockSignals(True)
            b.setChecked(mk == mode)
            b.blockSignals(False)
        self._populate_combo()

    def _populate_combo(self):
        self.var_combo.blockSignals(True)
        self.var_combo.clear()
        for v in self._all_vars:
            is_u = bool(v.get("uncensored"))
            if self._mode == "standard" and is_u:
                continue
            if self._mode == "uncensored" and not is_u:
                continue
            tag = "🔓 " if is_u else ""
            q = v.get("quant") or v.get("format") or ""
            sz = v.get("size") or "—"
            self.var_combo.addItem(f"{tag}[{q}] {v['label']} ({sz})", v)
        self.var_combo.blockSignals(False)
        self._sync_btn_state()

    def _is_variation_local(self, v: dict) -> bool:
        if not v or not self.target_dir:
            return False
        fname = os.path.basename(v.get("rpath") or "")
        if not fname:
            return False
        for cand in (self.target_dir / fname, self.target_dir / "encoders" / fname, self.target_dir / "vae" / fname, self.target_dir / "loras" / fname):
            if cand.is_file() and cand.stat().st_size > 1024:
                return True
        return False

    def _sync_btn_state(self):
        v = self.var_combo.currentData()
        self._existing_reuse_path = None
        if not isinstance(v, dict):
            self.dl_btn.setEnabled(False)
            self.src_lbl.setText("")
            return
        local_ok = self._is_variation_local(v)
        self.var_combo.setToolTip(self.var_combo.currentText())
        fname = os.path.basename(v.get("rpath") or "")
        if local_ok:
            self.src_lbl.setText(f"📦 {v.get('repo_id', '')}  •  {v.get('rpath', '')}")
            self.dl_btn.setEnabled(False)
            self.dl_btn.setText(i18n.tr("hf.comp_installed", "Pakette ✓"))
            self.dl_btn.setProperty("class", "mini-btn")
        else:
            reuse_p = find_existing_local_companion(fname, self._search_roots, exclude_dir=self.target_dir) if fname else None
            if reuse_p is not None:
                self._existing_reuse_path = reuse_p
                self.src_lbl.setText(
                    i18n.tr("hf.comp_reuse_hint", "🔗 Diskte bulundu: {path} (0 MB sembolik bağ)", path=str(reuse_p.parent.name))
                )
                self.dl_btn.setEnabled(True)
                self.dl_btn.setText(i18n.tr("hf.comp_link_btn", "🔗 Bağla (0 MB)"))
                self.dl_btn.setProperty("class", "primary-btn")
            else:
                self.src_lbl.setText(f"📦 {v.get('repo_id', '')}  •  {v.get('rpath', '')}")
                self.dl_btn.setEnabled(True)
                self.dl_btn.setText(i18n.tr("hf.comp_dl_btn", "Pakete İndir"))
                self.dl_btn.setProperty("class", "primary-btn")
        self.dl_btn.style().unpolish(self.dl_btn)
        self.dl_btn.style().polish(self.dl_btn)

    def _on_download(self):
        v = self.var_combo.currentData()
        if not isinstance(v, dict):
            return
        if self._existing_reuse_path is not None:
            ok, dst, _st = link_local_companion_to_bundle(self._existing_reuse_path, self.target_dir)
            if ok:
                self.dl_btn.setEnabled(False)
                self.dl_btn.setText(i18n.tr("hf.comp_linked_done", "Bağlandı ✓"))
                self.dl_btn.setProperty("class", "mini-btn")
                self.dl_btn.style().unpolish(self.dl_btn)
                self.dl_btn.style().polish(self.dl_btn)
                self.linked_locally.emit(str(dst))
                return
        self.dl_btn.setEnabled(False)
        self.dl_btn.setText(i18n.pick("⏳ Kuyruğa Eklendi", "⏳ Queued"))
        self.download_variation.emit(dict(v))


class HFModelDetailDrawer(QFrame):
    close_requested = pyqtSignal()
    download_requested = pyqtSignal(str, str, dict, object)
    companion_download_requested = pyqtSignal(str, str, dict, str)  # (src_repo_id, category, file_info, target_dir)
    companion_linked_locally = pyqtSignal(str)                      # (linked_path,)
    token_settings_requested = pyqtSignal()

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
        self._recommended_companions = {"family_id": "", "family_name": "", "is_uncensored": False, "groups": []}
        self._access_state = "ok"
        self._is_gated = False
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

        # Kapılı (Gated) Model Erişim & Lisans Onay Şeridi
        self.gated_banner = QFrame()
        self.gated_banner.setProperty("class", "missing-warn-card")
        self.gated_banner.setVisible(False)
        gb_l = QVBoxLayout(self.gated_banner)
        gb_l.setContentsMargins(9, 7, 9, 7)
        gb_l.setSpacing(5)
        self.gated_lbl = QLabel("")
        self.gated_lbl.setWordWrap(True)
        self.gated_lbl.setProperty("role", "model-meta")
        gb_l.addWidget(self.gated_lbl)
        gb_row = QHBoxLayout()
        gb_row.setSpacing(6)
        self.gated_accept_btn = QPushButton(i18n.tr("hf.gated_open_license", "🔓 HF Sayfasında Lisansı Onayla"))
        self.gated_accept_btn.setProperty("class", "primary-btn")
        self.gated_accept_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._web_url)) if self._web_url else None)
        self.gated_token_btn = QPushButton(i18n.tr("hf.gated_set_token", "🔑 HF Hesabı / Token"))
        self.gated_token_btn.setProperty("class", "mini-btn")
        self.gated_token_btn.clicked.connect(self.token_settings_requested.emit)
        self.gated_recheck_btn = QPushButton(i18n.tr("hf.gated_recheck", "↻ Yeniden Kontrol Et"))
        self.gated_recheck_btn.setProperty("class", "mini-btn")
        self.gated_recheck_btn.clicked.connect(lambda: self.load_repo(self._current_item) if self._current_item else None)
        for wb in (self.gated_accept_btn, self.gated_token_btn, self.gated_recheck_btn):
            gb_row.addWidget(wb)
        gb_row.addStretch()
        gb_l.addLayout(gb_row)
        root.addWidget(self.gated_banner)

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

        # Tek Tıkla Akıllı Tam Paket Kurulum Şeridi (Ana İdeal Quant + Encoder + VAE + Disk Denetimi)
        self.bundle_bar = QFrame()
        self.bundle_bar.setProperty("class", "bundle-file-row")
        self.bundle_bar.setVisible(False)
        bb_l = QVBoxLayout(self.bundle_bar)
        bb_l.setContentsMargins(9, 7, 9, 7)
        bb_l.setSpacing(5)
        bb_top = QHBoxLayout()
        bb_top.setSpacing(8)
        self.bundle_lbl = QLabel("")
        self.bundle_lbl.setWordWrap(True)
        self.bundle_lbl.setMinimumWidth(0)
        self.bundle_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.bundle_lbl.setProperty("role", "model-meta")
        bb_top.addWidget(self.bundle_lbl, 1)
        self.bundle_dl_btn = QPushButton(i18n.tr("hf.bundle_one_click", "⚡ Tam Paket Kur"))
        self.bundle_dl_btn.setProperty("class", "primary-btn")
        self.bundle_dl_btn.setFixedHeight(32)
        self.bundle_dl_btn.setMinimumWidth(132)
        self.bundle_dl_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.bundle_dl_btn.clicked.connect(self._on_one_click_bundle)
        bb_top.addWidget(self.bundle_dl_btn)
        bb_l.addLayout(bb_top)
        self.bundle_disk_lbl = QLabel("")
        self.bundle_disk_lbl.setWordWrap(True)
        self.bundle_disk_lbl.setVisible(False)
        bb_l.addWidget(self.bundle_disk_lbl)
        fl.addWidget(self.bundle_bar)
        self._bundle_plan = None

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

        self._refresh_role_filter_badges()
        self.gated_accept_btn.setText(i18n.tr("hf.gated_open_license", "🔓 HF Sayfasında Lisansı Onayla"))
        self.gated_token_btn.setText(i18n.tr("hf.gated_set_token", "🔑 HF Hesabı / Token"))
        self.gated_recheck_btn.setText(i18n.tr("hf.gated_recheck", "↻ Yeniden Kontrol Et"))

        if self._current_item:
            self._update_repo_meta_label()
            self._update_gated_banner()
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
        self._recommended_companions = {"family_id": "", "family_name": "", "is_uncensored": False, "groups": []}
        self._access_state = "ok"
        self._is_gated = bool(item.get("gated"))
        self._raw_readme = ""
        self._translated_readme = ""
        self._showing_translated = False
        self._translated_lang_active = ""
        self._loaded_img_keys = set()
        self.gated_banner.setVisible(False)
        self.bundle_bar.setVisible(False)
        self._bundle_plan = None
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
        self._refresh_role_filter_badges()

        self._worker = HFRepoDetailWorker(item["id"], item["category"], item["subtab"], parent=self)
        self._worker.detail_ready.connect(self._on_detail_ready, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    def _clear_file_rows(self):
        while self.files_layout.count():
            it = self.files_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _update_gated_banner(self):
        if not self._is_gated and self._access_state == "ok":
            self.gated_banner.setVisible(False)
            return
        self.gated_banner.setVisible(True)
        if self._access_state == "needs_token":
            self.gated_lbl.setText(i18n.tr(
                "hf.gated_msg_needs_token",
                "🔒 Bu kapılı (gated) bir modeldir. İndirebilmek için Hugging Face token'ınızı ekleyin ve model sayfasında lisans sözleşmesini onaylayın."
            ))
            self.gated_accept_btn.setVisible(True)
            self.gated_token_btn.setVisible(True)
            self.gated_recheck_btn.setVisible(True)
        elif self._access_state == "invalid_token":
            self.gated_lbl.setText(i18n.tr(
                "hf.gated_msg_invalid_token",
                "⚠ Kayıtlı Hugging Face token'ı geçersiz veya süresi dolmuş (HTTP 401). Lütfen token'ınızı yenileyin."
            ))
            self.gated_accept_btn.setVisible(False)
            self.gated_token_btn.setVisible(True)
            self.gated_recheck_btn.setVisible(True)
        elif self._access_state == "needs_license":
            self.gated_lbl.setText(i18n.tr(
                "hf.gated_msg_needs_license",
                "🔓 Token'ınız kayıtlı ancak bu kapılı modelin lisansını Hugging Face sayfasında onaylamanız (veya fine-grained token'da 'Read access to public gated repos' iznini açmanız) gerekiyor."
            ))
            self.gated_accept_btn.setVisible(True)
            self.gated_token_btn.setVisible(True)
            self.gated_recheck_btn.setVisible(True)
        else:
            self.gated_lbl.setText(i18n.tr(
                "hf.gated_msg_ok",
                "✓ Kapılı (Gated) model erişiminiz doğrulandı — doğrudan indirebilirsiniz."
            ))
            self.gated_accept_btn.setVisible(False)
            self.gated_token_btn.setVisible(False)
            self.gated_recheck_btn.setVisible(False)

    def _refresh_role_filter_badges(self):
        cat = (self._current_item or {}).get("category", "llm")
        base_labels = {
            "all": i18n.pick("Tümü", "All"),
            "main": i18n.pick("Ana Model", "Main Model"),
            "encoder": "Encoder / LLM",
            "vae": "VAE / Codec" if cat == "music" else "VAE",
            "lora": i18n.pick("LoRA / Ek", "LoRA / Add-on"),
        }
        rec_counts = {"encoder": 0, "vae": 0, "lora": 0}
        for g in (self._recommended_companions.get("groups") or []):
            rg = g.get("role_group", "")
            if rg in rec_counts:
                rec_counts[rg] += len(g.get("variations") or [])
        for rk, btn in self._role_filter_btns.items():
            lbl = base_labels.get(rk, rk)
            if rk in rec_counts and rec_counts[rk] > 0:
                lbl = f"{lbl} (+{rec_counts[rk]})"
            btn.setText(lbl)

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
        self._is_gated = bool(detail.get("gated") or self._current_item.get("gated"))
        self._access_state = str(detail.get("access_state") or "ok")
        self._raw_readme = detail.get("readme") or ""
        self._recommended_companions = get_recommended_companions_for_repo(
            repo_id,
            self._current_item.get("category", "llm"),
            self._all_files,
            readme_text=self._raw_readme,
            base_model=str(detail.get("base_model") or ""),
        )
        self._update_gated_banner()
        self._refresh_role_filter_badges()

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
        repo_id = self._current_item["id"]
        shown = []
        for f in self._all_files:
            if q and (q not in f["display_name"].lower() and q not in (f.get("quant") or "").lower()):
                continue
            if self._role_filter != "all":
                rg = describe_hf_file(f["display_name"], f.get("rpath", ""), cat, f.get("quant", ""), f.get("format", ""))["role_group"]
                if rg != self._role_filter:
                    continue
            shown.append(f)

        # Seçili filtreye uyan harici önerilen bileşen gruplarını (Encoder / VAE / LoRA) ayıkla
        rec_info = self._recommended_companions or {}
        rec_groups = []
        for g in (rec_info.get("groups") or []):
            if self._role_filter not in ("all", g.get("role_group", "")):
                continue
            if q:
                matching_vars = [
                    v for v in (g.get("variations") or [])
                    if q in (v.get("label") or "").lower()
                    or q in (v.get("quant") or "").lower()
                    or q in (v.get("repo_id") or "").lower()
                    or (q in ("uncensored", "sansürsüz", "abliterated") and v.get("uncensored"))
                ]
                if not matching_vars and q not in (g.get("role_label") or "").lower():
                    continue
                g = dict(g)
                if matching_vars:
                    g["variations"] = matching_vars
            rec_groups.append(g)

        if not shown and not rec_groups:
            self.files_status_lbl.setText(i18n.pick("Bu filtreye uygun indirilebilir dosya bulunamadı.", "No downloadable files matching this filter."))
            self.files_status_lbl.setVisible(True)
            return

        status_parts = []
        if shown:
            status_parts.append(i18n.pick(f"{len(shown)} depo dosyası", f"{len(shown)} repo file(s)"))
        if rec_groups:
            status_parts.append(i18n.pick(f"{len(rec_groups)} uyumlu ek bileşen grubu", f"{len(rec_groups)} compatible companion group(s)"))
        self.files_status_lbl.setText(" • ".join(status_parts))
        self.files_status_lbl.setVisible(True)

        hw_budget = self._get_hw_budget(cat)
        ideal_name = pick_ideal_quant_file(self._all_files, hw_budget[0], hw_budget[1], category=cat)
        search_roots = self._get_all_model_roots()
        bundle_dir = resolve_download_target_dir(cat, repo_id, create=False)
        self._refresh_one_click_bundle_bar(cat, repo_id, ideal_name, bundle_dir, search_roots)

        for f_info in shown:
            row = HFFileRow(
                f_info, cat, repo_id, hw_budget,
                is_ideal=(bool(ideal_name) and f_info.get("display_name") == ideal_name),
                parent=self.files_container,
            )
            row.download_clicked.connect(self._on_file_dl_clicked)
            self.files_layout.addWidget(row)

        if rec_groups:
            sep_hdr = QFrame()
            sep_hdr.setProperty("class", "settings-group")
            sh_l = QHBoxLayout(sep_hdr)
            sh_l.setContentsMargins(8, 5, 8, 5)
            sh_l.setSpacing(6)
            fam_lbl = rec_info.get("family_name") or cat.upper()
            title_t = i18n.tr("hf.comp_section_title", "🧩 Uyumlu Ek Bileşenler ({family}) — Paket Klasörüne İner", family=fam_lbl)
            tl = QLabel(title_t)
            tl.setProperty("role", "section-title")
            tl.setWordWrap(True)
            sh_l.addWidget(tl, 1)
            if rec_info.get("is_uncensored"):
                ub = QLabel(i18n.tr("hf.comp_uncensored_badge", "🔓 Sansürsüz Encoder Önerildi"))
                ub.setProperty("class", "cap-chip-think")
                sh_l.addWidget(ub)
            self.files_layout.addWidget(sep_hdr)

            for g in rec_groups:
                card = _HFRecommendedCompanionCard(
                    g,
                    target_dir=bundle_dir,
                    prefer_uncensored=bool(rec_info.get("is_uncensored")),
                    search_roots=search_roots,
                    parent=self.files_container,
                )
                card.download_variation.connect(lambda v, bd=str(bundle_dir): self._on_companion_dl_clicked(v, bd))
                card.linked_locally.connect(self.companion_linked_locally.emit)
                self.files_layout.addWidget(card)

    def _get_all_model_roots(self) -> list:
        paths = self.config.get("paths", {}) or {}
        roots = []
        for k in ("photo", "video", "music", "llm", "cortiq"):
            p = paths.get(k, "")
            if p and os.path.isdir(p) and p not in roots:
                roots.append(p)
        return roots

    def _refresh_one_click_bundle_bar(self, cat: str, repo_id: str, ideal_name: str, bundle_dir: Path, search_roots: list):
        rec_info = self._recommended_companions or {}
        req_groups = [g for g in (rec_info.get("groups") or []) if not g.get("optional")]
        if cat not in ("photo", "music", "video") or not req_groups or not self._all_files:
            self.bundle_bar.setVisible(False)
            self._bundle_plan = None
            return

        main_f = next((f for f in self._all_files if f.get("display_name") == ideal_name), None)
        if not main_f:
            self.bundle_bar.setVisible(False)
            self._bundle_plan = None
            return

        # Hangi dosyalar zaten pakette, hangileri diskten 0 MB bağlanabilir, hangileri indirilecek?
        dl_bytes = 0
        link_items = []
        dl_companions = []

        # Ana model zaten diskte mi?
        main_tdir = resolve_download_target_dir(
            cat, repo_id, main_f.get("format", ""), quant_subdir=main_f.get("subdir") or "", create=False
        )
        main_parts = main_f.get("parts") or []
        main_local = main_tdir.is_dir() and bool(main_parts) and all((main_tdir / os.path.basename(p["rpath"])).is_file() for p in main_parts)
        if not main_local:
            dl_bytes += int(main_f.get("size_bytes") or 0)

        for g in req_groups:
            vars_list = g.get("variations") or []
            if not vars_list:
                continue
            chosen = vars_list[0]  # Zaten uncensored tercihine göre sıralı
            fname = os.path.basename(chosen.get("rpath") or "")
            in_bundle = any(
                (bundle_dir / sub / fname).is_file()
                for sub in ("", "encoders", "vae", "loras")
                if fname
            )
            if in_bundle:
                continue
            reuse_p = find_existing_local_companion(fname, search_roots, exclude_dir=bundle_dir) if fname else None
            if reuse_p is not None:
                link_items.append((chosen, reuse_p))
            else:
                dl_companions.append(chosen)
                dl_bytes += int(chosen.get("size_bytes") or parse_human_size_to_bytes(chosen.get("size", "")))

        if main_local and not link_items and not dl_companions:
            self.bundle_bar.setVisible(False)
            self._bundle_plan = None
            return

        self._bundle_plan = {
            "category": cat,
            "repo_id": repo_id,
            "bundle_dir": bundle_dir,
            "main_file": None if main_local else main_f,
            "link_items": link_items,
            "dl_companions": dl_companions,
            "dl_bytes": dl_bytes,
        }

        parts_txt = []
        if not main_local:
            parts_txt.append(f"⭐ {main_f.get('quant') or main_f.get('format')} ({main_f.get('size_str', '—')})")
        if dl_companions:
            parts_txt.append(f"+{len(dl_companions)} {i18n.pick('ek bileşen', 'companion(s)')}")
        if link_items:
            parts_txt.append(f"🔗 {len(link_items)} {i18n.pick('diskten bağla (0 MB)', 'link from disk (0 MB)')}")

        tot_str = format_size_bytes(dl_bytes) if dl_bytes > 0 else "0 MB"
        self.bundle_lbl.setText(
            i18n.tr(
                "hf.bundle_summary",
                "⚡ Akıllı Tam Paket: {items} • Toplam İndirme: ~{total}",
                items=" • ".join(parts_txt),
                total=tot_str,
            )
        )
        self.bundle_dl_btn.setEnabled(True)
        self.bundle_dl_btn.setText(i18n.tr("hf.bundle_one_click", "⚡ Tam Paket Kur"))

        # Hedef disk boş alan denetimi
        dchk = check_disk_space_for_download(bundle_dir, dl_bytes)
        if not dchk.get("ok", True):
            self.bundle_disk_lbl.setStyleSheet("color: #f59e0b; font-weight: 600;")
            self.bundle_disk_lbl.setText(
                i18n.tr(
                    "hf.bundle_disk_low",
                    "⚠ Disk alanı düşük ({mount}): Gerekli ~{need}, Boş {free}",
                    mount=dchk.get("mount_dir", ""),
                    need=tot_str,
                    free=format_size_bytes(dchk.get("free_bytes", 0)),
                )
            )
            self.bundle_disk_lbl.setVisible(True)
        elif dchk.get("free_bytes", 0) > 0:
            self.bundle_disk_lbl.setStyleSheet("")
            self.bundle_disk_lbl.setProperty("role", "muted")
            self.bundle_disk_lbl.setText(
                i18n.tr(
                    "hf.bundle_disk_ok",
                    "💾 Hedef diskte {free} boş alan mevcut.",
                    free=format_size_bytes(dchk.get("free_bytes", 0)),
                )
            )
            self.bundle_disk_lbl.setVisible(True)
        else:
            self.bundle_disk_lbl.setVisible(False)
        self.bundle_bar.setVisible(True)

    def _on_one_click_bundle(self):
        plan = self._bundle_plan
        if not plan:
            return
        self.bundle_dl_btn.setEnabled(False)
        self.bundle_dl_btn.setText(i18n.tr("hf.bundle_queued", "⏳ Kuyruğa Eklendi"))
        bundle_dir = plan["bundle_dir"]

        # 1) Diskte zaten mevcut bileşenleri 0 MB sembolik bağla hemen pakete ekle
        for _var, src_p in (plan.get("link_items") or []):
            ok, dst, _st = link_local_companion_to_bundle(src_p, bundle_dir)
            if ok:
                self.companion_linked_locally.emit(str(dst))

        # 2) İdeal ana modeli indir
        if plan.get("main_file"):
            self._on_file_dl_clicked(plan["main_file"])

        # 3) Eksik zorunlu bileşenleri aynı paket klasörüne indir
        for v in (plan.get("dl_companions") or []):
            self._on_companion_dl_clicked(v, str(bundle_dir))

    def _on_companion_dl_clicked(self, variation: dict, bundle_target_dir: str):
        if not self._current_item or not isinstance(variation, dict):
            return
        src_repo = variation.get("repo_id") or ""
        rpath = variation.get("rpath") or ""
        if not src_repo or not rpath:
            return
        fname = os.path.basename(rpath)
        file_info = {
            "display_name": fname,
            "rpath": rpath,
            "subdir": "",
            "format": variation.get("format") or ("GGUF" if fname.lower().endswith(".gguf") else "SafeTensors"),
            "quant": variation.get("quant") or "",
            "size_bytes": int(variation.get("size_bytes") or 0),
            "parts": [{"rpath": rpath, "size": int(variation.get("size_bytes") or 0)}],
            "parts_count": 1,
        }
        self.companion_download_requested.emit(
            src_repo,
            self._current_item.get("category", "photo"),
            file_info,
            bundle_target_dir,
        )

    def _on_file_dl_clicked(self, f_info: dict):
        if not self._current_item:
            return
        mm_obj = None
        if self._mmproj_files and self.mmproj_chk.isVisible() and self.mmproj_chk.isChecked():
            if f_info.get("format") == "GGUF":
                mm_obj = self._mmproj_files[0]
        self.download_requested.emit(self._current_item["id"], self._current_item["category"], f_info, mm_obj)
