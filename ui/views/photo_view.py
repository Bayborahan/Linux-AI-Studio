import os
import time
import threading
import subprocess
from pathlib import Path
from PIL import Image
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QTextEdit,
    QLineEdit, QPushButton, QComboBox, QSpinBox, QSlider, QProgressBar,
    QFileDialog, QFrame, QSplitter, QScrollArea, QTabWidget, QMessageBox, QCheckBox,
    QSizePolicy, QApplication, QMenu
)
from PyQt6.QtGui import QPixmap, QIcon
from PyQt6.QtCore import (
    Qt, QSize, QTimer, pyqtSignal, pyqtSlot,
    QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
)
from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
from core.photo.library import resolve_photo_ref_capability
from core.photo.engine import prepare_outpaint_canvas
from core.photo.prompt_enhancer import PromptEnhanceThread
from core.photo import (
    PhotoEngineManager,
    PhotoLibraryStore,
    PhotoAIPromptWorker,
    STYLE_CATEGORIES,
    ASPECT_RATIOS,
    DEFAULT_FILTERS,
    FILTER_PRESETS,
    apply_photo_filters,
    pil_to_qpixmap,
    save_filtered_image,
    get_photo_output_dir,
)
from core.i18n import i18n
from core.ui_translator import translate_log_text
from ui.widgets.music.icons import load_svg_icon, fmt_mmss
from ui.widgets.missing_components_dialog import check_bundle_missing_components, MissingComponentsDialog
from ui.widgets.photo import InteractivePhotoCanvas, PhotoModelDrawerPanel
from ui.widgets.photo.controls_mixin import (
    _NoWheelFilter, _HorizontalWheelScrollArea, _RefDropBox, PhotoControlsMixin
)
from ui.widgets.photo.canvas_gallery_mixin import PhotoCanvasGalleryMixin


