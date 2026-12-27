import math
import os
import threading
import numpy as np
from PyQt6.QtCore import QObject, QIODevice, QTimer, pyqtSignal
try:
    from PyQt6.QtMultimedia import QAudioSink, QAudioFormat, QMediaDevices
    HAS_AUDIO_SINK = True
except ImportError:
    QAudioSink = None
    QAudioFormat = None
    QMediaDevices = None
    HAS_AUDIO_SINK = False

from core.music.stem_midi import decode_audio_to_stereo_f32, save_stereo_f32_wav


_FRAME_BYTES = 4  # 2 kanal (stereo) * 2 bayt (Int16)
_EQ_TAPS = 65
_EQ_HIST_LEN = _EQ_TAPS - 1  # 64 örnek geçmiş tamponu


def _build_3band_fir_kernels(sr: int = 44100, f_lo: float = 250.0, f_hi: float = 3200.0, taps: int = _EQ_TAPS):
    """
    Faz-doğrusal, tek konvolüsyonluk 3-Bant FIR çekirdekleri (Bas / Orta / Tiz).
    lp + mid + hp == birim dürtü (0 dB'de birebir şeffaf).
    """
    mid_idx = taps // 2
    n = np.arange(taps, dtype=np.float64) - mid_idx
    win = np.blackman(taps)

    def _sinc_lp(fc: float) -> np.ndarray:
        norm_f = max(0.001, min(0.49, fc / float(sr)))
        h = 2.0 * norm_f * np.sinc(2.0 * norm_f * n) * win
        s = float(np.sum(h))
        return (h / s if abs(s) > 1e-12 else h).astype(np.float32)

    lp = _sinc_lp(f_lo)
    lp_hi = _sinc_lp(f_hi)
    delta = np.zeros(taps, dtype=np.float32)
    delta[mid_idx] = 1.0
    hp = delta - lp_hi
    mid = lp_hi - lp
    return lp, mid, hp


_FIR_CACHE = {}


def _get_3band_kernels(sr: int = 44100):
    k = int(sr or 44100)
    if k not in _FIR_CACHE:
        _FIR_CACHE[k] = _build_3band_fir_kernels(k)
    return _FIR_CACHE[k]


def _db_to_lin(db: float) -> float:
    clamped = max(-18.0, min(18.0, float(db or 0.0)))
    return float(10.0 ** (clamped / 20.0))


def _pan_lr_gains(pan: float) -> tuple:
    """Merkezde (0.0) tam 1.0/1.0, sola/sağa kaydırınca eşit-güç dengeli (L, R) kazançları."""
    p = max(-1.0, min(1.0, float(pan or 0.0)))
    if abs(p) < 1e-4:
        return 1.0, 1.0
    if p < 0.0:
        return 1.0, float(math.cos((-p) * math.pi * 0.5))
    return float(math.cos(p * math.pi * 0.5)), 1.0


def apply_3band_eq_stereo(
    seg: np.ndarray,
    hist: np.ndarray,
    low_db: float,
    mid_db: float,
    high_db: float,
    sr: int = 44100,
) -> tuple:
    """
    Blok sınırlarında sıfır çıtırtıyla faz-doğrusal 3-Bant FIR EQ uygular.
    Dönüş: (işlenmiş_seg, yeni_64_örnek_geçmiş)
    """
    n = seg.shape[0]
    if n <= 0:
        return seg, hist
    if hist is None or hist.shape != (_EQ_HIST_LEN, 2):
        hist = np.zeros((_EQ_HIST_LEN, 2), dtype=np.float32)

    # Yeni geçmiş tamponunu her zaman güncelle (EQ açılıp kapanınca çıtırtı olmasın)
    if n >= _EQ_HIST_LEN:
        new_hist = seg[-_EQ_HIST_LEN:].copy()
    else:
        new_hist = np.vstack([hist[n:], seg]).astype(np.float32)

    if abs(low_db) < 0.2 and abs(mid_db) < 0.2 and abs(high_db) < 0.2:
        return seg, new_hist

    lp, mid, hp = _get_3band_kernels(sr)
    kernel = (_db_to_lin(low_db) * lp + _db_to_lin(mid_db) * mid + _db_to_lin(high_db) * hp).astype(np.float32)
    padded = np.vstack([hist, seg])
    out_l = np.convolve(padded[:, 0], kernel, mode="valid").astype(np.float32)
    out_r = np.convolve(padded[:, 1], kernel, mode="valid").astype(np.float32)
    return np.stack([out_l, out_r], axis=1), new_hist


