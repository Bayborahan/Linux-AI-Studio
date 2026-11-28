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
    QSizePolicy, QApplication
)
from PyQt6.QtGui import QPixmap, QIcon
from PyQt6.QtCore import (
    Qt, QSize, QTimer, pyqtSignal, pyqtSlot,
    QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
)
from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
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


from PyQt6.QtCore import QObject, QEvent

class _NoWheelFilter(QObject):
    """Dikey kaydırma sırasında fare tekerleğinin kaydırıcı (slider) değerini kazara değiştirmesini engeller."""
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class _HorizontalWheelScrollArea(QScrollArea):
    """Üzerinde fare tekerleği çevrildiğinde dış pencereyi değil, yalnızca kendisini YATAY kaydırır."""
    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta:
            sb = self.horizontalScrollBar()
            sb.setValue(sb.value() - int(delta * 0.6))
            event.accept()
            return
        super().wheelEvent(event)


class _RefDropBox(QFrame):
    """Çoklu referans görsel için tıklanabilir & sürükle-bırak destekli ekleme kutusu (1-4 görsel)."""
    files_selected = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "photo-drop-zone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(8)

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(26, 26)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_lbl.setPixmap(load_svg_icon("photo_upload.svg", "#8f98a8", 16).pixmap(20, 20))

        self.text_lbl = QLabel("Referans görsel ekle veya sürükle (1–4 görsel karma)")
        self.text_lbl.setProperty("role", "model-meta")
        self.text_lbl.setWordWrap(True)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.text_lbl, 1)

    def set_count(self, cnt: int, max_cnt: int = 4):
        if cnt >= max_cnt:
            self.text_lbl.setText(f"Maksimum referans sayısına ulaşıldı ({cnt}/{max_cnt})")
        elif cnt > 0:
            self.text_lbl.setText(f"+ Başka görsel ekle veya sürükle ({cnt}/{max_cnt} • Karma için)")
        else:
            self.text_lbl.setText("Referans görsel ekle veya sürükle (1–4 görsel karma)")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            fps, _ = QFileDialog.getOpenFileNames(
                self, "Referans Görsel(ler) Seç", os.path.expanduser("~/Pictures"),
                "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            )
            if fps:
                self.files_selected.emit(fps)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            valid = [
                u.toLocalFile() for u in event.mimeData().urls()
                if os.path.isfile(u.toLocalFile()) and u.toLocalFile().lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp"))
            ]
            if valid:
                self.files_selected.emit(valid)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class PhotoStudioView(QWidget):
    hardware_changed = pyqtSignal()
    open_downloads_requested = pyqtSignal()
    send_to_video_i2v_requested = pyqtSignal(str)

    def __init__(self, llm_engine=None, gateway=None, download_manager=None, parent=None):
        super().__init__(parent)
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
        self.prompt_text.setFixedHeight(70)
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
        top_bar.addWidget(self.canvas_info_lbl)

        self.magic_edit_input = QLineEdit()
        self.magic_edit_input.setPlaceholderText(i18n.pick(
            "Tuval Düzenleme (örn: 'saçını uzat', 'eski fotoğrafı restore et', 'gökyüzünü gece yap')...",
            "Canvas Edit (e.g. 'make hair longer', 'restore old photo', 'turn sky to night')..."
        ))
        self.magic_edit_input.returnPressed.connect(self._run_magic_edit)
        top_bar.addWidget(self.magic_edit_input, 1)

        self.magic_mode_combo = QComboBox()
        self.magic_mode_combo.setFixedWidth(148)
        self.magic_mode_combo.addItem(i18n.pick("✨ Hafif Rötuş (0.45)", "✨ Subtle Edit (0.45)"), ("subtle", "init_img", 0.45))
        self.magic_mode_combo.addItem(i18n.pick("🪄 Restorasyon (0.28)", "🪄 Restore Photo (0.28)"), ("restore", "init_img", 0.28))
        self.magic_mode_combo.addItem(i18n.pick("🎨 Orta Değişim (0.62)", "🎨 Medium Edit (0.62)"), ("medium", "init_img", 0.62))
        self.magic_mode_combo.addItem(i18n.pick("🧩 Ref-Edit (-r)", "🧩 Native Ref-Edit (-r)"), ("ref_edit", "ref_image", 0.55))
        self.magic_mode_combo.setToolTip(i18n.pick(
            "Fotoğrafı ne kadar koruyarak düzenleyeceğinizi seçin:\n"
            "• Restorasyon (0.28): Fotoğrafı bozmadan netleştirir ve onarır.\n"
            "• Hafif Rötuş (0.45): Yüzü/kompozisyonu koruyarak saç, ışık veya ufak müdahaleler.\n"
            "• Orta Değişim (0.62): Kıyafet veya arka plan değişiklikleri.\n"
            "• Ref-Edit (-r): Qwen-Image / FLUX-3 Klein / Flux Kontext için yerel referans düzenleme.",
            "Choose preservation vs edit strength for the canvas image."
        ))
        top_bar.addWidget(self.magic_mode_combo)

        self.mask_brush_btn = QPushButton(i18n.pick("Maske", "Mask"))
        self.mask_brush_btn.setProperty("class", "mini-btn")
        self.mask_brush_btn.setCheckable(True)
        self.mask_brush_btn.setIcon(load_svg_icon("ui_brush.svg", "#c084fc", 14))
        self.mask_brush_btn.setToolTip(i18n.pick(
            "Bölgesel Inpaint Fırçası: Sol tıkla sadece değişecek bölgeyi boya (örn. saç), sağ tıkla sil. Boyanmayan yerler %100 korunur!",
            "Inpaint Mask Brush: Left-click to paint area to edit, right-click to erase. Unpainted areas stay 100% preserved!"
        ))
        self.mask_brush_btn.toggled.connect(self._on_mask_brush_toggled)
        top_bar.addWidget(self.mask_brush_btn)

        self.mask_size_spin = QSpinBox()
        self.mask_size_spin.setRange(10, 200)
        self.mask_size_spin.setSingleStep(8)
        self.mask_size_spin.setValue(48)
        self.mask_size_spin.setSuffix("px")
        self.mask_size_spin.setFixedWidth(64)
        self.mask_size_spin.setVisible(False)
        self.mask_size_spin.valueChanged.connect(lambda v: self.canvas.set_brush_size(v))
        top_bar.addWidget(self.mask_size_spin)

        self.mask_clear_btn = QPushButton("✖")
        self.mask_clear_btn.setProperty("class", "mini-btn")
        self.mask_clear_btn.setFixedWidth(26)
        self.mask_clear_btn.setToolTip(i18n.pick("Boyalı maskeyi temizle", "Clear painted mask"))
        self.mask_clear_btn.setVisible(False)
        self.mask_clear_btn.clicked.connect(lambda: self.canvas.clear_mask())
        top_bar.addWidget(self.mask_clear_btn)

        self.magic_go_btn = QPushButton("Uygula")
        self.magic_go_btn.setProperty("class", "primary-btn")
        self.magic_go_btn.setIcon(load_svg_icon("music_sparkles.svg", "#ffffff", 14))
        self.magic_go_btn.setToolTip("Tuvaldeki mevcut görsel üzerinde düzenleme / restorasyon / inpaint uygula")
        self.magic_go_btn.clicked.connect(self._run_magic_edit)
        top_bar.addWidget(self.magic_go_btn)

        self.upscale_btn = QPushButton("Upscale")
        self.upscale_btn.setProperty("class", "mini-btn")
        self.upscale_btn.setIcon(load_svg_icon("photo_upscale.svg", "#38bdf8", 14))
        self.upscale_btn.setToolTip("Tuvaldeki aktif görseli 2x (veya seçili ESRGAN ile) büyüt")
        self.upscale_btn.clicked.connect(self._run_upscale)
        top_bar.addWidget(self.upscale_btn)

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
        ct = QLabel(">_ Görsel Motoru Logları (sd-cli / Cortiq)")
        ct.setProperty("role", "section-title")
        ch.addWidget(ct, 1)
        b_cp = QPushButton("Kopyala"); b_cp.setProperty("class", "mini-btn"); b_cp.clicked.connect(lambda: QApplication.clipboard().setText(self.console_box.toPlainText()))
        b_cl = QPushButton("Temizle"); b_cl.setProperty("class", "mini-btn"); b_cl.clicked.connect(lambda: self.console_box.clear())
        b_hd = QPushButton("✖"); b_hd.setProperty("class", "mini-btn"); b_hd.setFixedWidth(26); b_hd.clicked.connect(lambda: self._set_console_visible(False))
        for wb in (b_cp, b_cl, b_hd):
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
        self.model_drawer.config_changed.connect(self._update_model_pill)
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

    # ==================== SOL PANEL SEKMELERİ ====================
    def _build_style_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        top_r = QHBoxLayout()
        self.sel_styles_lbl = QLabel("Seçili stil yok")
        self.sel_styles_lbl.setProperty("role", "model-meta")
        b_clr = QPushButton("Temizle"); b_clr.setProperty("class", "mini-btn"); b_clr.clicked.connect(self._clear_styles)
        top_r.addWidget(self.sel_styles_lbl, 1); top_r.addWidget(b_clr)
        vl.addLayout(top_r)

        for cat_name, items in STYLE_CATEGORIES:
            hdr = QLabel(cat_name)
            hdr.setProperty("role", "model-meta")
            vl.addWidget(hdr)

            grid = QGridLayout()
            grid.setHorizontalSpacing(6)
            grid.setVerticalSpacing(6)
            for idx, (sname, _) in enumerate(items):
                btn = QPushButton(sname)
                btn.setProperty("class", "photo-style-chip")
                btn.setCheckable(True)
                btn.toggled.connect(lambda chk, n=sname: self._on_style_toggled(n, chk))
                self._style_btns[sname] = btn
                grid.addWidget(btn, idx // 2, idx % 2)
            vl.addLayout(grid)

        vl.addStretch()
        return w

    def _build_size_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        icons = {"1:1": "□", "3:4": "▯", "4:3": "▭", "9:16": "▮", "16:9": "▬"}
        for idx, (ratio_lbl, _, _) in enumerate(ASPECT_RATIOS):
            btn = QPushButton(f"{icons.get(ratio_lbl, '□')}\n{ratio_lbl}")
            btn.setProperty("class", "photo-ratio-btn")
            btn.setCheckable(True)
            btn.setFixedHeight(54)
            btn.clicked.connect(lambda _c, r_k=ratio_lbl: self._select_aspect_ratio(r_k))
            self._ratio_btns[ratio_lbl] = btn
            grid.addWidget(btn, idx // 3, idx % 3)
        vl.addLayout(grid)

        vl.addWidget(QLabel("Temel Çözünürlük (Base Resolution):"))
        self.res_combo = QComboBox()
        self.res_combo.currentIndexChanged.connect(self._on_res_preset_changed)
        vl.addWidget(self.res_combo)

        cust_row = QHBoxLayout()
        cust_row.addWidget(QLabel("Özel:"))
        self.w_spin = QSpinBox(); self.w_spin.setRange(256, 2048); self.w_spin.setSingleStep(64); self.w_spin.setValue(1344)
        self.h_spin = QSpinBox(); self.h_spin.setRange(256, 2048); self.h_spin.setSingleStep(64); self.h_spin.setValue(768)
        cust_row.addWidget(self.w_spin, 1); cust_row.addWidget(QLabel("×")); cust_row.addWidget(self.h_spin, 1)
        vl.addLayout(cust_row)

        vl.addStretch()
        self._select_aspect_ratio("16:9")
        return w

    def _build_filters_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        hdr = QHBoxLayout()
        lbl = QLabel("FİLTRE PRESETLERİ")
        lbl.setProperty("role", "model-meta")
        b_rst = QPushButton("Sıfırla")
        b_rst.setProperty("class", "mini-btn")
        b_rst.setIcon(load_svg_icon("photo_reset.svg", "#cbd5e1", 13))
        b_rst.clicked.connect(self._reset_filters)
        hdr.addWidget(lbl, 1); hdr.addWidget(b_rst)
        vl.addLayout(hdr)

        # Yatay tekerlek izoleli hazır filtre önizleme şeridi (yazılar scrollbar üstünde net görünür)
        p_scroll = _HorizontalWheelScrollArea()
        p_scroll.setWidgetResizable(True)
        p_scroll.setFixedHeight(104)
        p_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        p_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        p_inner = QWidget()
        p_row = QHBoxLayout(p_inner)
        p_row.setContentsMargins(2, 2, 2, 8)
        p_row.setSpacing(7)
        for pname, pdict in FILTER_PRESETS:
            box = QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(3)
            tb = QPushButton()
            tb.setProperty("class", "photo-preset-tile")
            tb.setFixedSize(56, 56)
            tb.setIconSize(QSize(50, 50))
            tb.setText(pname[:2])
            tb.setToolTip(f"'{pname}' filtresini uygula")
            tb.clicked.connect(lambda _c, pd=pdict: self._apply_filter_preset(pd))
            self._preset_thumb_btns[pname] = tb
            lb = QLabel(pname)
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setProperty("role", "model-meta")
            lb.setFixedHeight(16)
            box.addWidget(tb, alignment=Qt.AlignmentFlag.AlignCenter)
            box.addWidget(lb)
            wrap = QWidget()
            wrap.setLayout(box)
            p_row.addWidget(wrap)
        p_row.addStretch()
        p_scroll.setWidget(p_inner)
        vl.addWidget(p_scroll)

        # 8 Canlı Filtre Kaydırıcısı (ekran görüntüsüyle birebir aynı 8 ayar)
        slider_specs = [
            ("brightness", "PARLAKLIK (BRIGHTNESS)", 0, 200, 100),
            ("contrast",   "KONTRAST (CONTRAST)",    0, 200, 100),
            ("saturate",   "DOYGUNLUK (SATURATE)",   0, 200, 100),
            ("sepia",      "SEPYA (SEPIA)",          0, 100, 0),
            ("grayscale",  "SİYAH-BEYAZ (GRAYSCALE)",0, 100, 0),
            ("blur",       "BULANIKLIK (BLUR)",      0, 20,  0),
            ("hue_rotate", "RENK TONU (HUE ROTATE)", -180, 180, 0),
            ("sharpen",    "KESKİNLEŞTİR (SHARPEN)", 0, 100, 0),
        ]
        for key, label, mn, mx, dv in slider_specs:
            r_h = QHBoxLayout()
            l_k = QLabel(label); l_k.setProperty("role", "model-meta")
            l_v = QLabel(str(dv)); l_v.setProperty("role", "model-meta")
            r_h.addWidget(l_k, 1); r_h.addWidget(l_v)
            vl.addLayout(r_h)

            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(mn, mx); sl.setValue(dv)
            sl.installEventFilter(self._wheel_filter)
            sl.valueChanged.connect(lambda val, k=key: self._on_filter_slider_changed(k, val))
            vl.addWidget(sl)
            self._filter_sliders[key] = sl
            self._filter_val_lbls[key] = l_v

        vl.addStretch()
        return w

    def _build_file_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 10, 6, 8)
        vl.setSpacing(10)

        vl.addWidget(QLabel("Çıktı Formatı:"))
        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(6)
        self._fmt_btns = {}
        for fk, flbl in [("png", "PNG"), ("jpeg", "JPEG"), ("webp", "WEBP")]:
            b = QPushButton(flbl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True)
            b.setChecked(fk == "png")
            b.clicked.connect(lambda _c, k=fk: self._set_out_format(k))
            self._fmt_btns[fk] = b
            fmt_row.addWidget(b, 1)
        vl.addLayout(fmt_row)

        vl.addWidget(QLabel("Dosya Adlandırma:"))
        nm_row = QHBoxLayout()
        nm_row.setSpacing(6)
        self._name_btns = {}
        for nk, nlbl in [("prompt", "Prompttan"), ("date", "Tarih-Saat")]:
            b = QPushButton(nlbl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True)
            b.setChecked(nk == "prompt")
            b.clicked.connect(lambda _c, k=nk: self._set_filename_mode(k))
            self._name_btns[nk] = b
            nm_row.addWidget(b, 1)
        vl.addLayout(nm_row)

        out_lbl = QLabel(f"Kayıt Klasörü:\n{get_photo_output_dir()}")
        out_lbl.setProperty("role", "mono-path")
        out_lbl.setWordWrap(True)
        vl.addWidget(out_lbl)
        vl.addStretch()
        return w

    # ==================== Etkileşim & Yardımcılar ====================
    def retranslate_ui(self):
        self._update_model_pill()
        self.status_lbl.setText(i18n.tr("photo.status_ready", "Durum: Hazır"))
        self.lbl_p.setText(i18n.tr("photo.prompt_label", "POZİTİF İSTEM"))
        self.prompt_text.setPlaceholderText(i18n.tr("photo.prompt_placeholder", "Hayal ettiğiniz görseli detaylı tarif edin..."))
        self.lbl_n.setText(i18n.tr("photo.neg_label", "NEGATİF İSTEM"))
        self.neg_edit.setPlaceholderText(i18n.tr("photo.neg_placeholder", "Hariç tutulacaklar..."))
        self._update_ref_header_label()
        self.b_use_cv.setText(i18n.pick("+ Tuvali Ekle", "+ Add Canvas"))
        self.ai_prompt_btn.setText(i18n.tr("photo.ai_write", "AI Yaz"))
        self.b_clrp.setText(i18n.tr("photo.clear", "Temizle"))
        self.tool_tabs.setTabText(0, i18n.tr("photo.tab_style", "Stil"))
        self.tool_tabs.setTabText(1, i18n.tr("photo.tab_size", "Boyut"))
        self.tool_tabs.setTabText(2, i18n.tr("photo.tab_filters", "Filtreler"))
        self.tool_tabs.setTabText(3, i18n.tr("photo.tab_file", "Dosya"))
        self.gen_btn.setText("  " + i18n.tr("photo.generate", "GÖRSEL ÜRET"))
        self.stop_btn.setText(i18n.tr("photo.stop", "Durdur"))
        self.magic_edit_input.setPlaceholderText(i18n.tr("photo.magic_placeholder", "Sihirli Düzenleme..."))
        self.magic_go_btn.setText(i18n.tr("photo.magic_apply", "Uygula"))
        self.upscale_btn.setText(i18n.tr("photo.upscale", "Upscale"))
        self.log_btn.setText(i18n.tr("photo.logs", "Loglar"))
        self.import_btn.setText(" " + i18n.tr("photo.import_btn", "İçe Aktar"))

    def sync_hardware_from_config(self):
        if hasattr(self, "model_drawer"):
            self.model_drawer.sync_hardware_from_config()
            self._update_model_pill()

    def select_model_by_path(self, model_path: str):
        self._refresh_models()
        self.model_drawer.select_model_path(model_path)
        self._update_model_pill()

    def _on_style_toggled(self, name: str, checked: bool):
        if checked and name not in self._selected_styles:
            self._selected_styles.append(name)
        elif not checked and name in self._selected_styles:
            self._selected_styles.remove(name)
        self.sel_styles_lbl.setText(f"Seçili ({len(self._selected_styles)}): {', '.join(self._selected_styles)}" if self._selected_styles else "Seçili stil yok")

    def _clear_styles(self):
        self._selected_styles.clear()
        for b in self._style_btns.values():
            b.blockSignals(True); b.setChecked(False); b.blockSignals(False)
        self.sel_styles_lbl.setText("Seçili stil yok")

    def _select_aspect_ratio(self, ratio_key: str):
        self._cur_ratio = ratio_key
        for k, btn in self._ratio_btns.items():
            btn.setChecked(k == ratio_key)
        spec = next((x for x in ASPECT_RATIOS if x[0] == ratio_key), ASPECT_RATIOS[0])
        _, res_list, default_wh = spec
        self.res_combo.blockSignals(True)
        self.res_combo.clear()
        def_idx = 0
        for idx, (rw, rh) in enumerate(res_list):
            self.res_combo.addItem(f"{rw}×{rh}", (rw, rh))
            if (rw, rh) == default_wh:
                def_idx = idx
        self.res_combo.setCurrentIndex(def_idx)
        self.res_combo.blockSignals(False)
        self._on_res_preset_changed()

    def _on_res_preset_changed(self):
        d = self.res_combo.currentData()
        if isinstance(d, tuple) and len(d) == 2:
            self.w_spin.setValue(d[0])
            self.h_spin.setValue(d[1])

    def _set_out_format(self, fmt: str):
        self._out_format = fmt
        for k, b in self._fmt_btns.items():
            b.setChecked(k == fmt)

    def _set_filename_mode(self, mode: str):
        self._filename_mode = mode
        for k, b in self._name_btns.items():
            b.setChecked(k == mode)

    def _update_ref_header_label(self):
        n = len(self._ref_images)
        self.lbl_r.setText(i18n.pick(f"REFERANS GÖRSELLER ({n}/4)", f"REFERENCE IMAGES ({n}/4)"))

    def _add_ref_images(self, paths: list):
        added = 0
        for fp in (paths or []):
            if not fp or not os.path.isfile(fp):
                continue
            absp = os.path.abspath(fp)
            if absp in self._ref_images:
                continue
            if len(self._ref_images) >= 4:
                self.status_lbl.setText("⚠ En fazla 4 referans görsel eklenebilir.")
                break
            self._ref_images.append(absp)
            added += 1
        self._rebuild_ref_slots()
        if added > 0:
            self.status_lbl.setText(f"✓ {len(self._ref_images)} referans görsel hazır (Karma / Ref-Image).")

    def _remove_ref_image(self, idx: int):
        if 0 <= idx < len(self._ref_images):
            self._ref_images.pop(idx)
            self._rebuild_ref_slots()
            if not self._ref_images:
                self.status_lbl.setText("Referans görseller temizlendi.")

    def _move_ref_up(self, idx: int):
        if 0 < idx < len(self._ref_images):
            self._ref_images[idx - 1], self._ref_images[idx] = self._ref_images[idx], self._ref_images[idx - 1]
            self._rebuild_ref_slots()

    def _clear_all_ref_images(self):
        self._ref_images.clear()
        self._rebuild_ref_slots()
        self.status_lbl.setText("Referans görseller temizlendi.")

    def _rebuild_ref_slots(self):
        while self.ref_slots_layout.count():
            it = self.ref_slots_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        n = len(self._ref_images)
        self._update_ref_header_label()
        self.ref_drop.set_count(n, 4)
        self.b_clr_refs.setVisible(n > 0)
        self.ref_slots_wrap.setVisible(n > 0)
        self.ref_ctrl_wrap.setVisible(n > 0)
        self.ref_mix_hint.setVisible(n >= 2)

        for idx, fp in enumerate(self._ref_images):
            row = QFrame()
            row.setProperty("class", "bundle-file-row")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(6, 4, 6, 4)
            rl.setSpacing(6)

            badge = QLabel(f"#{idx + 1}")
            badge.setProperty("class", "cap-chip-tech")
            rl.addWidget(badge)

            th = QLabel()
            th.setFixedSize(34, 34)
            th.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = QPixmap(fp)
            if not pix.isNull():
                th.setPixmap(pix.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            rl.addWidget(th)

            nm = Path(fp).name
            short_nm = nm if len(nm) <= 24 else (nm[:21] + "...")
            nlbl = QLabel(short_nm)
            nlbl.setProperty("role", "model-meta")
            nlbl.setToolTip(f"Image {idx + 1}: {fp}")
            rl.addWidget(nlbl, 1)

            if idx > 0:
                b_up = QPushButton("▲")
                b_up.setProperty("class", "mini-btn")
                b_up.setFixedSize(22, 22)
                b_up.setToolTip("Üste taşı (Sırayı değiştir)")
                b_up.clicked.connect(lambda _c, i=idx: self._move_ref_up(i))
                rl.addWidget(b_up)

            b_rm = QPushButton("✖")
            b_rm.setProperty("class", "mini-btn")
            b_rm.setFixedSize(22, 22)
            b_rm.setToolTip("Bu referansı kaldır")
            b_rm.clicked.connect(lambda _c, i=idx: self._remove_ref_image(i))
            rl.addWidget(b_rm)

            self.ref_slots_layout.addWidget(row)

    def _use_canvas_as_ref(self):
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText("⚠ Önce tuvalde bir görsel açık olmalıdır.")
            return
        absp = os.path.abspath(self._current_image_path)
        if absp in self._ref_images:
            self.status_lbl.setText("ℹ Tuvaldeki görsel zaten referans listesinde ekli.")
            return
        self._add_ref_images([absp])
        self.status_lbl.setText(f"✓ Tuvaldeki görsel Referans #{len(self._ref_images)} olarak eklendi.")

    def _cycle_canvas_bg(self):
        self._bg_idx = (self._bg_idx + 1) % len(self._bg_modes)
        self.canvas.set_bg_mode(self._bg_modes[self._bg_idx])

    def _set_console_visible(self, visible: bool):
        self.console_frame.setVisible(visible)
        self.log_btn.blockSignals(True); self.log_btn.setChecked(visible); self.log_btn.blockSignals(False)

    def _toggle_model_drawer(self, checked: bool):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        target_w = 435 if checked else 0
        if checked:
            self.model_drawer.setVisible(True)
        cur_w = self.model_drawer.width() if self.model_drawer.isVisible() else 0
        a1 = QPropertyAnimation(self.model_drawer, b"minimumWidth"); a1.setDuration(220); a1.setStartValue(cur_w); a1.setEndValue(target_w); a1.setEasingCurve(QEasingCurve.Type.OutCubic)
        a2 = QPropertyAnimation(self.model_drawer, b"maximumWidth"); a2.setDuration(220); a2.setStartValue(cur_w); a2.setEndValue(target_w); a2.setEasingCurve(QEasingCurve.Type.OutCubic)
        grp = QParallelAnimationGroup(self); grp.addAnimation(a1); grp.addAnimation(a2)
        if not checked:
            grp.finished.connect(lambda: self.model_drawer.setVisible(False))
        self._drawer_anim = grp
        grp.start()
        self._update_model_pill(opened=checked)

    def _update_model_pill(self, opened: bool = None):
        is_open = self.model_pill_btn.isChecked() if opened is None else opened
        self.model_pill_btn.setText(self.model_drawer.summary_pill_text() + (" ▶" if is_open else " ◀"))

    def _refresh_models(self):
        photo_dir = self.config.get("paths", {}).get("photo", "")
        bundles = ModelScanner.scan_media_bundles(photo_dir, category="photo")
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
            seen = {b["path"] for b in bundles}
            for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                if cm.get("format") == "CMF" and classify_cortiq_cmf_category(cm["path"]) == "photo" and cm["path"] not in seen:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(Path(cm["path"]).parent),
                        files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                        category="photo", publisher=cm.get("publisher", ""),
                        model_folder=cm.get("model_folder", ""), is_single_root_file=True
                    ))
                    seen.add(cm["path"])
        last_p = self.model_store.get_last_selected("photo")
        self.model_drawer.set_bundles(bundles, preferred_path=last_p)
        self._update_model_pill()

    # ==================== Canlı Filtreler & Tuval ====================
    def _exit_compare_if_needed(self):
        if self._compare_orig:
            self._compare_orig = False
            self.canvas.set_compare_active(False)

    def _on_filter_slider_changed(self, key: str, val: int):
        self._exit_compare_if_needed()
        self._filter_state[key] = val
        self._filter_val_lbls[key].setText(str(val))
        self._filter_timer.start()

    def _apply_filter_preset(self, pdict: dict):
        self._exit_compare_if_needed()
        self._filter_state = dict(pdict)
        for k, sl in self._filter_sliders.items():
            sl.blockSignals(True); sl.setValue(int(pdict.get(k, DEFAULT_FILTERS[k]))); sl.blockSignals(False)
            self._filter_val_lbls[k].setText(str(int(pdict.get(k, DEFAULT_FILTERS[k]))))
        self._apply_filters_to_canvas(reset_view=False)

    def _reset_filters(self):
        self._apply_filter_preset(DEFAULT_FILTERS)

    def _refresh_preset_thumbnails(self):
        if self._orig_pil is None:
            return
        thumb = self._orig_pil.copy()
        thumb.thumbnail((72, 72))
        for pname, pdict in FILTER_PRESETS:
            btn = self._preset_thumb_btns.get(pname)
            if btn:
                fpix = pil_to_qpixmap(apply_photo_filters(thumb, pdict))
                btn.setText("")
                btn.setIcon(QIcon(fpix))

    def _apply_filters_to_canvas(self, reset_view: bool = False):
        if self._orig_pil is None:
            return
        shown = self._orig_pil if self._compare_orig else apply_photo_filters(self._orig_pil, self._filter_state)
        self.canvas.set_pixmap(pil_to_qpixmap(shown), reset_view=reset_view)

    def _on_compare_toggled(self, orig_mode: bool):
        self._compare_orig = orig_mode
        self._apply_filters_to_canvas(reset_view=False)

    def _on_canvas_zoom_changed(self, pct: int):
        if self._orig_pil is not None:
            self.canvas_info_lbl.setText(f"{self._orig_pil.width}×{self._orig_pil.height}  |  %{pct}")
        else:
            self.canvas_info_lbl.setText(f"Tuval Boş  |  %{pct}")

    def _open_item_on_canvas(self, item: dict):
        fp = item.get("path", "")
        if not fp or not os.path.isfile(fp):
            return
        self._current_item_id = item.get("id", "")
        self._current_image_path = fp
        try:
            with Image.open(fp) as im:
                self._orig_pil = im.convert("RGB")
        except Exception as e:
            self.status_lbl.setText(f"⚠ Görsel açılamadı: {e}")
            return
        self._compare_orig = False
        self._apply_filters_to_canvas(reset_view=True)
        self._refresh_preset_thumbnails()
        self._render_gallery_strip()

    def _pick_import_image(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Görsel İçe Aktar", os.path.expanduser("~/Pictures"), "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if fp:
            self._import_external_image(fp)

    @pyqtSlot(str)
    def _import_external_image(self, fp: str):
        if not os.path.isfile(fp):
            return
        try:
            with Image.open(fp) as im:
                w, h = im.size
        except Exception:
            w, h = 0, 0
        rec = {
            "id": f"imp_{int(time.time() * 1000)}",
            "title": Path(fp).stem,
            "path": os.path.abspath(fp),
            "prompt": "",
            "negative_prompt": "",
            "model_name": "İçe Aktarıldı",
            "width": w, "height": h, "steps": 0, "cfg": 0.0, "seed": -1, "elapsed_sec": 0.0,
            "created": int(time.time()),
        }
        self.library.add_item(rec)
        self._open_item_on_canvas(rec)
        self.status_lbl.setText(f"✓ Görsel tuvale yüklendi ({w}×{h}) — Üstten Magic Edit veya soldan Filtre uygulayabilirsiniz.")

    def _export_current_image(self):
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            return
        ext = "jpg" if self._out_format in ("jpg", "jpeg") else self._out_format
        default_dst = os.path.expanduser(f"~/Pictures/{Path(self._current_image_path).stem}_edited.{ext}")
        filt = {"png": "PNG (*.png)", "jpg": "JPEG (*.jpg *.jpeg)", "webp": "WEBP (*.webp)"}.get(ext, "PNG (*.png)")
        dst, _ = QFileDialog.getSaveFileName(self, "Görseli Dışa Aktar", default_dst, filt)
        if not dst:
            return
        if not dst.lower().endswith(f".{ext}"):
            dst += f".{ext}"
        ok, msg = save_filtered_image(self._current_image_path, dst, self._filter_state, fmt=ext)
        self.status_lbl.setText(msg)
        if not ok:
            QMessageBox.warning(self, "Kayıt Hatası", msg)

    def _delete_current_image(self):
        if not self._current_item_id:
            self.canvas.clear()
            self._orig_pil = None
            return
        box = QMessageBox(self)
        box.setWindowTitle("Görseli Sil")
        box.setText("Aktif görseli nasıl silmek istiyorsunuz?")
        b_disk = box.addButton("Listeden ve Diskten Sil", QMessageBox.ButtonRole.DestructiveRole)
        b_list = box.addButton("Sadece Galeriden Kaldır", QMessageBox.ButtonRole.AcceptRole)
        b_cancel = box.addButton("İptal", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == b_cancel:
            return
        self.library.remove_item(self._current_item_id, delete_file=(box.clickedButton() == b_disk))
        self._current_item_id = ""
        self._current_image_path = ""
        self._orig_pil = None
        if self.library.items:
            self._open_item_on_canvas(self.library.items[0])
        else:
            self.canvas.clear()
            self._render_gallery_strip()

    def _render_gallery_strip(self):
        while self.gallery_layout.count():
            it = self.gallery_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for item in self.library.items[:40]:
            fp = item.get("path", "")
            if not os.path.isfile(fp):
                continue
            btn = QPushButton()
            is_cur = (item.get("id") == self._current_item_id)
            btn.setProperty("class", "photo-thumb-active" if is_cur else "photo-thumb")
            btn.setFixedSize(76, 76)
            pix = QPixmap(fp)
            if not pix.isNull():
                btn.setIcon(QIcon(pix.scaled(70, 70, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)))
                btn.setIconSize(QSize(70, 70))
            tip = f"{item.get('title', '')}\n{item.get('width', 0)}×{item.get('height', 0)} • {item.get('model_name', '')}"
            if item.get("prompt"):
                tip += f"\n{item['prompt'][:140]}"
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c, it_d=item: self._open_item_on_canvas(it_d))
            self.gallery_layout.addWidget(btn)

    # ==================== Yerel LLM İstem Yazıcı ====================
    def _ask_local_llm_prompt(self):
        if not self.llm_engine or not self.llm_engine.is_running():
            QMessageBox.information(self, "Yerel LLM Gerekli", "AI Yaz özelliğini kullanmak için önce Modeller sekmesinden bir Dil Modeli (LLM) yükleyin.")
            return
        port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        key = self.gateway.api_key if self.gateway else ""
        cfg = self.model_drawer.collect_config()
        self.ai_prompt_btn.setEnabled(False)
        self.status_lbl.setText("✨ Yerel LLM görsel istemi yazıyor...")
        self._ai_worker = PhotoAIPromptWorker(port, key, self.prompt_text.toPlainText().strip(), self._selected_styles, cfg.get("family_label", "FLUX"), parent=self)
        self._ai_worker.result_ready.connect(self._on_ai_prompt_ready, Qt.ConnectionType.QueuedConnection)
        self._ai_worker.start()

    @pyqtSlot(str, str)
    def _on_ai_prompt_ready(self, text: str, err: str):
        self.ai_prompt_btn.setEnabled(True)
        if err:
            self.status_lbl.setText(f"⚠ AI Yaz hatası: {err}")
        elif text:
            self.prompt_text.setPlainText(text)
            self.status_lbl.setText("✓ AI görsel istemi oluşturuldu.")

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
        self.elapsed_lbl.setText("⏱ 00:00")
        self.elapsed_lbl.setVisible(True)
        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar); self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat(f"%5  •  {label}  •  ⏱ 00:00")
        self._update_stage_pills(1)
        self._gen_timer.start()
        self.model_pill_btn.setChecked(False)

    def _remix_current_image(self):
        cur = next((x for x in self.library.items if x.get("id") == self._current_item_id), None)
        if not cur:
            return
        if cur.get("prompt"):
            self.prompt_text.setPlainText(cur["prompt"])
        if cur.get("negative_prompt"):
            self.neg_edit.setText(cur["negative_prompt"])
        if int(cur.get("width") or 0) >= 256 and int(cur.get("height") or 0) >= 256:
            self.w_spin.setValue(int(cur["width"]))
            self.h_spin.setValue(int(cur["height"]))
        if int(cur.get("seed", -1)) >= 0:
            self.model_drawer.seed_spin.setValue(int(cur["seed"]))
        if int(cur.get("steps") or 0) > 0:
            self.model_drawer.steps_spin.setValue(int(cur["steps"]))
        self.status_lbl.setText(f"♻ '{cur.get('title', 'Görsel')}' ayarları sol panele yüklendi.")

    def _send_current_to_video_i2v(self):
        if self._current_image_path and os.path.isfile(self._current_image_path):
            self.send_to_video_i2v_requested.emit(self._current_image_path)
        else:
            self.status_lbl.setText("⚠ Video Studio'ya göndermek için önce tuvalde bir görsel seçin.")

    def _check_missing_before_run(self, cfg: dict) -> bool:
        b_chk = check_bundle_missing_components(cfg.get("folder_path", ""), "photo")
        if b_chk and b_chk.get("missing_components"):
            dlg = MissingComponentsDialog(b_chk, "photo", self.download_manager, parent=self)
            dlg.open_downloads_requested.connect(self.open_downloads_requested.emit)
            dlg.exec()
            if not dlg.proceed_anyway:
                if dlg.queued_downloads > 0:
                    self.status_lbl.setText(f"⬇ {dlg.queued_downloads} eksik görsel bileşeni indirme kuyruğuna eklendi.")
                return False
        return True

    def _on_mask_brush_toggled(self, checked: bool):
        self.canvas.set_mask_mode(checked)
        self.mask_size_spin.setVisible(checked)
        self.mask_clear_btn.setVisible(checked or self.canvas.has_mask())
        if checked:
            self.status_lbl.setText(i18n.pick(
                "🖌 Maske Fırçası aktif: Sol tık = değişecek bölgeyi boya • Sağ tık = sil • Orta tuş = kaydır",
                "🖌 Mask Brush active: Left-click = paint area to edit • Right-click = erase • Middle-drag = pan"
            ))

    def _on_canvas_mask_changed(self, has_m: bool):
        self.mask_clear_btn.setVisible(has_m or self.mask_brush_btn.isChecked())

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

        # Kanvas düzenlemesinde aktif görsel ana kaynaktır; sadece Ref-Edit modunda ek sol referansları dahil et
        canvas_abs = os.path.abspath(self._current_image_path)
        if chosen_ref_mode == "ref_image" and not mask_file:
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
