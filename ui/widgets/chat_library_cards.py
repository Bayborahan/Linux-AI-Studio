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

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QFontDatabase, QPixmap
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QSlider, QVBoxLayout, QWidget,
)

from core.i18n import i18n
from core.library.subtitles import lookup_cue_at, parse_srt_cues, prepare_subtitle_for_video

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


class _InlineSubWorker(QThread):
    ready = pyqtSignal(dict)

    def __init__(self, video_path: str, target_lang: str, parent=None):
        super().__init__(parent)
        self.video_path = video_path
        self.target_lang = target_lang

    def run(self):
        self.ready.emit(prepare_subtitle_for_video(self.video_path, target_lang=self.target_lang))


class InlineLibraryVideoCard(QFrame):
    """Sohbet içinde Film / Dizi oynatan, canlı .srt altyazı gösteren ve otomatik çeviren kart."""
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
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.video_path = video_path
        self.category = category
        self.subtitle_path = subtitle_path
        self.target_lang = (target_lang or i18n.current_lang or "tr").lower()
        self._cues = []
        self._cc_enabled = True
        self._duration_ms = 0
        self._seeking = False
        self._player = None
        self._audio_out = None
        self._sub_worker = None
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
        lay.addLayout(hdr)

        if HAS_VIDEO and os.path.isfile(self.video_path):
            self.video_widget = QVideoWidget(self)
            self.video_widget.setMinimumHeight(240)
            self.video_widget.setMaximumHeight(360)
            lay.addWidget(self.video_widget)

            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(0.85)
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
        self.cc_lbl.setStyleSheet(
            "background: rgba(10, 14, 22, 0.92); color: #fef08a; font-size: 14px; "
            "font-weight: 600; padding: 6px 10px; border-radius: 6px;"
        )
        self.cc_lbl.setVisible(False)
        lay.addWidget(self.cc_lbl)

        # Kontroller
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.play_btn = QPushButton("▶")
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(34, 28)
        self.play_btn.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.play_btn)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_seek)
        ctrl.addWidget(self.seek_slider, 1)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setProperty("role", "model-meta")
        ctrl.addWidget(self.time_lbl)
        lay.addLayout(ctrl)

        # Alt Aksiyon Satırı: Altyazı Çevir / CC / MPV-VLC
        act = QHBoxLayout()
        act.setSpacing(6)
        self.cc_toggle_btn = QPushButton(i18n.pick("CC: AÇIK", "CC: ON"))
        self.cc_toggle_btn.setProperty("class", "mini-btn")
        self.cc_toggle_btn.setCheckable(True)
        self.cc_toggle_btn.setChecked(True)
        self.cc_toggle_btn.toggled.connect(self._toggle_cc)
        act.addWidget(self.cc_toggle_btn)

        self.auto_sub_btn = QPushButton(i18n.pick(f"💬 Altyazı Hazırla ({self.target_lang.upper()})", f"💬 Prepare Subtitles ({self.target_lang.upper()})"))
        self.auto_sub_btn.setProperty("class", "mini-btn")
        self.auto_sub_btn.clicked.connect(self._start_auto_subtitle)
        act.addWidget(self.auto_sub_btn)

        self.ext_btn = QPushButton(i18n.pick("🎬 MPV / VLC'de Aç", "🎬 Open in MPV / VLC"))
        self.ext_btn.setProperty("class", "mini-btn")
        self.ext_btn.clicked.connect(self._open_external_with_sub)
        act.addWidget(self.ext_btn)
        act.addStretch()
        lay.addLayout(act)

        self.sub_status_lbl = QLabel("")
        self.sub_status_lbl.setProperty("role", "muted")
        self.sub_status_lbl.setWordWrap(True)
        lay.addWidget(self.sub_status_lbl)

    def _load_subtitle(self, sub_path: str):
        self.subtitle_path = sub_path
        self._cues = parse_srt_cues(sub_path)
        if self._cues:
            self.sub_badge.setText(f"CC: {self.target_lang.upper()} ({len(self._cues)})")
            self.sub_badge.setProperty("class", "badge-live")
            self.sub_badge.style().unpolish(self.sub_badge)
            self.sub_badge.style().polish(self.sub_badge)
            self.cc_lbl.setVisible(self._cc_enabled)
            self.sub_status_lbl.setText(i18n.pick(f"✓ Altyazı yüklendi: {os.path.basename(sub_path)}", f"✓ Subtitles loaded: {os.path.basename(sub_path)}"))

    def _start_auto_subtitle(self):
        if self._sub_worker and self._sub_worker.isRunning():
            return
        self.auto_sub_btn.setEnabled(False)
        self.sub_status_lbl.setText(i18n.pick(f"⏳ {self.target_lang.upper()} altyazı aranıyor / otomatik çevriliyor...", f"⏳ Finding / translating {self.target_lang.upper()} subtitles..."))
        w = _InlineSubWorker(self.video_path, self.target_lang)
        self._sub_worker = w
        _ACTIVE_SUB_WORKERS.add(w)
        w.ready.connect(self._on_sub_ready, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(lambda wk=w: (_ACTIVE_SUB_WORKERS.discard(wk), wk.deleteLater()))
        self.destroyed.connect(lambda _=None, wk=w: wk.requestInterruption())
        w.start()

    @pyqtSlot(dict)
    def _on_sub_ready(self, res: dict):
        self.auto_sub_btn.setEnabled(True)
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

    def _toggle_cc(self, checked: bool):
        self._cc_enabled = bool(checked)
        self.cc_toggle_btn.setText(i18n.pick("CC: AÇIK", "CC: ON") if checked else i18n.pick("CC: KAPALI", "CC: OFF"))
        self.cc_lbl.setVisible(checked and bool(self._cues))

    def _on_seek(self):
        self._seeking = False
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((self.seek_slider.value() / 1000.0) * self._duration_ms))

    def _on_dur(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))

    def _on_pos(self, pos_ms: int):
        if not self._seeking and self._duration_ms > 0:
            self.seek_slider.setValue(int((pos_ms / float(self._duration_ms)) * 1000))
        self.time_lbl.setText(f"{_fmt_hms(pos_ms)} / {_fmt_hms(self._duration_ms)}")
        if self._cc_enabled and self._cues:
            cue_txt = lookup_cue_at(self._cues, pos_ms)
            if self.cc_lbl.text() != cue_txt:
                self.cc_lbl.setText(cue_txt)
        pos_sec = pos_ms / 1000.0
        if abs(pos_sec - self._last_saved_sec) >= 15.0 and pos_sec > 2.0:
            self._last_saved_sec = pos_sec
            self.watch_progress_updated.emit(self.video_path, self.category, pos_sec, self._duration_ms / 1000.0)

    def _on_state(self, state):
        self.play_btn.setText("⏸" if state == QMediaPlayer.PlaybackState.PlayingState else "▶")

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
        b_dir = QPushButton(i18n.pick("📂 Klasör", "📂 Folder"))
        b_dir.setProperty("class", "mini-btn")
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
    """Sohbet içinde kütüphane şarkısını veya AI DJ çalma listesini Kalıcı Mini Çalarda başlatan kart."""
    play_requested = pyqtSignal(list, int)

    def __init__(self, tracks: list, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setMinimumWidth(0)
        self.tracks = list(tracks or [])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        first = self.tracks[0] if self.tracks else {}
        t_name = first.get("title") or os.path.basename(first.get("path", ""))
        hdr = QHBoxLayout()
        more_lbl = i18n.pick(f"  (+{len(self.tracks) - 1} parça)", f"  (+{len(self.tracks) - 1} tracks)") if len(self.tracks) > 1 else ""
        tl = QLabel(f"🎵 {t_name}{more_lbl}")
        tl.setProperty("role", "section-title")
        tl.setWordWrap(True)
        hdr.addWidget(tl, 1)

        b_play = QPushButton(i18n.pick("▶ Çal (Mini Çalar)", "▶ Play (Mini Player)"))
        b_play.setProperty("class", "primary-btn")
        b_play.clicked.connect(lambda: self.play_requested.emit(self.tracks, 0))
        hdr.addWidget(b_play)
        lay.addLayout(hdr)

        if len(self.tracks) > 1:
            names = "\n".join(f"  {i + 1}. {t.get('title') or os.path.basename(t.get('path', ''))}" for i, t in enumerate(self.tracks[:8]))
            ql = QLabel(names)
            ql.setProperty("role", "model-meta")
            ql.setWordWrap(True)
            lay.addWidget(ql)