class _StereoReverbTank:
    """Hafif, blok-vektörize 4-gecikmeli stereo reverb send tankı (sıfır ek kütüphane)."""
    _DELAYS_L = (1559, 1987, 2411, 2903)
    _DELAYS_R = (1621, 2063, 2503, 3011)

    def __init__(self, sr: int = 44100):
        scale = max(0.5, float(sr or 44100) / 44100.0)
        self._dl = [max(1100, int(d * scale)) for d in self._DELAYS_L]
        self._dr = [max(1100, int(d * scale)) for d in self._DELAYS_R]
        self._buf_len = max(max(self._dl), max(self._dr)) + 4096
        self._ring_l = np.zeros(self._buf_len, dtype=np.float32)
        self._ring_r = np.zeros(self._buf_len, dtype=np.float32)
        self._wpos = 0

    def reset(self):
        self._ring_l.fill(0.0)
        self._ring_r.fill(0.0)
        self._wpos = 0

    def process_block(self, wet_in: np.ndarray) -> np.ndarray:
        n = wet_in.shape[0]
        if n <= 0:
            return wet_in
        out = np.zeros((n, 2), dtype=np.float32)
        # Her alt-blok en küçük gecikmeden (< 1100 örnek) kısa tutularak %100 vektörize çalışır
        step = 1024
        for off in range(0, n, step):
            seg = wet_in[off:off + step]
            m = seg.shape[0]
            idx_w = (self._wpos + np.arange(m)) % self._buf_len

            acc_l = np.zeros(m, dtype=np.float32)
            acc_r = np.zeros(m, dtype=np.float32)
            for d_l, d_r, g in zip(self._dl, self._dr, (0.36, 0.28, 0.22, 0.16)):
                acc_l += self._ring_l[(idx_w - d_l) % self._buf_len] * g
                acc_r += self._ring_r[(idx_w - d_r) % self._buf_len] * g

            # Yumuşak stereo çapraz geri besleme (doğal oda genişliği + yüksek frekans sönümü)
            fb_l = seg[:, 0] + 0.42 * acc_l + 0.16 * acc_r
            fb_r = seg[:, 1] + 0.42 * acc_r + 0.16 * acc_l
            self._ring_l[idx_w] = np.clip(fb_l, -2.0, 2.0)
            self._ring_r[idx_w] = np.clip(fb_r, -2.0, 2.0)
            self._wpos = (self._wpos + m) % self._buf_len

            out[off:off + m, 0] = acc_l
            out[off:off + m, 1] = acc_r
        return out


