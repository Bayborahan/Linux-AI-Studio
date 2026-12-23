import threading
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
    QPushButton, QFileDialog, QTabWidget, QFrame,
    QCheckBox, QTextEdit, QScrollArea, QGridLayout, QSlider, QLineEdit
)
from PyQt6.QtCore import Qt, pyqtSlot, pyqtSignal
from core.config_manager import ConfigManager, DEFAULT_FONT_SIZES, sync_autostart_entry, is_autostart_enabled
from core.i18n import i18n
from core.ui_translator import translate_log_text
from ui.widgets.music.icons import load_svg_icon
from core.hardware_detector import HardwareDetector
from core.engine_updater import EngineUpdater
from core.engine_installer import ENGINES_CATALOG, clear_github_cache, reset_dependency_prompt_state
from ui.widgets.engine_setup_dialog import EngineSetupDialog, ensure_gui_privilege_prompter
from core.app_updater import get_current_version, detect_install_mode
from ui.widgets.app_update_dialog import UpdateCheckThread, AppUpdateDialog

class EngineCard(QFrame):
    def __init__(self, eng_id: str, meta: dict, on_update_callback):
        super().__init__()
        self.eng_id = eng_id
        self.meta = meta
        self.on_update_callback = on_update_callback
        self.last_info = None
        self.setProperty("class", "engine-card")

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        header = QHBoxLayout()
        name_lbl = QLabel(meta["name"])
        name_lbl.setProperty("role", "card-title")
        header.addWidget(name_lbl)
        header.addStretch()

        self.badge_lbl = QLabel("...")
        self.badge_lbl.setProperty("class", "badge")
        header.addWidget(self.badge_lbl)
        layout.addLayout(header)

        desc_lbl = QLabel(meta["desc"])
        desc_lbl.setProperty("role", "muted")
        desc_lbl.setWordWrap(True)
        layout.addWidget(desc_lbl)

        info_row = QHBoxLayout()
        self.local_ver_lbl = QLabel("...")
        self.local_ver_lbl.setProperty("role", "muted")
        self.remote_ver_lbl = QLabel("...")
        self.remote_ver_lbl.setProperty("role", "muted")

        info_row.addWidget(self.local_ver_lbl)
        info_row.addSpacing(16)
        info_row.addWidget(self.remote_ver_lbl)
        info_row.addStretch()

        self.action_btn = QPushButton("...")
        self.action_btn.setProperty("class", "primary-btn")
        self.action_btn.setEnabled(False)
        self.action_btn.clicked.connect(lambda: self.on_update_callback(self.eng_id))
        info_row.addWidget(self.action_btn)
        layout.addLayout(info_row)

    def set_versions(self, info: dict):
        self.last_info = info
        installed = info["installed"]
        local_v = info["local_ver"] if installed else i18n.tr("settings.not_installed", "Yüklü Değil")
        remote_v = info["remote_ver"]
        has_update = info["has_update"]

        self.local_ver_lbl.setText(f"Local: {local_v}")
        self.remote_ver_lbl.setText(f"GitHub: {remote_v}")

        if not installed:
            self.badge_lbl.setText(i18n.tr("settings.not_installed", "Yüklü Değil"))
            self.action_btn.setText(i18n.tr("settings.btn_install", "Kur"))
            self.action_btn.setEnabled(True)
        elif has_update:
            self.badge_lbl.setText(i18n.tr("settings.btn_update", "Güncelle"))
            self.action_btn.setText(i18n.tr("settings.btn_update", "Güncelle"))
            self.action_btn.setEnabled(True)
        else:
            self.badge_lbl.setText(i18n.tr("settings.btn_uptodate", "Güncel ✓"))
            self.action_btn.setText(i18n.tr("settings.btn_uptodate", "Güncel ✓"))
            self.action_btn.setEnabled(False)


