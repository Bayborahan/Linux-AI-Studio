import os
import shutil
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QSlider, QComboBox, QStackedWidget, QFrame, QSizePolicy
)
from PyQt6.QtGui import QPainter, QColor, QPen, QFont, QPixmap
from PyQt6.QtCore import Qt, QUrl, QSize, QPointF, QRectF, pyqtSignal
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon, fmt_mmss

try:
    from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_VIDEO_WIDGET = True
except Exception:
    QMediaPlayer = None
    QAudioOutput = None
    QVideoWidget = None
    HAS_VIDEO_WIDGET = False


class _EmptyVideoCanvas(QWidget):
    """Görsel Studio ile birebir aynı noktalı koyu tuval — video yokken görünür."""
    def paintEvent(self, event):
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(0, 0, w, h, QColor("#111318"))

        p.setPen(QPen(QColor(255, 255, 255, 22), 1.4))
        for y in range(11, h, 22):
            for x in range(11, w, 22):
                p.drawPoint(x, y)

        cx, cy = w / 2.0, h / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 16))
        p.drawEllipse(QPointF(cx, cy - 26), 28, 28)

        pix = load_svg_icon("video.svg", "#8f98a8", 22).pixmap(26, 26)
        p.drawPixmap(int(cx - 13), int(cy - 39), pix)

        ft = QFont(); ft.setPointSize(11); ft.setBold(True)
        p.setFont(ft)
        p.setPen(QColor("#cbd5e1"))
        p.drawText(QRectF(0, cy + 12, w, 22), Qt.AlignmentFlag.AlignCenter, i18n.pick("Video Tuvali Boş", "Video Canvas Empty"))

        fs = QFont(); fs.setPointSize(9)
        p.setFont(fs)
        p.setPen(QColor("#64748b"))
        p.drawText(QRectF(0, cy + 34, w, 20), Qt.AlignmentFlag.AlignCenter, i18n.pick("Bir video üretin veya izlemek için .mp4 / .webm dosyasını buraya sürükleyin.", "Generate a video or drag & drop an .mp4 / .webm file here."))
        p.end()


