import os
import time
import threading
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QTextEdit,
    QLineEdit, QPushButton, QComboBox, QSpinBox, QProgressBar,
    QFileDialog, QFrame, QSplitter, QScrollArea, QTabWidget, QMenu,
    QMessageBox, QSizePolicy, QApplication
)
from PyQt6.QtGui import QPixmap, QIcon
from PyQt6.QtCore import (
    Qt, QSize, QTimer, pyqtSignal, pyqtSlot,
    QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
)
from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
from core.video import (
    VideoEngineManager,
    VideoLibraryStore,
    VideoAIPromptWorker,
    VIDEO_CAMERA_STYLES,
    VIDEO_ASPECT_RATIOS,
    get_video_output_dir,
    extract_video_metadata_and_thumb,
    export_video_format,
)
from core.i18n import i18n
from core.ui_translator import translate_log_text
from ui.widgets.music.icons import load_svg_icon, fmt_mmss
from ui.widgets.missing_components_dialog import check_bundle_missing_components, MissingComponentsDialog
from ui.widgets.video import VideoPlayerCanvas, VideoModelDrawerPanel


class _HWheelScroll(QScrollArea):
    def wheelEvent(self, event):
        d = event.angleDelta().y() or event.angleDelta().x()
        if d:
            sb = self.horizontalScrollBar()
            sb.setValue(sb.value() - int(d * 0.6))
            event.accept()
            return
        super().wheelEvent(event)


