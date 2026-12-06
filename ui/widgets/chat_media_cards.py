"""
Linux AI Studio — Sohbet İçi Canlı Stüdyo Üretim & Medya Önizleme Kartları
Görsel (Image), Müzik (Audio + Waveform) ve Video (QVideoWidget) üretimlerini
onay + VRAM uyarısı + canlı ilerleme + yerleşik oynatıcı ile doğrudan Sohbet içinde sunar.
"""
import os
import shutil
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QProgressBar, QCheckBox, QTextEdit, QFileDialog, QDialog,
    QScrollArea, QSlider, QSizePolicy,
)
from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QPixmap, QTextOption

try:
    from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
    HAS_AUDIO = True
except Exception:
    QMediaPlayer = None
    QAudioOutput = None
    HAS_AUDIO = False

try:
    from PyQt6.QtMultimediaWidgets import QVideoWidget
    HAS_VIDEO = HAS_AUDIO and True
except Exception:
    QVideoWidget = None
    HAS_VIDEO = False

from core.i18n import i18n
from core.ui_translator import translate_log_text
from ui.widgets.music.waveform import InteractiveWaveformWidget
from ui.widgets.music.icons import fmt_mmss


def _open_in_file_manager(file_path: str):
    if not file_path:
        return
    folder = file_path if os.path.isdir(file_path) else os.path.dirname(file_path)
    if folder and os.path.isdir(folder):
        try:
            subprocess.Popen(["xdg-open", folder], start_new_session=True)
        except Exception:
            pass


def _save_file_copy(parent: QWidget, src_path: str, title: str, file_filter: str):
    if not src_path or not os.path.isfile(src_path):
        return
    default_dst = os.path.expanduser(f"~/{os.path.basename(src_path)}")
    dst, _ = QFileDialog.getSaveFileName(parent, title, default_dst, file_filter)
    if dst:
        try:
            shutil.copy2(src_path, dst)
        except Exception:
            pass


