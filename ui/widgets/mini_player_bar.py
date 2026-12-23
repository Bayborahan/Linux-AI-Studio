"""
Linux AI Studio — Kalıcı Alt Mini Müzik Çalar & AI DJ Çalma Listesi Çubuğu
Kütüphaneden veya Sohbetten başlatılan müzikleri sekmeler arası kesintisiz çalar;
karıştır, tekrar (Kapalı / Tümü / Tek Parça), ses/sessiz, zaman çubuğu ve açılır çalma kuyruğu sunar.
"""
import os
import random
import subprocess

from PyQt6.QtCore import QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.i18n import i18n
from ui.widgets.music.icons import ElidedLabel, load_svg_icon

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    HAS_MULTIMEDIA = True
except Exception:
    QAudioOutput = None
    QMediaPlayer = None
    HAS_MULTIMEDIA = False


def _fmt_mmss(ms: int) -> str:
    sec = max(0, int(ms // 1000))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class PersistentMiniPlayerBar(QFrame):
    """Ana pencerenin altında duran, müzik başlatıldığında açılan modern kalıcı mini müzik çalar."""

    track_changed = pyqtSignal(str, int)  # (current_file_path, current_index)
    playback_state_changed = pyqtSignal(bool)  # (is_playing,)

    REPEAT_OFF = 0
    REPEAT_ALL = 1
    REPEAT_ONE = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PersistentMiniPlayerBar")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setVisible(False)

        self._playlist = []  # [{"path": ..., "title": ..., "artist": ..., "album": ...}]
        self._cur_idx = -1
        self._duration_ms = 0
        self._seeking = False
        self._shuffle = False
        self._repeat_mode = self.REPEAT_ALL
        self._volume_pct = 85
        self._muted = False

        self._player = None
        self._audio_out = None
        if HAS_MULTIMEDIA:
            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(self._volume_pct / 100.0)
            self._player.setAudioOutput(self._audio_out)
            self._player.positionChanged.connect(self._on_pos)
            self._player.durationChanged.connect(self._on_dur)
            self._player.playbackStateChanged.connect(self._on_state)
            self._player.mediaStatusChanged.connect(self._on_media_status)

        self._init_ui()
        i18n.language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Açılır Çalma Kuyruğu Çekmecesi (isteğe bağlı üst panel) ----
        self.queue_panel = QFrame(self)
        self.queue_panel.setObjectName("MiniPlayerQueuePanel")
        self.queue_panel.setVisible(False)
        qp_lay = QVBoxLayout(self.queue_panel)
        qp_lay.setContentsMargins(14, 8, 14, 8)
        qp_lay.setSpacing(6)

        qp_hdr = QHBoxLayout()
        qp_hdr.setSpacing(8)
        self.queue_hdr_lbl = QLabel()
        self.queue_hdr_lbl.setProperty("role", "section-title")
        qp_hdr.addWidget(self.queue_hdr_lbl, 1)

        self.queue_close_btn = QPushButton()
        self.queue_close_btn.setProperty("class", "mini-btn")
        self.queue_close_btn.setFixedSize(24, 24)
        self.queue_close_btn.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 12))
        self.queue_close_btn.clicked.connect(lambda: self._toggle_queue_panel(False))
        qp_hdr.addWidget(self.queue_close_btn)
        qp_lay.addLayout(qp_hdr)

        self.queue_list = QListWidget()
        self.queue_list.setObjectName("MiniPlayerQueueList")
        self.queue_list.setFixedHeight(156)
        self.queue_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_list.itemClicked.connect(self._on_queue_item_clicked)
        qp_lay.addWidget(self.queue_list)
        outer.addWidget(self.queue_panel)

        # ---- Ana Alt Çubuk (Ferah 66px tek satır, 3 dengeli bölge) ----
        self.bar_widget = QWidget(self)
        self.bar_widget.setFixedHeight(66)
        lay = QHBoxLayout(self.bar_widget)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(12)

        # 1) SOL BÖLGE: İkon + Parça Adı / Sanatçı-Albüm Bilgisi
        info_wrap = QHBoxLayout()
        info_wrap.setSpacing(10)

        self.art_badge = QLabel()
        self.art_badge.setObjectName("MiniPlayerArtBadge")
        self.art_badge.setFixedSize(40, 40)
        self.art_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.art_badge.setPixmap(load_svg_icon("ui_music_note.svg", "#60a5fa", 20).pixmap(QSize(20, 20)))
        info_wrap.addWidget(self.art_badge)

        meta_col = QVBoxLayout()
        meta_col.setContentsMargins(0, 0, 0, 0)
        meta_col.setSpacing(2)

        self.title_lbl = ElidedLabel("—")
        self.title_lbl.setProperty("role", "mini-player-title")
        self.title_lbl.setMinimumWidth(140)
        self.title_lbl.setMaximumWidth(260)

        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(6)
        self.artist_lbl = ElidedLabel("")
        self.artist_lbl.setProperty("role", "mini-player-sub")
        self.artist_lbl.setMinimumWidth(60)
        self.artist_lbl.setMaximumWidth(200)
        self.queue_lbl = QLabel("")
        self.queue_lbl.setProperty("class", "badge")
        self.queue_lbl.setVisible(False)
        sub_row.addWidget(self.artist_lbl, 1)
        sub_row.addWidget(self.queue_lbl)

        meta_col.addWidget(self.title_lbl)
        meta_col.addLayout(sub_row)
        info_wrap.addLayout(meta_col)
        lay.addLayout(info_wrap)

        # 2) ORTA BÖLGE: Transport Kontrolleri + Zaman Çubuğu
        center_col = QVBoxLayout()
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(4)

        trans_row = QHBoxLayout()
        trans_row.setContentsMargins(0, 0, 0, 0)
        trans_row.setSpacing(8)
        trans_row.addStretch()

        self.shuffle_btn = QPushButton()
        self.shuffle_btn.setProperty("class", "mini-player-icon-btn")
        self.shuffle_btn.setCheckable(True)
        self.shuffle_btn.setFixedSize(28, 26)
        self.shuffle_btn.setIcon(load_svg_icon("music_dice.svg", "#94a3b8", 14))
        self.shuffle_btn.setIconSize(QSize(14, 14))
        self.shuffle_btn.toggled.connect(self._on_shuffle_toggled)

        self.prev_btn = QPushButton()
        self.prev_btn.setProperty("class", "mini-player-icon-btn")
        self.prev_btn.setFixedSize(28, 26)
        self.prev_btn.setIcon(load_svg_icon("music_prev.svg", "#cbd5e1", 15))
        self.prev_btn.setIconSize(QSize(15, 15))
        self.prev_btn.clicked.connect(self.play_prev)

        self.play_btn = QPushButton()
        self.play_btn.setProperty("class", "mini-player-play-btn")
        self.play_btn.setFixedSize(34, 28)
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 15))
        self.play_btn.setIconSize(QSize(15, 15))
        self.play_btn.clicked.connect(self.toggle_play)

        self.next_btn = QPushButton()
        self.next_btn.setProperty("class", "mini-player-icon-btn")
        self.next_btn.setFixedSize(28, 26)
        self.next_btn.setIcon(load_svg_icon("music_next.svg", "#cbd5e1", 15))
        self.next_btn.setIconSize(QSize(15, 15))
        self.next_btn.clicked.connect(self.play_next)

        self.repeat_btn = QPushButton()
        self.repeat_btn.setProperty("class", "mini-player-icon-btn")
        self.repeat_btn.setFixedSize(32, 26)
        self.repeat_btn.setIconSize(QSize(14, 14))
        self.repeat_btn.clicked.connect(self.cycle_repeat_mode)

        for b in (self.shuffle_btn, self.prev_btn, self.play_btn, self.next_btn, self.repeat_btn):
            trans_row.addWidget(b)
        trans_row.addStretch()
        center_col.addLayout(trans_row)

        seek_row = QHBoxLayout()
        seek_row.setContentsMargins(0, 0, 0, 0)
        seek_row.setSpacing(8)

        self.pos_lbl = QLabel("00:00")
        self.pos_lbl.setProperty("role", "mini-player-time")
        self.pos_lbl.setFixedWidth(44)
        self.pos_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setFixedHeight(16)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_seek_released)

        self.dur_lbl = QLabel("00:00")
        self.dur_lbl.setProperty("role", "mini-player-time")
        self.dur_lbl.setFixedWidth(44)
        self.dur_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # Geriye dönük uyumluluk etiketi (gizli referans değil, pos/dur ile eşzamanlı)
        self.time_lbl = self.dur_lbl

        seek_row.addWidget(self.pos_lbl)
        seek_row.addWidget(self.seek_slider, 1)
        seek_row.addWidget(self.dur_lbl)
        center_col.addLayout(seek_row)

        lay.addLayout(center_col, 1)

        # 3) SAĞ BÖLGE: Kuyruk + Klasör + Ses/Sessiz + Kapat
        right_row = QHBoxLayout()
        right_row.setContentsMargins(0, 0, 0, 0)
        right_row.setSpacing(6)

        self.queue_btn = QPushButton()
        self.queue_btn.setProperty("class", "mini-player-icon-btn")
        self.queue_btn.setCheckable(True)
        self.queue_btn.setFixedSize(28, 28)
        self.queue_btn.setIcon(load_svg_icon("ui_menu.svg", "#cbd5e1", 15))
        self.queue_btn.setIconSize(QSize(15, 15))
        self.queue_btn.toggled.connect(self._toggle_queue_panel)

        self.folder_btn = QPushButton()
        self.folder_btn.setProperty("class", "mini-player-icon-btn")
        self.folder_btn.setFixedSize(28, 28)
        self.folder_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 15))
        self.folder_btn.setIconSize(QSize(15, 15))
        self.folder_btn.clicked.connect(self._open_current_folder)

        self.mute_btn = QPushButton()
        self.mute_btn.setProperty("class", "mini-player-icon-btn")
        self.mute_btn.setFixedSize(28, 28)
        self.mute_btn.setIcon(load_svg_icon("music_volume.svg", "#cbd5e1", 15))
        self.mute_btn.setIconSize(QSize(15, 15))
        self.mute_btn.clicked.connect(self.toggle_mute)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(self._volume_pct)
        self.vol_slider.setFixedWidth(84)
        self.vol_slider.valueChanged.connect(self._on_vol_changed)

        self.close_btn = QPushButton()
        self.close_btn.setProperty("class", "mini-player-icon-btn")
        self.close_btn.setFixedSize(28, 28)
        self.close_btn.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 14))
        self.close_btn.setIconSize(QSize(14, 14))
        self.close_btn.clicked.connect(self.stop_and_hide)

        for w in (self.queue_btn, self.folder_btn, self.mute_btn, self.vol_slider, self.close_btn):
            right_row.addWidget(w)
        lay.addLayout(right_row)

        outer.addWidget(self.bar_widget)
        self._sync_repeat_ui()

    def retranslate_ui(self):
        self.shuffle_btn.setToolTip(i18n.pick("Karıştır", "Shuffle"))
        self.prev_btn.setToolTip(i18n.pick("Önceki parça", "Previous track"))
        self.play_btn.setToolTip(i18n.pick("Oynat / Duraklat", "Play / Pause"))
        self.next_btn.setToolTip(i18n.pick("Sonraki parça", "Next track"))
        self.queue_btn.setToolTip(i18n.pick("Çalma kuyruğunu göster / gizle", "Show / hide playlist queue"))
        self.folder_btn.setToolTip(i18n.pick("Parça klasörünü aç", "Open track folder"))
        self.mute_btn.setToolTip(i18n.pick("Sesi kapat / aç", "Mute / Unmute"))
        self.vol_slider.setToolTip(i18n.pick("Ses düzeyi", "Volume"))
        self.close_btn.setToolTip(i18n.pick("Durdur ve mini çaları kapat", "Stop and close mini player"))
        self._sync_repeat_ui()
        self._update_queue_header()

    def _update_queue_header(self):
        n = len(self._playlist)
        self.queue_hdr_lbl.setText(
            i18n.pick(f"Çalma Kuyruğu ({n} parça)", f"Playback Queue ({n} tracks)")
        )

    def _toggle_queue_panel(self, visible: bool):
        vis = bool(visible) and bool(self._playlist)
        self.queue_panel.setVisible(vis)
        if self.queue_btn.isChecked() != vis:
            self.queue_btn.blockSignals(True)
            self.queue_btn.setChecked(vis)
            self.queue_btn.blockSignals(False)
        if vis:
            self._rebuild_queue_list()

    def _rebuild_queue_list(self):
        self.queue_list.clear()
        self._update_queue_header()
        for idx, item in enumerate(self._playlist):
            title = item.get("title") or os.path.basename(item.get("path", ""))
            artist = item.get("artist") or ""
            label = f"{idx + 1:02d}.  {title}" + (f"  —  {artist}" if artist else "")
            if idx == self._cur_idx:
                label = f"●  {label}"
            lw = QListWidgetItem(label)
            lw.setData(Qt.ItemDataRole.UserRole, idx)
            self.queue_list.addItem(lw)
        if 0 <= self._cur_idx < self.queue_list.count():
            self.queue_list.setCurrentRow(self._cur_idx)

    def _on_queue_item_clicked(self, item: QListWidgetItem):
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, int) and 0 <= idx < len(self._playlist):
            self._cur_idx = idx
            self._load_and_play_current()

    def _on_shuffle_toggled(self, checked: bool):
        self._shuffle = bool(checked)
        color = "#60a5fa" if self._shuffle else "#94a3b8"
        self.shuffle_btn.setIcon(load_svg_icon("music_dice.svg", color, 14))

    def cycle_repeat_mode(self):
        self._repeat_mode = (self._repeat_mode + 1) % 3
        self._sync_repeat_ui()

    def _sync_repeat_ui(self):
        if self._repeat_mode == self.REPEAT_OFF:
            self.repeat_btn.setText("")
            self.repeat_btn.setIcon(load_svg_icon("music_loop.svg", "#64748b", 14))
            self.repeat_btn.setToolTip(i18n.pick("Tekrar: Kapalı", "Repeat: Off"))
        elif self._repeat_mode == self.REPEAT_ALL:
            self.repeat_btn.setText("")
            self.repeat_btn.setIcon(load_svg_icon("music_loop.svg", "#60a5fa", 14))
            self.repeat_btn.setToolTip(i18n.pick("Tekrar: Tüm Liste", "Repeat: All"))
        else:
            self.repeat_btn.setText("1")
            self.repeat_btn.setIcon(load_svg_icon("music_loop.svg", "#34d399", 14))
            self.repeat_btn.setToolTip(i18n.pick("Tekrar: Tek Parça", "Repeat: One"))

    def _open_current_folder(self):
        if 0 <= self._cur_idx < len(self._playlist):
            fp = self._playlist[self._cur_idx].get("path", "")
            folder = os.path.dirname(fp)
            if folder and os.path.isdir(folder):
                subprocess.Popen(["xdg-open", folder], start_new_session=True)

    def play_tracks(self, tracks: list, start_index: int = 0):
        valid = []
        for t in (tracks or []):
            if isinstance(t, str) and os.path.isfile(t):
                valid.append({
                    "path": t,
                    "title": os.path.splitext(os.path.basename(t))[0],
                    "artist": "",
                    "album": "",
                })
            elif isinstance(t, dict) and t.get("path") and os.path.isfile(t["path"]):
                valid.append({
                    "path": t["path"],
                    "title": t.get("title") or os.path.splitext(os.path.basename(t["path"]))[0],
                    "artist": t.get("artist") or t.get("author") or "",
                    "album": t.get("album") or "",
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
        title = item["title"]
        sub_parts = [p for p in (item.get("artist"), item.get("album")) if p]
        sub_txt = " • ".join(sub_parts) if sub_parts else os.path.basename(os.path.dirname(item["path"]))

        self.title_lbl.setFullText(title)
        self.title_lbl.setToolTip(item["path"])
        self.artist_lbl.setFullText(sub_txt)
        self.artist_lbl.setToolTip(sub_txt)

        if len(self._playlist) > 1:
            self.queue_lbl.setText(f"{self._cur_idx + 1}/{len(self._playlist)}")
            self.queue_lbl.setVisible(True)
            self.prev_btn.setEnabled(True)
            self.next_btn.setEnabled(True)
            self.queue_btn.setEnabled(True)
        else:
            self.queue_lbl.setVisible(False)
            self.prev_btn.setEnabled(False)
            self.next_btn.setEnabled(False)
            self.queue_btn.setEnabled(True)

        if self.queue_panel.isVisible():
            self._rebuild_queue_list()

        self.pos_lbl.setText("00:00")
        self.dur_lbl.setText("00:00")
        self.seek_slider.setValue(0)
        self.track_changed.emit(item["path"], self._cur_idx)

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
        if self._shuffle and len(self._playlist) > 1:
            choices = [i for i in range(len(self._playlist)) if i != self._cur_idx]
            self._cur_idx = random.choice(choices)
        else:
            self._cur_idx = (self._cur_idx + 1) % len(self._playlist)
        self._load_and_play_current()

    def play_prev(self):
        if not self._playlist:
            return
        # 3 saniyeden ilerideyse başa sar, değilse önceki parçaya geç
        if self._player is not None and self._player.position() > 3500:
            self._player.setPosition(0)
            return
        self._cur_idx = (self._cur_idx - 1) % len(self._playlist)
        self._load_and_play_current()

    def toggle_mute(self):
        self._muted = not self._muted
        if self._audio_out is not None:
            self._audio_out.setMuted(self._muted)
        self._sync_volume_icon()

    def _sync_volume_icon(self):
        silent = self._muted or self._volume_pct == 0
        self.mute_btn.setIcon(
            load_svg_icon("music_mute.svg" if silent else "music_volume.svg", "#f87171" if silent else "#cbd5e1", 15)
        )

    def stop_and_hide(self):
        if self._player is not None:
            self._player.stop()
        self._toggle_queue_panel(False)
        self.setVisible(False)
        self.playback_state_changed.emit(False)

    def _on_seek_released(self):
        self._seeking = False
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((self.seek_slider.value() / 1000.0) * self._duration_ms))

    def _on_vol_changed(self, val: int):
        self._volume_pct = max(0, min(100, int(val)))
        if self._volume_pct > 0 and self._muted:
            self._muted = False
            if self._audio_out:
                self._audio_out.setMuted(False)
        if self._audio_out:
            self._audio_out.setVolume(self._volume_pct / 100.0)
        self._sync_volume_icon()

    def _on_dur(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))
        self.dur_lbl.setText(_fmt_mmss(self._duration_ms))

    def _on_pos(self, pos_ms: int):
        if not self._seeking and self._duration_ms > 0:
            self.seek_slider.setValue(int((pos_ms / float(self._duration_ms)) * 1000))
        self.pos_lbl.setText(_fmt_mmss(pos_ms))
        if self._duration_ms > 0:
            self.dur_lbl.setText(_fmt_mmss(self._duration_ms))

    def _on_state(self, state):
        playing = (state == QMediaPlayer.PlaybackState.PlayingState)
        self.play_btn.setIcon(load_svg_icon("music_pause.svg" if playing else "music_play.svg", "#ffffff", 15))
        self.playback_state_changed.emit(playing)

    def _on_media_status(self, status):
        if status != QMediaPlayer.MediaStatus.EndOfMedia or not self._playlist:
            return
        if self._repeat_mode == self.REPEAT_ONE:
            if self._player is not None:
                self._player.setPosition(0)
                self._player.play()
        elif self._repeat_mode == self.REPEAT_ALL:
            if len(self._playlist) > 1:
                self.play_next()
            elif self._player is not None:
                self._player.setPosition(0)
                self._player.play()
        else:
            if self._cur_idx + 1 < len(self._playlist):
                self.play_next()

    def seek_to_seconds(self, seconds: int):
        if self._player is not None:
            try:
                self._player.setPosition(max(0, int(seconds)) * 1000)
                if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    self._player.play()
            except Exception:
                pass
