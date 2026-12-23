"""
Linux AI Studio — Sohbet İçi Zengin Kütüphane Kartları
  - InlineLibraryVideoCard: Gömülü video oynatıcı + canlı .srt/.vtt altyazı bindirmesi + otomatik altyazı çevirici + MPV/VLC köprüsü
  - InlineLibraryFontCard: QFontDatabase ile canlı etkileşimli tipografi önizleme kartı
  - InlineLibraryMusicCard: Kalıcı Mini Müzik Çalar ve AI DJ çalma listesi kartı
"""
import os
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import QEvent, QSize, Qt, QThread, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QFontDatabase, QKeyEvent, QPixmap
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from core.i18n import i18n
from core.library.subtitles import lookup_cue_at, parse_srt_cues, prepare_subtitle_for_video
from ui.widgets.music.icons import load_svg_icon

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_VIDEO = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    QVideoWidget = None
    HAS_VIDEO = False


def _fmt_hms(ms: int) -> str:
    s = max(0, int(ms // 1000))
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}"


_ACTIVE_SUB_WORKERS = set()


_PLAYBACK_RATES = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]


class _InlineSubWorker(QThread):
    ready = pyqtSignal(dict)

    def __init__(
        self,
        video_path: str,
        target_lang: str,
        force_retranslate: bool = False,
        preferred_backend: str = "auto",
        parent=None,
    ):
        super().__init__(parent)
        self.video_path = video_path
        self.target_lang = target_lang
        self.force_retranslate = bool(force_retranslate)
        self.preferred_backend = str(preferred_backend or "auto")

    def run(self):
        self.ready.emit(
            prepare_subtitle_for_video(
                self.video_path,
                target_lang=self.target_lang,
                force_retranslate=self.force_retranslate,
                preferred_backend=self.preferred_backend,
            )
        )