class _ImageLightboxDialog(QDialog):
    """Sohbet içi görsele tıklandığında tam çözünürlük önizleme penceresi."""
    def __init__(self, image_path: str, title: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title or os.path.basename(image_path))
        self.resize(920, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = QPixmap(image_path)
        if not pix.isNull():
            lbl.setPixmap(pix.scaled(880, 640, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        scroll.setWidget(lbl)
        lay.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        b_save = QPushButton(i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"))
        b_save.setProperty("class", "primary-btn")
        b_save.clicked.connect(lambda: _save_file_copy(self, image_path, i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"), "Images (*.png *.jpg *.webp)"))
        b_cls = QPushButton(i18n.pick("Kapat", "Close"))
        b_cls.clicked.connect(self.accept)
        btn_row.addWidget(b_save)
        btn_row.addWidget(b_cls)
        lay.addLayout(btn_row)


class _InlineImagePreview(QFrame):
    """Üretilen görseli sohbet içinde yüksek kalitede önizleyen etkileşimli kart."""
    open_studio = pyqtSignal()
    send_to_video = pyqtSignal(str)

    def __init__(self, record: dict, parent=None):
        super().__init__(parent)
        self.record = dict(record or {})
        self.image_path = self.record.get("path", "")
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 2)
        lay.setSpacing(6)

        self.img_lbl = QLabel()
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.img_lbl.setToolTip(i18n.tr("chat.studio_img_zoom_tip", "Tam boyutta görmek için tıklayın"))
        if self.image_path and os.path.isfile(self.image_path):
            pix = QPixmap(self.image_path)
            if not pix.isNull():
                self.img_lbl.setPixmap(
                    pix.scaled(520, 420, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
            else:
                self.img_lbl.setText(i18n.tr("chat.studio_file_missing", "Dosya bulunamadı."))
        else:
            self.img_lbl.setText(i18n.tr("chat.studio_file_missing", "Dosya bulunamadı."))
        self.img_lbl.mousePressEvent = self._on_img_click
        lay.addWidget(self.img_lbl)

        w = self.record.get("width", 0)
        h = self.record.get("height", 0)
        el = self.record.get("elapsed_sec", 0)
        mdl = self.record.get("model_name", "")
        meta_parts = []
        if w and h:
            meta_parts.append(f"{w}×{h}")
        if el:
            meta_parts.append(f"{el}s")
        if mdl:
            meta_parts.append(mdl)
        if meta_parts:
            ml = QLabel(" • ".join(meta_parts))
            ml.setProperty("role", "model-meta")
            lay.addWidget(ml)

        row = QHBoxLayout()
        row.setSpacing(6)
        b_st = QPushButton(i18n.tr("chat.studio_open_photo", "Görsel Studio'da Aç"))
        b_st.setProperty("class", "primary-btn")
        b_st.clicked.connect(self.open_studio.emit)
        b_vid = QPushButton(i18n.tr("chat.studio_send_i2v", "Video Yap (I2V)"))
        b_vid.setProperty("class", "mini-btn")
        b_vid.clicked.connect(lambda: self.send_to_video.emit(self.image_path))
        b_save = QPushButton(i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"))
        b_save.setProperty("class", "mini-btn")
        b_save.clicked.connect(lambda: _save_file_copy(self, self.image_path, i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"), "Images (*.png *.jpg *.webp)"))
        b_dir = QPushButton(i18n.tr("chat.studio_btn_folder", "Klasör"))
        b_dir.setProperty("class", "mini-btn")
        b_dir.clicked.connect(lambda: _open_in_file_manager(self.image_path))

        for b in (b_st, b_vid, b_save, b_dir):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

    def _on_img_click(self, _ev):
        if self.image_path and os.path.isfile(self.image_path):
            _ImageLightboxDialog(self.image_path, self.record.get("title", ""), parent=self).exec()


class _InlineAudioPreview(QFrame):
    """Üretilen müziği sohbet içinde waveform + QMediaPlayer ile doğrudan çalan kart."""
    open_studio = pyqtSignal()

    def __init__(self, record: dict, parent=None):
        super().__init__(parent)
        self.record = dict(record or {})
        self.audio_path = self.record.get("path", "")
        self._player = None
        self._audio_out = None
        self._duration_ms = int(float(self.record.get("duration_sec") or 0) * 1000)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 2)
        lay.setSpacing(6)

        title = self.record.get("title") or os.path.basename(self.audio_path)
        t_lbl = QLabel(f"🎵 {title}")
        t_lbl.setProperty("role", "section-title")
        lay.addWidget(t_lbl)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        self.play_btn = QPushButton("▶")
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(36, 36)
        self.play_btn.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.play_btn)

        self.wave = InteractiveWaveformWidget(
            peaks=self.record.get("peaks") or None,
            duration_sec=float(self.record.get("duration_sec") or 0.0),
            parent=self,
        )
        self.wave.setFixedHeight(40)
        self.wave.seek_requested.connect(self._seek_ratio)
        ctrl.addWidget(self.wave, 1)

        tot_s = fmt_mmss(float(self.record.get("duration_sec") or 0.0))
        self.time_lbl = QLabel(f"00:00 / {tot_s}")
        self.time_lbl.setProperty("role", "model-meta")
        ctrl.addWidget(self.time_lbl)
        lay.addLayout(ctrl)

        if HAS_AUDIO and self.audio_path and os.path.isfile(self.audio_path):
            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(0.85)
            self._player.setAudioOutput(self._audio_out)
            self._player.setSource(QUrl.fromLocalFile(self.audio_path))
            self._player.positionChanged.connect(self._on_pos)
            self._player.durationChanged.connect(self._on_dur)
            self._player.playbackStateChanged.connect(self._on_state)

        meta_parts = []
        if self.record.get("engine"):
            meta_parts.append(str(self.record["engine"]).upper())
        if self.record.get("bpm"):
            meta_parts.append(f"{self.record['bpm']} BPM")
        if self.record.get("musical_key") and self.record.get("musical_key") != "Auto":
            meta_parts.append(str(self.record["musical_key"]))
        if self.record.get("gen_elapsed_sec"):
            meta_parts.append(f"{self.record['gen_elapsed_sec']}s")
        if meta_parts:
            ml = QLabel(" • ".join(meta_parts))
            ml.setProperty("role", "model-meta")
            lay.addWidget(ml)

        row = QHBoxLayout()
        row.setSpacing(6)
        b_st = QPushButton(i18n.tr("chat.studio_open_music", "Müzik Studio'da Aç"))
        b_st.setProperty("class", "primary-btn")
        b_st.clicked.connect(self.open_studio.emit)
        b_save = QPushButton(i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"))
        b_save.setProperty("class", "mini-btn")
        b_save.clicked.connect(lambda: _save_file_copy(self, self.audio_path, i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"), "Audio (*.wav *.mp3 *.flac *.ogg)"))
        b_dir = QPushButton(i18n.tr("chat.studio_btn_folder", "Klasör"))
        b_dir.setProperty("class", "mini-btn")
        b_dir.clicked.connect(lambda: _open_in_file_manager(self.audio_path))

        for b in (b_st, b_save, b_dir):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

    def _toggle_play(self):
        if not self.audio_path or not os.path.isfile(self.audio_path):
            return
        if self._player is None:
            try:
                subprocess.Popen(["xdg-open", self.audio_path], start_new_session=True)
            except Exception:
                pass
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _seek_ratio(self, ratio: float):
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int(max(0.0, min(1.0, ratio)) * self._duration_ms))

    def _on_dur(self, dur_ms: int):
        if dur_ms > 0:
            self._duration_ms = dur_ms
            self.wave.duration_sec = dur_ms / 1000.0
            self.time_lbl.setText(f"{fmt_mmss(self._player.position() / 1000.0)} / {fmt_mmss(dur_ms / 1000.0)}")

    def _on_pos(self, pos_ms: int):
        dur = max(1, self._duration_ms)
        self.wave.set_progress(pos_ms / float(dur), active=True)
        self.time_lbl.setText(f"{fmt_mmss(pos_ms / 1000.0)} / {fmt_mmss(dur / 1000.0)}")

    def _on_state(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.play_btn.setText("⏸")
        else:
            self.play_btn.setText("▶")

    def stop_media(self):
        if self._player:
            try:
                self._player.stop()
            except Exception:
                pass


class _InlineVideoPreview(QFrame):
    """Üretilen videoyu sohbet içinde thumbnail + gömülü QVideoWidget ile oynatan kart."""
    open_studio = pyqtSignal()

    def __init__(self, record: dict, parent=None):
        super().__init__(parent)
        self.record = dict(record or {})
        self.video_path = self.record.get("path", "")
        self.thumb_path = self.record.get("thumb_path", "")
        self._player = None
        self._audio_out = None
        self._video_widget = None
        self._duration_ms = int(float(self.record.get("duration_sec") or 0) * 1000)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 2)
        lay.setSpacing(6)

        self.media_box = QVBoxLayout()
        self.media_box.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self.media_box)

        self.thumb_lbl = QLabel()
        self.thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumb_lbl.setMinimumHeight(180)
        if self.thumb_path and os.path.isfile(self.thumb_path):
            pix = QPixmap(self.thumb_path)
            if not pix.isNull():
                self.thumb_lbl.setPixmap(pix.scaled(520, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self.thumb_lbl.setText(f"🎬 {os.path.basename(self.video_path)}")
        self.thumb_lbl.mousePressEvent = lambda _e: self._toggle_play()
        self.media_box.addWidget(self.thumb_lbl)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.play_btn = QPushButton("▶")
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(34, 30)
        self.play_btn.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.play_btn)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        ctrl.addWidget(self.slider, 1)

        self.loop_btn = QPushButton("🔁")
        self.loop_btn.setProperty("class", "mini-btn")
        self.loop_btn.setCheckable(True)
        self.loop_btn.setChecked(True)
        self.loop_btn.setFixedWidth(32)
        ctrl.addWidget(self.loop_btn)
        lay.addLayout(ctrl)

        meta_parts = []
        w, h = self.record.get("width", 0), self.record.get("height", 0)
        if w and h:
            meta_parts.append(f"{w}×{h}")
        if self.record.get("fps"):
            meta_parts.append(f"{self.record['fps']} FPS")
        if self.record.get("duration_sec"):
            meta_parts.append(f"{self.record['duration_sec']}s")
        if self.record.get("model_name"):
            meta_parts.append(str(self.record["model_name"]))
        if meta_parts:
            ml = QLabel(" • ".join(meta_parts))
            ml.setProperty("role", "model-meta")
            lay.addWidget(ml)

        row = QHBoxLayout()
        row.setSpacing(6)
        b_st = QPushButton(i18n.tr("chat.studio_open_video", "Video Studio'da Aç"))
        b_st.setProperty("class", "primary-btn")
        b_st.clicked.connect(self.open_studio.emit)
        b_save = QPushButton(i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"))
        b_save.setProperty("class", "mini-btn")
        b_save.clicked.connect(lambda: _save_file_copy(self, self.video_path, i18n.tr("chat.studio_btn_save_as", "Farklı Kaydet"), "Video (*.mp4 *.webm *.gif)"))
        b_dir = QPushButton(i18n.tr("chat.studio_btn_folder", "Klasör"))
        b_dir.setProperty("class", "mini-btn")
        b_dir.clicked.connect(lambda: _open_in_file_manager(self.video_path))
        for b in (b_st, b_save, b_dir):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

    def _ensure_player(self) -> bool:
        if self._player is not None:
            return True
        if not HAS_VIDEO or not self.video_path or not os.path.isfile(self.video_path):
            return False
        self._video_widget = QVideoWidget(self)
        self._video_widget.setMinimumSize(460, 270)
        self._video_widget.setMaximumHeight(340)
        self._video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.thumb_lbl.setVisible(False)
        self.media_box.addWidget(self._video_widget)

        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(0.85)
        self._player.setAudioOutput(self._audio_out)
        self._player.setVideoOutput(self._video_widget)
        self._player.setSource(QUrl.fromLocalFile(self.video_path))
        self._player.positionChanged.connect(self._on_pos)
        self._player.durationChanged.connect(self._on_dur)
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        return True

    def _toggle_play(self):
        if not self.video_path or not os.path.isfile(self.video_path):
            return
        if not self._ensure_player():
            try:
                subprocess.Popen(["xdg-open", self.video_path], start_new_session=True)
            except Exception:
                pass
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _on_slider_moved(self, val: int):
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((val / 1000.0) * self._duration_ms))

    def _on_dur(self, dur_ms: int):
        if dur_ms > 0:
            self._duration_ms = dur_ms

    def _on_pos(self, pos_ms: int):
        if self._duration_ms > 0 and not self.slider.isSliderDown():
            self.slider.setValue(int((pos_ms / float(self._duration_ms)) * 1000))

    def _on_state(self, state):
        self.play_btn.setText("⏸" if state == QMediaPlayer.PlaybackState.PlayingState else "▶")

    def _on_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.loop_btn.isChecked() and self._player:
            self._player.setPosition(0)
            self._player.play()

    def stop_media(self):
        if self._player:
            try:
                self._player.stop()
            except Exception:
                pass


class InlineStudioTaskCard(QFrame):
    """
    Sohbet içinde Görsel / Müzik / Video üretimi için onay, VRAM uyarısı,
    canlı ilerleme ve yerleşik medya önizleme kartı.
    """
    approved = pyqtSignal(object, bool)            # (card, temp_unload_llm)
    rejected = pyqtSignal(object)                  # (card,)
    cancel_requested = pyqtSignal(object)          # (card,)
    open_in_studio_requested = pyqtSignal(str, dict)  # (category, record_or_plan)
    send_to_video_i2v_requested = pyqtSignal(str)  # (image_path,)

    def __init__(
        self,
        plan: dict,
        tool_call_id: str = "",
        llm_loaded: bool = False,
        replay_record: dict = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.plan = dict(plan or {})
        self.category = self.plan.get("category", "photo")
        self.tool_call_id = tool_call_id
        self.llm_loaded = bool(llm_loaded)
        self.replay_record = dict(replay_record) if isinstance(replay_record, dict) else None
        self._result_records = []
        self._media_widgets = []
        self._init_ui()

        if self.replay_record:
            self._show_completed_replay(self.replay_record)

    def _cat_title(self) -> str:
        if self.category == "photo":
            return i18n.tr("chat.studio_plan_photo", "🎨 GÖRSEL STUDIO ÜRETİM PLANI")
        if self.category == "music":
            return i18n.tr("chat.studio_plan_music", "🎵 MÜZİK STUDIO ÜRETİM PLANI")
        return i18n.tr("chat.studio_plan_video", "🎬 VİDEO STUDIO ÜRETİM PLANI")

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)

        # Üst başlık + durum rozeti
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.title_lbl = QLabel(self._cat_title())
        self.title_lbl.setProperty("role", "section-title")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()

        self.status_badge = QLabel(i18n.tr("chat.studio_status_pending", "Onay Bekleniyor"))
        self.status_badge.setProperty("class", "badge")
        hdr.addWidget(self.status_badge)
        layout.addLayout(hdr)

        # Seçili model & ayar özeti
        summary = self.plan.get("summary") or ""
        if summary:
            self.summary_lbl = QLabel(summary)
            self.summary_lbl.setWordWrap(True)
            self.summary_lbl.setMinimumWidth(0)
            self.summary_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.summary_lbl.setProperty("role", "model-meta")
            layout.addWidget(self.summary_lbl)

        # Prompt önizlemesi
        prompt_txt = (self.plan.get("params") or {}).get("prompt") or ""
        if prompt_txt:
            p_lbl = QLabel(prompt_txt)
            p_lbl.setWordWrap(True)
            p_lbl.setMinimumWidth(0)
            p_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            p_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            p_lbl.setProperty("role", "chat-body")
            layout.addWidget(p_lbl)

        # VRAM / Bellek durum kutusu
        vram = self.plan.get("vram") or {}
        self.vram_box = QFrame()
        self.vram_box.setProperty("class", "settings-group")
        vb_l = QVBoxLayout(self.vram_box)
        vb_l.setContentsMargins(8, 6, 8, 6)
        vb_l.setSpacing(4)

        if vram.get("total_gb", 0) > 0:
            v_info = i18n.tr(
                "chat.studio_vram_info",
                gpu=vram.get("gpu_name", "GPU"),
                est=f"{vram.get('est_gb', 0):.1f}",
                free=f"{vram.get('free_gb', 0):.1f}",
                total=f"{vram.get('total_gb', 0):.1f}",
            )
            vl = QLabel(v_info)
            vl.setWordWrap(True)
            vl.setMinimumWidth(0)
            vl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            vl.setProperty("role", "model-meta")
            vb_l.addWidget(vl)

        if vram.get("warning"):
            w_lbl = QLabel(f"⚠ {vram['warning']}")
            w_lbl.setWordWrap(True)
            w_lbl.setMinimumWidth(0)
            w_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            w_lbl.setStyleSheet("color: #f59e0b; font-weight: 600;")
            vb_l.addWidget(w_lbl)

        self.chk_temp_unload = QCheckBox(
            i18n.tr("chat.studio_temp_unload_llm", "Üretim sırasında yüklü dil modelini (LLM) geçici boşalt, bitince geri yükle")
        )
        self.chk_temp_unload.setChecked(bool(vram.get("suggest_temp_unload_llm", False)))
        self.chk_temp_unload.setVisible(self.llm_loaded)
        vb_l.addWidget(self.chk_temp_unload)

        self.vram_box.setVisible(bool(vram.get("total_gb", 0) > 0 or vram.get("warning") or self.llm_loaded))
        layout.addWidget(self.vram_box)

        # Onay butonları
        self.approval_row_w = QWidget()
        ar = QHBoxLayout(self.approval_row_w)
        ar.setContentsMargins(0, 0, 0, 0)
        ar.setSpacing(6)

        self.approve_btn = QPushButton(i18n.tr("chat.studio_btn_approve", "Onayla & Üret ▶"))
        self.approve_btn.setProperty("class", "primary-btn")
        self.approve_btn.clicked.connect(self._on_approve)

        self.reject_btn = QPushButton(i18n.tr("chat.studio_btn_reject", "İptal ✖"))
        self.reject_btn.clicked.connect(self._on_reject)

        self.edit_studio_btn = QPushButton(i18n.tr("chat.studio_btn_open_edit", "Stüdyoda Düzenle ↗"))
        self.edit_studio_btn.setProperty("class", "mini-btn")
        self.edit_studio_btn.clicked.connect(lambda: self.open_in_studio_requested.emit(self.category, {"plan": self.plan}))

        ar.addWidget(self.approve_btn)
        ar.addWidget(self.reject_btn)
        ar.addStretch()
        ar.addWidget(self.edit_studio_btn)
        layout.addWidget(self.approval_row_w)

        # Canlı ilerleme bölümü
        self.progress_wrap = QWidget()
        self.progress_wrap.setVisible(False)
        pl = QVBoxLayout(self.progress_wrap)
        pl.setContentsMargins(0, 2, 0, 2)
        pl.setSpacing(6)

        p_top = QHBoxLayout()
        self.stage_lbl = QLabel(i18n.tr("chat.studio_status_running", "Üretiliyor..."))
        self.stage_lbl.setWordWrap(True)
        self.stage_lbl.setMinimumWidth(0)
        self.stage_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.stage_lbl.setProperty("role", "model-meta")
        p_top.addWidget(self.stage_lbl, 1)

        self.log_toggle_btn = QPushButton(i18n.tr("chat.studio_btn_logs", "Loglar ▾"))
        self.log_toggle_btn.setProperty("class", "mini-btn")
        self.log_toggle_btn.setCheckable(True)
        self.log_toggle_btn.toggled.connect(lambda c: self.log_box.setVisible(c))
        p_top.addWidget(self.log_toggle_btn)

        self.stop_btn = QPushButton(i18n.tr("chat.btn_stop", "Durdur"))
        self.stop_btn.setProperty("class", "mini-btn")
        self.stop_btn.clicked.connect(lambda: self.cancel_requested.emit(self))
        p_top.addWidget(self.stop_btn)
        pl.addLayout(p_top)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(16)
        self.progress_bar.setMinimumWidth(0)
        pl.addWidget(self.progress_bar)

        self.live_preview_lbl = QLabel()
        self.live_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.live_preview_lbl.setVisible(False)
        pl.addWidget(self.live_preview_lbl)

        self.log_box = QTextEdit()
        self.log_box.setObjectName("TerminalBox")
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumWidth(0)
        self.log_box.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.log_box.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.log_box.setFixedHeight(110)
        self.log_box.setVisible(False)
        pl.addWidget(self.log_box)
        layout.addWidget(self.progress_wrap)

        # Üretilen sonuç medya alanı
        self.result_slot = QVBoxLayout()
        self.result_slot.setContentsMargins(0, 0, 0, 0)
        self.result_slot.setSpacing(8)
        layout.addLayout(self.result_slot)

    def _on_approve(self):
        self.approval_row_w.setVisible(False)
        self.vram_box.setVisible(False)
        self.progress_wrap.setVisible(True)
        self.status_badge.setText(i18n.tr("chat.studio_status_running", "Üretiliyor..."))
        self.approved.emit(self, self.chk_temp_unload.isChecked())

    def _on_reject(self):
        self.approval_row_w.setVisible(False)
        self.vram_box.setVisible(False)
        self.status_badge.setText(i18n.tr("chat.studio_status_cancelled", "İptal Edildi"))
        self.rejected.emit(self)

    def set_stage_status(self, pct: int, msg: str):
        self.progress_bar.setValue(max(0, min(100, int(pct))))
        self.stage_lbl.setText(msg)

    def append_log(self, line: str):
        self.log_box.append(translate_log_text(line))

    def set_live_preview(self, image_path: str):
        if image_path and os.path.isfile(image_path):
            pix = QPixmap(image_path)
            if not pix.isNull():
                self.live_preview_lbl.setVisible(True)
                self.live_preview_lbl.setPixmap(
                    pix.scaled(360, 280, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )

    def add_result_record(self, rec: dict):
        self._result_records.append(dict(rec))
        self.live_preview_lbl.setVisible(False)
        if self.category == "photo":
            w = _InlineImagePreview(rec, parent=self)
            w.open_studio.connect(lambda r=dict(rec): self.open_in_studio_requested.emit("photo", r))
            w.send_to_video.connect(self.send_to_video_i2v_requested.emit)
        elif self.category == "music":
            w = _InlineAudioPreview(rec, parent=self)
            w.open_studio.connect(lambda r=dict(rec): self.open_in_studio_requested.emit("music", r))
        else:
            w = _InlineVideoPreview(rec, parent=self)
            w.open_studio.connect(lambda r=dict(rec): self.open_in_studio_requested.emit("video", r))
        self._media_widgets.append(w)
        self.result_slot.addWidget(w)

    def mark_finished(self, ok: bool, msg: str):
        self.stop_btn.setVisible(False)
        self.live_preview_lbl.setVisible(False)
        if ok:
            self.progress_bar.setValue(100)
            self.progress_wrap.setVisible(False)
            self.status_badge.setText(i18n.tr("chat.studio_status_done", "Tamamlandı ✓"))
            self.status_badge.setProperty("class", "badge-live")
        else:
            self.status_badge.setText(i18n.tr("chat.studio_status_failed", "Hata / Durduruldu"))
            self.stage_lbl.setText(msg)
            self.log_box.setVisible(True)
            self.log_toggle_btn.setChecked(True)
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

    def _show_completed_replay(self, rec: dict):
        self.approval_row_w.setVisible(False)
        self.vram_box.setVisible(False)
        self.progress_wrap.setVisible(False)
        self.status_badge.setText(i18n.tr("chat.studio_status_done", "Tamamlandı ✓"))
        self.status_badge.setProperty("class", "badge-live")
        self.add_result_record(rec)

    def get_result_records(self) -> list:
        return list(self._result_records)

    def stop_all_media(self):
        for w in self._media_widgets:
            if hasattr(w, "stop_media"):
                w.stop_media()
