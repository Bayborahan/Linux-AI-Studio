import os
import time
import random
import threading
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QTextEdit,
    QPushButton, QComboBox, QSpinBox, QProgressBar, QFileDialog,
    QFrame, QSplitter, QSlider, QScrollArea, QLineEdit,
    QMessageBox, QCheckBox, QSizePolicy, QApplication, QMenu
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
from core.music.library import ENGINE_SPEC_META
from ui.widgets.music.analyzer_dialog import MusicAudioAnalyzerDialog
from ui.widgets.music.mastering_dialog import MusicMasteringDialog
from ui.widgets.music.visualizer import LiveSpectrumMonitorWidget
from core.music.audio_utils import extract_waveform_and_duration
from core.music.stem_mixer import LiveStemMixer
from core.music.stem_midi import get_track_stem_dir
from ui.widgets.missing_components_dialog import check_bundle_missing_components, MissingComponentsDialog
from ui.widgets.music.composer_mixin import MusicComposerMixin
from ui.widgets.music.playback_mixin import MusicPlaybackMixin
from ui.widgets.music_widgets import (
    load_svg_icon,
    fmt_mmss,
    MusicTrackCard,
    MusicModelDropdownPanel
)

LYRICS_SECTION_TAGS = ["[Intro]", "[Build-up]", "[Drop]", "[Breakdown]", "[Verse]", "[Chorus]", "[Bridge]", "[Solo]", "[Instrumental]", "[Outro]"]
QUICK_STYLE_TAGS = ["Trance", "Techno", "Classical", "Jazz", "Synthwave", "Ambient", "Cinematic", "Lo-Fi", "Epic"]

STRUCTURE_PRESETS = [
    ("psytrance", "Psytrance / Trance (5 dk Set)", "Psytrance / Trance (5m Set)",
     "[Intro]\n\n[Build-up]\n\n[Drop]\n\n[Instrumental]\n\n[Breakdown]\n\n[Build-up]\n\n[Main Drop]\n\n[Bridge]\n\n[Build-up]\n\n[Main Drop]\n\n[Outro]"),
    ("techno", "Hypnotic Techno (Kulüp Akışı)", "Hypnotic Techno (Club Flow)",
     "[Intro]\n\n[Build-up]\n\n[Drop]\n\n[Instrumental]\n\n[Breakdown]\n\n[Build-up]\n\n[Main Drop]\n\n[Outro]"),
    ("cinematic", "Sinematik / Klasik (3 Bölüm)", "Cinematic / Classical (3-Act)",
     "[Intro]\n\n[Verse]\n\n[Build-up]\n\n[Bridge]\n\n[Solo]\n\n[Main Drop]\n\n[Outro]"),
    ("jazz", "Jazz / Enstrümantal (Sololu)", "Jazz / Instrumental (With Solo)",
     "[Intro]\n\n[Instrumental]\n\n[Solo]\n\n[Bridge]\n\n[Instrumental]\n\n[Outro]"),
    ("song", "Şarkı Yapısı (Vokal / Pop-Rock)", "Song Structure (Vocal / Pop-Rock)",
     "[Intro]\n\n[Verse]\n\n[Pre-Chorus]\n\n[Chorus]\n\n[Verse]\n\n[Pre-Chorus]\n\n[Chorus]\n\n[Bridge]\n\n[Chorus]\n\n[Outro]"),
]