class _MediaSlotBox(QFrame):
    """I2V / FLF2V / S2V için kompakt tıklanabilir & sürükle-bırak medya yuvası."""
    file_selected = pyqtSignal(str)

    def __init__(self, placeholder: str, exts: tuple, is_audio: bool = False, parent=None):
        super().__init__(parent)
        self.setProperty("class", "photo-drop-zone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(50)
        self._placeholder = placeholder
        self._exts = exts
        self._is_audio = is_audio

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(8)

        self.thumb = QLabel()
        self.thumb.setFixedSize(36, 36)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._set_default_icon()

        self.lbl = QLabel(placeholder)
        self.lbl.setProperty("role", "model-meta")
        self.lbl.setWordWrap(True)

        self.clr_btn = QPushButton("✖")
        self.clr_btn.setProperty("class", "mini-btn")
        self.clr_btn.setFixedSize(22, 22)
        self.clr_btn.setVisible(False)
        self.clr_btn.clicked.connect(lambda: self.file_selected.emit(""))

        lay.addWidget(self.thumb)
        lay.addWidget(self.lbl, 1)
        lay.addWidget(self.clr_btn)

    def _set_default_icon(self):
        ic = "music_ref.svg" if self._is_audio else "photo_upload.svg"
        self.thumb.setPixmap(load_svg_icon(ic, "#8f98a8", 16).pixmap(20, 20))

    def set_path(self, fp: str):
        if fp and os.path.isfile(fp):
            if not self._is_audio:
                pix = QPixmap(fp)
                if not pix.isNull():
                    self.thumb.setPixmap(pix.scaled(36, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.thumb.setPixmap(load_svg_icon("music_ref.svg", "#38bdf8", 18).pixmap(20, 20))
            self.lbl.setText(Path(fp).name)
            self.clr_btn.setVisible(True)
        else:
            self._set_default_icon()
            self.lbl.setText(self._placeholder)
            self.clr_btn.setVisible(False)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            filt = "Audio (*.wav *.mp3 *.ogg *.flac)" if self._is_audio else "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            start = os.path.expanduser("~/Music" if self._is_audio else "~/Pictures")
            fp, _ = QFileDialog.getOpenFileName(self, self._placeholder, start, filt)
            if fp:
                self.file_selected.emit(fp)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith(self._exts):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                fp = u.toLocalFile()
                if os.path.isfile(fp) and fp.lower().endswith(self._exts):
                    self.file_selected.emit(fp)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)


class VideoStudioView(QWidget):
    hardware_changed = pyqtSignal()
    frame_to_photo_requested = pyqtSignal(str)
    open_downloads_requested = pyqtSignal()

    def __init__(self, llm_engine=None, gateway=None, download_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("VideoStudioView")
        self.config = ConfigManager()
        self.model_store = ModelConfigStore()
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.download_manager = download_manager

        self.engine_mgr = VideoEngineManager(self)
        self.engine_mgr.generation_progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.stage_changed.connect(self._on_stage_changed, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.log_received.connect(self._on_engine_log, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.video_generated.connect(self._on_video_generated, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.generation_finished.connect(self._on_gen_finished, Qt.ConnectionType.QueuedConnection)

        self.library = VideoLibraryStore()
        self._current_item_id = ""
        self._current_video_path = ""
        self._init_img_path = ""
        self._end_img_path = ""
        self._audio_ref_path = ""
        self._selected_styles = []
        self._style_btns = {}
        self._ratio_btns = {}
        self._out_format = "mp4"
        self._filename_mode = "prompt"
        self._frame_step_rule = 4
        self._is_generating = False
        self._drawer_anim = None
        self._ai_worker = None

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
            self._open_item_on_canvas(self.library.items[0], autoplay=False)

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # ==================== SOL PANEL: İstem + Mod + 3 Sekme + Üret ====================
        left_wrap = QFrame()
        left_wrap.setProperty("class", "settings-group")
        left_wrap.setMinimumWidth(365)
        left_wrap.setMaximumWidth(435)
        lw = QVBoxLayout(left_wrap)
        lw.setContentsMargins(10, 10, 10, 10)
        lw.setSpacing(8)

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
        self.lbl_p = QLabel("SAHNE & HAREKET İSTEMİ")
        self.lbl_p.setProperty("role", "section-title")
        p_hdr.addWidget(self.lbl_p, 1)

        self.ai_prompt_btn = QPushButton("AI Yaz")
        self.ai_prompt_btn.setProperty("class", "mini-btn")
        self.ai_prompt_btn.setIcon(load_svg_icon("music_sparkles.svg", "#c084fc", 14))
        self.ai_prompt_btn.setToolTip("Bellekteki yerel LLM ile sinematik video istemi oluştur")
        self.ai_prompt_btn.clicked.connect(self._ask_local_llm_prompt)
        p_hdr.addWidget(self.ai_prompt_btn)

        self.b_clr = QPushButton("Temizle")
        self.b_clr.setProperty("class", "mini-btn")
        self.b_clr.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.b_clr.clicked.connect(lambda: self.prompt_text.clear())
        p_hdr.addWidget(self.b_clr)
        c.addLayout(p_hdr)

        self.prompt_text = QTextEdit()
        self.prompt_text.setFixedHeight(74)
        self.prompt_text.setPlaceholderText("Sahneyi, öznenin hareketini, kamera açısını ve ışığı tarif edin...")
        c.addWidget(self.prompt_text)

        # 2) Negatif İstem
        self.lbl_n = QLabel("NEGATİF İSTEM")
        self.lbl_n.setProperty("role", "model-meta")
        c.addWidget(self.lbl_n)
        self.neg_edit = QLineEdit()
        self.neg_edit.setPlaceholderText("static, flickering, blurry, distorted, low quality...")
        c.addWidget(self.neg_edit)

        # 3) Üretim Modu (T2V / I2V / FLF2V / S2V)
        m_row = QHBoxLayout()
        self.m_lbl = QLabel("Üretim Modu:")
        self.m_lbl.setProperty("role", "meter-device-name")
        m_row.addWidget(self.m_lbl)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("✦ Metinden Video (T2V)", "t2v")
        self.mode_combo.addItem("🖼 Görselden Video (I2V)", "i2v")
        self.mode_combo.addItem("🎞 İlk + Son Kare (FLF2V)", "flf2v")
        self.mode_combo.addItem("🔊 Sesten Video (S2V)", "s2v")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        m_row.addWidget(self.mode_combo, 1)
        c.addLayout(m_row)

        # Dinamik Medya Giriş Yuvaları
        self.start_slot = _MediaSlotBox("Başlangıç Karesi (Init Image) seçin veya sürükleyin", (".png", ".jpg", ".jpeg", ".webp", ".bmp"))
        self.start_slot.file_selected.connect(self._set_init_img)
        self.start_slot.setVisible(False)
        c.addWidget(self.start_slot)

        self.end_slot = _MediaSlotBox("Bitiş Karesi (End Image) seçin veya sürükleyin", (".png", ".jpg", ".jpeg", ".webp", ".bmp"))
        self.end_slot.file_selected.connect(self._set_end_img)
        self.end_slot.setVisible(False)
        c.addWidget(self.end_slot)

        self.audio_slot = _MediaSlotBox("Yönlendirici Ses Dosyası (.wav / .mp3) seçin", (".wav", ".mp3", ".ogg", ".flac"), is_audio=True)
        self.audio_slot.file_selected.connect(self._set_audio_ref)
        self.audio_slot.setVisible(False)
        c.addWidget(self.audio_slot)

        # 4) 3 Sekmeli Araç Kutusu: KAMERA & STİL | BOYUT & SÜRE | ÇIKTI
        self.tool_tabs = QTabWidget()
        self.tool_tabs.setProperty("class", "drawer-tabs")
        self.tool_tabs.addTab(self._build_style_tab(), "Kamera && Stil")
        self.tool_tabs.addTab(self._build_size_tab(), "Boyut && Süre")
        self.tool_tabs.addTab(self._build_file_tab(), "Çıktı")
        c.addWidget(self.tool_tabs)
        c.addStretch()

        left_scroll.setWidget(inner)
        lw.addWidget(left_scroll, 1)

        # Alt Sabit Üret / Durdur + 4 Aşama Barı + Kronometre
        gen_row = QHBoxLayout(); gen_row.setSpacing(6)
        self.gen_btn = QPushButton("  VİDEO ÜRET")
        self.gen_btn.setProperty("class", "music-generate-btn")
        self.gen_btn.setIcon(load_svg_icon("video.svg", "#ffffff", 16))
        self.gen_btn.setFixedHeight(42)
        self.gen_btn.clicked.connect(self._start_generation)

        self.stop_btn = QPushButton("Durdur")
        self.stop_btn.setProperty("class", "unload-btn")
        self.stop_btn.setFixedHeight(42)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.engine_mgr.stop_generation)
        gen_row.addWidget(self.gen_btn, 1); gen_row.addWidget(self.stop_btn)
        lw.addLayout(gen_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("class", "load-bar-idle")
        self.progress_bar.setFixedHeight(19)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("Hazır")
        lw.addWidget(self.progress_bar)

        st_row = QHBoxLayout(); st_row.setSpacing(4)
        self._stage_pills = {}
        for idx, nm in [(1, "1. Hazırlık"), (2, "2. Kodlama"), (3, "3. Video DiT"), (4, "4. VAE & MP4")]:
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
        stat_r.addWidget(self.status_lbl, 1); stat_r.addWidget(self.elapsed_lbl)
        lw.addLayout(stat_r)

        splitter.addWidget(left_wrap)

        # ==================== ORTA + SAĞ ALAN ====================
        right_wrap = QWidget()
        r = QVBoxLayout(right_wrap)
        r.setContentsMargins(4, 0, 0, 0)
        r.setSpacing(8)

        # Üst Bar
        top_bar = QHBoxLayout(); top_bar.setSpacing(6)
        self.title_lbl = QLabel("Video Studio")
        self.title_lbl.setProperty("role", "page-title")
        top_bar.addWidget(self.title_lbl)

        self.video_info_lbl = QLabel("Video Seçilmedi")
        self.video_info_lbl.setProperty("class", "badge")
        top_bar.addWidget(self.video_info_lbl)
        top_bar.addStretch()

        self.capture_btn = QPushButton("Kare Yakala ▾")
        self.capture_btn.setProperty("class", "mini-btn")
        self.capture_btn.setIcon(load_svg_icon("video_frame.svg", "#38bdf8", 14))
        self.capture_btn.setToolTip("O anki video karesini PNG kaydet, I2V yap veya Görsel Studio'ya gönder")
        cap_menu = QMenu(self.capture_btn)
        cap_menu.addAction("💾 PNG Olarak Kaydet").triggered.connect(lambda: self._capture_frame("save"))
        cap_menu.addAction("🖼 I2V Başlangıç Karesi Yap").triggered.connect(lambda: self._capture_frame("i2v"))
        cap_menu.addAction("🎨 Görsel Studio'da Aç & Düzenle").triggered.connect(lambda: self._capture_frame("photo"))
        self.capture_btn.setMenu(cap_menu)
        top_bar.addWidget(self.capture_btn)

        self.export_btn = QPushButton("Dışa Aktar ▾")
        self.export_btn.setProperty("class", "mini-btn")
        self.export_btn.setIcon(load_svg_icon("music_download.svg", "#3fb950", 14))
        exp_menu = QMenu(self.export_btn)
        for fk, fl in [("mp4", "MP4 — H.264 Evrensel Video (.mp4)"), ("webm", "WebM — VP9 Web Videosu (.webm)"), ("gif", "GIF — Hareketli Paylaşım (.gif)"), ("webp", "Animated WebP (.webp)")]:
            exp_menu.addAction(fl).triggered.connect(lambda _c, f=fk: self._export_current_video(f))
        self.export_btn.setMenu(exp_menu)
        top_bar.addWidget(self.export_btn)

        folder_btn = QPushButton()
        folder_btn.setProperty("class", "music-icon-btn")
        folder_btn.setFixedSize(28, 28)
        folder_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 15))
        folder_btn.setToolTip("Üretilen videolar klasörünü aç")
        folder_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", str(get_video_output_dir())]))
        top_bar.addWidget(folder_btn)

        self.director_btn = QPushButton(i18n.pick("🎬 Kısa Film Yönetmeni", "🎬 Short-Film Director"))
        self.director_btn.setProperty("class", "mini-btn")
        self.director_btn.clicked.connect(self._open_director_dialog)
        top_bar.addWidget(self.director_btn)

        self.queue_btn = QPushButton(i18n.pick("📋 Kuyruk", "📋 Queue"))
        self.queue_btn.setProperty("class", "mini-btn")
        self.queue_btn.clicked.connect(self._open_render_queue_dialog)
        top_bar.addWidget(self.queue_btn)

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

        # Orta Gövde: Sol Video Tuvali + Film Şeridi | Sağ Kayar Model Çekmecesi
        mid_row = QHBoxLayout()
        mid_row.setContentsMargins(0, 0, 0, 0)
        mid_row.setSpacing(10)

        center_col = QVBoxLayout()
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(8)

        self.canvas = VideoPlayerCanvas(self)
        self.canvas.file_dropped.connect(self._import_external_video)
        self.canvas.prev_clicked.connect(lambda: self._step_gallery(-1))
        self.canvas.next_clicked.connect(lambda: self._step_gallery(1))
        self.canvas.delete_clicked.connect(self._delete_current_video)
        center_col.addWidget(self.canvas, 1)

        # Açılır / Kapanır Motor Konsolu
        self.console_frame = QFrame()
        self.console_frame.setProperty("class", "settings-group")
        self.console_frame.setVisible(False)
        cfl = QVBoxLayout(self.console_frame)
        cfl.setContentsMargins(8, 6, 8, 6); cfl.setSpacing(4)
        ch = QHBoxLayout()
        ct = QLabel(">_ Video Motoru Logları (sd.cpp Video / ltx.cpp / Cortiq)")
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

        # Alt Galeri / Film Şeridi
        strip_frame = QFrame()
        strip_frame.setProperty("class", "music-player-deck")
        strip_frame.setFixedHeight(96)
        sl = QHBoxLayout(strip_frame)
        sl.setContentsMargins(8, 6, 8, 6); sl.setSpacing(8)

        self.imp_btn = QPushButton(" İçe Aktar")
        self.imp_btn.setProperty("class", "photo-import-tile")
        self.imp_btn.setFixedSize(88, 74)
        self.imp_btn.setIcon(load_svg_icon("video.svg", "#60a5fa", 20))
        self.imp_btn.setIconSize(QSize(20, 20))
        self.imp_btn.setToolTip("Bilgisayardan bir video açıp oynat, kare yakala veya dönüştür")
        self.imp_btn.clicked.connect(self._pick_import_video)
        sl.addWidget(self.imp_btn)

        self.gallery_scroll = _HWheelScroll()
        self.gallery_scroll.setWidgetResizable(True)
        self.gallery_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.gallery_inner = QWidget()
        self.gallery_layout = QHBoxLayout(self.gallery_inner)
        self.gallery_layout.setContentsMargins(0, 0, 0, 0); self.gallery_layout.setSpacing(6)
        self.gallery_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.gallery_scroll.setWidget(self.gallery_inner)
        sl.addWidget(self.gallery_scroll, 1)
        center_col.addWidget(strip_frame)

        mid_row.addLayout(center_col, 1)

        # Sağdan Kayan Video Model & Donanım Çekmecesi
        self.model_drawer = VideoModelDrawerPanel(self)
        self.model_drawer.setMinimumWidth(0)
        self.model_drawer.setMaximumWidth(0)
        self.model_drawer.setVisible(False)
        self.model_drawer.config_changed.connect(self._update_model_pill)
        self.model_drawer.hardware_alloc_changed.connect(lambda _d: self.hardware_changed.emit())
        self.model_drawer.preset_applied.connect(self._on_drawer_preset_applied)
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

    # ==================== Sol Panel Sekmeleri ====================
    def _build_style_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8); vl.setSpacing(8)

        tr = QHBoxLayout()
        self.sel_styles_lbl = QLabel("Seçili kamera / stil yok")
        self.sel_styles_lbl.setProperty("role", "model-meta")
        b_style_clr = QPushButton("Temizle"); b_style_clr.setProperty("class", "mini-btn"); b_style_clr.clicked.connect(self._clear_styles)
        tr.addWidget(self.sel_styles_lbl, 1); tr.addWidget(b_style_clr)
        vl.addLayout(tr)

        for cat_name, items in VIDEO_CAMERA_STYLES:
            h = QLabel(cat_name); h.setProperty("role", "model-meta")
            vl.addWidget(h)
            g = QGridLayout(); g.setHorizontalSpacing(6); g.setVerticalSpacing(6)
            for idx, (sname, _) in enumerate(items):
                b = QPushButton(sname)
                b.setProperty("class", "photo-style-chip")
                b.setCheckable(True)
                b.toggled.connect(lambda chk, n=sname: self._on_style_toggled(n, chk))
                self._style_btns[sname] = b
                g.addWidget(b, idx // 2, idx % 2)
            vl.addLayout(g)
        vl.addStretch()
        return w

    def _build_size_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8); vl.setSpacing(8)

        g = QGridLayout(); g.setHorizontalSpacing(6); g.setVerticalSpacing(6)
        icons = {"16:9": "▬", "9:16": "▮", "1:1": "□", "4:3": "▭", "3:4": "▯"}
        for idx, (rk, _, _) in enumerate(VIDEO_ASPECT_RATIOS):
            b = QPushButton(f"{icons.get(rk, '□')}\n{rk}")
            b.setProperty("class", "photo-ratio-btn")
            b.setCheckable(True)
            b.setFixedHeight(52)
            b.clicked.connect(lambda _c, k=rk: self._select_ratio(k))
            self._ratio_btns[rk] = b
            g.addWidget(b, idx // 3, idx % 3)
        vl.addLayout(g)

        vl.addWidget(QLabel("Çözünürlük (480p Hızlı / 720p HD):"))
        self.res_combo = QComboBox()
        self.res_combo.currentIndexChanged.connect(self._on_res_changed)
        vl.addWidget(self.res_combo)

        cr = QHBoxLayout()
        cr.addWidget(QLabel("Özel:"))
        self.w_spin = QSpinBox(); self.w_spin.setRange(256, 1920); self.w_spin.setSingleStep(32); self.w_spin.setValue(832)
        self.h_spin = QSpinBox(); self.h_spin.setRange(256, 1280); self.h_spin.setSingleStep(32); self.h_spin.setValue(480)
        cr.addWidget(self.w_spin, 1); cr.addWidget(QLabel("×")); cr.addWidget(self.h_spin, 1)
        vl.addLayout(cr)

        vl.addWidget(QLabel("Hızlı Süre Seçimi (Kare otomatik hizalanır):"))
        dur_row = QHBoxLayout(); dur_row.setSpacing(5)
        for sec in (2, 3, 4, 5):
            db = QPushButton(f"{sec} sn")
            db.setProperty("class", "mini-btn")
            db.clicked.connect(lambda _c, s=sec: self._apply_duration_seconds(s))
            dur_row.addWidget(db, 1)
        vl.addLayout(dur_row)

        ff_row = QHBoxLayout(); ff_row.setSpacing(6)
        ff_row.addWidget(QLabel("Kare:"))
        self.frames_spin = QSpinBox(); self.frames_spin.setRange(9, 257); self.frames_spin.setSingleStep(4); self.frames_spin.setValue(49)
        self.frames_spin.valueChanged.connect(self._update_dur_preview)
        ff_row.addWidget(self.frames_spin, 1)
        ff_row.addWidget(QLabel("FPS:"))
        self.fps_spin = QSpinBox(); self.fps_spin.setRange(8, 60); self.fps_spin.setValue(24)
        self.fps_spin.valueChanged.connect(self._update_dur_preview)
        ff_row.addWidget(self.fps_spin, 1)
        vl.addLayout(ff_row)

        self.dur_preview_lbl = QLabel("Tahmini Video Süresi: ~2.0 sn")
        self.dur_preview_lbl.setProperty("role", "model-meta")
        vl.addWidget(self.dur_preview_lbl)

        vl.addStretch()
        self._select_ratio("16:9")
        self._update_dur_preview()
        return w

    def _build_file_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 10, 6, 8); vl.setSpacing(10)

        vl.addWidget(QLabel("Çıktı Video Formatı:"))
        fr = QHBoxLayout(); fr.setSpacing(5)
        self._fmt_btns = {}
        for fk, fl in [("mp4", "MP4"), ("webm", "WebM"), ("webp", "WebP"), ("gif", "GIF")]:
            b = QPushButton(fl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True); b.setChecked(fk == "mp4")
            b.clicked.connect(lambda _c, k=fk: self._set_out_fmt(k))
            self._fmt_btns[fk] = b
            fr.addWidget(b, 1)
        vl.addLayout(fr)

        vl.addWidget(QLabel("Dosya Adlandırma:"))
        nr = QHBoxLayout(); nr.setSpacing(6)
        self._name_btns = {}
        for nk, nl in [("prompt", "Prompttan"), ("date", "Tarih-Saat")]:
            b = QPushButton(nl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True); b.setChecked(nk == "prompt")
            b.clicked.connect(lambda _c, k=nk: self._set_name_mode(k))
            self._name_btns[nk] = b
            nr.addWidget(b, 1)
        vl.addLayout(nr)

        out_lbl = QLabel(f"Kayıt Klasörü:\n{get_video_output_dir()}")
        out_lbl.setProperty("role", "mono-path")
        out_lbl.setWordWrap(True)
        vl.addWidget(out_lbl)
        vl.addStretch()
        return w

    # ==================== Etkileşim & Senkronizasyon ====================
    def retranslate_ui(self):
        self._update_model_pill()
        self.status_lbl.setText(i18n.tr("video.status_ready", "Durum: Hazır"))
        self.title_lbl.setText(i18n.tr("video.title_short", "Video Studio"))
        self.lbl_p.setText(i18n.tr("video.prompt_label", "SAHNE & HAREKET İSTEMİ"))
        self.prompt_text.setPlaceholderText(i18n.tr("video.prompt_placeholder", "Sahneyi tarif edin..."))
        self.lbl_n.setText(i18n.tr("video.neg_label", "NEGATİF İSTEM"))
        self.neg_edit.setPlaceholderText(i18n.tr("video.neg_placeholder", "static, blurry..."))
        self.m_lbl.setText(i18n.tr("video.mode_label", "Üretim Modu:"))
        self.ai_prompt_btn.setText(i18n.tr("video.ai_write", "AI Yaz"))
        self.b_clr.setText(i18n.tr("video.clear", "Temizle"))
        self.tool_tabs.setTabText(0, i18n.tr("video.tab_style", "Kamera && Stil"))
        self.tool_tabs.setTabText(1, i18n.tr("video.tab_size", "Boyut && Süre"))
        self.tool_tabs.setTabText(2, i18n.tr("video.tab_file", "Çıktı"))
        self.gen_btn.setText("  " + i18n.tr("video.generate", "VİDEO ÜRET"))
        self.stop_btn.setText(i18n.tr("video.stop", "Durdur"))
        self.capture_btn.setText(i18n.tr("video.capture_frame", "Kare Yakala ▾"))
        self.export_btn.setText(i18n.tr("video.export_menu", "Dışa Aktar ▾"))
        self.log_btn.setText(i18n.tr("video.logs", "Loglar"))
        self.imp_btn.setText(" " + i18n.tr("video.import_btn", "İçe Aktar"))
        if hasattr(self, "director_btn"):
            self.director_btn.setText(i18n.pick("🎬 Kısa Film Yönetmeni", "🎬 Short-Film Director"))
        if hasattr(self, "queue_btn"):
            self.queue_btn.setText(i18n.pick("📋 Kuyruk", "📋 Queue"))

    def sync_hardware_from_config(self):
        if hasattr(self, "model_drawer"):
            self.model_drawer.sync_hardware_from_config()
            self._update_model_pill()

    def select_model_by_path(self, model_path: str):
        self._refresh_models()
        self.model_drawer.select_model_path(model_path)
        self._update_model_pill()

    def _on_mode_changed(self):
        m = self.mode_combo.currentData()
        self.start_slot.setVisible(m in ("i2v", "flf2v"))
        self.end_slot.setVisible(m == "flf2v")
        self.audio_slot.setVisible(m == "s2v")

    def set_i2v_from_photo(self, img_path: str):
        if img_path and os.path.isfile(img_path):
            self.mode_combo.setCurrentIndex(1)
            self._set_init_img(img_path)
            self.status_lbl.setText("✓ Görsel Studio'dan aktarılan görsel I2V Başlangıç Karesi olarak atandı.")

    def _set_init_img(self, fp: str):
        self._init_img_path = fp if (fp and os.path.isfile(fp)) else ""
        self.start_slot.set_path(self._init_img_path)

    def _set_end_img(self, fp: str):
        self._end_img_path = fp if (fp and os.path.isfile(fp)) else ""
        self.end_slot.set_path(self._end_img_path)

    def _set_audio_ref(self, fp: str):
        self._audio_ref_path = fp if (fp and os.path.isfile(fp)) else ""
        self.audio_slot.set_path(self._audio_ref_path)

    def _on_style_toggled(self, name: str, checked: bool):
        if checked and name not in self._selected_styles:
            self._selected_styles.append(name)
        elif not checked and name in self._selected_styles:
            self._selected_styles.remove(name)
        self.sel_styles_lbl.setText(f"Seçili ({len(self._selected_styles)}): {', '.join(self._selected_styles)}" if self._selected_styles else "Seçili kamera / stil yok")

    def _clear_styles(self):
        self._selected_styles.clear()
        for b in self._style_btns.values():
            b.blockSignals(True); b.setChecked(False); b.blockSignals(False)
        self.sel_styles_lbl.setText("Seçili kamera / stil yok")

    def _select_ratio(self, rk: str):
        for k, b in self._ratio_btns.items():
            b.setChecked(k == rk)
        spec = next((x for x in VIDEO_ASPECT_RATIOS if x[0] == rk), VIDEO_ASPECT_RATIOS[0])
        _, rlist, def_wh = spec
        self.res_combo.blockSignals(True); self.res_combo.clear()
        d_idx = 0
        for idx, (rw, rh) in enumerate(rlist):
            self.res_combo.addItem(f"{rw}×{rh}", (rw, rh))
            if (rw, rh) == def_wh:
                d_idx = idx
        self.res_combo.setCurrentIndex(d_idx)
        self.res_combo.blockSignals(False)
        self._on_res_changed()

    def _on_res_changed(self):
        d = self.res_combo.currentData()
        if isinstance(d, tuple) and len(d) == 2:
            self.w_spin.setValue(d[0]); self.h_spin.setValue(d[1])

    def _apply_duration_seconds(self, sec: int):
        fps = max(8, self.fps_spin.value())
        raw_f = sec * fps
        step = max(4, self._frame_step_rule)
        aligned = max(9, min(257, int(round((raw_f - 1) / float(step))) * step + 1))
        self.frames_spin.setValue(aligned)

    def _update_dur_preview(self):
        f = self.frames_spin.value()
        fps = max(1, self.fps_spin.value())
        self.dur_preview_lbl.setText(f"Tahmini Video Süresi: ~{f / float(fps):.2f} sn ({f} kare @ {fps} FPS)")

    def _on_drawer_preset_applied(self, preset: dict):
        self._frame_step_rule = int(preset.get("frame_step") or 4)
        self.frames_spin.setSingleStep(self._frame_step_rule)
        if preset.get("fps"):
            self.fps_spin.setValue(int(preset["fps"]))
        if preset.get("frames"):
            self.frames_spin.setValue(int(preset["frames"]))

    def _set_out_fmt(self, fmt: str):
        self._out_format = fmt
        for k, b in self._fmt_btns.items():
            b.setChecked(k == fmt)

    def _set_name_mode(self, mode: str):
        self._filename_mode = mode
        for k, b in self._name_btns.items():
            b.setChecked(k == mode)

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
        vid_dir = self.config.get("paths", {}).get("video", "")
        bundles = ModelScanner.scan_media_bundles(vid_dir, category="video")
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
            seen = {b["path"] for b in bundles}
            for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                if cm.get("format") == "CMF" and classify_cortiq_cmf_category(cm["path"]) == "video" and cm["path"] not in seen:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(Path(cm["path"]).parent),
                        files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                        category="video", publisher=cm.get("publisher", ""),
                        model_folder=cm.get("model_folder", ""), is_single_root_file=True
                    ))
                    seen.add(cm["path"])
        photo_dir = self.config.get("paths", {}).get("photo", "")
        cross_pool = ModelScanner.scan_media_bundles(photo_dir, category="photo") if (photo_dir and os.path.isdir(photo_dir)) else []
        last_v = self.model_store.get_last_selected("video")
        self.model_drawer.set_bundles(bundles, preferred_path=last_v, extra_pool_bundles=cross_pool)
        self._update_model_pill()

    # ==================== Galeri, İçe Aktarma, Kare Yakalama, Dışa Aktarma ====================
    def _open_item_on_canvas(self, item: dict, autoplay: bool = True):
        fp = item.get("path", "")
        if not fp or not os.path.isfile(fp):
            return
        self._current_item_id = item.get("id", "")
        self._current_video_path = fp
        self.canvas.load_video(fp, thumb_path=item.get("thumb_path", ""), autoplay=autoplay)
        w, h = int(item.get("width") or 0), int(item.get("height") or 0)
        fps = item.get("fps") or 24
        dur = float(item.get("duration_sec") or 0.0)
        dim_s = f"{w}×{h} • " if w > 0 else ""
        self.video_info_lbl.setText(f"{dim_s}{fps:g} FPS • {dur:.1f} sn")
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
            btn.setFixedSize(96, 74)
            tp = item.get("thumb_path", "")
            if tp and os.path.isfile(tp):
                pix = QPixmap(tp)
                if not pix.isNull():
                    btn.setIcon(QIcon(pix.scaled(90, 68, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)))
                    btn.setIconSize(QSize(90, 68))
            else:
                btn.setText(Path(fp).stem[:10])
            tip = f"{item.get('title', '')}\n{item.get('width', 0)}×{item.get('height', 0)} • {item.get('duration_sec', 0)}s • {item.get('model_name', '')}"
            if item.get("prompt"):
                tip += f"\n{item['prompt'][:140]}"
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c, it_d=item: self._open_item_on_canvas(it_d, autoplay=True))
            self.gallery_layout.addWidget(btn)

    def _step_gallery(self, delta: int):
        if not self.library.items:
            return
        ids = [x.get("id") for x in self.library.items]
        idx = (ids.index(self._current_item_id) + delta) % len(ids) if self._current_item_id in ids else 0
        self._open_item_on_canvas(self.library.items[idx], autoplay=True)

    def _pick_import_video(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Video İçe Aktar", os.path.expanduser("~/Videos"), "Videos (*.mp4 *.webm *.mkv *.avi *.webp *.gif)")
        if fp:
            self._import_external_video(fp)

    @pyqtSlot(str)
    def _import_external_video(self, fp: str):
        if not os.path.isfile(fp):
            return
        w, h, fps, dur, tp = extract_video_metadata_and_thumb(fp)
        rec = {
            "id": f"impv_{int(time.time() * 1000)}",
            "title": Path(fp).stem,
            "path": os.path.abspath(fp),
            "thumb_path": tp,
            "prompt": "", "negative_prompt": "", "model_name": "İçe Aktarıldı", "engine": "local",
            "width": w, "height": h, "fps": fps, "frames": 0, "duration_sec": dur, "elapsed_sec": 0.0, "seed": -1,
            "created": int(time.time()),
        }
        self.library.add_item(rec)
        self._open_item_on_canvas(rec, autoplay=True)
        self.status_lbl.setText(f"✓ Video yüklendi ({w}×{h} • {dur:.1f} sn).")

    def _capture_frame(self, target: str):
        if not self._current_video_path:
            self.status_lbl.setText("⚠ Kare yakalamak için önce tuvalde bir video açın.")
            return
        stem = Path(self._current_video_path).stem
        if target == "save":
            dst, _ = QFileDialog.getSaveFileName(self, "Video Karesini Kaydet", os.path.expanduser(f"~/Pictures/{stem}_frame.png"), "PNG (*.png)")
            if not dst:
                return
        else:
            out_d = Path(os.path.expanduser("~/.config/linux_ai_studio/captured_frames"))
            out_d.mkdir(parents=True, exist_ok=True)
            dst = str(out_d / f"{stem}_frame_{int(time.time())}.png")

        ok, msg = self.canvas.capture_current_frame(dst)
        if not ok:
            self.status_lbl.setText(f"⚠ {msg}")
            return
        if target == "save":
            self.status_lbl.setText(f"✓ Video karesi kaydedildi: {Path(dst).name}")
        elif target == "i2v":
            self.mode_combo.setCurrentIndex(1)
            self._set_init_img(dst)
            self.status_lbl.setText("✓ Yakalanan kare I2V Başlangıç Karesi olarak atandı.")
        elif target == "photo":
            self.frame_to_photo_requested.emit(dst)

    def _export_current_video(self, fmt: str):
        if not self._current_video_path or not os.path.isfile(self._current_video_path):
            return
        default_dst = os.path.expanduser(f"~/Videos/{Path(self._current_video_path).stem}.{fmt}")
        dst, _ = QFileDialog.getSaveFileName(self, f"{fmt.upper()} Olarak Dışa Aktar", default_dst, f"*.{fmt}")
        if not dst:
            return
        if not dst.lower().endswith(f".{fmt}"):
            dst += f".{fmt}"
        self.status_lbl.setText(f"⏳ {fmt.upper()} formatına dönüştürülüyor...")
        ok, msg = export_video_format(self._current_video_path, dst, fmt)
        self.status_lbl.setText(msg)
        if not ok:
            QMessageBox.warning(self, "Dışa Aktarma Hatası", msg)

    def _delete_current_video(self):
        if not self._current_item_id:
            self.canvas.clear()
            return
        box = QMessageBox(self)
        box.setWindowTitle("Videoyu Sil")
        box.setText("Aktif videoyu nasıl silmek istiyorsunuz?")
        b_disk = box.addButton("Listeden ve Diskten Sil", QMessageBox.ButtonRole.DestructiveRole)
        b_list = box.addButton("Sadece Galeriden Kaldır", QMessageBox.ButtonRole.AcceptRole)
        b_cancel = box.addButton("İptal", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == b_cancel:
            return
        self.library.remove_item(self._current_item_id, delete_file=(box.clickedButton() == b_disk))
        self._current_item_id = ""
        self._current_video_path = ""
        if self.library.items:
            self._open_item_on_canvas(self.library.items[0], autoplay=False)
        else:
            self.canvas.clear()
            self.video_info_lbl.setText("Video Seçilmedi")
            self._render_gallery_strip()

    # ==================== Yerel LLM & Video Üretimi ====================
    def _ask_local_llm_prompt(self):
        if not self.llm_engine or not self.llm_engine.is_running():
            QMessageBox.information(self, "Yerel LLM Gerekli", "AI Yaz için önce Modeller sekmesinden bir Dil Modeli (LLM) yükleyin.")
            return
        from core.api_gateway import resolve_llm_endpoint
        port, key = resolve_llm_endpoint(self.gateway, self.llm_engine)
        cfg = self.model_drawer.collect_config()
        self.ai_prompt_btn.setEnabled(False)
        self.status_lbl.setText("✨ Yerel LLM sinematik video istemi yazıyor...")
        self._ai_worker = VideoAIPromptWorker(port, key, self.prompt_text.toPlainText().strip(), self._selected_styles, cfg.get("family_label", "Wan 2.2"), parent=self)
        self._ai_worker.result_ready.connect(self._on_ai_ready, Qt.ConnectionType.QueuedConnection)
        self._ai_worker.start()

    @pyqtSlot(str, str)
    def _on_ai_ready(self, text: str, err: str):
        self.ai_prompt_btn.setEnabled(True)
        if err:
            self.status_lbl.setText(f"⚠ AI Yaz hatası: {err}")
        elif text:
            self.prompt_text.setPlainText(text)
            self.status_lbl.setText("✓ AI video istemi oluşturuldu.")

    def _start_generation(self):
        if self._is_generating:
            return
        cfg = self.model_drawer.collect_config()
        if not cfg.get("model_path"):
            self.model_pill_btn.setChecked(True)
            self.status_lbl.setText("⚠ Sağ panelden bir video modeli seçin (veya Hugging Face'ten Wan 2.2 / LTX-2 indirin).")
            return
        b_chk = check_bundle_missing_components(cfg.get("folder_path", ""), "video")
        if b_chk and (b_chk.get("missing_components") or b_chk.get("corrupt_files") or b_chk.get("missing_shards")):
            dlg = MissingComponentsDialog(b_chk, "video", self.download_manager, parent=self)
            dlg.open_downloads_requested.connect(self.open_downloads_requested.emit)
            dlg.exec()
            if not dlg.proceed_anyway:
                if dlg.queued_downloads > 0:
                    self.status_lbl.setText(f"⬇ {dlg.queued_downloads} eksik video bileşeni indirme kuyruğuna eklendi.")
                return
        prompt = self.prompt_text.toPlainText().strip()
        if not prompt and not self._selected_styles:
            self.status_lbl.setText("⚠ Lütfen bir sahne/hareket istemi girin.")
            self.prompt_text.setFocus()
            return

        cfg.update({
            "prompt": prompt,
            "negative_prompt": self.neg_edit.text().strip(),
            "styles": list(self._selected_styles),
            "mode": self.mode_combo.currentData() or "t2v",
            "init_img": self._init_img_path,
            "end_img": self._end_img_path,
            "audio_ref": self._audio_ref_path,
            "width": self.w_spin.value(),
            "height": self.h_spin.value(),
            "frames": self.frames_spin.value(),
            "fps": self.fps_spin.value(),
            "output_format": self._out_format,
            "filename_mode": self._filename_mode,
        })
        self.model_store.set_last_selected("video", cfg["model_path"])

        self._is_generating = True
        self._gen_start_ts = time.monotonic()
        self._gen_cur_pct = 5
        self._gen_cur_stage_lbl = "Hazırlık"
        self.gen_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.elapsed_lbl.setText("⏱ 00:00")
        self.elapsed_lbl.setVisible(True)
        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar); self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat("%5  •  Hazırlık  •  ⏱ 00:00")
        self._update_stage_pills(1)
        self._gen_timer.start()
        self.model_pill_btn.setChecked(False)
        self.status_lbl.setText("Video sentezi başlatılıyor...")

        threading.Thread(target=self.engine_mgr.generate_video, args=(cfg,), daemon=True).start()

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
        self._tick_gen_clock()

    @pyqtSlot(str)
    def _on_engine_log(self, line: str):
        self.console_box.append(translate_log_text(line))

    @pyqtSlot(dict)
    def _on_video_generated(self, rec: dict):
        self.library.add_item(rec)
        self._open_item_on_canvas(rec, autoplay=True)

    @pyqtSlot(bool, str)
    def _on_gen_finished(self, ok: bool, msg: str):
        self._is_generating = False
        self._gen_timer.stop()
        t_str = fmt_mmss(time.monotonic() - self._gen_start_ts) if self._gen_start_ts > 0 else "00:00"
        self.stop_btn.setVisible(False)
        self.gen_btn.setVisible(True)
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
        self.progress_bar.style().unpolish(self.progress_bar); self.progress_bar.style().polish(self.progress_bar)

    def _open_director_dialog(self):
        from ui.widgets.studio_pro_dialogs import DirectorStudioDialog
        gw, key, mname = "", "", ""
        if self.llm_engine and self.llm_engine.is_running():
            from core.api_gateway import resolve_llm_endpoint
            port, key = resolve_llm_endpoint(self.gateway, self.llm_engine)
            gw = f"http://127.0.0.1:{port}"
            mname = self.llm_engine.current_model_name or "local-model"
        dlg = DirectorStudioDialog(gateway_url=gw, api_key=key, model_name=mname, parent=self)
        dlg.exec()

    def _open_render_queue_dialog(self):
        from ui.widgets.studio_pro_dialogs import RenderQueueDialog
        cfg = self.model_drawer.collect_config() if hasattr(self, "model_drawer") else {}
        cfg["prompt"] = self.prompt_text.toPlainText().strip() if hasattr(self, "prompt_text") else ""
        dlg = RenderQueueDialog(default_kind="video", current_params=cfg, parent=self)
        dlg.exec()