class VideoPlayerCanvas(QFrame):
    """Etkileşimli Video Tuvali + Transport Barı (Oynat, Döngü, Hız, Seek, Ses, Harici Oynatıcı, Sil)."""
    file_dropped = pyqtSignal(str)
    prev_clicked = pyqtSignal()
    next_clicked = pyqtSignal()
    delete_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(340)
        self._video_path = ""
        self._loop_enabled = True
        self.player = None
        self.audio_output = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.stack = QStackedWidget()
        self.empty_canvas = _EmptyVideoCanvas(self)
        self.stack.addWidget(self.empty_canvas)

        if HAS_VIDEO_WIDGET:
            self.video_widget = QVideoWidget(self)
            self.video_widget.setStyleSheet("background-color: #0b0d12; border-radius: 8px;")
            self.stack.addWidget(self.video_widget)

            self.player = QMediaPlayer(self)
            self.audio_output = QAudioOutput(self)
            self.audio_output.setVolume(0.85)
            self.player.setAudioOutput(self.audio_output)
            self.player.setVideoOutput(self.video_widget)
            self.player.positionChanged.connect(self._on_pos)
            self.player.durationChanged.connect(self._on_dur)
            self.player.playbackStateChanged.connect(self._on_state)
            self.player.mediaStatusChanged.connect(self._on_status)
        else:
            self.fallback_lbl = QLabel("Video oynatıldı (Harici oynatıcı ile açabilirsiniz)")
            self.fallback_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.fallback_lbl.setStyleSheet("background-color: #111318; border-radius: 8px;")
            self.stack.addWidget(self.fallback_lbl)

        lay.addWidget(self.stack, 1)

        # Transport Kontrol Çubuğu
        bar = QFrame()
        bar.setProperty("class", "settings-group")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 6, 10, 6)
        bl.setSpacing(6)

        self.prev_btn = self._icon_btn("music_prev.svg", "#cbd5e1", "Önceki Video")
        self.prev_btn.clicked.connect(self.prev_clicked.emit)

        self.play_btn = QPushButton()
        self.play_btn.setProperty("class", "music-play-circle")
        self.play_btn.setFixedSize(34, 34)
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 15))
        self.play_btn.setToolTip("Oynat / Duraklat")
        self.play_btn.clicked.connect(self.toggle_play)

        self.next_btn = self._icon_btn("music_next.svg", "#cbd5e1", "Sonraki Video")
        self.next_btn.clicked.connect(self.next_clicked.emit)

        self.loop_btn = self._icon_btn("music_loop.svg", "#3584e4", "Döngüde Oynat")
        self.loop_btn.setCheckable(True)
        self.loop_btn.setChecked(True)
        self.loop_btn.toggled.connect(self._on_loop_toggled)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setProperty("role", "model-meta")
        self.time_lbl.setFixedWidth(84)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderMoved.connect(self._on_seek)

        self.rate_combo = QComboBox()
        self.rate_combo.setFixedWidth(64)
        for r_val in (0.5, 1.0, 1.5, 2.0):
            self.rate_combo.addItem(f"{r_val:g}x", r_val)
        self.rate_combo.setCurrentIndex(1)
        self.rate_combo.setToolTip("Oynatma Hızı")
        self.rate_combo.currentIndexChanged.connect(self._on_rate_changed)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100); self.vol_slider.setValue(85); self.vol_slider.setFixedWidth(74)
        self.vol_slider.setToolTip("Ses Seviyesi")
        self.vol_slider.valueChanged.connect(lambda v: self.audio_output.setVolume(v / 100.0) if self.audio_output else None)

        self.ext_btn = self._icon_btn("video_external.svg", "#38bdf8", "Harici Video Oynatıcıda Aç")
        self.ext_btn.clicked.connect(self._open_external)

        self.del_btn = self._icon_btn("music_trash.svg", "#f85149", "Aktif Videoyu Sil")
        self.del_btn.clicked.connect(self.delete_clicked.emit)

        for w in (self.prev_btn, self.play_btn, self.next_btn, self.loop_btn, self.time_lbl):
            bl.addWidget(w)
        bl.addWidget(self.seek_slider, 1)
        for w in (self.rate_combo, self.vol_slider, self.ext_btn, self.del_btn):
            bl.addWidget(w)

        lay.addWidget(bar)
        self._set_controls_enabled(False)

    def _icon_btn(self, svg_name: str, color: str, tip: str) -> QPushButton:
        b = QPushButton()
        b.setProperty("class", "music-icon-btn")
        b.setFixedSize(28, 28)
        b.setIcon(load_svg_icon(svg_name, color, 15))
        b.setIconSize(QSize(15, 15))
        b.setToolTip(tip)
        return b

    def _set_controls_enabled(self, on: bool):
        for w in (self.play_btn, self.seek_slider, self.rate_combo, self.ext_btn, self.del_btn):
            w.setEnabled(on)

    def load_video(self, video_path: str, thumb_path: str = "", autoplay: bool = True):
        if not video_path or not os.path.isfile(video_path):
            self.clear()
            return
        self._video_path = video_path
        self.stack.setCurrentIndex(1)
        self._set_controls_enabled(True)
        if self.player:
            self.player.setSource(QUrl.fromLocalFile(video_path))
            if autoplay:
                self.player.play()
        elif hasattr(self, "fallback_lbl"):
            if thumb_path and os.path.isfile(thumb_path):
                pix = QPixmap(thumb_path)
                self.fallback_lbl.setPixmap(pix.scaled(640, 360, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.fallback_lbl.setText(f"Video: {Path(video_path).name}")

    def clear(self):
        self._video_path = ""
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        self.stack.setCurrentIndex(0)
        self.seek_slider.setValue(0)
        self.time_lbl.setText("00:00 / 00:00")
        self._set_controls_enabled(False)

    def current_position_sec(self) -> float:
        if self.player:
            return max(0.0, self.player.position() / 1000.0)
        return 0.0

    def toggle_play(self):
        if not self.player or not self._video_path:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_loop_toggled(self, checked: bool):
        self._loop_enabled = checked
        self.loop_btn.setIcon(load_svg_icon("music_loop.svg", "#3584e4" if checked else "#94a3b8", 15))

    def _on_rate_changed(self):
        if self.player:
            self.player.setPlaybackRate(float(self.rate_combo.currentData() or 1.0))

    def _on_pos(self, pos_ms: int):
        dur_ms = self.player.duration() if self.player else 0
        if not self.seek_slider.isSliderDown() and dur_ms > 0:
            self.seek_slider.setValue(int((pos_ms / float(dur_ms)) * 1000))
        self.time_lbl.setText(f"{fmt_mmss(pos_ms / 1000)} / {fmt_mmss(dur_ms / 1000)}")

    def _on_dur(self, dur_ms: int):
        self.time_lbl.setText(f"00:00 / {fmt_mmss(dur_ms / 1000)}")

    def _on_seek(self, val: int):
        if self.player and self.player.duration() > 0:
            self.player.setPosition(int((val / 1000.0) * self.player.duration()))

    def _on_state(self, state):
        is_pl = (HAS_VIDEO_WIDGET and state == QMediaPlayer.PlaybackState.PlayingState)
        self.play_btn.setIcon(load_svg_icon("music_pause.svg" if is_pl else "music_play.svg", "#ffffff", 15))

    def _on_status(self, status):
        if HAS_VIDEO_WIDGET and status == QMediaPlayer.MediaStatus.EndOfMedia and self._loop_enabled and self.player:
            self.player.setPosition(0)
            self.player.play()

    def _open_external(self):
        if self._video_path and os.path.isfile(self._video_path):
            subprocess.Popen(["xdg-open", self._video_path])

    def capture_current_frame(self, out_png: str) -> tuple:
        """O anki oynatma saniyesindeki video karesini ffmpeg ile tam çözünürlük PNG olarak çıkarır."""
        if not self._video_path or not os.path.isfile(self._video_path):
            return False, "Kare yakalamak için aktif video yok."
        ff = shutil.which("ffmpeg")
        if not ff:
            return False, "Kare yakalama için 'ffmpeg' kurulu olmalıdır."
        pos_s = self.current_position_sec()
        proc = subprocess.run(
            [ff, "-y", "-v", "error", "-ss", f"{pos_s:.3f}", "-i", self._video_path, "-vframes", "1", out_png],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15
        )
        if proc.returncode == 0 and os.path.isfile(out_png):
            return True, out_png
        return False, (proc.stderr or "Kare yakalanamadı.")[:180]

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith((".mp4", ".webm", ".mkv", ".avi", ".webp", ".gif")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                fp = u.toLocalFile()
                if os.path.isfile(fp) and fp.lower().endswith((".mp4", ".webm", ".mkv", ".avi", ".webp", ".gif")):
                    self.file_dropped.emit(fp)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)
