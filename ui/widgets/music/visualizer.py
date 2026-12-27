"""
Linux AI Studio — Müzik Studio Canlı 24-Bant FFT Spektrum & Stereo VU Monitörü
Hem LiveStemMixer'ın gerçek zamanlı telemetrisini hem de standart QMediaPlayer'daki
aktif parçanın anlık FFT spektrum + L/R tepe seviyelerini pürüzsüz çizer.
"""
import os
import threading
import numpy as np
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from core.music.stem_midi import decode_audio_to_stereo_f32
from core.music.stem_mixer import compute_log_spectrum_24


class LiveSpectrumMonitorWidget(QWidget):
    """Kompakt 24-bantlı canlı FFT frekans analizörü + L/R Stereo VU metre + CLIP LED'i."""

    def __init__(self, n_bands: int = 24, parent=None):
        super().__init__(parent)
        self._n_bands = max(12, int(n_bands))
        self._bars = [0.0] * self._n_bands
        self._peaks = [0.0] * self._n_bands
        self._master_l = 0.0
        self._master_r = 0.0
        self._clipped = False
        self._clip_hold = 0

        # Standart QMediaPlayer modu için hafif arka plan PCM önbelleği
        self._cached_path = ""
        self._cached_pcm = None
        self._cached_sr = 22050
        self._loading_path = ""
        self._cache_lock = threading.Lock()

        self.setFixedHeight(34)
        self.setMinimumWidth(160)
        self.setMaximumWidth(230)
        self.setToolTip("Canlı FFT Frekans Spektrumu & Stereo VU Monitör")

    def reset(self):
        self._bars = [0.0] * self._n_bands
        self._peaks = [0.0] * self._n_bands
        self._master_l = 0.0
        self._master_r = 0.0
        self._clipped = False
        self._clip_hold = 0
        self.update()

    def update_telemetry(self, tel: dict):
        if not isinstance(tel, dict):
            return
        spec = tel.get("spectrum") or []
        for i in range(self._n_bands):
            target = float(spec[i]) if i < len(spec) else 0.0
            cur = self._bars[i]
            # Hızlı yükseliş, yumuşak düşüş
            val = target if target >= cur else (cur * 0.76 + target * 0.24)
            self._bars[i] = max(0.0, min(1.0, val))
            if self._bars[i] >= self._peaks[i]:
                self._peaks[i] = self._bars[i]
            else:
                self._peaks[i] = max(0.0, self._peaks[i] - 0.032)

        ml = max(0.0, min(1.0, float(tel.get("master_l", 0.0) or 0.0)))
        mr = max(0.0, min(1.0, float(tel.get("master_r", 0.0) or 0.0)))
        self._master_l = ml if ml >= self._master_l else (self._master_l * 0.72 + ml * 0.28)
        self._master_r = mr if mr >= self._master_r else (self._master_r * 0.72 + mr * 0.28)
        if tel.get("clipped"):
            self._clipped = True
            self._clip_hold = 18
        elif self._clip_hold > 0:
            self._clip_hold -= 1
            if self._clip_hold == 0:
                self._clipped = False
        self.update()

    def _ensure_audio_cached_async(self, audio_path: str):
        if not audio_path or not os.path.isfile(audio_path):
            return
        with self._cache_lock:
            if self._cached_path == audio_path or self._loading_path == audio_path:
                return
            self._loading_path = audio_path

        def _loader(p=audio_path):
            try:
                pcm, sr = decode_audio_to_stereo_f32(p, sr=22050)
                with self._cache_lock:
                    if self._loading_path == p:
                        self._cached_path = p
                        self._cached_pcm = pcm
                        self._cached_sr = sr
                        self._loading_path = ""
            except Exception:
                with self._cache_lock:
                    if self._loading_path == p:
                        self._loading_path = ""

        threading.Thread(target=_loader, daemon=True).start()

    def update_from_audio_position(self, audio_path: str, pos_ms: int, is_playing: bool):
        """Standart QMediaPlayer çalarken aktif parçanın o anki konumundan gerçek FFT + VU hesaplar."""
        if not is_playing or not audio_path:
            self.update_telemetry({"master_l": 0.0, "master_r": 0.0, "clipped": False, "spectrum": [0.0] * self._n_bands})
            return
        self._ensure_audio_cached_async(audio_path)
        with self._cache_lock:
            pcm = self._cached_pcm if self._cached_path == audio_path else None
            sr = self._cached_sr
        if pcm is None or pcm.shape[0] < 512:
            return
        idx = max(0, min(pcm.shape[0] - 1, int(round((max(0, pos_ms) / 1000.0) * sr))))
        end = min(pcm.shape[0], idx + 1024)
        seg = pcm[max(0, end - 1024):end]
        if seg.shape[0] < 64:
            return
        pk_l = min(1.0, float(np.max(np.abs(seg[:, 0]))))
        pk_r = min(1.0, float(np.max(np.abs(seg[:, 1]))))
        bars = compute_log_spectrum_24(seg, sr=sr, n_bands=self._n_bands)
        self.update_telemetry({
            "master_l": pk_l,
            "master_r": pk_r,
            "clipped": max(pk_l, pk_r) >= 0.995,
            "spectrum": bars,
        })

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w < 60 or h < 16:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Koyu cam stüdyo monitör zemini
        p.setPen(QPen(QColor(148, 163, 184, 55), 1))
        p.setBrush(QColor(10, 14, 24, 220))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 7, 7)

        # Sağda L/R Stereo VU + CLIP için 26px alan ayır
        vu_w = 24
        spec_x = 6.0
        spec_w = max(30.0, w - vu_w - 14.0)
        top_y = 4.0
        usable_h = max(8.0, h - 8.0)

        step = spec_w / float(self._n_bands)
        bw = max(2.0, step - 1.6)

        grad = QLinearGradient(0, top_y + usable_h, 0, top_y)
        grad.setColorAt(0.0, QColor("#38bdf8"))
        grad.setColorAt(0.55, QColor("#818cf8"))
        grad.setColorAt(0.85, QColor("#c084fc"))
        grad.setColorAt(1.0, QColor("#f472b6"))

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(self._n_bands):
            x = spec_x + i * step
            val = self._bars[i]
            bh = max(1.5, val * usable_h)
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(x, top_y + usable_h - bh, bw, bh), 1.0, 1.0)

            pk = self._peaks[i]
            if pk > 0.04:
                py = top_y + usable_h - pk * usable_h
                p.setBrush(QColor("#e2e8f0"))
                p.drawRect(QRectF(x, py - 1.2, bw, 1.5))

        # Stereo L/R VU Metreleri
        vx = w - vu_w - 4.0
        for idx, lv in enumerate((self._master_l, self._master_r)):
            bx = vx + idx * 8.0
            p.setBrush(QColor(30, 41, 59, 200))
            p.drawRoundedRect(QRectF(bx, top_y, 5.5, usable_h), 1.5, 1.5)
            fh = lv * usable_h
            if fh > 0.5:
                col = QColor("#ef4444") if lv > 0.92 else (QColor("#f59e0b") if lv > 0.74 else QColor("#22c55e"))
                p.setBrush(col)
                p.drawRoundedRect(QRectF(bx, top_y + usable_h - fh, 5.5, fh), 1.5, 1.5)

        # CLIP LED noktası
        p.setBrush(QColor("#ef4444") if self._clipped else QColor(51, 65, 85, 160))
        p.drawEllipse(QRectF(w - 9.0, top_y, 4.5, 4.5))
        p.end()
