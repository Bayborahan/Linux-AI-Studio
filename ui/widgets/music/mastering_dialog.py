import os
import time
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QSlider, QDoubleSpinBox, QCheckBox, QFrame, QComboBox, QMessageBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from core.i18n import i18n
from core.music.audio_utils import (
    process_audio_mastering,
    extract_waveform_and_duration,
    get_music_output_dir,
)
from ui.widgets.music.icons import load_svg_icon, fmt_mmss

MASTERING_PRESETS = [
    ("flat", "Flat / Reset", {"bass": 0, "mid": 0, "treble": 0, "stereo": 100, "reverb": 0, "speed": 100, "pitch": 0, "lufs": False}),
    ("club", "Club Master (-14 LUFS)", {"bass": 3, "mid": 0, "treble": 2, "stereo": 125, "reverb": 10, "speed": 100, "pitch": 0, "lufs": True}),
    ("warm", "Warm Analog", {"bass": 2, "mid": 1, "treble": -1, "stereo": 115, "reverb": 18, "speed": 100, "pitch": 0, "lufs": True}),
    ("bass", "Deep Bass Boost", {"bass": 6, "mid": -1, "treble": 1, "stereo": 110, "reverb": 8, "speed": 100, "pitch": 0, "lufs": True}),
    ("slowed", "Slowed + Reverb", {"bass": 2, "mid": 0, "treble": -2, "stereo": 135, "reverb": 55, "speed": 86, "pitch": -2, "lufs": True}),
    ("lofi", "Lo-Fi Radio", {"bass": -2, "mid": 3, "treble": -5, "stereo": 80, "reverb": 25, "speed": 96, "pitch": 0, "lufs": True}),
]


class _MasteringWorker(QThread):
    finished_master = pyqtSignal(bool, str, dict)

    def __init__(self, track: dict, params: dict, dst_path: str, parent=None):
        super().__init__(parent)
        self.track = dict(track)
        self.params = dict(params)
        self.dst_path = dst_path

    def run(self):
        ok, msg = process_audio_mastering(
            src_path=self.track["path"],
            dst_path=self.dst_path,
            metadata=self.track,
            **self.params,
        )
        if not ok:
            self.finished_master.emit(False, msg, {})
            return
        peaks, dur = extract_waveform_and_duration(self.dst_path)
        new_rec = dict(self.track)
        new_rec["id"] = f"mst_{int(time.time() * 1000)}"
        new_rec["title"] = f"{self.track.get('title', 'Parça')} (Master)"
        new_rec["path"] = os.path.abspath(self.dst_path)
        new_rec["peaks"] = peaks
        new_rec["duration_sec"] = dur
        new_rec["created"] = int(time.time())
        self.finished_master.emit(True, msg, new_rec)


