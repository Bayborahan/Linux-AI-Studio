import os
import re
import json
import wave
import math
import shutil
import struct
import subprocess
from pathlib import Path
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal, Qt
from core.music.audio_utils import get_music_output_dir, extract_waveform_and_duration

STEM_DEFS_4 = [
    ("vocals", "Vokal / Lead", "Vocals / Lead", "#c084fc"),
    ("drums",  "Davul / Ritim", "Drums / Rhythm", "#f59e0b"),
    ("bass",   "Bas",           "Bass",           "#38bdf8"),
    ("other",  "Enstrüman / Synth", "Instruments / Synth", "#3fb950"),
]

STEM_DEFS_6 = [
    ("vocals",     "Vokal / Lead",        "Vocals / Lead",        "#c084fc"),
    ("kick",       "Kick / Alt Ritim",    "Kick / Low Drums",     "#ef4444"),
    ("percussion", "Snare / Zil",         "Snare / Hats",         "#f59e0b"),
    ("bass",       "Bas",                 "Bass",                 "#38bdf8"),
    ("piano_mid",  "Piyano / Akor",       "Piano / Chords",       "#3fb950"),
    ("synth_high", "Synth / Gitar / Üst", "Synth / Guitar / Air", "#ec4899"),
]

STEM_DEFS = STEM_DEFS_4


def get_stem_defs(num_stems: int = 4) -> list:
    return STEM_DEFS_6 if int(num_stems or 4) >= 6 else STEM_DEFS_4

_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def get_track_stem_dir(track_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(track_id or "track"))
    return get_music_output_dir() / "stems" / safe


STEM_DECODER_VERSION = 2


def load_cached_stem_bundle(track_id: str, audio_path: str, num_stems: int = 0) -> dict:
    """Önbellekte mevcut ve kaynak dosyayla güncel ayrıştırma sonucu varsa anında döndürür."""
    sdir = get_track_stem_dir(track_id)
    meta_p = sdir / "meta.json"
    if not meta_p.is_file() or not audio_path or not os.path.isfile(audio_path):
        return {}
    try:
        data = json.loads(meta_p.read_text(encoding="utf-8"))
        if int(data.get("decoder_version") or 1) < STEM_DECODER_VERSION:
            return {}
        st = os.stat(audio_path)
        if data.get("src_size") != st.st_size:
            return {}
        if num_stems and int(data.get("num_stems") or len(data.get("stems") or {})) != int(num_stems):
            return {}
        stems = data.get("stems") or {}
        if stems and all(os.path.isfile(v.get("path", "")) for v in stems.values()):
            return data
    except Exception:
        pass
    return {}