class _FullscreenVideoDialog(QDialog):
    """Sohbet içi video oynatıcı için canlı altyazı + tam kontrol çubuklu sinema tam ekran penceresi."""
    exited = pyqtSignal()

    def __init__(self, card: "InlineLibraryVideoCard", parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self._card = card
        self._seeking = False
        self._closed = False
        self.setWindowTitle(os.path.basename(card.video_path))
        self.setStyleSheet(
            "QDialog { background: #05070c; color: #f1f5f9; }"
            "QPushButton { background: rgba(30, 41, 59, 0.85); color: #f8fafc; border: 1px solid rgba(148, 163, 184, 0.25); "
            "border-radius: 6px; padding: 4px 8px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(59, 130, 246, 0.45); border-color: #60a5fa; }"
            "QPushButton:checked { background: rgba(37, 99, 235, 0.85); }"
            "QComboBox { background: rgba(30, 41, 59, 0.9); color: #f8fafc; border: 1px solid rgba(148, 163, 184, 0.25); "
            "border-radius: 6px; padding: 3px 8px; }"
            "QLabel { color: #e2e8f0; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(6)

        # Üst sinema çubuğu
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title_lbl = QLabel(f"🎬 {os.path.basename(card.video_path)}")
        self.title_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #f8fafc;")
        top.addWidget(self.title_lbl, 1)

        hint_lbl = QLabel(i18n.pick("Space: Oynat • ←/→: ±10sn • ↑/↓: Ses • M: Sessiz • C: CC • F / Esc: Çık",
                                    "Space: Play • ←/→: ±10s • ↑/↓: Vol • M: Mute • C: CC • F / Esc: Exit"))
        hint_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        top.addWidget(hint_lbl)

        self.exit_btn = QPushButton(i18n.tr("chat.video_exit_fs", "Tam Ekrandan Çık"))
        self.exit_btn.setIcon(load_svg_icon("ui_fullscreen_exit.svg", "#f8fafc", 14))
        self.exit_btn.clicked.connect(self.close)
        top.addWidget(self.exit_btn)
        root.addLayout(top)

        # Video alanı
        if HAS_VIDEO:
            self.fs_video_widget = QVideoWidget(self)
            self.fs_video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.fs_video_widget.installEventFilter(self)
            root.addWidget(self.fs_video_widget, 1)
        else:
            self.fs_video_widget = QLabel(i18n.pick("Video çıkışı kullanılamıyor", "Video output unavailable"))
            self.fs_video_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            root.addWidget(self.fs_video_widget, 1)

        # Canlı Sinema Altyazı Bandı
        self.fs_cc_lbl = QLabel("")
        self.fs_cc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fs_cc_lbl.setWordWrap(True)
        self.fs_cc_lbl.setMinimumHeight(46)
        self.apply_cc_font_size(card._cc_font_size + 6)
        self.fs_cc_lbl.setVisible(card._cc_enabled and bool(card._cues))
        root.addWidget(self.fs_cc_lbl)

        # Alt kontrol çubuğu
        ctrl_frame = QFrame()
        ctrl_frame.setStyleSheet("QFrame { background: rgba(15, 23, 42, 0.88); border-radius: 10px; }")
        c_lay = QVBoxLayout(ctrl_frame)
        c_lay.setContentsMargins(10, 6, 10, 6)
        c_lay.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.btn_back = QPushButton("-10s")
        self.btn_back.setIcon(load_svg_icon("ui_rewind.svg", "#f8fafc", 13))
        self.btn_back.clicked.connect(lambda: card.skip_seconds(-10))
        row1.addWidget(self.btn_back)

        self.btn_play = QPushButton()
        self.btn_play.setFixedWidth(42)
        self.btn_play.setIcon(load_svg_icon("music_play.svg", "#f8fafc", 14))
        self.btn_play.clicked.connect(card._toggle_play)
        row1.addWidget(self.btn_play)

        self.btn_fwd = QPushButton("+10s")
        self.btn_fwd.setIcon(load_svg_icon("ui_forward.svg", "#f8fafc", 13))
        self.btn_fwd.clicked.connect(lambda: card.skip_seconds(10))
        row1.addWidget(self.btn_fwd)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_fs_seek)
        row1.addWidget(self.seek_slider, 1)

        self.time_lbl = QLabel(card.time_lbl.text())
        self.time_lbl.setStyleSheet("font-family: monospace; font-size: 12px;")
        row1.addWidget(self.time_lbl)
        c_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.btn_mute = QPushButton()
        self.btn_mute.setFixedWidth(36)
        self.btn_mute.setIcon(load_svg_icon("music_mute.svg" if card._muted else "music_volume.svg", "#f8fafc", 14))
        self.btn_mute.clicked.connect(card.toggle_mute)
        row2.addWidget(self.btn_mute)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setFixedWidth(100)
        self.vol_slider.setValue(card.vol_slider.value())
        self.vol_slider.valueChanged.connect(card.set_volume_percent)
        row2.addWidget(self.vol_slider)

        self.speed_combo = QComboBox()
        for r in _PLAYBACK_RATES:
            self.speed_combo.addItem(f"{r:g}×", r)
        self.speed_combo.setCurrentIndex(card.speed_combo.currentIndex())
        self.speed_combo.currentIndexChanged.connect(
            lambda idx: card.set_playback_rate(self.speed_combo.itemData(idx) or 1.0)
        )
        row2.addWidget(self.speed_combo)

        self.btn_cc = QPushButton(card.cc_toggle_btn.text())
        self.btn_cc.setCheckable(True)
        self.btn_cc.setChecked(card._cc_enabled)
        self.btn_cc.toggled.connect(lambda chk: card.cc_toggle_btn.setChecked(chk))
        row2.addWidget(self.btn_cc)

        btn_sync_m = QPushButton("CC −0.5s")
        btn_sync_m.clicked.connect(lambda: card.adjust_subtitle_offset(-500))
        row2.addWidget(btn_sync_m)

        self.sync_lbl = QLabel(card.sync_lbl.text())
        self.sync_lbl.setStyleSheet("font-size: 11px; color: #cbd5e1;")
        row2.addWidget(self.sync_lbl)

        btn_sync_p = QPushButton("CC +0.5s")
        btn_sync_p.clicked.connect(lambda: card.adjust_subtitle_offset(500))
        row2.addWidget(btn_sync_p)

        btn_font_m = QPushButton("A−")
        btn_font_m.setFixedWidth(32)
        btn_font_m.clicked.connect(lambda: card.adjust_cc_font_size(-2))
        row2.addWidget(btn_font_m)

        btn_font_p = QPushButton("A+")
        btn_font_p.setFixedWidth(32)
        btn_font_p.clicked.connect(lambda: card.adjust_cc_font_size(2))
        row2.addWidget(btn_font_p)

        row2.addStretch()
        c_lay.addLayout(row2)
        root.addWidget(ctrl_frame)

    def apply_cc_font_size(self, px: int):
        sz = max(14, min(36, int(px)))
        self.fs_cc_lbl.setStyleSheet(
            f"background: rgba(5, 8, 16, 0.88); color: #fef08a; font-size: {sz}px; "
            f"font-weight: 700; padding: 8px 14px; border-radius: 8px;"
        )

    def _on_fs_seek(self):
        self._seeking = False
        if self._card._player and self._card._duration_ms > 0:
            pos = int((self.seek_slider.value() / 1000.0) * self._card._duration_ms)
            self._card._player.setPosition(pos)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "fs_video_widget", None) and event.type() == QEvent.Type.MouseButtonDblClick:
            self.close()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_F):
            self.close()
            return
        if key == Qt.Key.Key_Space:
            self._card._toggle_play()
            return
        if key == Qt.Key.Key_Left:
            self._card.skip_seconds(-10)
            return
        if key == Qt.Key.Key_Right:
            self._card.skip_seconds(10)
            return
        if key == Qt.Key.Key_Up:
            self._card.set_volume_percent(min(100, self._card._volume_pct + 10))
            return
        if key == Qt.Key.Key_Down:
            self._card.set_volume_percent(max(0, self._card._volume_pct - 10))
            return
        if key == Qt.Key.Key_M:
            self._card.toggle_mute()
            return
        if key == Qt.Key.Key_C:
            self._card.cc_toggle_btn.setChecked(not self._card.cc_toggle_btn.isChecked())
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.exited.emit()
        super().closeEvent(event)


