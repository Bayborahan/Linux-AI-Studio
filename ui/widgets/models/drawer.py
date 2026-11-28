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


class ModelSettingsDrawer(QFrame):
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

    def _sync_llm_hw_combos_from_config(self):
        if not hasattr(self, "hw_backend_combo") or self.hw_backend_combo is None:
            return
        try:
            llm_alloc = (self.config.get("hardware_allocation", {}) or {}).get("llm", {}) or {}
            prev = self._loading_ui
            self._loading_ui = True
            for cb in (self.hw_backend_combo, self.hw_primary_gpu_combo, self.hw_secondary_gpu_combo):
                cb.blockSignals(True)
            eng = str(llm_alloc.get("engine") or "Vulkan")
            ie = self.hw_backend_combo.findData(eng)
            if ie < 0:
                for idx in range(self.hw_backend_combo.count()):
                    if str(self.hw_backend_combo.itemData(idx)).lower() == eng.lower():
                        ie = idx; break
            if ie >= 0:
                self.hw_backend_combo.setCurrentIndex(ie)
            if (ip := self.hw_primary_gpu_combo.findData(llm_alloc.get("primary_gpu", "auto"))) >= 0:
                self.hw_primary_gpu_combo.setCurrentIndex(ip)
            sg = llm_alloc.get("secondary_gpu", "none")
            if (isec := self.hw_secondary_gpu_combo.findData("none" if sg == "auto" else sg)) >= 0:
                self.hw_secondary_gpu_combo.setCurrentIndex(isec)
            for cb in (self.hw_backend_combo, self.hw_primary_gpu_combo, self.hw_secondary_gpu_combo):
                cb.blockSignals(False)
            self._loading_ui = prev
        except RuntimeError:
            pass

    def _on_llm_hw_ui_changed(self):
        if self._loading_ui:
            return
        hw_llm = {
            "engine": self.hw_backend_combo.currentData() or "Vulkan",
            "primary_gpu": self.hw_primary_gpu_combo.currentData() or "auto",
            "secondary_gpu": self.hw_secondary_gpu_combo.currentData() or "none",
        }
        alloc = dict(self.config.get("hardware_allocation", {}) or {})
        alloc["llm"] = hw_llm
        self.config.set("hardware_allocation", alloc)
        self.hw_resolved = HardwareDetector.resolve_allocated_gpu(hw_llm)
        self._update_hw_banner_text()
        self._update_memory_bars()
        self.hardware_alloc_changed.emit(hw_llm)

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

    def _build_llm_panel(self, m: dict):
        cfg = self.store.get_model_config(m["path"], m)
        llm_alloc = self.config.get("hardware_allocation", {}).get("llm", {})
        self.hw_resolved = HardwareDetector.resolve_allocated_gpu(llm_alloc)
        caps = m.get("capabilities") or {}

        # 1. Kompakt Model Özeti
        self.body_layout.addWidget(self._build_metadata_summary_box(m))

        # 2. Aktif Model Kilit Bildirim Şeridi
        self._lock_banner = QLabel(
            i18n.pick("🔒 Bu model bellekte aktif. Yapısal ayarlar (Bellek, MTP, Draft, RoPE) kilitlidir; Örnekleme ve Sistem İstemi canlı değiştirilebilir.", "🔒 Model is loaded in memory. Structural settings (Memory, MTP, Draft, RoPE) are locked; Sampling and System Prompt remain live.")
        )
        self._lock_banner.setProperty("class", "lock-banner")
        self._lock_banner.setWordWrap(True)
        self._lock_banner.setVisible(False)
        self.body_layout.addWidget(self._lock_banner)

        # 3. Canlı Cihaz İsimli Bellek / VRAM Barları Kartı
        mem_box = QFrame()
        mem_box.setProperty("class", "settings-group")
        ml = QVBoxLayout(mem_box)
        ml.setContentsMargins(10, 8, 10, 8)
        ml.setSpacing(6)

        hw_top = QHBoxLayout()
        hw_top.setSpacing(6)
        self.hw_banner_lbl = QLabel()
        self.hw_banner_lbl.setProperty("role", "model-meta")
        self.hw_banner_lbl.setWordWrap(True)
        hw_top.addWidget(self.hw_banner_lbl, 1)

        hw_jump_btn = QPushButton(i18n.pick("⚙ Donanım", "⚙ Hardware"))
        hw_jump_btn.setProperty("class", "mini-btn")
        hw_jump_btn.clicked.connect(self.open_hardware_settings_requested.emit)
        hw_top.addWidget(hw_jump_btn)
        ml.addLayout(hw_top)

        self.meters_container = QWidget()
        self.meters_layout = QVBoxLayout(self.meters_container)
        self.meters_layout.setContentsMargins(0, 0, 0, 0)
        self.meters_layout.setSpacing(5)
        ml.addWidget(self.meters_container)

        self.mem_breakdown_lbl = QLabel()
        self.mem_breakdown_lbl.setProperty("role", "model-meta")
        self.mem_breakdown_lbl.setWordWrap(True)
        ml.addWidget(self.mem_breakdown_lbl)

        self.body_layout.addWidget(mem_box)

        # 4. 4 Sekmeli Ayarlar Alanı (Bellek | MTP & Düşünce | Örnekleme | Gelişmiş)
        meta_ctx = int(m.get("context_window") or 0)
        base_max_ctx = meta_ctx if meta_ctx >= 512 else 32768
        if cfg.get("rope_scaling") in ("yarn", "linear"):
            max_ctx = min(1048576, max(base_max_ctx * 4, 262144))
        else:
            max_ctx = base_max_ctx
        total_layers = (int(m.get("block_count") or 0) + 1) if m.get("block_count") else 99

        tabs = QTabWidget()
        tabs.setProperty("class", "drawer-tabs")
        self._llm_tabs = tabs

        # ==================== SEKME 1: Bellek ====================
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(8, 8, 8, 8)
        l1.setSpacing(8)

        ctx_hdr = QHBoxLayout()
        ctx_lbl = QLabel(f"{i18n.pick('Bağlam Uzunluğu (Doğal', 'Context Length (Native')}: {_format_ctx(meta_ctx)})")
        self.ctx_spin = QSpinBox()
        self.ctx_spin.setRange(512, max_ctx)
        self.ctx_spin.setSingleStep(1024)
        self.ctx_spin.setFixedWidth(105)
        init_ctx = min(max(int(cfg["ctx_size"]), 512), max_ctx)
        self.ctx_spin.setValue(init_ctx)
        ctx_hdr.addWidget(ctx_lbl, 1)
        ctx_hdr.addWidget(self.ctx_spin)
        l1.addLayout(ctx_hdr)

        self.ctx_slider = QSlider(Qt.Orientation.Horizontal)
        self.ctx_slider.setRange(512, max_ctx)
        self.ctx_slider.setSingleStep(512)
        self.ctx_slider.setValue(init_ctx)
        self.ctx_slider.valueChanged.connect(self.ctx_spin.setValue)
        self.ctx_spin.valueChanged.connect(self.ctx_slider.setValue)
        self.ctx_spin.valueChanged.connect(self._update_memory_bars)
        l1.addWidget(self.ctx_slider)

        ngl_hdr = QHBoxLayout()
        ngl_lbl = QLabel(f"{i18n.pick('GPU Katman Aktarımı (Tam', 'GPU Layer Offload (Full')}: {total_layers})")
        self.ngl_spin = QSpinBox()
        self.ngl_spin.setRange(0, total_layers)
        self.ngl_spin.setFixedWidth(105)
        init_ngl = min(max(int(cfg["gpu_layers"]), 0), total_layers)
        self.ngl_spin.setValue(init_ngl)
        ngl_hdr.addWidget(ngl_lbl, 1)
        ngl_hdr.addWidget(self.ngl_spin)
        l1.addLayout(ngl_hdr)

        self.ngl_slider = QSlider(Qt.Orientation.Horizontal)
        self.ngl_slider.setRange(0, total_layers)
        self.ngl_slider.setValue(init_ngl)
        self.ngl_slider.valueChanged.connect(self.ngl_spin.setValue)
        self.ngl_spin.valueChanged.connect(self.ngl_slider.setValue)
        self.ngl_spin.valueChanged.connect(self._update_memory_bars)
        l1.addWidget(self.ngl_slider)

        self.spillover_chk = QCheckBox(i18n.pick("VRAM dolunca Sistem RAM'ine taş (Otomatik Hibrit)", "Spill over to System RAM when VRAM is full (Auto Hybrid)"))
        self.spillover_chk.setChecked(bool(cfg.get("ram_spillover", True)))
        self.spillover_chk.stateChanged.connect(self._update_memory_bars)
        l1.addWidget(self.spillover_chk)

        self.kv_gpu_chk = QCheckBox(i18n.pick("KV Cache'i GPU VRAM'de Tut (Kapalı = Sistem RAM -nkvo)", "Keep KV Cache on GPU VRAM (Off = System RAM -nkvo)"))
        self.kv_gpu_chk.setChecked(bool(cfg.get("offload_kv", True)))
        self.kv_gpu_chk.stateChanged.connect(self._update_memory_bars)
        l1.addWidget(self.kv_gpu_chk)

        self.cpu_moe_chk = QCheckBox(i18n.pick("MoE Uzmanlarını RAM'de Tut (-ot exps=CPU)", "Offload MoE Experts to CPU RAM (-ot exps=CPU)") + (" ★" if caps.get("moe") else ""))
        self.cpu_moe_chk.setChecked(bool(cfg.get("cpu_moe", False)))
        self.cpu_moe_chk.stateChanged.connect(self._update_memory_bars)
        l1.addWidget(self.cpu_moe_chk)

        g1 = QGridLayout()
        g1.setHorizontalSpacing(8)
        g1.setVerticalSpacing(7)

        g1.addWidget(QLabel(i18n.pick("VRAM Güvenlik Payı", "VRAM Headroom")), 0, 0)
        self.headroom_spin = QSpinBox()
        self.headroom_spin.setRange(0, 8192)
        self.headroom_spin.setSingleStep(128)
        self.headroom_spin.setSuffix(" MB")
        self.headroom_spin.setValue(int(cfg.get("vram_headroom_mb", 1024)))
        self.headroom_spin.valueChanged.connect(self._update_memory_bars)
        g1.addWidget(self.headroom_spin, 0, 1)

        g1.addWidget(QLabel("Flash Attention"), 1, 0)
        self.fa_combo = QComboBox()
        self.fa_combo.addItem(i18n.pick("Açık (On — Önerilen)", "On (Recommended)"), "on")
        self.fa_combo.addItem(i18n.pick("Otomatik", "Auto"), "auto")
        self.fa_combo.addItem(i18n.pick("Kapalı (Off)", "Off"), "off")
        if (i := self.fa_combo.findData(cfg.get("flash_attn", "on"))) >= 0:
            self.fa_combo.setCurrentIndex(i)
        g1.addWidget(self.fa_combo, 1, 1)

        g1.addWidget(QLabel("KV Cache (K / V)"), 2, 0)
        kv_row = QHBoxLayout()
        kv_row.setSpacing(6)
        self.ctk_combo = QComboBox()
        self.ctv_combo = QComboBox()
        for qopt in ("f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"):
            self.ctk_combo.addItem(f"K: {qopt}", qopt)
            self.ctv_combo.addItem(f"V: {qopt}", qopt)
        if (i := self.ctk_combo.findData(cfg.get("cache_type_k", "f16"))) >= 0:
            self.ctk_combo.setCurrentIndex(i)
        if (i := self.ctv_combo.findData(cfg.get("cache_type_v", "f16"))) >= 0:
            self.ctv_combo.setCurrentIndex(i)
        self.ctk_combo.currentIndexChanged.connect(self._update_memory_bars)
        self.ctv_combo.currentIndexChanged.connect(self._update_memory_bars)
        kv_row.addWidget(self.ctk_combo)
        kv_row.addWidget(self.ctv_combo)
        g1.addLayout(kv_row, 2, 1)

        g1.addWidget(QLabel("Batch / uBatch"), 3, 0)
        bu_row = QHBoxLayout()
        bu_row.setSpacing(6)
        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(64, 16384)
        self.batch_spin.setSingleStep(128)
        self.batch_spin.setValue(int(cfg.get("batch_size", 2048)))
        self.batch_spin.valueChanged.connect(self._update_memory_bars)
        self.ubatch_spin = QSpinBox()
        self.ubatch_spin.setRange(32, 8192)
        self.ubatch_spin.setSingleStep(128)
        self.ubatch_spin.setValue(int(cfg.get("ubatch_size", 512)))
        bu_row.addWidget(self.batch_spin)
        bu_row.addWidget(self.ubatch_spin)
        g1.addLayout(bu_row, 3, 1)

        g1.addWidget(QLabel(i18n.pick("CPU Çekirdek (-t / -tb)", "CPU Threads (-t / -tb)")), 4, 0)
        th_row = QHBoxLayout()
        th_row.setSpacing(6)
        max_cpu = os.cpu_count() or 64
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(0, max_cpu)
        self.threads_spin.setValue(int(cfg.get("threads", 0)))
        self.threads_spin.setSpecialValueText(i18n.pick("Oto", "Auto"))
        self.threads_spin.setToolTip(i18n.pick("Token üretiminde kullanılacak CPU çekirdek sayısı (0 = Otomatik)", "CPU threads for token generation (0 = Auto)"))
        self.threads_batch_spin = QSpinBox()
        self.threads_batch_spin.setRange(0, max_cpu)
        self.threads_batch_spin.setValue(int(cfg.get("threads_batch", 0)))
        self.threads_batch_spin.setSpecialValueText(i18n.pick("Oto B", "Auto B"))
        self.threads_batch_spin.setToolTip(i18n.pick("Prompt / batch işlemede kullanılacak CPU çekirdek sayısı (0 = Otomatik)", "CPU threads for prompt/batch processing (0 = Auto)"))
        th_row.addWidget(self.threads_spin)
        th_row.addWidget(self.threads_batch_spin)
        g1.addLayout(th_row, 4, 1)

        g1.addWidget(QLabel(i18n.pick("CPU Yoklama (--poll)", "CPU Polling (--poll)")), 5, 0)
        self.poll_combo = QComboBox()
        self.poll_combo.addItem(i18n.pick("Otomatik (GPU=0 / CPU=50)", "Auto (GPU=0 / CPU=50)"), -1)
        self.poll_combo.addItem(i18n.pick("0 — Sıfır Bekleme (Düşük CPU / Tasarruf)", "0 — No Polling (Low CPU / Power Save)"), 0)
        self.poll_combo.addItem(i18n.pick("50 — Dengeli (Varsayılan)", "50 — Balanced (Default)"), 50)
        self.poll_combo.addItem(i18n.pick("100 — Maksimum Tepki (Yüksek CPU)", "100 — Max Spin (High CPU)"), 100)
        if (i := self.poll_combo.findData(int(cfg.get("cpu_poll", -1)))) >= 0:
            self.poll_combo.setCurrentIndex(i)
        g1.addWidget(self.poll_combo, 5, 1)

        g1.addWidget(QLabel(i18n.pick("Paralel Slot (-np)", "Parallel Slots (-np)")), 6, 0)
        self.slots_spin = QSpinBox()
        self.slots_spin.setRange(1, 16)
        self.slots_spin.setValue(int(cfg.get("parallel_slots", 1)))
        self.slots_spin.valueChanged.connect(self._update_memory_bars)
        g1.addWidget(self.slots_spin, 6, 1)

        g1.setColumnStretch(1, 1)
        l1.addLayout(g1)

        chk_grid = QGridLayout()
        chk_grid.setSpacing(6)
        self.mmap_chk = QCheckBox("mmap()")
        self.mmap_chk.setChecked(bool(cfg.get("use_mmap", True)))
        self.mlock_chk = QCheckBox(i18n.pick("RAM Kilitle (mlock)", "Lock RAM (mlock)"))
        self.mlock_chk.setChecked(bool(cfg.get("mlock", False)))
        self.ctx_shift_chk = QCheckBox(i18n.pick("Bağlam Kaydırma", "Context Shift"))
        self.ctx_shift_chk.setChecked(bool(cfg.get("context_shift", False)))
        self.cont_batch_chk = QCheckBox(i18n.pick("Sürekli Yığın (-cb)", "Continuous Batching (-cb)"))
        self.cont_batch_chk.setChecked(bool(cfg.get("cont_batching", True)))
        self.prompt_cache_chk = QCheckBox(i18n.pick("Prompt Önbelleği (Cache Reuse)", "Prompt Cache Reuse"))
        self.prompt_cache_chk.setChecked(bool(cfg.get("prompt_cache", False)))
        chk_grid.addWidget(self.mmap_chk, 0, 0)
        chk_grid.addWidget(self.mlock_chk, 0, 1)
        chk_grid.addWidget(self.ctx_shift_chk, 1, 0)
        chk_grid.addWidget(self.cont_batch_chk, 1, 1)
        chk_grid.addWidget(self.prompt_cache_chk, 2, 0, 1, 2)
        l1.addLayout(chk_grid)
        l1.addStretch()

        tabs.addTab(self._wrap_in_vscroll(t1), i18n.pick("Bellek", "Memory"))

        # ==================== SEKME 1.5: Donanım (Ayarlar ile Canlı Senkron) ====================
        t_hw = QWidget()
        l_hw = QVBoxLayout(t_hw)
        l_hw.setContentsMargins(8, 8, 8, 8)
        l_hw.setSpacing(8)

        hw_sum = HardwareDetector.get_system_summary()
        gpu_list = hw_sum.get("gpus") or []

        ghw = QGridLayout()
        ghw.setHorizontalSpacing(8)
        ghw.setVerticalSpacing(8)

        self.hw_backend_combo = QComboBox()
        self.hw_backend_combo.addItem(i18n.pick("Vulkan (Evrensel GPU)", "Vulkan (Universal GPU)"), "Vulkan")
        self.hw_backend_combo.addItem("CUDA (NVIDIA)", "CUDA")
        self.hw_backend_combo.addItem(i18n.pick("CPU (İşlemci)", "CPU (Processor)"), "CPU")
        self.hw_backend_combo.addItem("Cortiq CMF", "Cortiq CMF")

        self.hw_primary_gpu_combo = QComboBox()
        self.hw_primary_gpu_combo.addItem(i18n.pick("Otomatik (Birincil GPU)", "Auto (Primary GPU)"), "auto")
        if len(gpu_list) >= 2:
            self.hw_primary_gpu_combo.addItem(i18n.pick("Tüm GPU'lar Birleşik (Multi-GPU Split)", "All GPUs Combined (Multi-GPU Split)"), "multi_gpu")
        for g_i, g_str in enumerate(gpu_list):
            self.hw_primary_gpu_combo.addItem(f"GPU {g_i}: {g_str}", f"gpu_{g_i}")
        self.hw_primary_gpu_combo.addItem(i18n.pick("Yalnızca CPU", "CPU Only"), "cpu")

        self.hw_secondary_gpu_combo = QComboBox()
        self.hw_secondary_gpu_combo.addItem(i18n.pick("Birincil GPU ile Aynı", "Same as Primary GPU"), "none")
        for g_i, g_str in enumerate(gpu_list):
            self.hw_secondary_gpu_combo.addItem(f"GPU {g_i}: {g_str}", f"gpu_{g_i}")
        self.hw_secondary_gpu_combo.addItem(i18n.pick("Sistem RAM / CPU", "System RAM / CPU"), "cpu")

        ghw.addWidget(QLabel(i18n.pick("Hızlandırıcı (Backend):", "Accelerator (Backend):")), 0, 0)
        ghw.addWidget(self.hw_backend_combo, 0, 1)
        ghw.addWidget(QLabel(i18n.pick("Model Ağırlıkları GPU:", "Model Weights GPU:")), 1, 0)
        ghw.addWidget(self.hw_primary_gpu_combo, 1, 1)
        ghw.addWidget(QLabel(i18n.pick("Bağlam / KV Cache GPU:", "Context / KV Cache GPU:")), 2, 0)
        ghw.addWidget(self.hw_secondary_gpu_combo, 2, 1)
        ghw.setColumnStretch(1, 1)
        l_hw.addLayout(ghw)

        sync_hw_lbl = QLabel(
            i18n.pick(
                "⇄ Bu seçimler Ayarlar → Donanım Dağıtımı ile çift yönlü canlı senkronizedir; üstteki VRAM/RAM barı anında güncellenir.",
                "⇄ Live two-way sync with Settings → Hardware Allocation; VRAM/RAM meters above recalculate instantly."
            )
        )
        sync_hw_lbl.setProperty("role", "model-meta")
        sync_hw_lbl.setWordWrap(True)
        l_hw.addWidget(sync_hw_lbl)

        det_box = QFrame()
        det_box.setProperty("class", "bundle-file-row")
        dl = QVBoxLayout(det_box)
        dl.setContentsMargins(10, 8, 10, 8)
        dl.setSpacing(3)
        dt_t = QLabel(i18n.pick("Algılanan Sistem Donanımı", "Detected System Hardware"))
        dt_t.setProperty("role", "meter-device-name")
        dl.addWidget(dt_t)
        dl.addWidget(QLabel(f"• CPU: {hw_sum['cpu']}"))
        dl.addWidget(QLabel(f"• RAM: {hw_sum['ram_total_gb']} GB ({i18n.pick('Boş', 'Free')}: {hw_sum['ram_available_gb']} GB)"))
        for g_i, g_str in enumerate(gpu_list):
            gl = QLabel(f"• GPU {g_i}: {g_str}")
            gl.setWordWrap(True)
            dl.addWidget(gl)
        l_hw.addWidget(det_box)

        all_hw_btn = QPushButton(i18n.pick("⚙ Tüm Stüdyo Donanım Dağıtımını Aç →", "⚙ Open Full Hardware Allocation →"))
        all_hw_btn.setProperty("class", "mini-btn")
        all_hw_btn.clicked.connect(self.open_hardware_settings_requested.emit)
        l_hw.addWidget(all_hw_btn)
        l_hw.addStretch()

        self._sync_llm_hw_combos_from_config()
        for hw_cb in (self.hw_backend_combo, self.hw_primary_gpu_combo, self.hw_secondary_gpu_combo):
            hw_cb.currentIndexChanged.connect(self._on_llm_hw_ui_changed)
            hw_cb.installEventFilter(self._wheel_filter)

        tabs.addTab(self._wrap_in_vscroll(t_hw), i18n.pick("Donanım", "Hardware"))

        # ==================== SEKME 2: MTP && Düşünce ====================
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(8, 8, 8, 8)
        l2.setSpacing(10)

        # MTP Kartı
        mtp_box = QFrame()
        mtp_box.setProperty("class", "settings-group")
        ml_mtp = QVBoxLayout(mtp_box)
        ml_mtp.setSpacing(6)
        mtp_hdr = QLabel("MTP (Multi-Token Prediction)")
        mtp_hdr.setProperty("role", "section-title")
        ml_mtp.addWidget(mtp_hdr)

        has_mtp = bool(caps.get("mtp", False))
        self.mtp_chk = QCheckBox(
            i18n.pick("⚡ MTP Spekülatif Tahmin Aktif (Model Destekli)", "⚡ Enable MTP Speculative Decoding (Supported)") if has_mtp
            else i18n.pick("MTP Zorla Etkinleştir (Modelde algılanmadı)", "Force Enable MTP (Not detected in metadata)")
        )
        self.mtp_chk.setChecked(bool(cfg.get("enable_mtp", has_mtp)))
        self.mtp_chk.toggled.connect(self._on_mtp_toggled)
        ml_mtp.addWidget(self.mtp_chk)

        mtp_n_row = QHBoxLayout()
        mtp_n_row.addWidget(QLabel(i18n.pick("MTP Taslak Token Sayısı:", "MTP Draft Tokens:")))
        self.mtp_max_spin = QSpinBox()
        self.mtp_max_spin.setRange(1, 16)
        self.mtp_max_spin.setValue(int(cfg.get("mtp_draft_max", 3)))
        self.mtp_max_spin.setEnabled(self.mtp_chk.isChecked())
        mtp_n_row.addWidget(self.mtp_max_spin)
        ml_mtp.addLayout(mtp_n_row)
        l2.addWidget(mtp_box)

        # Harici Draft Model Kartı
        draft_box = QFrame()
        draft_box.setProperty("class", "settings-group")
        ml_dr = QVBoxLayout(draft_box)
        ml_dr.setSpacing(6)
        dr_hdr = QLabel(i18n.pick("Harici Draft Model (Speculative Decoding)", "External Draft Model (Speculative Decoding)"))
        dr_hdr.setProperty("role", "section-title")
        ml_dr.addWidget(dr_hdr)

        self.draft_chk = QCheckBox(i18n.pick("Draft Model ile Hızlandır (-md)", "Accelerate with Draft Model (-md)"))
        self.draft_chk.setChecked(bool(cfg.get("enable_draft", False)) and not self.mtp_chk.isChecked())
        self.draft_chk.toggled.connect(self._on_draft_toggled)
        ml_dr.addWidget(self.draft_chk)

        dr_path_row = QHBoxLayout()
        self.draft_edit = QLineEdit(str(cfg.get("draft_model_path", "")))
        self.draft_edit.setPlaceholderText(i18n.pick("Aynı aileden küçük .gguf (örn: 0.6B / 1.5B)...", "Smaller .gguf from same family (e.g. 0.6B / 1.5B)..."))
        self.draft_btn = QPushButton(i18n.pick("Seç", "Browse"))
        self.draft_btn.setFixedWidth(52)
        self.draft_btn.clicked.connect(self._browse_draft_model)
        dr_path_row.addWidget(self.draft_edit, 1)
        dr_path_row.addWidget(self.draft_btn)
        ml_dr.addLayout(dr_path_row)

        dr_n_row = QHBoxLayout()
        dr_n_row.addWidget(QLabel(i18n.pick("Draft Maks. Token (--draft-max):", "Draft Max Tokens (--draft-max):")))
        self.draft_max_spin = QSpinBox()
        self.draft_max_spin.setRange(1, 32)
        self.draft_max_spin.setValue(int(cfg.get("draft_max", 4)))
        dr_n_row.addWidget(self.draft_max_spin)
        ml_dr.addLayout(dr_n_row)

        dr_on = self.draft_chk.isChecked()
        self.draft_edit.setEnabled(dr_on)
        self.draft_btn.setEnabled(dr_on)
        self.draft_max_spin.setEnabled(dr_on)
        l2.addWidget(draft_box)

        # Düşünce Eforu & Bütçesi Kartı
        think_box = QFrame()
        think_box.setProperty("class", "settings-group")
        gt = QGridLayout(think_box)
        gt.setHorizontalSpacing(8)
        gt.setVerticalSpacing(7)

        t_hdr = QLabel(i18n.pick("Düşünme (Reasoning) & Bütçe", "Thinking (Reasoning) & Budget") + (" 🧠" if caps.get("thinking") else ""))
        t_hdr.setProperty("role", "section-title")
        gt.addWidget(t_hdr, 0, 0, 1, 2)

        gt.addWidget(QLabel(i18n.pick("Düşünme Modu (Canlı):", "Thinking Mode (Live):")), 1, 0)
        self.reasoning_combo = QComboBox()
        self.reasoning_combo.addItem(i18n.pick("Otomatik (Model Varsayılanı)", "Auto (Model Default)"), "auto")
        self.reasoning_combo.addItem(i18n.pick("Açık (Düşünce Aktif)", "On (Thinking Enabled)"), "on")
        self.reasoning_combo.addItem(i18n.pick("Kapalı (Doğrudan Yanıt)", "Off (Direct Answer)"), "off")
        if (i := self.reasoning_combo.findData(cfg.get("reasoning_mode", "auto"))) >= 0:
            self.reasoning_combo.setCurrentIndex(i)
        gt.addWidget(self.reasoning_combo, 1, 1)

        gt.addWidget(QLabel(i18n.pick("Efor (--reasoning-budget):", "Effort (--reasoning-budget):")), 2, 0)
        self.effort_combo = QComboBox()
        for lbl_e, key_e in [
            (i18n.pick("Varsayılan (Sınırsız)", "Default (Unlimited)"), "default"),
            (i18n.pick("Kapalı (0 token)", "Off (0 tokens)"), "off"),
            (i18n.pick("Düşük (1024 token)", "Low (1024 tokens)"), "low"),
            (i18n.pick("Orta (4096 token)", "Medium (4096 tokens)"), "medium"),
            (i18n.pick("Yüksek (16384 token)", "High (16384 tokens)"), "high"),
            (i18n.pick("Özel Bütçe", "Custom Budget"), "custom")
        ]:
            self.effort_combo.addItem(lbl_e, key_e)
        if (i := self.effort_combo.findData(cfg.get("reasoning_effort", "default"))) >= 0:
            self.effort_combo.setCurrentIndex(i)
        self.effort_combo.currentIndexChanged.connect(self._on_effort_changed)
        gt.addWidget(self.effort_combo, 2, 1)

        gt.addWidget(QLabel(i18n.pick("Özel Bütçe (Token):", "Custom Budget (Tokens):")), 3, 0)
        self.budget_spin = QSpinBox()
        self.budget_spin.setRange(0, 65536)
        self.budget_spin.setSingleStep(512)
        self.budget_spin.setValue(int(cfg.get("reasoning_budget", 4096)))
        self.budget_spin.setEnabled(self.effort_combo.currentData() == "custom")
        gt.addWidget(self.budget_spin, 3, 1)
        gt.setColumnStretch(1, 1)
        l2.addWidget(think_box)
        l2.addStretch()

        tabs.addTab(self._wrap_in_vscroll(t2), i18n.pick("MTP && Düşünce", "MTP && Thinking"))

        # ==================== SEKME 3: Örnekleme (Canlı) ====================
        t3 = QWidget()
        g3 = QGridLayout(t3)
        g3.setContentsMargins(8, 8, 8, 8)
        g3.setHorizontalSpacing(8)
        g3.setVerticalSpacing(7)

        self.preset_combo = QComboBox()
        for plbl, pkey in [
            (i18n.pick("Özel (Manuel)", "Custom (Manual)"), "custom"),
            (i18n.pick("Hassas Kodlama & Analiz", "Precise Coding & Analysis"), "coding"),
            (i18n.pick("Derin Akıl Yürütme (Reasoning)", "Deep Reasoning"), "reasoning"),
            (i18n.pick("Yaratıcı Sohbet (Creative)", "Creative Chat"), "creative"),
            (i18n.pick("JSON / Araç (Sıfır Temp)", "JSON / Tools (Zero Temp)"), "json")
        ]:
            self.preset_combo.addItem(plbl, pkey)
        if (i := self.preset_combo.findData(cfg.get("sampler_preset", "custom"))) >= 0:
            self.preset_combo.setCurrentIndex(i)
        self.preset_combo.currentIndexChanged.connect(self._apply_sampler_preset)

        self.temp_spin = QDoubleSpinBox()
        self.temp_spin.setRange(0.0, 2.5); self.temp_spin.setSingleStep(0.05)
        self.temp_spin.setValue(float(cfg.get("temperature", 0.7)))

        self.top_p_spin = QDoubleSpinBox()
        self.top_p_spin.setRange(0.0, 1.0); self.top_p_spin.setSingleStep(0.01)
        self.top_p_spin.setValue(float(cfg.get("top_p", 0.95)))

        self.top_k_spin = QSpinBox()
        self.top_k_spin.setRange(0, 500)
        self.top_k_spin.setValue(int(cfg.get("top_k", 40)))

        self.min_p_spin = QDoubleSpinBox()
        self.min_p_spin.setRange(0.0, 1.0); self.min_p_spin.setSingleStep(0.01)
        self.min_p_spin.setValue(float(cfg.get("min_p", 0.05)))

        self.rep_spin = QDoubleSpinBox()
        self.rep_spin.setRange(0.8, 2.0); self.rep_spin.setSingleStep(0.02)
        self.rep_spin.setValue(float(cfg.get("repeat_penalty", 1.0)))

        self.rep_n_spin = QSpinBox()
        self.rep_n_spin.setRange(-1, 2048)
        self.rep_n_spin.setValue(int(cfg.get("repeat_last_n", 64)))

        self.pres_spin = QDoubleSpinBox()
        self.pres_spin.setRange(-2.0, 2.0); self.pres_spin.setSingleStep(0.05)
        self.pres_spin.setValue(float(cfg.get("presence_penalty", 0.0)))

        self.freq_spin = QDoubleSpinBox()
        self.freq_spin.setRange(-2.0, 2.0); self.freq_spin.setSingleStep(0.05)
        self.freq_spin.setValue(float(cfg.get("frequency_penalty", 0.0)))

        self.dry_mult_spin = QDoubleSpinBox()
        self.dry_mult_spin.setRange(0.0, 5.0); self.dry_mult_spin.setSingleStep(0.1)
        self.dry_mult_spin.setValue(float(cfg.get("dry_multiplier", 0.0)))

        self.dry_base_spin = QDoubleSpinBox()
        self.dry_base_spin.setRange(1.0, 4.0); self.dry_base_spin.setSingleStep(0.25)
        self.dry_base_spin.setValue(float(cfg.get("dry_base", 1.75)))

        self.xtc_prob_spin = QDoubleSpinBox()
        self.xtc_prob_spin.setRange(0.0, 1.0); self.xtc_prob_spin.setSingleStep(0.05)
        self.xtc_prob_spin.setValue(float(cfg.get("xtc_probability", 0.0)))

        self.xtc_thresh_spin = QDoubleSpinBox()
        self.xtc_thresh_spin.setRange(0.0, 1.0); self.xtc_thresh_spin.setSingleStep(0.05)
        self.xtc_thresh_spin.setValue(float(cfg.get("xtc_threshold", 0.10)))

        self.dynatemp_spin = QDoubleSpinBox()
        self.dynatemp_spin.setRange(0.0, 2.0); self.dynatemp_spin.setSingleStep(0.05)
        self.dynatemp_spin.setValue(float(cfg.get("dynatemp_range", 0.0)))

        self.typical_spin = QDoubleSpinBox()
        self.typical_spin.setRange(0.0, 1.0); self.typical_spin.setSingleStep(0.05)
        self.typical_spin.setValue(float(cfg.get("typical_p", 1.0)))

        self.mirostat_combo = QComboBox()
        self.mirostat_combo.addItem(i18n.pick("Kapalı (0)", "Off (0)"), 0)
        self.mirostat_combo.addItem("Mirostat v1 (1)", 1)
        self.mirostat_combo.addItem("Mirostat v2 (2)", 2)
        if (i := self.mirostat_combo.findData(int(cfg.get("mirostat", 0)))) >= 0:
            self.mirostat_combo.setCurrentIndex(i)

        self.max_tok_spin = QSpinBox()
        self.max_tok_spin.setRange(0, 131072); self.max_tok_spin.setSingleStep(256)
        self.max_tok_spin.setValue(int(cfg.get("max_tokens", 0)))
        self.max_tok_spin.setSpecialValueText(i18n.pick("Sınırsız (0)", "Unlimited (0)"))

        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(-1, 2147483647)
        self.seed_spin.setValue(int(cfg.get("seed", -1)))
        self.seed_spin.setSpecialValueText(i18n.pick("Rastgele (-1)", "Random (-1)"))

        samp_rows = [
            (i18n.pick("Hızlı Profil:", "Quick Preset:"), self.preset_combo),
            ("Temperature:", self.temp_spin),
            ("Top-P / Top-K:", None),
            ("Min-P / Typical-P:", None),
            ("Repeat Pen / Last N:", None),
            ("Presence / Frequency:", None),
            ("DRY Mult / Base:", None),
            ("XTC Prob / Thresh:", None),
            ("Dynatemp / Mirostat:", None),
            (i18n.pick("Maks. Çıktı Token:", "Max Output Tokens:"), self.max_tok_spin),
            ("Seed:", self.seed_spin),
        ]

        pair_map = {
            "Top-P / Top-K:": (self.top_p_spin, self.top_k_spin),
            "Min-P / Typical-P:": (self.min_p_spin, self.typical_spin),
            "Repeat Pen / Last N:": (self.rep_spin, self.rep_n_spin),
            "Presence / Frequency:": (self.pres_spin, self.freq_spin),
            "DRY Mult / Base:": (self.dry_mult_spin, self.dry_base_spin),
            "XTC Prob / Thresh:": (self.xtc_prob_spin, self.xtc_thresh_spin),
            "Dynatemp / Mirostat:": (self.dynatemp_spin, self.mirostat_combo),
        }

        for r_idx, (lbl_txt, widget) in enumerate(samp_rows):
            g3.addWidget(QLabel(lbl_txt), r_idx, 0)
            if widget is not None:
                g3.addWidget(widget, r_idx, 1)
            else:
                w1, w2 = pair_map[lbl_txt]
                hb = QHBoxLayout()
                hb.setSpacing(6)
                hb.addWidget(w1, 1)
                hb.addWidget(w2, 1)
                g3.addLayout(hb, r_idx, 1)
        g3.setRowStretch(len(samp_rows), 1)
        g3.setColumnStretch(1, 1)

        tabs.addTab(self._wrap_in_vscroll(t3), i18n.pick("Örnekleme", "Sampling"))

        # ==================== SEKME 4: Gelişmiş ====================
        t4 = QWidget()
        l4 = QVBoxLayout(t4)
        l4.setContentsMargins(8, 8, 8, 8)
        l4.setSpacing(8)

        g4 = QGridLayout()
        g4.setHorizontalSpacing(8)
        g4.setVerticalSpacing(7)

        g4.addWidget(QLabel("RoPE / YaRN:"), 0, 0)
        self.rope_combo = QComboBox()
        self.rope_combo.addItem(i18n.pick("Varsayılan (None)", "Default (None)"), "none")
        self.rope_combo.addItem("Linear", "linear")
        self.rope_combo.addItem(i18n.pick("YaRN (Uzun Bağlam)", "YaRN (Long Context)"), "yarn")
        if (i := self.rope_combo.findData(cfg.get("rope_scaling", "none"))) >= 0:
            self.rope_combo.setCurrentIndex(i)
        self.rope_combo.currentIndexChanged.connect(self._on_rope_scaling_changed)
        g4.addWidget(self.rope_combo, 0, 1)

        g4.addWidget(QLabel("RoPE Base:"), 1, 0)
        self.rope_base = QDoubleSpinBox()
        self.rope_base.setRange(0.0, 1000000000.0); self.rope_base.setDecimals(1)
        self.rope_base.setValue(float(cfg.get("rope_freq_base", 0.0)))
        self.rope_base.setSpecialValueText(i18n.pick("Oto (GGUF)", "Auto (GGUF)"))
        g4.addWidget(self.rope_base, 1, 1)

        g4.addWidget(QLabel("RoPE Scale / YaRN Ext:"), 2, 0)
        rs_row = QHBoxLayout()
        rs_row.setSpacing(6)
        self.rope_scale = QDoubleSpinBox()
        self.rope_scale.setRange(0.0, 16.0); self.rope_scale.setSingleStep(0.05)
        self.rope_scale.setValue(float(cfg.get("rope_freq_scale", 0.0)))
        self.rope_scale.setSpecialValueText(i18n.pick("Oto (GGUF)", "Auto (GGUF)"))
        self.yarn_ext_spin = QDoubleSpinBox()
        self.yarn_ext_spin.setRange(-1.0, 16.0); self.yarn_ext_spin.setSingleStep(0.5)
        self.yarn_ext_spin.setValue(float(cfg.get("yarn_ext_factor", -1.0)))
        self.yarn_ext_spin.setSpecialValueText(i18n.pick("Oto (-1)", "Auto (-1)"))
        rs_row.addWidget(self.rope_scale, 1)
        rs_row.addWidget(self.yarn_ext_spin, 1)
        g4.addLayout(rs_row, 2, 1)

        g4.addWidget(QLabel(i18n.pick("Chat Şablonu:", "Chat Template:")), 3, 0)
        self.tpl_combo = QComboBox()
        self.tpl_combo.addItem(i18n.pick("Otomatik (Gömülü Jinja)", "Auto (Embedded Jinja)"), "auto")
        for tpl_id in ("chatml", "llama3", "deepseek", "deepseek3", "qwen2", "gemma", "mistral-v3", "command-r"):
            self.tpl_combo.addItem(tpl_id, tpl_id)
        if (i := self.tpl_combo.findData(cfg.get("chat_template", "auto"))) >= 0:
            self.tpl_combo.setCurrentIndex(i)
        g4.addWidget(self.tpl_combo, 3, 1)
        g4.setColumnStretch(1, 1)
        l4.addLayout(g4)

        l4.addWidget(QLabel(i18n.pick("Multimodal Projektör (mmproj):", "Multimodal Projector (mmproj):")))
        mm_row = QHBoxLayout()
        self.mmproj_edit = QLineEdit(str(cfg.get("mmproj_path", "")))
        self.mmproj_edit.setPlaceholderText(i18n.pick("Vision / Audio .gguf mmproj yolu...", "Vision / Audio .gguf mmproj path..."))
        self.mmproj_edit.textChanged.connect(self._update_memory_bars)
        self.mmproj_btn = QPushButton(i18n.pick("Seç", "Browse"))
        self.mmproj_btn.setFixedWidth(54)
        self.mmproj_btn.clicked.connect(self._browse_mmproj)
        mm_row.addWidget(self.mmproj_edit, 1)
        mm_row.addWidget(self.mmproj_btn)
        l4.addLayout(mm_row)

        l4.addWidget(QLabel(i18n.pick("Modele Özel Sistem İstemi (Canlı):", "Model System Prompt (Live):")))
        self.sys_prompt_edit = QTextEdit()
        self.sys_prompt_edit.setFixedHeight(75)
        self.sys_prompt_edit.setPlaceholderText(i18n.pick("Boş bırakılırsa sohbet şablonu kullanılır...", "Leave empty to use the active chat template..."))
        self.sys_prompt_edit.setText(str(cfg.get("system_prompt", "")))
        l4.addWidget(self.sys_prompt_edit)

        l4.addWidget(QLabel(i18n.pick("Ekstra CLI Bayrakları:", "Extra CLI Flags:")))
        self.extra_args_edit = QLineEdit(str(cfg.get("extra_args", "")))
        self.extra_args_edit.setPlaceholderText(i18n.pick("Örn: --override-kv llama.expert_used_count=int:4", "e.g. --override-kv llama.expert_used_count=int:4"))
        l4.addWidget(self.extra_args_edit)
        l4.addStretch()

        tabs.addTab(self._wrap_in_vscroll(t4), i18n.pick("Gelişmiş", "Advanced"))

        # ==================== SEKME 5: Kimlik && Müfettiş ====================
        t5 = self._build_identity_inspector_tab(m)
        tabs.addTab(self._wrap_in_vscroll(t5), i18n.pick("Kimlik", "Identity"))

        self.body_layout.addWidget(tabs, 1)

        # Model yüklüyken kilitlenecek yapısal kontroller
        self._structural_widgets = [
            self.hw_backend_combo, self.hw_primary_gpu_combo, self.hw_secondary_gpu_combo,
            self.ctx_spin, self.ctx_slider, self.ngl_spin, self.ngl_slider,
            self.spillover_chk, self.kv_gpu_chk, self.cpu_moe_chk, self.headroom_spin,
            self.fa_combo, self.ctk_combo, self.ctv_combo, self.poll_combo,
            self.batch_spin, self.ubatch_spin, self.threads_spin, self.threads_batch_spin, self.poll_combo, self.slots_spin,
            self.mmap_chk, self.mlock_chk, self.ctx_shift_chk, self.cont_batch_chk, self.prompt_cache_chk,
            self.mtp_chk, self.mtp_max_spin, self.draft_chk, self.draft_edit, self.draft_btn, self.draft_max_spin,
            self.effort_combo, self.budget_spin,
            self.rope_combo, self.rope_base, self.rope_scale, self.yarn_ext_spin,
            self.tpl_combo, self.mmproj_edit, self.mmproj_btn, self.extra_args_edit
        ]

        # 5. Alt Aksiyon Barı
        self._fit_btn = QPushButton(i18n.pick("VRAM'e Sığdır", "Fit VRAM"))
        self._fit_btn.clicked.connect(self._auto_fit_to_vram)

        self._reset_btn = QPushButton(i18n.pick("Tam Açık", "Full Defaults"))
        self._reset_btn.clicked.connect(self._reset_to_metadata_full)

        save_btn = QPushButton(i18n.pick("Kaydet", "Save"))
        save_btn.clicked.connect(self._save_only)

        self._load_btn = QPushButton(i18n.pick("▶ Modeli Yükle", "▶ Load Model"))
        self._load_btn.setProperty("class", "primary-btn")
        self._load_btn.clicked.connect(self._on_load_or_unload_clicked)

        self.footer_layout.addWidget(self._fit_btn)
        self.footer_layout.addWidget(self._reset_btn)
        self.footer_layout.addStretch()
        self.footer_layout.addWidget(save_btn)
        self.footer_layout.addWidget(self._load_btn)

        self._update_hw_banner_text()
        self._update_memory_bars()
        self._connect_llm_autosave_hooks()
        self._loading_ui = False
        self.save_state_lbl.setText(i18n.pick("✓ Otomatik kayıt açık", "✓ Auto-save active"))

    def _on_mtp_toggled(self, checked: bool):
        self.mtp_max_spin.setEnabled(checked)
        if checked and self.draft_chk.isChecked():
            self.draft_chk.setChecked(False)

    def _on_draft_toggled(self, checked: bool):
        self.draft_edit.setEnabled(checked)
        self.draft_btn.setEnabled(checked)
        self.draft_max_spin.setEnabled(checked)
        if checked and self.mtp_chk.isChecked():
            self.mtp_chk.setChecked(False)

    def _on_effort_changed(self):
        self.budget_spin.setEnabled(self.effort_combo.currentData() == "custom")

    def _on_rope_scaling_changed(self):
        if not self.model_info:
            return
        meta_ctx = int(self.model_info.get("base_context") or self.model_info.get("context_window") or 8192)
        base_max = meta_ctx if meta_ctx >= 512 else 32768
        rs = self.rope_combo.currentData()
        scale_v = float(self.rope_scale.value() or 0.0) if hasattr(self, "rope_scale") else 0.0
        mult = max(scale_v, 4.0) if scale_v > 1.0 else 4.0
        new_max = min(1048576, max(int(base_max * mult), 262144)) if rs in ("yarn", "linear") else base_max
        self.ctx_spin.setRange(512, new_max)
        self.ctx_slider.setRange(512, new_max)
        if self.ctx_spin.value() > new_max:
            self.ctx_spin.setValue(new_max)

    def _apply_sampler_preset(self):
        if self._loading_ui:
            return
        key = self.preset_combo.currentData()
        if key == "coding":
            self.temp_spin.setValue(0.15); self.top_p_spin.setValue(0.80); self.min_p_spin.setValue(0.05)
            self.top_k_spin.setValue(20); self.rep_spin.setValue(1.05); self.dry_mult_spin.setValue(0.0); self.xtc_prob_spin.setValue(0.0)
        elif key == "reasoning":
            self.temp_spin.setValue(0.60); self.top_p_spin.setValue(0.95); self.min_p_spin.setValue(0.00)
            self.top_k_spin.setValue(20); self.rep_spin.setValue(1.00); self.dry_mult_spin.setValue(0.0); self.xtc_prob_spin.setValue(0.0)
        elif key == "creative":
            self.temp_spin.setValue(0.85); self.top_p_spin.setValue(0.92); self.min_p_spin.setValue(0.07)
            self.top_k_spin.setValue(40); self.rep_spin.setValue(1.15); self.dry_mult_spin.setValue(0.80); self.xtc_prob_spin.setValue(0.10)
        elif key == "json":
            self.temp_spin.setValue(0.00); self.top_p_spin.setValue(1.00); self.min_p_spin.setValue(0.00)
            self.top_k_spin.setValue(0); self.rep_spin.setValue(1.00); self.dry_mult_spin.setValue(0.0); self.xtc_prob_spin.setValue(0.0)

    def _connect_llm_autosave_hooks(self):
        spin_widgets = (
            self.ctx_spin, self.ngl_spin, self.headroom_spin,
            self.batch_spin, self.ubatch_spin, self.threads_spin, self.threads_batch_spin, self.slots_spin,
            self.mtp_max_spin, self.draft_max_spin, self.budget_spin,
            self.temp_spin, self.top_p_spin, self.top_k_spin, self.min_p_spin,
            self.rep_spin, self.rep_n_spin, self.pres_spin, self.freq_spin,
            self.dry_mult_spin, self.dry_base_spin, self.xtc_prob_spin, self.xtc_thresh_spin,
            self.dynatemp_spin, self.typical_spin, self.max_tok_spin, self.seed_spin,
            self.rope_base, self.rope_scale, self.yarn_ext_spin
        )
        for w in spin_widgets:
            w.valueChanged.connect(self._schedule_autosave)
            w.installEventFilter(self._wheel_filter)

        for sl in (self.ctx_slider, self.ngl_slider):
            sl.installEventFilter(self._wheel_filter)

        combo_widgets = (
            self.fa_combo, self.ctk_combo, self.ctv_combo,
            self.reasoning_combo, self.effort_combo, self.preset_combo,
            self.mirostat_combo, self.rope_combo, self.tpl_combo
        )
        for cb in combo_widgets:
            cb.currentIndexChanged.connect(self._schedule_autosave)
            cb.installEventFilter(self._wheel_filter)

        for chk in (
            self.spillover_chk, self.kv_gpu_chk, self.cpu_moe_chk,
            self.mmap_chk, self.mlock_chk, self.ctx_shift_chk, self.cont_batch_chk, self.prompt_cache_chk,
            self.mtp_chk, self.draft_chk
        ):
            chk.stateChanged.connect(self._schedule_autosave)

        for ed in (self.draft_edit, self.mmproj_edit, self.extra_args_edit):
            ed.textChanged.connect(self._schedule_autosave)
        self.sys_prompt_edit.textChanged.connect(self._schedule_autosave)

    @pyqtSlot(str)
    def _sync_engine_lock_state(self, _state: str = ""):
        if not self.model_info or self.model_info.get("category") not in ("llm", "cortiq") or self._load_btn is None:
            return

        cur_path = self.model_info["path"]
        eng_loaded = bool(self.llm_engine and self.llm_engine.is_running())
        eng_loading = bool(self.llm_engine and self.llm_engine.is_loading())
        eng_path = self.llm_engine.current_model_path if self.llm_engine else ""

        is_this_loaded = eng_loaded and (eng_path == cur_path)
        is_this_loading = eng_loading and (eng_path == cur_path)
        is_other_active = (eng_loaded or eng_loading) and (eng_path != cur_path)

        lock_struct = is_this_loaded or is_this_loading
        for w in self._structural_widgets:
            w.setEnabled(not lock_struct)
        if not lock_struct:
            self.mtp_max_spin.setEnabled(self.mtp_chk.isChecked())
            dr_on = self.draft_chk.isChecked()
            self.draft_edit.setEnabled(dr_on)
            self.draft_btn.setEnabled(dr_on)
            self.draft_max_spin.setEnabled(dr_on)
            self.budget_spin.setEnabled(self.effort_combo.currentData() == "custom")

        if self._fit_btn:
            self._fit_btn.setEnabled(not lock_struct)
        if self._reset_btn:
            self._reset_btn.setEnabled(not lock_struct)
        if self._lock_banner:
            self._lock_banner.setVisible(lock_struct)

        if is_this_loaded:
            self._load_btn.setEnabled(True)
            self._load_btn.setText(i18n.pick("■ Modeli Boşalt", "■ Unload Model"))
            self._load_btn.setProperty("class", "unload-btn")
        elif is_this_loading:
            self._load_btn.setEnabled(True)
            self._load_btn.setText(i18n.pick("⏳ İptal Et", "⏳ Cancel"))
            self._load_btn.setProperty("class", "unload-btn")
        elif is_other_active:
            self._load_btn.setEnabled(False)
            self._load_btn.setText(i18n.pick("🔒 Başka Model Yüklü", "🔒 Another Model Loaded"))
            self._load_btn.setProperty("class", "primary-btn")
        else:
            self._load_btn.setEnabled(True)
            self._load_btn.setText(i18n.pick("▶ Modeli Yükle", "▶ Load Model"))
            self._load_btn.setProperty("class", "primary-btn")

        self._load_btn.style().unpolish(self._load_btn)
        self._load_btn.style().polish(self._load_btn)
        self._load_btn.update()

    def _on_load_or_unload_clicked(self):
        if not self.model_info or not self.llm_engine:
            return
        cur_path = self.model_info["path"]
        is_this_active = self.llm_engine.is_busy_or_loaded() and (self.llm_engine.current_model_path == cur_path)
        if is_this_active:
            self.unload_llm_requested.emit()
        else:
            self._save_and_load()

    def _update_hw_banner_text(self):
        if not self.hw_resolved:
            return
        eng = self.hw_resolved["engine"]
        prim = self.hw_resolved["primary"]
        sec = self.hw_resolved.get("secondary")
        parts = [f"{i18n.pick('Motor', 'Engine')}: {eng}"]
        if prim.get("is_cpu"):
            parts.append(i18n.pick("CPU Modu", "CPU Mode"))
        elif prim.get("is_multi"):
            parts.append(f"Multi-GPU ({len(self.hw_resolved.get('active_gpus', []))} {i18n.pick('kart', 'GPUs')})")
        else:
            parts.append(f"{i18n.pick('Birincil', 'Primary')}: GPU {prim.get('index', 0)}")
        if sec:
            parts.append(f"KV: {sec['name']}")
        self.hw_banner_lbl.setText("  •  ".join(parts))

    def _update_memory_bars(self):
        if not self.model_info or self.model_info.get("category") not in ("llm", "cortiq") or not self.hw_resolved:
            return

        hw_for_est = dict(self.hw_resolved)
        if hasattr(self, "kv_gpu_chk") and not self.kv_gpu_chk.isChecked():
            hw_for_est["secondary"] = {"mode": "cpu", "name": "Sistem RAM / CPU", "effective_vram_gb": hw_for_est.get("ram_total_gb", 32.0)}

        est = estimate_llm_memory(
            model_info=self.model_info,
            ctx_size=self.ctx_spin.value(),
            gpu_layers=self.ngl_spin.value(),
            cache_type_k=self.ctk_combo.currentData(),
            cache_type_v=self.ctv_combo.currentData(),
            parallel_slots=self.slots_spin.value(),
            batch_size=self.batch_spin.value(),
            mmproj_path=self.mmproj_edit.text().strip(),
            hw_alloc=hw_for_est,
            ram_spillover=self.spillover_chk.isChecked(),
            vram_headroom_mb=self.headroom_spin.value(),
            cpu_moe=self.cpu_moe_chk.isChecked()
        )

        self._clear_layout(self.meters_layout)
        for b in est.get("device_bars", []):
            row = MemoryMeterRow(
                label=b["label"], used_gb=b["used_gb"], total_gb=b["total_gb"],
                pct=b["pct"], kind=b["kind"], status_text=b["status"], parent=self.meters_container
            )
            self.meters_layout.addWidget(row)

        extra_note = ""
        if est.get("spillover_active"):
            extra_note = i18n.pick(f"\n↪ Otomatik Taşma: {est['effective_gpu_layers']}/{est['total_layers']} katman GPU'da, kalanı Sistem RAM'de", f"\n↪ Auto Spillover: {est['effective_gpu_layers']}/{est['total_layers']} layers on GPU, rest in System RAM")
            if est.get("auto_kv_to_ram"):
                extra_note += " (+ KV RAM)"
        self.mem_breakdown_lbl.setText(
            f"{i18n.pick('GPU Ağırlık', 'GPU Weights')}: {est['weights_gpu_gb']:.2f}G • KV: {est['kv_total_gb']:.2f}G • "
            f"RAM: {est['ram_needed_gb']:.2f}G • {i18n.pick('Toplam', 'Total')}: {est['total_mem_gb']:.2f}G{extra_note}"
        )
        if getattr(self, "id_kv_cost_lbl", None) is not None:
            try:
                self.id_kv_cost_lbl.setText(f"~{est.get('kv_per_1k_mb', 0.0):.1f} MB / 1K token ({self.ctk_combo.currentData()}/{self.ctv_combo.currentData()})")
            except RuntimeError:
                pass

    def _auto_fit_to_vram(self):
        """Donanımdan bağımsız Auto-Tune: herhangi bir GPU, Multi-GPU veya CPU sistem için güvenli katman/bağlam/KV/örnekleme ayarlar."""
        if not self.hw_resolved or not self.model_info:
            return
        prim = self.hw_resolved["primary"]
        eff_vram = float(prim.get("effective_vram_gb") or prim.get("vram_total_gb") or 0.0)
        ram_gb = float(self.hw_resolved.get("ram_total_gb") or 16.0)
        meta_ctx = int(self.model_info.get("base_context") or self.model_info.get("context_window") or 8192)
        cap_ctx = min(meta_ctx, self.ctx_spin.maximum()) if meta_ctx >= 512 else min(8192, self.ctx_spin.maximum())

        # Flash Attention + önerilen örnekleme profilini uygula
        if (i := self.fa_combo.findData("on")) >= 0:
            self.fa_combo.setCurrentIndex(i)
        rec = self.model_info.get("recommended_sampling") or {}
        if rec:
            self._apply_recommended_sampling(rec)

        if prim.get("is_cpu") or eff_vram <= 0:
            self.ngl_spin.setValue(0)
            cpu_ctx = min(cap_ctx, 32768 if ram_gb >= 32 else (16384 if ram_gb >= 16 else 8192))
            self.ctx_spin.setValue(cpu_ctx)
            self._update_memory_bars()
            return

        target_vram = max(0.5, eff_vram - (self.headroom_spin.value() / 1024.0))
        total_layers = self.ngl_spin.maximum()
        cands = [c for c in (cap_ctx, 131072, 65536, 32768, 16384, 8192, 4096) if 512 <= c <= cap_ctx]
        ctx_candidates = list(dict.fromkeys(cands)) or [min(4096, cap_ctx)]
        kv_plans = [("f16", "f16"), ("q8_0", "q8_0"), ("q8_0", "q4_0")]

        best_choice = None  # (fit_ngl, cand_ctx, ck, cv)
        for ck, cv in kv_plans:
            for cand_ctx in ctx_candidates:
                est_full = estimate_llm_memory(
                    model_info=self.model_info, ctx_size=cand_ctx, gpu_layers=total_layers,
                    cache_type_k=ck, cache_type_v=cv,
                    parallel_slots=self.slots_spin.value(), batch_size=self.batch_spin.value(),
                    mmproj_path=self.mmproj_edit.text().strip(), hw_alloc=self.hw_resolved,
                    ram_spillover=False, vram_headroom_mb=self.headroom_spin.value(), cpu_moe=self.cpu_moe_chk.isChecked()
                )
                if est_full["vram_needed_gb"] <= target_vram:
                    best_choice = (total_layers, cand_ctx, ck, cv)
                    break
            if best_choice:
                break

        if not best_choice:
            # Tam katman sığmıyorsa q8_0 KV ile en yüksek GPU katmanını bul
            ck, cv = "q8_0", "q8_0"
            for cand_ctx in (min(cap_ctx, 16384), min(cap_ctx, 8192), min(cap_ctx, 4096)):
                lo, hi, fit_ngl = 0, total_layers, 0
                while lo <= hi:
                    mid = (lo + hi) // 2
                    est = estimate_llm_memory(
                        model_info=self.model_info, ctx_size=cand_ctx, gpu_layers=mid,
                        cache_type_k=ck, cache_type_v=cv,
                        parallel_slots=self.slots_spin.value(), batch_size=self.batch_spin.value(),
                        mmproj_path=self.mmproj_edit.text().strip(), hw_alloc=self.hw_resolved,
                        ram_spillover=False, vram_headroom_mb=self.headroom_spin.value(), cpu_moe=self.cpu_moe_chk.isChecked()
                    )
                    if est["vram_needed_gb"] <= target_vram:
                        fit_ngl = mid; lo = mid + 1
                    else:
                        hi = mid - 1
                if fit_ngl > 0:
                    best_choice = (fit_ngl, cand_ctx, ck, cv)
                    break

        if best_choice:
            ngl_v, ctx_v, ck, cv = best_choice
            if (ik := self.ctk_combo.findData(ck)) >= 0: self.ctk_combo.setCurrentIndex(ik)
            if (iv := self.ctv_combo.findData(cv)) >= 0: self.ctv_combo.setCurrentIndex(iv)
            self.ctx_spin.setValue(ctx_v)
            self.ngl_spin.setValue(ngl_v)
        self._update_memory_bars()

    def _browse_mmproj(self):
        start_dir = str(Path(self.model_info["path"]).parent)
        p, _ = QFileDialog.getOpenFileName(self, i18n.pick("mmproj Dosyası Seç", "Select mmproj File"), start_dir, "GGUF (*.gguf)")
        if p:
            self.mmproj_edit.setText(p)

    def _browse_draft_model(self):
        start_dir = self.config.get("paths", {}).get("llm", "") or str(Path(self.model_info["path"]).parent)
        p, _ = QFileDialog.getOpenFileName(self, i18n.pick("Draft Model (.gguf) Seç", "Select Draft Model (.gguf)"), start_dir, "GGUF (*.gguf)")
        if p:
            self.draft_edit.setText(p)

    def _collect_llm_config(self) -> dict:
        return {
            "ctx_size": self.ctx_spin.value(),
            "gpu_layers": self.ngl_spin.value(),
            "ram_spillover": self.spillover_chk.isChecked(),
            "offload_kv": self.kv_gpu_chk.isChecked(),
            "vram_headroom_mb": self.headroom_spin.value(),
            "cpu_moe": self.cpu_moe_chk.isChecked(),
            "flash_attn": self.fa_combo.currentData(),
            "cache_type_k": self.ctk_combo.currentData(),
            "cache_type_v": self.ctv_combo.currentData(),
            "batch_size": self.batch_spin.value(),
            "ubatch_size": self.ubatch_spin.value(),
            "threads": self.threads_spin.value(),
            "threads_batch": self.threads_batch_spin.value(),
            "cpu_poll": int(self.poll_combo.currentData()),
            "parallel_slots": self.slots_spin.value(),
            "use_mmap": self.mmap_chk.isChecked(),
            "mlock": self.mlock_chk.isChecked(),
            "context_shift": self.ctx_shift_chk.isChecked(),
            "cont_batching": self.cont_batch_chk.isChecked(),
            "prompt_cache": self.prompt_cache_chk.isChecked(),
            "enable_mtp": self.mtp_chk.isChecked(),
            "mtp_draft_max": self.mtp_max_spin.value(),
            "enable_draft": self.draft_chk.isChecked(),
            "draft_model_path": self.draft_edit.text().strip(),
            "draft_max": self.draft_max_spin.value(),
            "reasoning_mode": self.reasoning_combo.currentData(),
            "reasoning_effort": self.effort_combo.currentData(),
            "reasoning_budget": self.budget_spin.value(),
            "sampler_preset": self.preset_combo.currentData(),
            "temperature": self.temp_spin.value(),
            "top_p": self.top_p_spin.value(),
            "top_k": self.top_k_spin.value(),
            "min_p": self.min_p_spin.value(),
            "repeat_penalty": self.rep_spin.value(),
            "repeat_last_n": self.rep_n_spin.value(),
            "presence_penalty": self.pres_spin.value(),
            "frequency_penalty": self.freq_spin.value(),
            "dry_multiplier": self.dry_mult_spin.value(),
            "dry_base": self.dry_base_spin.value(),
            "xtc_probability": self.xtc_prob_spin.value(),
            "xtc_threshold": self.xtc_thresh_spin.value(),
            "dynatemp_range": self.dynatemp_spin.value(),
            "typical_p": self.typical_spin.value(),
            "mirostat": int(self.mirostat_combo.currentData()),
            "max_tokens": self.max_tok_spin.value(),
            "seed": self.seed_spin.value(),
            "rope_scaling": self.rope_combo.currentData(),
            "rope_freq_base": self.rope_base.value(),
            "rope_freq_scale": self.rope_scale.value(),
            "yarn_ext_factor": self.yarn_ext_spin.value(),
            "chat_template": self.tpl_combo.currentData(),
            "mmproj_path": self.mmproj_edit.text().strip(),
            "system_prompt": self.sys_prompt_edit.toPlainText().strip(),
            "extra_args": self.extra_args_edit.text().strip()
        }

    def _reset_to_metadata_full(self):
        defaults = self.store.build_metadata_defaults(self.model_info)
        self._loading_ui = True
        self.ctx_spin.setValue(min(defaults["ctx_size"], self.ctx_spin.maximum()))
        self.ngl_spin.setValue(min(defaults["gpu_layers"], self.ngl_spin.maximum()))
        self.spillover_chk.setChecked(True)
        self.kv_gpu_chk.setChecked(True)
        self.headroom_spin.setValue(int(defaults.get("vram_headroom_mb", 1024)))
        self.cpu_moe_chk.setChecked(False)
        self.fa_combo.setCurrentIndex(0)
        self.ctk_combo.setCurrentIndex(0)
        self.ctv_combo.setCurrentIndex(0)
        self.batch_spin.setValue(defaults["batch_size"])
        self.ubatch_spin.setValue(defaults["ubatch_size"])
        self.threads_spin.setValue(0)
        self.threads_batch_spin.setValue(0)
        self.poll_combo.setCurrentIndex(0)
        self.slots_spin.setValue(1)
        self.mmap_chk.setChecked(True)
        self.mlock_chk.setChecked(False)
        self.ctx_shift_chk.setChecked(False)
        self.cont_batch_chk.setChecked(True)
        self.prompt_cache_chk.setChecked(False)
        self.mtp_chk.setChecked(bool(defaults.get("enable_mtp", False)))
        self.mtp_max_spin.setValue(3)
        self.draft_chk.setChecked(False)
        self.draft_edit.clear()
        self.draft_max_spin.setValue(4)
        self.reasoning_combo.setCurrentIndex(0)
        self.effort_combo.setCurrentIndex(0)
        self.budget_spin.setValue(4096)
        self.preset_combo.setCurrentIndex(0)
        self.temp_spin.setValue(defaults["temperature"])
        self.top_p_spin.setValue(defaults["top_p"])
        self.top_k_spin.setValue(defaults["top_k"])
        self.min_p_spin.setValue(defaults["min_p"])
        self.rep_spin.setValue(defaults["repeat_penalty"])
        self.rep_n_spin.setValue(64)
        self.pres_spin.setValue(0.0)
        self.freq_spin.setValue(0.0)
        self.dry_mult_spin.setValue(0.0)
        self.dry_base_spin.setValue(1.75)
        self.xtc_prob_spin.setValue(0.0)
        self.xtc_thresh_spin.setValue(0.10)
        self.dynatemp_spin.setValue(0.0)
        self.typical_spin.setValue(1.0)
        self.mirostat_combo.setCurrentIndex(0)
        self.max_tok_spin.setValue(0)
        self.seed_spin.setValue(-1)
        self.rope_combo.setCurrentIndex(0)
        self.rope_base.setValue(0.0)
        self.rope_scale.setValue(0.0)
        self.yarn_ext_spin.setValue(-1.0)
        self.tpl_combo.setCurrentIndex(0)
        self.extra_args_edit.clear()
        self.sys_prompt_edit.clear()
        self._loading_ui = False
        self._update_memory_bars()
        self._dirty = True
        self.flush_autosave()

    def _save_only(self):
        cfg = self._collect_llm_config()
        self._autosave_timer.stop()
        self.store.save_model_config(self.model_info["path"], cfg)
        self.store.set_selected_llm(self.model_info["path"])
        self._dirty = False
        self.save_state_lbl.setText(i18n.pick("✓ Kaydedildi", "✓ Saved"))

    def _save_and_load(self):
        cfg = self._collect_llm_config()
        self._autosave_timer.stop()
        self.store.save_model_config(self.model_info["path"], cfg)
        self.store.set_selected_llm(self.model_info["path"])
        self._dirty = False
        self.save_state_lbl.setText(i18n.pick("✓ Kaydedildi", "✓ Saved"))
        self.load_llm_requested.emit(self.model_info["path"], cfg, dict(self.model_info))


    def _build_identity_inspector_tab(self, m: dict) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(8, 8, 8, 8)
        vl.setSpacing(8)

        # 1. Mimari Anatomi Kartı
        ana_box = QFrame()
        ana_box.setProperty("class", "settings-group")
        ag = QGridLayout(ana_box)
        ag.setHorizontalSpacing(10)
        ag.setVerticalSpacing(5)

        role_s = i18n.pick(m.get("role_tr", "—"), m.get("role_en", "—"))
        param_s = str(m.get("params") or "—")
        if m.get("active_params_est"):
            param_s += f"  ({i18n.pick('Aktif', 'Active')}: {m['active_params_est']})"
        layer_s = str(m.get("block_count") or "—")
        if m.get("full_attn_layers") and m.get("linear_attn_layers"):
            layer_s += f" ({m['full_attn_layers']} Full / {m['linear_attn_layers']} Linear)"
        dim_parts = []
        if m.get("embedding_length"): dim_parts.append(f"H:{m['embedding_length']}")
        if m.get("ffn_length"): dim_parts.append(f"FFN:{m['ffn_length']}")
        if m.get("vocab_size"): dim_parts.append(f"Vocab:{m['vocab_size']:,}")

        self.id_kv_cost_lbl = QLabel("—")
        self.id_kv_cost_lbl.setProperty("role", "meter-device-name")

        rows = [
            (i18n.pick("Model Görevi:", "Model Role:"), role_s),
            (i18n.pick("Format / Quant:", "Format / Quant:"), f"{m.get('format', '—')}  •  {m.get('quant', '—')}"),
            (i18n.pick("Mimari:", "Architecture:"), (m.get("arch") or "—").upper()),
            (i18n.pick("Parametre:", "Parameters:"), param_s),
            (i18n.pick("Dikkat (Attention):", "Attention:"), m.get("attention_label") or "—"),
            (i18n.pick("Katmanlar:", "Layers:"), layer_s),
            (i18n.pick("Doğal Bağlam:", "Native Context:"), _format_ctx(m.get("context_window", 0))),
            (i18n.pick("Boyutlar:", "Dimensions:"), " • ".join(dim_parts) or "—"),
            ("RoPE / YaRN:", f"Base {int(m.get('rope_freq_base') or 0):,} • Scale {m.get('rope_scale', 1.0):g}" + (f" • {m.get('rope_scaling_type')}" if m.get("rope_scaling_type") else "")),
        ]
        for idx_r, (k_txt, v_txt) in enumerate(rows):
            kl = QLabel(k_txt); kl.setProperty("role", "model-meta")
            vl_lbl = QLabel(str(v_txt)); vl_lbl.setProperty("role", "meter-device-name"); vl_lbl.setWordWrap(True)
            ag.addWidget(kl, idx_r, 0)
            ag.addWidget(vl_lbl, idx_r, 1)
        kv_k = QLabel(i18n.pick("KV Maliyeti:", "KV Cost:")); kv_k.setProperty("role", "model-meta")
        ag.addWidget(kv_k, len(rows), 0)
        ag.addWidget(self.id_kv_cost_lbl, len(rows), 1)
        ag.setColumnStretch(1, 1)
        vl.addWidget(ana_box)

        # 2. Yetenek Kanıtları
        ev = m.get("cap_evidence") or {}
        if ev:
            ev_box = QFrame()
            ev_box.setProperty("class", "settings-group")
            el = QVBoxLayout(ev_box)
            el.setContentsMargins(10, 7, 10, 7)
            el.setSpacing(3)
            eh = QLabel(i18n.pick("✓ Tespit Edilen Yetenekler & Kanıtları", "✓ Detected Capabilities & Evidence"))
            eh.setProperty("role", "section-title")
            el.addWidget(eh)
            lbl_map = {
                "moe": "MoE", "mtp": "MTP", "yarn": "YaRN",
                "vision": i18n.pick("Görsel (Vision)", "Vision"),
                "audio": i18n.pick("Ses (Audio)", "Audio"),
                "thinking": i18n.pick("Düşünce (Reasoning)", "Reasoning"),
                "tools": i18n.pick("Araçlar (Tools)", "Tools"),
            }
            for ck, reason in ev.items():
                row_l = QLabel(f"• <b>{lbl_map.get(ck, ck.upper())}:</b> {reason}")
                row_l.setProperty("role", "model-meta")
                row_l.setWordWrap(True)
                el.addWidget(row_l)
            vl.addWidget(ev_box)

        # 3. Dosyadan Okunan Resmi Örnekleme Profili
        rec = m.get("recommended_sampling") or {}
        if rec:
            rec_box = QFrame()
            rec_box.setProperty("class", "bundle-file-row")
            rl = QHBoxLayout(rec_box)
            rl.setContentsMargins(10, 7, 10, 7)
            rl.setSpacing(8)
            r_lbl = QLabel(
                f"<b>{rec.get('source', 'Profile')}:</b> Temp {rec.get('temp')} • Top-P {rec.get('top_p')} • Top-K {rec.get('top_k')} • Min-P {rec.get('min_p')}"
            )
            r_lbl.setProperty("role", "model-meta")
            r_lbl.setWordWrap(True)
            b_app = QPushButton(i18n.pick("✨ Uygula", "✨ Apply"))
            b_app.setProperty("class", "mini-btn")
            b_app.clicked.connect(lambda _c, r=rec: self._apply_recommended_sampling(r))
            rl.addWidget(r_lbl, 1)
            rl.addWidget(b_app)
            vl.addWidget(rec_box)

        # 4. Etkileşimli Metadata Müfettişi (GGUF / CMF / SafeTensors / ONNX)
        kv = m.get("inspector_kv") or {}
        insp_box = QFrame()
        insp_box.setProperty("class", "settings-group")
        il = QVBoxLayout(insp_box)
        il.setContentsMargins(8, 8, 8, 8)
        il.setSpacing(6)

        ih = QHBoxLayout()
        ititle = QLabel(i18n.pick(f"🔬 Metadata Müfettişi ({len(kv)} alan)", f"🔬 Metadata Inspector ({len(kv)} fields)"))
        ititle.setProperty("role", "section-title")
        ih.addWidget(ititle, 1)
        f_edit = QLineEdit()
        f_edit.setFixedWidth(155)
        f_edit.setPlaceholderText(i18n.pick("Alan ara...", "Search key..."))
        ih.addWidget(f_edit)
        il.addLayout(ih)

        tbl = QTableWidget(len(kv), 2)
        tbl.setHorizontalHeaderLabels([i18n.pick("Anahtar", "Key"), i18n.pick("Değer", "Value")])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tbl.setFixedHeight(min(220, max(90, len(kv) * 24 + 30)))
        for r_i, (k_i, v_i) in enumerate(sorted(kv.items())):
            tbl.setItem(r_i, 0, QTableWidgetItem(str(k_i)))
            tbl.setItem(r_i, 1, QTableWidgetItem(str(v_i)))
        il.addWidget(tbl)

        def _filter_kv(q_txt: str):
            ql = q_txt.strip().lower()
            for r_i in range(tbl.rowCount()):
                k_t = tbl.item(r_i, 0).text().lower() if tbl.item(r_i, 0) else ""
                v_t = tbl.item(r_i, 1).text().lower() if tbl.item(r_i, 1) else ""
                tbl.setRowHidden(r_i, bool(ql) and (ql not in k_t and ql not in v_t))
        f_edit.textChanged.connect(_filter_kv)

        tpl_prev = m.get("chat_template_preview") or ""
        if tpl_prev:
            tpl_lbl = QLabel(i18n.pick("Gömülü Chat Şablonu / Bilgi:", "Embedded Chat Template / Info:"))
            tpl_lbl.setProperty("role", "model-meta")
            il.addWidget(tpl_lbl)
            tpl_box = QTextEdit()
            tpl_box.setObjectName("TerminalBox")
            tpl_box.setReadOnly(True)
            tpl_box.setFixedHeight(105)
            tpl_box.setPlainText(tpl_prev)
            il.addWidget(tpl_box)

        vl.addWidget(insp_box)
        vl.addStretch()
        return w

    def _apply_recommended_sampling(self, rec: dict):
        if not rec or not hasattr(self, "temp_spin"):
            return
        if "temp" in rec: self.temp_spin.setValue(float(rec["temp"]))
        if "top_p" in rec: self.top_p_spin.setValue(float(rec["top_p"]))
        if "min_p" in rec: self.min_p_spin.setValue(float(rec["min_p"]))
        if "top_k" in rec: self.top_k_spin.setValue(int(rec["top_k"]))
        self.save_state_lbl.setText(i18n.pick("✨ Resmi örnekleme uygulandı", "✨ Official sampling applied"))

    def _build_media_panel(self, m: dict):
        cat = m.get("category", "photo")
        alloc = self.config.get("hardware_allocation", {}).get(cat, {})
        hw = HardwareDetector.resolve_allocated_gpu(alloc)

        # ---- 1. Üst Paket Özeti & Format Rozetleri ----
        top_box = QFrame()
        top_box.setProperty("class", "settings-group")
        tl = QVBoxLayout(top_box)
        tl.setContentsMargins(10, 8, 10, 8)
        tl.setSpacing(5)

        name_lbl = QLabel(m["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        tl.addWidget(name_lbl)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(5)
        for fmt in (m.get("formats") or [m.get("format", "MODEL")]):
            lbl_t, cls_t, tip_t = _format_chip_spec(fmt)
            fc = QLabel(lbl_t)
            fc.setProperty("class", cls_t)
            fc.setToolTip(tip_t)
            chip_row.addWidget(fc)

        if m.get("family"):
            fam_c = QLabel(f"{m['family']} ({m.get('engine_hint', '')})")
            fam_c.setProperty("class", "badge")
            chip_row.addWidget(fam_c)

        if m.get("is_ready", True):
            rdy = QLabel(i18n.pick("✓ Hazır", "✓ Ready"))
            rdy.setProperty("class", "badge-live")
        else:
            rdy = QLabel(f"⚠ {m.get('missing_count', 0)} {i18n.pick('Eksik', 'Missing')}")
            rdy.setProperty("class", "cap-chip-audio")
        chip_row.addWidget(rdy)
        chip_row.addStretch()
        tl.addLayout(chip_row)

        prim = hw["primary"]
        v_txt = f"{prim['effective_vram_gb']:.1f} GB" if not prim.get("is_cpu") else f"RAM {hw['ram_total_gb']:.1f} GB"
        meta_lbl = QLabel(
            f"{m.get('file_count', 1)} {i18n.pick('dosya', 'files')}  •  {i18n.pick('Toplam', 'Total')}: {m.get('size', '—')}  •  "
            f"{i18n.pick('Donanım', 'Hardware')}: {hw['engine']} ({prim['name']} • {v_txt})"
        )
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        tl.addWidget(meta_lbl)

        folder_p = m.get("folder_path") or str(Path(m["path"]).parent)
        p_lbl = QLabel(folder_p)
        p_lbl.setProperty("role", "mono-path")
        p_lbl.setWordWrap(True)
        p_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tl.addWidget(p_lbl)
        self.body_layout.addWidget(top_box)

        # ---- 2. Kaydırılabilir İçerik: Klasördeki Dosyalar (EN) + Eksik Bileşenler & Varyasyonlar ----
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.setSpacing(8)

        # A) Eksik Bileşenler & Tamamlama Varyasyonları
        missing_list = m.get("missing_components") or []
        if missing_list:
            warn_box = QFrame()
            warn_box.setProperty("class", "missing-warn-card")
            wl = QVBoxLayout(warn_box)
            wl.setContentsMargins(10, 8, 10, 8)
            wl.setSpacing(7)

            wh = QHBoxLayout()
            w_title = QLabel(f"⚠ Missing Required Components ({len(missing_list)})")
            w_title.setProperty("role", "section-title")
            wh.addWidget(w_title, 1)
            wl.addLayout(wh)

            w_sub = QLabel(
                "This model folder is missing companion files required to run properly. "
                "Pick any variation below to download directly into this model folder (4x multi-connection):"
            )
            w_sub.setProperty("role", "model-meta")
            w_sub.setWordWrap(True)
            wl.addWidget(w_sub)

            for mc in missing_list:
                comp_card = QFrame()
                comp_card.setProperty("class", "bundle-file-row")
                cl = QVBoxLayout(comp_card)
                cl.setContentsMargins(8, 6, 8, 6)
                cl.setSpacing(4)

                ch = QHBoxLayout()
                rl = QLabel(f"✖ {mc['role_label']}")
                rl.setProperty("role", "meter-device-name")
                ch.addWidget(rl, 1)
                cl.addLayout(ch)

                dlbl = QLabel(mc.get("desc_en", ""))
                dlbl.setProperty("role", "model-meta")
                dlbl.setWordWrap(True)
                cl.addWidget(dlbl)

                for var in (mc.get("variations") or []):
                    vrow = QHBoxLayout()
                    vrow.setSpacing(6)
                    q_chip = QLabel(var.get("quant") or var.get("format", ""))
                    q_chip.setProperty("class", "cap-chip-tech")
                    vrow.addWidget(q_chip)

                    vlbl = QLabel(f"{var['label']}  ({var.get('size', '—')})")
                    vlbl.setProperty("role", "model-meta")
                    vlbl.setWordWrap(True)
                    vrow.addWidget(vlbl, 1)

                    dl_b = QPushButton(i18n.pick("⬇ İndir (4x)", "⬇ Download (4x)"))
                    dl_b.setProperty("class", "primary-btn")
                    dl_b.setFixedHeight(26)
                    dl_b.clicked.connect(
                        lambda _c, v=var, b=dl_b, fdir=folder_p, ccat=cat: self._trigger_companion_download(v, b, fdir, ccat)
                    )
                    vrow.addWidget(dl_b)
                    cl.addLayout(vrow)

                wl.addWidget(comp_card)

            il.addWidget(warn_box)

        # A2) Ana Dosyanın Derin Teknik Kimliği (CMF / SafeTensors / ONNX / GGUF)
        try:
            prim_meta = analyze_model_file(m["path"], category=cat)
            kv_p = prim_meta.get("inspector_kv") or {}
            tech_parts = [
                f"Quant: {prim_meta.get('quant', '—')}",
                f"{i18n.pick('Parametre', 'Params')}: {prim_meta.get('params', '—')}",
            ]
            if prim_meta.get("block_count"):
                tech_parts.append(f"{i18n.pick('Katman', 'Layers')}: {prim_meta['block_count']}")
            if prim_meta.get("context_window"):
                tech_parts.append(f"{i18n.pick('Bağlam', 'Context')}: {_format_ctx(prim_meta['context_window'])}")
            if prim_meta.get("arch"):
                tech_parts.append(f"{i18n.pick('Mimari', 'Arch')}: {prim_meta['arch'].upper()}")

            tech_box = QFrame()
            tech_box.setProperty("class", "settings-group")
            t_lay = QVBoxLayout(tech_box)
            t_lay.setContentsMargins(10, 8, 10, 8)
            t_lay.setSpacing(4)
            tt = QLabel(i18n.pick("🔬 Ana Dosya Teknik Kimliği", "🔬 Primary File Technical Identity"))
            tt.setProperty("role", "section-title")
            t_lay.addWidget(tt)
            tl_m = QLabel("  •  ".join(tech_parts))
            tl_m.setProperty("role", "model-meta")
            tl_m.setWordWrap(True)
            t_lay.addWidget(tl_m)

            pm_caps = prim_meta.get("capabilities") or {}
            p_chips = []
            if pm_caps.get("moe"): p_chips.append((pm_caps.get("moe_label") or "MoE", "cap-chip-tech"))
            if pm_caps.get("yarn"): p_chips.append(("YaRN", "cap-chip-tech"))
            if pm_caps.get("mtp"): p_chips.append(("MTP", "cap-chip-tech"))
            if pm_caps.get("vision"): p_chips.append((i18n.pick("👁 Görsel", "👁 Vision"), "cap-chip-vision"))
            if pm_caps.get("audio"): p_chips.append((i18n.pick("🎧 Ses", "🎧 Audio"), "cap-chip-audio"))
            if p_chips:
                pc_row = QHBoxLayout(); pc_row.setSpacing(5)
                for ptxt, pcls in p_chips:
                    plb = QLabel(ptxt); plb.setProperty("class", pcls); pc_row.addWidget(plb)
                pc_row.addStretch()
                t_lay.addLayout(pc_row)
            if kv_p:
                sample_kv = "  •  ".join(f"{k.split('.')[-1]}={v}" for k, v in list(kv_p.items())[:5])
                sk_l = QLabel(sample_kv)
                sk_l.setProperty("role", "model-meta")
                sk_l.setWordWrap(True)
                t_lay.addWidget(sk_l)
            il.addWidget(tech_box)
        except Exception:
            pass

        # B) Klasördeki Mevcut Dosyalar (İngilizce Rol & Açıklama)
        files_box = QFrame()
        files_box.setProperty("class", "settings-group")
        fl = QVBoxLayout(files_box)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(6)

        ftitle = QLabel(f"📁 Files in Model Folder ({len(m.get('files') or [])})")
        ftitle.setProperty("role", "section-title")
        fl.addWidget(ftitle)

        for f_item in (m.get("files") or []):
            frow = QFrame()
            frow.setProperty("class", "bundle-file-row")
            fv = QVBoxLayout(frow)
            fv.setContentsMargins(8, 6, 8, 6)
            fv.setSpacing(3)

            fh = QHBoxLayout()
            fh.setSpacing(5)
            fn_lbl = QLabel(f_item["filename"])
            fn_lbl.setProperty("role", "meter-device-name")
            fn_lbl.setWordWrap(True)
            fh.addWidget(fn_lbl, 1)

            fmt_t, fmt_cls, _ = _format_chip_spec(f_item.get("format", ""))
            f_chip = QLabel(fmt_t)
            f_chip.setProperty("class", fmt_cls)
            fh.addWidget(f_chip)

            sz_lbl = QLabel(f_item.get("size_str", ""))
            sz_lbl.setProperty("role", "model-meta")
            fh.addWidget(sz_lbl)
            fv.addLayout(fh)

            role_row = QHBoxLayout()
            role_row.setSpacing(6)
            rc = QLabel(f_item.get("role_label", "Model File"))
            rc.setProperty("class", "cap-chip-vision" if f_item.get("is_primary") else "badge")
            role_row.addWidget(rc)
            if f_item.get("quant") and f_item.get("quant") != f_item.get("format"):
                qc = QLabel(f_item["quant"])
                qc.setProperty("class", "cap-chip-tech")
                role_row.addWidget(qc)
            if f_item.get("compatible") is False:
                ic_c = QLabel(i18n.pick("⚠ Uyumsuz", "⚠ Incompatible"))
                ic_c.setProperty("class", "cap-chip-audio")
                role_row.addWidget(ic_c)
            role_row.addStretch()
            if f_item.get("is_primary"):
                use_q_btn = QPushButton(i18n.pick("▶ Bu Quant ile Aç", "▶ Open with Quant"))
                use_q_btn.setProperty("class", "mini-btn")
                use_q_btn.setToolTip(i18n.pick(f"Stüdyoda doğrudan bu quant dosyasını seç: {f_item['filename']}", f"Open this quant directly in Studio: {f_item['filename']}"))
                use_q_btn.clicked.connect(
                    lambda _c, c_cat=cat, fp_q=f_item["path"]: self.open_studio_requested.emit(c_cat, fp_q)
                )
                role_row.addWidget(use_q_btn)
            fv.addLayout(role_row)

            if f_item.get("compatible") is False and f_item.get("compat_reason"):
                inc_r = QLabel(f"⚠ {f_item['compat_reason']}")
                inc_r.setProperty("class", "lock-banner")
                inc_r.setWordWrap(True)
                fv.addWidget(inc_r)
            desc_lbl = QLabel(f_item.get("desc_en", ""))
            desc_lbl.setProperty("role", "model-meta")
            desc_lbl.setWordWrap(True)
            fv.addWidget(desc_lbl)
            fl.addWidget(frow)

        il.addWidget(files_box)

        # C) Canlı Hugging Face Deposu Ek Dosya / Varyasyon Tarayıcı
        hf_box = QFrame()
        hf_box.setProperty("class", "settings-group")
        hl_hf = QVBoxLayout(hf_box)
        hl_hf.setContentsMargins(10, 8, 10, 8)
        hl_hf.setSpacing(6)

        hf_top = QHBoxLayout()
        hf_t = QLabel("🤗 Hugging Face Companion Files")
        hf_t.setProperty("role", "section-title")
        hf_top.addWidget(hf_t, 1)

        self.scan_hf_btn = QPushButton(i18n.pick("🔍 HF'de Varyasyon Tara", "🔍 Scan HF Variants"))
        self.scan_hf_btn.setProperty("class", "mini-btn")
        self.scan_hf_btn.clicked.connect(lambda: self._scan_hf_companions(m))
        hf_top.addWidget(self.scan_hf_btn)
        hl_hf.addLayout(hf_top)

        self.hf_comp_status = QLabel("Scan the model's Hugging Face repo to find extra quants, VAE, encoders, or codecs.")
        self.hf_comp_status.setProperty("role", "model-meta")
        self.hf_comp_status.setWordWrap(True)
        hl_hf.addWidget(self.hf_comp_status)

        self.hf_comp_layout = QVBoxLayout()
        self.hf_comp_layout.setSpacing(4)
        hl_hf.addLayout(self.hf_comp_layout)
        il.addWidget(hf_box)
        il.addStretch()

        self.body_layout.addWidget(self._wrap_in_vscroll(inner), 1)

        # ---- 3. Alt Aksiyon Barı ----
        open_dir_btn = QPushButton(i18n.pick("📂 Klasörü Aç", "📂 Open Folder"))
        open_dir_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", folder_p]) if os.path.isdir(folder_p) else None)
        self.footer_layout.addWidget(open_dir_btn)

        self.goto_dl_btn = QPushButton(i18n.pick("⬇ İndirmeler →", "⬇ Downloads →"))
        self.goto_dl_btn.setVisible(False)
        self.goto_dl_btn.clicked.connect(self.open_downloads_requested.emit)
        self.footer_layout.addWidget(self.goto_dl_btn)

        self.footer_layout.addStretch()
        studio_names = {"music": i18n.pick("Müzik Studio", "Music Studio"), "photo": i18n.pick("Görsel Studio", "Photo Studio"), "video": i18n.pick("Video Studio", "Video Studio")}
        s_name = studio_names.get(cat, "Studio")
        open_btn = QPushButton(i18n.pick(f"{s_name}'da Aç →", f"Open in {s_name} →"))
        open_btn.setProperty("class", "primary-btn")
        open_btn.clicked.connect(lambda: self.open_studio_requested.emit(cat, m["path"]))
        self.footer_layout.addWidget(open_btn)
        self._loading_ui = False

    def _trigger_companion_download(self, var: dict, btn: QPushButton, target_folder: str, category: str):
        if self.download_manager is None:
            return
        fname = os.path.basename(var["rpath"])
        f_info = {
            "display_name": fname,
            "format": var.get("format", "SafeTensors"),
            "quant": var.get("quant", ""),
            "size_bytes": int(var.get("size_bytes") or 0),
            "parts": [{"rpath": var["rpath"], "size": int(var.get("size_bytes") or 0)}],
            "parts_count": 1,
        }
        self.download_manager.enqueue_download(var["repo_id"], category, f_info, custom_target_dir=target_folder)
        btn.setEnabled(False)
        btn.setText(i18n.pick("⏳ Kuyruğa Eklendi", "⏳ Queued"))
        if hasattr(self, "goto_dl_btn"):
            self.goto_dl_btn.setVisible(True)

    def _scan_hf_companions(self, m: dict):
        if not hasattr(self, "hf_comp_status"):
            return
        self.scan_hf_btn.setEnabled(False)
        self.hf_comp_status.setText("⏳ Scanning Hugging Face repository for companion files...")
        while self.hf_comp_layout.count():
            it = self.hf_comp_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        existing = {f["filename"] for f in (m.get("files") or [])}
        folder_p = m.get("folder_path") or str(Path(m["path"]).parent)
        self._companion_worker = HFBundleCompanionWorker(
            folder_path=folder_p,
            guessed_repo=m.get("guessed_repo", ""),
            search_hint=m.get("name", ""),
            existing_names=existing,
            parent=self
        )
        self._companion_worker.companions_ready.connect(self._on_hf_companions_ready, Qt.ConnectionType.QueuedConnection)
        self._companion_worker.start()

    @pyqtSlot(str, list, str)
    def _on_hf_companions_ready(self, folder_path: str, items: list, err: str):
        if not self.model_info or (self.model_info.get("folder_path") or str(Path(self.model_info["path"]).parent)) != folder_path:
            return
        if hasattr(self, "scan_hf_btn"):
            self.scan_hf_btn.setEnabled(True)
        if err:
            self.hf_comp_status.setText(f"⚠ Scan failed: {err}")
            return
        if not items:
            self.hf_comp_status.setText("No additional downloadable files found on Hugging Face for this repo.")
            return

        cat = self.model_info.get("category", "photo")
        self.hf_comp_status.setText(f"Found {len(items)} available files / variations on Hugging Face:")
        for var in items[:15]:
            row_f = QFrame()
            row_f.setProperty("class", "bundle-file-row")
            rh = QHBoxLayout(row_f)
            rh.setContentsMargins(6, 4, 6, 4)
            rh.setSpacing(5)
            qc = QLabel(var.get("quant") or var.get("format", ""))
            qc.setProperty("class", "cap-chip-tech")
            rh.addWidget(qc)
            lb = QLabel(f"{var['label']} ({var.get('size', '—')})")
            lb.setProperty("role", "model-meta")
            lb.setWordWrap(True)
            rh.addWidget(lb, 1)
            dl_b = QPushButton("⬇ 4x")
            dl_b.setProperty("class", "primary-btn")
            dl_b.setFixedHeight(24)
            dl_b.clicked.connect(
                lambda _c, v=var, b=dl_b, fdir=folder_path, ccat=cat: self._trigger_companion_download(v, b, fdir, ccat)
            )
            rh.addWidget(dl_b)
            self.hf_comp_layout.addWidget(row_f)