def _read_wav_pcm_f32_native(audio_path: str) -> tuple:
    """
    Saf Python/NumPy WAV çözücü: FFmpeg olmadan 8-bit, 16-bit, 24-bit, 32-bit PCM
    ve 32-bit IEEE Float WAV dosyalarının tamamını eksiksiz stereo float32 (-1..1) okur.
    """
    raw_hdr = Path(audio_path).read_bytes()
    if len(raw_hdr) < 44 or raw_hdr[:4] != b"RIFF" or raw_hdr[8:12] != b"WAVE":
        raise ValueError("Geçerli RIFF/WAVE dosyası değil.")

    pos = 12
    audio_fmt = 1
    ch = 2
    fsr = 44100
    bps = 16
    data_bytes = b""

    while pos + 8 <= len(raw_hdr):
        cid = raw_hdr[pos:pos + 4]
        csz = struct.unpack_from("<I", raw_hdr, pos + 4)[0]
        cstart = pos + 8
        cend = min(len(raw_hdr), cstart + csz)
        if cid == b"fmt " and csz >= 16:
            audio_fmt, ch, fsr, _br, _ba, bps = struct.unpack_from("<HHIIHH", raw_hdr, cstart)
            if audio_fmt == 0xFFFE and csz >= 40:
                sub_fmt = struct.unpack_from("<H", raw_hdr, cstart + 24)[0]
                audio_fmt = sub_fmt
        elif cid == b"data":
            data_bytes = raw_hdr[cstart:cend]
            break
        pos = cstart + csz + (csz & 1)

    if not data_bytes:
        raise ValueError("WAV data bloğu boş.")

    ch = max(1, int(ch))
    sw = max(1, int(bps) // 8)
    frame_bytes = sw * ch
    usable = len(data_bytes) - (len(data_bytes) % frame_bytes)
    raw = data_bytes[:usable]

    if audio_fmt == 3 and sw == 4:
        a = np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=False)
    elif audio_fmt == 3 and sw == 8:
        a = np.frombuffer(raw, dtype="<f8").astype(np.float32)
    elif sw == 1:
        a = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 2:
        a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        signed24 = (
            b[:, 0].astype(np.int32)
            | (b[:, 1].astype(np.int32) << 8)
            | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
        )
        a = signed24.astype(np.float32) / 8388608.0
    elif sw == 4:
        a = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Desteklenmeyen WAV bit derinliği: {bps}-bit (fmt={audio_fmt})")

    if ch == 1:
        a = np.stack([a, a], axis=1)
    else:
        a = a.reshape(-1, ch)[:, :2]
    a = np.nan_to_num(a, copy=True, nan=0.0, posinf=1.0, neginf=-1.0)
    return np.ascontiguousarray(a, dtype=np.float32), int(fsr or 44100)


