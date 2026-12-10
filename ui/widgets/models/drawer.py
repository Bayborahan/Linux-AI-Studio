import os
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QTabWidget, QLabel,
    QScrollArea, QFrame, QPushButton, QSpinBox, QDoubleSpinBox, QCheckBox,
    QComboBox, QLineEdit, QTextEdit, QSlider, QFileDialog, QSizePolicy, QTableWidget, QTableWidgetItem, QHeaderView
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.hardware_detector import HardwareDetector
from core.model_config_store import ModelConfigStore
from core.gguf_metadata import estimate_llm_memory, analyze_model_file
from core.media_bundle_analyzer import HFBundleCompanionWorker
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.models.cards import _format_ctx, _format_chip_spec, _NoWheelFilter, MemoryMeterRow
from ui.widgets.models.llm_drawer_mixin import LLMDrawerMixin
from ui.widgets.models.media_drawer_mixin import MediaDrawerMixin


class ModelSettingsDrawer(QFrame, LLMDrawerMixin, MediaDrawerMixin):
    """
    4 sekmeli, sıfır taşmalı, anlık otomatik kayıtlı eksiksiz LLM & Cortiq ayar çekmecesi:
      1) Bellek (Context, NGL, RAM Taşma, KV GPU/RAM, MoE RAM, Flash Attn, Batch, Threads, Cache)
      2) MTP & Düşünce (Multi-Token Prediction, Draft Model, Reasoning Effort & Budget)
      3) Örnekleme (Hızlı Profiller, Temp/Top-P/K/Min-P, Cezalar, DRY, XTC, Dynatemp, Typical-P, Mirostat)
      4) Gelişmiş (RoPE/YaRN + Ext Factor, Chat Template Override, mmproj, Sistem İstemi, Ekstra CLI)
    """
    close_requested = pyqtSignal()
    load_llm_requested = pyqtSignal(str, dict, dict)
    unload_llm_requested = pyqtSignal()
    open_studio_requested = pyqtSignal(str, str)
    open_hardware_settings_requested = pyqtSignal()
    open_downloads_requested = pyqtSignal()
    hardware_alloc_changed = pyqtSignal(dict)
    delete_model_requested = pyqtSignal(dict)
    bundle_files_changed = pyqtSignal()

    def __init__(self, llm_engine=None, download_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ModelSettingsDrawer")
        self.setProperty("class", "settings-drawer")
        self.config = ConfigManager()
        self.store = ModelConfigStore()
        self.llm_engine = llm_engine
        self.download_manager = download_manager
        self._companion_worker = None
        self.model_info = None
        self.hw_resolved = None
        self._structural_widgets = []
        self._load_btn = None
        self._fit_btn = None
        self._reset_btn = None
        self._lock_banner = None
        self._loading_ui = False
        self._built_lang = i18n.current_lang
        self._llm_tabs = None
        self.id_kv_cost_lbl = None
        self.hw_backend_combo = None
        self.hw_primary_gpu_combo = None
        self.hw_secondary_gpu_combo = None
        self._dirty = False
        self._wheel_filter = _NoWheelFilter(self)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(300)
        self._autosave_timer.timeout.connect(self.flush_autosave)

        if self.llm_engine is not None:
            self.llm_engine.state_changed.connect(self._sync_engine_lock_state, Qt.ConnectionType.QueuedConnection)

        i18n.language_changed.connect(self._on_language_changed)
        self._init_shell()

    def _init_shell(self):
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(10, 10, 10, 10)
        self.root_layout.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.drawer_title = QLabel(i18n.pick("Model Ayarları", "Model Settings"))
        self.drawer_title.setProperty("role", "section-title")
        hdr.addWidget(self.drawer_title, 1)

        self.save_state_lbl = QLabel("")
        self.save_state_lbl.setProperty("role", "model-meta")
        hdr.addWidget(self.save_state_lbl)

        self.delete_btn = QPushButton()
        self.delete_btn.setProperty("class", "music-icon-btn")
        self.delete_btn.setFixedSize(28, 28)
        self.delete_btn.setIcon(load_svg_icon("music_trash.svg", "#f87171", 14))
        self.delete_btn.setToolTip(i18n.pick("Modeli / Klasörü Diskten Sil", "Delete Model / Folder from Disk"))
        self.delete_btn.setStyleSheet(
            "QPushButton { background: rgba(239, 68, 68, 0.10); border: 1px solid rgba(248, 113, 113, 0.28); border-radius: 6px; }"
            "QPushButton:hover { background: rgba(239, 68, 68, 0.28); border-color: #f87171; }"
        )
        self.delete_btn.clicked.connect(lambda: self.model_info and self.delete_model_requested.emit(self.model_info))
        hdr.addWidget(self.delete_btn)

        self.close_btn = QPushButton()
        self.close_btn.setProperty("class", "music-icon-btn")
        self.close_btn.setFixedSize(28, 28)
        self.close_btn.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 14))
        self.close_btn.setToolTip(i18n.pick("Paneli Kapat", "Close Panel"))
        self.close_btn.clicked.connect(self.close_requested.emit)
        hdr.addWidget(self.close_btn)
        self.root_layout.addLayout(hdr)

        self.body_widget = QWidget()
        self.body_layout = QVBoxLayout(self.body_widget)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self.root_layout.addWidget(self.body_widget, 1)

        self.footer_widget = QWidget()
        self.footer_layout = QHBoxLayout(self.footer_widget)
        self.footer_layout.setContentsMargins(0, 2, 0, 0)
        self.footer_layout.setSpacing(6)
        self.root_layout.addWidget(self.footer_widget)

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    @staticmethod
    def _wrap_in_vscroll(inner_widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        inner_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        scroll.setWidget(inner_widget)
        return scroll

    def _schedule_autosave(self, *_args):
        if self._loading_ui or not self.model_info or self.model_info.get("category") not in ("llm", "cortiq"):
            return
        self._dirty = True
        self.save_state_lbl.setText(i18n.pick("Kaydediliyor...", "Saving..."))
        self._autosave_timer.start()

    def flush_autosave(self):
        self._autosave_timer.stop()
        if not self._dirty or not self.model_info or self.model_info.get("category") not in ("llm", "cortiq"):
            return
        if not hasattr(self, "ctx_spin") or self.ctx_spin is None:
            return
        try:
            cfg = self._collect_llm_config()
            self.store.save_model_config(self.model_info["path"], cfg)
            self._dirty = False
            self.save_state_lbl.setText(i18n.pick("✓ Otomatik kaydedildi", "✓ Auto-saved"))
        except Exception:
            pass

    def _on_language_changed(self):
        if hasattr(self, "delete_btn") and self.delete_btn is not None:
            self.delete_btn.setToolTip(i18n.pick("Modeli / Klasörü Diskten Sil", "Delete Model / Folder from Disk"))
        if hasattr(self, "close_btn") and self.close_btn is not None:
            self.close_btn.setToolTip(i18n.pick("Paneli Kapat", "Close Panel"))
        if self.model_info:
            prev_tab = 0
            if self._llm_tabs is not None:
                try:
                    prev_tab = self._llm_tabs.currentIndex()
                except RuntimeError:
                    prev_tab = 0
            self.load_model(self.model_info)
            if self._llm_tabs is not None and 0 <= prev_tab < self._llm_tabs.count():
                self._llm_tabs.setCurrentIndex(prev_tab)

    def showEvent(self, event):
        super().showEvent(event)
        if self.model_info and self._built_lang != i18n.current_lang:
            self._on_language_changed()

    def load_model(self, model_info: dict):
        self.flush_autosave()
        self._loading_ui = True
        self._dirty = False
        self.save_state_lbl.setText("")
        self.model_info = model_info
        self._structural_widgets = []
        self._load_btn = None
        self._fit_btn = None
        self._reset_btn = None
        self._lock_banner = None
        self._llm_tabs = None
        self.hw_backend_combo = None
        self.hw_primary_gpu_combo = None
        self.hw_secondary_gpu_combo = None
        self._built_lang = i18n.current_lang
        self._clear_layout(self.body_layout)
        self._clear_layout(self.footer_layout)

        cat = model_info.get("category", "llm")
        if cat in ("llm", "cortiq"):
            self.drawer_title.setText(i18n.pick("Cortiq (.cmf) Model Ayarları", "Cortiq (.cmf) Model Settings") if str(model_info.get("format", "")).upper() == "CMF" else i18n.pick("Dil Modeli (LLM) Ayarları", "Language Model (LLM) Settings"))
            self._build_llm_panel(model_info)
            self._sync_engine_lock_state()
        else:
            cat_names = {"music": i18n.pick("Müzik Modeli", "Music Model"), "photo": i18n.pick("Görsel Modeli", "Image Model"), "video": i18n.pick("Video Modeli", "Video Model")}
            self.drawer_title.setText(f"{cat_names.get(cat, 'Model')} {i18n.pick('Bilgisi', 'Info')}")
            self._build_media_panel(model_info)

    def refresh_hardware_estimate(self):
        if self.model_info and self.model_info.get("category") in ("llm", "cortiq"):
            llm_alloc = self.config.get("hardware_allocation", {}).get("llm", {})
            self.hw_resolved = HardwareDetector.resolve_allocated_gpu(llm_alloc)
            self._sync_llm_hw_combos_from_config()
            self._update_hw_banner_text()
            self._update_memory_bars()

    def _build_metadata_summary_box(self, m: dict) -> QFrame:
        box = QFrame()
        box.setProperty("class", "settings-group")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(4)

        name_lbl = QLabel(m["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        bl.addWidget(name_lbl)

        meta_items = [
            f"{m.get('format', '—')}",
            f"{m.get('quant', '—')}",
            f"{m.get('params', '—')}",
            f"{m.get('size', '—')}",
            f"{i18n.pick('Bağlam', 'Context')}: {_format_ctx(m.get('context_window', 0))}"
        ]
        if m.get("block_count"):
            meta_items.append(f"{m['block_count']} {i18n.pick('Katman', 'Layers')}")
        if m.get("arch"):
            meta_items.append(m["arch"])
        if m.get("publisher"):
            meta_items.append(m["publisher"])

        meta_lbl = QLabel(" • ".join(meta_items))
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        bl.addWidget(meta_lbl)

        caps = m.get("capabilities", {})
        chips = []
        if caps.get("mtp"): chips.append(("MTP", "cap-chip-tech"))
        if caps.get("yarn"): chips.append(("YaRN", "cap-chip-tech"))
        if caps.get("moe"): chips.append((caps.get("moe_label") or "MoE", "cap-chip-tech"))
        if caps.get("vision"): chips.append((i18n.pick("👁 Görsel", "👁 Vision"), "cap-chip-vision"))
        if caps.get("audio"): chips.append((i18n.pick("🎧 Ses", "🎧 Audio"), "cap-chip-audio"))
        if caps.get("thinking"): chips.append((i18n.pick("🧠 Düşünce", "🧠 Thinking"), "cap-chip-think"))
        if caps.get("tools"): chips.append((i18n.pick("🔧 Araçlar", "🔧 Tools"), "cap-chip-tool"))
        role_txt = i18n.pick(m.get("role_tr", ""), m.get("role_en", ""))
        attn_txt = m.get("attention_label", "")
        if role_txt:
            chips.insert(0, (role_txt, "badge"))
        if attn_txt and attn_txt != "Standart":
            chips.insert(1 if role_txt else 0, (attn_txt, "cap-chip-tech"))
        if chips:
            row = QHBoxLayout()
            row.setSpacing(4)
            for txt, cls in chips[:6]:
                c = QLabel(txt)
                c.setProperty("class", cls)
                row.addWidget(c)
            row.addStretch()
            bl.addLayout(row)

        return box