def compute_log_spectrum_24(stereo_block: np.ndarray, sr: int = 44100, n_bands: int = 24) -> list:
    """
    Stereo float32 ses bloğundan 24-bantlı logaritmik canlı FFT spektrumu (0.0..1.0) çıkarır.
    4096-noktalı sıfır-dolgulu FFT + dar alt-bas bantlarında doğrusal ara-değerleme (interpolasyon)
    kullanarak 48 kHz dahil tüm örnekleme hızlarında 24 çubuğun tamamının canlı çalışmasını garanti eder.
    """
    if stereo_block is None or stereo_block.size == 0:
        return [0.0] * n_bands
    mono = 0.5 * (stereo_block[:, 0] + stereo_block[:, 1]) if stereo_block.ndim == 2 else stereo_block
    n_win = min(mono.shape[0], 2048)
    if n_win < 32:
        return [0.0] * n_bands

    seg = mono[-n_win:].astype(np.float32, copy=False)
    win = np.hanning(n_win).astype(np.float32)
    n_fft = 4096
    buf = np.zeros(n_fft, dtype=np.float32)
    buf[:n_win] = seg * win

    spec = np.abs(np.fft.rfft(buf)) / max(n_win * 0.25, 1.0)
    fs = float(sr or 44100)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / fs)
    edges = np.geomspace(36.0, min(16500.0, fs * 0.46), n_bands + 1)

    bars = []
    for i in range(n_bands):
        f_lo = float(edges[i])
        f_hi = float(edges[i + 1])
        mask = (freqs >= f_lo) & (freqs < f_hi)
        if np.any(mask):
            val = float(np.max(spec[mask]))
        else:
            # İki ayrık FFT bin'i arasında kalan dar bas bandı: merkez frekansta ara-değerleme
            f_mid = math.sqrt(f_lo * f_hi)
            val = float(np.interp(f_mid, freqs, spec))
        # dB ölçekleme (-54 dB .. 0 dB -> 0.0 .. 1.0)
        db = 20.0 * math.log10(max(val, 1e-5))
        norm = max(0.0, min(1.0, (db + 54.0) / 54.0))
        bars.append(round(norm, 3))
    return bars


def soft_limit_stereo(mix: np.ndarray, threshold: float = 0.88, ceiling: float = 0.99) -> np.ndarray:
    """
    Şeffaf yumuşak sınırlayıcı (soft limiter):
    - |x| <= threshold aralığında %100 doğrusal (sıfır renklendirme)
    - |x| > threshold aşımında sert kare-dalga dijital kırpma (distorsiyon) yerine
      pürüzsüz tanh eğrisiyle ceiling sınırına yaklaşır.
    """
    if mix.size == 0:
        return mix
    out = np.nan_to_num(mix, copy=True, nan=0.0, posinf=ceiling, neginf=-ceiling)
    mag = np.abs(out)
    over = mag > threshold
    if np.any(over):
        headroom = max(0.02, float(ceiling - threshold))
        excess = (mag[over] - threshold) / headroom
        shaped = threshold + headroom * np.tanh(excess)
        out[over] = np.copysign(shaped, out[over])
    return np.clip(out, -ceiling, ceiling)


class _LiveMixStreamDevice(QIODevice):
    """Pull-mode stereo Int16 PCM üreteci: kanalları anlık Solo/Mute/Gain/Pan/EQ/Reverb ile miksler."""
    def __init__(self, mixer_ref, parent=None):
        super().__init__(parent)
        self._mixer = mixer_ref

    def isSequential(self) -> bool:
        return True

    def bytesAvailable(self) -> int:
        return max(16384, super().bytesAvailable())

    def readData(self, maxlen: int) -> bytes:
        return self._mixer._render_next_pcm_bytes(maxlen)

    def writeData(self, data: bytes) -> int:
        return 0