class SettingsView(QWidget):
    paths_changed = pyqtSignal()
    hardware_changed = pyqtSignal()
    FONT_REGIONS = ("ui", "sidebar", "chat", "models", "terminal")

    def __init__(self, on_appearance_changed, parent=None):
        super().__init__(parent)
        self.config = ConfigManager()
        self.on_appearance_changed = on_appearance_changed
        self.engine_updater = EngineUpdater()
        self.engine_updater.version_checked.connect(self._on_versions_checked)
        self.engine_updater.update_progress.connect(self._on_update_progress)
        self.engine_updater.update_finished.connect(self._on_update_finished)
        self.engine_cards = {}
        self.browse_btns = []
        self.font_sliders = {}
        self.font_labels = {}
        self.font_val_labels = {}

        self._init_ui()
        i18n.language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()
        threading.Thread(target=self.engine_updater.fetch_all_versions, daemon=True).start()

    def _init_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)

        self.header_title = QLabel()
        self.header_title.setProperty("role", "page-title")
        root_layout.addWidget(self.header_title)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._create_system_tab(), "")
        self.tabs.addTab(self._create_hardware_allocation_tab(), "")
        self.tabs.addTab(self._create_engine_management_tab(), "")
        self.tabs.addTab(self._create_paths_tab(), "")
        root_layout.addWidget(self.tabs)

        bottom_layout = QHBoxLayout()
        bottom_layout.addStretch()
        self.save_btn = QPushButton()
        self.save_btn.setProperty("class", "primary-btn")
        self.save_btn.clicked.connect(self._save_all_settings)
        bottom_layout.addWidget(self.save_btn)
        root_layout.addLayout(bottom_layout)

    def _create_system_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        layout = QVBoxLayout(w)

        # Genel Dil & Tema & Tepsi Grubu
        group = QFrame()
        group.setProperty("class", "settings-group")
        g = QVBoxLayout(group)
        g.setSpacing(10)

        h1 = QHBoxLayout()
        self.lbl_lang = QLabel()
        self.lang_combo = QComboBox()
        self.lang_combo.addItem("", "auto")
        self.lang_combo.addItem("Türkçe", "tr")
        self.lang_combo.addItem("English", "en")
        idx_l = self.lang_combo.findData(self.config.get("language", "auto"))
        if idx_l >= 0:
            self.lang_combo.setCurrentIndex(idx_l)
        self.lang_combo.currentIndexChanged.connect(self._on_lang_preview)
        h1.addWidget(self.lbl_lang)
        h1.addWidget(self.lang_combo)
        h1.addStretch()
        g.addLayout(h1)

        h2 = QHBoxLayout()
        self.lbl_theme = QLabel()
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("", "auto")
        self.theme_combo.addItem("", "dark")
        self.theme_combo.addItem("", "light")
        idx_t = self.theme_combo.findData(self.config.get("theme", "auto"))
        if idx_t >= 0:
            self.theme_combo.setCurrentIndex(idx_t)
        self.theme_combo.currentIndexChanged.connect(self._on_appearance_live)
        h2.addWidget(self.lbl_theme)
        h2.addWidget(self.theme_combo)
        h2.addStretch()
        g.addLayout(h2)

        self.tray_chk = QCheckBox()
        self.tray_chk.setChecked(self.config.get("minimize_to_tray", True))
        g.addWidget(self.tray_chk)

        self.start_in_tray_chk = QCheckBox()
        self.start_in_tray_chk.setChecked(bool(self.config.get("start_in_tray", False)))
        self.start_in_tray_chk.stateChanged.connect(self._on_autostart_toggled)
        g.addWidget(self.start_in_tray_chk)

        self.autostart_chk = QCheckBox()
        self.autostart_chk.setChecked(is_autostart_enabled())
        self.autostart_chk.stateChanged.connect(self._on_autostart_toggled)
        g.addWidget(self.autostart_chk)

        self.auto_update_chk = QCheckBox()
        self.auto_update_chk.setChecked(bool(self.config.get("auto_check_updates", True)))
        self.auto_update_chk.stateChanged.connect(lambda: self.config.set("auto_check_updates", self.auto_update_chk.isChecked()))
        g.addWidget(self.auto_update_chk)

        upd_row = QHBoxLayout()
        upd_row.setSpacing(8)
        self._latest_app_release = None
        self._app_upd_thread = None
        self.app_version_lbl = QLabel()
        self.app_version_lbl.setProperty("role", "muted")
        self.app_version_lbl.setWordWrap(True)
        upd_row.addWidget(self.app_version_lbl, 1)
        self.app_update_check_btn = QPushButton()
        self.app_update_check_btn.clicked.connect(self._check_app_update_manual)
        upd_row.addWidget(self.app_update_check_btn)
        self.app_update_install_btn = QPushButton()
        self.app_update_install_btn.setProperty("class", "primary-btn")
        self.app_update_install_btn.setIcon(load_svg_icon("music_download.svg", "#ffffff", 14))
        self.app_update_install_btn.setVisible(False)
        self.app_update_install_btn.clicked.connect(self._open_app_update_dialog)
        upd_row.addWidget(self.app_update_install_btn)
        g.addLayout(upd_row)
        layout.addWidget(group)

        # Bölgesel Yazı Boyutları Grubu
        font_group = QFrame()
        font_group.setProperty("class", "settings-group")
        fg = QVBoxLayout(font_group)

        f_head = QHBoxLayout()
        self.lbl_fonts_section = QLabel()
        self.lbl_fonts_section.setProperty("role", "section-title")
        f_head.addWidget(self.lbl_fonts_section)
        f_head.addStretch()

        self.reset_fonts_btn = QPushButton()
        self.reset_fonts_btn.setIcon(load_svg_icon("photo_reset.svg", "#cbd5e1", 13))
        self.reset_fonts_btn.clicked.connect(self._reset_font_sizes)
        f_head.addWidget(self.reset_fonts_btn)
        fg.addLayout(f_head)

        f_grid = QGridLayout()
        f_grid.setHorizontalSpacing(14)
        f_grid.setVerticalSpacing(8)
        saved_fonts = self.config.get_font_sizes()

        for row, region in enumerate(self.FONT_REGIONS):
            lbl = QLabel()
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(10, 24)
            val = saved_fonts.get(region, DEFAULT_FONT_SIZES[region])
            slider.setValue(val)
            slider.setMinimumWidth(220)

            val_lbl = QLabel(f"{val} px")
            val_lbl.setProperty("role", "section-title")
            val_lbl.setMinimumWidth(48)

            slider.valueChanged.connect(lambda v, r=region: self._on_region_font_changed(r, v))

            f_grid.addWidget(lbl, row, 0)
            f_grid.addWidget(slider, row, 1)
            f_grid.addWidget(val_lbl, row, 2)

            self.font_labels[region] = lbl
            self.font_sliders[region] = slider
            self.font_val_labels[region] = val_lbl

        fg.addLayout(f_grid)

        ff_row = QHBoxLayout()
        self.lbl_chat_font_family = QLabel()
        self.chat_font_family_combo = QComboBox()
        self.chat_font_family_combo.addItem("", "")
        for fam in ("Inter", "Noto Sans", "Ubuntu", "DejaVu Sans", "Liberation Sans", "JetBrains Mono"):
            self.chat_font_family_combo.addItem(fam, fam)
        saved_ff = str(self.config.get("chat_font_family", "") or "")
        ff_idx = self.chat_font_family_combo.findData(saved_ff)
        self.chat_font_family_combo.setCurrentIndex(ff_idx if ff_idx >= 0 else 0)
        self.chat_font_family_combo.currentIndexChanged.connect(self._on_chat_font_family_changed)
        ff_row.addWidget(self.lbl_chat_font_family)
        ff_row.addWidget(self.chat_font_family_combo)
        ff_row.addStretch()
        fg.addLayout(ff_row)

        layout.addWidget(font_group)

        # Canlı İnternet & Özel SearXNG Sunucusu
        web_group = QFrame()
        web_group.setProperty("class", "settings-group")
        web_l = QVBoxLayout(web_group)
        web_l.setSpacing(6)
        self.lbl_web_search_title = QLabel()
        self.lbl_web_search_title.setProperty("role", "section-title")
        web_l.addWidget(self.lbl_web_search_title)

        sx_row = QHBoxLayout()
        self.lbl_searxng = QLabel()
        self.searxng_url_edit = QLineEdit()
        self.searxng_url_edit.setText(str(self.config.get("searxng_url", "") or ""))
        self.searxng_url_edit.setPlaceholderText("http://127.0.0.1:8888  veya  https://searx.example.org")
        sx_row.addWidget(self.lbl_searxng)
        sx_row.addWidget(self.searxng_url_edit, 1)
        web_l.addLayout(sx_row)

        self.lbl_searxng_hint = QLabel()
        self.lbl_searxng_hint.setWordWrap(True)
        self.lbl_searxng_hint.setProperty("role", "model-meta")
        web_l.addWidget(self.lbl_searxng_hint)
        layout.addWidget(web_group)

        # Donanım Özeti
        hw = HardwareDetector.get_system_summary()
        hw_group = QFrame()
        hw_group.setProperty("class", "settings-group")
        hw_l = QVBoxLayout(hw_group)
        self.lbl_hw_title = QLabel()
        self.lbl_hw_title.setProperty("role", "section-title")
        hw_l.addWidget(self.lbl_hw_title)
        hw_l.addWidget(QLabel(f"• CPU: {hw['cpu']}"))
        hw_l.addWidget(QLabel(f"• RAM: {hw['ram_total_gb']} GB (Free: {hw['ram_available_gb']} GB)"))
        for i, gpu in enumerate(hw["gpus"]):
            hw_l.addWidget(QLabel(f"• GPU [{i}]: {gpu}"))
        hw_l.addWidget(QLabel(f"• Backends: {', '.join(hw['backends_available'])}"))

        layout.addWidget(hw_group)
        layout.addStretch()
        scroll.setWidget(w)
        return scroll

    def _current_font_sizes(self) -> dict:
        return {r: self.font_sliders[r].value() for r in self.FONT_REGIONS}

    def _on_lang_preview(self):
        lang = self.lang_combo.currentData()
        if lang:
            self.config.set("language", lang)
            i18n.set_language(lang)

    def _check_app_update_manual(self):
        if self._app_upd_thread and self._app_upd_thread.isRunning():
            return
        self.app_update_check_btn.setEnabled(False)
        self.app_version_lbl.setText(i18n.pick("GitHub Releases kontrol ediliyor...", "Checking GitHub Releases..."))
        self._app_upd_thread = UpdateCheckThread(self)
        self._app_upd_thread.checked.connect(self._on_app_update_checked_manual, Qt.ConnectionType.QueuedConnection)
        self._app_upd_thread.start()

    def _on_app_update_checked_manual(self, info: dict):
        self.app_update_check_btn.setEnabled(True)
        self.apply_app_update_info(info)
        if info.get("ok") and info.get("update_available"):
            self._open_app_update_dialog()

    def apply_app_update_info(self, info: dict):
        self._latest_app_release = info
        cur = info.get("current_version") or get_current_version()
        if not info.get("ok"):
            err = info.get("error", "")
            msg = i18n.pick(f"Sürüm v{cur} — Kontrol başarısız: {err}", f"Version v{cur} — Check failed: {err}")
            self.app_version_lbl.setText(msg)
            self.app_version_lbl.setToolTip(msg)
            self.app_update_install_btn.setVisible(False)
            return
        if info.get("update_available"):
            nv = info.get("latest_version", "")
            self.app_version_lbl.setText(i18n.pick(f"Sürüm v{cur} → Yeni sürüm hazır: v{nv}", f"Version v{cur} → New version available: v{nv}"))
            self.app_version_lbl.setToolTip("")
            self.app_update_install_btn.setText(i18n.pick(f"v{nv} Güncelle", f"Update to v{nv}"))
            self.app_update_install_btn.setVisible(True)
        else:
            self.app_version_lbl.setText(i18n.pick(f"Sürüm v{cur} — Uygulama güncel ✓", f"Version v{cur} — Up to date ✓"))
            self.app_update_install_btn.setVisible(False)

    def _open_app_update_dialog(self):
        if not self._latest_app_release:
            return
        dlg = AppUpdateDialog(self._latest_app_release, startup_prompt=False, parent=self)
        dlg.exec()

    def _on_autostart_toggled(self):
        if not hasattr(self, "autostart_chk") or not hasattr(self, "start_in_tray_chk"):
            return
        enabled = self.autostart_chk.isChecked()
        start_tray = self.start_in_tray_chk.isChecked()
        self.config.set("autostart", enabled)
        self.config.set("start_in_tray", start_tray)
        ok, detail = sync_autostart_entry(enabled, minimized=start_tray)
        if not ok:
            self.autostart_chk.setToolTip(f"Autostart hatası: {detail}")
        elif enabled:
            self.autostart_chk.setToolTip(detail)

    def _on_appearance_live(self):
        theme = self.theme_combo.currentData()
        if theme:
            self.config.set("theme", theme)
            self.on_appearance_changed(theme, self._current_font_sizes())

    def _on_region_font_changed(self, region: str, value: int):
        self.font_val_labels[region].setText(f"{value} px")
        fs = self._current_font_sizes()
        self.config.set("font_sizes", fs)
        self.on_appearance_changed(self.theme_combo.currentData(), fs)

    def _on_chat_font_family_changed(self):
        ff = str(self.chat_font_family_combo.currentData() or "")
        self.config.set("chat_font_family", ff)
        self.on_appearance_changed(self.theme_combo.currentData(), self._current_font_sizes())

    def sync_chat_font_slider(self, size_px: int):
        """Sohbette Ctrl+/Ctrl-/Ctrl+0 ile değiştirilen yazı boyutunu Ayarlar kaydırıcısına yansıtır."""
        sl = self.font_sliders.get("chat")
        vl = self.font_val_labels.get("chat")
        if sl is not None and vl is not None:
            clamped = max(sl.minimum(), min(sl.maximum(), int(size_px)))
            sl.blockSignals(True)
            sl.setValue(clamped)
            vl.setText(f"{int(size_px)} px")
            sl.blockSignals(False)

    def _reset_font_sizes(self):
        for region, default_val in DEFAULT_FONT_SIZES.items():
            self.font_sliders[region].blockSignals(True)
            self.font_sliders[region].setValue(default_val)
            self.font_val_labels[region].setText(f"{default_val} px")
            self.font_sliders[region].blockSignals(False)
        self.chat_font_family_combo.blockSignals(True)
        self.chat_font_family_combo.setCurrentIndex(0)
        self.chat_font_family_combo.blockSignals(False)
        fs = self._current_font_sizes()
        self.config.set("font_sizes", fs)
        self.config.set("chat_font_family", "")
        self.on_appearance_changed(self.theme_combo.currentData(), fs)

    def _create_hardware_allocation_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)

        self.lbl_hw_info = QLabel()
        self.lbl_hw_info.setProperty("role", "muted")
        self.lbl_hw_info.setWordWrap(True)
        layout.addWidget(self.lbl_hw_info)

        hw_info = HardwareDetector.get_system_summary()
        gpu_list = hw_info.get("gpus", [])
        saved_alloc = self.config.get("hardware_allocation", {})
        self.alloc_combos = {}

        categories = [
            {"id": "llm", "title": "LLM (llama.cpp / Cortiq)", "engines": ["Vulkan", "CUDA", "CPU", "Cortiq CMF"], "p_label": "Model Weights GPU:", "s_label": "Context / KV Cache GPU:"},
            {"id": "photo", "title": "Photo (sd.cpp / Flux / Qwen / Z-Image)", "engines": ["Vulkan", "CUDA", "CPU", "Cortiq CMF"], "p_label": "Diffusion UNet/DiT GPU:", "s_label": "Text Encoder (T5/CLIP) GPU:"},
            {"id": "video", "title": "Video (sd.cpp / Wan / LTX / Cortiq)", "engines": ["Vulkan", "CUDA", "CPU", "Cortiq CMF"], "p_label": "Video DiT GPU:", "s_label": "Text & VAE GPU:"},
            {"id": "music", "title": "Music & TTS (ACE-Step / YuE2 / LeVo2 / HeartMuLa / MiniMax 3)", "engines": ["Vulkan", "CUDA", "CPU"], "p_label": "Synthesizer GPU:", "s_label": "Codec / Lyrics GPU:"}
        ]

        for cat in categories:
            cid = cat["id"]
            cat_saved = saved_alloc.get(cid, {})
            box = QFrame()
            box.setProperty("class", "settings-group")
            bl = QVBoxLayout(box)
            t = QLabel(cat["title"])
            t.setProperty("role", "section-title")
            bl.addWidget(t)

            grid = QGridLayout()
            grid.addWidget(QLabel("Backend:"), 0, 0)
            eng_combo = QComboBox()
            eng_combo.addItems(cat["engines"])
            if "engine" in cat_saved:
                idx = eng_combo.findText(cat_saved["engine"])
                if idx >= 0:
                    eng_combo.setCurrentIndex(idx)
            grid.addWidget(eng_combo, 0, 1)

            grid.addWidget(QLabel(cat["p_label"]), 1, 0)
            p_gpu = QComboBox()
            p_gpu.addItem("Otomatik (Birincil GPU)", "auto")
            if len(gpu_list) >= 2:
                p_gpu.addItem("Tüm GPU'lar Birleşik (Multi-GPU Split)", "multi_gpu")
            for i, g in enumerate(gpu_list):
                p_gpu.addItem(f"GPU {i}: {g}", f"gpu_{i}")
            p_gpu.addItem("Yalnızca CPU", "cpu")
            if "primary_gpu" in cat_saved:
                idx = p_gpu.findData(cat_saved["primary_gpu"])
                if idx >= 0:
                    p_gpu.setCurrentIndex(idx)
            grid.addWidget(p_gpu, 1, 1)

            grid.addWidget(QLabel(cat["s_label"]), 2, 0)
            s_gpu = QComboBox()
            s_gpu.addItem("Same as Primary", "none")
            for i, g in enumerate(gpu_list):
                s_gpu.addItem(f"GPU {i}: {g}", f"gpu_{i}")
            s_gpu.addItem("System RAM / CPU", "cpu")
            if "secondary_gpu" in cat_saved:
                idx = s_gpu.findData(cat_saved["secondary_gpu"])
                if idx >= 0:
                    s_gpu.setCurrentIndex(idx)
            grid.addWidget(s_gpu, 2, 1)

            bl.addLayout(grid)
            layout.addWidget(box)
            eng_combo.currentIndexChanged.connect(self._on_hardware_alloc_live)
            p_gpu.currentIndexChanged.connect(self._on_hardware_alloc_live)
            s_gpu.currentIndexChanged.connect(self._on_hardware_alloc_live)
            self.alloc_combos[cid] = {"engine": eng_combo, "primary_gpu": p_gpu, "secondary_gpu": s_gpu}

        layout.addStretch()
        scroll.setWidget(container)
        return scroll

    def reload_hardware_allocation(self, only_category: str = None):
        """Başka bir stüdyoda (örn. Müzik Studio) donanım değiştiğinde Ayarlar -> Donanım Dağıtımı'nı canlı günceller."""
        if not hasattr(self, "alloc_combos") or not self.alloc_combos:
            return
        saved_alloc = self.config.get("hardware_allocation", {}) or {}
        targets = [only_category] if (only_category and only_category in self.alloc_combos) else list(self.alloc_combos.keys())
        for cid in targets:
            cat_saved = saved_alloc.get(cid, {}) or {}
            widgets = self.alloc_combos[cid]
            for w in widgets.values():
                w.blockSignals(True)
            if "engine" in cat_saved:
                eng_v = str(cat_saved["engine"] or "").strip().lower()
                idx = widgets["engine"].findText(str(cat_saved["engine"]))
                if idx < 0:
                    for j in range(widgets["engine"].count()):
                        if widgets["engine"].itemText(j).lower().startswith(eng_v):
                            idx = j; break
                if idx >= 0:
                    widgets["engine"].setCurrentIndex(idx)
            if "primary_gpu" in cat_saved:
                idx = widgets["primary_gpu"].findData(cat_saved["primary_gpu"])
                if idx >= 0:
                    widgets["primary_gpu"].setCurrentIndex(idx)
            if "secondary_gpu" in cat_saved:
                sg = "none" if cat_saved["secondary_gpu"] == "auto" else cat_saved["secondary_gpu"]
                idx = widgets["secondary_gpu"].findData(sg)
                if idx >= 0:
                    widgets["secondary_gpu"].setCurrentIndex(idx)
            for w in widgets.values():
                w.blockSignals(False)

    def _on_hardware_alloc_live(self):
        if not hasattr(self, "alloc_combos") or not self.alloc_combos:
            return
        alloc_data = {}
        for cid, widgets in self.alloc_combos.items():
            alloc_data[cid] = {
                "engine": widgets["engine"].currentText(),
                "primary_gpu": widgets["primary_gpu"].currentData(),
                "secondary_gpu": widgets["secondary_gpu"].currentData()
            }
        self.config.set("hardware_allocation", alloc_data)
        self.hardware_changed.emit()

    def open_hardware_tab(self):
        self.tabs.setCurrentIndex(1)

    def _create_engine_management_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)

        top_bar = QHBoxLayout()
        self.lbl_engines_title = QLabel()
        self.lbl_engines_title.setProperty("role", "section-title")
        top_bar.addWidget(self.lbl_engines_title)
        top_bar.addStretch()

        self.wizard_btn = QPushButton(i18n.pick("Kurulum Sihirbazı", "Setup Wizard"))
        self.wizard_btn.clicked.connect(self._open_engine_wizard)
        top_bar.addWidget(self.wizard_btn)

        self.install_core_btn = QPushButton()
        self.install_core_btn.setProperty("class", "primary-btn")
        self.install_core_btn.clicked.connect(self._install_core_all)
        top_bar.addWidget(self.install_core_btn)

        self.install_video_btn = QPushButton()
        self.install_video_btn.setProperty("class", "primary-btn")
        self.install_video_btn.clicked.connect(self._install_video_all)
        top_bar.addWidget(self.install_video_btn)

        self.install_music_btn = QPushButton()
        self.install_music_btn.setProperty("class", "primary-btn")
        self.install_music_btn.clicked.connect(self._install_music_all)
        top_bar.addWidget(self.install_music_btn)

        self.check_all_btn = QPushButton()
        self.check_all_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 13))
        self.check_all_btn.clicked.connect(self._check_versions)
        top_bar.addWidget(self.check_all_btn)
        layout.addLayout(top_bar)

        # İsteğe bağlı GitHub API Token (60/saat -> 5000/saat hız sınırı koruması)
        gh_box = QFrame()
        gh_box.setProperty("class", "settings-group")
        gh_l = QVBoxLayout(gh_box)
        gh_l.setContentsMargins(10, 8, 10, 8)
        gh_l.setSpacing(6)
        gh_row = QHBoxLayout()
        gh_row.setSpacing(8)
        self.lbl_gh_token = QLabel()
        self.lbl_gh_token.setProperty("role", "section-title")
        self.gh_token_edit = QLineEdit()
        self.gh_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.gh_token_edit.setText(str(self.config.get("github_token", "") or ""))
        self.gh_token_eye_btn = QPushButton()
        self.gh_token_eye_btn.setProperty("class", "mini-btn")
        self.gh_token_eye_btn.setIcon(load_svg_icon("photo_eye.svg", "#cbd5e1", 14))
        self.gh_token_eye_btn.setCheckable(True)
        self.gh_token_eye_btn.setFixedWidth(34)
        self.gh_token_eye_btn.toggled.connect(
            lambda checked: self.gh_token_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        self.gh_token_save_btn = QPushButton()
        self.gh_token_save_btn.setProperty("class", "mini-btn")
        self.gh_token_save_btn.clicked.connect(self._save_github_token)
        gh_row.addWidget(self.lbl_gh_token)
        gh_row.addWidget(self.gh_token_edit, 1)
        gh_row.addWidget(self.gh_token_eye_btn)
        gh_row.addWidget(self.gh_token_save_btn)
        gh_l.addLayout(gh_row)
        self.lbl_gh_token_hint = QLabel()
        self.lbl_gh_token_hint.setProperty("role", "model-meta")
        self.lbl_gh_token_hint.setWordWrap(True)
        gh_l.addWidget(self.lbl_gh_token_hint)
        layout.addWidget(gh_box)

        for eng_id, meta in ENGINES_CATALOG.items():
            card = EngineCard(eng_id, meta, self._update_engine_requested)
            layout.addWidget(card)
            self.engine_cards[eng_id] = card

        self.lbl_log_title = QLabel()
        self.lbl_log_title.setProperty("role", "card-title")
        layout.addWidget(self.lbl_log_title)

        self.engine_log = QTextEdit()
        self.engine_log.setObjectName("TerminalBox")
        self.engine_log.setReadOnly(True)
        self.engine_log.setFixedHeight(170)
        layout.addWidget(self.engine_log)

        layout.addStretch()
        scroll.setWidget(container)
        return scroll

    def _open_engine_wizard(self):
        dlg = EngineSetupDialog(first_run=False, parent=self)
        dlg.engines_installed.connect(lambda _ids: self._check_versions())
        dlg.exec()

    def _check_versions(self):
        self.check_all_btn.setEnabled(False)
        self.engine_log.append(i18n.tr("logs.installer.ui_checking_api"))
        threading.Thread(target=self.engine_updater.fetch_all_versions, daemon=True).start()

    def _save_github_token(self):
        tok = self.gh_token_edit.text().strip()
        self.config.set("github_token", tok)
        clear_github_cache()
        self.engine_log.append(
            i18n.pick(
                "[✓] GitHub API Token kaydedildi ve sürüm önbelleği yenilendi." if tok else "[✓] GitHub API Token temizlendi.",
                "[✓] GitHub API Token saved and version cache cleared." if tok else "[✓] GitHub API Token cleared.",
            )
        )

    def _install_core_all(self):
        reset_dependency_prompt_state()
        ensure_gui_privilege_prompter(self)
        self.install_core_btn.setEnabled(False)
        self.engine_log.append(i18n.tr("logs.installer.ui_installing_core"))
        threading.Thread(target=self.engine_updater.install_core_engines, daemon=True).start()

    def _install_video_all(self):
        reset_dependency_prompt_state()
        ensure_gui_privilege_prompter(self)
        self.install_video_btn.setEnabled(False)
        self.engine_log.append(i18n.tr("logs.installer.ui_installing_video"))
        threading.Thread(target=self.engine_updater.install_video_engines, daemon=True).start()

    def _install_music_all(self):
        reset_dependency_prompt_state()
        ensure_gui_privilege_prompter(self)
        self.install_music_btn.setEnabled(False)
        self.engine_log.append(i18n.tr("logs.installer.ui_installing_music"))
        threading.Thread(target=self.engine_updater.install_music_engines, daemon=True).start()

    def _update_engine_requested(self, eng_id: str):
        reset_dependency_prompt_state()
        ensure_gui_privilege_prompter(self)
        if eng_id in self.engine_cards:
            self.engine_cards[eng_id].action_btn.setEnabled(False)
        self.engine_log.append(i18n.tr("logs.installer.ui_started", eng_id=eng_id))
        threading.Thread(target=self.engine_updater.update_single_engine, args=(eng_id,), daemon=True).start()

    @pyqtSlot(dict)
    def _on_versions_checked(self, data: dict):
        self.check_all_btn.setEnabled(True)
        self.install_core_btn.setEnabled(True)
        self.install_video_btn.setEnabled(True)
        self.install_music_btn.setEnabled(True)
        for eng_id, vinfo in data.items():
            if eng_id in self.engine_cards:
                self.engine_cards[eng_id].set_versions(vinfo)
        self.engine_log.append(i18n.tr("logs.installer.ui_check_done"))

    @pyqtSlot(str, str)
    def _on_update_progress(self, eng_id: str, msg: str):
        self.engine_log.append(translate_log_text(f"[{eng_id}] {msg}"))

    @pyqtSlot(str, bool, str)
    def _on_update_finished(self, eng_id: str, success: bool, msg: str):
        self.engine_log.append(translate_log_text(f"{'[✓]' if success else '[!]'} {msg}"))
        threading.Thread(target=self.engine_updater.fetch_all_versions, daemon=True).start()

    def _create_paths_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        self.lbl_paths_info = QLabel()
        self.lbl_paths_info.setProperty("role", "muted")
        layout.addWidget(self.lbl_paths_info)

        self.path_inputs = {}
        paths = self.config.get("paths", {})
        categories = [
            ("llm", "LLM:"),
            ("photo", "Photo:"),
            ("video", "Video:"),
            ("music", "Music / TTS:"),
            ("cortiq", "Cortiq (.cmf):")
        ]

        for key, label in categories:
            group = QFrame()
            group.setProperty("class", "settings-group")
            gl = QHBoxLayout(group)
            gl.addWidget(QLabel(label))
            lbl_val = QLabel(paths.get(key, ""))
            lbl_val.setProperty("role", "mono-path")
            gl.addWidget(lbl_val, 1)
            btn = QPushButton()
            btn.clicked.connect(lambda ch, k=key, lb=lbl_val: self._browse_dir(k, lb))
            gl.addWidget(btn)
            self.browse_btns.append(btn)
            layout.addWidget(group)
            self.path_inputs[key] = lbl_val

        layout.addStretch()
        return w

    def _browse_dir(self, key: str, label_widget: QLabel):
        chosen = QFileDialog.getExistingDirectory(self, "Model Klasörünü Seç", label_widget.text())
        if chosen:
            label_widget.setText(chosen)
            new_paths = {k: lbl.text() for k, lbl in self.path_inputs.items()}
            self.config.set("paths", new_paths)
            self.paths_changed.emit()

    def retranslate_ui(self):
        self.header_title.setText(i18n.tr("settings.title", "Sistem ve Donanım Ayarları"))
        self.tabs.setTabText(0, i18n.tr("settings.tab_system", "Sistem & Görünüm"))
        self.tabs.setTabText(1, i18n.tr("settings.tab_hardware", "Donanım Dağıtımı"))
        self.tabs.setTabText(2, i18n.tr("settings.tab_engines", "Motor Yönetimi"))
        self.tabs.setTabText(3, i18n.tr("settings.tab_paths", "Model Dizinleri"))

        self.lbl_lang.setText(i18n.tr("settings.language", "Arayüz Dili:"))
        self.lang_combo.blockSignals(True)
        self.lang_combo.setItemText(0, i18n.tr("settings.lang_auto", "Sistemden Otomatik Al"))
        self.lang_combo.blockSignals(False)

        self.lbl_theme.setText(i18n.tr("settings.theme", "Görünüm Teması:"))
        self.theme_combo.blockSignals(True)
        self.theme_combo.setItemText(0, i18n.tr("settings.theme_auto", "Sistemden Otomatik Al"))
        self.theme_combo.setItemText(1, i18n.tr("settings.theme_dark", "Karanlık (Dark Slate)"))
        self.theme_combo.setItemText(2, i18n.tr("settings.theme_light", "Aydınlık (Light GTK)"))
        self.theme_combo.blockSignals(False)

        self.lbl_fonts_section.setText(i18n.tr("settings.fonts_section", "Bölgesel Yazı Boyutu Ayarları"))
        self.reset_fonts_btn.setText(i18n.tr("settings.font_reset", "Varsayılana Sıfırla"))
        self.lbl_chat_font_family.setText(i18n.pick("Sohbet Yazı Tipi Ailesi:", "Chat Font Family:"))
        self.chat_font_family_combo.blockSignals(True)
        self.chat_font_family_combo.setItemText(0, i18n.pick("Sistem Varsayılanı", "System Default"))
        self.chat_font_family_combo.blockSignals(False)
        for r in self.FONT_REGIONS:
            self.font_labels[r].setText(i18n.tr(f"settings.font_{r}", r))

        self.tray_chk.setText(i18n.tr("settings.tray_toggle", "Kapatıldığında sistem tepsisine küçült"))
        self.start_in_tray_chk.setText(i18n.tr("settings.start_in_tray_toggle", "Uygulamayı sistem tepsisinde (gizli) başlat"))
        self.autostart_chk.setText(i18n.tr("settings.autostart_toggle", "Sistem açılışında otomatik başlat"))
        self.auto_update_chk.setText(i18n.tr("settings.auto_update_toggle", "Açılışta yeni uygulama sürümlerini otomatik denetle"))
        self.app_update_check_btn.setText(i18n.tr("settings.check_app_update_btn", "Uygulama Güncellemesini Denetle"))
        if not self._latest_app_release:
            self.app_version_lbl.setText(i18n.pick(f"Uygulama Sürümü: v{get_current_version()} ({detect_install_mode()})", f"App Version: v{get_current_version()} ({detect_install_mode()})"))
        self.lbl_hw_title.setText(i18n.tr("settings.sys_info_title", "Algılanan Sistem Donanımı"))
        self.lbl_web_search_title.setText(i18n.pick("🌐 Canlı İnternet Arama & Özel SearXNG", "🌐 Live Web Search & Custom SearXNG"))
        self.lbl_searxng.setText(i18n.pick("Özel SearXNG URL:", "Custom SearXNG URL:"))
        self.lbl_searxng_hint.setText(i18n.pick(
            "Opsiyonel: Kendi yerel/özel SearXNG sunucunuzu girerseniz sohbet arama motoru (web, altyazı, forum, görsel, video, kitap, files/torrent) 1. sırada sizin sunucunuzu kullanır; boşsa Google + Brave + DuckDuckGo + açık SearXNG + Openverse/Archive/Reddit otomatik çalışır.",
            "Optional: Enter your own local/private SearXNG URL to prioritize it across web, subtitle, forum, image, video, book, and files/torrent search; leave empty to use Google + Brave + DuckDuckGo + public SearXNG + Openverse/Archive/Reddit automatically.",
        ))
        self.lbl_hw_info.setText(i18n.tr("settings.hw_info", ""))
        self.lbl_engines_title.setText(i18n.tr("settings.engines_title", "Kurulu Motorlar"))
        if hasattr(self, "wizard_btn"):
            self.wizard_btn.setText(i18n.pick("Kurulum Sihirbazı", "Setup Wizard"))
        if hasattr(self, "lbl_gh_token"):
            self.lbl_gh_token.setText(i18n.pick("🔑 GitHub Token (Opsiyonel):", "🔑 GitHub Token (Optional):"))
            self.gh_token_edit.setPlaceholderText(i18n.pick("ghp_... (boş bırakılabilir)", "ghp_... (optional)"))
            self.gh_token_save_btn.setText(i18n.pick("Kaydet", "Save"))
            self.lbl_gh_token_hint.setText(i18n.pick(
                "Opsiyonel: GitHub API 60 istek/saat hız sınırına takılmadan motor sürümlerini kontrol etmek ve indirmek için kişisel erişim belirteci (yetki gerektirmez, salt-okunur) girebilirsiniz.",
                "Optional: Enter a read-only personal access token to avoid GitHub API's 60 req/hr unauthenticated rate limit during engine checks and installs.",
            ))
        self.check_all_btn.setText(i18n.tr("settings.check_versions_btn", "Sürümleri Denetle"))
        self.install_core_btn.setText(i18n.tr("settings.install_core_btn", "Temel Motorları Kur"))
        self.install_video_btn.setText(i18n.tr("settings.install_video_btn", "Video Motorlarını Kur"))
        self.install_music_btn.setText(i18n.tr("settings.install_music_btn", "Müzik Motorlarını Kur"))
        self.lbl_log_title.setText(i18n.tr("settings.engine_log_title", "Kurulum Günlüğü"))
        self.lbl_paths_info.setText(i18n.tr("settings.paths_info", "Model Dizinleri:"))
        self.save_btn.setText(i18n.tr("settings.save_btn", "Kaydet ve Uygula"))

        for btn in self.browse_btns:
            btn.setText(i18n.tr("settings.browse", "Gözat..."))
        for card in self.engine_cards.values():
            if card.last_info:
                card.set_versions(card.last_info)

    def _save_all_settings(self):
        self.config.set("language", self.lang_combo.currentData())
        self.config.set("theme", self.theme_combo.currentData())
        self.config.set("font_sizes", self._current_font_sizes())
        self.config.set("chat_font_family", str(self.chat_font_family_combo.currentData() or ""))
        self.config.set("minimize_to_tray", self.tray_chk.isChecked())
        self.config.set("start_in_tray", self.start_in_tray_chk.isChecked())
        self.config.set("autostart", self.autostart_chk.isChecked())
        self.config.set("auto_check_updates", self.auto_update_chk.isChecked())
        self.config.set("searxng_url", self.searxng_url_edit.text().strip())
        if hasattr(self, "gh_token_edit"):
            new_gh = self.gh_token_edit.text().strip()
            if new_gh != str(self.config.get("github_token", "") or ""):
                self.config.set("github_token", new_gh)
                clear_github_cache()
        sync_autostart_entry(self.autostart_chk.isChecked(), self.start_in_tray_chk.isChecked())

        new_paths = {k: lbl.text() for k, lbl in self.path_inputs.items()}
        self.config.set("paths", new_paths)
        self.paths_changed.emit()

        alloc_data = {}
        for cid, widgets in self.alloc_combos.items():
            alloc_data[cid] = {
                "engine": widgets["engine"].currentText(),
                "primary_gpu": widgets["primary_gpu"].currentData(),
                "secondary_gpu": widgets["secondary_gpu"].currentData()
            }
        self.config.set("hardware_allocation", alloc_data)
        self.hardware_changed.emit()

        i18n.set_language(self.lang_combo.currentData())
        self.on_appearance_changed(self.theme_combo.currentData(), self._current_font_sizes())
