"""
Linux AI Studio — Kalıcı Alt Mini Müzik Çalar & AI DJ Çalma Listesi Çubuğu
Kütüphaneden veya Sohbetten başlatılan müzikleri sekmeler arası kesintisiz çalar.
"""
import os
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSlider,
)

from core.i18n import i18n

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    HAS_MULTIMEDIA = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    HAS_MULTIMEDIA = False


def _fmt_mmss(ms: int) -> str:
    sec = max(0, int(ms // 1000))
    return f"{sec // 60:02d}:{sec % 60:02d}"


class PersistentMiniPlayerBar(QFrame):
    """Ana pencerenin altında duran, müzik başlatıldığında açılan kalıcı mini müzik çalar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PersistentMiniPlayerBar")
        self.setProperty("class", "settings-group")
        self.setFixedHeight(48)
        self.setVisible(False)

        self._playlist = []  # [{"path": ..., "title": ..., "artist": ...}]
        self._cur_idx = -1
        self._duration_ms = 0
        self._seeking = False

        self._player = None
        self._audio_out = None
        if HAS_MULTIMEDIA:
            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(0.85)
            self._player.setAudioOutput(self._audio_out)
            self._player.positionChanged.connect(self._on_pos)
            self._player.durationChanged.connect(self._on_dur)
            self._player.playbackStateChanged.connect(self._on_state)
            self._player.mediaStatusChanged.connect(self._on_media_status)

        self._init_ui()

    def _init_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(8)

        self.prev_btn = QPushButton("⏮")
        self.prev_btn.setProperty("class", "mini-btn")
        self.prev_btn.setFixedSize(28, 28)
        self.prev_btn.clicked.connect(self.play_prev)

        self.play_btn = QPushButton("▶")
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(32, 30)
        self.play_btn.clicked.connect(self.toggle_play)

        self.next_btn = QPushButton("⏭")
        self.next_btn.setProperty("class", "mini-btn")
        self.next_btn.setFixedSize(28, 28)
        self.next_btn.clicked.connect(self.play_next)

        self.title_lbl = QLabel("🎵 —")
        self.title_lbl.setProperty("role", "meter-device-name")
        self.title_lbl.setMinimumWidth(140)
        self.title_lbl.setMaximumWidth(280)

        self.queue_lbl = QLabel("")
        self.queue_lbl.setProperty("class", "badge")
        self.queue_lbl.setVisible(False)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_seek_released)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setProperty("role", "model-meta")

        self.vol_lbl = QLabel("🔊")
        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(85)
        self.vol_slider.setFixedWidth(74)
        self.vol_slider.valueChanged.connect(self._on_vol_changed)

        self.close_btn = QPushButton("✖")
        self.close_btn.setProperty("class", "mini-btn")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.clicked.connect(self.stop_and_hide)

        for w in (self.prev_btn, self.play_btn, self.next_btn, self.title_lbl, self.queue_lbl):
            lay.addWidget(w)
        lay.addWidget(self.seek_slider, 1)
        for w in (self.time_lbl, self.vol_lbl, self.vol_slider, self.close_btn):
            lay.addWidget(w)

    def play_tracks(self, tracks: list, start_index: int = 0):
        valid = []
        for t in (tracks or []):
            if isinstance(t, str) and os.path.isfile(t):
                valid.append({"path": t, "title": os.path.splitext(os.path.basename(t))[0], "artist": ""})
            elif isinstance(t, dict) and t.get("path") and os.path.isfile(t["path"]):
                valid.append({
                    "path": t["path"],
                    "title": t.get("title") or os.path.splitext(os.path.basename(t["path"]))[0],
                    "artist": t.get("artist") or t.get("author") or "",
                })
        if not valid:
            return
        self._playlist = valid
        self._cur_idx = max(0, min(len(valid) - 1, int(start_index)))
        self.setVisible(True)
        self._load_and_play_current()

    def _load_and_play_current(self):
        if not (0 <= self._cur_idx < len(self._playlist)):
            return
        item = self._playlist[self._cur_idx]
        lbl = f"🎵 {item['artist']} — {item['title']}" if item["artist"] else f"🎵 {item['title']}"
        self.title_lbl.setText(lbl)
        self.title_lbl.setToolTip(item["path"])
        if len(self._playlist) > 1:
            self.queue_lbl.setText(f"{self._cur_idx + 1}/{len(self._playlist)}")
            self.queue_lbl.setVisible(True)
            self.prev_btn.setEnabled(True)
            self.next_btn.setEnabled(True)
        else:
            self.queue_lbl.setVisible(False)
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)

        if self._player is not None:
            self._player.setSource(QUrl.fromLocalFile(item["path"]))
            self._player.play()

    def toggle_play(self):
        if self._player is None:
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def play_next(self):
        if not self._playlist:
            return
        self._cur_idx = (self._cur_idx + 1) % len(self._playlist)
        self._load_and_play_current()

    def play_prev(self):
        if not self._playlist:
            return
        self._cur_idx = (self._cur_idx - 1) % len(self._playlist)
        self._load_and_play_current()

    def stop_and_hide(self):
        if self._player is not None:
            self._player.stop()
        self.setVisible(False)

    def _on_seek_released(self):
        self._seeking = False
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((self.seek_slider.value() / 1000.0) * self._duration_ms))

    def _on_vol_changed(self, val: int):
        if self._audio_out:
            self._audio_out.setVolume(max(0.0, min(1.0, val / 100.0)))

    def _on_dur(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))

    def _on_pos(self, pos_ms: int):
        if not self._seeking and self._duration_ms > 0:
            self.seek_slider.setValue(int((pos_ms / float(self._duration_ms)) * 1000))
        self.time_lbl.setText(f"{_fmt_mmss(pos_ms)} / {_fmt_mmss(self._duration_ms)}")

    def _on_state(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.play_btn.setText("⏸")
        else:
            self.play_btn.setText("▶")

    def _on_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and len(self._playlist) > 1:
            self.play_next()

    def seek_to_seconds(self, seconds: int):
        if self._player is not None:
            try:
                self._player.setPosition(max(0, int(seconds)) * 1000)
                if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._player.play()
            except Exception:
                pass
