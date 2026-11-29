import os
import time
import threading
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QComboBox, QProgressBar, QFileDialog,
    QFrame, QSplitter, QSlider, QScrollArea, QLineEdit,
    QMessageBox, QCheckBox, QSizePolicy, QApplication
)
from PyQt6.QtGui import QShortcut, QKeySequence
from PyQt6.QtCore import Qt, QUrl, QSize, QTimer, pyqtSignal, pyqtSlot, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
try:
    from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
    HAS_AUDIO_PLAYER = True
except ImportError:
    QMediaPlayer = None
    QAudioOutput = None
    HAS_AUDIO_PLAYER = False

from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
from core.music_engine import (
    MusicEngineManager,
    MusicLibraryStore,
    MusicAIPromptWorker,
    export_audio_format,
    get_music_output_dir
)
from core.i18n import i18n
from core.ui_translator import translate_log_text
from core.music.prompt_adapter import ENGINE_CAPABILITIES, describe_engine_params
from ui.widgets.music.analyzer_dialog import MusicAudioAnalyzerDialog
from ui.widgets.music.mastering_dialog import MusicMasteringDialog
from core.music.audio_utils import extract_waveform_and_duration
from core.music.stem_mixer import LiveStemMixer
from core.music.stem_midi import get_track_stem_dir
from ui.widgets.missing_components_dialog import check_bundle_missing_components, MissingComponentsDialog
from ui.widgets.music_widgets import (
    load_svg_icon,
    fmt_mmss,
    MusicTrackCard,
    MusicModelDropdownPanel
)

LYRICS_SECTION_TAGS = ["[Intro]", "[Build-up]", "[Drop]", "[Breakdown]", "[Verse]", "[Chorus]", "[Bridge]", "[Solo]", "[Instrumental]", "[Outro]"]
QUICK_STYLE_TAGS = ["Trance", "Techno", "Classical", "Jazz", "Synthwave", "Ambient", "Cinematic", "Lo-Fi", "Epic"]