def decode_audio_to_stereo_f32(audio_path: str, sr: int = 44100) -> tuple:
    """Herhangi bir ses dosyasını FFmpeg (veya tam 8/16/24/32-bit WAV çözücü) ile stereo float32 (-1..1) açar."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        cmd = [
            ffmpeg, "-v", "error", "-i", audio_path,
            "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(sr), "pipe:1"
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if res.returncode == 0 and res.stdout:
            arr = np.frombuffer(res.stdout, dtype=np.float32)
            n = (len(arr) // 2) * 2
            if n > 0:
                return arr[:n].reshape(-1, 2).copy(), sr
    # Saf Python/NumPy WAV fallback (8/16/24/32-bit PCM & 32-bit IEEE Float)
    return _read_wav_pcm_f32_native(audio_path)


def save_stereo_f32_wav(dst_path: str, data: np.ndarray, sr: int = 44100):
    arr = np.clip(data, -1.0, 1.0)
    pcm = (arr * 32767.0).astype("<i2")
    Path(dst_path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(dst_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


def _fast_median_1d(mat: np.ndarray, k: int, axis: int) -> np.ndarray:
    """Büyük spektrogramlarda hızlı, düşük bellekli 1D medyan filtresi (NumPy sliding_window_view)."""
    pad = k // 2
    if axis == 0:
        padded = np.pad(mat, ((pad, pad), (0, 0)), mode="edge")
        win = np.lib.stride_tricks.sliding_window_view(padded, k, axis=0)
        return np.median(win, axis=-1)
    padded = np.pad(mat, ((0, 0), (pad, pad)), mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(padded, k, axis=1)
    return np.median(win, axis=-1)


def _stft_separate_chunk(chunk: np.ndarray, sr: int, n_fft: int = 2048, hop: int = 512, num_stems: int = 4) -> dict:
    """
    Tek bir stereo parça bloğunu STFT + Harmonik/Perküsyon (HPSS) + Mid-Side + Bant maskeleriyle
    4 tam faz-uyumlu (toplamı orijinale eşit) kanala ayırır.
    """
    n_samples = chunk.shape[0]
    pad_len = n_fft
    sig = np.pad(chunk, ((pad_len, pad_len), (0, 0)), mode="reflect")
    total_len = sig.shape[0]
    n_frames = max(1, 1 + (total_len - n_fft) // hop)
    win = np.hanning(n_fft).astype(np.float32)

    # Stride tabanlı çerçeveleme
    s0, s1 = sig.strides
    frames_l = np.lib.stride_tricks.as_strided(sig[:, 0], shape=(n_frames, n_fft), strides=(hop * s0, s0))
    frames_r = np.lib.stride_tricks.as_strided(sig[:, 1], shape=(n_frames, n_fft), strides=(hop * s0, s0))

    spec_l = np.fft.rfft(frames_l * win[None, :], axis=1)
    spec_r = np.fft.rfft(frames_r * win[None, :], axis=1)

    spec_m = 0.5 * (spec_l + spec_r)
    spec_s = 0.5 * (spec_l - spec_r)
    mag_m = np.abs(spec_m).astype(np.float32)
    mag_s = np.abs(spec_s).astype(np.float32)
    mag_tot = np.sqrt(mag_m * mag_m + mag_s * mag_s + 1e-12)

    # Harmonik (zaman ekseninde medyan) vs Perküsyon (frekans ekseninde medyan)
    h_mag = _fast_median_1d(mag_tot, 9, axis=0)
    p_mag = _fast_median_1d(mag_tot, 9, axis=1)

    h2 = h_mag * h_mag
    p2 = p_mag * p_mag
    eps = 1e-10
    m_drums = p2 / (h2 + p2 + eps)
    m_harm = 1.0 - m_drums

    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr)).astype(np.float32)
    # Bas bandı (< ~210 Hz, yumuşak geçiş)
    w_bass_f = 1.0 / (1.0 + np.exp((freqs - 210.0) / 26.0))
    # Vokal / Lead formant bandı (210 Hz – 4600 Hz) + merkez (Mid) baskınlığı
    w_voc_lo = 1.0 - w_bass_f
    w_voc_hi = 1.0 / (1.0 + np.exp((freqs - 4600.0) / 420.0))
    w_voc_f = w_voc_lo * w_voc_hi
    center_dom = (mag_m * mag_m) / (mag_m * mag_m + 1.65 * mag_s * mag_s + eps)
    center_mask = np.power(np.clip(center_dom, 0.0, 1.0), 1.45)

    m_bass = m_harm * w_bass_f[None, :]
    m_vocals = m_harm * w_voc_f[None, :] * center_mask
    m_other = np.clip(m_harm - m_bass - m_vocals, 0.0, 1.0)

    if int(num_stems or 4) >= 6:
        w_kick_f = 1.0 / (1.0 + np.exp((freqs - 180.0) / 22.0))
        m_kick = m_drums * w_kick_f[None, :]
        m_perc = m_drums * (1.0 - w_kick_f[None, :])
        w_mid_f = 1.0 / (1.0 + np.exp((freqs - 1800.0) / 180.0))
        m_piano_mid = m_other * w_mid_f[None, :]
        m_synth_high = m_other * (1.0 - w_mid_f[None, :])
        msum = m_vocals + m_kick + m_perc + m_bass + m_piano_mid + m_synth_high + eps
        masks = {
            "vocals": (m_vocals / msum),
            "kick": (m_kick / msum),
            "percussion": (m_perc / msum),
            "bass": (m_bass / msum),
            "piano_mid": (m_piano_mid / msum),
            "synth_high": (m_synth_high / msum),
        }
    else:
        msum = m_drums + m_bass + m_vocals + m_other + eps
        masks = {
            "vocals": (m_vocals / msum),
            "drums": (m_drums / msum),
            "bass": (m_bass / msum),
            "other": (m_other / msum),
        }

    # Overlap-Add sentezi (75% bindirmede Hann^2 normalizasyonu)
    win2 = win * win
    norm_buf = np.zeros(total_len, dtype=np.float32)
    for fi in range(n_frames):
        st_i = fi * hop
        norm_buf[st_i:st_i + n_fft] += win2
    norm_buf = np.maximum(norm_buf, 1e-6)

    out = {}
    for k, msk in masks.items():
        tl = np.fft.irfft(spec_l * msk, n=n_fft, axis=1).astype(np.float32) * win[None, :]
        tr = np.fft.irfft(spec_r * msk, n=n_fft, axis=1).astype(np.float32) * win[None, :]
        bl = np.zeros(total_len, dtype=np.float32)
        br = np.zeros(total_len, dtype=np.float32)
        for fi in range(n_frames):
            st_i = fi * hop
            bl[st_i:st_i + n_fft] += tl[fi]
            br[st_i:st_i + n_fft] += tr[fi]
        bl /= norm_buf
        br /= norm_buf
        out[k] = np.stack([bl[pad_len:pad_len + n_samples], br[pad_len:pad_len + n_samples]], axis=1)
    return out


def separate_stems_dsp(audio_path: str, out_dir: Path, progress_cb=None, num_stems: int = 4) -> tuple:
    """20 saniyelik düşük bellekli dilimler halinde 4 veya 6 tam faz-uyumlu WAV kanalı üretir."""
    defs = get_stem_defs(num_stems)
    n_st = len(defs)
    if progress_cb:
        progress_cb(12, "Ses dosyası çözümleniyor (PCM 44.1 kHz)...")
    pcm, sr = decode_audio_to_stereo_f32(audio_path, sr=44100)
    n_tot = pcm.shape[0]
    dur_sec = n_tot / float(sr)

    chunk_samples = sr * 20
    overlap = sr * 1
    acc = {k: np.zeros((n_tot, 2), dtype=np.float32) for k, _, _, _ in defs}
    w_acc = np.zeros((n_tot, 1), dtype=np.float32)

    pos = 0
    step = max(sr * 5, chunk_samples - overlap)
    total_chunks = max(1, math.ceil(max(1, n_tot - overlap) / float(step)))
    ci = 0
    while pos < n_tot:
        ci += 1
        end = min(n_tot, pos + chunk_samples)
        sub = pcm[pos:end]
        if progress_cb:
            pct = 15 + int((ci / float(total_chunks)) * 45)
            progress_cb(min(60, pct), f"Enstrüman kanalları ayrıştırılıyor (Bölüm {ci}/{total_chunks})...")
        part_out = _stft_separate_chunk(sub, sr, num_stems=n_st)
        clen = end - pos
        wt = np.ones((clen, 1), dtype=np.float32)
        if pos > 0:
            fl = min(overlap, clen // 2)
            wt[:fl, 0] = np.linspace(0.0, 1.0, fl, dtype=np.float32)
        if end < n_tot:
            fl = min(overlap, clen // 2)
            wt[-fl:, 0] = np.linspace(1.0, 0.0, fl, dtype=np.float32)
        for k in acc:
            acc[k][pos:end] += part_out[k] * wt
        w_acc[pos:end] += wt
        if end >= n_tot:
            break
        pos += step

    w_acc = np.maximum(w_acc, 1e-6)
    stems_info = {}
    out_dir.mkdir(parents=True, exist_ok=True)
    for idx, (k, lbl_tr, lbl_en, col) in enumerate(defs):
        if progress_cb:
            progress_cb(62 + idx * 4, f"Kanal kaydediliyor: {lbl_tr}...")
        wav_p = str(out_dir / f"{k}.wav")
        save_stereo_f32_wav(wav_p, acc[k] / w_acc, sr=sr)
        peaks, sdur = extract_waveform_and_duration(wav_p, num_bars=180)
        stems_info[k] = {
            "key": k,
            "label_tr": lbl_tr,
            "label_en": lbl_en,
            "color": col,
            "path": wav_p,
            "peaks": peaks,
            "duration_sec": sdur or dur_sec,
        }
    return stems_info, f"DSP STFT {n_st}-Kanal", dur_sec


# =============================================================================
# Pure-Python Standard MIDI File (SMF) Okuyucu & Yazıcı + Spektral MIDI/Akor Çıkarıcı
# =============================================================================
def _vlq_encode(n: int) -> bytes:
    n = max(0, int(n))
    buf = [n & 0x7F]
    n >>= 7
    while n:
        buf.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(buf))


def _vlq_decode(buf: bytes, pos: int) -> tuple:
    val = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            break
    return val, pos


def parse_midi_file_to_notes(midi_path: str) -> list:
    """Herhangi bir .mid (SMF Type 0/1) dosyasından zamanlı Piano Roll nota listesi çıkarır."""
    if not midi_path or not os.path.isfile(midi_path):
        return []
    raw = Path(midi_path).read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        return []
    _fmt, n_tracks, division = struct.unpack(">HHH", raw[8:14])
    tpq = max(1, division & 0x7FFF)

    tempo_changes = [(0, 500000)]  # (tick, usec_per_quarter)
    raw_notes = []  # (start_tick, end_tick, pitch, vel, trk_idx)

    pos = 14
    for t_idx in range(n_tracks):
        if pos + 8 > len(raw) or raw[pos:pos + 4] != b"MTrk":
            break
        tlen = struct.unpack(">I", raw[pos + 4:pos + 8])[0]
        pos += 8
        tend = min(len(raw), pos + tlen)
        tick = 0
        running_status = 0
        active = {}  # (ch, pitch) -> (start_tick, vel)

        while pos < tend:
            delta, pos = _vlq_decode(raw, pos)
            tick += delta
            if pos >= tend:
                break
            status = raw[pos]
            if status < 0x80:
                status = running_status
            else:
                pos += 1
                if status < 0xF0:
                    running_status = status

            if status == 0xFF:  # Meta event
                if pos >= tend:
                    break
                mtype = raw[pos]; pos += 1
                mlen, pos = _vlq_decode(raw, pos)
                mdata = raw[pos:pos + mlen]
                pos += mlen
                if mtype == 0x51 and len(mdata) == 3:
                    us = (mdata[0] << 16) | (mdata[1] << 8) | mdata[2]
                    tempo_changes.append((tick, max(100000, us)))
            elif status in (0xF0, 0xF7):
                slen, pos = _vlq_decode(raw, pos)
                pos += slen
            else:
                ev = status & 0xF0
                ch = status & 0x0F
                if ev in (0xC0, 0xD0):
                    pos += 1
                else:
                    if pos + 2 > tend:
                        break
                    d1, d2 = raw[pos], raw[pos + 1]
                    pos += 2
                    if ev == 0x90 and d2 > 0:
                        if (ch, d1) in active:
                            st_t, sv = active.pop((ch, d1))
                            raw_notes.append((st_t, tick, d1, sv, t_idx))
                        active[(ch, d1)] = (tick, d2)
                    elif ev == 0x80 or (ev == 0x90 and d2 == 0):
                        if (ch, d1) in active:
                            st_t, sv = active.pop((ch, d1))
                            raw_notes.append((st_t, max(st_t + 1, tick), d1, sv, t_idx))
        for (_ch, pitch), (st_t, sv) in active.items():
            raw_notes.append((st_t, st_t + tpq // 2, pitch, sv, t_idx))
        pos = tend

    tempo_changes.sort(key=lambda x: x[0])

    def _tick_to_sec(tk: int) -> float:
        sec = 0.0
        prev_tk = 0
        cur_us = 500000
        for ct, cus in tempo_changes:
            if ct >= tk:
                break
            sec += ((ct - prev_tk) / float(tpq)) * (cur_us / 1_000_000.0)
            prev_tk = ct
            cur_us = cus
        sec += ((tk - prev_tk) / float(tpq)) * (cur_us / 1_000_000.0)
        return round(sec, 3)

    notes = []
    for st_t, en_t, pitch, vel, t_idx in raw_notes:
        s0 = _tick_to_sec(st_t)
        s1 = max(s0 + 0.06, _tick_to_sec(en_t))
        notes.append({
            "start": s0,
            "end": s1,
            "pitch": int(pitch),
            "vel": int(vel),
            "layer": "bass" if int(pitch) < 52 else "melody",
        })
    notes.sort(key=lambda x: (x["start"], x["pitch"]))
    return notes


def write_notes_to_midi(notes: list, dst_path: str, bpm: int = 120):
    """Nota listesini standart .mid (SMF Type 0) dosyası olarak yazar."""
    tpq = 480
    usecs = int(round(60_000_000 / max(40, min(240, int(bpm or 120)))))
    events = [(0, bytes([0xFF, 0x51, 0x03, (usecs >> 16) & 0xFF, (usecs >> 8) & 0xFF, usecs & 0xFF]))]

    for nt in notes:
        st_tick = max(0, int(round(nt["start"] * (tpq * 1_000_000.0 / usecs))))
        en_tick = max(st_tick + 30, int(round(nt["end"] * (tpq * 1_000_000.0 / usecs))))
        ch = 1 if nt.get("layer") == "bass" else 0
        p = max(21, min(108, int(nt["pitch"])))
        v = max(25, min(127, int(nt.get("vel", 92))))
        events.append((st_tick, bytes([0x90 | ch, p, v])))
        events.append((en_tick, bytes([0x80 | ch, p, 0])))

    events.sort(key=lambda x: x[0])
    body = bytearray()
    prev = 0
    for tk, ev_b in events:
        body.extend(_vlq_encode(tk - prev))
        body.extend(ev_b)
        prev = tk
    body.extend(b"\x00\xFF\x2F\x00")

    hdr = b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpq)
    trk = b"MTrk" + struct.pack(">I", len(body)) + bytes(body)
    Path(dst_path).parent.mkdir(parents=True, exist_ok=True)
    Path(dst_path).write_bytes(hdr + trk)


def extract_spectral_midi_and_chords(audio_path: str, out_midi_path: str, bpm_hint: int = 120) -> tuple:
    """Saf NumPy spektral tepe + chroma eşleştirmesiyle hızlı çok-katmanlı MIDI (Melodi + Bas) ve akor dizisi çıkarır."""
    pcm, sr = decode_audio_to_stereo_f32(audio_path, sr=22050)
    mono = 0.5 * (pcm[:, 0] + pcm[:, 1])
    n_fft = 4096
    hop = 2048  # ~93 ms çözünürlük
    if len(mono) < n_fft:
        return [], []

    n_frames = 1 + (len(mono) - n_fft) // hop
    win = np.hanning(n_fft).astype(np.float32)
    s0 = mono.strides[0]
    frames = np.lib.stride_tricks.as_strided(mono, shape=(n_frames, n_fft), strides=(hop * s0, s0))
    spec = np.abs(np.fft.rfft(frames * win[None, :], axis=1)).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))

    # Her MIDI perdesi (36..84) için frekans bin aralığı haritası
    midi_bins = {}
    for mp in range(36, 85):
        f_lo = 440.0 * (2.0 ** ((mp - 0.45 - 69.0) / 12.0))
        f_hi = 440.0 * (2.0 ** ((mp + 0.45 - 69.0) / 12.0))
        idx = np.where((freqs >= f_lo) & (freqs <= f_hi))[0]
        if len(idx):
            midi_bins[mp] = idx

    pitch_energy = np.zeros((n_frames, 85), dtype=np.float32)
    for mp, idx in midi_bins.items():
        pitch_energy[:, mp] = spec[:, idx].max(axis=1)

    frame_dt = hop / float(sr)
    # Melodi (52..84) ve Bas (36..51) katmanları için akıllı nota takibi
    notes = []
    for layer_name, lo_p, hi_p, thresh_q in (("melody", 52, 84, 72), ("bass", 36, 51, 74)):
        sub = pitch_energy[:, lo_p:hi_p + 1]
        if sub.size == 0:
            continue
        nz = sub[sub > 1e-4]
        if nz.size == 0:
            continue
        thr = float(np.percentile(nz, thresh_q)) * 0.85
        cur_p = -1
        cur_st = 0
        cur_peak = 0.0
        for fi in range(n_frames):
            row = sub[fi]
            best_off = int(np.argmax(row))
            best_v = float(row[best_off])
            best_p = (lo_p + best_off) if best_v >= thr else -1
            if best_p == cur_p and cur_p >= 0:
                cur_peak = max(cur_peak, best_v)
            else:
                if cur_p >= 0 and (fi - cur_st) >= 2:
                    notes.append({
                        "start": round(cur_st * frame_dt, 3),
                        "end": round(fi * frame_dt, 3),
                        "pitch": int(cur_p),
                        "vel": int(min(120, max(55, 55 + (cur_peak / max(thr, 1e-4)) * 28))),
                        "layer": layer_name,
                    })
                cur_p = best_p
                cur_st = fi
                cur_peak = best_v
        if cur_p >= 0 and (n_frames - cur_st) >= 2:
            notes.append({
                "start": round(cur_st * frame_dt, 3),
                "end": round(n_frames * frame_dt, 3),
                "pitch": int(cur_p),
                "vel": 85,
                "layer": layer_name,
            })

    # Chroma tabanlı akor tespiti (~2.0 saniye pencere)
    chroma = np.zeros((n_frames, 12), dtype=np.float32)
    for mp in range(36, 85):
        chroma[:, mp % 12] += pitch_energy[:, mp]

    maj_tpl = np.array([1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0], dtype=np.float32)
    min_tpl = np.array([1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 0], dtype=np.float32)
    win_f = max(4, int(round(2.0 / frame_dt)))
    chords = []
    last_lbl = ""
    for st_f in range(0, n_frames, win_f):
        vec = chroma[st_f:st_f + win_f].mean(axis=0)
        if float(vec.sum()) < 1e-4:
            continue
        vec = vec / (np.linalg.norm(vec) + 1e-8)
        best_s, best_c = -1.0, ""
        for root in range(12):
            s_maj = float(np.dot(vec, np.roll(maj_tpl, root)))
            s_min = float(np.dot(vec, np.roll(min_tpl, root)))
            if s_maj > best_s:
                best_s, best_c = s_maj, _NOTE_NAMES[root]
            if s_min > best_s:
                best_s, best_c = s_min, f"{_NOTE_NAMES[root]}m"
        if best_c and best_c != last_lbl:
            chords.append({"time": round(st_f * frame_dt, 2), "label": best_c})
            last_lbl = best_c

    notes.sort(key=lambda x: (x["start"], x["pitch"]))
    write_notes_to_midi(notes, out_midi_path, bpm=bpm_hint or 120)
    return notes, chords


def _extract_chords_from_abc(abc_text: str, duration_sec: float) -> list:
    found = re.findall(r'"([A-G][#b]?m?(?:7|maj7|min7|dim|aug|sus[24])?)"', abc_text or "")
    if not found:
        return []
    step = max(0.5, float(duration_sec or 30.0) / float(len(found)))
    out = []
    for idx, c in enumerate(found):
        if not out or out[-1]["label"] != c:
            out.append({"time": round(idx * step, 2), "label": c})
    return out


class StemMidiExtractionWorker(QThread):
    """Arka planda 4-Kanal Enstrüman Ayrıştırma + AI/Spektral MIDI & Akor çıkarımını yürütür."""
    progress = pyqtSignal(int, str)
    finished_bundle = pyqtSignal(bool, str, dict)

    def __init__(self, track: dict, num_stems: int = 4, engine_mode: str = "dsp", parent=None):
        super().__init__(parent)
        self.track = dict(track)
        self.num_stems = 6 if int(num_stems or 4) >= 6 else 4
        self.engine_mode = str(engine_mode or "dsp").strip().lower()

    def run(self):
        tid = self.track.get("id", "track")
        src = self.track.get("path", "")
        if not src or not os.path.isfile(src):
            self.finished_bundle.emit(False, "Ses dosyası bulunamadı.", {})
            return

        out_dir = get_track_stem_dir(tid)
        out_dir.mkdir(parents=True, exist_ok=True)

        try:
            # 1) Enstrüman Kanalları Ayrıştırma (İsteğe bağlı Demucs AI veya hızlı DSP STFT)
            stems_info = None
            stem_engine = ""
            dur_sec = 0.0
            if self.engine_mode in ("demucs", "auto"):
                try:
                    from core.music.studio_tools import detect_demucs_cli, separate_stems_demucs
                    if detect_demucs_cli():
                        stems_info, stem_engine, dur_sec = separate_stems_demucs(
                            src, out_dir, progress_cb=lambda p, m: self.progress.emit(p, m), num_stems=self.num_stems
                        )
                    elif self.engine_mode == "demucs":
                        self.progress.emit(10, "Demucs bulunamadı — hızlı DSP STFT motoruna geçiliyor...")
                except Exception as exc:
                    self.progress.emit(10, f"Demucs atlandı ({str(exc)[:60]}) — DSP STFT çalışıyor...")
            if not stems_info:
                stems_info, stem_engine, dur_sec = separate_stems_dsp(
                    src, out_dir, progress_cb=lambda p, m: self.progress.emit(p, m), num_stems=self.num_stems
                )

            # 2) MIDI & Akor Çıkarımı (Önce kurulu AI SheetSage2 / yue-transcribe, yoksa Spektral MIDI)
            midi_path = str(out_dir / "melody.mid")
            abc_path = str(out_dir / "score.abc")
            midi_engine = "Spektral Polifonik MIDI"
            notes = []
            chords = []
            abc_text = ""

            self.progress.emit(80, "MIDI notaları ve akorlar çıkarılıyor (AI SheetSage2 / Spektral)...")
            try:
                from core.music.analyzer import MusicAudioAnalyzerWorker, abc_to_midi
                box = {}
                aw = MusicAudioAnalyzerWorker(src, do_understand=False, do_transcribe=True)
                aw.finished_analysis.connect(lambda r, e: box.update({"res": r, "err": e}), Qt.ConnectionType.DirectConnection)
                aw.run()
                abc_cand = (box.get("res") or {}).get("abc_score", "").strip()
                if abc_cand:
                    abc_text = abc_cand
                    Path(abc_path).write_text(abc_text + "\n", encoding="utf-8")
                    ok_m, _ = abc_to_midi(abc_text, midi_path)
                    if ok_m and os.path.isfile(midi_path):
                        notes = parse_midi_file_to_notes(midi_path)
                        chords = _extract_chords_from_abc(abc_text, dur_sec)
                        if notes:
                            midi_engine = "AI SheetSage2 (yue-transcribe)"
            except Exception:
                pass

            if not notes:
                self.progress.emit(88, "Spektral polifonik MIDI & akor analizi çalışıyor...")
                notes, chords = extract_spectral_midi_and_chords(
                    src, midi_path, bpm_hint=int(self.track.get("bpm") or 120)
                )
            elif not chords:
                _, chords = extract_spectral_midi_and_chords(
                    src, str(out_dir / "_chords_tmp.mid"), bpm_hint=int(self.track.get("bpm") or 120)
                )
                try:
                    (out_dir / "_chords_tmp.mid").unlink(missing_ok=True)
                except Exception:
                    pass

            st = os.stat(src)
            bundle = {
                "decoder_version": STEM_DECODER_VERSION,
                "track_id": tid,
                "src_path": os.path.abspath(src),
                "src_size": st.st_size,
                "duration_sec": dur_sec,
                "num_stems": self.num_stems,
                "stem_engine": stem_engine,
                "midi_engine": midi_engine,
                "stems": stems_info,
                "midi_path": midi_path if os.path.isfile(midi_path) else "",
                "abc_path": abc_path if os.path.isfile(abc_path) else "",
                "notes": notes[:1600],
                "chords": chords[:120],
            }
            (out_dir / "meta.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False), encoding="utf-8")
            self.progress.emit(100, "Tamamlandı!")
            self.finished_bundle.emit(True, "Kanallar ve MIDI hazır.", bundle)
        except Exception as e:
            self.finished_bundle.emit(False, f"Ayrıştırma hatası: {e}", {})