class LiveStemMixer(QObject):
    """4 veya 6 ayrı kanalı RAM'de senkron tutup Pan + 3-Bant EQ + Reverb + Canlı VU/FFT ile çalar."""
    position_changed = pyqtSignal(int, int)   # (pos_ms, dur_ms)
    state_changed = pyqtSignal(bool)          # is_playing
    telemetry_updated = pyqtSignal(dict)      # {"master_l", "master_r", "clipped", "channel_levels", "spectrum"}
    ended = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.track_id = ""
        self.sr = 44100
        self.n_frames = 0
        self._stems = {}          # key -> np.ndarray (N, 2) float32
        self._mix_state = {}      # key -> {"gain", "mute", "solo", "pan", "eq_low", "eq_mid", "eq_high", "reverb"}
        self._cur_gains = {}      # key -> (gl, gr) son blokta kullanılan yumuşatılmış L/R kazancı
        self._eq_hist = {}        # key -> (64, 2) float32 FIR geçmişi
        self._reverb = _StereoReverbTank(self.sr)
        self._master_vol = 0.85
        self._cur_master = 0.85
        self._muted = False
        self._cursor = 0
        self._is_playing = False
        self._ab_frames = None    # (a_frame, b_frame)
        self._lock = threading.Lock()

        self._last_telemetry = {
            "master_l": 0.0,
            "master_r": 0.0,
            "clipped": False,
            "channel_levels": {},
            "spectrum": [0.0] * 24,
        }

        self._sink = None
        self._dev = None
        self._pos_timer = QTimer(self)
        self._pos_timer.setInterval(45)
        self._pos_timer.timeout.connect(self._tick_pos)

    def is_available(self) -> bool:
        return HAS_AUDIO_SINK

    def is_playing(self) -> bool:
        return self._is_playing

    def is_loaded_for(self, track_id: str) -> bool:
        return bool(self.track_id == track_id and self._stems and self.n_frames > 0)

    def duration_ms(self) -> int:
        return int(round((self.n_frames / float(self.sr)) * 1000.0)) if self.n_frames > 0 else 0

    def position_ms(self) -> int:
        return int(round((self._cursor / float(self.sr)) * 1000.0)) if self.n_frames > 0 else 0

    def set_master_volume(self, vol: float):
        with self._lock:
            self._master_vol = max(0.0, min(1.5, float(vol)))

    def set_muted(self, muted: bool):
        with self._lock:
            self._muted = bool(muted)

    def set_ab_bounds_ms(self, ab_ms):
        with self._lock:
            if ab_ms and len(ab_ms) == 2:
                a_f = max(0, int(round((ab_ms[0] / 1000.0) * self.sr)))
                b_f = min(self.n_frames, int(round((ab_ms[1] / 1000.0) * self.sr)))
                self._ab_frames = (a_f, b_f) if b_f > a_f + 441 else None
            else:
                self._ab_frames = None

    def load_stems(self, track_id: str, stems_info: dict, mix_state: dict = None) -> bool:
        loaded = {}
        loaded_sr = None
        max_len = 0
        for k, info in (stems_info or {}).items():
            fp = info.get("path", "")
            if fp and os.path.isfile(fp):
                arr, dec_sr = decode_audio_to_stereo_f32(fp, sr=loaded_sr or self.sr)
                dec_sr = int(dec_sr or self.sr or 44100)
                if loaded_sr is None:
                    loaded_sr = dec_sr
                elif dec_sr != loaded_sr and arr.shape[0] > 1:
                    new_n = max(1, int(round(arr.shape[0] * (loaded_sr / float(dec_sr)))))
                    xp = np.linspace(0.0, 1.0, arr.shape[0], dtype=np.float32)
                    xq = np.linspace(0.0, 1.0, new_n, dtype=np.float32)
                    arr = np.stack([np.interp(xq, xp, arr[:, 0]), np.interp(xq, xp, arr[:, 1])], axis=1).astype(np.float32)
                arr = np.ascontiguousarray(np.nan_to_num(arr, copy=False, nan=0.0, posinf=1.0, neginf=-1.0), dtype=np.float32)
                loaded[k] = arr
                max_len = max(max_len, arr.shape[0])
        if not loaded or max_len <= 0:
            return False
        for k, arr in list(loaded.items()):
            if arr.shape[0] < max_len:
                pad = np.zeros((max_len - arr.shape[0], 2), dtype=np.float32)
                loaded[k] = np.ascontiguousarray(np.vstack([arr, pad]), dtype=np.float32)

        self.stop()
        with self._lock:
            self.sr = int(loaded_sr or 44100)
            self.track_id = track_id
            self._stems = loaded
            self.n_frames = max_len
            self._cursor = 0
            self._mix_state = {
                k: dict(v) for k, v in (
                    mix_state or {k: {"gain": 1.0, "mute": False, "solo": False, "pan": 0.0, "eq_low": 0.0, "eq_mid": 0.0, "eq_high": 0.0, "reverb": 0.0} for k in loaded}
                ).items()
            }
            self._cur_gains = self._effective_lr_gains_locked()
            self._eq_hist = {k: np.zeros((_EQ_HIST_LEN, 2), dtype=np.float32) for k in loaded}
            self._reverb = _StereoReverbTank(self.sr)
            self._cur_master = 0.0 if self._muted else self._master_vol
        return True

    def update_mix_state(self, mix_state: dict):
        with self._lock:
            self._mix_state = {k: dict(v) for k, v in (mix_state or {}).items()}

    def play(self, start_ms: int = None):
        if not HAS_AUDIO_SINK or not self._stems or self.n_frames <= 0:
            return
        if start_ms is not None:
            self.seek_ms(start_ms)
        if self._sink is None:
            fmt = QAudioFormat()
            fmt.setSampleRate(self.sr)
            fmt.setChannelCount(2)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            dev_out = QMediaDevices.defaultAudioOutput()
            self._sink = QAudioSink(dev_out, fmt, self)
            # Çerçeve hizalı (4 bayt ve 1024 katı) geniş tampon (~340 ms @ 48 kHz) — sürgü çekerken sıfır kesinti
            self._sink.setBufferSize(65536)
            self._dev = _LiveMixStreamDevice(self, parent=self)
            self._dev.open(QIODevice.OpenModeFlag.ReadOnly)
            self._sink.start(self._dev)
        else:
            self._sink.resume()
        self._is_playing = True
        self._pos_timer.start()
        self.state_changed.emit(True)

    def pause(self):
        if self._sink is not None:
            self._sink.suspend()
        self._is_playing = False
        self._pos_timer.stop()
        self.state_changed.emit(False)
        self.telemetry_updated.emit({
            "master_l": 0.0, "master_r": 0.0, "clipped": False,
            "channel_levels": {k: 0.0 for k in self._stems},
            "spectrum": [0.0] * 24,
        })

    def stop(self):
        self._pos_timer.stop()
        if self._sink is not None:
            try:
                self._sink.stop()
            except Exception:
                pass
            self._sink.deleteLater()
            self._sink = None
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev.deleteLater()
            self._dev = None
        self._is_playing = False
        with self._lock:
            self._cursor = 0
            self._reverb.reset()
            for k in self._eq_hist:
                self._eq_hist[k].fill(0.0)
        self.state_changed.emit(False)

    def seek_ms(self, pos_ms: int):
        with self._lock:
            f = int(round((max(0, pos_ms) / 1000.0) * self.sr))
            self._cursor = max(0, min(max(0, self.n_frames - 1), f))
            self._reverb.reset()

    def seek_ratio(self, ratio: float):
        with self._lock:
            f = int(round(max(0.0, min(1.0, float(ratio))) * self.n_frames))
            self._cursor = max(0, min(max(0, self.n_frames - 1), f))
            self._reverb.reset()

    def _effective_gains_locked(self) -> dict:
        any_solo = any(bool(v.get("solo")) for v in self._mix_state.values())
        gains = {}
        for k in self._stems:
            st = self._mix_state.get(k) or {}
            if st.get("mute"):
                g = 0.0
            elif any_solo and not st.get("solo"):
                g = 0.0
            else:
                g = max(0.0, min(2.0, float(st.get("gain", 1.0))))
            gains[k] = g
        return gains

    def _effective_lr_gains_locked(self) -> dict:
        base = self._effective_gains_locked()
        out = {}
        for k, g in base.items():
            st = self._mix_state.get(k) or {}
            pl, pr = _pan_lr_gains(float(st.get("pan", 0.0)))
            out[k] = (g * pl, g * pr)
        return out

    def _render_next_pcm_bytes(self, maxlen: int) -> bytes:
        """
        KRİTİK SÖZLEŞME (QIODevice.readData):
        Dönen bayt sayısı ASLA maxlen değerini aşmamalı ve HER ZAMAN 4 bayt (stereo Int16)
        katı olmalıdır.
        """
        max_frames = int(maxlen or 0) // _FRAME_BYTES
        if max_frames <= 0:
            return b""
        n_req = min(4096, max_frames)

        with self._lock:
            if not self._is_playing or not self._stems or self.n_frames <= 0:
                return bytes(n_req * _FRAME_BYTES)
            if self._cursor >= self.n_frames:
                return bytes(n_req * _FRAME_BYTES)
            cur = self._cursor
            end = min(self.n_frames, cur + n_req)
            if self._ab_frames and end >= self._ab_frames[1]:
                end = self._ab_frames[1]
            span = max(0, end - cur)
            if span == 0:
                if self._ab_frames:
                    self._cursor = self._ab_frames[0]
                return bytes(n_req * _FRAME_BYTES)

            stems_snap = list(self._stems.items())
            state_snap = {k: dict(self._mix_state.get(k) or {}) for k, _ in stems_snap}
            target_lr = self._effective_lr_gains_locked()
            prev_lr = {k: self._cur_gains.get(k, target_lr.get(k, (0.0, 0.0))) for k, _ in stems_snap}
            self._cur_gains = dict(target_lr)

            target_master = 0.0 if self._muted else float(self._master_vol)
            prev_master = float(self._cur_master)
            self._cur_master = target_master

            self._cursor = end
            if self._ab_frames and self._cursor >= self._ab_frames[1]:
                self._cursor = self._ab_frames[0]

        # Kilit dışı DSP miksajı: 3-Bant FIR EQ + Stereo Pan + Yumuşak Rampa + Reverb Send + Limiter
        mix = np.zeros((span, 2), dtype=np.float32)
        rev_send_bus = np.zeros((span, 2), dtype=np.float32)
        any_reverb = False
        ch_levels = {}

        if max(prev_master, target_master) > 1e-4:
            for k, arr in stems_snap:
                p_g = prev_lr.get(k, (0.0, 0.0))
                gl0, gr0 = p_g if isinstance(p_g, tuple) else (float(p_g), float(p_g))
                t_g = target_lr.get(k, (0.0, 0.0))
                gl1, gr1 = t_g if isinstance(t_g, tuple) else (float(t_g), float(t_g))
                if max(gl0, gr0, gl1, gr1) <= 1e-4:
                    ch_levels[k] = 0.0
                    continue

                seg = arr[cur:end]
                st = state_snap.get(k) or {}
                eq_lo = float(st.get("eq_low", 0.0) or 0.0)
                eq_mi = float(st.get("eq_mid", 0.0) or 0.0)
                eq_hi = float(st.get("eq_high", 0.0) or 0.0)
                seg, new_h = apply_3band_eq_stereo(seg, self._eq_hist.get(k), eq_lo, eq_mi, eq_hi, sr=self.sr)
                self._eq_hist[k] = new_h

                if (abs(gl1 - gl0) > 1e-4 or abs(gr1 - gr0) > 1e-4) and span > 1:
                    rl = np.linspace(gl0, gl1, span, dtype=np.float32)
                    rr = np.linspace(gr0, gr1, span, dtype=np.float32)
                    ch_out = np.empty((span, 2), dtype=np.float32)
                    ch_out[:, 0] = seg[:, 0] * rl
                    ch_out[:, 1] = seg[:, 1] * rr
                else:
                    ch_out = np.empty((span, 2), dtype=np.float32)
                    ch_out[:, 0] = seg[:, 0] * gl1
                    ch_out[:, 1] = seg[:, 1] * gr1

                ch_levels[k] = min(1.0, float(np.max(np.abs(ch_out)))) if span > 0 else 0.0
                mix += ch_out

                rv = max(0.0, min(1.0, float(st.get("reverb", 0.0) or 0.0)))
                if rv > 0.01:
                    rev_send_bus += ch_out * (rv * 0.55)
                    any_reverb = True

            if any_reverb:
                mix += self._reverb.process_block(rev_send_bus)

            if abs(target_master - prev_master) > 1e-4 and span > 1:
                m_ramp = np.linspace(prev_master, target_master, span, dtype=np.float32)[:, None]
                mix *= m_ramp
            else:
                mix *= target_master
        else:
            for k, _ in stems_snap:
                ch_levels[k] = 0.0

        raw_peak = float(np.max(np.abs(mix))) if span > 0 else 0.0
        mix = soft_limit_stereo(mix, threshold=0.88, ceiling=0.99)

        if span > 0:
            pk_l = min(1.0, float(np.max(np.abs(mix[:, 0]))))
            pk_r = min(1.0, float(np.max(np.abs(mix[:, 1]))))
            self._last_telemetry = {
                "master_l": pk_l,
                "master_r": pk_r,
                "clipped": raw_peak > 1.02,
                "channel_levels": ch_levels,
                "spectrum": compute_log_spectrum_24(mix, sr=self.sr),
            }

        pcm = np.rint(mix * 32767.0).astype("<i2")
        return pcm.tobytes()

    def _tick_pos(self):
        if not self._is_playing:
            return
        cur_ms = self.position_ms()
        dur_ms = self.duration_ms()
        self.position_changed.emit(cur_ms, dur_ms)
        self.telemetry_updated.emit(dict(self._last_telemetry))
        if self._cursor >= self.n_frames and not self._ab_frames:
            self.pause()
            self._cursor = 0
            self.ended.emit()

    def bounce_current_mix_wav(self, dst_wav: str) -> bool:
        """Geçerli Solo/Mute/Gain/Pan/3-Bant EQ/Reverb dengesini kayıpsız stereo WAV dosyasına aktarır."""
        with self._lock:
            if not self._stems or self.n_frames <= 0:
                return False
            stems_snap = list(self._stems.items())
            state_snap = {k: dict(self._mix_state.get(k) or {}) for k, _ in stems_snap}
            lr_gains = self._effective_lr_gains_locked()
            n_tot = self.n_frames

        out = np.zeros((n_tot, 2), dtype=np.float32)
        rev_bus = np.zeros((n_tot, 2), dtype=np.float32)
        any_rev = False
        for k, arr in stems_snap:
            gl, gr = lr_gains.get(k, (0.0, 0.0))
            if max(gl, gr) <= 1e-4:
                continue
            st = state_snap.get(k) or {}
            eq_lo = float(st.get("eq_low", 0.0) or 0.0)
            eq_mi = float(st.get("eq_mid", 0.0) or 0.0)
            eq_hi = float(st.get("eq_high", 0.0) or 0.0)
            ch_sig, _ = apply_3band_eq_stereo(arr, None, eq_lo, eq_mi, eq_hi, sr=self.sr)
            ch_out = np.empty_like(ch_sig)
            ch_out[:, 0] = ch_sig[:, 0] * gl
            ch_out[:, 1] = ch_sig[:, 1] * gr
            out += ch_out
            rv = max(0.0, min(1.0, float(st.get("reverb", 0.0) or 0.0)))
            if rv > 0.01:
                rev_bus += ch_out * (rv * 0.55)
                any_rev = True

        if any_rev:
            tank = _StereoReverbTank(self.sr)
            out += tank.process_block(rev_bus)

        out = soft_limit_stereo(out, threshold=0.90, ceiling=0.98)
        save_stereo_f32_wav(dst_wav, out, sr=self.sr)
        return True
