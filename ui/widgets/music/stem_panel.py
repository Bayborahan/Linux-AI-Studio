import os
import shutil
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QSlider, QProgressBar, QTabWidget, QFileDialog,
    QComboBox, QScrollArea, QSizePolicy
)
from PyQt6.QtGui import QPainter, QColor, QPen, QFont, QFontMetrics
from PyQt6.QtCore import Qt, QRectF, pyqtSignal, pyqtSlot
from core.i18n import i18n
from core.music.stem_midi import (
    get_stem_defs,
    load_cached_stem_bundle,
    StemMidiExtractionWorker,
)
from ui.widgets.music.icons import load_svg_icon


class MiniStemWaveform(QWidget):
    """Tek bir enstrüman kanalı için ince, renkli, tıklanabilir dalga formu."""
    seek_requested = pyqtSignal(float)

    def __init__(self, peaks: list, color_hex: str, parent=None):
        super().__init__(parent)
        self.setFixedHeight(26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.peaks = list(peaks or [0.15] * 140)
        self.color = QColor(color_hex)
        self.progress = 0.0
        self.muted = False

    def set_progress(self, ratio: float):
        self.progress = max(0.0, min(1.0, float(ratio)))
        self.update()

    def set_muted(self, muted: bool):
        self.muted = bool(muted)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            r = max(0.0, min(1.0, event.position().x() / max(1.0, float(self.width()))))
            self.seek_requested.emit(r)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w < 20 or h < 10:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(14, 17, 24, 140))
        p.drawRoundedRect(QRectF(0, 0, w, h), 5, 5)

        pad = 4.0
        uw = max(10.0, w - 2 * pad)
        n_bars = max(36, min(len(self.peaks), int(uw / 3.0)))
        step = uw / float(n_bars)
        bw = max(1.2, min(2.0, step * 0.58))
        mid = h / 2.0
        max_h = mid - 3.0

        col_on = QColor(self.color)
        col_dim = QColor(self.color)
        col_dim.setAlpha(60 if self.muted else 115)
        if self.muted:
            col_on.setAlpha(75)

        src_n = len(self.peaks)
        for i in range(n_bars):
            amp = self.peaks[min(src_n - 1, int((i / float(n_bars)) * src_n))]
            bh = max(1.8, amp * max_h)
            ratio = (i + 0.5) / float(n_bars)
            p.setBrush(col_on if ratio <= self.progress else col_dim)
            x = pad + i * step
            p.drawRoundedRect(QRectF(x, mid - bh, bw, bh * 2.0), bw * 0.4, bw * 0.4)

        if self.progress > 0.0:
            px = pad + self.progress * uw
            p.setPen(QPen(QColor("#ffffff"), 1.2))
            p.drawLine(int(px), 2, int(px), h - 2)
        p.end()


