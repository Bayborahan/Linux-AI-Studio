import os
import random
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QTabWidget,
    QFileDialog, QSizePolicy, QScrollArea
)
from PyQt6.QtCore import Qt, pyqtSignal
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.hardware_detector import HardwareDetector
from core.video.library import inspect_video_bundle, detect_video_preset_key, VIDEO_FAMILY_PRESETS
from core.component_pool import find_compatible_disk_components
from ui.widgets.music.icons import load_svg_icon


class VideoModelDrawerPanel(QFrame):
    """
    Müzik ve Görsel Studio ile birebir aynı yapıda sağdan kayan 2 sekmeli Video Model Çekmecesi:
      1) Model & Paket: Paket -> Ana Video DiT -> High-Noise DiT (Wan 2.2 MoE) -> Text Encoder -> Video VAE
         -> CLIP Vision (I2V) -> Audio VAE (LTX-2/S2V) -> LoRA -> Video Motoru
      2) Donanım & Sentez: Hızlandırıcı (Vulkan/CUDA/CPU) -> Video DiT GPU -> Text/VAE GPU (Ayarlar senkron!)
         + İdeal Preset, Adım, CFG, Flow-Shift, Örnekleyici, Seed, MoE Boundary, VRAM & Temporal Tiling
    """
    config_changed = pyqtSignal()
    hardware_alloc_changed = pyqtSignal(dict)
    preset_applied = pyqtSignal(dict)
    close_requested = pyqtSignal()
    refresh_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "settings-drawer")
        self.config = ConfigManager()
        self._all_raw_bundles = []
        self._bundles = []
        self._inspected = []
        self._cur_bundle = None
        self._cur_ins = None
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
        self.t_lbl = QLabel("🎬 Video Model & Sentez")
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

        l1.addWidget(QLabel("📦 Video Model Paketi (Klasör):"))
        self.bundle_combo = QComboBox()
        self.bundle_combo.currentIndexChanged.connect(self._on_bundle_changed)
        l1.addWidget(self.bundle_combo)

        l1.addWidget(QLabel("🎬 Ana Video DiT Quant (Low-Noise / Ana):"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_main_quant_changed)
        l1.addWidget(self.model_combo)

        l1.addWidget(QLabel("⚡ High-Noise DiT (Wan 2.2 MoE — Opsiyonel):"))
        self.high_noise_combo = QComboBox()
        self.high_noise_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.high_noise_combo)

        l1.addWidget(QLabel("◆ Metin Kodlayıcı (UMT5-XXL / T5 / LLaVA):"))
        self.text_enc_combo = QComboBox()
        self.text_enc_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.text_enc_combo)

        l1.addWidget(QLabel("🎚 3D Video VAE:"))
        self.vae_combo = QComboBox()
        self.vae_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.vae_combo)

        l1.addWidget(QLabel("👁 CLIP Vision (I2V / FLF2V):"))
        self.clip_vis_combo = QComboBox()
        self.clip_vis_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.clip_vis_combo)

        l1.addWidget(QLabel("🔊 Audio VAE (LTX-2 / S2V — Opsiyonel):"))
        self.audio_vae_combo = QComboBox()
        self.audio_vae_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.audio_vae_combo)

        l1.addWidget(QLabel("✨ Hareket / Hızlandırma LoRA (LightX2V / Stil):"))
        lr_row = QHBoxLayout(); lr_row.setSpacing(5)
        self.lora_combo = QComboBox()
        self.lora_combo.addItem("LoRA Yok", "")
        self.lora_weight = QDoubleSpinBox(); self.lora_weight.setRange(0.0, 2.0); self.lora_weight.setSingleStep(0.05); self.lora_weight.setValue(0.85); self.lora_weight.setFixedWidth(64)
        b_lr = QPushButton("Seç"); b_lr.setFixedWidth(44); b_lr.clicked.connect(self._browse_lora)
        lr_row.addWidget(self.lora_combo, 1); lr_row.addWidget(self.lora_weight); lr_row.addWidget(b_lr)
        l1.addLayout(lr_row)

        eng_r = QHBoxLayout()
        eng_r.addWidget(QLabel("Video Motoru:"))
        self.engine_combo = QComboBox()
        self.engine_combo.addItem("Otomatik (Paketten Algıla)", "auto")
        self.engine_combo.addItem("sd.cpp Video (Wan / LTX / Hunyuan / H3)", "video_sd")
        self.engine_combo.addItem("ltx.cpp Native (LTX-2.3 GGML)", "video_ltx")
        self.engine_combo.addItem("Cortiq CMF (animate)", "cortiq")
        eng_r.addWidget(self.engine_combo, 1)
        l1.addLayout(eng_r)

        self.pkg_card = QFrame()
        self.pkg_card.setProperty("class", "bundle-file-row")
        pl = QVBoxLayout(self.pkg_card)
        pl.setContentsMargins(10, 7, 10, 7)
        pl.setSpacing(3)
        self.pkg_title_lbl = QLabel("◆ Paket: —")
        self.pkg_title_lbl.setProperty("role", "meter-device-name")
        self.pkg_title_lbl.setWordWrap(True)
        self.pkg_status_lbl = QLabel("Durum: Video dizinine model ekleyin")
        self.pkg_status_lbl.setProperty("role", "model-meta")
        self.pkg_status_lbl.setWordWrap(True)
        self.pkg_spec_lbl = QLabel("Desteklenenler: Wan 2.1/2.2, LTX-2.3, HunyuanVideo 1.5, MiniMax-H3, CMF")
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
        g2.setVerticalSpacing(7)

        hw = HardwareDetector.get_system_summary()
        gpus = hw.get("gpus") or []

        self.backend_combo = QComboBox()
        self.backend_combo.addItem("Vulkan (Evrensel GPU)", "Vulkan")
        self.backend_combo.addItem("CUDA (NVIDIA)", "CUDA")
        self.backend_combo.addItem("CPU (İşlemci)", "CPU")

        self.dit_gpu_combo = QComboBox()
        self.dit_gpu_combo.addItem("Otomatik (Birincil GPU)", "auto")
        if len(gpus) >= 2:
            self.dit_gpu_combo.addItem("Tüm GPU'lar Birleşik (Multi-GPU)", "multi_gpu")
        for idx, gs in enumerate(gpus):
            self.dit_gpu_combo.addItem(f"GPU {idx}: {gs}", f"gpu_{idx}")
        self.dit_gpu_combo.addItem("Yalnızca CPU", "cpu")

        self.te_gpu_combo = QComboBox()
        self.te_gpu_combo.addItem("Birincil GPU ile Aynı", "none")
        for idx, gs in enumerate(gpus):
            self.te_gpu_combo.addItem(f"GPU {idx}: {gs}", f"gpu_{idx}")
        self.te_gpu_combo.addItem("Sistem RAM / CPU", "cpu")

        g2.addWidget(QLabel("Hızlandırıcı:"), 0, 0); g2.addWidget(self.backend_combo, 0, 1)
        g2.addWidget(QLabel("Video DiT GPU:"), 1, 0); g2.addWidget(self.dit_gpu_combo, 1, 1)
        g2.addWidget(QLabel("Text & VAE GPU:"), 2, 0); g2.addWidget(self.te_gpu_combo, 2, 1)

        sync_lbl = QLabel("⇄ Ayarlar → Donanım Dağıtımı ile canlı senkronizedir.")
        sync_lbl.setProperty("role", "model-meta")
        sync_lbl.setWordWrap(True)
        g2.addWidget(sync_lbl, 3, 0, 1, 2)

        preset_btn = QPushButton("🎯 Seçili Modelin İdeal Ayarlarını Yükle")
        preset_btn.setProperty("class", "mini-btn")
        preset_btn.clicked.connect(self.apply_ideal_preset)
        g2.addWidget(preset_btn, 4, 0, 1, 2)

        g2.addWidget(QLabel("Adım (Steps):"), 5, 0)
        self.steps_spin = QSpinBox(); self.steps_spin.setRange(1, 100); self.steps_spin.setValue(20)
        g2.addWidget(self.steps_spin, 5, 1)

        g2.addWidget(QLabel("CFG / Flow-Shift:"), 6, 0)
        cf_r = QHBoxLayout(); cf_r.setSpacing(5)
        self.cfg_spin = QDoubleSpinBox(); self.cfg_spin.setRange(1.0, 20.0); self.cfg_spin.setSingleStep(0.5); self.cfg_spin.setValue(5.0); self.cfg_spin.setPrefix("CFG ")
        self.shift_spin = QDoubleSpinBox(); self.shift_spin.setRange(0.5, 15.0); self.shift_spin.setSingleStep(0.5); self.shift_spin.setValue(5.0); self.shift_spin.setPrefix("Shift ")
        cf_r.addWidget(self.cfg_spin, 1); cf_r.addWidget(self.shift_spin, 1)
        g2.addLayout(cf_r, 6, 1)

        g2.addWidget(QLabel("Örnekleyici:"), 7, 0)
        self.sampler_combo = QComboBox()
        for sm in ("euler", "euler_a", "heun", "dpm++2m", "lcm", "uni_pc"):
            self.sampler_combo.addItem(sm, sm)
        g2.addWidget(self.sampler_combo, 7, 1)

        g2.addWidget(QLabel("Seed:"), 8, 0)
        sr = QHBoxLayout(); sr.setSpacing(4)
        self.seed_spin = QSpinBox(); self.seed_spin.setRange(-1, 2_000_000_000); self.seed_spin.setValue(-1); self.seed_spin.setSpecialValueText("Rastgele")
        b_dice = QPushButton(); b_dice.setProperty("class", "music-icon-btn"); b_dice.setFixedSize(28, 28)
        b_dice.setIcon(load_svg_icon("music_dice.svg", "#cbd5e1", 15))
        b_dice.clicked.connect(lambda: self.seed_spin.setValue(random.randint(1, 999_999_999)))
        sr.addWidget(self.seed_spin, 1); sr.addWidget(b_dice)
        g2.addLayout(sr, 8, 1)

        g2.addWidget(QLabel("MoE Boundary (Wan 2.2):"), 9, 0)
        self.moe_spin = QDoubleSpinBox(); self.moe_spin.setRange(0.10, 0.99); self.moe_spin.setSingleStep(0.025); self.moe_spin.setDecimals(3); self.moe_spin.setValue(0.875)
        g2.addWidget(self.moe_spin, 9, 1)

        self.chk_autofit = QCheckBox("Otomatik Bellek Sığdırma (--auto-fit)"); self.chk_autofit.setChecked(True)
        self.chk_fa = QCheckBox("Flash Attention (--flash-attn)"); self.chk_fa.setChecked(True)
        self.chk_tiling = QCheckBox("Uzamsal VAE Tiling (--vae-tiling)"); self.chk_tiling.setChecked(True)
        self.chk_temporal = QCheckBox("Zamansal VAE Tiling (--temporal-tiling)"); self.chk_temporal.setChecked(True)
        self.chk_offload = QCheckBox("Ağırlıkları RAM'e Taşı (--offload-to-cpu)"); self.chk_offload.setChecked(False)
        for row_i, ck in enumerate((self.chk_autofit, self.chk_fa, self.chk_tiling, self.chk_temporal, self.chk_offload), start=10):
            g2.addWidget(ck, row_i, 0, 1, 2)

        g2.setRowStretch(15, 1)
        g2.setColumnStretch(1, 1)
        self.tabs.addTab(self._wrap_scroll(t2), "Donanım && Sentez")

        root.addWidget(self.tabs, 1)

        for hw_cb in (self.backend_combo, self.dit_gpu_combo, self.te_gpu_combo):
            hw_cb.currentIndexChanged.connect(self._on_hw_changed)
        for cb in (self.lora_combo, self.engine_combo, self.sampler_combo):
            cb.currentIndexChanged.connect(self._emit_changed)
        for sp in (self.lora_weight, self.steps_spin, self.cfg_spin, self.shift_spin, self.seed_spin, self.moe_spin):
            sp.valueChanged.connect(self._emit_changed)
        for ck in (self.chk_autofit, self.chk_fa, self.chk_tiling, self.chk_temporal, self.chk_offload):
            ck.stateChanged.connect(self._emit_changed)

    def retranslate_ui(self):
        self.t_lbl.setText(i18n.pick("🎬 Video Model & Sentez", "🎬 Video Model & Synthesis"))
        self.tabs.setTabText(0, i18n.pick("Model && Paket", "Model && Package"))
        self.tabs.setTabText(1, i18n.pick("Donanım && Sentez", "Hardware && Synthesis"))

    def _emit_changed(self):
        if not self._loading:
            self.config_changed.emit()

    def _on_hw_changed(self):
        if self._loading:
            return
        hw_vid = {
            "engine": self.backend_combo.currentData() or "Vulkan",
            "primary_gpu": self.dit_gpu_combo.currentData() or "auto",
            "secondary_gpu": self.te_gpu_combo.currentData() or "none",
        }
        alloc = dict(self.config.get("hardware_allocation", {}) or {})
        alloc["video"] = hw_vid
        self.config.set("hardware_allocation", alloc)
        self.hardware_alloc_changed.emit(hw_vid)
        self.config_changed.emit()

    def sync_hardware_from_config(self):
        v_alloc = (self.config.get("hardware_allocation", {}) or {}).get("video", {}) or {}
        self._loading = True
        for cb in (self.backend_combo, self.dit_gpu_combo, self.te_gpu_combo):
            cb.blockSignals(True)
        eng = str(v_alloc.get("engine") or "Vulkan")
        i_e = self.backend_combo.findData(eng)
        if i_e < 0:
            for idx in range(self.backend_combo.count()):
                if str(self.backend_combo.itemData(idx)).lower() == eng.lower():
                    i_e = idx; break
        if i_e >= 0:
            self.backend_combo.setCurrentIndex(i_e)
        if (i_p := self.dit_gpu_combo.findData(v_alloc.get("primary_gpu", "auto"))) >= 0:
            self.dit_gpu_combo.setCurrentIndex(i_p)
        sg = v_alloc.get("secondary_gpu", "none")
        if (i_s := self.te_gpu_combo.findData("none" if sg == "auto" else sg)) >= 0:
            self.te_gpu_combo.setCurrentIndex(i_s)
        for cb in (self.backend_combo, self.dit_gpu_combo, self.te_gpu_combo):
            cb.blockSignals(False)
        self._loading = False

    def set_bundles(self, bundles: list, preferred_path: str = "", extra_pool_bundles: list = None):
        self._loading = True
        own_bundles = list(bundles or [])
        self._all_raw_bundles = own_bundles + list(extra_pool_bundles or [])
        runnable_bundles = []
        runnable_ins = []
        comp_only_count = 0
        for b in own_bundles:
            ins = inspect_video_bundle(b)
            if ins.get("has_main_model") and ins.get("main_files"):
                runnable_bundles.append(b)
                runnable_ins.append(ins)
            else:
                comp_only_count += 1

        self._bundles = runnable_bundles
        self._inspected = runnable_ins
        self.bundle_combo.blockSignals(True)
        self.bundle_combo.clear()

        t_idx = 0
        for idx, (b, ins) in enumerate(zip(self._bundles, self._inspected)):
            self.bundle_combo.addItem(f"📦 {b['name']}  ({ins['family_label']} • {len(ins['main_files'])} quant)", b.get("folder_path") or b["path"])
            if preferred_path and (b["path"] == preferred_path or any(mf["path"] == preferred_path for mf in ins["main_files"])):
                t_idx = idx
        if self.bundle_combo.count() == 0:
            if comp_only_count > 0:
                self.bundle_combo.addItem(
                    i18n.pick(
                        f"— (Ana video modeli yok; {comp_only_count} tekil bileşen paketi havuzda)",
                        f"— (No primary video model; {comp_only_count} standalone component packs in pool)",
                    ),
                    "",
                )
            else:
                self.bundle_combo.addItem(i18n.pick("— (Video model paketi bulunamadı)", "— (No video model bundle found)"), "")
        else:
            self.bundle_combo.setCurrentIndex(t_idx)
        self.bundle_combo.blockSignals(False)
        self._loading = False
        self._on_bundle_changed(preferred_quant_path=preferred_path)

    def select_model_path(self, model_path: str):
        for idx, (b, ins) in enumerate(zip(self._bundles, self._inspected)):
            if b["path"] == model_path or any(mf["path"] == model_path for mf in ins["main_files"]):
                self.bundle_combo.setCurrentIndex(idx)
                if (i := self.model_combo.findData(model_path)) >= 0:
                    self.model_combo.setCurrentIndex(i)
                return

    def _on_bundle_changed(self, _idx: int = 0, preferred_quant_path: str = ""):
        idx = self.bundle_combo.currentIndex()
        self._cur_bundle = self._bundles[idx] if (0 <= idx < len(self._bundles)) else None
        self._cur_ins = self._inspected[idx] if (0 <= idx < len(self._inspected)) else None

        self._loading = True
        combos = (self.model_combo, self.high_noise_combo, self.text_enc_combo, self.vae_combo, self.clip_vis_combo, self.audio_vae_combo, self.lora_combo)
        for cb in combos:
            cb.blockSignals(True); cb.clear()
        self.lora_combo.addItem("LoRA Yok", "")

        if not self._cur_ins:
            for cb in (self.model_combo, self.high_noise_combo, self.text_enc_combo, self.vae_combo, self.clip_vis_combo, self.audio_vae_combo):
                cb.addItem("—", "")
            self.pkg_title_lbl.setText("◆ Paket: Video modeli bulunamadı")
            self.pkg_status_lbl.setText("Hugging Face veya Modeller sekmesinden Wan 2.2 / LTX-2 / HunyuanVideo ekleyebilirsiniz.")
            self.pkg_spec_lbl.setText("Kurulu motorlar hazır: sd.cpp Video (Vulkan/CPU), ltx.cpp (Vulkan/CPU), Cortiq CMF")
        else:
            ins = self._cur_ins
            if ins["main_files"]:
                for mf in ins["main_files"]:
                    self.model_combo.addItem(f"[{mf.get('quant') or mf.get('format')}] {mf['filename']} ({mf['size_str']})", mf["path"])
                if preferred_quant_path and (qi := self.model_combo.findData(preferred_quant_path)) >= 0:
                    self.model_combo.setCurrentIndex(qi)
            else:
                self.model_combo.addItem(i18n.pick("⚠ Ana Video Modeli Eksik!", "⚠ Missing Primary Video Model!"), "")

            for hf in ins["high_noise_files"]:
                self.high_noise_combo.addItem(f"✓ [{hf['quant']}] {hf['filename']} ({hf['size_str']})", hf["path"])
            self.high_noise_combo.addItem("Yok / Tek DiT", "")

            def _fill_vcompat(cb, items_list, show_q: bool, fb_lbl: str, pool_role: str = ""):
                local_ok = [x for x in (items_list or []) if x.get("compatible", True)]
                local_bad = [x for x in (items_list or []) if not x.get("compatible", True)]
                local_ok.sort(key=lambda x: x.get("filename", "").lower())
                local_bad.sort(key=lambda x: x.get("filename", "").lower())

                seen_paths = set()
                first_ok = -1

                for fo in local_ok:
                    qp = f" [{fo['quant']}]" if (show_q and fo.get("quant")) else ""
                    i_f = cb.count()
                    cb.addItem(f"✓{qp} {fo['filename']} ({fo['size_str']})", fo["path"])
                    seen_paths.add(os.path.realpath(fo["path"]) if fo.get("path") else "")
                    if first_ok < 0:
                        first_ok = i_f

                if pool_role and self._cur_bundle and self._all_raw_bundles:
                    for pm in find_compatible_disk_components(self._cur_bundle, pool_role, self._all_raw_bundles):
                        pp = pm.get("path") or ""
                        rp = pm.get("real_path") or (os.path.realpath(pp) if pp else "")
                        if not pp or rp in seen_paths:
                            continue
                        seen_paths.add(rp)
                        src_b = pm.get("source_bundle") or ""
                        qp = f" [{pm['quant']}]" if (show_q and pm.get("quant")) else ""
                        i_f = cb.count()
                        cb.addItem(
                            f"🌐 [{i18n.pick('Havuz', 'Pool')} • {src_b}]{qp} {pm['filename']} ({pm.get('size_str', '')})",
                            pp,
                        )
                        if first_ok < 0:
                            first_ok = i_f

                for fo in local_bad:
                    pref = i18n.pick("⚠ [Uyumsuz]", "⚠ [Incompatible]")
                    qp = f" [{fo['quant']}]" if (show_q and fo.get("quant")) else ""
                    i_f = cb.count()
                    cb.addItem(f"{pref}{qp} {fo['filename']} ({fo['size_str']})", fo["path"])
                    if fo.get("compat_reason"):
                        cb.setItemData(i_f, fo["compat_reason"], Qt.ItemDataRole.ToolTipRole)

                cb.addItem(fb_lbl, "")
                cb.setCurrentIndex(first_ok if first_ok >= 0 else (cb.count() - 1))

            _fill_vcompat(self.text_enc_combo, ins["text_enc_files"], True, i18n.pick("Dahili / Yok", "Built-in / None"), pool_role="t5")
            _fill_vcompat(self.vae_combo, ins["vae_files"], False, i18n.pick("Dahili / Otomatik", "Built-in / Auto"), pool_role="vae")
            _fill_vcompat(self.clip_vis_combo, ins["clip_vis_files"], False, i18n.pick("Yok (Sadece T2V)", "None (T2V Only)"), pool_role="clip_vision")

            for av in ins["audio_vae_files"]:
                self.audio_vae_combo.addItem(f"✓ {av['filename']} ({av['size_str']})", av["path"])
            self.audio_vae_combo.addItem("Yok", "")

            for lr in ins["lora_files"]:
                self.lora_combo.addItem(f"✨ {lr['filename']} ({lr['size_str']})", lr["path"])

        for cb in combos:
            cb.blockSignals(False)
        self._loading = False
        self.apply_ideal_preset(silent=True)
        self._refresh_pkg_card()
        self._emit_changed()

    def _on_main_quant_changed(self):
        self._refresh_pkg_card()
        self._emit_changed()

    def apply_ideal_preset(self, silent: bool = False):
        if not self._cur_ins:
            return
        mpath = self.model_combo.currentData() or ""
        pkey = detect_video_preset_key(self._cur_ins["bundle_name"], os.path.basename(mpath))
        p = VIDEO_FAMILY_PRESETS.get(pkey, VIDEO_FAMILY_PRESETS["wan21"])
        self._loading = True
        self.steps_spin.setValue(int(p["steps"]))
        self.cfg_spin.setValue(float(p["cfg"]))
        self.shift_spin.setValue(float(p["flow_shift"]))
        self.moe_spin.setValue(float(p.get("moe_boundary", 0.875)))
        if (i := self.sampler_combo.findData(p["sampler"])) >= 0:
            self.sampler_combo.setCurrentIndex(i)
        self._loading = False
        self.preset_applied.emit(dict(p))
        if not silent:
            self._emit_changed()

    def _refresh_pkg_card(self):
        if not self._cur_ins:
            return
        ins = self._cur_ins
        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in ins["main_files"] if f["path"] == mpath), ins["main_files"][0] if ins["main_files"] else {})
        p = ins["preset"]
        self.pkg_title_lbl.setText(f"◆ Paket: {ins['bundle_name']} ({ins['family_label']})")
        using_pool = any(
            cb.currentText().startswith("🌐")
            for cb in (self.text_enc_combo, self.vae_combo, self.clip_vis_combo)
        )
        pool_tag = i18n.pick(" • 🌐 Ortak Havuz Aktif", " • 🌐 Shared Pool Active") if using_pool else ""
        self.pkg_status_lbl.setText(
            f"✓ Hazır ({len(ins['main_files'])} DiT • {len(ins['text_enc_files'])} TextEnc • {len(ins['vae_files'])} VAE • {len(ins['clip_vis_files'])} CLIP-V){pool_tag}"
        )
        self.pkg_spec_lbl.setText(
            f"Aktif: {cur_mf.get('filename', '—')} ({cur_mf.get('size_str', '—')})\n"
            f"İdeal: {p['steps']} adım • CFG {p['cfg']} • {p['fps']} FPS • Min VRAM ~{p['min_vram_gb']} GB"
        )

    def _browse_lora(self):
        start = (self._cur_ins.get("folder_path") if self._cur_ins else "") or os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, "Video LoRA Seç", start, "Weights (*.safetensors *.gguf *.pt);;All (*)")
        if fp:
            self.lora_combo.addItem(f"✨ {Path(fp).name}", fp)
            self.lora_combo.setCurrentIndex(self.lora_combo.count() - 1)

    def collect_config(self) -> dict:
        if not self._cur_ins or not self._cur_bundle:
            return {"model_path": "", "engine_type": "video_sd", "backend": (self.backend_combo.currentData() or "Vulkan").lower()}

        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in self._cur_ins["main_files"] if f["path"] == mpath), {})
        pkey = detect_video_preset_key(self._cur_ins["bundle_name"], os.path.basename(mpath), cur_mf.get("format", ""))
        preset = VIDEO_FAMILY_PRESETS.get(pkey, VIDEO_FAMILY_PRESETS["wan21"])
        ov_eng = self.engine_combo.currentData()
        eng_type = preset["engine"] if (not ov_eng or ov_eng == "auto") else ov_eng
        clip_ls = self._cur_ins.get("clip_l_files") or []
        aud_encs = self._cur_ins.get("audio_enc_files") or []

        return {
            "bundle_name": self._cur_bundle.get("name", ""),
            "folder_path": self._cur_ins.get("folder_path", ""),
            "preset_key": pkey,
            "family_label": preset["label"],
            "engine_type": eng_type,
            "model_path": mpath,
            "high_noise_path": self.high_noise_combo.currentData() or "",
            "text_enc_path": self.text_enc_combo.currentData() or "",
            "vae_path": self.vae_combo.currentData() or "",
            "clip_vis_path": self.clip_vis_combo.currentData() or "",
            "clip_l_path": clip_ls[0]["path"] if clip_ls else "",
            "audio_vae_path": self.audio_vae_combo.currentData() or "",
            "audio_enc_path": aud_encs[0]["path"] if aud_encs else "",
            "lora_path": self.lora_combo.currentData() or "",
            "lora_weight": self.lora_weight.value(),
            "backend": (self.backend_combo.currentData() or "Vulkan").lower(),
            "dit_gpu": self.dit_gpu_combo.currentData() or "auto",
            "te_gpu": self.te_gpu_combo.currentData() or "none",
            "steps": self.steps_spin.value(),
            "cfg_scale": self.cfg_spin.value(),
            "flow_shift": self.shift_spin.value(),
            "sampler": self.sampler_combo.currentData() or "euler",
            "seed": self.seed_spin.value(),
            "moe_boundary": self.moe_spin.value(),
            "auto_fit": self.chk_autofit.isChecked(),
            "flash_attn": self.chk_fa.isChecked(),
            "vae_tiling": self.chk_tiling.isChecked(),
            "temporal_tiling": self.chk_temporal.isChecked(),
            "offload_cpu": self.chk_offload.isChecked(),
        }

    def summary_pill_text(self) -> str:
        if not self._cur_ins or not self._cur_bundle:
            return i18n.pick("Model Seçilmedi", "No Model Selected")
        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in self._cur_ins["main_files"] if f["path"] == mpath), {})
        q = cur_mf.get("quant") or cur_mf.get("format") or ""
        bk = self.backend_combo.currentData() or "Vulkan"
        name = self._cur_bundle["name"]
        if len(name) > 18:
            name = name[:15] + "..."
        return f"{name} [{q} • {bk}]"