class MusicStudioView(QWidget, MusicComposerMixin, MusicPlaybackMixin):
    hardware_changed = pyqtSignal()
    open_downloads_requested = pyqtSignal()
    generate_album_cover_requested = pyqtSignal(str, dict)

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
        self._repaint_bounds_sec = None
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
        self.stem_mixer.telemetry_updated.connect(self._on_stem_mixer_telemetry)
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

        self.cot_chk = QCheckBox("CoT")
        self.cot_chk.setToolTip("ACE-Step Beste LLM'inin kısa fikrinizi genişletmesine izin ver (resmi HF Think/CaptionRewrite). Detaylı İngilizce promptlarda kapalı bırakmak türe sadakati korur.")
        self.cot_chk.stateChanged.connect(self._save_current_music_cfg)
        p_hdr.addWidget(self.cot_chk)

        self.raw_prompt_chk = QCheckBox("Ham")
        self.raw_prompt_chk.setToolTip("İşaretliyken yazdığınız prompt ve sözlere hiçbir çeviri, etiket veya CoT genişletmesi uygulanmadan doğrudan motora gönderilir.")
        self.raw_prompt_chk.stateChanged.connect(self._on_raw_prompt_toggled)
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

        self.neg_prompt_edit = QLineEdit()
        self.neg_prompt_edit.setPlaceholderText("Negatif İstem (Hariç tutulacaklar — örn: vocals, pop, acoustic guitar...)")
        self.neg_prompt_edit.editingFinished.connect(self._save_current_music_cfg)
        c.addWidget(self.neg_prompt_edit)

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

        self.struct_preset_btn = QPushButton("Şablon ▾")
        self.struct_preset_btn.setProperty("class", "mini-btn")
        self.struct_preset_btn.setToolTip("Seçili tarza uygun hazır bölüm akışını ([Intro], [Build-up], [Drop]...) tek tıkla doldur")
        self._struct_menu = QMenu(self.struct_preset_btn)
        self._struct_actions = []
        for _sid, tr_lbl, en_lbl, body in STRUCTURE_PRESETS:
            act = self._struct_menu.addAction(i18n.pick(tr_lbl, en_lbl))
            act.triggered.connect(lambda _c, b_txt=body: self._apply_structure_preset(b_txt))
            self._struct_actions.append((act, tr_lbl, en_lbl))
        self.struct_preset_btn.setMenu(self._struct_menu)
        l_hdr.addWidget(self.struct_preset_btn)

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
        self.lyrics_text.textChanged.connect(self._update_music_consistency_hint)
        self.prompt_text.textChanged.connect(self._update_music_consistency_hint)
        c.addWidget(self.lyrics_text)

        self.lyrics_fit_bar = QFrame()
        self.lyrics_fit_bar.setProperty("class", "bundle-file-row")
        self.lyrics_fit_bar.setVisible(False)
        lf_l = QHBoxLayout(self.lyrics_fit_bar)
        lf_l.setContentsMargins(7, 4, 6, 4)
        lf_l.setSpacing(6)
        self.lyrics_fit_lbl = QLabel("")
        self.lyrics_fit_lbl.setProperty("role", "model-meta")
        self.lyrics_fit_lbl.setWordWrap(True)
        self.apply_rec_dur_btn = QPushButton("Süreyi Uygula")
        self.apply_rec_dur_btn.setProperty("class", "mini-btn")
        self.apply_rec_dur_btn.setVisible(False)
        self.apply_rec_dur_btn.clicked.connect(self._apply_recommended_duration)
        lf_l.addWidget(self.lyrics_fit_lbl, 1)
        lf_l.addWidget(self.apply_rec_dur_btn)
        c.addWidget(self.lyrics_fit_bar)
        self._last_recommended_dur = 0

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

        self.repaint_info_bar = QFrame()
        self.repaint_info_bar.setProperty("class", "bundle-file-row")
        self.repaint_info_bar.setVisible(False)
        ri_l = QHBoxLayout(self.repaint_info_bar)
        ri_l.setContentsMargins(7, 4, 6, 4)
        ri_l.setSpacing(6)
        self.repaint_info_lbl = QLabel("")
        self.repaint_info_lbl.setProperty("role", "meter-device-name")
        ri_clr = QPushButton()
        ri_clr.setProperty("class", "mini-btn")
        ri_clr.setFixedWidth(24)
        ri_clr.setIcon(load_svg_icon("ui_close.svg", "#f87171", 11))
        ri_clr.setToolTip("Repaint aralığını temizle")
        ri_clr.clicked.connect(self._clear_repaint_bounds)
        ri_l.addWidget(self.repaint_info_lbl, 1)
        ri_l.addWidget(ri_clr)
        c.addWidget(self.repaint_info_bar)

        # 4b. Hızlı Beste Parametreleri (2x2: Hedef Süre, Seed, Tempo BPM, Müzikal Ton)
        quick_box = QFrame()
        quick_box.setProperty("class", "bundle-file-row")
        qg = QGridLayout(quick_box)
        qg.setContentsMargins(8, 7, 8, 7)
        qg.setHorizontalSpacing(8)
        qg.setVerticalSpacing(6)

        self.dur_lbl = QLabel("Hedef Süre:")
        self.dur_lbl.setProperty("role", "model-meta")
        self.dur_combo = QComboBox()
        self.dur_combo.currentIndexChanged.connect(self._save_current_music_cfg)
        self.dur_combo.currentIndexChanged.connect(self._update_music_consistency_hint)

        self.seed_lbl = QLabel("Seed:")
        self.seed_lbl.setProperty("role", "model-meta")
        seed_row = QHBoxLayout()
        seed_row.setContentsMargins(0, 0, 0, 0)
        seed_row.setSpacing(4)
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(-1, 2_000_000_000)
        self.seed_spin.setValue(-1)
        self.seed_spin.setSpecialValueText("Rastgele")
        self.seed_spin.valueChanged.connect(self._save_current_music_cfg)
        self.dice_btn = QPushButton()
        self.dice_btn.setProperty("class", "music-icon-btn")
        self.dice_btn.setFixedSize(28, 28)
        self.dice_btn.setIcon(load_svg_icon("music_dice.svg", "#cbd5e1", 15))
        self.dice_btn.setToolTip("Rastgele Seed Üret")
        self.dice_btn.clicked.connect(lambda: self.seed_spin.setValue(random.randint(1, 999_999_999)))
        seed_row.addWidget(self.seed_spin, 1)
        seed_row.addWidget(self.dice_btn)

        self.bpm_lbl = QLabel("Tempo (BPM):")
        self.bpm_lbl.setProperty("role", "model-meta")
        self.bpm_spin = QSpinBox()
        self.bpm_spin.setRange(0, 220)
        self.bpm_spin.setValue(0)
        self.bpm_spin.setSpecialValueText("Otomatik")
        self.bpm_spin.setSuffix(" BPM")
        self.bpm_spin.valueChanged.connect(self._save_current_music_cfg)
        self.bpm_spin.valueChanged.connect(self._update_music_consistency_hint)

        self.key_lbl = QLabel("Müzikal Ton:")
        self.key_lbl.setProperty("role", "model-meta")
        self.key_combo = QComboBox()
        self.key_combo.addItem("Otomatik", "Auto")
        for k_item in ("C Minor", "A Minor", "D Minor", "E Minor", "G Minor", "F# Minor", "C Major", "G Major", "D Major", "F Major"):
            self.key_combo.addItem(k_item, k_item)
        self.key_combo.currentIndexChanged.connect(self._save_current_music_cfg)

        dur_cell = QVBoxLayout(); dur_cell.setContentsMargins(0, 0, 0, 0); dur_cell.setSpacing(2)
        dur_cell.addWidget(self.dur_lbl); dur_cell.addWidget(self.dur_combo)

        seed_cell = QVBoxLayout(); seed_cell.setContentsMargins(0, 0, 0, 0); seed_cell.setSpacing(2)
        seed_cell.addWidget(self.seed_lbl); seed_cell.addLayout(seed_row)

        bpm_cell = QVBoxLayout(); bpm_cell.setContentsMargins(0, 0, 0, 0); bpm_cell.setSpacing(2)
        bpm_cell.addWidget(self.bpm_lbl); bpm_cell.addWidget(self.bpm_spin)

        key_cell = QVBoxLayout(); key_cell.setContentsMargins(0, 0, 0, 0); key_cell.setSpacing(2)
        key_cell.addWidget(self.key_lbl); key_cell.addWidget(self.key_combo)

        qg.addLayout(dur_cell, 0, 0)
        qg.addLayout(seed_cell, 0, 1)
        qg.addLayout(bpm_cell, 1, 0)
        qg.addLayout(key_cell, 1, 1)
        qg.setColumnStretch(0, 1)
        qg.setColumnStretch(1, 1)
        c.addWidget(quick_box)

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

        self.mixtape_btn = QPushButton(i18n.tr("music.btn_mixtape", "DJ Mixtape"))
        self.mixtape_btn.setProperty("class", "mini-btn")
        self.mixtape_btn.setIcon(load_svg_icon("music_loop.svg", "#22c55e", 14))
        self.mixtape_btn.setToolTip(i18n.tr("music.btn_mixtape_tip", "Birden fazla parçayı DJ crossfade geçişiyle tek set halinde birleştir"))
        self.mixtape_btn.clicked.connect(lambda: self._open_loop_mix_dialog(self._current_track_id, initial_tab=1))
        top_bar.addWidget(self.mixtape_btn)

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

        self.ab_repaint_btn = QPushButton("🎨 A-B Yenile")
        self.ab_repaint_btn.setProperty("class", "mini-btn")
        self.ab_repaint_btn.setVisible(False)
        self.ab_repaint_btn.setToolTip("Seçili A-B aralığını Bölüm Yenile (Repaint) hedefi olarak sol panele aktar")
        self.ab_repaint_btn.clicked.connect(self._use_ab_for_repaint)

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
        dl.addWidget(self.ab_repaint_btn)
        dl.addWidget(self.ab_clear_btn)
        self.spectrum_monitor = LiveSpectrumMonitorWidget(parent=self)
        dl.addWidget(self.spectrum_monitor)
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
        if hasattr(self, "cot_chk"):
            self.cot_chk.setText("CoT")
        if hasattr(self, "neg_prompt_edit"):
            self.neg_prompt_edit.setPlaceholderText(i18n.pick(
                "Negatif İstem (Hariç tutulacaklar — örn: vocals, pop, acoustic guitar...)",
                "Negative Prompt (Exclude — e.g. vocals, pop, acoustic guitar...)"
            ))
        if hasattr(self, "struct_preset_btn"):
            self.struct_preset_btn.setText(i18n.pick("Şablon ▾", "Presets ▾"))
            for act, tr_l, en_l in getattr(self, "_struct_actions", []):
                act.setText(i18n.pick(tr_l, en_l))
        if hasattr(self, "ab_repaint_btn"):
            self.ab_repaint_btn.setText(i18n.pick("🎨 A-B Yenile", "🎨 Repaint A-B"))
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

        if hasattr(self, "dur_lbl"):
            self.dur_lbl.setText(i18n.pick("Hedef Süre:", "Target Duration:"))
            self.seed_lbl.setText("Seed:")
            self.bpm_lbl.setText(i18n.pick("Tempo (BPM):", "Tempo (BPM):"))
            self.key_lbl.setText(i18n.pick("Müzikal Ton:", "Musical Key:"))
            self.seed_spin.setSpecialValueText(i18n.pick("Rastgele", "Random"))
            self.dice_btn.setToolTip(i18n.pick("Rastgele Seed Üret", "Generate Random Seed"))
            self.bpm_spin.setSpecialValueText(i18n.pick("Otomatik", "Auto"))
            if self.key_combo.count() > 0:
                self.key_combo.setItemText(0, i18n.pick("Otomatik", "Auto"))
            self._sync_creative_controls_for_engine()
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
        if hasattr(self, "mixtape_btn"):
            self.mixtape_btn.setText(i18n.tr("music.btn_mixtape", "DJ Mixtape"))
            self.mixtape_btn.setToolTip(i18n.tr("music.btn_mixtape_tip", "Birden fazla parçayı DJ crossfade geçişiyle tek set halinde birleştir"))
        if hasattr(self, "spectrum_monitor"):
            self.spectrum_monitor.setToolTip(i18n.tr("music.spectrum_tip", "Canlı 24-Bant FFT Frekans Spektrumu & Stereo VU Monitör"))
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
        if b_chk and (b_chk.get("missing_components") or b_chk.get("corrupt_files") or b_chk.get("missing_shards")):
            dlg = MissingComponentsDialog(b_chk, "music", self.download_manager, parent=self)
            dlg.open_downloads_requested.connect(self.open_downloads_requested.emit)
            dlg.exec()
            if not dlg.proceed_anyway:
                if dlg.queued_downloads > 0:
                    self.status_lbl.setText(f"⬇ {dlg.queued_downloads} eksik müzik bileşeni indirme kuyruğuna eklendi.")
                return

        cfg["prompt"] = self.prompt_text.toPlainText().strip()
        cfg["negative_prompt"] = self.neg_prompt_edit.text().strip() if (hasattr(self, "neg_prompt_edit") and self.neg_prompt_edit.isEnabled()) else ""
        cfg["use_cot"] = self.cot_chk.isChecked() if (hasattr(self, "cot_chk") and self.cot_chk.isEnabled()) else False
        cfg["raw_prompt"] = self.raw_prompt_chk.isChecked()
        cfg["lyrics"] = self.lyrics_text.toPlainText().strip()
        if not cfg["prompt"] and not cfg["lyrics"] and not self._ref_audio_path:
            self.status_lbl.setText("⚠ Lütfen sol kutuya bir müzik tarzı/prompt veya şarkı sözü girin.")
            self.prompt_text.setFocus()
            return
        cfg.update(self._collect_creative_controls())
        cfg["vocal_mode"] = self.vocal_combo.currentData() or "auto"
        cfg["ref_audio"] = self._ref_audio_path
        cfg["ref_mode"] = self.ref_mode_combo.currentData() or "cover"
        if cfg["ref_mode"] == "repaint":
            bounds = self._repaint_bounds_sec
            if not bounds and self._ab_bounds:
                bounds = (self._ab_bounds[0] / 1000.0, self._ab_bounds[1] / 1000.0)
            if bounds and bounds[1] > bounds[0] >= 0.0:
                cfg["repaint_start"] = round(float(bounds[0]), 2)
                cfg["repaint_end"] = round(float(bounds[1]), 2)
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