class PianoRollWidget(QWidget):
    """Geniş, zoom destekli, çakışmasız akor şeritli DAW Piano Roll."""
    seek_requested = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(248)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.notes = []
        self.chords = []
        self.duration_sec = 1.0
        self.progress = 0.0
        self._min_p = 36
        self._max_p = 84

    def set_data(self, notes: list, chords: list, duration_sec: float):
        self.notes = list(notes or [])
        self.chords = list(chords or [])
        self.duration_sec = max(1.0, float(duration_sec or 1.0))
        if self.notes:
            ps = [int(n["pitch"]) for n in self.notes]
            self._min_p = max(24, min(ps) - 3)
            self._max_p = min(104, max(ps) + 3)
            if (self._max_p - self._min_p) < 20:
                self._max_p = min(104, self._min_p + 20)
        self.update()

    def set_progress(self, ratio: float):
        self.progress = max(0.0, min(1.0, float(ratio)))
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            key_w = 38.0
            r = max(0.0, min(1.0, (event.position().x() - key_w) / max(1.0, self.width() - key_w - 6.0)))
            self.seek_requested.emit(r)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#10131a"))
        p.drawRoundedRect(QRectF(0, 0, w, h), 6, 6)

        chord_h = 24.0
        key_w = 38.0
        grid_x = key_w
        grid_y = chord_h
        grid_w = max(20.0, w - key_w - 6.0)
        grid_h = max(20.0, h - chord_h - 4.0)

        # Üst Akor Şeridi (çakışmayı önleyen akıllı piksel mesafesi!)
        p.setBrush(QColor("#171c26"))
        p.drawRoundedRect(QRectF(0, 0, w, chord_h), 5, 5)
        f_ch = QFont(); f_ch.setPointSize(8); f_ch.setBold(True)
        p.setFont(f_ch)
        fm_ch = QFontMetrics(f_ch)
        last_lbl_right = -999.0
        for ch in self.chords:
            cx = grid_x + (float(ch["time"]) / self.duration_sec) * grid_w
            if grid_x <= cx <= w - 16:
                p.setPen(QPen(QColor("#2a3245"), 1))
                p.drawLine(int(cx), int(chord_h), int(cx), h - 2)
                lbl_s = str(ch["label"])
                tw = fm_ch.horizontalAdvance(lbl_s) + 12
                if cx >= last_lbl_right + 6:
                    p.setPen(QPen(QColor("#475569"), 1))
                    p.drawLine(int(cx), 2, int(cx), int(chord_h))
                    p.setPen(QColor("#c084fc"))
                    p.drawText(QRectF(cx + 4, 1, tw, chord_h - 2), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, lbl_s)
                    last_lbl_right = cx + tw

        # Piyano tuş ekseni & yatay ızgara
        span_p = max(1, self._max_p - self._min_p + 1)
        row_h = grid_h / float(span_p)
        black_mod = {1, 3, 6, 8, 10}
        f_k = QFont(); f_k.setPointSize(7); f_k.setBold(True)
        p.setFont(f_k)

        for mp in range(self._min_p, self._max_p + 1):
            ry = grid_y + (self._max_p - mp) * row_h
            is_blk = (mp % 12) in black_mod
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#141822") if is_blk else QColor("#1b2130"))
            p.drawRect(QRectF(grid_x, ry, grid_w, row_h))

            p.setBrush(QColor("#1e293b") if is_blk else QColor("#cbd5e1"))
            p.drawRect(QRectF(2, ry, key_w - 4, max(1.4, row_h - 0.6)))
            if mp % 12 == 0:
                octave = (mp // 12) - 1
                p.setPen(QColor("#0f172a"))
                p.drawText(QRectF(4, ry - 2, key_w - 6, max(11.0, row_h + 4)), Qt.AlignmentFlag.AlignVCenter, f"C{octave}")
                p.setPen(QPen(QColor(255, 255, 255, 32), 1))
                p.drawLine(int(grid_x), int(ry + row_h), int(w - 4), int(ry + row_h))

        # Notalar (Melodi = mor, Bas = mavi, aktif çalan nota = parlak sarı)
        cur_sec = self.progress * self.duration_sec
        for nt in self.notes:
            mp = int(nt["pitch"])
            if mp < self._min_p or mp > self._max_p:
                continue
            x1 = grid_x + (float(nt["start"]) / self.duration_sec) * grid_w
            x2 = grid_x + (float(nt["end"]) / self.duration_sec) * grid_w
            nw = max(4.0, x2 - x1)
            ry = grid_y + (self._max_p - mp) * row_h
            is_hit = (float(nt["start"]) <= cur_sec <= float(nt["end"]))
            is_bass = (nt.get("layer") == "bass")
            base_c = QColor("#fde047") if is_hit else QColor("#38bdf8" if is_bass else "#a855f7")
            p.setPen(QPen(QColor("#ffffff"), 1.0) if is_hit else Qt.PenStyle.NoPen)
            p.setBrush(base_c)
            p.drawRoundedRect(QRectF(x1, ry + 0.5, nw, max(3.5, row_h - 1.2)), 2.5, 2.5)

        if not self.notes:
            p.setPen(QColor("#64748b"))
            p.drawText(QRectF(grid_x, grid_y, grid_w, grid_h), Qt.AlignmentFlag.AlignCenter, i18n.pick("MIDI notası çıkarılmadı", "No MIDI notes extracted"))

        px = grid_x + self.progress * grid_w
        p.setPen(QPen(QColor("#ffffff"), 1.6))
        p.drawLine(int(px), int(grid_y), int(px), h - 2)
        p.end()


class StemChannelRow(QFrame):
    """Kompakt tek enstrüman kanalı satırı: İsim + S + M + Gain + Mini Dalga Formu + WAV + Ref."""
    mix_changed = pyqtSignal()
    seek_requested = pyqtSignal(float)
    use_as_ref_requested = pyqtSignal(str)

    def __init__(self, stem_info: dict, parent=None):
        super().__init__(parent)
        self.setProperty("class", "bundle-file-row")
        self.setFixedHeight(38)
        self.info = dict(stem_info)
        self.key = stem_info["key"]

        row = QHBoxLayout(self)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(6)

        dot = QLabel("●")
        dot.setStyleSheet(f"color: {stem_info.get('color', '#38bdf8')}; font-size: 12px;")
        row.addWidget(dot)

        self.name_lbl = QLabel(i18n.pick(stem_info.get("label_tr", self.key), stem_info.get("label_en", self.key)))
        self.name_lbl.setProperty("role", "meter-device-name")
        self.name_lbl.setFixedWidth(124)
        row.addWidget(self.name_lbl)

        self.solo_btn = QPushButton("S")
        self.solo_btn.setProperty("class", "mini-btn")
        self.solo_btn.setCheckable(True)
        self.solo_btn.setFixedSize(24, 24)
        self.solo_btn.setToolTip(i18n.pick("Yalnızca bu kanalı dinle (Solo)", "Solo this stem"))
        self.solo_btn.toggled.connect(self._on_sm_changed)
        row.addWidget(self.solo_btn)

        self.mute_btn = QPushButton("M")
        self.mute_btn.setProperty("class", "mini-btn")
        self.mute_btn.setCheckable(True)
        self.mute_btn.setFixedSize(24, 24)
        self.mute_btn.setToolTip(i18n.pick("Bu kanalı sustur (Mute)", "Mute this stem"))
        self.mute_btn.toggled.connect(self._on_sm_changed)
        row.addWidget(self.mute_btn)

        self.gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.gain_slider.setRange(0, 150)
        self.gain_slider.setValue(100)
        self.gain_slider.setFixedWidth(68)
        self.gain_slider.setToolTip(i18n.pick("Kanal Ses Seviyesi (%0–150)", "Stem Gain (0–150%)"))
        self.gain_slider.valueChanged.connect(lambda _v: self.mix_changed.emit())
        row.addWidget(self.gain_slider)

        self.wf = MiniStemWaveform(stem_info.get("peaks"), stem_info.get("color", "#38bdf8"), parent=self)
        self.wf.seek_requested.connect(self.seek_requested.emit)
        row.addWidget(self.wf, 1)

        self.b_wav = QPushButton()
        b_wav = self.b_wav
        b_wav.setProperty("class", "music-icon-btn")
        b_wav.setFixedSize(24, 24)
        b_wav.setIcon(load_svg_icon("music_download.svg", "#3fb950", 13))
        b_wav.setToolTip(i18n.pick("Bu kanalı WAV olarak kaydet", "Save this stem as WAV"))
        b_wav.clicked.connect(self._save_stem_wav)
        row.addWidget(b_wav)

        self.b_ref = QPushButton()
        b_ref = self.b_ref
        b_ref.setProperty("class", "music-icon-btn")
        b_ref.setFixedSize(24, 24)
        b_ref.setIcon(load_svg_icon("music_ref.svg", "#38bdf8", 13))
        b_ref.setToolTip(i18n.pick("Bu kanalı Cover/Extend Referans Sesi yap", "Use this stem as Reference Audio"))
        b_ref.clicked.connect(lambda: self.use_as_ref_requested.emit(self.info["path"]))
        row.addWidget(b_ref)

    def retranslate_ui(self):
        self.name_lbl.setText(i18n.pick(self.info.get("label_tr", self.key), self.info.get("label_en", self.key)))
        self.solo_btn.setToolTip(i18n.pick("Yalnızca bu kanalı dinle (Solo)", "Solo this stem"))
        self.mute_btn.setToolTip(i18n.pick("Bu kanalı sustur (Mute)", "Mute this stem"))
        self.gain_slider.setToolTip(i18n.pick("Kanal Ses Seviyesi (%0–150)", "Stem Gain (0–150%)"))
        self.b_wav.setToolTip(i18n.pick("Bu kanalı WAV olarak kaydet", "Save this stem as WAV"))
        self.b_ref.setToolTip(i18n.pick("Bu kanalı Cover/Extend Referans Sesi yap", "Use this stem as Reference Audio"))

    def _on_sm_changed(self):
        self.solo_btn.setStyleSheet("background-color: #ca8a04; color: #ffffff; font-weight: 700;" if self.solo_btn.isChecked() else "")
        self.mute_btn.setStyleSheet("background-color: #dc2626; color: #ffffff; font-weight: 700;" if self.mute_btn.isChecked() else "")
        self.wf.set_muted(self.mute_btn.isChecked())
        self.mix_changed.emit()

    def get_state(self) -> dict:
        return {
            "gain": self.gain_slider.value() / 100.0,
            "mute": self.mute_btn.isChecked(),
            "solo": self.solo_btn.isChecked(),
        }

    def set_progress(self, ratio: float):
        self.wf.set_progress(ratio)

    def _save_stem_wav(self):
        src = self.info.get("path", "")
        if not src or not os.path.isfile(src):
            return
        dst, _ = QFileDialog.getSaveFileName(
            self,
            i18n.pick("Kanalı WAV Kaydet", "Save Stem as WAV"),
            os.path.expanduser(f"~/Music/{self.key}_stem.wav"),
            "WAV Audio (*.wav)",
        )
        if dst:
            if not dst.lower().endswith(".wav"):
                dst += ".wav"
            shutil.copy2(src, dst)


class TrackStemMidiDrawer(QFrame):
    """Parça kartının içine aşağı doğru açılan 2 sekmeli (4/6 Stem + Zoomlu MIDI Piano Roll) DAW çekmecesi."""
    mix_state_changed = pyqtSignal(str, dict, dict)
    seek_requested = pyqtSignal(str, float)
    use_as_ref_requested = pyqtSignal(str)
    bounce_mix_requested = pyqtSignal(str, dict, dict)

    def __init__(self, track: dict, parent=None):
        super().__init__(parent)
        self.setProperty("class", "settings-group")
        self.track = dict(track)
        self.track_id = track["id"]
        self.bundle = {}
        self._worker = None
        self._stem_rows = {}
        self._zoom_factor = 1
        self._zoom_btns = {}
        self._init_ui()

    def _init_ui(self):
        vl = QVBoxLayout(self)
        vl.setContentsMargins(8, 7, 8, 7)
        vl.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.badge_lbl = QLabel(i18n.pick("🎚 Enstrüman Kanalları & MIDI Ayrıştırma", "🎚 Instrument Stems & MIDI"))
        self.badge_lbl.setProperty("role", "section-title")
        top.addWidget(self.badge_lbl, 1)

        self.mode_combo = QComboBox()
        self.mode_combo.setFixedWidth(104)
        self.mode_combo.addItem(i18n.pick("6 Kanal (Pro)", "6 Stems (Pro)"), 6)
        self.mode_combo.addItem(i18n.pick("4 Kanal (Hızlı)", "4 Stems (Fast)"), 4)
        self.mode_combo.setToolTip(i18n.pick("4 Stem: Vokal, Davul, Bas, Enstrüman\n6 Stem: Vokal, Kick, Snare/Zil, Bas, Piyano/Akor, Synth/Gitar", "Choose 4-Stem or 6-Stem separation"))
        top.addWidget(self.mode_combo)

        self.run_btn = QPushButton(i18n.pick("Ayrıştır", "Separate"))
        self.run_btn.setProperty("class", "primary-btn")
        self.run_btn.setIcon(load_svg_icon("music_stems.svg", "#ffffff", 13))
        self.run_btn.clicked.connect(self.start_extraction)
        top.addWidget(self.run_btn)

        self.bounce_btn = QPushButton(i18n.pick("Miksi Kaydet", "Bounce Mix"))
        self.bounce_btn.setProperty("class", "mini-btn")
        self.bounce_btn.setIcon(load_svg_icon("photo_save.svg", "#3fb950", 13))
        self.bounce_btn.setToolTip(i18n.pick("Geçerli Solo/Mute/Ses dengesini yeni parça olarak kütüphaneye ekle", "Bounce current Solo/Mute mix as a new track"))
        self.bounce_btn.setVisible(False)
        self.bounce_btn.clicked.connect(lambda: self.bounce_mix_requested.emit(self.track_id, self.bundle.get("stems") or {}, self.collect_mix_state()))
        top.addWidget(self.bounce_btn)
        vl.addLayout(top)

        self.pbar = QProgressBar()
        self.pbar.setProperty("class", "load-progress-bar")
        self.pbar.setRange(0, 100)
        self.pbar.setFixedHeight(16)
        self.pbar.setVisible(False)
        vl.addWidget(self.pbar)

        self.tabs = QTabWidget()
        self.tabs.setProperty("class", "drawer-tabs")
        self.tabs.setVisible(False)

        # Sekme 1: Enstrüman Kanalları (kompakt, boşluksuz)
        t_stems = QWidget()
        self.stems_layout = QVBoxLayout(t_stems)
        self.stems_layout.setContentsMargins(4, 6, 4, 4)
        self.stems_layout.setSpacing(5)
        self.stems_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tabs.addTab(t_stems, i18n.pick("Enstrüman Kanalları", "Instrument Stems"))

        # Sekme 2: Geniş & Zoomlu MIDI Piano Roll (&& ile alt çizgi hatası yok!)
        t_midi = QWidget()
        ml = QVBoxLayout(t_midi)
        ml.setContentsMargins(4, 6, 4, 4)
        ml.setSpacing(6)

        mbar = QHBoxLayout()
        mbar.setSpacing(5)
        self.midi_meta_lbl = QLabel("")
        self.midi_meta_lbl.setProperty("role", "model-meta")
        mbar.addWidget(self.midi_meta_lbl, 1)

        z_lbl = QLabel("Zoom:")
        z_lbl.setProperty("role", "model-meta")
        mbar.addWidget(z_lbl)
        for zf in (1, 2, 4):
            zb = QPushButton(f"{zf}x")
            zb.setProperty("class", "mini-btn")
            zb.setCheckable(True)
            zb.setChecked(zf == 1)
            zb.setFixedWidth(32)
            zb.clicked.connect(lambda _c, z=zf: self._set_piano_zoom(z))
            self._zoom_btns[zf] = zb
            mbar.addWidget(zb)

        self.save_mid_btn = QPushButton(".mid İndir")
        self.save_mid_btn.setProperty("class", "mini-btn")
        self.save_mid_btn.setIcon(load_svg_icon("music_download.svg", "#c084fc", 13))
        self.save_mid_btn.clicked.connect(self._export_midi)
        mbar.addWidget(self.save_mid_btn)

        self.save_abc_btn = QPushButton(".abc")
        self.save_abc_btn.setProperty("class", "mini-btn")
        self.save_abc_btn.clicked.connect(self._export_abc)
        mbar.addWidget(self.save_abc_btn)
        ml.addLayout(mbar)

        self.piano_scroll = QScrollArea()
        self.piano_scroll.setWidgetResizable(True)
        self.piano_scroll.setMinimumHeight(256)
        self.piano_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.piano_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.piano_roll = PianoRollWidget(self.piano_scroll)
        self.piano_roll.seek_requested.connect(lambda r: self.seek_requested.emit(self.track_id, r))
        self.piano_scroll.setWidget(self.piano_roll)
        ml.addWidget(self.piano_scroll, 1)
        self.tabs.addTab(t_midi, i18n.pick("MIDI && Piano Roll", "MIDI && Piano Roll"))

        vl.addWidget(self.tabs)

    def retranslate_ui(self):
        if self.mode_combo.count() >= 2:
            self.mode_combo.setItemText(0, i18n.tr("music.stems_mode_6", "6 Kanal (Pro)"))
            self.mode_combo.setItemText(1, i18n.tr("music.stems_mode_4", "4 Kanal (Hızlı)"))
        self.mode_combo.setToolTip(i18n.pick(
            "4 Stem: Vokal, Davul, Bas, Enstrüman\n6 Stem: Vokal, Kick, Snare/Zil, Bas, Piyano/Akor, Synth/Gitar",
            "4 Stems: Vocals, Drums, Bass, Other\n6 Stems: Vocals, Kick, Snare/Hats, Bass, Piano/Chords, Synth/Guitar"
        ))
        self.run_btn.setText(i18n.tr("music.stems_reseparate", "Yeniden Ayrıştır") if self.bundle else i18n.tr("music.stems_separate", "Ayrıştır"))
        self.bounce_btn.setText(i18n.tr("music.stems_bounce", "Miksi Kaydet"))
        self.bounce_btn.setToolTip(i18n.tr("music.stems_bounce_tip", "Geçerli miksi kütüphaneye ekle"))
        self.save_mid_btn.setText(i18n.tr("music.stems_midi_dl", ".mid İndir"))
        n_st = int((self.bundle or {}).get("num_stems") or len((self.bundle or {}).get("stems") or {}) or 0)
        st_lbl = i18n.tr("music.stems_tab", "Enstrüman Kanalları")
        self.tabs.setTabText(0, f"{st_lbl} ({n_st})" if n_st else st_lbl)
        self.tabs.setTabText(1, i18n.tr("music.midi_tab", "MIDI && Piano Roll"))
        if not self.bundle:
            self.badge_lbl.setText(i18n.tr("music.stems_title", "🎚 Enstrüman Kanalları & MIDI Ayrıştırma"))
        else:
            notes = self.bundle.get("notes") or []
            chords = self.bundle.get("chords") or []
            ch_prev = " → ".join(c["label"] for c in chords[:8]) if chords else "—"
            self.midi_meta_lbl.setText(i18n.pick(f"{len(notes)} nota  •  Akorlar: {ch_prev}", f"{len(notes)} notes  •  Chords: {ch_prev}"))
        for row in self._stem_rows.values():
            row.retranslate_ui()
        self.piano_roll.update()

    def _set_piano_zoom(self, factor: int):
        self._zoom_factor = max(1, int(factor))
        for zf, btn in self._zoom_btns.items():
            btn.blockSignals(True)
            btn.setChecked(zf == self._zoom_factor)
            btn.blockSignals(False)
        if self._zoom_factor == 1:
            self.piano_roll.setMinimumWidth(0)
        else:
            base_w = max(560, self.piano_scroll.viewport().width())
            self.piano_roll.setMinimumWidth(int(base_w * self._zoom_factor))
        self.piano_roll.update()

    def ensure_loaded_or_ready(self):
        if self.bundle:
            return
        cached = load_cached_stem_bundle(self.track_id, self.track.get("path", ""))
        if cached:
            n_st = int(cached.get("num_stems") or len(cached.get("stems") or {}))
            if (idx := self.mode_combo.findData(6 if n_st >= 6 else 4)) >= 0:
                self.mode_combo.setCurrentIndex(idx)
            self._apply_bundle(cached)

    def has_stems(self) -> bool:
        return bool(self.bundle and self.bundle.get("stems"))

    def collect_mix_state(self) -> dict:
        return {k: row.get_state() for k, row in self._stem_rows.items()}

    def set_progress(self, ratio: float):
        for row in self._stem_rows.values():
            row.set_progress(ratio)
        if hasattr(self, "piano_roll"):
            self.piano_roll.set_progress(ratio)

    def start_extraction(self):
        if self._worker and self._worker.isRunning():
            return
        n_st = int(self.mode_combo.currentData() or 6)
        self.run_btn.setEnabled(False)
        self.mode_combo.setEnabled(False)
        self.pbar.setVisible(True)
        self.pbar.setValue(5)
        self.pbar.setFormat(i18n.pick(f"{n_st}-Kanal ayrıştırma başlatılıyor...", f"Starting {n_st}-Stem separation..."))
        self._worker = StemMidiExtractionWorker(self.track, num_stems=n_st, parent=self)
        self._worker.progress.connect(self._on_prog, Qt.ConnectionType.QueuedConnection)
        self._worker.finished_bundle.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(int, str)
    def _on_prog(self, pct: int, msg: str):
        self.pbar.setValue(pct)
        self.pbar.setFormat(f"%{pct} • {msg}")

    @pyqtSlot(bool, str, dict)
    def _on_done(self, ok: bool, msg: str, bundle: dict):
        self.run_btn.setEnabled(True)
        self.mode_combo.setEnabled(True)
        self.pbar.setVisible(False)
        if not ok or not bundle:
            self.badge_lbl.setText(f"⚠ {msg}")
            return
        self._apply_bundle(bundle)

    def _apply_bundle(self, bundle: dict):
        self.bundle = dict(bundle)
        n_st = int(bundle.get("num_stems") or len(bundle.get("stems") or {}) or 4)
        self.run_btn.setText(i18n.pick("Yeniden Ayrıştır", "Re-Separate"))
        self.run_btn.setProperty("class", "mini-btn")
        self.run_btn.style().unpolish(self.run_btn); self.run_btn.style().polish(self.run_btn)
        self.bounce_btn.setVisible(True)
        self.tabs.setVisible(True)
        self.tabs.setTabText(0, i18n.pick(f"Enstrüman Kanalları ({n_st} Stem)", f"Instrument Stems ({n_st})"))
        self.badge_lbl.setText(f"✓ {bundle.get('stem_engine', f'{n_st}-Stem')}  •  {bundle.get('midi_engine', 'MIDI')}")

        while self.stems_layout.count():
            it = self.stems_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._stem_rows.clear()

        stems = bundle.get("stems") or {}
        for k, _, _, _ in get_stem_defs(n_st):
            sinfo = stems.get(k)
            if not sinfo:
                continue
            row = StemChannelRow(sinfo, parent=self)
            row.mix_changed.connect(self._on_any_mix_changed)
            row.seek_requested.connect(lambda r: self.seek_requested.emit(self.track_id, r))
            row.use_as_ref_requested.connect(self.use_as_ref_requested.emit)
            self._stem_rows[k] = row
            self.stems_layout.addWidget(row)

        notes = bundle.get("notes") or []
        chords = bundle.get("chords") or []
        dur = float(bundle.get("duration_sec") or self.track.get("duration_sec") or 1.0)
        self.piano_roll.set_data(notes, chords, dur)
        ch_preview = " → ".join(c["label"] for c in chords[:8]) if chords else "—"
        self.midi_meta_lbl.setText(f"{len(notes)} nota  •  Akorlar: {ch_preview}")
        self.save_mid_btn.setEnabled(bool(bundle.get("midi_path") and os.path.isfile(bundle["midi_path"])))
        self.save_abc_btn.setVisible(bool(bundle.get("abc_path") and os.path.isfile(bundle["abc_path"])))

    def _on_any_mix_changed(self):
        if self.has_stems():
            self.mix_state_changed.emit(self.track_id, self.bundle.get("stems") or {}, self.collect_mix_state())

    def _export_midi(self):
        src = self.bundle.get("midi_path", "")
        if not src or not os.path.isfile(src):
            return
        stem = Path(self.track.get("path", "track")).stem
        dst, _ = QFileDialog.getSaveFileName(self, "MIDI Kaydet", os.path.expanduser(f"~/Music/{stem}.mid"), "MIDI (*.mid)")
        if dst:
            if not dst.lower().endswith(".mid"):
                dst += ".mid"
            shutil.copy2(src, dst)

    def _export_abc(self):
        src = self.bundle.get("abc_path", "")
        if not src or not os.path.isfile(src):
            return
        stem = Path(self.track.get("path", "track")).stem
        dst, _ = QFileDialog.getSaveFileName(self, "ABC Nota Kaydet", os.path.expanduser(f"~/Music/{stem}.abc"), "ABC (*.abc)")
        if dst:
            if not dst.lower().endswith(".abc"):
                dst += ".abc"
            shutil.copy2(src, dst)