class InlineLibraryVideoCard(QFrame):
    """Sohbet içinde Film / Dizi oynatan, tam ekran destekli, canlı .srt altyazılı ve gelişmiş kontrollü oynatıcı."""
    watch_progress_updated = pyqtSignal(str, str, float, float)  # (path, category, pos_sec, dur_sec)

    def __init__(
        self,
        video_path: str,
        category: str = "movies",
        subtitle_path: str = "",
        target_lang: str = "tr",
        auto_prepare_subtitle: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.video_path = video_path
        self.category = category
        self.subtitle_path = subtitle_path
        self.target_lang = (target_lang or i18n.current_lang or "tr").lower()
        self._cues = []
        self._cc_enabled = True
        self._cc_font_size = 14
        self._sub_offset_ms = 0
        self._volume_pct = 85
        self._muted = False
        self._playback_rate = 1.0
        self._duration_ms = 0
        self._seeking = False
        self._player = None
        self._audio_out = None
        self._sub_worker = None
        self._fs_dialog = None
        self._last_saved_sec = -10.0

        self._init_ui()
        if self.subtitle_path and os.path.isfile(self.subtitle_path):
            self._load_subtitle(self.subtitle_path)
        elif auto_prepare_subtitle and os.path.isfile(self.video_path):
            self._start_auto_subtitle()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        icon = "📺" if self.category == "series" else "🎬"
        self.title_lbl = QLabel(f"{icon} {os.path.basename(self.video_path)}")
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setMinimumWidth(0)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        hdr.addWidget(self.title_lbl, 1)

        self.sub_badge = QLabel("CC: —")
        self.sub_badge.setProperty("class", "badge")
        hdr.addWidget(self.sub_badge)

        self.fullscreen_btn = QPushButton(i18n.tr("chat.video_fullscreen", "Tam Ekran"))
        self.fullscreen_btn.setProperty("class", "mini-btn")
        self.fullscreen_btn.setIcon(load_svg_icon("ui_fullscreen.svg", "#cbd5e1", 13))
        self.fullscreen_btn.setToolTip(i18n.tr("chat.video_fullscreen_tip", "Tam ekran sinema modu (F veya çift tık)"))
        self.fullscreen_btn.clicked.connect(self.toggle_fullscreen)
        hdr.addWidget(self.fullscreen_btn)
        lay.addLayout(hdr)

        self.video_widget = None
        if HAS_VIDEO and os.path.isfile(self.video_path):
            self.video_widget = QVideoWidget(self)
            self.video_widget.setMinimumHeight(240)
            self.video_widget.setMaximumHeight(380)
            self.video_widget.installEventFilter(self)
            lay.addWidget(self.video_widget)

            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(self._volume_pct / 100.0)
            self._player.setAudioOutput(self._audio_out)
            self._player.setVideoOutput(self.video_widget)
            self._player.setSource(QUrl.fromLocalFile(self.video_path))
            self._player.positionChanged.connect(self._on_pos)
            self._player.durationChanged.connect(self._on_dur)
            self._player.playbackStateChanged.connect(self._on_state)

        # Canlı Altyazı Gösterim Bandı (video altında yüksek okunurluklu sinema stili)
        self.cc_lbl = QLabel("")
        self.cc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cc_lbl.setWordWrap(True)
        self.cc_lbl.setMinimumHeight(40)
        self._apply_cc_style()
        self.cc_lbl.setVisible(False)
        lay.addWidget(self.cc_lbl)

        # Oynatma Kontrolleri Satır 1: -10s / Oynat / +10s / Seek / Zaman
        ctrl = QHBoxLayout()
        ctrl.setSpacing(5)
        self.skip_back_btn = QPushButton()
        self.skip_back_btn.setProperty("class", "mini-btn")
        self.skip_back_btn.setFixedSize(30, 28)
        self.skip_back_btn.setIcon(load_svg_icon("ui_rewind.svg", "#cbd5e1", 13))
        self.skip_back_btn.setToolTip(i18n.tr("chat.video_rewind_tip", "10 saniye geri sar (←)"))
        self.skip_back_btn.clicked.connect(lambda: self.skip_seconds(-10))
        ctrl.addWidget(self.skip_back_btn)

        self.play_btn = QPushButton()
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(34, 28)
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 14))
        self.play_btn.setToolTip(i18n.tr("chat.video_play_tip", "Oynat / Duraklat (Space)"))
        self.play_btn.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.play_btn)

        self.skip_fwd_btn = QPushButton()
        self.skip_fwd_btn.setProperty("class", "mini-btn")
        self.skip_fwd_btn.setFixedSize(30, 28)
        self.skip_fwd_btn.setIcon(load_svg_icon("ui_forward.svg", "#cbd5e1", 13))
        self.skip_fwd_btn.setToolTip(i18n.tr("chat.video_forward_tip", "10 saniye ileri sar (→)"))
        self.skip_fwd_btn.clicked.connect(lambda: self.skip_seconds(10))
        ctrl.addWidget(self.skip_fwd_btn)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_seek)
        ctrl.addWidget(self.seek_slider, 1)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setProperty("role", "model-meta")
        ctrl.addWidget(self.time_lbl)
        lay.addLayout(ctrl)

        # Kontroller Satır 2: Ses + Hız + CC + Senkron + Yazı Boyutu
        ctrl2 = QHBoxLayout()
        ctrl2.setSpacing(5)
        self.mute_btn = QPushButton()
        self.mute_btn.setProperty("class", "mini-btn")
        self.mute_btn.setFixedSize(30, 26)
        self.mute_btn.setIcon(load_svg_icon("music_volume.svg", "#cbd5e1", 14))
        self.mute_btn.setToolTip(i18n.tr("chat.video_mute_tip", "Sesi Kapat / Aç (M)"))
        self.mute_btn.clicked.connect(self.toggle_mute)
        ctrl2.addWidget(self.mute_btn)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(self._volume_pct)
        self.vol_slider.setFixedWidth(78)
        self.vol_slider.setToolTip(i18n.pick("Ses düzeyi", "Volume"))
        self.vol_slider.valueChanged.connect(self.set_volume_percent)
        ctrl2.addWidget(self.vol_slider)

        self.speed_combo = QComboBox()
        for rate in _PLAYBACK_RATES:
            self.speed_combo.addItem(f"{rate:g}×", rate)
        self.speed_combo.setCurrentIndex(_PLAYBACK_RATES.index(1.0))
        self.speed_combo.setFixedWidth(64)
        self.speed_combo.setToolTip(i18n.pick("Oynatma hızı", "Playback speed"))
        self.speed_combo.currentIndexChanged.connect(
            lambda idx: self.set_playback_rate(self.speed_combo.itemData(idx) or 1.0)
        )
        ctrl2.addWidget(self.speed_combo)

        self.cc_toggle_btn = QPushButton(i18n.pick("CC: AÇIK", "CC: ON"))
        self.cc_toggle_btn.setProperty("class", "mini-btn")
        self.cc_toggle_btn.setCheckable(True)
        self.cc_toggle_btn.setChecked(True)
        self.cc_toggle_btn.toggled.connect(self._toggle_cc)
        ctrl2.addWidget(self.cc_toggle_btn)

        self.sync_minus_btn = QPushButton("−0.5s")
        self.sync_minus_btn.setProperty("class", "mini-btn")
        self.sync_minus_btn.setToolTip(i18n.pick("Altyazıyı 0.5 sn erken göster", "Shift subtitles 0.5s earlier"))
        self.sync_minus_btn.clicked.connect(lambda: self.adjust_subtitle_offset(-500))
        ctrl2.addWidget(self.sync_minus_btn)

        self.sync_lbl = QLabel("0.0s")
        self.sync_lbl.setProperty("role", "model-meta")
        ctrl2.addWidget(self.sync_lbl)

        self.sync_plus_btn = QPushButton("+0.5s")
        self.sync_plus_btn.setProperty("class", "mini-btn")
        self.sync_plus_btn.setToolTip(i18n.pick("Altyazıyı 0.5 sn geç göster", "Shift subtitles 0.5s later"))
        self.sync_plus_btn.clicked.connect(lambda: self.adjust_subtitle_offset(500))
        ctrl2.addWidget(self.sync_plus_btn)

        self.cc_font_minus_btn = QPushButton("A−")
        self.cc_font_minus_btn.setProperty("class", "mini-btn")
        self.cc_font_minus_btn.setFixedWidth(28)
        self.cc_font_minus_btn.setToolTip(i18n.pick("Altyazı boyutunu küçült", "Decrease subtitle font size"))
        self.cc_font_minus_btn.clicked.connect(lambda: self.adjust_cc_font_size(-2))
        ctrl2.addWidget(self.cc_font_minus_btn)

        self.cc_font_plus_btn = QPushButton("A+")
        self.cc_font_plus_btn.setProperty("class", "mini-btn")
        self.cc_font_plus_btn.setFixedWidth(28)
        self.cc_font_plus_btn.setToolTip(i18n.pick("Altyazı boyutunu büyüt", "Increase subtitle font size"))
        self.cc_font_plus_btn.clicked.connect(lambda: self.adjust_cc_font_size(2))
        ctrl2.addWidget(self.cc_font_plus_btn)

        ctrl2.addStretch()
        lay.addLayout(ctrl2)

        # Alt Aksiyon Satırı: .srt Yükle / Altyazı Hazırla / Yerel LLM ile Çevir / MPV-VLC
        act = QHBoxLayout()
        act.setSpacing(6)

        self.load_sub_btn = QPushButton(i18n.tr("chat.video_load_srt", ".srt Seç"))
        self.load_sub_btn.setProperty("class", "mini-btn")
        self.load_sub_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 13))
        self.load_sub_btn.clicked.connect(self._pick_external_subtitle)
        act.addWidget(self.load_sub_btn)

        self.auto_sub_btn = QPushButton(i18n.tr("chat.video_prep_sub", "Altyazı Hazırla ({lang})", lang=self.target_lang.upper()))
        self.auto_sub_btn.setProperty("class", "mini-btn")
        self.auto_sub_btn.setIcon(load_svg_icon("ui_subtitles.svg", "#38bdf8", 13))
        self.auto_sub_btn.clicked.connect(lambda: self._start_auto_subtitle(force_retranslate=False, preferred_backend="auto"))
        act.addWidget(self.auto_sub_btn)

        self.llm_sub_btn = QPushButton(i18n.tr("chat.video_llm_translate", "Yerel LLM ile Çevir"))
        self.llm_sub_btn.setProperty("class", "mini-btn")
        self.llm_sub_btn.setIcon(load_svg_icon("music_sparkles.svg", "#f59e0b", 13))
        self.llm_sub_btn.setToolTip(
            i18n.tr(
                "chat.video_llm_translate_tip",
                "Altyazıyı internet olmadan aktif yerel LLM ile sıfırdan hedef dile çevirir",
            )
        )
        self.llm_sub_btn.clicked.connect(lambda: self._start_auto_subtitle(force_retranslate=True, preferred_backend="llm"))
        act.addWidget(self.llm_sub_btn)

        self.ext_btn = QPushButton(i18n.tr("chat.video_open_ext", "MPV / VLC'de Aç"))
        self.ext_btn.setProperty("class", "mini-btn")
        self.ext_btn.setIcon(load_svg_icon("video_external.svg", "#cbd5e1", 13))
        self.ext_btn.clicked.connect(self._open_external_with_sub)
        act.addWidget(self.ext_btn)
        act.addStretch()
        lay.addLayout(act)

        self.sub_status_lbl = QLabel("")
        self.sub_status_lbl.setProperty("role", "muted")
        self.sub_status_lbl.setWordWrap(True)
        lay.addWidget(self.sub_status_lbl)

    def _apply_cc_style(self):
        self.cc_lbl.setStyleSheet(
            f"background: rgba(10, 14, 22, 0.92); color: #fef08a; font-size: {self._cc_font_size}px; "
            "font-weight: 600; padding: 6px 10px; border-radius: 6px;"
        )
        if self._fs_dialog is not None:
            self._fs_dialog.apply_cc_font_size(self._cc_font_size + 6)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "video_widget", None) and event.type() == QEvent.Type.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        if key == Qt.Key.Key_Space:
            self._toggle_play()
            return
        if key == Qt.Key.Key_Left:
            self.skip_seconds(-10)
            return
        if key == Qt.Key.Key_Right:
            self.skip_seconds(10)
            return
        if key == Qt.Key.Key_M:
            self.toggle_mute()
            return
        if key == Qt.Key.Key_F:
            self.toggle_fullscreen()
            return
        super().keyPressEvent(event)

    def _pick_external_subtitle(self):
        start_dir = os.path.dirname(self.video_path) if self.video_path else os.path.expanduser("~")
        fp, _ = QFileDialog.getOpenFileName(
            self,
            i18n.pick("Altyazı Dosyası Seç", "Select Subtitle File"),
            start_dir,
            "Subtitles (*.srt *.vtt);;All (*)",
        )
        if fp and os.path.isfile(fp):
            self._load_subtitle(fp)

    def _load_subtitle(self, sub_path: str):
        self.subtitle_path = sub_path
        self._cues = parse_srt_cues(sub_path)
        if self._cues:
            self.sub_badge.setText(f"CC: {self.target_lang.upper()} ({len(self._cues)})")
            self.sub_badge.setProperty("class", "badge-live")
            self.sub_badge.style().unpolish(self.sub_badge)
            self.sub_badge.style().polish(self.sub_badge)
            self.cc_lbl.setVisible(self._cc_enabled)
            if self._fs_dialog is not None:
                self._fs_dialog.fs_cc_lbl.setVisible(self._cc_enabled)
            self.sub_status_lbl.setText(i18n.pick(f"✓ Altyazı yüklendi: {os.path.basename(sub_path)}", f"✓ Subtitles loaded: {os.path.basename(sub_path)}"))

    def _start_auto_subtitle(self, force_retranslate: bool = False, preferred_backend: str = "auto"):
        if self._sub_worker and self._sub_worker.isRunning():
            return
        self.auto_sub_btn.setEnabled(False)
        self.llm_sub_btn.setEnabled(False)
        if preferred_backend == "llm":
            self.sub_status_lbl.setText(
                i18n.pick(
                    f"⏳ Yerel LLM ile {self.target_lang.upper()} altyazı çevriliyor...",
                    f"⏳ Translating {self.target_lang.upper()} subtitles with Local LLM...",
                )
            )
        else:
            self.sub_status_lbl.setText(
                i18n.pick(
                    f"⏳ {self.target_lang.upper()} altyazı aranıyor / otomatik çevriliyor...",
                    f"⏳ Finding / translating {self.target_lang.upper()} subtitles...",
                )
            )
        w = _InlineSubWorker(
            self.video_path,
            self.target_lang,
            force_retranslate=force_retranslate,
            preferred_backend=preferred_backend,
        )
        self._sub_worker = w
        _ACTIVE_SUB_WORKERS.add(w)
        w.ready.connect(self._on_sub_ready, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(lambda wk=w: (_ACTIVE_SUB_WORKERS.discard(wk), wk.deleteLater()))
        self.destroyed.connect(lambda _=None, wk=w: wk.requestInterruption())
        w.start()

    @pyqtSlot(dict)
    def _on_sub_ready(self, res: dict):
        self.auto_sub_btn.setEnabled(True)
        self.llm_sub_btn.setEnabled(True)
        if res.get("ok") and res.get("subtitle_path"):
            self._load_subtitle(res["subtitle_path"])
            self.sub_status_lbl.setText(f"✓ {res.get('message') or i18n.pick('Altyazı hazır', 'Subtitles ready')}")
        else:
            self.sub_status_lbl.setText(f"ℹ {res.get('error') or i18n.pick('Altyazı bulunamadı', 'No subtitles found')}")

    def _toggle_play(self):
        if self._player is None:
            self._open_external_with_sub()
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def skip_seconds(self, delta_sec: int):
        """Videoyu delta_sec saniye ileri veya geri sarar."""
        if self._player is None:
            return
        cur = int(self._player.position())
        nxt = max(0, cur + int(delta_sec) * 1000)
        if self._duration_ms > 0:
            nxt = min(self._duration_ms, nxt)
        self._player.setPosition(nxt)

    def set_volume_percent(self, pct: int):
        pct = max(0, min(100, int(pct)))
        self._volume_pct = pct
        if pct > 0:
            self._muted = False
        if self._audio_out is not None:
            self._audio_out.setMuted(self._muted)
            self._audio_out.setVolume(pct / 100.0)
        is_silent = self._muted or pct == 0
        icon_name = "music_mute.svg" if is_silent else "music_volume.svg"
        color = "#f87171" if is_silent else "#cbd5e1"
        self.mute_btn.setIcon(load_svg_icon(icon_name, color, 14))
        if self.vol_slider.value() != pct:
            self.vol_slider.blockSignals(True)
            self.vol_slider.setValue(pct)
            self.vol_slider.blockSignals(False)
        if self._fs_dialog is not None:
            self._fs_dialog.btn_mute.setIcon(load_svg_icon(icon_name, "#f87171" if is_silent else "#f8fafc", 14))
            if self._fs_dialog.vol_slider.value() != pct:
                self._fs_dialog.vol_slider.blockSignals(True)
                self._fs_dialog.vol_slider.setValue(pct)
                self._fs_dialog.vol_slider.blockSignals(False)

    def toggle_mute(self):
        self._muted = not self._muted
        if self._audio_out is not None:
            self._audio_out.setMuted(self._muted)
        icon_name = "music_mute.svg" if self._muted else "music_volume.svg"
        self.mute_btn.setIcon(load_svg_icon(icon_name, "#f87171" if self._muted else "#cbd5e1", 14))
        if self._fs_dialog is not None:
            self._fs_dialog.btn_mute.setIcon(load_svg_icon(icon_name, "#f87171" if self._muted else "#f8fafc", 14))

    def set_playback_rate(self, rate: float):
        rate = max(0.25, min(3.0, float(rate)))
        self._playback_rate = rate
        if self._player is not None:
            try:
                self._player.setPlaybackRate(rate)
            except Exception:
                pass
        if rate in _PLAYBACK_RATES:
            idx = _PLAYBACK_RATES.index(rate)
            if self.speed_combo.currentIndex() != idx:
                self.speed_combo.blockSignals(True)
                self.speed_combo.setCurrentIndex(idx)
                self.speed_combo.blockSignals(False)
            if self._fs_dialog is not None and self._fs_dialog.speed_combo.currentIndex() != idx:
                self._fs_dialog.speed_combo.blockSignals(True)
                self._fs_dialog.speed_combo.setCurrentIndex(idx)
                self._fs_dialog.speed_combo.blockSignals(False)

    def adjust_subtitle_offset(self, delta_ms: int):
        self._sub_offset_ms = max(-30000, min(30000, self._sub_offset_ms + int(delta_ms)))
        txt = f"{self._sub_offset_ms / 1000.0:+.1f}s" if self._sub_offset_ms != 0 else "0.0s"
        self.sync_lbl.setText(txt)
        if self._fs_dialog is not None:
            self._fs_dialog.sync_lbl.setText(txt)
        if self._player is not None and self._cc_enabled and self._cues:
            cue_txt = lookup_cue_at(self._cues, max(0, int(self._player.position()) + self._sub_offset_ms))
            self.cc_lbl.setText(cue_txt)
            if self._fs_dialog is not None:
                self._fs_dialog.fs_cc_lbl.setText(cue_txt)

    def adjust_cc_font_size(self, delta_px: int):
        self._cc_font_size = max(10, min(28, self._cc_font_size + int(delta_px)))
        self._apply_cc_style()

    def toggle_fullscreen(self):
        if self._fs_dialog is not None:
            self._exit_fullscreen()
        else:
            self._enter_fullscreen()

    def _enter_fullscreen(self):
        if self._fs_dialog is not None:
            return
        dlg = _FullscreenVideoDialog(self, parent=self.window())
        dlg.exited.connect(self._exit_fullscreen)
        self._fs_dialog = dlg
        if self._player is not None and HAS_VIDEO:
            self._player.setVideoOutput(dlg.fs_video_widget)
            is_playing = self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            dlg.btn_play.setIcon(load_svg_icon("music_pause.svg" if is_playing else "music_play.svg", "#f8fafc", 14))
            if self._duration_ms > 0:
                dlg.seek_slider.setValue(int((self._player.position() / float(self._duration_ms)) * 1000))
        dlg.fs_cc_lbl.setText(self.cc_lbl.text())
        dlg.fs_cc_lbl.setVisible(self._cc_enabled and bool(self._cues))
        dlg.showFullScreen()

    def _exit_fullscreen(self):
        dlg = self._fs_dialog
        self._fs_dialog = None
        if self._player is not None and self.video_widget is not None:
            try:
                self._player.setVideoOutput(self.video_widget)
            except Exception:
                pass
        if dlg is not None:
            try:
                if dlg.isVisible():
                    dlg.close()
                dlg.deleteLater()
            except Exception:
                pass

    def _toggle_cc(self, checked: bool):
        self._cc_enabled = bool(checked)
        lbl = i18n.pick("CC: AÇIK", "CC: ON") if checked else i18n.pick("CC: KAPALI", "CC: OFF")
        self.cc_toggle_btn.setText(lbl)
        self.cc_lbl.setVisible(checked and bool(self._cues))
        if self._fs_dialog is not None:
            self._fs_dialog.btn_cc.blockSignals(True)
            self._fs_dialog.btn_cc.setChecked(checked)
            self._fs_dialog.btn_cc.setText(lbl)
            self._fs_dialog.btn_cc.blockSignals(False)
            self._fs_dialog.fs_cc_lbl.setVisible(checked and bool(self._cues))

    def _on_seek(self):
        self._seeking = False
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((self.seek_slider.value() / 1000.0) * self._duration_ms))

    def _on_dur(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))

    def _on_pos(self, pos_ms: int):
        slider_val = int((pos_ms / float(self._duration_ms)) * 1000) if self._duration_ms > 0 else 0
        if not self._seeking and self._duration_ms > 0:
            self.seek_slider.setValue(slider_val)
        t_str = f"{_fmt_hms(pos_ms)} / {_fmt_hms(self._duration_ms)}"
        self.time_lbl.setText(t_str)
        if self._fs_dialog is not None:
            if not self._fs_dialog._seeking and self._duration_ms > 0:
                self._fs_dialog.seek_slider.setValue(slider_val)
            self._fs_dialog.time_lbl.setText(t_str)
        if self._cc_enabled and self._cues:
            cue_txt = lookup_cue_at(self._cues, max(0, pos_ms + self._sub_offset_ms))
            if self.cc_lbl.text() != cue_txt:
                self.cc_lbl.setText(cue_txt)
            if self._fs_dialog is not None and self._fs_dialog.fs_cc_lbl.text() != cue_txt:
                self._fs_dialog.fs_cc_lbl.setText(cue_txt)
        pos_sec = pos_ms / 1000.0
        if abs(pos_sec - self._last_saved_sec) >= 15.0 and pos_sec > 2.0:
            self._last_saved_sec = pos_sec
            self.watch_progress_updated.emit(self.video_path, self.category, pos_sec, self._duration_ms / 1000.0)

    def _on_state(self, state):
        icon_name = "music_pause.svg" if state == QMediaPlayer.PlaybackState.PlayingState else "music_play.svg"
        self.play_btn.setIcon(load_svg_icon(icon_name, "#ffffff", 14))
        if self._fs_dialog is not None:
            self._fs_dialog.btn_play.setIcon(load_svg_icon(icon_name, "#f8fafc", 14))

    def _open_external_with_sub(self):
        if not os.path.isfile(self.video_path):
            return
        if shutil.which("mpv"):
            cmd = ["mpv", self.video_path]
            if self.subtitle_path and os.path.isfile(self.subtitle_path):
                cmd.append(f"--sub-file={self.subtitle_path}")
            subprocess.Popen(cmd, start_new_session=True)
        elif shutil.which("vlc"):
            cmd = ["vlc", self.video_path]
            if self.subtitle_path and os.path.isfile(self.subtitle_path):
                cmd.extend(["--sub-file", self.subtitle_path])
            subprocess.Popen(cmd, start_new_session=True)
        else:
            subprocess.Popen(["xdg-open", self.video_path], start_new_session=True)

    def stop_media(self):
        self._exit_fullscreen()
        if self._player is not None:
            try:
                self._player.stop()
            except Exception:
                pass
        w = self._sub_worker
        self._sub_worker = None
        if w is not None:
            try:
                w.ready.disconnect(self._on_sub_ready)
            except Exception:
                pass
            if w.isRunning():
                w.requestInterruption()

    def stop_all_media(self):
        self.stop_media()

    def closeEvent(self, event):
        self.stop_media()
        super().closeEvent(event)

    def seek_to_seconds(self, seconds: int):
        """Oynatıcıyı verilen saniyeye atlatır (tıklanabilir zaman damgası özetleri için)."""
        if self._player is not None:
            try:
                self._player.setPosition(max(0, int(seconds)) * 1000)
                if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._player.play()
            except Exception:
                pass