class MusicMasteringDialog(QDialog):
    """Yıkıcı olmayan Stüdyo Mastering, 3-Bant EQ, Stereo, Reverb, Tempo ve Kırpma (Trim) penceresi."""
    track_created = pyqtSignal(dict)

    def __init__(self, track: dict, ab_bounds_sec: tuple = None, parent=None):
        super().__init__(parent)
        self.track = dict(track)
        self.dur_sec = max(1.0, float(track.get("duration_sec") or 0.0))
        self.ab_bounds_sec = ab_bounds_sec
        self._worker = None

        self.setWindowTitle(i18n.pick("Stüdyo Mastering, EQ & Kırpma", "Studio Mastering, EQ & Trim"))
        self.resize(560, 480)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        t_lbl = QLabel(f"🎚 {self.track.get('title', 'Parça')}  ({fmt_mmss(self.dur_sec)})")
        t_lbl.setProperty("role", "section-title")
        t_lbl.setWordWrap(True)
        hdr.addWidget(t_lbl, 1)
        root.addLayout(hdr)

        # 1) Hazır Mastering Profilleri
        pr_row = QHBoxLayout()
        pr_row.setSpacing(5)
        for pid, plbl, pvals in MASTERING_PRESETS:
            b = QPushButton(plbl)
            b.setProperty("class", "quick-filter-pill")
            b.clicked.connect(lambda _c, pv=pvals: self._apply_preset(pv))
            pr_row.addWidget(b)
        root.addLayout(pr_row)

        # 2) Kırpma (Trim) & Fade-In / Fade-Out
        trim_box = QFrame()
        trim_box.setProperty("class", "settings-group")
        tg = QGridLayout(trim_box)
        tg.setHorizontalSpacing(10)
        tg.setVerticalSpacing(6)

        init_s = float(self.ab_bounds_sec[0]) if self.ab_bounds_sec else 0.0
        init_e = float(self.ab_bounds_sec[1]) if self.ab_bounds_sec else self.dur_sec

        self.trim_start_spin = QDoubleSpinBox()
        self.trim_start_spin.setRange(0.0, max(0.0, self.dur_sec - 0.5))
        self.trim_start_spin.setDecimals(1); self.trim_start_spin.setSuffix(" sn")
        self.trim_start_spin.setValue(init_s)

        self.trim_end_spin = QDoubleSpinBox()
        self.trim_end_spin.setRange(0.5, max(1.0, self.dur_sec))
        self.trim_end_spin.setDecimals(1); self.trim_end_spin.setSuffix(" sn")
        self.trim_end_spin.setValue(min(self.dur_sec, init_e))

        self.fade_in_spin = QDoubleSpinBox()
        self.fade_in_spin.setRange(0.0, 15.0); self.fade_in_spin.setSingleStep(0.5); self.fade_in_spin.setSuffix(" sn")

        self.fade_out_spin = QDoubleSpinBox()
        self.fade_out_spin.setRange(0.0, 15.0); self.fade_out_spin.setSingleStep(0.5); self.fade_out_spin.setSuffix(" sn")

        tg.addWidget(QLabel(i18n.pick("Başlangıç (Trim):", "Trim Start:")), 0, 0)
        tg.addWidget(self.trim_start_spin, 0, 1)
        tg.addWidget(QLabel(i18n.pick("Bitiş (Trim):", "Trim End:")), 0, 2)
        tg.addWidget(self.trim_end_spin, 0, 3)
        tg.addWidget(QLabel("Fade-In:"), 1, 0)
        tg.addWidget(self.fade_in_spin, 1, 1)
        tg.addWidget(QLabel("Fade-Out:"), 1, 2)
        tg.addWidget(self.fade_out_spin, 1, 3)
        root.addWidget(trim_box)

        # 3) 3-Bant EQ + Stereo + Reverb + Hız
        dsp_box = QFrame()
        dsp_box.setProperty("class", "settings-group")
        dg = QGridLayout(dsp_box)
        dg.setHorizontalSpacing(10)
        dg.setVerticalSpacing(7)

        self._sliders = {}
        self._val_lbls = {}
        specs = [
            ("bass", i18n.pick("Bas (100 Hz):", "Bass (100 Hz):"), -12, 12, 0, " dB"),
            ("mid", i18n.pick("Orta (1 kHz):", "Mid (1 kHz):"), -12, 12, 0, " dB"),
            ("treble", i18n.pick("Tiz (8 kHz):", "Treble (8 kHz):"), -12, 12, 0, " dB"),
            ("stereo", i18n.pick("Stereo Genişlik:", "Stereo Width:"), 50, 200, 100, "%"),
            ("reverb", i18n.pick("Warm Reverb:", "Warm Reverb:"), 0, 100, 0, "%"),
            ("speed", i18n.pick("Tempo / Hız:", "Speed / Tempo:"), 70, 140, 100, "%"),
            ("pitch", i18n.pick("Ton (Pitch Shift):", "Pitch Shift:"), -12, 12, 0, " st"),
        ]
        for row_i, (k, lbl, mn, mx, dv, suf) in enumerate(specs):
            dg.addWidget(QLabel(lbl), row_i, 0)
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(mn, mx)
            sl.setValue(dv)
            vl = QLabel(f"{dv}{suf}")
            vl.setFixedWidth(48)
            vl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sl.valueChanged.connect(lambda v, lb=vl, sf=suf: lb.setText(f"{v}{sf}"))
            dg.addWidget(sl, row_i, 1)
            dg.addWidget(vl, row_i, 2)
            self._sliders[k] = sl
            self._val_lbls[k] = vl

        self.lufs_chk = QCheckBox(i18n.pick("Stüdyo Ses Seviyesi Dengeleme (-14 LUFS Loudness Normalize)", "Studio Loudness Normalize (-14 LUFS)"))
        self.lufs_chk.setChecked(True)
        dg.addWidget(self.lufs_chk, len(specs), 0, 1, 3)

        fmt_row = QHBoxLayout()
        fmt_row.addWidget(QLabel(i18n.pick("Çıktı Formatı:", "Output Format:")))
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem(i18n.pick("WAV (Kayıpsız Stüdyo)", "WAV (Lossless Studio)"), "wav")
        self.fmt_combo.addItem("MP3 (320 kbps)", "mp3")
        self.fmt_combo.addItem(i18n.pick("FLAC (Kayıpsız Sıkıştırılmış)", "FLAC (Lossless Compressed)"), "flac")
        fmt_row.addWidget(self.fmt_combo, 1)
        dg.addLayout(fmt_row, len(specs) + 1, 0, 1, 3)
        root.addWidget(dsp_box)

        self.status_lbl = QLabel(i18n.pick("Orijinal dosya korunur; işlenen sürüm kütüphaneye yeni parça olarak eklenir.", "Original file is preserved; processed version is added as a new track."))
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        foot = QHBoxLayout()
        foot.addStretch()
        b_cancel = QPushButton(i18n.pick("Kapat", "Close"))
        b_cancel.clicked.connect(self.reject)
        self.apply_btn = QPushButton(i18n.pick("Uygula ve Kütüphaneye Ekle", "Apply & Add to Library"))
        self.apply_btn.setProperty("class", "primary-btn")
        self.apply_btn.setIcon(load_svg_icon("music_mastering.svg", "#ffffff", 14))
        self.apply_btn.clicked.connect(self._run_mastering)
        foot.addWidget(b_cancel)
        foot.addWidget(self.apply_btn)
        root.addLayout(foot)

    def _apply_preset(self, vals: dict):
        for k in ("bass", "mid", "treble", "stereo", "reverb", "speed", "pitch"):
            if k in vals and k in self._sliders:
                self._sliders[k].setValue(int(vals[k]))
        if "lufs" in vals:
            self.lufs_chk.setChecked(bool(vals["lufs"]))

    def _run_mastering(self):
        ext = self.fmt_combo.currentData() or "wav"
        stem = Path(self.track["path"]).stem
        dst = str(get_music_output_dir() / f"{stem}_master_{int(time.time())}.{ext}")
        params = {
            "trim_start": self.trim_start_spin.value(),
            "trim_end": self.trim_end_spin.value(),
            "fade_in": self.fade_in_spin.value(),
            "fade_out": self.fade_out_spin.value(),
            "bass_db": float(self._sliders["bass"].value()),
            "mid_db": float(self._sliders["mid"].value()),
            "treble_db": float(self._sliders["treble"].value()),
            "stereo_width": self._sliders["stereo"].value() / 100.0,
            "reverb_amt": self._sliders["reverb"].value() / 100.0,
            "speed_rate": self._sliders["speed"].value() / 100.0,
            "pitch_semitones": float(self._sliders["pitch"].value()),
            "normalize_lufs": self.lufs_chk.isChecked(),
            "total_duration": self.dur_sec,
        }
        self.apply_btn.setEnabled(False)
        self.status_lbl.setText(i18n.pick("⏳ FFmpeg DSP Mastering uygulanıyor...", "⏳ Applying FFmpeg DSP Mastering..."))
        self._worker = _MasteringWorker(self.track, params, dst, parent=self)
        self._worker.finished_master.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(bool, str, dict)
    def _on_finished(self, ok: bool, msg: str, new_rec: dict):
        self.apply_btn.setEnabled(True)
        if not ok:
            self.status_lbl.setText(f"⚠ {msg}")
            QMessageBox.warning(self, "Mastering Hatası", msg)
            return
        self.track_created.emit(new_rec)
        self.accept()