class MusicStudioView(QWidget):
    hardware_changed = pyqtSignal()
    open_downloads_requested = pyqtSignal()

    def __init__(self, llm_engine=None, gateway=None, download_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("MusicStudioView")
        self.setAcceptDrops(True)
        self._is_muted = False
        self.config = ConfigManager()
        self.model_store = ModelConfigStore()
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.download_manager = download_manager

        self.engine_mgr = MusicEngineManager(self)
        self.engine_mgr.generation_progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.stage_changed.connect(self._on_stage_changed, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.log_received.connect(self._on_engine_log, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.track_generated.connect(self._on_track_generated, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.generation_finished.connect(self._on_gen_finished, Qt.ConnectionType.QueuedConnection)
        self.engine_mgr.preload_state_changed.connect(self._on_preload_state, Qt.ConnectionType.QueuedConnection)

        self.library = MusicLibraryStore()
        self._track_cards = {}
        self._current_track_id = ""
        self._ref_audio_path = ""
        self._is_generating = False
        self._loop_single = False
        self._ab_bounds = None
        self._ai_worker = None
        self._filter_favorites = False
        self._drawer_anim = None

        # Canlı üretim kronometresi & aşama takibi
        self._gen_start_ts = 0.0
        self._gen_cur_pct = 0
        self._gen_cur_stage_lbl = "Hazırlanıyor"
        self._gen_stage_idx = 0
        self._gen_timer = QTimer(self)
        self._gen_timer.setInterval(500)
        self._gen_timer.timeout.connect(self._tick_gen_clock)

        self.player = None
        self.audio_output = None
        if HAS_AUDIO_PLAYER:
            self.player = QMediaPlayer(self)
            self.audio_output = QAudioOutput(self)
            self.audio_output.setVolume(0.85)
            self.player.setAudioOutput(self.audio_output)
            self.player.positionChanged.connect(self._on_player_position)
            self.player.durationChanged.connect(self._on_player_duration)
            self.player.playbackStateChanged.connect(self._on_playback_state_changed)
            self.player.mediaStatusChanged.connect(self._on_media_status)
        self.stem_mixer = LiveStemMixer(self)
        self.stem_mixer.position_changed.connect(self._on_stem_mixer_position)
        self.stem_mixer.state_changed.connect(lambda _p: self._sync_all_card_states())
        self.stem_mixer.ended.connect(self._on_stem_mixer_ended)
        self._using_stem_mixer = False

        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()
        self._refresh_models()
        self._render_track_list()

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # ==================== SOL PANEL: Beste & Söz Stüdyosu ====================
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setMinimumWidth(365)
        left_scroll.setMaximumWidth(470)

        ctrl_panel = QFrame()
        ctrl_panel.setProperty("class", "settings-group")
        ctrl_panel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        c = QVBoxLayout(ctrl_panel)
        c.setContentsMargins(12, 10, 12, 12)
        c.setSpacing(8)

        # 1. Müzik Tarzı & Atmosfer
        p_hdr = QHBoxLayout()
        self.lbl_prompt = QLabel("Müzik Tarzı & Atmosfer:")
        self.lbl_prompt.setProperty("role", "section-title")
        p_hdr.addWidget(self.lbl_prompt, 1)

        self.raw_prompt_chk = QCheckBox("Ham")
        self.raw_prompt_chk.setToolTip("İşaretliyken yazdığınız prompt ve sözlere hiçbir çeviri, etiket veya CoT genişletmesi uygulanmadan doğrudan motora gönderilir.")
        self.raw_prompt_chk.stateChanged.connect(self._save_current_music_cfg)
        p_hdr.addWidget(self.raw_prompt_chk)

        self.ai_prompt_btn = QPushButton("AI Yaz")
        self.ai_prompt_btn.setProperty("class", "mini-btn")
        self.ai_prompt_btn.setIcon(load_svg_icon("music_sparkles.svg", "#c084fc", 14))
        self.ai_prompt_btn.setToolTip("Bellekteki yerel LLM ile profesyonel müzik stili istemi oluştur")
        self.ai_prompt_btn.clicked.connect(lambda: self._ask_local_llm("prompt"))
        p_hdr.addWidget(self.ai_prompt_btn)

        self.clr_p_btn = QPushButton("Temizle")
        self.clr_p_btn.setProperty("class", "mini-btn")
        self.clr_p_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.clr_p_btn.clicked.connect(lambda: self.prompt_text.clear())
        p_hdr.addWidget(self.clr_p_btn)
        c.addLayout(p_hdr)

        self.prompt_text = QTextEdit()
        self.prompt_text.setFixedHeight(88)
        self.prompt_text.setPlaceholderText(
            "Örn: High-tempo 90s atmospheric dark techno & uplifting trance, deep analog bassline, ethereal synth pads, wide stereo..."
        )
        c.addWidget(self.prompt_text)

        style_row1 = QHBoxLayout()
        style_row1.setSpacing(4)
        for tag in QUICK_STYLE_TAGS[:5]:
            b = QPushButton(f"+ {tag}")
            b.setProperty("class", "quick-filter-pill")
            b.clicked.connect(lambda _c, t=tag: self._append_style_tag(t))
            style_row1.addWidget(b)
        c.addLayout(style_row1)

        style_row2 = QHBoxLayout()
        style_row2.setSpacing(4)
        for tag in QUICK_STYLE_TAGS[5:]:
            b = QPushButton(f"+ {tag}")
            b.setProperty("class", "quick-filter-pill")
            b.clicked.connect(lambda _c, t=tag: self._append_style_tag(t))
            style_row2.addWidget(b)
        style_row2.addStretch()
        c.addLayout(style_row2)

        # 2. Vokal Modu
        v_row = QHBoxLayout()
        self.v_lbl = QLabel("Vokal Modu:")
        self.v_lbl.setProperty("role", "meter-device-name")
        v_row.addWidget(self.v_lbl)
        self.vocal_combo = QComboBox()
        self.vocal_combo.addItem("✦ Otomatik (Prompttan Algıla)", "auto")
        self.vocal_combo.addItem("🎹 Enstrümantal / Sözsüz", "instrumental")
        self.vocal_combo.addItem("✨ Sözsüz Vokal Dokusu / Voice FX (Efekt & Tını)", "vocal_fx")
        self.vocal_combo.addItem("🎤 Kadın Vokal", "female")
        self.vocal_combo.addItem("🎙 Erkek Vokal", "male")
        self.vocal_combo.addItem("👥 Düet / Çok Sesli", "duet")
        self.vocal_combo.addItem("🎼 Atmosferik Koro", "choir")
        self.vocal_combo.currentIndexChanged.connect(self._on_vocal_mode_changed)
        v_row.addWidget(self.vocal_combo, 1)
        c.addLayout(v_row)

        # 3. Şarkı Sözleri / Bölüm Yapısı
        l_hdr = QHBoxLayout()
        self.lbl_lyrics = QLabel("Şarkı Sözleri / Bölüm:")
        self.lbl_lyrics.setProperty("role", "section-title")
        l_hdr.addWidget(self.lbl_lyrics, 1)

        self.ai_lyrics_btn = QPushButton("AI Söz")
        self.ai_lyrics_btn.setProperty("class", "mini-btn")
        self.ai_lyrics_btn.setIcon(load_svg_icon("music_sparkles.svg", "#c084fc", 14))
        self.ai_lyrics_btn.setToolTip("Yüklü yerel LLM ile bölümlü şarkı sözü yaz")
        self.ai_lyrics_btn.clicked.connect(lambda: self._ask_local_llm("lyrics"))
        l_hdr.addWidget(self.ai_lyrics_btn)

        self.clr_l_btn = QPushButton("Temizle")
        self.clr_l_btn.setProperty("class", "mini-btn")
        self.clr_l_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.clr_l_btn.clicked.connect(lambda: self.lyrics_text.clear())
        l_hdr.addWidget(self.clr_l_btn)
        c.addLayout(l_hdr)

        tag_r1 = QHBoxLayout()
        tag_r1.setSpacing(4)
        for tag in LYRICS_SECTION_TAGS[:5]:
            b = QPushButton(tag)
            b.setProperty("class", "lyrics-tag-btn")
            b.clicked.connect(lambda _c, t=tag: self._insert_lyrics_tag(t))
            tag_r1.addWidget(b)
        c.addLayout(tag_r1)

        tag_r2 = QHBoxLayout()
        tag_r2.setSpacing(4)
        for tag in LYRICS_SECTION_TAGS[5:]:
            b = QPushButton(tag)
            b.setProperty("class", "lyrics-tag-btn")
            b.clicked.connect(lambda _c, t=tag: self._insert_lyrics_tag(t))
            tag_r2.addWidget(b)
        tag_r2.addStretch()
        c.addLayout(tag_r2)

        self.lyrics_text = QTextEdit()
        self.lyrics_text.setFixedHeight(105)
        self.lyrics_text.setPlaceholderText("Şarkı sözlerini veya bölüm yapısını ([Intro], [Chorus]...) buraya yazabilirsiniz...")
        c.addWidget(self.lyrics_text)

        # 4. Referans Ses / Cover & Referans Modu
        ref_row = QHBoxLayout()
        self.ref_lbl = QLabel("Referans Ses / Cover:")
        self.ref_lbl.setProperty("role", "meter-device-name")
        ref_row.addWidget(self.ref_lbl)
        self.ref_btn = QPushButton("Ses Seç (--ref-audio)")
        self.ref_btn.setIcon(load_svg_icon("music_ref.svg", "#38bdf8", 15))
        self.ref_btn.clicked.connect(self._pick_ref_audio)
        self.ref_clear_btn = QPushButton()
        self.ref_clear_btn.setIcon(load_svg_icon("ui_close.svg", "#f87171", 12))
        self.ref_clear_btn.setProperty("class", "mini-btn")
        self.ref_clear_btn.setFixedWidth(26)
        self.ref_clear_btn.setVisible(False)
        self.ref_clear_btn.clicked.connect(self._clear_ref_audio)
        ref_row.addWidget(self.ref_btn, 1)
        ref_row.addWidget(self.ref_clear_btn)
        c.addLayout(ref_row)

        rmode_row = QHBoxLayout()
        self.rm_lbl = QLabel("Referans Modu:")
        self.rm_lbl.setProperty("role", "meter-device-name")
        rmode_row.addWidget(self.rm_lbl)
        self.ref_mode_combo = QComboBox()
        self.ref_mode_combo.addItem("🎵 Melodi & Akor Cover (Yeni Aranje)", "cover")
        self.ref_mode_combo.addItem("🎛 Stil & Enstrüman Referansı", "style")
        self.ref_mode_combo.addItem("⏩ Parçayı Uzat (Extend)", "extend")
        self.ref_mode_combo.addItem("🎨 Bölüm Yenile (Repaint)", "repaint")
        rmode_row.addWidget(self.ref_mode_combo, 1)
        c.addLayout(rmode_row)

        self.ref_cap_lbl = QLabel("")
        self.ref_cap_lbl.setProperty("role", "model-meta")
        self.ref_cap_lbl.setWordWrap(True)
        c.addWidget(self.ref_cap_lbl)

        # 5. Prompta Sadakat & Yaratıcılık Slider'ları (Modele Özel Kalibre)
        fid_hdr = QHBoxLayout()
        self.fid_t = QLabel("● Prompta Sadakat:")
        self.fid_t.setStyleSheet("color: #3fb950; font-weight: 700;")
        self.fid_val_lbl = QLabel("%50 (Model İdeali)")
        self.fid_val_lbl.setStyleSheet("color: #3fb950; font-weight: 700;")
        self.ideal_reset_btn = QPushButton("İdeal")
        self.ideal_reset_btn.setIcon(load_svg_icon("ui_target.svg", "#3fb950", 13))
        self.ideal_reset_btn.setProperty("class", "mini-btn")
        self.ideal_reset_btn.setToolTip("Sadakat, Yaratıcılık ve Adım sayısını aktif modelin resmi en kararlı ayarına sıfırla")
        self.ideal_reset_btn.clicked.connect(self._apply_ideal_engine_preset)
        fid_hdr.addWidget(self.fid_t)
        fid_hdr.addStretch()
        fid_hdr.addWidget(self.fid_val_lbl)
        fid_hdr.addWidget(self.ideal_reset_btn)
        c.addLayout(fid_hdr)

        self.fid_slider = QSlider(Qt.Orientation.Horizontal)
        self.fid_slider.setRange(0, 100)
        self.fid_slider.setValue(50)
        self.fid_slider.valueChanged.connect(self._on_fidelity_changed)
        c.addWidget(self.fid_slider)

        cre_hdr = QHBoxLayout()
        self.cre_t = QLabel("● Yaratıcılık & Doğaçlama:")
        self.cre_t.setStyleSheet("color: #a371f7; font-weight: 700;")
        self.cre_val_lbl = QLabel("%50 (Model İdeali)")
        self.cre_val_lbl.setStyleSheet("color: #a371f7; font-weight: 700;")
        cre_hdr.addWidget(self.cre_t)
        cre_hdr.addStretch()
        cre_hdr.addWidget(self.cre_val_lbl)
        c.addLayout(cre_hdr)

        self.cre_slider = QSlider(Qt.Orientation.Horizontal)
        self.cre_slider.setRange(0, 100)
        self.cre_slider.setValue(50)
        self.cre_slider.valueChanged.connect(self._on_creativity_changed)
        c.addWidget(self.cre_slider)

        self.cal_params_lbl = QLabel("")
        self.cal_params_lbl.setProperty("role", "model-meta")
        self.cal_params_lbl.setWordWrap(True)
        c.addWidget(self.cal_params_lbl)

        # 6. Büyük MÜZİK ÜRET / DURDUR Butonu + Canlı Aşamalı Bar + Kronometre
        gen_row = QHBoxLayout()
        gen_row.setSpacing(6)
        self.gen_btn = QPushButton("  MÜZİK ÜRET")
        self.gen_btn.setProperty("class", "music-generate-btn")
        self.gen_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 16))
        self.gen_btn.setFixedHeight(44)
        self.gen_btn.clicked.connect(self._start_generation)

        self.stop_gen_btn = QPushButton("Durdur")
        self.stop_gen_btn.setProperty("class", "unload-btn")
        self.stop_gen_btn.setIcon(load_svg_icon("music_stop.svg", "#ffffff", 14))
        self.stop_gen_btn.setFixedHeight(44)
        self.stop_gen_btn.setVisible(False)
        self.stop_gen_btn.clicked.connect(self.engine_mgr.stop_generation)

        gen_row.addWidget(self.gen_btn, 1)
        gen_row.addWidget(self.stop_gen_btn)
        c.addLayout(gen_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("class", "load-bar-idle")
        self.progress_bar.setFixedHeight(20)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("Hazır")
        c.addWidget(self.progress_bar)

        # 4 Mini Süreç Aşaması Göstergesi (Hazırlık -> Beste LLM -> DiT Sentez -> VAE Ses)
        stage_row = QHBoxLayout()
        stage_row.setSpacing(4)
        self._stage_pills = {}
        for s_idx, s_name in [(1, "1. Hazırlık"), (2, "2. Beste LLM"), (3, "3. DiT Sentez"), (4, "4. VAE Ses")]:
            pill = QLabel(s_name)
            pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill.setProperty("class", "stage-pill-idle")
            self._stage_pills[s_idx] = pill
            stage_row.addWidget(pill, 1)
        c.addLayout(stage_row)

        stat_row = QHBoxLayout()
        self.status_lbl = QLabel("Durum: Hazır")
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        self.elapsed_lbl = QLabel("⏱ 00:00")
        self.elapsed_lbl.setProperty("class", "badge")
        self.elapsed_lbl.setVisible(False)
        stat_row.addWidget(self.status_lbl, 1)
        stat_row.addWidget(self.elapsed_lbl)
        c.addLayout(stat_row)

        c.addStretch()
        left_scroll.setWidget(ctrl_panel)
        splitter.addWidget(left_scroll)

        # ==================== SAĞ / ORTA ALAN ====================
        right_wrap = QWidget()
        r = QVBoxLayout(right_wrap)
        r.setContentsMargins(6, 0, 0, 0)
        r.setSpacing(8)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        self.title_lbl = QLabel("Müzik Studio")
        self.title_lbl.setProperty("role", "page-title")
        top_bar.addWidget(self.title_lbl)

        self.track_search = QLineEdit()
        self.track_search.setMinimumWidth(100)
        self.track_search.setMaximumWidth(165)
        self.track_search.setPlaceholderText("Parçalarda ara...")
        self.track_search.textChanged.connect(self._render_track_list)
        top_bar.addWidget(self.track_search)

        self.fav_filter_btn = QPushButton()
        self.fav_filter_btn.setProperty("class", "music-icon-btn")
        self.fav_filter_btn.setFixedSize(28, 28)
        self.fav_filter_btn.setCheckable(True)
        self.fav_filter_btn.setIcon(load_svg_icon("music_star.svg", "#f59e0b", 15))
        self.fav_filter_btn.setToolTip(i18n.pick("Yalnızca Favori Parçaları Göster", "Show Favorite Tracks Only"))
        self.fav_filter_btn.toggled.connect(self._toggle_fav_filter)
        top_bar.addWidget(self.fav_filter_btn)

        self.analyze_audio_btn = QPushButton("Sesten Analiz")
        self.analyze_audio_btn.setIcon(load_svg_icon("ui_music_note.svg", "#a371f7", 14))
        self.analyze_audio_btn.setProperty("class", "mini-btn")
        self.analyze_audio_btn.setToolTip("Bir müzik dosyasından ABC/MIDI Nota, Şarkı Sözü, Stil, BPM ve Ton çıkar")
        self.analyze_audio_btn.clicked.connect(lambda: self._open_audio_analyzer(self._ref_audio_path))
        top_bar.addWidget(self.analyze_audio_btn)

        self.import_audio_btn = QPushButton(i18n.pick("İçe Aktar", "Import"))
        self.import_audio_btn.setProperty("class", "mini-btn")
        self.import_audio_btn.setIcon(load_svg_icon("music_import.svg", "#38bdf8", 14))
        self.import_audio_btn.setToolTip(i18n.pick("Bilgisayardan ses dosyası aç (veya sürükleyip bırak)", "Import local audio file (or drag & drop)"))
        self.import_audio_btn.clicked.connect(self._pick_import_audio)
        top_bar.addWidget(self.import_audio_btn)

        self.out_dir_btn = QPushButton()
        self.out_dir_btn.setProperty("class", "music-icon-btn")
        self.out_dir_btn.setFixedSize(28, 28)
        self.out_dir_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 15))
        self.out_dir_btn.setToolTip("Üretilen tüm müziklerin kaydedildiği klasörü aç")
        self.out_dir_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", str(get_music_output_dir())]))
        top_bar.addWidget(self.out_dir_btn)

        # Tek merkezi Log / Konsol butonu (alttaki tekrar kaldırıldı!)
        self.top_log_btn = QPushButton("Loglar")
        self.top_log_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 13))
        self.top_log_btn.setProperty("class", "mini-btn")
        self.top_log_btn.setCheckable(True)
        self.top_log_btn.setToolTip("Müzik motorunun canlı çalışma, başarım ve hata loglarını aç/kapat")
        self.top_log_btn.toggled.connect(self._set_console_visible)
        top_bar.addWidget(self.top_log_btn)

        top_bar.addStretch()

        self.model_dropdown_btn = QPushButton("Model Seçilmedi ◀")
        self.model_dropdown_btn.setProperty("class", "music-model-pill")
        self.model_dropdown_btn.setCheckable(True)
        self.model_dropdown_btn.setIcon(load_svg_icon("music_sliders.svg", "#58a6ff", 15))
        self.model_dropdown_btn.setToolTip("Sağdan kayarak açılan Model Paketi, Quant, Beste LLM ve Donanım panelini aç/kapat")
        self.model_dropdown_btn.toggled.connect(self._toggle_model_panel)
        top_bar.addWidget(self.model_dropdown_btn)
        r.addLayout(top_bar)

        mid_row = QHBoxLayout()
        mid_row.setContentsMargins(0, 0, 0, 0)
        mid_row.setSpacing(10)

        center_col = QVBoxLayout()
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(8)

        # Orta Liste: Şık, İnce Ayrıntılı Ses Dalga Formlu Parçalar
        self.tracks_scroll = QScrollArea()
        self.tracks_scroll.setWidgetResizable(True)
        self.tracks_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tracks_container = QWidget()
        self.tracks_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tracks_layout = QVBoxLayout(self.tracks_container)
        self.tracks_layout.setContentsMargins(2, 2, 4, 2)
        self.tracks_layout.setSpacing(7)
        self.tracks_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tracks_scroll.setWidget(self.tracks_container)
        center_col.addWidget(self.tracks_scroll, 1)

        # Açılır / Kapanır Canlı Motor & Hata Konsolu
        self.console_frame = QFrame()
        self.console_frame.setProperty("class", "settings-group")
        self.console_frame.setVisible(False)
        cf_l = QVBoxLayout(self.console_frame)
        cf_l.setContentsMargins(8, 6, 8, 6)
        cf_l.setSpacing(5)

        c_hdr = QHBoxLayout()
        self.c_title_lbl = QLabel(">_ Müzik Motoru Logları (Canlı Süreç, Başarım & Hata Çıktısı)")
        self.c_title_lbl.setProperty("role", "section-title")
        c_hdr.addWidget(self.c_title_lbl, 1)

        self.copy_log_b = QPushButton("Log Kopyala")
        self.copy_log_b.setProperty("class", "mini-btn")
        self.copy_log_b.clicked.connect(lambda: QApplication.clipboard().setText(self.console_box.toPlainText()))
        self.clr_log_b = QPushButton("Temizle")
        self.clr_log_b.setProperty("class", "mini-btn")
        self.clr_log_b.clicked.connect(lambda: self.console_box.clear())
        hide_log_b = QPushButton()
        hide_log_b.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 12))
        hide_log_b.setProperty("class", "mini-btn")
        hide_log_b.setFixedWidth(26)
        hide_log_b.clicked.connect(lambda: self._set_console_visible(False))
        for wb in (self.copy_log_b, self.clr_log_b, hide_log_b):
            c_hdr.addWidget(wb)
        cf_l.addLayout(c_hdr)

        self.console_box = QTextEdit()
        self.console_box.setObjectName("TerminalBox")
        self.console_box.setReadOnly(True)
        self.console_box.setFixedHeight(160)
        cf_l.addWidget(self.console_box)
        center_col.addWidget(self.console_frame)

        # Alt Sabit Stüdyo Oynatıcı (Sade & Odaklı — tekrar eden Konsol tuşu yok)
        deck = QFrame()
        deck.setProperty("class", "music-player-deck")
        dl = QHBoxLayout(deck)
        dl.setContentsMargins(12, 8, 12, 8)
        dl.setSpacing(8)

        self.prev_btn = QPushButton()
        self.prev_btn.setProperty("class", "music-icon-btn")
        self.prev_btn.setFixedSize(30, 30)
        self.prev_btn.setIcon(load_svg_icon("music_prev.svg", "#cbd5e1", 15))
        self.prev_btn.clicked.connect(lambda: self._step_track(-1))

        self.deck_play_btn = QPushButton()
        self.deck_play_btn.setProperty("class", "music-play-circle")
        self.deck_play_btn.setFixedSize(36, 36)
        self.deck_play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 16))
        self.deck_play_btn.clicked.connect(self._toggle_current_playback)

        self.next_btn = QPushButton()
        self.next_btn.setProperty("class", "music-icon-btn")
        self.next_btn.setFixedSize(30, 30)
        self.next_btn.setIcon(load_svg_icon("music_next.svg", "#cbd5e1", 15))
        self.next_btn.clicked.connect(lambda: self._step_track(1))

        self.loop_btn = QPushButton()
        self.loop_btn.setProperty("class", "music-icon-btn")
        self.loop_btn.setCheckable(True)
        self.loop_btn.setFixedSize(30, 30)
        self.loop_btn.setIcon(load_svg_icon("music_loop.svg", "#94a3b8", 15))
        self.loop_btn.setToolTip("Tek Parçayı Döngüye Al (Kapalıysa sıradaki parçaya geçer)")
        self.loop_btn.toggled.connect(self._on_loop_toggled)

        self.deck_title_lbl = QLabel("Çalınan Parça: —")
        self.deck_title_lbl.setProperty("role", "meter-device-name")

        self.ab_clear_btn = QPushButton("A-B Loop ✖")
        self.ab_clear_btn.setProperty("class", "mini-btn")
        self.ab_clear_btn.setVisible(False)
        self.ab_clear_btn.clicked.connect(self._clear_ab_loop)

        self.deck_time_lbl = QLabel("00:00 / 00:00")
        self.deck_time_lbl.setProperty("role", "model-meta")

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(85)
        self.vol_slider.setFixedWidth(95)
        self.vol_slider.setToolTip("Ses Seviyesi")
        self.vol_slider.valueChanged.connect(self._on_volume_changed)

        for w in (self.prev_btn, self.deck_play_btn, self.next_btn, self.loop_btn):
            dl.addWidget(w)
        dl.addWidget(self.deck_title_lbl, 1)
        dl.addWidget(self.ab_clear_btn)
        self.speed_combo = QComboBox()
        self.speed_combo.setFixedWidth(64)
        for sp_v in (0.75, 1.0, 1.25, 1.5):
            self.speed_combo.addItem(f"{sp_v:g}x", sp_v)
        self.speed_combo.setCurrentIndex(1)
        self.speed_combo.setToolTip(i18n.pick("Oynatma Hızı", "Playback Speed"))
        self.speed_combo.currentIndexChanged.connect(self._on_playback_speed_changed)

        self.mute_btn = QPushButton()
        self.mute_btn.setProperty("class", "music-icon-btn")
        self.mute_btn.setFixedSize(28, 28)
        self.mute_btn.setIcon(load_svg_icon("music_volume.svg", "#cbd5e1", 15))
        self.mute_btn.setToolTip(i18n.pick("Sessize Al (M)", "Mute / Unmute (M)"))
        self.mute_btn.clicked.connect(self._toggle_mute)

        dl.addWidget(self.deck_time_lbl)
        dl.addWidget(self.speed_combo)
        dl.addWidget(self.mute_btn)
        dl.addWidget(self.vol_slider)
        center_col.addWidget(deck)

        mid_row.addLayout(center_col, 1)

        # ---- SAĞDAN KAYARAK AÇILAN MODEL & QUANT ÇEKMECESİ ----
        self.model_panel = MusicModelDropdownPanel(self)
        self.model_panel.setMinimumWidth(0)
        self.model_panel.setMaximumWidth(0)
        self.model_panel.setVisible(False)
        self.model_panel.config_changed.connect(self._on_model_panel_changed)
        self.model_panel.hardware_alloc_changed.connect(lambda _d: self.hardware_changed.emit())
        self.model_panel.preload_requested.connect(self._on_preload_clicked)
        self.model_panel.close_requested.connect(lambda: self.model_dropdown_btn.setChecked(False))
        self.model_panel.refresh_requested.connect(self._refresh_models)
        self.model_combo = self.model_panel.model_combo
        mid_row.addWidget(self.model_panel)

        r.addLayout(mid_row, 1)

        splitter.addWidget(right_wrap)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter)
        self._setup_shortcuts()
        self.retranslate_ui()

    def retranslate_ui(self):
        self._update_model_pill()
        if not self._is_generating:
            self.status_lbl.setText(i18n.tr("music.status_ready", "Durum: Hazır"))
            self.progress_bar.setFormat(i18n.tr("music.ready", "Hazır"))
        self.title_lbl.setText(i18n.tr("music.title_short", "Müzik Studio"))
        self.lbl_prompt.setText(i18n.tr("music.prompt_label", "Müzik Tarzı & Atmosfer:"))
        self.prompt_text.setPlaceholderText(i18n.tr("music.prompt_placeholder", self.prompt_text.placeholderText()))
        self.raw_prompt_chk.setText(i18n.tr("music.raw_prompt", "Ham"))
        self.raw_prompt_chk.setToolTip(i18n.tr("music.raw_prompt_tip", "Ham istem"))
        self.ai_prompt_btn.setText(i18n.tr("music.ai_write", "AI Yaz"))
        self.ai_prompt_btn.setToolTip(i18n.tr("music.ai_write_tip", "AI Stil Yazıcı"))
        if hasattr(self, "clr_p_btn"):
            self.clr_p_btn.setText(i18n.tr("music.clear", "Temizle"))
        if hasattr(self, "v_lbl"):
            self.v_lbl.setText(i18n.tr("music.vocal_label", "Vokal Modu:"))
        v_labels = [
            i18n.pick("✦ Otomatik (Prompttan Algıla)", "✦ Auto (Detect from Prompt)"),
            i18n.pick("🎹 Enstrümantal / Sözsüz", "🎹 Instrumental Only"),
            i18n.pick("✨ Sözsüz Vokal Dokusu / Voice FX (Efekt & Tını)", "✨ Wordless Vocal Texture / Voice FX"),
            i18n.pick("🎤 Kadın Vokal", "🎤 Female Vocal"),
            i18n.pick("🎙 Erkek Vokal", "🎙 Male Vocal"),
            i18n.pick("👥 Düet / Çok Sesli", "👥 Duet / Multi-Vocal"),
            i18n.pick("🎼 Atmosferik Koro", "🎼 Atmospheric Choir"),
        ]
        for iv, tv in enumerate(v_labels):
            if iv < self.vocal_combo.count():
                self.vocal_combo.setItemText(iv, tv)

        self.lbl_lyrics.setText(i18n.tr("music.lyrics_label", "Şarkı Sözleri / Bölüm:"))
        self.lyrics_text.setPlaceholderText(i18n.tr("music.lyrics_placeholder", self.lyrics_text.placeholderText()))
        self.ai_lyrics_btn.setText(i18n.tr("music.ai_lyrics", "AI Söz"))
        self.ai_lyrics_btn.setToolTip(i18n.tr("music.ai_lyrics_tip", "AI Söz Yazıcı"))
        if hasattr(self, "clr_l_btn"):
            self.clr_l_btn.setText(i18n.tr("music.clear", "Temizle"))
        if hasattr(self, "ref_lbl"):
            self.ref_lbl.setText(i18n.tr("music.ref_label", "Referans Ses / Cover:"))
        if not self._ref_audio_path:
            self.ref_btn.setText(i18n.tr("music.ref_pick", "Ses Seç (--ref-audio)"))
        if hasattr(self, "rm_lbl"):
            self.rm_lbl.setText(i18n.tr("music.ref_mode_label", "Referans Modu:"))
        rm_labels = [
            i18n.pick("🎵 Melodi & Akor Cover (Yeni Aranje)", "🎵 Melody & Chord Cover"),
            i18n.pick("🎛 Stil & Enstrüman Referansı", "🎛 Style & Timbre Reference"),
            i18n.pick("⏩ Parçayı Uzat (Extend)", "⏩ Extend Track"),
            i18n.pick("🎨 Bölüm Yenile (Repaint)", "🎨 Repaint Section"),
        ]
        for ir, tr_s in enumerate(rm_labels):
            if ir < self.ref_mode_combo.count():
                self.ref_mode_combo.setItemText(ir, tr_s)

        if hasattr(self, "fid_t"):
            self.fid_t.setText(i18n.tr("music.fidelity_label", "● Prompta Sadakat:"))
        if hasattr(self, "cre_t"):
            self.cre_t.setText(i18n.tr("music.creativity_label", "● Yaratıcılık & Doğaçlama:"))
        self.ideal_reset_btn.setText(i18n.tr("music.ideal_btn", "İdeal"))
        self.ideal_reset_btn.setToolTip(i18n.tr("music.ideal_tip", "İdeal ayarlar"))
        self._on_fidelity_changed(self.fid_slider.value())
        self._on_creativity_changed(self.cre_slider.value())

        for s_i in (1, 2, 3, 4):
            if s_i in self._stage_pills:
                self._stage_pills[s_i].setText(i18n.tr(f"music.stage_{s_i}", self._stage_pills[s_i].text()))

        self.gen_btn.setText("  " + i18n.tr("music.generate", "MÜZİK ÜRET"))
        self.stop_gen_btn.setText(i18n.tr("music.stop", "Durdur"))
        self.track_search.setPlaceholderText(i18n.tr("music.search_tracks", "Parçalarda ara..."))
        self.fav_filter_btn.setToolTip(i18n.tr("music.fav_filter_tip", "Yalnızca Favoriler"))
        self.analyze_audio_btn.setText(i18n.tr("music.analyze_audio", "Sesten Analiz"))
        self.analyze_audio_btn.setToolTip(i18n.tr("music.analyze_tip", "Sesten Nota & Stil Analizi"))
        if hasattr(self, "import_audio_btn"):
            self.import_audio_btn.setText(i18n.tr("music.import_btn", "İçe Aktar"))
            self.import_audio_btn.setToolTip(i18n.tr("music.import_tip", "Ses Dosyası İçe Aktar"))
        self.out_dir_btn.setToolTip(i18n.tr("music.folder_tip", "Klasörü Aç"))
        self.top_log_btn.setText(i18n.tr("music.logs", "Loglar"))
        self.top_log_btn.setToolTip(i18n.tr("music.logs_tip", "Motor Logları"))
        self.model_dropdown_btn.setToolTip(i18n.tr("music.model_pill_tip", "Model & Donanım Paneli"))

        if hasattr(self, "c_title_lbl"):
            self.c_title_lbl.setText(i18n.tr("music.console_title", ">_ Müzik Motoru Logları"))
        if hasattr(self, "copy_log_b"):
            self.copy_log_b.setText(i18n.tr("music.copy_log", "Log Kopyala"))
        if hasattr(self, "clr_log_b"):
            self.clr_log_b.setText(i18n.tr("music.clear", "Temizle"))

        self.loop_btn.setToolTip(i18n.tr("music.loop_tip", "Tek Parçayı Döngüye Al"))
        if not self._current_track_id:
            self.deck_title_lbl.setText(i18n.tr("music.now_playing", "Çalınan Parça: —"))
        if hasattr(self, "speed_combo"):
            self.speed_combo.setToolTip(i18n.tr("music.speed_tip", "Oynatma Hızı"))
        if hasattr(self, "mute_btn"):
            self.mute_btn.setToolTip(i18n.tr("music.mute_tip", "Sessize Al (M)"))
        self.vol_slider.setToolTip(i18n.tr("music.volume_tip", "Ses Seviyesi"))

        for card in self._track_cards.values():
            if hasattr(card, "retranslate_ui"):
                card.retranslate_ui()
        if not self._track_cards:
            self._render_track_list()

    def sync_hardware_from_config(self):
        if hasattr(self, "model_panel"):
            self.model_panel.sync_hardware_from_config()
            self._update_model_pill()

    def select_model_by_path(self, model_path: str):
        self._refresh_models()
        self.model_panel.select_model_path(model_path)
        self._update_model_pill()

    # ---- Aşama Göstergesi & Canlı Kronometre ----
    def _update_stage_pills(self, active_idx: int, failed: bool = False):
        self._gen_stage_idx = active_idx
        for idx, pill in self._stage_pills.items():
            if active_idx == 0:
                cls = "stage-pill-idle"
            elif active_idx >= 5:
                cls = "stage-pill-done"
            elif idx < active_idx:
                cls = "stage-pill-done"
            elif idx == active_idx:
                cls = "stage-pill-err" if failed else "stage-pill-active"
            else:
                cls = "stage-pill-idle"
            if pill.property("class") != cls:
                pill.setProperty("class", cls)
                pill.style().unpolish(pill)
                pill.style().polish(pill)

    def _tick_gen_clock(self):
        if not self._is_generating or self._gen_start_ts <= 0:
            return
        el = time.monotonic() - self._gen_start_ts
        t_str = fmt_mmss(el)
        self.elapsed_lbl.setText(f"⏱ {t_str}")
        self.progress_bar.setFormat(f"%{self._gen_cur_pct}  •  {self._gen_cur_stage_lbl}  •  ⏱ {t_str}")

    @pyqtSlot(int, str)
    def _on_stage_changed(self, stage_idx: int, stage_title: str):
        self._gen_cur_stage_lbl = stage_title
        self._update_stage_pills(stage_idx)
        self._tick_gen_clock()

    # ---- Sol Panel Yardımcıları ----
    def _append_style_tag(self, tag: str):
        cur = self.prompt_text.toPlainText().strip()
        if tag.lower() in cur.lower():
            return
        self.prompt_text.setPlainText(f"{cur}, {tag}" if cur else tag)

    def _insert_lyrics_tag(self, tag: str):
        cursor = self.lyrics_text.textCursor()
        cur_txt = self.lyrics_text.toPlainText()
        prefix = "\n\n" if (cur_txt and not cur_txt.endswith("\n")) else ("\n" if cur_txt and not cur_txt.endswith("\n\n") else "")
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(f"{prefix}{tag}\n")
        self.lyrics_text.setTextCursor(cursor)
        self.lyrics_text.setFocus()

    def _on_vocal_mode_changed(self):
        vm = self.vocal_combo.currentData() or "auto"
        if vm == "instrumental":
            ph = i18n.pick(
                "Enstrümantal mod seçili — yalnızca bölüm yapısı ([Intro], [Build-up], [Drop], [Outro]) ekleyebilirsiniz.",
                "Instrumental mode — optionally add structure tags ([Intro], [Build-up], [Drop], [Outro])."
            )
        elif vm in ("vocal_fx", "choir"):
            ph = i18n.pick(
                "Sözsüz vokal / koro seçili — boş bırakabilirsiniz (otomatik sözsüz vokal şablonu kullanılır).",
                "Wordless vocal / choir mode — leave blank for automatic vocalize textures."
            )
        elif vm in ("female", "male", "duet"):
            ph = i18n.pick(
                "Vokal modu seçili — şarkı sözü yazın veya 'AI Söz' ile üretin (boş bırakılırsa melodik vokal kullanılır).",
                "Vocal mode active — enter lyrics or click 'AI Lyrics' (blank uses melodic vocalization)."
            )
        else:
            ph = i18n.tr("music.lyrics_placeholder", "Şarkı sözlerini veya bölüm yapısını ([Intro], [Verse], [Chorus]...) buraya yazabilirsiniz...")
        self.lyrics_text.setPlaceholderText(ph)
        self._save_current_music_cfg()

    def _pick_ref_audio(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Referans Ses / Cover Seç", os.path.expanduser("~/Music"), "Audio (*.wav *.mp3 *.ogg *.flac)")
        if fp:
            self._set_ref_audio(fp)

    def _set_ref_audio(self, fp: str):
        self._ref_audio_path = fp
        short = Path(fp).name
        if len(short) > 26:
            short = short[:23] + "..."
        self.ref_btn.setText(f"Referans: {short}")
        self.ref_clear_btn.setVisible(True)

    def _clear_ref_audio(self):
        self._ref_audio_path = ""
        self.ref_btn.setText("Ses Seç (--ref-audio)")
        self.ref_clear_btn.setVisible(False)

    def _refresh_calibrated_params_preview(self):
        if not hasattr(self, "cal_params_lbl") or not hasattr(self, "model_panel"):
            return
        cfg = self.model_panel.collect_config()
        eng = cfg.get("engine_type", "ace_step")
        mname = os.path.basename(cfg.get("model_path", ""))
        self.cal_params_lbl.setText(
            "⚙ " + describe_engine_params(eng, self.fid_slider.value(), self.cre_slider.value(), model_name=mname)
        )

    def _apply_ideal_engine_preset(self):
        cfg = self.model_panel.collect_config()
        eng = cfg.get("engine_type", "ace_step")
        cap = ENGINE_CAPABILITIES.get(eng, ENGINE_CAPABILITIES["ace_step"])
        mpath = str(cfg.get("model_path") or "").lower()
        steps_ideal = (16 if "sftturbo" in mpath else (8 if "turbo" in mpath else 50)) if eng == "ace_step" else int(cap.get("ideal_steps", 20))

        self.fid_slider.setValue(int(cap.get("ideal_fidelity", 50)))
        self.cre_slider.setValue(int(cap.get("ideal_creativity", 50)))
        self.model_panel.steps_spin.setValue(steps_ideal)
        self._refresh_calibrated_params_preview()
        self.status_lbl.setText(f"🎯 {eng.upper()} için en kararlı resmi ayarlar yüklendi ({steps_ideal} adım).")

    def _on_fidelity_changed(self, val: int):
        lbl = i18n.pick("Serbest", "Free") if val < 35 else (i18n.pick("Model İdeali", "Model Ideal") if val < 65 else (i18n.pick("Yüksek Sadakat", "High Fidelity") if val < 88 else i18n.pick("Çok Sıkı", "Strict")))
        self.fid_val_lbl.setText(f"%{val} ({lbl})")
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _on_creativity_changed(self, val: int):
        lbl = i18n.pick("Kararlı / Sade", "Stable / Clean") if val < 35 else (i18n.pick("Model İdeali", "Model Ideal") if val < 68 else i18n.pick("Deneysel / Doğaçlama", "Experimental"))
        self.cre_val_lbl.setText(f"%{val} ({lbl})")
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _ask_local_llm(self, mode: str):
        if not self.llm_engine or not self.llm_engine.is_running():
            QMessageBox.information(
                self, "Yerel LLM Gerekli",
                "AI Stil / Söz yazıcısını kullanmak için önce Modeller sekmesinden bir Dil Modeli (LLM) yükleyin."
            )
            return
        port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        key = self.gateway.api_key if self.gateway else ""
        seed_txt = self.prompt_text.toPlainText().strip()
        self.ai_prompt_btn.setEnabled(False)
        self.ai_lyrics_btn.setEnabled(False)
        self.status_lbl.setText("✨ Yerel LLM müzik istemi / söz yazıyor...")
        eng_now = self.model_panel.collect_config().get("engine_type", "ace_step")
        self._ai_worker = MusicAIPromptWorker(port, key, mode, seed_txt, self.vocal_combo.currentData() or "auto", target_engine=eng_now, parent=self)
        self._ai_worker.result_ready.connect(self._on_ai_prompt_ready, Qt.ConnectionType.QueuedConnection)
        self._ai_worker.start()

    @pyqtSlot(str, str, str)
    def _on_ai_prompt_ready(self, mode: str, text: str, err: str):
        self.ai_prompt_btn.setEnabled(True)
        self.ai_lyrics_btn.setEnabled(True)
        if err:
            self.status_lbl.setText(f"⚠ AI Yazıcı hatası: {err}")
            return
        if mode == "prompt" and text:
            self.prompt_text.setPlainText(text)
            self.status_lbl.setText("✓ AI müzik tarzı istemi oluşturuldu.")
        elif mode == "lyrics" and text:
            self.lyrics_text.setPlainText(text)
            self.status_lbl.setText("✓ AI şarkı sözleri oluşturuldu.")

    # ---- Sağdan Kayan Çekmece & Konsol ----
    def _set_console_visible(self, visible: bool):
        self.console_frame.setVisible(visible)
        self.top_log_btn.blockSignals(True)
        self.top_log_btn.setChecked(visible)
        self.top_log_btn.blockSignals(False)

    def _toggle_model_panel(self, checked: bool):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        target_w = 445 if checked else 0
        if checked:
            self.model_panel.setVisible(True)
        cur_w = self.model_panel.width() if self.model_panel.isVisible() else 0

        a1 = QPropertyAnimation(self.model_panel, b"minimumWidth")
        a1.setDuration(220); a1.setStartValue(cur_w); a1.setEndValue(target_w); a1.setEasingCurve(QEasingCurve.Type.OutCubic)
        a2 = QPropertyAnimation(self.model_panel, b"maximumWidth")
        a2.setDuration(220); a2.setStartValue(cur_w); a2.setEndValue(target_w); a2.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp = QParallelAnimationGroup(self)
        grp.addAnimation(a1); grp.addAnimation(a2)
        if not checked:
            grp.finished.connect(lambda: self.model_panel.setVisible(False))
        self._drawer_anim = grp
        grp.start()
        self._update_model_pill(opened=checked)

    def _update_model_pill(self, opened: bool = None):
        is_open = self.model_dropdown_btn.isChecked() if opened is None else opened
        arrow = " ▶" if is_open else " ◀"
        self.model_dropdown_btn.setText(self.model_panel.summary_pill_text() + arrow)

    def _refresh_models(self):
        music_dir = self.config.get("paths", {}).get("music", "")
        bundles = ModelScanner.scan_media_bundles(music_dir, category="music")
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
            seen = {b["path"] for b in bundles}
            for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                if cm.get("format") == "CMF" and classify_cortiq_cmf_category(cm["path"]) == "music" and cm["path"] not in seen:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(Path(cm["path"]).parent),
                        files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                        category="music",
                        publisher=cm.get("publisher", ""),
                        model_folder=cm.get("model_folder", ""),
                        is_single_root_file=True
                    ))
                    seen.add(cm["path"])

        last_m = self.model_store.get_last_selected("music")
        self.model_panel.set_bundles(bundles, preferred_path=last_m)
        if last_m:
            saved = self.model_store.get_media_config("music", last_m, {})
            if saved:
                self.model_panel.apply_saved_config(saved)
                if "vocal_mode" in saved and (i := self.vocal_combo.findData(saved["vocal_mode"])) >= 0:
                    self.vocal_combo.setCurrentIndex(i)
                if "fidelity" in saved:
                    self.fid_slider.setValue(int(saved["fidelity"]))
                if "creativity" in saved:
                    self.cre_slider.setValue(int(saved["creativity"]))
                if "raw_prompt" in saved:
                    self.raw_prompt_chk.setChecked(bool(saved["raw_prompt"]))
        self._update_model_pill()

    def _update_ref_capabilities_ui(self):
        if not hasattr(self, "ref_cap_lbl"):
            return
        eng = self.model_panel.collect_config().get("engine_type", "ace_step")
        cap = ENGINE_CAPABILITIES.get(eng, ENGINE_CAPABILITIES["ace_step"])
        modes = cap.get("ref_modes") or ()
        has_any = len(modes) > 0
        self.ref_btn.setEnabled(has_any)
        self.ref_mode_combo.setEnabled(has_any)
        self.ref_cap_lbl.setText(cap.get("ref_hint", ""))

    def _open_audio_analyzer(self, audio_path: str = ""):
        if not audio_path and self._current_track_id:
            t = self._find_track(self._current_track_id)
            audio_path = t.get("path", "")
        dlg = MusicAudioAnalyzerDialog(initial_audio=audio_path, parent=self)
        dlg.apply_to_studio_requested.connect(self._on_analysis_applied)
        dlg.exec()

    @pyqtSlot(dict)
    def _on_analysis_applied(self, data: dict):
        if data.get("caption"):
            self.prompt_text.setPlainText(data["caption"])
        if data.get("lyrics"):
            self.lyrics_text.setPlainText(data["lyrics"])
        if data.get("audio_path"):
            self._set_ref_audio(data["audio_path"])
        upd = {}
        if int(data.get("bpm") or 0) > 0:
            upd["bpm"] = int(data["bpm"])
        if data.get("keyscale"):
            upd["musical_key"] = data["keyscale"]
        if upd:
            self.model_panel.apply_saved_config(upd)
        self.status_lbl.setText("✓ Ses analizi (Stil / Söz / BPM / Ton) Müzik Studio'ya aktarıldı.")

    def _on_model_panel_changed(self):
        self._update_model_pill()
        self._update_ref_capabilities_ui()
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _save_current_music_cfg(self):
        cfg = self.model_panel.collect_config()
        mpath = cfg.get("model_path", "")
        if mpath:
            cfg["vocal_mode"] = self.vocal_combo.currentData() or "auto"
            cfg["fidelity"] = self.fid_slider.value()
            cfg["creativity"] = self.cre_slider.value()
            cfg["raw_prompt"] = self.raw_prompt_chk.isChecked()
            self.model_store.set_last_selected("music", mpath)
            clean_cfg = {k: v for k, v in cfg.items() if k not in ("backend", "dit_gpu", "lm_gpu")}
            self.model_store.save_media_config("music", mpath, clean_cfg)

    def _on_preload_clicked(self):
        cfg = self.model_panel.collect_config()
        self.model_panel.preload_btn.setEnabled(False)
        self.model_panel.preload_btn.setText("⏳ Paket belleğe ön-yükleniyor...")
        threading.Thread(target=self.engine_mgr.toggle_preload, args=(cfg,), daemon=True).start()

    @pyqtSlot(bool, str)
    def _on_preload_state(self, ready: bool, msg: str):
        self.model_panel.preload_btn.setEnabled(True)
        self.model_panel.preload_btn.setText("✓ Paket Bellekte Hazır (Tekrar Ön-Yükle)" if ready else "⚡ Paketi Bellekte Hazır Tut (Ön-Yükle)")
        self.status_lbl.setText(msg)

    # ---- Müzik Üretimi ----
    def _start_generation(self):
        if self._is_generating:
            return
        cfg = self.model_panel.collect_config()
        if not cfg.get("model_path"):
            self.model_dropdown_btn.setChecked(True)
            self.status_lbl.setText("⚠ Lütfen sağdaki Model Paneli'nden bir müzik modeli seçin.")
            return

        b_chk = check_bundle_missing_components(cfg.get("folder_path", ""), "music")
        if b_chk and b_chk.get("missing_components"):
            dlg = MissingComponentsDialog(b_chk, "music", self.download_manager, parent=self)
            dlg.open_downloads_requested.connect(self.open_downloads_requested.emit)
            dlg.exec()
            if not dlg.proceed_anyway:
                if dlg.queued_downloads > 0:
                    self.status_lbl.setText(f"⬇ {dlg.queued_downloads} eksik müzik bileşeni indirme kuyruğuna eklendi.")
                return

        cfg["prompt"] = self.prompt_text.toPlainText().strip()
        cfg["raw_prompt"] = self.raw_prompt_chk.isChecked()
        cfg["lyrics"] = self.lyrics_text.toPlainText().strip()
        if not cfg["prompt"] and not cfg["lyrics"] and not self._ref_audio_path:
            self.status_lbl.setText("⚠ Lütfen sol kutuya bir müzik tarzı/prompt veya şarkı sözü girin.")
            self.prompt_text.setFocus()
            return
        cfg["vocal_mode"] = self.vocal_combo.currentData() or "auto"
        cfg["ref_audio"] = self._ref_audio_path
        cfg["ref_mode"] = self.ref_mode_combo.currentData() or "cover"
        cfg["fidelity"] = self.fid_slider.value()
        cfg["creativity"] = self.cre_slider.value()
        self._save_current_music_cfg()

        self._is_generating = True
        self._gen_start_ts = time.monotonic()
        self._gen_cur_pct = 5
        self._gen_cur_stage_lbl = "Hazırlık"
        self.gen_btn.setVisible(False)
        self.stop_gen_btn.setVisible(True)
        self.elapsed_lbl.setText("⏱ 00:00")
        self.elapsed_lbl.setVisible(True)

        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat("%5  •  Hazırlık  •  ⏱ 00:00")
        self._update_stage_pills(1)
        self._gen_timer.start()
        self.status_lbl.setText("Müzik sentezi başlatılıyor...")
        self.model_dropdown_btn.setChecked(False)

        threading.Thread(target=self.engine_mgr.generate_batch, args=(cfg,), daemon=True).start()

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
    def _on_track_generated(self, track_rec: dict):
        self.library.add_track(track_rec)
        self._render_track_list()
        self._play_track_by_id(track_rec["id"])

    @pyqtSlot(bool, str)
    def _on_gen_finished(self, ok: bool, msg: str):
        self._is_generating = False
        self._gen_timer.stop()
        el_sec = max(0.1, time.monotonic() - self._gen_start_ts) if self._gen_start_ts > 0 else 0.0
        t_str = fmt_mmss(el_sec)

        self.stop_gen_btn.setVisible(False)
        self.gen_btn.setVisible(True)
        self.elapsed_lbl.setText(f"⏱ {t_str}")
        self.status_lbl.setText(msg)

        if ok:
            self.progress_bar.setValue(100)
            self.progress_bar.setProperty("class", "load-bar-ready")
            self.progress_bar.setFormat(f"✓ Tamamlandı  •  Toplam Süre: {t_str}")
            self._update_stage_pills(5)
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setProperty("class", "vram-bar-over")
            self.progress_bar.setFormat(f"Hata / Durduruldu  •  {t_str}")
            self._update_stage_pills(max(1, self._gen_stage_idx), failed=True)
            self._set_console_visible(True)
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)

    # ---- Parça Listesi & Oynatma ----
    def _toggle_fav_filter(self, checked: bool):
        self._filter_favorites = checked
        self._render_track_list()

    def _render_track_list(self):
        while self.tracks_layout.count():
            it = self.tracks_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._track_cards.clear()

        q = self.track_search.text().strip().lower() if hasattr(self, "track_search") else ""
        shown = []
        for t in self.library.tracks:
            if self._filter_favorites and not t.get("favorite"):
                continue
            if q and (q not in t.get("title", "").lower() and q not in t.get("prompt", "").lower() and q not in t.get("engine", "").lower()):
                continue
            shown.append(t)

        if not shown:
            empty = QFrame()
            empty.setProperty("class", "settings-group")
            el = QVBoxLayout(empty)
            el.setContentsMargins(20, 26, 20, 26)
            lbl = QLabel(i18n.tr("music.empty_tracks", "🎵 Henüz üretilmiş bir parça yok."))
            lbl.setProperty("role", "muted")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            el.addWidget(lbl)
            self.tracks_layout.addWidget(empty)
            return

        is_playing = bool((self._using_stem_mixer and self.stem_mixer.is_playing()) or (self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState))
        for t in shown:
            card = MusicTrackCard(t, parent=self.tracks_container)
            card.play_toggled.connect(self._on_card_play_toggled)
            card.seek_requested.connect(self._on_card_seek)
            card.ab_loop_requested.connect(self._on_card_ab_loop)
            card.export_format_requested.connect(self._on_card_export_format)
            card.open_folder_requested.connect(self._on_card_open_folder)
            card.delete_requested.connect(self._on_card_delete)
            card.favorite_toggled.connect(self._on_card_fav_toggled)
            card.remix_requested.connect(self._on_card_remix)
            card.use_as_ref_requested.connect(self._set_ref_audio)
            card.rename_requested.connect(self.library.rename_track)
            card.mastering_requested.connect(self._open_mastering_dialog)
            card.analyze_requested.connect(self._open_audio_analyzer)
            card.stem_mix_changed.connect(self._on_card_stem_mix_changed)
            card.stem_bounce_requested.connect(self._on_card_stem_bounce)

            is_cur = (t["id"] == self._current_track_id)
            card.set_playing_state(is_cur and is_playing, is_cur)
            self._track_cards[t["id"]] = card
            self.tracks_layout.addWidget(card)

    def _find_track(self, tid: str) -> dict:
        for t in self.library.tracks:
            if t.get("id") == tid:
                return t
        return {}

    def _play_track_by_id(self, tid: str):
        if not self.player:
            return
        t = self._find_track(tid)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        self._ab_bounds = None
        if hasattr(self, 'stem_mixer'):
            self.stem_mixer.set_ab_bounds_ms(None)
        self.ab_clear_btn.setVisible(False)
        self._current_track_id = tid
        self.deck_title_lbl.setText(f"🎵 {t.get('title', Path(t['path']).name)}")
        self._stop_stem_mixer_if_active()
        self.player.setSource(QUrl.fromLocalFile(t["path"]))
        self.player.play()
        self._sync_all_card_states()

    @pyqtSlot(str)
    def _on_card_play_toggled(self, tid: str):
        if not self.player:
            return
        if tid == self._current_track_id:
            self._toggle_current_playback()
        else:
            self._play_track_by_id(tid)

    def _toggle_current_playback(self):
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(self._current_track_id):
            if self.stem_mixer.is_playing():
                self.stem_mixer.pause()
            else:
                self.stem_mixer.play()
            self._sync_all_card_states()
            return
        if not self.player:
            return
        if not self._current_track_id and self.library.tracks:
            self._play_track_by_id(self.library.tracks[0]["id"])
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()
        self._sync_all_card_states()

    def _step_track(self, delta: int):
        ids = list(self._track_cards.keys())
        if not ids:
            return
        nxt = (ids.index(self._current_track_id) + delta) % len(ids) if self._current_track_id in ids else 0
        self._play_track_by_id(ids[nxt])

    @pyqtSlot(str, float)
    def _on_card_seek(self, tid: str, ratio: float):
        if self._using_stem_mixer and tid == self._current_track_id and self.stem_mixer.is_loaded_for(tid):
            self.stem_mixer.seek_ratio(ratio)
            self._on_stem_mixer_position(self.stem_mixer.position_ms(), self.stem_mixer.duration_ms())
            return
        if not self.player:
            return
        if tid != self._current_track_id:
            self._play_track_by_id(tid)
        dur = self.player.duration()
        if dur > 0:
            self.player.setPosition(int(ratio * dur))

    @pyqtSlot(str, float, float)
    def _on_card_ab_loop(self, tid: str, a_ratio: float, b_ratio: float):
        if not self.player:
            return
        if tid != self._current_track_id:
            self._play_track_by_id(tid)
        use_mix = bool(self._using_stem_mixer and tid == self._current_track_id and self.stem_mixer.is_loaded_for(tid))
        dur = self.stem_mixer.duration_ms() if use_mix else self.player.duration()
        if dur > 0:
            a_ms, b_ms = int(a_ratio * dur), int(b_ratio * dur)
            self._ab_bounds = (a_ms, b_ms)
            self.ab_clear_btn.setText(f"A-B: {fmt_mmss(a_ms / 1000)}–{fmt_mmss(b_ms / 1000)} ✖")
            self.ab_clear_btn.setVisible(True)
            if use_mix:
                self.stem_mixer.set_ab_bounds_ms(self._ab_bounds)
                self.stem_mixer.seek_ms(a_ms)
            else:
                self.player.setPosition(a_ms)

    def _clear_ab_loop(self):
        self._ab_bounds = None
        self.ab_clear_btn.setVisible(False)
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.waveform.clear_ab_loop()

    def _on_loop_toggled(self, checked: bool):
        self._loop_single = checked
        self.loop_btn.setIcon(load_svg_icon("music_loop.svg", "#3584e4" if checked else "#94a3b8", 15))

    def _on_player_position(self, pos_ms: int):
        dur_ms = self.player.duration() if self.player else 0
        if self._ab_bounds and pos_ms >= self._ab_bounds[1]:
            self.player.setPosition(self._ab_bounds[0])
            return
        self.deck_time_lbl.setText(f"{fmt_mmss(pos_ms / 1000)} / {fmt_mmss(dur_ms / 1000)}")
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.set_playback_progress(pos_ms, dur_ms)

    def _on_player_duration(self, dur_ms: int):
        self.deck_time_lbl.setText(f"00:00 / {fmt_mmss(dur_ms / 1000)}")

    def _on_playback_state_changed(self, _st):
        self._sync_all_card_states()

    def _on_media_status(self, status):
        if HAS_AUDIO_PLAYER and status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._loop_single and self.player:
                self.player.setPosition(0)
                self.player.play()
            elif len(self._track_cards) > 1:
                self._step_track(1)
            else:
                self._sync_all_card_states()

    def _sync_all_card_states(self):
        is_playing = bool((self._using_stem_mixer and self.stem_mixer.is_playing()) or (self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState))
        self.deck_play_btn.setIcon(load_svg_icon("music_pause.svg" if is_playing else "music_play.svg", "#ffffff", 16))
        for tid, card in self._track_cards.items():
            is_cur = (tid == self._current_track_id)
            card.set_playing_state(is_cur and is_playing, is_cur)

    # ---- Dışa Aktarma, Klasör, Sil, Favori, Remix ----
    @pyqtSlot(str, str, bool)
    def _on_card_export_format(self, tid: str, target_fmt: str, normalize: bool):
        t = self._find_track(tid)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        safe_name = Path(t["path"]).stem + ("_mastered" if normalize else "")
        default_dst = os.path.expanduser(f"~/Music/{safe_name}.{target_fmt}")
        filt_map = {
            "wav": "WAV Audio (*.wav)",
            "mp3": "MP3 Audio (*.mp3)",
            "ogg": "OGG Vorbis (*.ogg)",
            "flac": "FLAC Lossless (*.flac)",
        }
        dest, _ = QFileDialog.getSaveFileName(self, f"{target_fmt.upper()} Olarak İndir / Kaydet", default_dst, filt_map.get(target_fmt, "*"))
        if not dest:
            return
        if not dest.lower().endswith(f".{target_fmt}"):
            dest += f".{target_fmt}"
        self.status_lbl.setText(f"⏳ {target_fmt.upper()} formatına dönüştürülüyor...")
        ok, msg = export_audio_format(t["path"], dest, target_fmt, normalize=normalize, metadata=t)
        self.status_lbl.setText(f"{'✓' if ok else '⚠'} {msg}")
        if not ok:
            QMessageBox.warning(self, "Dışa Aktarma Hatası", msg)

    @pyqtSlot(str)
    def _on_card_open_folder(self, audio_path: str):
        folder = str(Path(audio_path).parent) if audio_path else str(get_music_output_dir())
        if os.path.isdir(folder):
            subprocess.Popen(["xdg-open", folder])

    @pyqtSlot(str)
    def _on_card_delete(self, tid: str):
        t = self._find_track(tid)
        if not t:
            return
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Parçayı Sil")
        msg_box.setText(f"'{t.get('title', 'Parça')}' kaydını nasıl silmek istiyorsunuz?")
        b_disk = msg_box.addButton("Listeden ve Diskten Sil", QMessageBox.ButtonRole.DestructiveRole)
        b_list = msg_box.addButton("Sadece Listeden Kaldır", QMessageBox.ButtonRole.AcceptRole)
        b_cancel = msg_box.addButton("İptal", QMessageBox.ButtonRole.RejectRole)
        msg_box.exec()
        clicked = msg_box.clickedButton()
        if clicked == b_cancel:
            return
        if tid == self._current_track_id and self.player:
            self.player.stop()
            self._current_track_id = ""
            self.deck_title_lbl.setText("Çalınan Parça: —")
        self.library.remove_track(tid, delete_file=(clicked == b_disk))
        self._render_track_list()

    @pyqtSlot(str)
    def _on_card_fav_toggled(self, tid: str):
        new_fav = self.library.toggle_favorite(tid)
        card = self._track_cards.get(tid)
        if card:
            card.set_favorite(new_fav)
        if self._filter_favorites:
            self._render_track_list()

    @pyqtSlot(dict)
    def _on_card_remix(self, track: dict):
        if track.get("prompt"):
            self.prompt_text.setPlainText(track["prompt"])
        if track.get("lyrics"):
            self.lyrics_text.setPlainText(track["lyrics"])
        if (i := self.vocal_combo.findData(track.get("vocal_mode", "auto"))) >= 0:
            self.vocal_combo.setCurrentIndex(i)
        if "fidelity" in track:
            self.fid_slider.setValue(int(track["fidelity"]))
        if "creativity" in track:
            self.cre_slider.setValue(int(track["creativity"]))
        self.model_panel.apply_saved_config({
            "steps": int(track.get("steps") or 8),
            "seed": int(track.get("seed") if track.get("seed") is not None else -1),
            "bpm": int(track.get("bpm") or 0),
            "musical_key": track.get("musical_key", "Auto"),
        })
        self.status_lbl.setText(f"♻ '{track.get('title', 'Parça')}' ayarları sol panele yüklendi.")


    # ---- Pro Oynatıcı, İçe Aktarma, Sürükle-Bırak, Mastering & Kısayollar ----
    def _setup_shortcuts(self):
        def _bind(key_seq, fn):
            sc = QShortcut(QKeySequence(key_seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
            return sc

        self._sc_play = _bind("Space", self._shortcut_play_pause)
        self._sc_back = _bind("Left", lambda: self._shortcut_seek_delta(-5000))
        self._sc_fwd = _bind("Right", lambda: self._shortcut_seek_delta(5000))
        self._sc_mute = _bind("M", self._shortcut_mute)
        self._sc_loop = _bind("L", self._shortcut_loop)

    def _is_typing_focused(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QTextEdit, QLineEdit))

    def _shortcut_play_pause(self):
        if not self._is_typing_focused():
            self._toggle_current_playback()

    def _shortcut_seek_delta(self, delta_ms: int):
        if self._is_typing_focused() or not self._current_track_id:
            return
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(self._current_track_id):
            dur = self.stem_mixer.duration_ms()
            if dur > 0:
                self.stem_mixer.seek_ms(max(0, min(dur, self.stem_mixer.position_ms() + delta_ms)))
                self._on_stem_mixer_position(self.stem_mixer.position_ms(), dur)
            return
        if not self.player:
            return
        dur = self.player.duration()
        if dur > 0:
            self.player.setPosition(max(0, min(dur, self.player.position() + delta_ms)))

    def _shortcut_mute(self):
        if not self._is_typing_focused():
            self._toggle_mute()

    def _shortcut_loop(self):
        if not self._is_typing_focused():
            self.loop_btn.setChecked(not self.loop_btn.isChecked())

    def _on_playback_speed_changed(self):
        if self.player and hasattr(self, "speed_combo"):
            rate = float(self.speed_combo.currentData() or 1.0)
            self.player.setPlaybackRate(rate)

    def _toggle_mute(self):
        if not self.audio_output:
            return
        self._is_muted = not self._is_muted
        self.audio_output.setMuted(self._is_muted)
        if hasattr(self, 'stem_mixer'):
            self.stem_mixer.set_muted(self._is_muted)
        self.mute_btn.setIcon(load_svg_icon(
            "music_mute.svg" if self._is_muted else "music_volume.svg",
            "#f87171" if self._is_muted else "#cbd5e1",
            15,
        ))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith((".wav", ".mp3", ".flac", ".ogg", ".m4a")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                fp = u.toLocalFile()
                if os.path.isfile(fp) and fp.lower().endswith((".wav", ".mp3", ".flac", ".ogg", ".m4a")):
                    self._import_external_audio(fp)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def _pick_import_audio(self):
        fp, _ = QFileDialog.getOpenFileName(
            self,
            i18n.pick("Ses Dosyası İçe Aktar", "Import Audio File"),
            os.path.expanduser("~/Music"),
            "Audio (*.wav *.mp3 *.flac *.ogg *.m4a)",
        )
        if fp:
            self._import_external_audio(fp)

    def _import_external_audio(self, fp: str):
        if not os.path.isfile(fp):
            return
        peaks, dur = extract_waveform_and_duration(fp)
        rec = {
            "id": f"imp_{int(time.time() * 1000)}",
            "title": Path(fp).stem,
            "path": os.path.abspath(fp),
            "engine": "IMPORT",
            "model_name": i18n.pick("İçe Aktarıldı", "Imported"),
            "prompt": "",
            "lyrics": "",
            "duration_sec": dur,
            "peaks": peaks,
            "seed": -1,
            "bpm": 0,
            "musical_key": "Auto",
            "favorite": False,
            "created": int(time.time()),
        }
        self.library.add_track(rec)
        self._render_track_list()
        self._play_track_by_id(rec["id"])
        self.status_lbl.setText(i18n.pick(f"✓ Ses dosyası kütüphaneye eklendi: {Path(fp).name}", f"✓ Audio imported: {Path(fp).name}"))

    @pyqtSlot(dict)
    def _open_mastering_dialog(self, track: dict):
        if not track or not os.path.isfile(track.get("path", "")):
            return
        ab_sec = None
        if self._ab_bounds and track.get("id") == self._current_track_id:
            ab_sec = (self._ab_bounds[0] / 1000.0, self._ab_bounds[1] / 1000.0)
        dlg = MusicMasteringDialog(track, ab_bounds_sec=ab_sec, parent=self)
        dlg.track_created.connect(self._on_track_generated)
        dlg.exec()


    # ---- Canlı 4-Kanal Stem Mikseri & Bounce ----
    def _on_volume_changed(self, v: int):
        vol = v / 100.0
        if self.audio_output:
            self.audio_output.setVolume(vol)
        if hasattr(self, "stem_mixer"):
            self.stem_mixer.set_master_volume(vol)

    def _stop_stem_mixer_if_active(self):
        if getattr(self, "_using_stem_mixer", False) and hasattr(self, "stem_mixer"):
            self.stem_mixer.stop()
            self._using_stem_mixer = False

    @pyqtSlot(str, dict, dict)
    def _on_card_stem_mix_changed(self, tid: str, stems_info: dict, mix_state: dict):
        if not self.stem_mixer.is_available():
            return
        t = self._find_track(tid)
        if not t:
            return
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(tid):
            self.stem_mixer.update_mix_state(mix_state)
            return

        # Normal QMediaPlayer çalıyorsa mevcut konumdan sıfır kesintiyle LiveStemMixer'a geç!
        resume_ms = 0
        was_playing = False
        if self.player and tid == self._current_track_id:
            resume_ms = max(0, int(self.player.position()))
            was_playing = (self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
            self.player.pause()
        elif self.player:
            self.player.stop()

        if self.stem_mixer.load_stems(tid, stems_info, mix_state):
            self._using_stem_mixer = True
            self._current_track_id = tid
            self.stem_mixer.set_master_volume(self.vol_slider.value() / 100.0)
            self.stem_mixer.set_muted(self._is_muted)
            self.stem_mixer.set_ab_bounds_ms(self._ab_bounds)
            self.deck_title_lbl.setText(f"🎚 {t.get('title', 'Parça')} [Canlı Mikser]")
            self.stem_mixer.play(start_ms=resume_ms)
            if not was_playing and resume_ms > 0:
                pass
            self._sync_all_card_states()

    @pyqtSlot(int, int)
    def _on_stem_mixer_position(self, pos_ms: int, dur_ms: int):
        self.deck_time_lbl.setText(f"{fmt_mmss(pos_ms / 1000)} / {fmt_mmss(dur_ms / 1000)}")
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.set_playback_progress(pos_ms, dur_ms)

    def _on_stem_mixer_ended(self):
        if self._loop_single and self._using_stem_mixer:
            self.stem_mixer.play(start_ms=0)
        else:
            self._sync_all_card_states()

    @pyqtSlot(str, dict, dict)
    def _on_card_stem_bounce(self, tid: str, stems_info: dict, mix_state: dict):
        t = self._find_track(tid)
        if not t:
            return
        tmp_mixer = self.stem_mixer if self.stem_mixer.is_loaded_for(tid) else LiveStemMixer(self)
        if not tmp_mixer.is_loaded_for(tid):
            if not tmp_mixer.load_stems(tid, stems_info, mix_state):
                return
        else:
            tmp_mixer.update_mix_state(mix_state)
        stem_name = Path(t["path"]).stem
        dst = str(get_music_output_dir() / f"{stem_name}_mix_{int(time.time())}.wav")
        if tmp_mixer.bounce_current_mix_wav(dst):
            peaks, dur = extract_waveform_and_duration(dst)
            rec = dict(t)
            rec["id"] = f"mix_{int(time.time() * 1000)}"
            rec["title"] = f"{t.get('title', 'Parça')} (Özel Miks)"
            rec["path"] = os.path.abspath(dst)
            rec["peaks"] = peaks
            rec["duration_sec"] = dur
            rec["created"] = int(time.time())
            self._on_track_generated(rec)
            self.status_lbl.setText(i18n.pick("✓ Özel kanal miksi yeni parça olarak kütüphaneye eklendi!", "✓ Custom stem mix bounced to library!"))
