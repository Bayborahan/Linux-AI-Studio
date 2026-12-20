import os
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QComboBox, QSpinBox, QDoubleSpinBox, QTabWidget,
    QFileDialog, QSizePolicy, QScrollArea
)
from PyQt6.QtCore import Qt, pyqtSignal
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.hardware_detector import HardwareDetector
from core.music.library import inspect_music_bundle, ENGINE_SPEC_META
from core.component_pool import find_compatible_disk_components
from ui.widgets.music.icons import load_svg_icon


class MusicModelDropdownPanel(QFrame):
    """
    Sağdan kayarak açılan 2 sekmeli Müzik Model & Sentez Çekmecesi:
      1) Model & Paket: Paket -> Ana Sentezleyici Quant -> Beste LLM Quant -> VAE/Codec -> LoRA
      2) Donanım & Sentez: Hızlandırıcı (Vulkan/CUDA/CPU) + DiT Sentez GPU + Beste LLM GPU
         (Ayarlar -> Donanım Dağıtımı ile çift yönlü canlı senkron!) + Süre, Adım, Seed, BPM, Ton, Batch, VRAM Profili
    """
    config_changed = pyqtSignal()
    hardware_alloc_changed = pyqtSignal(dict)  # {"engine": str, "primary_gpu": str, "secondary_gpu": str}
    preload_requested = pyqtSignal()
    close_requested = pyqtSignal()
    refresh_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "settings-drawer")
        self.config = ConfigManager()
        self._all_raw_bundles = []
        self._bundles = []
        self._inspected_list = []
        self._current_bundle = None
        self._current_inspected = None
        self._loading = False
        self._init_ui()
        i18n.language_changed.connect(self.retranslate_ui)
        self.sync_hardware_from_config()
        self.retranslate_ui()

    @staticmethod
    def _wrap_scroll(w: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sc.setWidget(w)
        return sc

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        self.t_lbl = QLabel("🎛 Model & Sentez Ayarları")
        self.t_lbl.setProperty("role", "section-title")
        hdr.addWidget(self.t_lbl, 1)

        ref_btn = QPushButton()
        ref_btn.setProperty("class", "music-icon-btn")
        ref_btn.setFixedSize(28, 28)
        ref_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 14))
        ref_btn.setToolTip("Model klasörünü yeniden tara")
        ref_btn.clicked.connect(self.refresh_requested.emit)
        hdr.addWidget(ref_btn)

        close_btn = QPushButton()
        close_btn.setProperty("class", "music-icon-btn")
        close_btn.setFixedSize(28, 28)
        close_btn.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 14))
        close_btn.setToolTip("Paneli Kapat")
        close_btn.clicked.connect(self.close_requested.emit)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self.tabs = QTabWidget()
        self.tabs.setProperty("class", "drawer-tabs")

        # ==================== SEKME 1: Model && Paket ====================
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(8, 8, 8, 8)
        l1.setSpacing(7)

        l1.addWidget(QLabel("📦 Müzik Model Paketi (Klasör):"))
        self.bundle_combo = QComboBox()
        self.bundle_combo.currentIndexChanged.connect(self._on_bundle_changed)
        l1.addWidget(self.bundle_combo)

        l1.addWidget(QLabel("🎵 Ana Sentezleyici Quant (DiT / Turbo / CMF):"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_quant_or_component_changed)
        l1.addWidget(self.model_combo)

        l1.addWidget(QLabel("◆ Prompt & Beste LLM Quant (0.6B / 1.7B / 4B):"))
        self.lm_combo = QComboBox()
        self.lm_combo.currentIndexChanged.connect(self._on_quant_or_component_changed)
        l1.addWidget(self.lm_combo)

        l1.addWidget(QLabel("🎚 VAE / Audio Codec Dosyası:"))
        self.codec_combo = QComboBox()
        self.codec_combo.currentIndexChanged.connect(self._on_quant_or_component_changed)
        l1.addWidget(self.codec_combo)

        l1.addWidget(QLabel("✨ Müzik & Enstrüman LoRA Eklentisi:"))
        lora_row = QHBoxLayout()
        lora_row.setSpacing(5)
        self.lora_combo = QComboBox()
        self.lora_combo.addItem("LoRA Yok (Standart Ton)", "")
        self.lora_weight = QDoubleSpinBox()
        self.lora_weight.setRange(0.0, 2.0)
        self.lora_weight.setSingleStep(0.05)
        self.lora_weight.setValue(0.85)
        self.lora_weight.setFixedWidth(66)
        self.lora_browse_btn = QPushButton("Seç")
        self.lora_browse_btn.setFixedWidth(46)
        self.lora_browse_btn.clicked.connect(self._browse_lora)
        lora_row.addWidget(self.lora_combo, 1)
        lora_row.addWidget(self.lora_weight)
        lora_row.addWidget(self.lora_browse_btn)
        l1.addLayout(lora_row)

        eng_row = QHBoxLayout()
        eng_row.addWidget(QLabel("Müzik Motoru:"))
        self.engine_override_combo = QComboBox()
        self.engine_override_combo.addItem("Otomatik (Paketten Algıla)", "auto")
        self.engine_override_combo.addItem("ACE Music V1 Flash", "ace_music")
        self.engine_override_combo.addItem("ACE-Step 1.5", "ace_step")
        self.engine_override_combo.addItem("YuE 2", "yue2")
        self.engine_override_combo.addItem("HeartMuLa / audio.cpp", "heartmula")
        self.engine_override_combo.addItem("LeVo 2", "levo2")
        self.engine_override_combo.addItem("MiniMax Music 3", "minimax_music")
        self.engine_override_combo.addItem("Cortiq CMF", "cortiq")
        eng_row.addWidget(self.engine_override_combo, 1)
        l1.addLayout(eng_row)

        self.preload_btn = QPushButton("⚡ Paketi Bellekte Hazır Tut (Ön-Yükle)")
        self.preload_btn.setProperty("class", "music-preload-btn")
        self.preload_btn.setFixedHeight(33)
        self.preload_btn.clicked.connect(self.preload_requested.emit)
        l1.addWidget(self.preload_btn)

        self.pkg_card = QFrame()
        self.pkg_card.setProperty("class", "bundle-file-row")
        pl = QVBoxLayout(self.pkg_card)
        pl.setContentsMargins(10, 7, 10, 7)
        pl.setSpacing(3)
        self.pkg_title_lbl = QLabel("◆ Paket: —")
        self.pkg_title_lbl.setProperty("role", "meter-device-name")
        self.pkg_title_lbl.setWordWrap(True)
        self.pkg_status_lbl = QLabel("Durum: Model seçin")
        self.pkg_status_lbl.setProperty("role", "llm-model-ready")
        self.pkg_status_lbl.setWordWrap(True)
        self.pkg_spec_lbl = QLabel("Maks Süre: — • Min VRAM: —")
        self.pkg_spec_lbl.setProperty("role", "model-meta")
        self.pkg_spec_lbl.setWordWrap(True)
        pl.addWidget(self.pkg_title_lbl)
        pl.addWidget(self.pkg_status_lbl)
        pl.addWidget(self.pkg_spec_lbl)
        l1.addWidget(self.pkg_card)
        l1.addStretch()

        self.tabs.addTab(self._wrap_scroll(t1), "Model && Paket")

        # ==================== SEKME 2: Donanım && Sentez ====================
        t2 = QWidget()
        g2 = QGridLayout(t2)
        g2.setContentsMargins(8, 8, 8, 8)
        g2.setHorizontalSpacing(8)
        g2.setVerticalSpacing(8)

        hw = HardwareDetector.get_system_summary()
        gpus = hw.get("gpus") or []

        # 0) Hızlandırıcı Backend (Vulkan / CUDA / CPU) — Ayarlar -> Donanım Dağıtımı ile senkron!
        self.backend_combo = QComboBox()
        self.backend_combo.addItem("Vulkan (Evrensel GPU)", "Vulkan")
        self.backend_combo.addItem("CUDA (NVIDIA)", "CUDA")
        self.backend_combo.addItem("CPU (İşlemci)", "CPU")

        # 1) DiT Sentez GPU (Ayarlar'daki primary_gpu ile birebir senkron)
        self.dit_gpu_combo = QComboBox()
        self.dit_gpu_combo.addItem("Otomatik (Birincil GPU)", "auto")
        if len(gpus) >= 2:
            self.dit_gpu_combo.addItem("Tüm GPU'lar Birleşik (Multi-GPU)", "multi_gpu")
        for idx, g_str in enumerate(gpus):
            self.dit_gpu_combo.addItem(f"GPU {idx}: {g_str}", f"gpu_{idx}")
        self.dit_gpu_combo.addItem("Yalnızca CPU", "cpu")

        # 2) Beste LLM GPU (Ayarlar'daki secondary_gpu ile birebir senkron)
        self.lm_gpu_combo = QComboBox()
        self.lm_gpu_combo.addItem("Birincil GPU ile Aynı", "none")
        for idx, g_str in enumerate(gpus):
            self.lm_gpu_combo.addItem(f"GPU {idx}: {g_str}", f"gpu_{idx}")
        self.lm_gpu_combo.addItem("Sistem RAM / CPU", "cpu")

        g2.addWidget(QLabel("Hızlandırıcı:"), 0, 0)
        g2.addWidget(self.backend_combo, 0, 1)

        g2.addWidget(QLabel("DiT Sentez GPU:"), 1, 0)
        g2.addWidget(self.dit_gpu_combo, 1, 1)

        g2.addWidget(QLabel("Beste LLM GPU:"), 2, 0)
        g2.addWidget(self.lm_gpu_combo, 2, 1)

        sync_note = QLabel("⇄ Donanım seçimleri Ayarlar → Donanım Dağıtımı ile canlı senkronizedir.")
        sync_note.setProperty("role", "model-meta")
        sync_note.setWordWrap(True)
        g2.addWidget(sync_note, 3, 0, 1, 2)

        g2.addWidget(QLabel("DiT Adım:"), 4, 0)
        self.steps_spin = QSpinBox()
        self.steps_spin.setRange(1, 100)
        self.steps_spin.setValue(8)
        g2.addWidget(self.steps_spin, 4, 1)

        g2.addWidget(QLabel("Varyasyon (Batch):"), 5, 0)
        self.batch_combo = QComboBox()
        self.batch_combo.addItem("1 Parça (Tek Çekim)", 1)
        self.batch_combo.addItem("2 Varyasyon (Suno A/B)", 2)
        self.batch_combo.addItem("4 Varyasyon (Stüdyo)", 4)
        g2.addWidget(self.batch_combo, 5, 1)

        g2.addWidget(QLabel("VRAM Profili:"), 6, 0)
        self.vram_combo = QComboBox()
        self.vram_combo.addItem("Otomatik (En Hızlı — Önerilen)", "auto")
        self.vram_combo.addItem("Düşük VRAM (8 GB Altı • Chunked)", "low")
        self.vram_combo.addItem("Tam Performans (16+ GB)", "high")
        g2.addWidget(self.vram_combo, 6, 1)

        self.timesig_lbl = QLabel("Ölçü (Time Sig):")
        g2.addWidget(self.timesig_lbl, 7, 0)
        self.timesig_combo = QComboBox()
        self.timesig_combo.addItem("Otomatik (Modelin Kararı)", "")
        for ts_v in ("4/4", "3/4", "6/8", "2/4"):
            self.timesig_combo.addItem(ts_v, ts_v)
        g2.addWidget(self.timesig_combo, 7, 1)

        self.lm_seed_lbl = QLabel("Beste Seed (LM):")
        g2.addWidget(self.lm_seed_lbl, 8, 0)
        self.lm_seed_spin = QSpinBox()
        self.lm_seed_spin.setRange(-1, 2_000_000_000)
        self.lm_seed_spin.setValue(-1)
        self.lm_seed_spin.setSpecialValueText("Ana Seed ile Aynı")
        self.lm_seed_spin.setToolTip(
            "Çift Seed Ayrımı: Beste LLM (melodi/yapı) için ayrı seed kilidi.\n"
            "Beğendiğiniz melodiyi koruyup sadece ses dokusu/miksi yenilemek için Beste Seed'i sabit tutup Ana Seed'i değiştirin."
        )
        g2.addWidget(self.lm_seed_spin, 8, 1)

        g2.setRowStretch(9, 1)
        g2.setColumnStretch(1, 1)
        self.tabs.addTab(self._wrap_scroll(t2), "Donanım && Sentez")

        root.addWidget(self.tabs, 1)

        # Donanım seçicileri hem config['hardware_allocation']['music']'i günceller hem sinyal yayar
        for hw_cb in (self.backend_combo, self.dit_gpu_combo, self.lm_gpu_combo):
            hw_cb.currentIndexChanged.connect(self._on_hardware_ui_changed)

        self.engine_override_combo.currentIndexChanged.connect(self._on_engine_override_changed)
        for cb in (self.lora_combo, self.batch_combo, self.vram_combo, self.timesig_combo):
            cb.currentIndexChanged.connect(self._emit_cfg_changed)
        for sp in (self.lora_weight, self.steps_spin, self.lm_seed_spin):
            sp.valueChanged.connect(self._emit_cfg_changed)

    def _on_engine_override_changed(self):
        self._emit_cfg_changed()

    def retranslate_ui(self):
        self.t_lbl.setText(i18n.pick("🎛 Model & Sentez Ayarları", "🎛 Music Model & Synthesis"))
        self.tabs.setTabText(0, i18n.pick("Model && Paket", "Model && Package"))
        self.tabs.setTabText(1, i18n.pick("Donanım && Sentez", "Hardware && Synthesis"))

    def _emit_cfg_changed(self):
        if not self._loading:
            self.config_changed.emit()

    def _on_hardware_ui_changed(self):
        if self._loading:
            return
        hw_music = {
            "engine": self.backend_combo.currentData() or "Vulkan",
            "primary_gpu": self.dit_gpu_combo.currentData() or "auto",
            "secondary_gpu": self.lm_gpu_combo.currentData() or "none",
        }
        alloc = dict(self.config.get("hardware_allocation", {}) or {})
        alloc["music"] = hw_music
        self.config.set("hardware_allocation", alloc)
        self.hardware_alloc_changed.emit(hw_music)
        self.config_changed.emit()

    def sync_hardware_from_config(self):
        """Ayarlar -> Donanım Dağıtımı'ndaki 'music' ayarını bu panele canlı yansıtır."""
        m_alloc = (self.config.get("hardware_allocation", {}) or {}).get("music", {}) or {}
        self._loading = True
        for cb in (self.backend_combo, self.dit_gpu_combo, self.lm_gpu_combo):
            cb.blockSignals(True)

        eng = str(m_alloc.get("engine") or "Vulkan")
        i_e = self.backend_combo.findData(eng)
        if i_e < 0:
            for idx in range(self.backend_combo.count()):
                if str(self.backend_combo.itemData(idx)).lower() == eng.lower():
                    i_e = idx
                    break
        if i_e >= 0:
            self.backend_combo.setCurrentIndex(i_e)

        pg = m_alloc.get("primary_gpu", "auto")
        if (i_p := self.dit_gpu_combo.findData(pg)) >= 0:
            self.dit_gpu_combo.setCurrentIndex(i_p)

        sg = m_alloc.get("secondary_gpu", "none")
        if sg == "auto":
            sg = "none"
        if (i_s := self.lm_gpu_combo.findData(sg)) >= 0:
            self.lm_gpu_combo.setCurrentIndex(i_s)

        for cb in (self.backend_combo, self.dit_gpu_combo, self.lm_gpu_combo):
            cb.blockSignals(False)
        self._loading = False

    def set_bundles(self, bundles: list, preferred_path: str = ""):
        self._loading = True
        self._all_raw_bundles = list(bundles or [])
        runnable_bundles = []
        runnable_ins = []
        comp_only_count = 0
        for b in self._all_raw_bundles:
            ins = inspect_music_bundle(b)
            if ins.get("has_main_model") and ins.get("main_files"):
                runnable_bundles.append(b)
                runnable_ins.append(ins)
            else:
                comp_only_count += 1

        self._bundles = runnable_bundles
        self._inspected_list = runnable_ins
        self.bundle_combo.blockSignals(True)
        self.bundle_combo.clear()

        target_bundle_idx = 0
        for idx, (b, ins) in enumerate(zip(self._bundles, self._inspected_list)):
            q_cnt = len(ins["main_files"])
            self.bundle_combo.addItem(f"📦 {b['name']}  ({ins['engine_label']} • {q_cnt} quant)", b.get("folder_path") or b["path"])
            if preferred_path:
                if b["path"] == preferred_path or any(mf["path"] == preferred_path for mf in ins["main_files"]):
                    target_bundle_idx = idx

        if self.bundle_combo.count() == 0:
            if comp_only_count > 0:
                self.bundle_combo.addItem(
                    i18n.pick(
                        f"— (Ana müzik modeli yok; {comp_only_count} tekil bileşen paketi havuzda)",
                        f"— (No primary music model; {comp_only_count} standalone component packs in pool)",
                    ),
                    "",
                )
            else:
                self.bundle_combo.addItem(i18n.pick("— (Müzik model paketi bulunamadı)", "— (No music model bundle found)"), "")
        else:
            self.bundle_combo.setCurrentIndex(target_bundle_idx)
        self.bundle_combo.blockSignals(False)
        self._loading = False
        self._on_bundle_changed(preferred_quant_path=preferred_path)

    def select_model_path(self, model_path: str):
        for idx, (b, ins) in enumerate(zip(self._bundles, self._inspected_list)):
            if b["path"] == model_path or any(mf["path"] == model_path for mf in ins["main_files"]):
                self.bundle_combo.setCurrentIndex(idx)
                i = self.model_combo.findData(model_path)
                if i >= 0:
                    self.model_combo.setCurrentIndex(i)
                return

    def _on_bundle_changed(self, _idx: int = 0, preferred_quant_path: str = ""):
        idx = self.bundle_combo.currentIndex()
        self._current_bundle = self._bundles[idx] if (0 <= idx < len(self._bundles)) else None
        self._current_inspected = self._inspected_list[idx] if (0 <= idx < len(self._inspected_list)) else None

        self._loading = True
        for cb in (self.model_combo, self.lm_combo, self.codec_combo, self.lora_combo):
            cb.blockSignals(True)
            cb.clear()
        self.lora_combo.addItem("LoRA Yok (Standart Ton)", "")

        if not self._current_inspected:
            self.model_combo.addItem("— (Paket seçilmedi)", "")
            self.lm_combo.addItem("—", "")
            self.codec_combo.addItem("—", "")
            self.pkg_title_lbl.setText("◆ Paket: Kurulu müzik modeli bulunamadı")
            self.pkg_status_lbl.setText("Modeller veya Hugging Face sekmesinden müzik modeli ekleyin.")
            self.pkg_spec_lbl.setText("Desteklenenler: ACE-Step 1.5, YuE 2, HeartMuLa, LeVo 2, MiniMax 3, Cortiq CMF")
        else:
            ins = self._current_inspected
            if ins["main_files"]:
                for mf in ins["main_files"]:
                    q = mf.get("quant") or mf.get("format") or ""
                    self.model_combo.addItem(f"[{q}] {mf['filename']} ({mf['size_str']})", mf["path"])
                if preferred_quant_path:
                    qi = self.model_combo.findData(preferred_quant_path)
                    if qi >= 0:
                        self.model_combo.setCurrentIndex(qi)
            else:
                self.model_combo.addItem(i18n.pick("⚠ Ana Müzik Modeli Eksik!", "⚠ Missing Primary Music Model!"), "")

            def _fill_mcompat(cb, items_list, fb_lbl: str, pool_role: str = ""):
                local_ok = [x for x in (items_list or []) if x.get("compatible", True)]
                local_bad = [x for x in (items_list or []) if not x.get("compatible", True)]
                local_ok.sort(key=lambda x: x.get("filename", "").lower())
                local_bad.sort(key=lambda x: x.get("filename", "").lower())

                seen_paths = set()
                first_ok = -1

                for fo in local_ok:
                    i_f = cb.count()
                    cb.addItem(f"✓ [{fo.get('quant') or ''}] {fo['filename']} ({fo['size_str']})", fo["path"])
                    seen_paths.add(os.path.realpath(fo["path"]) if fo.get("path") else "")
                    if first_ok < 0:
                        first_ok = i_f

                if pool_role and self._current_bundle and self._all_raw_bundles:
                    for pm in find_compatible_disk_components(self._current_bundle, pool_role, self._all_raw_bundles):
                        pp = pm.get("path") or ""
                        rp = pm.get("real_path") or (os.path.realpath(pp) if pp else "")
                        if not pp or rp in seen_paths:
                            continue
                        seen_paths.add(rp)
                        src_b = pm.get("source_bundle") or ""
                        i_f = cb.count()
                        cb.addItem(
                            f"🌐 [{i18n.pick('Havuz', 'Pool')} • {src_b}] [{pm.get('quant') or ''}] {pm['filename']} ({pm.get('size_str', '')})",
                            pp,
                        )
                        if first_ok < 0:
                            first_ok = i_f

                for fo in local_bad:
                    pref = i18n.pick("⚠ [Uyumsuz]", "⚠ [Incompatible]")
                    i_f = cb.count()
                    cb.addItem(f"{pref} [{fo.get('quant') or ''}] {fo['filename']} ({fo['size_str']})", fo["path"])
                    if fo.get("compat_reason"):
                        cb.setItemData(i_f, fo["compat_reason"], Qt.ItemDataRole.ToolTipRole)

                cb.addItem(fb_lbl, "")
                cb.setCurrentIndex(first_ok if first_ok >= 0 else (cb.count() - 1))

            _fill_mcompat(self.lm_combo, ins["lm_files"], i18n.pick("LLM Yok (Doğrudan Sentez)", "No LLM (Direct Synth)"), pool_role="music_lm")
            _fill_mcompat(self.codec_combo, ins["codec_files"], i18n.pick("Dahili / Otomatik", "Built-in / Auto"), pool_role="audio_codec")

            for lr in ins["lora_files"]:
                self.lora_combo.addItem(f"✨ {lr['filename']} ({lr['size_str']})", lr["path"])

            if ins.get("default_steps"):
                self.steps_spin.blockSignals(True)
                self.steps_spin.setValue(int(ins["default_steps"]))
                self.steps_spin.blockSignals(False)
            self._refresh_pkg_card_text()

        for cb in (self.model_combo, self.lm_combo, self.codec_combo, self.lora_combo):
            cb.blockSignals(False)
        self._loading = False
        self._emit_cfg_changed()

    def _on_quant_or_component_changed(self):
        if self._current_inspected and self._current_inspected.get("engine_key") == "ace_step":
            cur_p = str(self.model_combo.currentData() or "").lower()
            target_st = 16 if "sftturbo" in cur_p else (8 if "turbo" in cur_p else 50)
            self.steps_spin.blockSignals(True)
            self.steps_spin.setValue(target_st)
            self.steps_spin.blockSignals(False)
        self._refresh_pkg_card_text()
        self._emit_cfg_changed()

    def _refresh_pkg_card_text(self):
        if not self._current_inspected:
            return
        ins = self._current_inspected
        cur_p = self.model_combo.currentData() or ""
        cur_mf = next((f for f in ins["main_files"] if f["path"] == cur_p), ins["main_files"][0] if ins["main_files"] else {})
        enc_cnt = len(ins.get("encoder_files") or [])

        self.pkg_title_lbl.setText(f"◆ Paket: {ins['bundle_name']} ({ins['engine_label']})")
        using_pool = any(cb.currentText().startswith("🌐") for cb in (self.lm_combo, self.codec_combo))
        if ins["is_ready"]:
            pool_tag = i18n.pick(" • 🌐 Ortak Havuz Aktif", " • 🌐 Shared Pool Active") if using_pool else ""
            self.pkg_status_lbl.setText(
                f"✓ Hazır ({len(ins['main_files'])} Ana Quant • {len(ins['lm_files'])} LLM • {len(ins['codec_files'])} VAE/Codec • {enc_cnt} Encoder){pool_tag}"
            )
        elif using_pool:
            self.pkg_status_lbl.setText(
                i18n.pick(
                    f"🌐 Ortak Havuzdan Tamamlandı ({ins['missing_count']} yerel eksik havuzla karşılandı)",
                    f"🌐 Completed from Shared Pool ({ins['missing_count']} local missing filled from pool)",
                )
            )
        else:
            self.pkg_status_lbl.setText(f"⚠ {ins['missing_count']} Eksik Bileşen — Modeller sekmesinden tamamlayın")
        self.pkg_spec_lbl.setText(
            f"Aktif Quant: {cur_mf.get('filename', '—')} ({cur_mf.get('size_str', '—')})\n"
            f"⏱ Maks Süre: {ins['max_sec']} sn • Min VRAM: ~{ins['min_vram_gb']} GB"
        )

    def _browse_lora(self):
        start = (self._current_inspected.get("folder_path") if self._current_inspected else "") or os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, "Müzik LoRA Dosyası Seç", start, "Weights (*.safetensors *.gguf *.pt);;All (*)")
        if fp:
            self.lora_combo.addItem(f"✨ {Path(fp).name}", fp)
            self.lora_combo.setCurrentIndex(self.lora_combo.count() - 1)

    def apply_saved_config(self, cfg: dict):
        self._loading = True
        for cb, k in [
            (self.engine_override_combo, "engine"),
            (self.model_combo, "model_path"),
            (self.lm_combo, "lm_path"),
            (self.codec_combo, "codec_path"),
            (self.lora_combo, "lora_path"),
            (self.batch_combo, "batch_count"),
            (self.vram_combo, "vram_profile"),
            (self.timesig_combo, "timesignature"),
        ]:
            if k in cfg:
                i = cb.findData(cfg[k])
                if i >= 0:
                    cb.setCurrentIndex(i)
        if "lora_weight" in cfg:
            self.lora_weight.setValue(float(cfg["lora_weight"]))
        if "steps" in cfg:
            self.steps_spin.setValue(int(cfg["steps"]))
        if "lm_seed" in cfg and hasattr(self, "lm_seed_spin"):
            self.lm_seed_spin.setValue(int(cfg["lm_seed"] if cfg["lm_seed"] is not None else -1))
        self._loading = False
        self.sync_hardware_from_config()
        self._refresh_pkg_card_text()

    def collect_config(self) -> dict:
        if not self._current_inspected or not self._current_bundle:
            return {
                "engine": "auto",
                "engine_type": "ace_step",
                "backend": (self.backend_combo.currentData() or "Vulkan").lower(),
                "model_path": "",
                "steps": self.steps_spin.value(),
            }

        ins = self._current_inspected
        b = self._current_bundle
        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in ins["main_files"] if f["path"] == mpath), ins["main_files"][0] if ins["main_files"] else {})

        ov_eng = self.engine_override_combo.currentData()
        resolved_eng = ins.get("engine_key", "ace_step") if (not ov_eng or ov_eng == "auto") else ov_eng

        encs = ins.get("encoder_files") or []
        chosen_encs = []
        if encs:
            q8 = [e for e in encs if "q8" in e["filename"].lower()]
            chosen_encs = [q8[0]["path"]] if q8 else [encs[0]["path"]]

        return {
            "engine": ov_eng or "auto",
            "engine_type": resolved_eng,
            "backend": (self.backend_combo.currentData() or "Vulkan").lower(),
            "bundle_name": b.get("name", ""),
            "folder_path": ins.get("folder_path", ""),
            "format": cur_mf.get("format", ""),
            "model_path": mpath,
            "lm_path": self.lm_combo.currentData() or "",
            "codec_path": self.codec_combo.currentData() or "",
            "encoder_paths": chosen_encs,
            "lora_path": self.lora_combo.currentData() or "",
            "lora_weight": self.lora_weight.value(),
            "lm_gpu": self.lm_gpu_combo.currentData() or "none",
            "dit_gpu": self.dit_gpu_combo.currentData() or "auto",
            "steps": self.steps_spin.value(),
            "batch_count": int(self.batch_combo.currentData() or 1),
            "vram_profile": self.vram_combo.currentData() or "auto",
            "timesignature": self.timesig_combo.currentData() or "",
            "lm_seed": self.lm_seed_spin.value() if (hasattr(self, "lm_seed_spin") and self.lm_seed_spin.isEnabled()) else -1,
        }

    def summary_pill_text(self) -> str:
        if not self._current_inspected or not self._current_bundle:
            return i18n.pick("Model Seçilmedi", "No Model Selected")
        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in self._current_inspected["main_files"] if f["path"] == mpath), {})
        q = cur_mf.get("quant") or cur_mf.get("format") or ""
        bk = self.backend_combo.currentData() or "Vulkan"
        name = self._current_bundle["name"]
        if len(name) > 18:
            name = name[:15] + "..."
        return f"{name} [{q} • {bk}]"