class InlineLibraryFontCard(QFrame):
    """Sohbet içinde yerel TTF/OTF font dosyasını canlı tipografi örneğiyle gösteren kart."""

    def __init__(self, font_path: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setMinimumWidth(0)
        self.font_path = font_path
        self._family = ""
        if os.path.isfile(font_path):
            fid = QFontDatabase.addApplicationFont(font_path)
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if fams:
                self._family = fams[0]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        tl = QLabel(f"🔤 {self._family or Path(font_path).stem}  ({os.path.basename(font_path)})")
        tl.setProperty("role", "section-title")
        tl.setWordWrap(True)
        hdr.addWidget(tl, 1)
        b_dir = QPushButton(i18n.tr("chat.studio_btn_folder", "Klasör"))
        b_dir.setProperty("class", "mini-btn")
        b_dir.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 13))
        b_dir.clicked.connect(lambda: subprocess.Popen(["xdg-open", os.path.dirname(font_path)], start_new_session=True))
        hdr.addWidget(b_dir)
        lay.addLayout(hdr)

        self.preview_input = QLineEdit(i18n.pick(
            "Pijamalı hasta yağız şoföre çabucak güvendi • Linux AI Studio 2026",
            "The quick brown fox jumps over the lazy dog • Linux AI Studio 2026",
        ))
        self.preview_input.textChanged.connect(self._update_preview)
        lay.addWidget(self.preview_input)

        self.big_lbl = QLabel(self.preview_input.text())
        self.big_lbl.setWordWrap(True)
        if self._family:
            self.big_lbl.setFont(QFont(self._family, 20))
        lay.addWidget(self.big_lbl)

        self.med_lbl = QLabel("ABCDEFGHIJKLMNOPQRSTUVWXYZ • abcdefghijklmnopqrstuvwxyz • 0123456789")
        self.med_lbl.setWordWrap(True)
        if self._family:
            self.med_lbl.setFont(QFont(self._family, 13))
        lay.addWidget(self.med_lbl)

    def _update_preview(self, txt: str):
        self.big_lbl.setText(txt or "Aa Bb Cc 123")