class PhotoStudioView(QWidget, PhotoControlsMixin, PhotoCanvasGalleryMixin):
    hardware_changed = pyqtSignal()
    open_downloads_requested = pyqtSignal()
    send_to_video_i2v_requested = pyqtSignal(str)

    def __init__(self, llm_engine=None, gateway=None, download_manager=None, parent=None):
        super().__init__(parent)
        self._last_before_path = ""
        self._history_stack = []
        self._history_idx = -1
        self._cached_img_meta = {}
        self._navigating_history = False
        self.setObjectName("PhotoStudioView")
        self.config = ConfigManager()
        self.model_store = ModelConfigStore()
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.download_manager = download_manager

        self.engine_mgr = PhotoEngineManager(self)
        self.engine_mgr.generation_progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.stage_changed.connect(self._on_stage_changed, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.log_received.connect(self._on_engine_log, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.preview_updated.connect(self._on_live_preview, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.image_generated.connect(self._on_image_generated, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.generation_finished.connect(self._on_gen_finished, Qt.ConnectionType.QueuedConnection)

        self.library = PhotoLibraryStore()
        self._current_item_id = ""
        self._current_image_path = ""
        self._orig_pil = None
        self._compare_orig = False
        self._ref_images = []
        self._selected_styles = []
        self._style_btns = {}
        self._ratio_btns = {}
        self._cur_ratio = "16:9"
        self._out_format = "png"
        self._filename_mode = "prompt"
        self._filter_state = dict(DEFAULT_FILTERS)
        self._filter_sliders = {}
        self._filter_val_lbls = {}
        self._preset_thumb_btns = {}
        self._is_generating = False
        self._drawer_anim = None
        self._ai_worker = None
        self._wheel_filter = _NoWheelFilter(self)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(45)
        self._filter_timer.timeout.connect(self._apply_filters_to_canvas)

        self._gen_start_ts = 0.0
        self._gen_cur_pct = 0
        self._gen_cur_stage_lbl = "Hazırlanıyor"
        self._gen_stage_idx = 0
        self._gen_timer = QTimer(self)
        self._gen_timer.setInterval(500)
        self._gen_timer.timeout.connect(self._tick_gen_clock)

        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()
        self._refresh_models()
        self._render_gallery_strip()
        if self.library.items:
            self._open_item_on_canvas(self.library.items[0])

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # ==================== SOL PANEL: İstem + Referans + 4 Sekme + Üret ====================
        left_wrap = QFrame()
        left_wrap.setProperty("class", "settings-group")
        left_wrap.setMinimumWidth(365)
        left_wrap.setMaximumWidth(430)
        lw = QVBoxLayout(left_wrap)
        lw.setContentsMargins(10, 10, 10, 10)
        lw.setSpacing(8)

        # Kaydırılabilir üst gövde (İstem + Negatif + Referans + 4 Sekme)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        c = QVBoxLayout(inner)
        c.setContentsMargins(2, 0, 4, 4)
        c.setSpacing(8)

        # 1) Pozitif İstem
        p_hdr = QHBoxLayout()
        self.lbl_p = QLabel("POZİTİF İSTEM")
        self.lbl_p.setProperty("role", "section-title")
        p_hdr.addWidget(self.lbl_p, 1)

        self.ai_prompt_btn = QPushButton("AI Yaz")
        self.ai_prompt_btn.setProperty("class", "mini-btn")
        self.ai_prompt_btn.setIcon(load_svg_icon("music_sparkles.svg", "#c084fc", 14))
        self.ai_prompt_btn.setToolTip("Bellekteki yerel LLM ile görsel istemi yaz/zenginleştir")
        self.ai_prompt_btn.clicked.connect(self._ask_local_llm_prompt)
        p_hdr.addWidget(self.ai_prompt_btn)

        self.b_clrp = QPushButton("Temizle")
        self.b_clrp.setProperty("class", "mini-btn")
        self.b_clrp.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.b_clrp.clicked.connect(lambda: self.prompt_text.clear())
        p_hdr.addWidget(self.b_clrp)
        c.addLayout(p_hdr)

        self.prompt_text = QTextEdit()
        self.prompt_text.setFixedHeight(132)
        self.prompt_text.setPlaceholderText("Hayal ettiğiniz görseli detaylı tarif edin...")
        c.addWidget(self.prompt_text)

        # 2) Negatif İstem
        self.lbl_n = QLabel("NEGATİF İSTEM")
        self.lbl_n.setProperty("role", "model-meta")
        c.addWidget(self.lbl_n)
        self.neg_edit = QLineEdit()
        self.neg_edit.setPlaceholderText("Hariç tutulacaklar (blurry, watermark, low quality...)")
        c.addWidget(self.neg_edit)

        # 3) Referans Görseller (Çoklu Karma • 1–4 Görsel)
        r_hdr = QHBoxLayout()
        r_hdr.setSpacing(4)
        self.lbl_r = QLabel("REFERANS GÖRSELLER (0/4)")
        self.lbl_r.setProperty("role", "model-meta")
        r_hdr.addWidget(self.lbl_r, 1)

        self.b_use_cv = QPushButton("+ Tuvali Ekle")
        self.b_use_cv.setProperty("class", "mini-btn")
        self.b_use_cv.setToolTip("Ortadaki tuvaldeki aktif görseli referans listesine ekle (mevcutları silmez)")
        self.b_use_cv.clicked.connect(self._use_canvas_as_ref)
        r_hdr.addWidget(self.b_use_cv)

        self.b_clr_refs = QPushButton("Temizle")
        self.b_clr_refs.setProperty("class", "mini-btn")
        self.b_clr_refs.setVisible(False)
        self.b_clr_refs.clicked.connect(self._clear_all_ref_images)
        r_hdr.addWidget(self.b_clr_refs)
        c.addLayout(r_hdr)

        self.ref_drop = _RefDropBox(self)
        self.ref_drop.files_selected.connect(self._add_ref_images)
        c.addWidget(self.ref_drop)

        self.ref_slots_wrap = QWidget()
        self.ref_slots_layout = QVBoxLayout(self.ref_slots_wrap)
        self.ref_slots_layout.setContentsMargins(0, 0, 0, 0)
        self.ref_slots_layout.setSpacing(4)
        self.ref_slots_wrap.setVisible(False)
        c.addWidget(self.ref_slots_wrap)

        self.ref_ctrl_wrap = QWidget()
        rc_row = QHBoxLayout(self.ref_ctrl_wrap)
        rc_row.setContentsMargins(0, 2, 0, 2)
        rc_row.setSpacing(6)
        self.ref_effect_combo = QComboBox()
        self.ref_effect_combo.addItem(i18n.pick("Referans: Oto (Model Yöntemi)", "Ref: Auto (Model Native)"), ("auto", 0.60))
        self.ref_effect_combo.addItem(i18n.pick("Hafif Benzerlik / Rötuş (0.40)", "Subtle Ref / Retouch (0.40)"), ("init_img", 0.40))
        self.ref_effect_combo.addItem(i18n.pick("Dengeli Referans (0.58)", "Balanced Ref (0.58)"), ("init_img", 0.58))
        self.ref_effect_combo.addItem(i18n.pick("Yaratıcı / Güçlü Değişim (0.75)", "Creative Ref (0.75)"), ("init_img", 0.75))
        self.ref_effect_combo.addItem(i18n.pick("Çoklu Ref / Karma (-r)", "Multi-Ref / Mix (-r)"), ("ref_image", 0.62))
        self.ref_effect_combo.setToolTip(i18n.pick(
            "Sol panele eklenen referans fotoğraf(lar)ın yeni görseli ne kadar etkileyeceğini seçin.",
            "Choose how strongly the reference image(s) guide generation."
        ))
        self.ref_match_ratio_chk = QCheckBox(i18n.pick("Oranı koru", "Match ratio"))
        self.ref_match_ratio_chk.setChecked(True)
        self.ref_match_ratio_chk.setToolTip(i18n.pick(
            "Çıktı genişlik/yüksekliğini 1. referans fotoğrafın en-boy oranına (64px katı) otomatik uydurur.",
            "Auto-aligns output aspect ratio to Reference #1 (multiple of 64px)."
        ))
        self.ref_effect_combo.currentIndexChanged.connect(self._refresh_ref_capability_ui)
        rc_row.addWidget(self.ref_effect_combo, 1)
        rc_row.addWidget(self.ref_match_ratio_chk)
        self.ref_ctrl_wrap.setVisible(False)
        c.addWidget(self.ref_ctrl_wrap)

        self.ref_mix_hint = QLabel("💡 Karma İpucu: İsteme 'Image 1' / 'Image 2' (1. görseldeki kişi + 2. görseldeki sahne) şeklinde atıf yapabilirsiniz.")
        self.ref_mix_hint.setProperty("role", "model-meta")
        self.ref_mix_hint.setWordWrap(True)
        self.ref_mix_hint.setVisible(False)
        c.addWidget(self.ref_mix_hint)

        # 4) 4 Sekmeli Araç Kutusu: STİL | BOYUT | FİLTRELER | DOSYA
        self.tool_tabs = QTabWidget()
        self.tool_tabs.setProperty("class", "drawer-tabs")
        self.tool_tabs.addTab(self._build_style_tab(), "Stil")
        self.tool_tabs.addTab(self._build_size_tab(), "Boyut")
        self.tool_tabs.addTab(self._build_filters_tab(), "Filtreler")
        self.tool_tabs.addTab(self._build_file_tab(), "Dosya")
        c.addWidget(self.tool_tabs)
        c.addStretch()

        left_scroll.setWidget(inner)
        lw.addWidget(left_scroll, 1)

        # En altta sabit ÜRET / DURDUR + 4 Aşamalı Canlı Bar + Kronometre
        gen_row = QHBoxLayout()
        gen_row.setSpacing(6)
        self.gen_btn = QPushButton("  GÖRSEL ÜRET")
        self.gen_btn.setProperty("class", "music-generate-btn")
        self.gen_btn.setIcon(load_svg_icon("music_sparkles.svg", "#ffffff", 16))
        self.gen_btn.setFixedHeight(42)
        self.gen_btn.clicked.connect(self._start_generation)

        self.stop_btn = QPushButton("Durdur")
        self.stop_btn.setProperty("class", "unload-btn")
        self.stop_btn.setFixedHeight(42)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.engine_mgr.stop_generation)
        gen_row.addWidget(self.gen_btn, 1)
        gen_row.addWidget(self.stop_btn)
        lw.addLayout(gen_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("class", "load-bar-idle")
        self.progress_bar.setFixedHeight(19)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("Hazır")
        lw.addWidget(self.progress_bar)

        st_row = QHBoxLayout()
        st_row.setSpacing(4)
        self._stage_pills = {}
        for idx, nm in [(1, "1. Hazırlık"), (2, "2. Kodlama"), (3, "3. DiT"), (4, "4. VAE")]:
            pl = QLabel(nm)
            pl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pl.setProperty("class", "stage-pill-idle")
            self._stage_pills[idx] = pl
            st_row.addWidget(pl, 1)
        lw.addLayout(st_row)

        stat_r = QHBoxLayout()
        self.status_lbl = QLabel("Durum: Hazır")
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        self.elapsed_lbl = QLabel("⏱ 00:00")
        self.elapsed_lbl.setProperty("class", "badge")
        self.elapsed_lbl.setVisible(False)
        stat_r.addWidget(self.status_lbl, 1)
        stat_r.addWidget(self.elapsed_lbl)
        lw.addLayout(stat_r)

        splitter.addWidget(left_wrap)

        # ==================== ORTA + SAĞ ALAN ====================
        right_wrap = QWidget()
        r = QVBoxLayout(right_wrap)
        r.setContentsMargins(4, 0, 0, 0)
        r.setSpacing(8)

        # Üst Canvas Barı (Çözünürlük | Zoom | Magic Edit 2. İstem + GO | Upscaler | Grid | Zemin | Loglar | Model Çekmecesi)
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        self.canvas_info_lbl = QPushButton("Tuval Boş  |  %100")
        self.canvas_info_lbl.setProperty("class", "mini-btn")
        self.canvas_info_lbl.setToolTip("Görseli ekrana sığdırmak için tıklayın")
        self.canvas_info_lbl.clicked.connect(lambda: self.canvas.fit_to_view())
        self.canvas_info_lbl.setMinimumWidth(0)
        top_bar.addWidget(self.canvas_info_lbl)

        self.undo_btn = QPushButton()
        self.undo_btn.setProperty("class", "music-icon-btn")
        self.undo_btn.setFixedSize(28, 28)
        self.undo_btn.setIcon(load_svg_icon("photo_undo.svg", "#cbd5e1", 15))
        self.undo_btn.setToolTip(i18n.pick("Önceki görsele geri dön (Geri Al)", "Undo Canvas Step"))
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self._on_undo_canvas)
        top_bar.addWidget(self.undo_btn)

        self.redo_btn = QPushButton()
        self.redo_btn.setProperty("class", "music-icon-btn")
        self.redo_btn.setFixedSize(28, 28)
        self.redo_btn.setIcon(load_svg_icon("photo_redo.svg", "#cbd5e1", 15))
        self.redo_btn.setToolTip(i18n.pick("Sonraki görsele geç (İleri Al)", "Redo Canvas Step"))
        self.redo_btn.setEnabled(False)
        self.redo_btn.clicked.connect(self._on_redo_canvas)
        top_bar.addWidget(self.redo_btn)

        self.split_view_btn = QPushButton()
        self.split_view_btn.setProperty("class", "music-icon-btn")
        self.split_view_btn.setCheckable(True)
        self.split_view_btn.setFixedSize(28, 28)
        self.split_view_btn.setIcon(load_svg_icon("photo_compare.svg", "#c084fc", 15))
        self.split_view_btn.setToolTip(i18n.pick("Öncesi / Sonrası Karşılaştırma Perdesi (Sürgüyü sağa-sola kaydır)", "Before / After Split Slider"))
        self.split_view_btn.toggled.connect(self._on_toggle_split_view)
        top_bar.addWidget(self.split_view_btn)

        self.var_subtle_btn = QPushButton()
        self.var_subtle_btn.setProperty("class", "music-icon-btn")
        self.var_subtle_btn.setFixedSize(28, 28)
        self.var_subtle_btn.setIcon(load_svg_icon("photo_var_subtle.svg", "#38bdf8", 15))
        self.var_subtle_btn.setToolTip(i18n.pick("Hafif Varyasyon Üret (güç=0.32 — kompozisyonu korur)", "Subtle Variation (0.32)"))
        self.var_subtle_btn.clicked.connect(lambda: self._run_quick_variation(0.32))
        top_bar.addWidget(self.var_subtle_btn)

        self.var_strong_btn = QPushButton()
        self.var_strong_btn.setProperty("class", "music-icon-btn")
        self.var_strong_btn.setFixedSize(28, 28)
        self.var_strong_btn.setIcon(load_svg_icon("photo_var_strong.svg", "#f59e0b", 15))
        self.var_strong_btn.setToolTip(i18n.pick("Güçlü Varyasyon Üret (güç=0.58 — daha yaratıcı)", "Strong Variation (0.58)"))
        self.var_strong_btn.clicked.connect(lambda: self._run_quick_variation(0.58))
        top_bar.addWidget(self.var_strong_btn)

        self.restore_meta_btn = QPushButton(i18n.pick("Tarif", "Recipe"))
        self.restore_meta_btn.setProperty("class", "mini-btn")
        self.restore_meta_btn.setIcon(load_svg_icon("photo_recipe.svg", "#fbbf24", 14))
        self.restore_meta_btn.setToolTip(i18n.pick("PNG içine gömülü orijinal istem ve ayarları geri yükle", "Restore PNG recipe metadata"))
        self.restore_meta_btn.setVisible(False)
        self.restore_meta_btn.clicked.connect(self._on_restore_recipe_clicked)
        top_bar.addWidget(self.restore_meta_btn)

        from PyQt6.QtWidgets import QMenu as _PhotoProMenu
        self.pro_tools_btn = QPushButton(i18n.pick("✨ Pro Araçlar ▾", "✨ Pro Tools ▾"))
        self.pro_tools_btn.setProperty("class", "mini-btn")
        pro_menu = _PhotoProMenu(self.pro_tools_btn)
        pro_menu.addAction(i18n.pick("📋 Toplu Üretim Kuyruğu (Batch)", "📋 Batch Render Queue")).triggered.connect(self._open_render_queue_dialog)
        pro_menu.addAction(i18n.pick("📐 X/Y Karşılaştırma Izgarası", "📐 X/Y Comparison Grid")).triggered.connect(self._open_xy_grid_dialog)
        pro_menu.addAction(i18n.pick("🎨 LoRA Veri Seti & Vision Etiketleyici", "🎨 LoRA Dataset & Auto-Captioner")).triggered.connect(self._open_lora_dataset_dialog)
        pro_menu.addAction(i18n.pick("🎬 AI Kısa Film Yönetmeni", "🎬 AI Short-Film Director")).triggered.connect(self._open_director_dialog)
        self.pro_tools_btn.setMenu(pro_menu)
        top_bar.addWidget(self.pro_tools_btn)

        top_bar.addStretch(1)

        edit_bar = QHBoxLayout()
        edit_bar.setSpacing(6)

        self.magic_edit_input = QLineEdit()
        self.magic_edit_input.setPlaceholderText(i18n.pick(
            "Tuval Düzenleme (örn: 'saçını uzat', 'eski fotoğrafı restore et', 'gökyüzünü gece yap')...",
            "Canvas Edit (e.g. 'make hair longer', 'restore old photo', 'turn sky to night')..."
        ))
        self.magic_edit_input.returnPressed.connect(self._run_magic_edit)
        self.magic_edit_input.setMinimumWidth(110)
        edit_bar.addWidget(self.magic_edit_input, 1)

        self.magic_enhance_btn = QPushButton()
        self.magic_enhance_btn.setProperty("class", "music-icon-btn")
        self.magic_enhance_btn.setFixedSize(28, 28)
        self.magic_enhance_btn.setIcon(load_svg_icon("photo_enhance.svg", "#f472b6", 15))
        self.magic_enhance_btn.setToolTip(i18n.pick("Sihirli İstem: Düzenleme komutunu İngilizceye çevirip zenginleştir", "Enhance & translate prompt"))
        self.magic_enhance_btn.clicked.connect(lambda: self._enhance_input_field(self.magic_edit_input))
        edit_bar.addWidget(self.magic_enhance_btn)

        self.magic_mode_combo = QComboBox()
        self.magic_mode_combo.setFixedWidth(148)
        self.magic_mode_combo.addItem(i18n.pick("⚡ Akıllı Oto (Yüzü Koru)", "⚡ Smart Auto (Keep Face)"), ("auto", "auto", 0.34))
        self.magic_mode_combo.addItem(i18n.pick("🧩 Ref-Edit (-r)", "🧩 Native Ref-Edit (-r)"), ("ref_edit", "ref_image", 0.55))
        self.magic_mode_combo.addItem(i18n.pick("✨ Hafif Rötuş (0.35)", "✨ Subtle Edit (0.35)"), ("subtle", "init_img", 0.35))
        self.magic_mode_combo.addItem(i18n.pick("🪄 Restorasyon (0.25)", "🪄 Restore Photo (0.25)"), ("restore", "init_img", 0.25))
        self.magic_mode_combo.addItem(i18n.pick("🎨 Orta Değişim (0.55)", "🎨 Medium Edit (0.55)"), ("medium", "init_img", 0.55))
        self.magic_mode_combo.setToolTip(i18n.pick(
            "Fotoğrafı ne kadar koruyarak düzenleyeceğinizi seçin:\n"
            "• Restorasyon (0.28): Fotoğrafı bozmadan netleştirir ve onarır.\n"
            "• Hafif Rötuş (0.45): Yüzü/kompozisyonu koruyarak saç, ışık veya ufak müdahaleler.\n"
            "• Orta Değişim (0.62): Kıyafet veya arka plan değişiklikleri.\n"
            "• Ref-Edit (-r): Qwen-Image / FLUX-3 Klein / Flux Kontext için yerel referans düzenleme.",
            "Choose preservation vs edit strength for the canvas image."
        ))
        edit_bar.addWidget(self.magic_mode_combo)

        self.mask_brush_btn = QPushButton(i18n.pick("Maske", "Mask"))
        self.mask_brush_btn.setProperty("class", "mini-btn")
        self.mask_brush_btn.setCheckable(True)
        self.mask_brush_btn.setIcon(load_svg_icon("ui_brush.svg", "#c084fc", 14))
        self.mask_brush_btn.setToolTip(i18n.pick(
            "Bölgesel Inpaint Fırçası: Sol tıkla sadece değişecek bölgeyi boya, sağ tıkla sil. Boyanmayan yerler %100 korunur!",
            "Inpaint Mask Brush: Left-click to paint, right-click to erase. Unpainted areas stay 100% preserved!"
        ))
        self.mask_brush_btn.toggled.connect(self._on_mask_brush_toggled)
        edit_bar.addWidget(self.mask_brush_btn)

        self.magic_go_btn = QPushButton(i18n.pick("Uygula", "Apply"))
        self.magic_go_btn.setProperty("class", "primary-btn")
        self.magic_go_btn.setIcon(load_svg_icon("music_sparkles.svg", "#ffffff", 14))
        self.magic_go_btn.setToolTip(i18n.pick("Tuvaldeki mevcut görsel üzerinde düzenleme / restorasyon / inpaint uygula", "Apply edit / restore / inpaint to canvas"))
        self.magic_go_btn.clicked.connect(self._run_magic_edit)
        edit_bar.addWidget(self.magic_go_btn)

        # Bağlamsal Maske Araç Çubuğu (Yalnızca Maske aktifken veya boyalı maske varken görünür)
        self.mask_sub_bar = QWidget()
        msb_l = QHBoxLayout(self.mask_sub_bar)
        msb_l.setContentsMargins(2, 0, 2, 0)
        msb_l.setSpacing(6)

        self.lbl_bsz = QLabel(i18n.tr("photo.brush_lbl", "Fırça:"))
        self.lbl_bsz.setProperty("role", "model-meta")
        msb_l.addWidget(self.lbl_bsz)

        self.mask_size_spin = QSpinBox()
        self.mask_size_spin.setRange(10, 200)
        self.mask_size_spin.setSingleStep(8)
        self.mask_size_spin.setValue(48)
        self.mask_size_spin.setSuffix("px")
        self.mask_size_spin.setFixedWidth(68)
        self.mask_size_spin.valueChanged.connect(lambda v: self.canvas.set_brush_size(v))
        msb_l.addWidget(self.mask_size_spin)

        self.lbl_fth = QLabel(i18n.tr("photo.feather_lbl", "Yumuşatma:"))
        self.lbl_fth.setProperty("role", "model-meta")
        msb_l.addWidget(self.lbl_fth)

        self.mask_feather_spin = QSpinBox()
        self.mask_feather_spin.setRange(0, 36)
        self.mask_feather_spin.setValue(10)
        self.mask_feather_spin.setSuffix("px")
        self.mask_feather_spin.setFixedWidth(64)
        self.mask_feather_spin.setToolTip(i18n.pick("Maske kenar geçiş yumuşatma (feather) yarıçapı", "Mask edge feather radius"))
        msb_l.addWidget(self.mask_feather_spin)

        self.mask_invert_btn = QPushButton(i18n.pick("Ters Çevir", "Invert"))
        self.mask_invert_btn.setProperty("class", "mini-btn")
        self.mask_invert_btn.setIcon(load_svg_icon("photo_invert_mask.svg", "#c084fc", 14))
        self.mask_invert_btn.setToolTip(i18n.pick("Boyanmayan alanı seç (ör. kendini boyayıp ters çevirerek arka planı değiştir)", "Invert painted mask"))
        self.mask_invert_btn.clicked.connect(self._on_invert_mask)
        msb_l.addWidget(self.mask_invert_btn)

        self.mask_clear_btn = QPushButton(i18n.pick("Temizle", "Clear"))
        self.mask_clear_btn.setProperty("class", "mini-btn")
        self.mask_clear_btn.setIcon(load_svg_icon("photo_clear_mask.svg", "#f87171", 14))
        self.mask_clear_btn.setToolTip(i18n.pick("Boyalı maskeyi temizle", "Clear painted mask"))
        self.mask_clear_btn.clicked.connect(self._on_clear_mask)
        msb_l.addWidget(self.mask_clear_btn)

        msb_l.addStretch(1)
        self.mask_sub_bar.setVisible(False)

        self.upscale_btn = QPushButton("Upscale")
        self.upscale_btn.setProperty("class", "mini-btn")
        self.upscale_btn.setIcon(load_svg_icon("photo_upscale.svg", "#38bdf8", 14))
        self.upscale_btn.setToolTip("Tuvaldeki aktif görseli 2x (veya seçili ESRGAN ile) büyüt")
        self.upscale_btn.clicked.connect(self._run_upscale)
        top_bar.addWidget(self.upscale_btn)

        self.outpaint_btn = QPushButton(i18n.pick("Genişlet ▾", "Outpaint ▾"))
        self.outpaint_btn.setProperty("class", "mini-btn")
        self.outpaint_btn.setIcon(load_svg_icon("photo_fit.svg", "#c084fc", 14))
        self.outpaint_btn.setToolTip(i18n.pick(
            "Outpainting (Tuval Genişletme): Görselin sınırlarını yapay zeka ile doğal biçimde genişlet",
            "Outpainting (Uncrop): Expand image borders seamlessly with AI"
        ))
        self._outpaint_menu = QMenu(self.outpaint_btn)
        for om_key, tr_lbl, en_lbl in (
            ("wide", "↔ Yatay Genişlet (+%35 • 16:9)", "↔ Expand Horizontally (+35% • 16:9)"),
            ("tall", "↕ Dikey Genişlet (+%35 • 9:16)", "↕ Expand Vertically (+35% • 9:16)"),
            ("all",  "⤢ Her Yönden Genişlet (+%25)",   "⤢ Expand All Sides (+25%)"),
            ("right", "→ Sağa Genişlet (+%40)",        "→ Expand Right (+40%)"),
            ("left",  "← Sola Genişlet (+%40)",        "← Expand Left (+40%)"),
        ):
            act = self._outpaint_menu.addAction(i18n.pick(tr_lbl, en_lbl))
            act.triggered.connect(lambda _c, k=om_key: self._run_outpaint(k))
        self.outpaint_btn.setMenu(self._outpaint_menu)
        top_bar.addWidget(self.outpaint_btn)

        self.remix_btn = QPushButton()
        self.remix_btn.setProperty("class", "music-icon-btn")
        self.remix_btn.setFixedSize(28, 28)
        self.remix_btn.setIcon(load_svg_icon("music_remix.svg", "#a371f7", 15))
        self.remix_btn.setToolTip("Aktif görselin Prompt, Negatif İstem, Seed ve Çözünürlük ayarlarını sol panele yükle (Remix)")
        self.remix_btn.clicked.connect(self._remix_current_image)
        top_bar.addWidget(self.remix_btn)

        self.to_video_btn = QPushButton()
        self.to_video_btn.setProperty("class", "music-icon-btn")
        self.to_video_btn.setFixedSize(28, 28)
        self.to_video_btn.setIcon(load_svg_icon("video.svg", "#38bdf8", 15))
        self.to_video_btn.setToolTip("Tuvaldeki görseli Video Studio'ya I2V Başlangıç Karesi olarak gönder")
        self.to_video_btn.clicked.connect(self._send_current_to_video_i2v)
        top_bar.addWidget(self.to_video_btn)

        self.grid_btn = QPushButton()
        self.grid_btn.setProperty("class", "music-icon-btn")
        self.grid_btn.setCheckable(True)
        self.grid_btn.setFixedSize(28, 28)
        self.grid_btn.setIcon(load_svg_icon("photo_grid.svg", "#cbd5e1", 15))
        self.grid_btn.setToolTip("Kompozisyon Izgarası (Üçler Kuralı)")
        self.grid_btn.toggled.connect(lambda v: self.canvas.set_grid_visible(v))
        top_bar.addWidget(self.grid_btn)

        self.bg_cycle_btn = QPushButton()
        self.bg_cycle_btn.setProperty("class", "music-icon-btn")
        self.bg_cycle_btn.setFixedSize(28, 28)
        self.bg_cycle_btn.setIcon(load_svg_icon("photo_contrast.svg", "#cbd5e1", 15))
        self.bg_cycle_btn.setToolTip("Tuval Zeminini Değiştir (Koyu / Dama / Açık)")
        self._bg_modes = ["dark", "checker", "light"]
        self._bg_idx = 0
        self.bg_cycle_btn.clicked.connect(self._cycle_canvas_bg)
        top_bar.addWidget(self.bg_cycle_btn)

        self.out_folder_btn = QPushButton()
        self.out_folder_btn.setProperty("class", "music-icon-btn")
        self.out_folder_btn.setFixedSize(28, 28)
        self.out_folder_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 15))
        self.out_folder_btn.setToolTip("Üretilen görseller klasörünü aç")
        self.out_folder_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", str(get_photo_output_dir())]))
        top_bar.addWidget(self.out_folder_btn)

        self.log_btn = QPushButton("Loglar")
        self.log_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 13))
        self.log_btn.setProperty("class", "mini-btn")
        self.log_btn.setCheckable(True)
        self.log_btn.toggled.connect(self._set_console_visible)
        top_bar.addWidget(self.log_btn)

        self.model_pill_btn = QPushButton("Model Seçilmedi ◀")
        self.model_pill_btn.setProperty("class", "music-model-pill")
        self.model_pill_btn.setCheckable(True)
        self.model_pill_btn.setIcon(load_svg_icon("music_sliders.svg", "#58a6ff", 15))
        self.model_pill_btn.toggled.connect(self._toggle_model_drawer)
        top_bar.addWidget(self.model_pill_btn)

        r.addLayout(top_bar)
        r.addLayout(edit_bar)
        r.addWidget(self.mask_sub_bar)

        # Orta Gövde: Sol Canvas + Film Şeridi | Sağ Kayar Model Çekmecesi
        mid_row = QHBoxLayout()
        mid_row.setContentsMargins(0, 0, 0, 0)
        mid_row.setSpacing(10)

        center_col = QVBoxLayout()
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(8)

        self.canvas = InteractivePhotoCanvas(self)
        self.canvas.zoom_changed.connect(self._on_canvas_zoom_changed)
        self.canvas.file_dropped.connect(self._import_external_image)
        self.canvas.save_clicked.connect(self._export_current_image)
        self.canvas.compare_toggled.connect(self._on_compare_toggled)
        self.canvas.delete_clicked.connect(self._delete_current_image)
        self.canvas.mask_changed.connect(self._on_canvas_mask_changed)
        center_col.addWidget(self.canvas, 1)

        # Açılır / Kapanır Canlı Motor Log Konsolu
        self.console_frame = QFrame()
        self.console_frame.setProperty("class", "settings-group")
        self.console_frame.setVisible(False)
        cfl = QVBoxLayout(self.console_frame)
        cfl.setContentsMargins(8, 6, 8, 6)
        cfl.setSpacing(4)
        ch = QHBoxLayout()
        self.console_title_lbl = QLabel(">_ Görsel Motoru Logları (sd-cli / Cortiq)")
        self.console_title_lbl.setProperty("role", "section-title")
        ch.addWidget(self.console_title_lbl, 1)
        self.console_copy_btn = QPushButton("Kopyala"); self.console_copy_btn.setProperty("class", "mini-btn"); self.console_copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.console_box.toPlainText()))
        self.console_clr_btn = QPushButton("Temizle"); self.console_clr_btn.setProperty("class", "mini-btn"); self.console_clr_btn.clicked.connect(lambda: self.console_box.clear())
        b_hd = QPushButton(""); b_hd.setProperty("class", "mini-btn"); b_hd.setFixedWidth(26); b_hd.clicked.connect(lambda: self._set_console_visible(False))
        b_hd.setIcon(load_svg_icon("photo_clear_mask.svg", "#f87171", 14))
        for wb in (self.console_copy_btn, self.console_clr_btn, b_hd):
            ch.addWidget(wb)
        cfl.addLayout(ch)
        self.console_box = QTextEdit()
        self.console_box.setObjectName("TerminalBox")
        self.console_box.setReadOnly(True)
        self.console_box.setFixedHeight(140)
        cfl.addWidget(self.console_box)
        center_col.addWidget(self.console_frame)

        # Alt Galeri / Film Şeridi (+ İçe Aktar + Üretilenler)
        strip_frame = QFrame()
        strip_frame.setProperty("class", "music-player-deck")
        strip_frame.setFixedHeight(96)
        sl = QHBoxLayout(strip_frame)
        sl.setContentsMargins(8, 6, 8, 6)
        sl.setSpacing(8)

        self.import_btn = QPushButton(" İçe Aktar")
        self.import_btn.setProperty("class", "photo-import-tile")
        self.import_btn.setFixedSize(88, 74)
        self.import_btn.setIcon(load_svg_icon("photo_import.svg", "#60a5fa", 20))
        self.import_btn.setIconSize(QSize(20, 20))
        self.import_btn.setToolTip("Bilgisayardan bir görsel açıp tuvalde filtrele veya Magic Edit ile düzenle")
        self.import_btn.clicked.connect(self._pick_import_image)
        sl.addWidget(self.import_btn)

        self.gallery_scroll = _HorizontalWheelScrollArea()
        self.gallery_scroll.setWidgetResizable(True)
        self.gallery_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.gallery_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.gallery_inner = QWidget()
        self.gallery_layout = QHBoxLayout(self.gallery_inner)
        self.gallery_layout.setContentsMargins(0, 0, 0, 0)
        self.gallery_layout.setSpacing(6)
        self.gallery_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.gallery_scroll.setWidget(self.gallery_inner)
        sl.addWidget(self.gallery_scroll, 1)

        center_col.addWidget(strip_frame)
        mid_row.addLayout(center_col, 1)

        # Sağdan Kayan Model & Donanım Çekmecesi
        self.model_drawer = PhotoModelDrawerPanel(self)
        self.model_drawer.setMinimumWidth(0)
        self.model_drawer.setMaximumWidth(0)
        self.model_drawer.setVisible(False)
        self.model_drawer.config_changed.connect(self._on_model_drawer_changed)
        self.model_drawer.hardware_alloc_changed.connect(lambda _d: self.hardware_changed.emit())
        self.model_drawer.close_requested.connect(lambda: self.model_pill_btn.setChecked(False))
        self.model_drawer.refresh_requested.connect(self._refresh_models)
        self.model_combo = self.model_drawer.model_combo
        mid_row.addWidget(self.model_drawer)

        r.addLayout(mid_row, 1)

        splitter.addWidget(right_wrap)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter)
        self.retranslate_ui()

    # ==================== Etkileşim & Yardımcılar ====================
    def retranslate_ui(self):
        self._update_model_pill()
        if not self._is_generating:
            self.status_lbl.setText(i18n.tr("photo.status_ready", "Durum: Hazır"))
            self.progress_bar.setFormat(i18n.tr("photo.ready", "Hazır"))
        self.lbl_p.setText(i18n.tr("photo.prompt_label", "POZİTİF İSTEM"))
        self.prompt_text.setPlaceholderText(i18n.tr("photo.prompt_placeholder", "Hayal ettiğiniz görseli detaylı tarif edin..."))
        self.lbl_n.setText(i18n.tr("photo.neg_label", "NEGATİF İSTEM"))
        self.neg_edit.setPlaceholderText(i18n.tr("photo.neg_placeholder", "Hariç tutulacaklar..."))
        self._update_ref_header_label()
        self.b_use_cv.setText(i18n.tr("photo.add_canvas_btn", "+ Tuvali Ekle"))
        self.b_use_cv.setToolTip(i18n.tr("photo.add_canvas_tip", "Ortadaki tuvaldeki aktif görseli referans listesine ekle"))
        self.b_clr_refs.setText(i18n.tr("photo.clear", "Temizle"))
        self.ref_drop.set_count(len(self._ref_images), 4)
        self.ref_match_ratio_chk.setText(i18n.tr("photo.match_ratio", "Oranı koru"))
        self.ref_match_ratio_chk.setToolTip(i18n.tr("photo.match_ratio_tip", "Çıktı oranını 1. referansa uydurur."))

        ref_eff_labels = [
            i18n.pick("Referans: Oto (Model Yöntemi)", "Ref: Auto (Model Native)"),
            i18n.pick("Hafif Benzerlik / Rötuş (0.40)", "Subtle Ref / Retouch (0.40)"),
            i18n.pick("Dengeli Referans (0.58)", "Balanced Ref (0.58)"),
            i18n.pick("Yaratıcı / Güçlü Değişim (0.75)", "Creative Ref (0.75)"),
            i18n.pick("Çoklu Ref / Karma (-r)", "Multi-Ref / Mix (-r)"),
        ]
        for i_r, txt_r in enumerate(ref_eff_labels):
            if i_r < self.ref_effect_combo.count():
                self.ref_effect_combo.setItemText(i_r, txt_r)

        magic_mode_labels = [
            i18n.pick("⚡ Akıllı Oto (Yüzü Koru)", "⚡ Smart Auto (Keep Face)"),
            i18n.pick("🧩 Ref-Edit (-r)", "🧩 Native Ref-Edit (-r)"),
            i18n.pick("✨ Hafif Rötuş (0.35)", "✨ Subtle Edit (0.35)"),
            i18n.pick("🪄 Restorasyon (0.25)", "🪄 Restore Photo (0.25)"),
            i18n.pick("🎨 Orta Değişim (0.55)", "🎨 Medium Edit (0.55)"),
        ]
        for i_m, txt_m in enumerate(magic_mode_labels):
            if i_m < self.magic_mode_combo.count():
                self.magic_mode_combo.setItemText(i_m, txt_m)

        self.ai_prompt_btn.setText(i18n.tr("photo.ai_write", "AI Yaz"))
        self.ai_prompt_btn.setToolTip(i18n.tr("photo.ai_write_tip", "Yerel LLM ile istem yaz"))
        self.b_clrp.setText(i18n.tr("photo.clear", "Temizle"))
        self.tool_tabs.setTabText(0, i18n.tr("photo.tab_style", "Stil"))
        self.tool_tabs.setTabText(1, i18n.tr("photo.tab_size", "Boyut"))
        self.tool_tabs.setTabText(2, i18n.tr("photo.tab_filters", "Filtreler"))
        self.tool_tabs.setTabText(3, i18n.tr("photo.tab_file", "Dosya"))
        if hasattr(self, "pro_tools_btn"):
            self.pro_tools_btn.setText(i18n.pick("✨ Pro Araçlar ▾", "✨ Pro Tools ▾"))
        if hasattr(self, "outpaint_btn"):
            self.outpaint_btn.setText(i18n.pick("Genişlet ▾", "Outpaint ▾"))
            self.outpaint_btn.setToolTip(i18n.pick(
                "Outpainting: Tuvali seçtiğiniz yöne doğru genişletir ve otomatik maske hazırlar",
                "Outpainting: Expand canvas in chosen direction with an automatic mask",
            ))
        if hasattr(self, "style_clr_btn"):
            self.style_clr_btn.setText(i18n.tr("photo.clear", "Temizle"))
        if not self._selected_styles and hasattr(self, "sel_styles_lbl"):
            self.sel_styles_lbl.setText(i18n.tr("photo.no_style_selected", "Seçili stil yok"))
        if hasattr(self, "base_res_lbl"):
            self.base_res_lbl.setText(i18n.tr("photo.base_res_label", "Temel Çözünürlük:"))
        if hasattr(self, "custom_res_lbl"):
            self.custom_res_lbl.setText(i18n.tr("photo.custom_label", "Özel:"))
        if hasattr(self, "filter_presets_lbl"):
            self.filter_presets_lbl.setText(i18n.tr("photo.filter_presets_title", "FİLTRE PRESETLERİ"))
        if hasattr(self, "filter_reset_btn"):
            self.filter_reset_btn.setText(i18n.tr("photo.reset_btn", "Sıfırla"))
        if hasattr(self, "out_fmt_lbl"):
            self.out_fmt_lbl.setText(i18n.tr("photo.out_format_label", "Çıktı Formatı:"))
        if hasattr(self, "fname_mode_lbl"):
            self.fname_mode_lbl.setText(i18n.tr("photo.filename_mode_label", "Dosya Adlandırma:"))
        if hasattr(self, "_name_btns"):
            if "prompt" in self._name_btns:
                self._name_btns["prompt"].setText(i18n.tr("photo.name_from_prompt", "Prompttan"))
            if "date" in self._name_btns:
                self._name_btns["date"].setText(i18n.tr("photo.name_from_date", "Tarih-Saat"))

        for s_i in (1, 2, 3, 4):
            if s_i in self._stage_pills:
                self._stage_pills[s_i].setText(i18n.tr(f"photo.stage_{s_i}", self._stage_pills[s_i].text()))

        self.gen_btn.setText("  " + i18n.tr("photo.generate", "GÖRSEL ÜRET"))
        self.stop_btn.setText(i18n.tr("photo.stop", "Durdur"))

        if self._orig_pil is None:
            self.canvas_info_lbl.setText(f"{i18n.tr('photo.canvas_empty', 'Tuval Boş')}  |  %100")
        self.canvas_info_lbl.setToolTip(i18n.tr("photo.canvas_fit_tip", "Görseli ekrana sığdır"))
        self.undo_btn.setToolTip(i18n.tr("photo.undo_tip", "Geri Al"))
        self.redo_btn.setToolTip(i18n.tr("photo.redo_tip", "İleri Al"))
        self.split_view_btn.setToolTip(i18n.tr("photo.split_tip", "Öncesi / Sonrası Karşılaştırma Perdesi"))
        self.var_subtle_btn.setToolTip(i18n.tr("photo.var_subtle_tip", "Hafif Varyasyon"))
        self.var_strong_btn.setToolTip(i18n.tr("photo.var_strong_tip", "Güçlü Varyasyon"))
        self.restore_meta_btn.setText(i18n.tr("photo.recipe_btn", "Tarif"))
        self.restore_meta_btn.setToolTip(i18n.tr("photo.recipe_tip", "PNG tarifini geri yükle"))

        self.magic_edit_input.setPlaceholderText(i18n.tr("photo.magic_placeholder", "Sihirli Düzenleme..."))
        self.magic_enhance_btn.setToolTip(i18n.tr("photo.enhance_tip", "İstemi zenginleştir"))
        self.mask_brush_btn.setText(i18n.tr("photo.mask_btn", "Maske"))
        self.mask_brush_btn.setToolTip(i18n.tr("photo.mask_tip", "Inpaint Maske Fırçası"))
        self.magic_go_btn.setText(i18n.tr("photo.magic_apply", "Uygula"))
        if hasattr(self, "lbl_bsz"):
            self.lbl_bsz.setText(i18n.tr("photo.brush_lbl", "Fırça:"))
        if hasattr(self, "lbl_fth"):
            self.lbl_fth.setText(i18n.tr("photo.feather_lbl", "Yumuşatma:"))
        self.mask_feather_spin.setToolTip(i18n.tr("photo.feather_tip", "Maske kenar yumuşatma"))
        self.mask_invert_btn.setText(i18n.tr("photo.invert_btn", "Ters Çevir"))
        self.mask_invert_btn.setToolTip(i18n.tr("photo.invert_tip", "Maskeyi ters çevir"))
        self.mask_clear_btn.setText(i18n.tr("photo.clear", "Temizle"))
        self.mask_clear_btn.setToolTip(i18n.tr("photo.clear_mask_tip", "Maskeyi temizle"))

        self.upscale_btn.setText(i18n.tr("photo.upscale", "Upscale"))
        self.upscale_btn.setToolTip(i18n.tr("photo.upscale_tip", "2x Büyüt"))
        self.remix_btn.setToolTip(i18n.tr("photo.remix_tip", "Remix"))
        self.to_video_btn.setToolTip(i18n.tr("photo.to_video_tip", "Video Studio I2V"))
        self.grid_btn.setToolTip(i18n.tr("photo.grid_tip", "Izgara"))
        self.bg_cycle_btn.setToolTip(i18n.tr("photo.bg_cycle_tip", "Zemin Değiştir"))
        self.out_folder_btn.setToolTip(i18n.tr("photo.folder_tip", "Klasörü Aç"))
        self.log_btn.setText(i18n.tr("photo.logs", "Loglar"))
        self.import_btn.setText(" " + i18n.tr("photo.import_btn", "İçe Aktar"))
        self.import_btn.setToolTip(i18n.tr("photo.import_tip", "Görsel İçe Aktar"))
        if hasattr(self, "console_title_lbl"):
            self.console_title_lbl.setText(i18n.tr("photo.console_title", ">_ Görsel Motoru Logları"))
        if hasattr(self, "console_copy_btn"):
            self.console_copy_btn.setText(i18n.tr("photo.copy_btn", "Kopyala"))
        if hasattr(self, "console_clr_btn"):
            self.console_clr_btn.setText(i18n.tr("photo.clear", "Temizle"))
        if self._ref_images:
            self._rebuild_ref_slots()
        else:
            self._refresh_ref_capability_ui()

    def sync_hardware_from_config(self):
        if hasattr(self, "model_drawer"):
            self.model_drawer.sync_hardware_from_config()
            self._update_model_pill()

    def select_model_by_path(self, model_path: str):
        self._refresh_models()
        self.model_drawer.select_model_path(model_path)
        self._update_model_pill()

    # ==================== Üretim, Magic Edit ve Upscaler ====================
    def _begin_busy_ui(self, label: str):
        self._is_generating = True
        self._gen_start_ts = time.monotonic()
        self._gen_cur_pct = 5
        self._gen_cur_stage_lbl = label
        self.gen_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.magic_go_btn.setEnabled(False)
        self.upscale_btn.setEnabled(False)
        if hasattr(self, "outpaint_btn"):
            self.outpaint_btn.setEnabled(False)
        self.elapsed_lbl.setText("⏱ 00:00")
        self.elapsed_lbl.setVisible(True)
        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar); self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat(f"%5  •  {label}  •  ⏱ 00:00")
        self._update_stage_pills(1)
        self._gen_timer.start()
        self.model_pill_btn.setChecked(False)

    def _check_missing_before_run(self, cfg: dict) -> bool:
        b_chk = check_bundle_missing_components(cfg.get("folder_path", ""), "photo")
        if b_chk and (b_chk.get("missing_components") or b_chk.get("corrupt_files") or b_chk.get("missing_shards")):
            dlg = MissingComponentsDialog(b_chk, "photo", self.download_manager, parent=self)
            dlg.open_downloads_requested.connect(self.open_downloads_requested.emit)
            dlg.exec()
            if not dlg.proceed_anyway:
                if dlg.queued_downloads > 0:
                    self.status_lbl.setText(f"⬇ {dlg.queued_downloads} eksik görsel bileşeni indirme kuyruğuna eklendi.")
                return False
        return True

    @staticmethod
    def _fit_dims_to_reference(img_path: str, base_w: int, base_h: int) -> tuple:
        try:
            with Image.open(img_path) as im:
                rw, rh = im.size
            if rw > 0 and rh > 0:
                target_area = max(512 * 512, min(1536 * 1536, base_w * base_h))
                ratio = rw / float(rh)
                nh = (target_area / ratio) ** 0.5
                nw = nh * ratio
                aw = max(256, min(1920, int(round(nw / 64.0)) * 64))
                ah = max(256, min(1920, int(round(nh / 64.0)) * 64))
                return aw, ah
        except Exception:
            pass
        return base_w, base_h

    def _start_generation(self):
        if self._is_generating:
            return
        cfg = self.model_drawer.collect_config()
        if not cfg.get("model_path"):
            self.model_pill_btn.setChecked(True)
            self.status_lbl.setText("⚠ Sağ panelden bir görsel modeli seçin.")
            return
        if not self._check_missing_before_run(cfg):
            return
        prompt = self.prompt_text.toPlainText().strip()
        if not prompt and not self._selected_styles and not self._ref_images:
            self.status_lbl.setText("⚠ Lütfen bir pozitif istem veya stil seçin.")
            self.prompt_text.setFocus()
            return

        out_w, out_h = self.w_spin.value(), self.h_spin.value()
        extra_ref_cfg = {}
        if self._ref_images:
            if self.ref_match_ratio_chk.isChecked():
                out_w, out_h = self._fit_dims_to_reference(self._ref_images[0], out_w, out_h)
            rm_choice = self.ref_effect_combo.currentData()
            if isinstance(rm_choice, tuple) and len(rm_choice) == 2:
                chosen_rm, chosen_str = rm_choice
                if chosen_rm != "auto" or cfg.get("ref_mode", "auto") == "auto":
                    extra_ref_cfg["ref_mode"] = chosen_rm
                extra_ref_cfg["strength"] = float(chosen_str)

        cfg.update({
            "prompt": prompt,
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": list(self._selected_styles),
            "ref_image": self._ref_images[0] if self._ref_images else "",
            "ref_images": list(self._ref_images),
            "width": out_w,
            "height": out_h,
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
            **extra_ref_cfg,
        })
        self.model_store.set_last_selected("photo", cfg["model_path"])
        self._begin_busy_ui("Hazırlık")
        self.status_lbl.setText("Görsel sentezi başlatılıyor...")
        threading.Thread(target=self.engine_mgr.generate_image, args=(cfg,), daemon=True).start()

    def _run_magic_edit(self):
        if self._is_generating:
            return
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText("⚠ Düzenleme için önce tuvalde bir görsel olmalı (üretin veya İçe Aktar ile açın).")
            return
        mode_data = self.magic_mode_combo.currentData() or ("subtle", "init_img", 0.45)
        edit_mode, chosen_ref_mode, chosen_strength = mode_data
        edit_txt = self.magic_edit_input.text().strip()
        if not edit_txt and edit_mode != "restore":
            self.magic_edit_input.setFocus()
            self.status_lbl.setText("⚠ Üstteki düzenleme kutusuna yapmak istediğiniz değişikliği yazın (Restorasyon modunda boş bırakabilirsiniz).")
            return

        cfg = self.model_drawer.collect_config()
        if not cfg.get("model_path"):
            self.model_pill_btn.setChecked(True)
            self.status_lbl.setText("⚠ Düzenleme için sağ panelden bir görsel modeli seçin.")
            return
        if not self._check_missing_before_run(cfg):
            return

        # Tuvaldeki görselin mevcut boyutlarını koru (64'ün katına hizala, aşırı dev fotoğrafları güvenli 1536 sınırına ölçekle)
        orig_w = self._orig_pil.width if self._orig_pil else self.w_spin.value()
        orig_h = self._orig_pil.height if self._orig_pil else self.h_spin.value()
        scale_down = min(1.0, 1536.0 / float(max(orig_w, orig_h, 1)))
        ew = max(256, min(1536, int(round((orig_w * scale_down) / 64.0)) * 64))
        eh = max(256, min(1536, int(round((orig_h * scale_down) / 64.0)) * 64))

        # Kanvas üzerinde maske boyandıysa geçici maske PNG'si olarak dışa aktar
        mask_file = ""
        if self.canvas.has_mask():
            tmp_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_masks"))
            tmp_dir.mkdir(parents=True, exist_ok=True)
            mp = str(tmp_dir / f"mask_{int(time.time() * 1000)}.png")
            if self.canvas.export_mask_png(mp):
                mask_file = mp
            if self.mask_brush_btn.isChecked():
                self.mask_brush_btn.setChecked(False)

        # Kanvas düzenlemesinde aktif görsel ana kaynaktır; Ref-Edit veya Edit-modeli Oto modunda ek sol referansları dahil et
        self._last_before_path = os.path.abspath(self._current_image_path)
        canvas_abs = self._last_before_path
        native_edit_presets = ("qwen_image_edit", "qwen_image_edit_turbo", "flux3_klein", "flux_kontext")
        is_native_edit = str(cfg.get("preset_key") or "") in native_edit_presets
        if (chosen_ref_mode == "ref_image" or (chosen_ref_mode == "auto" and is_native_edit)) and not mask_file:
            edit_refs = [canvas_abs] + [p for p in self._ref_images if p != canvas_abs]
        else:
            edit_refs = [canvas_abs]

        cfg.update({
            "prompt": edit_txt,
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": [],
            "ref_image": canvas_abs,
            "ref_images": edit_refs,
            "ref_mode": "init_img" if mask_file else chosen_ref_mode,
            "edit_mode": edit_mode,
            "strength": float(chosen_strength),
            "mask_path": mask_file,
            "mask_feather": self.mask_feather_spin.value() if hasattr(self, "mask_feather_spin") else 10,
            "width": ew,
            "height": eh,
            "batch_count": 1,
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
        })
        lbl_tag = "Inpaint Mask" if mask_file else ("Restorasyon" if edit_mode == "restore" else "Magic Edit")
        self._begin_busy_ui(lbl_tag)
        self.status_lbl.setText(f"✨ {lbl_tag} uygulanıyor (güç={chosen_strength:.2f}): {(edit_txt or 'Fotoğraf restorasyonu')[:50]}...")
        threading.Thread(target=self.engine_mgr.generate_image, args=(cfg,), daemon=True).start()

    def _run_upscale(self):
        if self._is_generating:
            return
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText("⚠ Büyütmek için önce tuvalde bir görsel seçin.")
            return
        cfg = self.model_drawer.collect_config()
        self._begin_busy_ui("Upscaler")
        self.status_lbl.setText("🔍 Görsel 2x büyütülüyor...")
        threading.Thread(
            target=self.engine_mgr.upscale_image,
            args=(self._current_image_path, cfg.get("upscale_model", ""), cfg.get("backend", "vulkan"), cfg.get("dit_gpu", "auto"), 2),
            daemon=True
        ).start()

    def _update_stage_pills(self, active_idx: int, failed: bool = False):
        self._gen_stage_idx = active_idx
        for idx, pill in self._stage_pills.items():
            if active_idx == 0:
                cls = "stage-pill-idle"
            elif active_idx >= 5 or idx < active_idx:
                cls = "stage-pill-done"
            elif idx == active_idx:
                cls = "stage-pill-err" if failed else "stage-pill-active"
            else:
                cls = "stage-pill-idle"
            if pill.property("class") != cls:
                pill.setProperty("class", cls)
                pill.style().unpolish(pill); pill.style().polish(pill)

    def _tick_gen_clock(self):
        if not self._is_generating or self._gen_start_ts <= 0:
            return
        t_str = fmt_mmss(time.monotonic() - self._gen_start_ts)
        self.elapsed_lbl.setText(f"⏱ {t_str}")
        self.progress_bar.setFormat(f"%{self._gen_cur_pct}  •  {self._gen_cur_stage_lbl}  •  ⏱ {t_str}")

    @pyqtSlot(int, str)
    def _on_stage_changed(self, s_idx: int, title: str):
        self._gen_cur_stage_lbl = title
        self._update_stage_pills(s_idx)
        self._tick_gen_clock()

    @pyqtSlot(int, str)
    def _on_progress(self, pct: int, msg: str):
        self._gen_cur_pct = max(0, min(100, pct))
        self.progress_bar.setValue(self._gen_cur_pct)
        self.status_lbl.setText(msg)
        self.canvas.update_live_preview_text(f"CANLI ÖNİZLEME • {msg}")
        self._tick_gen_clock()

    @pyqtSlot(str)
    def _on_engine_log(self, line: str):
        self.console_box.append(translate_log_text(line))

    @pyqtSlot(str)
    def _on_live_preview(self, preview_path: str):
        if os.path.isfile(preview_path):
            pix = QPixmap(preview_path)
            if not pix.isNull():
                self.canvas.set_live_preview(pix, f"CANLI ÖNİZLEME • {self._gen_cur_stage_lbl} (%{self._gen_cur_pct}) — Üretim sürüyor...")

    @pyqtSlot(dict)
    def _on_image_generated(self, rec: dict):
        self.library.add_item(rec)
        self._reset_filters()
        self._open_item_on_canvas(rec)

    @pyqtSlot(bool, str)
    def _on_gen_finished(self, ok: bool, msg: str):
        self._is_generating = False
        self._gen_timer.stop()
        t_str = fmt_mmss(time.monotonic() - self._gen_start_ts) if self._gen_start_ts > 0 else "00:00"
        self.stop_btn.setVisible(False)
        self.gen_btn.setVisible(True)
        self.magic_go_btn.setEnabled(True)
        self.upscale_btn.setEnabled(True)
        if hasattr(self, "outpaint_btn"):
            self.outpaint_btn.setEnabled(True)
        self.elapsed_lbl.setText(f"⏱ {t_str}")
        self.status_lbl.setText(msg)

        if ok:
            self.progress_bar.setValue(100)
            self.progress_bar.setProperty("class", "load-bar-ready")
            self.progress_bar.setFormat(f"✓ Tamamlandı  •  {t_str}")
            self._update_stage_pills(5)
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setProperty("class", "vram-bar-over")
            self.progress_bar.setFormat(f"Hata / Durduruldu  •  {t_str}")
            self._update_stage_pills(max(1, self._gen_stage_idx), failed=True)
            self._set_console_visible(True)
            if self._orig_pil is not None:
                self._apply_filters_to_canvas(reset_view=True)
        self.progress_bar.style().unpolish(self.progress_bar); self.progress_bar.style().polish(self.progress_bar)

    def _run_quick_variation(self, strength_val: float):
        if self._is_generating:
            return
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText(i18n.pick("⚠ Varyasyon için tuvalde bir görsel olmalı.", "⚠ Need an image on canvas."))
            return
        cfg = self.model_drawer.collect_config()
        if not cfg.get("model_path"):
            self.model_pill_btn.setChecked(True)
            self.status_lbl.setText(i18n.pick("⚠ Lütfen sağ panelden bir görsel modeli seçin.", "⚠ Select a model first."))
            return
        if not self._check_missing_before_run(cfg):
            return

        orig_w = self._orig_pil.width if self._orig_pil else self.w_spin.value()
        orig_h = self._orig_pil.height if self._orig_pil else self.h_spin.value()
        scale_down = min(1.0, 1536.0 / float(max(orig_w, orig_h, 1)))
        ew = max(256, min(1536, int(round((orig_w * scale_down) / 64.0)) * 64))
        eh = max(256, min(1536, int(round((orig_h * scale_down) / 64.0)) * 64))

        canvas_abs = os.path.abspath(self._current_image_path)
        self._last_before_path = canvas_abs
        p_txt = (
            self.magic_edit_input.text().strip()
            or self.prompt_text.toPlainText().strip()
            or self._cached_img_meta.get("prompt", "").strip()
            or "high quality detailed photograph, natural lighting"
        )
        cfg.update({
            "prompt": p_txt,
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": [],
            "ref_image": canvas_abs,
            "ref_images": [canvas_abs],
            "ref_mode": "init_img",
            "edit_mode": "variation",
            "strength": float(strength_val),
            "mask_path": "",
            "width": ew,
            "height": eh,
            "seed": -1,
            "batch_count": 1,
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
        })
        self._begin_busy_ui(f"Varyasyon ({strength_val:.2f})")
        self.status_lbl.setText(f"🎲 Varyasyon üretiliyor (güç={strength_val:.2f}, {ew}×{eh})...")
        threading.Thread(target=self.engine_mgr.generate_image, args=(cfg,), daemon=True).start()

    def _run_outpaint(self, mode: str):
        if self._is_generating:
            return
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText(i18n.pick("⚠ Genişletmek için önce tuvalde bir görsel olmalı.", "⚠ Need an image on canvas first."))
            return
        cfg = self.model_drawer.collect_config()
        if not cfg.get("model_path"):
            self.model_pill_btn.setChecked(True)
            self.status_lbl.setText(i18n.pick("⚠ Önce sağ panelden bir görsel modeli seçin.", "⚠ Select a model first."))
            return
        if not self._check_missing_before_run(cfg):
            return

        orig_w = self._orig_pil.width if self._orig_pil else self.w_spin.value()
        orig_h = self._orig_pil.height if self._orig_pil else self.h_spin.value()
        pl = pr = pt = pb = 0
        if mode == "wide":
            pl = pr = max(64, int(orig_w * 0.35))
        elif mode == "tall":
            pt = pb = max(64, int(orig_h * 0.35))
        elif mode == "right":
            pr = max(64, int(orig_w * 0.40))
        elif mode == "left":
            pl = max(64, int(orig_w * 0.40))
        else:
            pl = pr = max(64, int(orig_w * 0.25))
            pt = pb = max(64, int(orig_h * 0.25))

        tmp_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_masks"))
        try:
            init_p, mask_p, ow, oh = prepare_outpaint_canvas(
                self._current_image_path,
                pad_left=pl, pad_right=pr, pad_top=pt, pad_bottom=pb,
                out_dir=tmp_dir,
            )
        except Exception as e:
            self.status_lbl.setText(f"⚠ Outpaint hazırlık hatası: {e}")
            return

        self._last_before_path = os.path.abspath(self._current_image_path)
        p_txt = (
            self.magic_edit_input.text().strip()
            or self.prompt_text.toPlainText().strip()
            or self._cached_img_meta.get("prompt", "").strip()
            or "seamless natural extension of the scene, matching lighting, colors, perspective and photographic detail"
        )
        cfg.update({
            "prompt": p_txt,
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": [],
            "ref_image": init_p,
            "ref_images": [init_p],
            "ref_mode": "init_img",
            "edit_mode": "outpaint",
            "strength": 0.82,
            "mask_path": mask_p,
            "mask_feather": 16,
            "width": ow,
            "height": oh,
            "batch_count": 1,
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
        })
        self._begin_busy_ui("Outpaint")
        self.status_lbl.setText(i18n.pick(f"⤢ Tuval genişletiliyor (Outpaint • {ow}×{oh})...", f"⤢ Outpainting canvas ({ow}×{oh})..."))
        threading.Thread(target=self.engine_mgr.generate_image, args=(cfg,), daemon=True).start()

    def _collect_current_photo_params(self) -> dict:
        cfg = self.model_drawer.collect_config()
        cfg.update({
            "prompt": self.prompt_text.toPlainText().strip(),
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": list(self._selected_styles),
            "ref_image": self._ref_images[0] if self._ref_images else "",
            "ref_images": list(self._ref_images),
            "width": self.w_spin.value(),
            "height": self.h_spin.value(),
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
        })
        return cfg

    def _llm_gateway_info(self) -> tuple:
        if self.llm_engine and self.llm_engine.is_running():
            from core.api_gateway import resolve_llm_endpoint
            port, key = resolve_llm_endpoint(self.gateway, self.llm_engine)
            return f"http://127.0.0.1:{port}", key, (self.llm_engine.current_model_name or "local-model")
        return "", "", ""

    def _open_render_queue_dialog(self):
        from ui.widgets.studio_pro_dialogs import RenderQueueDialog
        dlg = RenderQueueDialog(default_kind="photo", current_params=self._collect_current_photo_params(), parent=self)
        dlg.exec()

    def _open_xy_grid_dialog(self):
        from ui.widgets.studio_pro_dialogs import XYGridDialog
        dlg = XYGridDialog(base_params=self._collect_current_photo_params(), parent=self)
        dlg.grid_created.connect(lambda p: self._import_external_image(p) if hasattr(self, "_import_external_image") else None)
        dlg.exec()

    def _open_lora_dataset_dialog(self):
        from ui.widgets.studio_pro_dialogs import LoRADatasetDialog
        gw, key, mname = self._llm_gateway_info()
        dlg = LoRADatasetDialog(gateway_url=gw, api_key=key, model_name=mname, parent=self)
        dlg.exec()

    def _open_director_dialog(self):
        from ui.widgets.studio_pro_dialogs import DirectorStudioDialog
        gw, key, mname = self._llm_gateway_info()
        dlg = DirectorStudioDialog(gateway_url=gw, api_key=key, model_name=mname, parent=self)
        dlg.exec()
