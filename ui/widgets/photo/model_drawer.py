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
from core.photo.library import inspect_photo_bundle, detect_photo_preset_key, PHOTO_FAMILY_PRESETS
from core.component_pool import find_compatible_disk_components
from ui.widgets.music.icons import load_svg_icon


class PhotoModelDrawerPanel(QFrame):
    """
    Müzik Studio ile birebir aynı mantıkta sağdan kayan 2 sekmeli Görsel Model Çekmecesi:
      1) Model & Paket: Paket -> Ana DiT/UNet Quant -> LLM/T5 Encoder Quant -> CLIP-L -> VAE -> LoRA -> Upscaler
      2) Donanım & Sentez: Hızlandırıcı (Vulkan/CUDA/CPU) -> DiT GPU -> Text Encoder GPU (Ayarlar senkronlu!)
         + Adım, CFG, Guidance, Örnekleyici, Scheduler, Seed, Batch, Edit Gücü, VRAM Optimizasyonları
    """
    config_changed = pyqtSignal()
    hardware_alloc_changed = pyqtSignal(dict)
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
        self.t_lbl = QLabel("🎛 Görsel Model & Sentez")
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

        l1.addWidget(QLabel("📦 Görsel Model Paketi (Klasör):"))
        self.bundle_combo = QComboBox()
        self.bundle_combo.currentIndexChanged.connect(self._on_bundle_changed)
        l1.addWidget(self.bundle_combo)

        l1.addWidget(QLabel("🎨 Ana Model / DiT Quant:"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_main_quant_changed)
        l1.addWidget(self.model_combo)

        l1.addWidget(QLabel("◆ Dil / Metin Kodlayıcı (Qwen-VL / T5-XXL):"))
        self.llm_enc_combo = QComboBox()
        self.llm_enc_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.llm_enc_combo)

        l1.addWidget(QLabel("🔤 CLIP-L Kodlayıcı:"))
        self.clip_l_combo = QComboBox()
        self.clip_l_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.clip_l_combo)

        l1.addWidget(QLabel("🎚 VAE (Autoencoder):"))
        self.vae_combo = QComboBox()
        self.vae_combo.currentIndexChanged.connect(self._emit_changed)
        l1.addWidget(self.vae_combo)

        l1.addWidget(QLabel("✨ Stil / Karakter LoRA (Çoklu Yığın):"))
        lora_row = QHBoxLayout()
        lora_row.setSpacing(5)
        self.lora_combo = QComboBox()
        self.lora_combo.addItem("LoRA #1 Yok", "")
        self.lora_weight = QDoubleSpinBox()
        self.lora_weight.setRange(0.0, 2.0); self.lora_weight.setSingleStep(0.05); self.lora_weight.setValue(0.85); self.lora_weight.setFixedWidth(64)
        b_lora = QPushButton("Seç"); b_lora.setFixedWidth(44); b_lora.clicked.connect(lambda: self._browse_lora(self.lora_combo))
        lora_row.addWidget(self.lora_combo, 1)
        lora_row.addWidget(self.lora_weight)
        lora_row.addWidget(b_lora)
        l1.addLayout(lora_row)

        lora2_row = QHBoxLayout()
        lora2_row.setSpacing(5)
        self.lora2_combo = QComboBox()
        self.lora2_combo.addItem("+ Ek LoRA #2 Yok", "")
        self.lora2_weight = QDoubleSpinBox()
        self.lora2_weight.setRange(0.0, 2.0); self.lora2_weight.setSingleStep(0.05); self.lora2_weight.setValue(0.65); self.lora2_weight.setFixedWidth(64)
        b_lora2 = QPushButton("Seç"); b_lora2.setFixedWidth(44); b_lora2.clicked.connect(lambda: self._browse_lora(self.lora2_combo))
        lora2_row.addWidget(self.lora2_combo, 1)
        lora2_row.addWidget(self.lora2_weight)
        lora2_row.addWidget(b_lora2)
        l1.addLayout(lora2_row)

        l1.addWidget(QLabel("🔍 Upscaler Modeli (ESRGAN — Opsiyonel):"))
        up_row = QHBoxLayout()
        up_row.setSpacing(5)
        self.upscale_combo = QComboBox()
        self.upscale_combo.addItem("Dahili Lanczos 2x (Hızlı)", "")
        b_up = QPushButton("Seç"); b_up.setFixedWidth(44); b_up.clicked.connect(self._browse_upscaler)
        up_row.addWidget(self.upscale_combo, 1)
        up_row.addWidget(b_up)
        l1.addLayout(up_row)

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
        self.pkg_spec_lbl = QLabel("—")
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
        g2.addWidget(QLabel("DiT / UNet GPU:"), 1, 0); g2.addWidget(self.dit_gpu_combo, 1, 1)
        g2.addWidget(QLabel("Text Enc. GPU:"), 2, 0); g2.addWidget(self.te_gpu_combo, 2, 1)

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

        g2.addWidget(QLabel("CFG / Guidance:"), 6, 0)
        cg_row = QHBoxLayout(); cg_row.setSpacing(5)
        self.cfg_spin = QDoubleSpinBox(); self.cfg_spin.setRange(0.0, 25.0); self.cfg_spin.setSingleStep(0.5); self.cfg_spin.setValue(1.0); self.cfg_spin.setPrefix("CFG ")
        self.guid_spin = QDoubleSpinBox(); self.guid_spin.setRange(1.0, 15.0); self.guid_spin.setSingleStep(0.5); self.guid_spin.setValue(3.5); self.guid_spin.setPrefix("G ")
        cg_row.addWidget(self.cfg_spin, 1); cg_row.addWidget(self.guid_spin, 1)
        g2.addLayout(cg_row, 6, 1)

        g2.addWidget(QLabel("Örnekleyici:"), 7, 0)
        self.sampler_combo = QComboBox()
        for sm in ("euler", "euler_a", "heun", "dpm++2m", "dpm++2s_a", "res_2s", "lcm", "ddim_trailing"):
            self.sampler_combo.addItem(sm, sm)
        g2.addWidget(self.sampler_combo, 7, 1)

        g2.addWidget(QLabel("Scheduler:"), 8, 0)
        self.sched_combo = QComboBox()
        for sc in ("auto", "discrete", "karras", "sgm_uniform", "flux", "flux2", "beta", "smoothstep"):
            self.sched_combo.addItem(sc, sc)
        g2.addWidget(self.sched_combo, 8, 1)

        g2.addWidget(QLabel("Seed:"), 9, 0)
        sr = QHBoxLayout(); sr.setSpacing(4)
        self.seed_spin = QSpinBox(); self.seed_spin.setRange(-1, 2_000_000_000); self.seed_spin.setValue(-1); self.seed_spin.setSpecialValueText("Rastgele")
        b_dice = QPushButton(); b_dice.setProperty("class", "music-icon-btn"); b_dice.setFixedSize(28, 28)
        b_dice.setIcon(load_svg_icon("music_dice.svg", "#cbd5e1", 15))
        b_dice.clicked.connect(lambda: self.seed_spin.setValue(random.randint(1, 999_999_999)))
        sr.addWidget(self.seed_spin, 1); sr.addWidget(b_dice)
        g2.addLayout(sr, 9, 1)

        g2.addWidget(QLabel("Adet (Batch):"), 10, 0)
        self.batch_combo = QComboBox()
        for cnt in (1, 2, 3, 4):
            self.batch_combo.addItem(f"{cnt} Görsel", cnt)
        g2.addWidget(self.batch_combo, 10, 1)

        g2.addWidget(QLabel("Edit / Img2Img Gücü:"), 11, 0)
        self.strength_spin = QDoubleSpinBox(); self.strength_spin.setRange(0.10, 1.00); self.strength_spin.setSingleStep(0.05); self.strength_spin.setValue(0.72)
        g2.addWidget(self.strength_spin, 11, 1)

        g2.addWidget(QLabel("Referans Modu:"), 12, 0)
        self.ref_mode_combo = QComboBox()
        self.ref_mode_combo.addItem("Otomatik (Modelin Yöntemi)", "auto")
        self.ref_mode_combo.addItem("Ref-Image (Qwen / FLUX-3 Edit)", "ref_image")
        self.ref_mode_combo.addItem("Img2Img (--init-img + Strength)", "init_img")
        g2.addWidget(self.ref_mode_combo, 12, 1)

        self.chk_autofit = QCheckBox("Otomatik Bellek Sığdırma (--auto-fit)"); self.chk_autofit.setChecked(True)
        self.chk_fa = QCheckBox("Flash Attention (--flash-attn)"); self.chk_fa.setChecked(True)
        self.chk_tiling = QCheckBox("VAE Tiling (Yüksek çözünürlük / 8 GB VRAM koruması)"); self.chk_tiling.setChecked(True)
        self.chk_offload = QCheckBox("Ağırlıkları RAM'e Taşı (--offload-to-cpu)"); self.chk_offload.setChecked(False)
        self.chk_live_preview = QCheckBox("Canlı Adım Önizlemesi (--preview proj)"); self.chk_live_preview.setChecked(True)
        g2.addWidget(self.chk_autofit, 13, 0, 1, 2)
        g2.addWidget(self.chk_fa, 14, 0, 1, 2)
        g2.addWidget(self.chk_tiling, 15, 0, 1, 2)
        g2.addWidget(self.chk_offload, 16, 0, 1, 2)
        g2.addWidget(self.chk_live_preview, 17, 0, 1, 2)

        g2.setRowStretch(18, 1)
        g2.setColumnStretch(1, 1)
        self.tabs.addTab(self._wrap_scroll(t2), "Donanım && Sentez")

        root.addWidget(self.tabs, 1)

        for hw_cb in (self.backend_combo, self.dit_gpu_combo, self.te_gpu_combo):
            hw_cb.currentIndexChanged.connect(self._on_hw_changed)
        for cb in (self.lora_combo, self.lora2_combo, self.upscale_combo, self.sampler_combo, self.sched_combo, self.batch_combo, self.ref_mode_combo):
            cb.currentIndexChanged.connect(self._emit_changed)
        for sp in (self.lora_weight, self.lora2_weight, self.steps_spin, self.cfg_spin, self.guid_spin, self.seed_spin, self.strength_spin):
            sp.valueChanged.connect(self._emit_changed)
        for ck in (self.chk_autofit, self.chk_fa, self.chk_tiling, self.chk_offload, self.chk_live_preview):
            ck.stateChanged.connect(self._emit_changed)

    def retranslate_ui(self):
        self.t_lbl.setText(i18n.pick("🎛 Görsel Model & Sentez", "🎛 Image Model & Synthesis"))
        self.tabs.setTabText(0, i18n.pick("Model && Paket", "Model && Package"))
        self.tabs.setTabText(1, i18n.pick("Donanım && Sentez", "Hardware && Synthesis"))

    def _emit_changed(self):
        if not self._loading:
            self.config_changed.emit()

    def _on_hw_changed(self):
        if self._loading:
            return
        hw_photo = {
            "engine": self.backend_combo.currentData() or "Vulkan",
            "primary_gpu": self.dit_gpu_combo.currentData() or "auto",
            "secondary_gpu": self.te_gpu_combo.currentData() or "none",
        }
        alloc = dict(self.config.get("hardware_allocation", {}) or {})
        alloc["photo"] = hw_photo
        self.config.set("hardware_allocation", alloc)
        self.hardware_alloc_changed.emit(hw_photo)
        self.config_changed.emit()

    def sync_hardware_from_config(self):
        p_alloc = (self.config.get("hardware_allocation", {}) or {}).get("photo", {}) or {}
        self._loading = True
        for cb in (self.backend_combo, self.dit_gpu_combo, self.te_gpu_combo):
            cb.blockSignals(True)

        eng = str(p_alloc.get("engine") or "Vulkan")
        i_e = self.backend_combo.findData(eng)
        if i_e < 0:
            for idx in range(self.backend_combo.count()):
                if str(self.backend_combo.itemData(idx)).lower() == eng.lower():
                    i_e = idx; break
        if i_e >= 0:
            self.backend_combo.setCurrentIndex(i_e)
        if (i_p := self.dit_gpu_combo.findData(p_alloc.get("primary_gpu", "auto"))) >= 0:
            self.dit_gpu_combo.setCurrentIndex(i_p)
        sg = p_alloc.get("secondary_gpu", "none")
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
            ins = inspect_photo_bundle(b)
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
                        f"— (Ana görsel modeli yok; {comp_only_count} tekil bileşen paketi havuzda)",
                        f"— (No primary image model; {comp_only_count} standalone component packs in pool)",
                    ),
                    "",
                )
            else:
                self.bundle_combo.addItem(i18n.pick("— (Görsel model paketi bulunamadı)", "— (No image model bundle found)"), "")
        else:
            self.bundle_combo.setCurrentIndex(t_idx)
        self.bundle_combo.blockSignals(False)
        self._loading = False
        self._on_bundle_changed(preferred_quant_path=preferred_path)

    def select_model_path(self, model_path: str):
        for idx, (b, ins) in enumerate(zip(self._bundles, self._inspected)):
            if b["path"] == model_path or any(mf["path"] == model_path for mf in ins["main_files"]):
                self.bundle_combo.setCurrentIndex(idx)
                i = self.model_combo.findData(model_path)
                if i >= 0:
                    self.model_combo.setCurrentIndex(i)
                return

    def _on_bundle_changed(self, _idx: int = 0, preferred_quant_path: str = ""):
        idx = self.bundle_combo.currentIndex()
        self._cur_bundle = self._bundles[idx] if (0 <= idx < len(self._bundles)) else None
        self._cur_ins = self._inspected[idx] if (0 <= idx < len(self._inspected)) else None

        self._loading = True
        for cb in (self.model_combo, self.llm_enc_combo, self.clip_l_combo, self.vae_combo, self.lora_combo, self.lora2_combo, self.upscale_combo):
            cb.blockSignals(True)
            cb.clear()
        self.lora_combo.addItem("LoRA #1 Yok", "")
        self.lora2_combo.addItem("+ Ek LoRA #2 Yok", "")
        self.upscale_combo.addItem("Dahili Lanczos 2x (Hızlı)", "")

        if not self._cur_ins:
            for cb in (self.model_combo, self.llm_enc_combo, self.clip_l_combo, self.vae_combo):
                cb.addItem("—", "")
            self.pkg_title_lbl.setText("◆ Paket: Görsel modeli bulunamadı")
            self.pkg_status_lbl.setText("Ayarlar -> Model Dizinleri veya Hugging Face'ten görsel modeli ekleyin.")
            self.pkg_spec_lbl.setText("Desteklenenler: FLUX.1, FLUX-3 Klein, Qwen-Image 2.1, Z-Image, SDXL, SD 3.5, CMF")
        else:
            ins = self._cur_ins
            if ins["main_files"]:
                for mf in ins["main_files"]:
                    q = mf.get("quant") or mf.get("format") or ""
                    self.model_combo.addItem(f"[{q}] {mf['filename']} ({mf['size_str']})", mf["path"])
                if preferred_quant_path and (qi := self.model_combo.findData(preferred_quant_path)) >= 0:
                    self.model_combo.setCurrentIndex(qi)
            else:
                self.model_combo.addItem(i18n.pick("⚠ Ana Model Dosyası Eksik!", "⚠ Missing Primary Model File!"), "")

            def _fill_compat_combo(cb, items_list, show_q: bool, fallback_lbl: str, pool_role: str = ""):
                local_ok = [x for x in (items_list or []) if x.get("compatible", True)]
                local_bad = [x for x in (items_list or []) if not x.get("compatible", True)]
                local_ok.sort(key=lambda x: x.get("filename", "").lower())
                local_bad.sort(key=lambda x: x.get("filename", "").lower())

                seen_paths = set()
                first_compat_idx = -1

                for fobj in local_ok:
                    q_part = f" [{fobj['quant']}]" if (show_q and fobj.get("quant")) else ""
                    idx_f = cb.count()
                    cb.addItem(f"✓{q_part} {fobj['filename']} ({fobj['size_str']})", fobj["path"])
                    seen_paths.add(os.path.realpath(fobj["path"]) if fobj.get("path") else "")
                    if first_compat_idx < 0:
                        first_compat_idx = idx_f

                if pool_role and self._cur_bundle and self._all_raw_bundles:
                    for pm in find_compatible_disk_components(self._cur_bundle, pool_role, self._all_raw_bundles):
                        pp = pm.get("path") or ""
                        rp = pm.get("real_path") or (os.path.realpath(pp) if pp else "")
                        if not pp or rp in seen_paths:
                            continue
                        seen_paths.add(rp)
                        src_b = pm.get("source_bundle") or ""
                        q_part = f" [{pm['quant']}]" if (show_q and pm.get("quant")) else ""
                        idx_f = cb.count()
                        cb.addItem(
                            f"🌐 [{i18n.pick('Havuz', 'Pool')} • {src_b}]{q_part} {pm['filename']} ({pm.get('size_str', '')})",
                            pp,
                        )
                        cb.setItemData(
                            idx_f,
                            i18n.pick(
                                f"Diskteki diğer klasörden uyumlu ortak bileşen: {src_b}",
                                f"Compatible shared component from another folder: {src_b}",
                            ),
                            Qt.ItemDataRole.ToolTipRole,
                        )
                        if first_compat_idx < 0:
                            first_compat_idx = idx_f

                for fobj in local_bad:
                    pref = i18n.pick("⚠ [Uyumsuz]", "⚠ [Incompatible]")
                    q_part = f" [{fobj['quant']}]" if (show_q and fobj.get("quant")) else ""
                    idx_f = cb.count()
                    cb.addItem(f"{pref}{q_part} {fobj['filename']} ({fobj['size_str']})", fobj["path"])
                    if fobj.get("compat_reason"):
                        cb.setItemData(idx_f, fobj["compat_reason"], Qt.ItemDataRole.ToolTipRole)

                cb.addItem(fallback_lbl, "")
                cb.setCurrentIndex(first_compat_idx if first_compat_idx >= 0 else (cb.count() - 1))

            _fill_compat_combo(self.llm_enc_combo, ins["llm_enc_files"], True, i18n.pick("Dahili / Yok", "Built-in / None"), pool_role="vlm_encoder")
            _fill_compat_combo(self.clip_l_combo, ins["clip_l_files"], False, i18n.pick("Dahili / Yok", "Built-in / None"), pool_role="clip_l")
            _fill_compat_combo(self.vae_combo, ins["vae_files"], False, i18n.pick("Dahili / Otomatik", "Built-in / Auto"), pool_role="vae")

            for lr in ins["lora_files"]:
                self.lora_combo.addItem(f"✨ {lr['filename']} ({lr['size_str']})", lr["path"])
                self.lora2_combo.addItem(f"✨ {lr['filename']} ({lr['size_str']})", lr["path"])
            for up in ins["upscale_files"]:
                self.upscale_combo.addItem(f"🔍 {up['filename']} ({up['size_str']})", up["path"])

        for cb in (self.model_combo, self.llm_enc_combo, self.clip_l_combo, self.vae_combo, self.lora_combo, self.lora2_combo, self.upscale_combo):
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
        pkey = detect_photo_preset_key(self._cur_ins["bundle_name"], os.path.basename(mpath))
        p = PHOTO_FAMILY_PRESETS.get(pkey, PHOTO_FAMILY_PRESETS["flux1_dev"])
        self._loading = True
        self.steps_spin.setValue(int(p["steps"]))
        self.cfg_spin.setValue(float(p["cfg"]))
        self.guid_spin.setValue(float(p["guidance"]))
        self.strength_spin.setValue(float(p["strength"]))
        if (i := self.sampler_combo.findData(p["sampler"])) >= 0:
            self.sampler_combo.setCurrentIndex(i)
        if (i := self.sched_combo.findData(p["scheduler"])) >= 0:
            self.sched_combo.setCurrentIndex(i)
        self._loading = False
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
        b_inc = int((self._cur_bundle or {}).get("incompatible_count") or 0)
        b_miss = int((self._cur_bundle or {}).get("missing_count") or 0)
        using_pool = any(
            cb.currentText().startswith("🌐")
            for cb in (self.llm_enc_combo, self.clip_l_combo, self.vae_combo)
        )
        if b_miss > 0 or b_inc > 0:
            w_parts = []
            if b_miss > 0: w_parts.append(i18n.pick(f"{b_miss} Eksik", f"{b_miss} Missing"))
            if b_inc > 0: w_parts.append(i18n.pick(f"{b_inc} Uyumsuz Ek Dosya", f"{b_inc} Incompatible"))
            if using_pool:
                w_parts.append(i18n.pick("🌐 Ortak Havuzdan Tamamlandı", "🌐 Filled from Shared Pool"))
            self.pkg_status_lbl.setText(("🌐 " if using_pool and b_inc == 0 else "⚠ ") + " • ".join(w_parts))
        else:
            pool_tag = i18n.pick(" • 🌐 Ortak Havuz Aktif", " • 🌐 Shared Pool Active") if using_pool else ""
            self.pkg_status_lbl.setText(
                f"✓ Hazır ({len(ins['main_files'])} Ana • {len(ins['llm_enc_files'])} LLM/T5 • {len(ins['clip_l_files'])} CLIP • {len(ins['vae_files'])} VAE){pool_tag}"
            )
        self.pkg_spec_lbl.setText(
            f"Aktif Quant: {cur_mf.get('filename', '—')} ({cur_mf.get('size_str', '—')})\n"
            f"İdeal: {p['steps']} adım • CFG {p['cfg']} • Min VRAM ~{p['min_vram_gb']} GB"
        )

    def _browse_lora(self, target_combo=None):
        cb = target_combo if target_combo is not None else self.lora_combo
        start = (self._cur_ins.get("folder_path") if self._cur_ins else "") or os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, "Görsel LoRA Seç", start, "Weights (*.safetensors *.gguf *.pt);;All (*)")
        if fp:
            cb.addItem(f"✨ {Path(fp).name}", fp)
            cb.setCurrentIndex(cb.count() - 1)

    def _browse_upscaler(self):
        start = (self._cur_ins.get("folder_path") if self._cur_ins else "") or os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(self, "ESRGAN Upscaler Modeli Seç", start, "Models (*.pth *.safetensors *.gguf *.bin);;All (*)")
        if fp:
            self.upscale_combo.addItem(f"🔍 {Path(fp).name}", fp)
            self.upscale_combo.setCurrentIndex(self.upscale_combo.count() - 1)

    def collect_config(self) -> dict:
        if not self._cur_ins or not self._cur_bundle:
            return {"model_path": "", "backend": (self.backend_combo.currentData() or "Vulkan").lower()}

        mpath = self.model_combo.currentData() or ""
        cur_mf = next((f for f in self._cur_ins["main_files"] if f["path"] == mpath), {})
        pkey = detect_photo_preset_key(self._cur_ins["bundle_name"], os.path.basename(mpath), cur_mf.get("format", ""))
        preset = PHOTO_FAMILY_PRESETS.get(pkey, PHOTO_FAMILY_PRESETS["flux1_dev"])
        clip_g_files = self._cur_ins.get("clip_g_files") or []

        return {
            "bundle_name": self._cur_bundle.get("name", ""),
            "folder_path": self._cur_ins.get("folder_path", ""),
            "preset_key": pkey,
            "family_label": preset["label"],
            "format": cur_mf.get("format", ""),
            "model_path": mpath,
            "header_dna": dict(cur_mf.get("header_dna") or {}),
            "has_mmproj": any(
                (f.get("role_key") == "mmproj" or "mmproj" in str(f.get("filename", "")).lower())
                for f in (self._cur_bundle.get("files") or [])
            ),
            "llm_enc_path": self.llm_enc_combo.currentData() or "",
            "clip_l_path": self.clip_l_combo.currentData() or "",
            "clip_g_path": clip_g_files[0]["path"] if clip_g_files else "",
            "vae_path": self.vae_combo.currentData() or "",
            "lora_path": self.lora_combo.currentData() or "",
            "lora_weight": self.lora_weight.value(),
            "loras": [
                {"path": p, "weight": w}
                for p, w in (
                    (self.lora_combo.currentData() or "", self.lora_weight.value()),
                    (self.lora2_combo.currentData() or "", self.lora2_weight.value()),
                )
                if p
            ],
            "upscale_model": self.upscale_combo.currentData() or "",
            "backend": (self.backend_combo.currentData() or "Vulkan").lower(),
            "dit_gpu": self.dit_gpu_combo.currentData() or "auto",
            "te_gpu": self.te_gpu_combo.currentData() or "none",
            "steps": self.steps_spin.value(),
            "cfg_scale": self.cfg_spin.value(),
            "guidance": self.guid_spin.value(),
            "sampler": self.sampler_combo.currentData() or "euler",
            "scheduler": self.sched_combo.currentData() or "auto",
            "sigmas": preset.get("sigmas", ""),
            "seed": self.seed_spin.value(),
            "batch_count": int(self.batch_combo.currentData() or 1),
            "strength": self.strength_spin.value(),
            "ref_mode": self.ref_mode_combo.currentData() or "auto",
            "auto_fit": self.chk_autofit.isChecked(),
            "flash_attn": self.chk_fa.isChecked(),
            "vae_tiling": self.chk_tiling.isChecked(),
            "offload_cpu": self.chk_offload.isChecked(),
            "live_preview": self.chk_live_preview.isChecked(),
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