class InlineLibraryMusicCard(QFrame):
    """Sohbet içinde kütüphane şarkısını veya AI DJ çalma listesini etkileşimli parça listesiyle sunan kart."""
    play_requested = pyqtSignal(list, int)

    _COLLAPSED_LIMIT = 6

    def __init__(self, tracks: list, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.tracks = list(tracks or [])
        self._active_idx = 0 if self.tracks else -1
        self._expanded = False
        self._row_buttons: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        first = self.tracks[0] if self.tracks else {}
        t_name = first.get("title") or os.path.basename(first.get("path", ""))
        artist = first.get("artist") or first.get("author") or ""
        album = first.get("album") or ""
        folder_name = os.path.basename(os.path.dirname(first.get("path", ""))) if first.get("path") else ""

        # ---- Üst Başlık Satırı ----
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        ico_lbl = QLabel()
        ico_lbl.setObjectName("MiniPlayerArtBadge")
        ico_lbl.setFixedSize(36, 36)
        ico_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ico_lbl.setPixmap(load_svg_icon("ui_music_note.svg", "#a78bfa", 18).pixmap(QSize(18, 18)))
        hdr.addWidget(ico_lbl)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)

        top_title = album if (len(self.tracks) > 1 and album) else t_name
        count_badge = (
            i18n.pick(f"{len(self.tracks)} parça", f"{len(self.tracks)} tracks")
            if len(self.tracks) > 1
            else ""
        )
        title_line = QHBoxLayout()
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(6)
        self.title_lbl = QLabel(top_title)
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        title_line.addWidget(self.title_lbl)
        if count_badge:
            cnt_lbl = QLabel(count_badge)
            cnt_lbl.setProperty("class", "badge")
            title_line.addWidget(cnt_lbl)
        title_line.addStretch()
        title_col.addLayout(title_line)

        sub_parts = [p for p in (artist, album if top_title != album else "", folder_name if not artist and not album else "") if p]
        if not sub_parts and len(self.tracks) > 1:
            sub_parts = [t_name]
        if sub_parts:
            self.sub_lbl = QLabel(" • ".join(sub_parts))
            self.sub_lbl.setProperty("role", "muted")
            self.sub_lbl.setWordWrap(True)
            title_col.addWidget(self.sub_lbl)
        hdr.addLayout(title_col, 1)

        if len(self.tracks) > 1:
            self.shuffle_btn = QPushButton(i18n.pick("Karıştır", "Shuffle"))
            self.shuffle_btn.setProperty("class", "mini-btn")
            self.shuffle_btn.setIcon(load_svg_icon("music_dice.svg", "#cbd5e1", 13))
            self.shuffle_btn.clicked.connect(self._play_shuffled)
            hdr.addWidget(self.shuffle_btn)

        if first.get("path"):
            self.folder_btn = QPushButton()
            self.folder_btn.setProperty("class", "mini-btn")
            self.folder_btn.setFixedSize(30, 28)
            self.folder_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 14))
            self.folder_btn.setToolTip(i18n.pick("Klasörü Aç", "Open Folder"))
            self.folder_btn.clicked.connect(self._open_folder)
            hdr.addWidget(self.folder_btn)

        self.play_btn = QPushButton(i18n.tr("chat.music_play_mini", "Çal (Mini Çalar)"))
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
        self.play_btn.clicked.connect(lambda: self._play_index(max(0, self._active_idx)))
        hdr.addWidget(self.play_btn)
        lay.addLayout(hdr)

        # ---- Tıklanabilir Parça Listesi ----
        if len(self.tracks) > 1:
            self._rows_container = QWidget()
            self._rows_lay = QVBoxLayout(self._rows_container)
            self._rows_lay.setContentsMargins(0, 2, 0, 0)
            self._rows_lay.setSpacing(3)

            for i, t in enumerate(self.tracks):
                name = t.get("title") or os.path.basename(t.get("path", ""))
                t_art = t.get("artist") or t.get("author") or ""
                row_txt = f"  {i + 1:02d}.   {name}" + (f"  —  {t_art}" if (t_art and t_art != artist) else "")
                btn = QPushButton(row_txt)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setProperty("class", "track-row-btn-active" if i == self._active_idx else "track-row-btn")
                btn.setIcon(
                    load_svg_icon("music_play.svg", "#60a5fa" if i == self._active_idx else "#64748b", 12)
                )
                btn.setIconSize(QSize(12, 12))
                btn.clicked.connect(lambda _chk=False, idx=i: self._play_index(idx))
                if i >= self._COLLAPSED_LIMIT:
                    btn.setVisible(False)
                self._rows_lay.addWidget(btn)
                self._row_buttons.append(btn)

            lay.addWidget(self._rows_container)

            if len(self.tracks) > self._COLLAPSED_LIMIT:
                extra = len(self.tracks) - self._COLLAPSED_LIMIT
                self.expand_btn = QPushButton(
                    i18n.pick(f"Tüm parçaları göster (+{extra})", f"Show all tracks (+{extra})")
                )
                self.expand_btn.setProperty("class", "mini-btn")
                self.expand_btn.setIcon(load_svg_icon("ui_chevron_down.svg", "#94a3b8", 12))
                self.expand_btn.clicked.connect(self._toggle_expand)
                lay.addWidget(self.expand_btn, 0, Qt.AlignmentFlag.AlignLeft)

    def _play_index(self, idx: int):
        if not self.tracks:
            return
        idx = max(0, min(len(self.tracks) - 1, int(idx)))
        self._set_active_index(idx)
        self.play_requested.emit(self.tracks, idx)

    def _play_shuffled(self):
        import random
        if not self.tracks:
            return
        shuffled = list(self.tracks)
        random.shuffle(shuffled)
        self.play_requested.emit(shuffled, 0)

    def _open_folder(self):
        if self.tracks and self.tracks[0].get("path"):
            folder = os.path.dirname(self.tracks[0]["path"])
            if folder and os.path.isdir(folder):
                subprocess.Popen(["xdg-open", folder], start_new_session=True)

    def _toggle_expand(self):
        self._expanded = not self._expanded
        for i, btn in enumerate(self._row_buttons):
            if i >= self._COLLAPSED_LIMIT:
                btn.setVisible(self._expanded)
        extra = len(self.tracks) - self._COLLAPSED_LIMIT
        if self._expanded:
            self.expand_btn.setText(i18n.pick("Listeyi daralt", "Collapse list"))
            self.expand_btn.setIcon(load_svg_icon("ui_chevron_up.svg", "#94a3b8", 12))
        else:
            self.expand_btn.setText(i18n.pick(f"Tüm parçaları göster (+{extra})", f"Show all tracks (+{extra})"))
            self.expand_btn.setIcon(load_svg_icon("ui_chevron_down.svg", "#94a3b8", 12))

    def _set_active_index(self, idx: int):
        self._active_idx = idx
        for i, btn in enumerate(self._row_buttons):
            is_act = (i == idx)
            btn.setProperty("class", "track-row-btn-active" if is_act else "track-row-btn")
            btn.setIcon(load_svg_icon("music_play.svg", "#60a5fa" if is_act else "#64748b", 12))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_active_track_path(self, path: str):
        if not path:
            return
        for i, t in enumerate(self.tracks):
            if t.get("path") == path:
                self._set_active_index(i)
                return
