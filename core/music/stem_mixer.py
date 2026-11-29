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


class _LiveMixStreamDevice(QIODevice):
    """Pull-mode stereo Int16 PCM üreteci: 4 kanalı anlık Solo/Mute/Gain ile sıfır gecikmeyle miksler."""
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
    """4 ayrı kanalı RAM'de senkron tutup tek QAudioSink üzerinden canlı Solo/Mute/Gain ile çalar."""
    position_changed = pyqtSignal(int, int)   # (pos_ms, dur_ms)
    state_changed = pyqtSignal(bool)          # is_playing
    ended = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.track_id = ""
        self.sr = 44100
        self.n_frames = 0
        self._stems = {}          # key -> np.ndarray (N, 2) float32
        self._mix_state = {}      # key -> {"gain": float, "mute": bool, "solo": bool}
        self._master_vol = 0.85
        self._muted = False
        self._cursor = 0
        self._is_playing = False
        self._ab_frames = None    # (a_frame, b_frame)
        self._lock = threading.Lock()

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
        self._master_vol = max(0.0, min(1.5, float(vol)))

    def set_muted(self, muted: bool):
        self._muted = bool(muted)

    def set_ab_bounds_ms(self, ab_ms):
        if ab_ms and len(ab_ms) == 2:
            a_f = max(0, int(round((ab_ms[0] / 1000.0) * self.sr)))
            b_f = min(self.n_frames, int(round((ab_ms[1] / 1000.0) * self.sr)))
            self._ab_frames = (a_f, b_f) if b_f > a_f + 441 else None
        else:
            self._ab_frames = None

    def load_stems(self, track_id: str, stems_info: dict, mix_state: dict = None) -> bool:
        loaded = {}
        max_len = 0
        for k, info in (stems_info or {}).items():
            fp = info.get("path", "")
            if fp and os.path.isfile(fp):
                arr, _sr = decode_audio_to_stereo_f32(fp, sr=self.sr)
                loaded[k] = arr
                max_len = max(max_len, arr.shape[0])
        if not loaded or max_len <= 0:
            return False
        for k, arr in list(loaded.items()):
            if arr.shape[0] < max_len:
                pad = np.zeros((max_len - arr.shape[0], 2), dtype=np.float32)
                loaded[k] = np.vstack([arr, pad])

        self.stop()
        with self._lock:
            self.track_id = track_id
            self._stems = loaded
            self.n_frames = max_len
            self._cursor = 0
            self._mix_state = dict(mix_state or {k: {"gain": 1.0, "mute": False, "solo": False} for k in loaded})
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
            self._sink.setBufferSize(self.sr * 4 // 12)  # ~83 ms akıcı, düşük gecikmeli tampon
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
        self.state_changed.emit(False)

    def seek_ms(self, pos_ms: int):
        with self._lock:
            f = int(round((max(0, pos_ms) / 1000.0) * self.sr))
            self._cursor = max(0, min(max(0, self.n_frames - 1), f))

    def seek_ratio(self, ratio: float):
        with self._lock:
            f = int(round(max(0.0, min(1.0, float(ratio))) * self.n_frames))
            self._cursor = max(0, min(max(0, self.n_frames - 1), f))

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
                g = float(st.get("gain", 1.0))
            gains[k] = g
        return gains

    def _render_next_pcm_bytes(self, maxlen: int) -> bytes:
        n_req = max(256, min(4096, maxlen // 4))
        with self._lock:
            if not self._is_playing or not self._stems or self.n_frames <= 0:
                return bytes(n_req * 4)
            if self._cursor >= self.n_frames:
                return bytes(n_req * 4)
            end = min(self.n_frames, self._cursor + n_req)
            if self._ab_frames and end >= self._ab_frames[1]:
                end = self._ab_frames[1]
            span = max(0, end - self._cursor)
            if span == 0:
                if self._ab_frames:
                    self._cursor = self._ab_frames[0]
                return bytes(n_req * 4)

            gains = self._effective_gains_locked()
            mix = np.zeros((span, 2), dtype=np.float32)
            if not self._muted and self._master_vol > 0.001:
                for k, arr in self._stems.items():
                    g = gains.get(k, 0.0)
                    if g > 0.001:
                        mix += arr[self._cursor:end] * g
                mix *= self._master_vol

            self._cursor = end
            if self._ab_frames and self._cursor >= self._ab_frames[1]:
                self._cursor = self._ab_frames[0]

        pcm = (np.clip(mix, -1.0, 1.0) * 32767.0).astype("<i2")
        return pcm.tobytes()

    def _tick_pos(self):
        if not self._is_playing:
            return
        cur_ms = self.position_ms()
        dur_ms = self.duration_ms()
        self.position_changed.emit(cur_ms, dur_ms)
        if self._cursor >= self.n_frames and not self._ab_frames:
            self.pause()
            self._cursor = 0
            self.ended.emit()

    def bounce_current_mix_wav(self, dst_wav: str) -> bool:
        """Geçerli Solo/Mute/Gain dengesini kayıpsız stereo WAV dosyasına aktarır."""
        with self._lock:
            if not self._stems or self.n_frames <= 0:
                return False
            gains = self._effective_gains_locked()
            out = np.zeros((self.n_frames, 2), dtype=np.float32)
            for k, arr in self._stems.items():
                g = gains.get(k, 0.0)
                if g > 0.001:
                    out += arr * g
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if peak > 0.98:
            out = out * (0.98 / peak)
        save_stereo_f32_wav(dst_wav, out, sr=self.sr)
        return True
