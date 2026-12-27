import os
import math
import wave
import array
import shutil
import subprocess
from pathlib import Path
from core.config_manager import ConfigManager
from core.logger import get_logger

logger = get_logger("music.audio_utils")

DEFAULT_MUSIC_OUTPUT_DIR = Path(os.path.expanduser("~/Music/LinuxAIStudio"))
WAVEFORM_BARS = 240


def get_music_output_dir() -> Path:
    custom = ConfigManager().get("music_output_dir", "")
    out = Path(custom) if custom else DEFAULT_MUSIC_OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    return out


def _normalize_waveform_bins(vals: list) -> list:
    if not vals:
        return [0.15] * WAVEFORM_BARS
    s = sorted(vals)
    ref = s[min(len(s) - 1, int(len(s) * 0.97))] or max(s) or 1.0
    out = []
    for v in vals:
        r = min(1.0, max(0.0, v / ref))
        shaped = 0.06 + 0.94 * (r ** 1.15)
        out.append(round(shaped, 3))
    return out


def extract_waveform_and_duration(audio_path: str, num_bars: int = WAVEFORM_BARS) -> tuple:
    """Yüksek çözünürlüklü (240 çubuk) dinamik RMS+Peak harmanlı dalga formu ve gerçek süre döndürür."""
    if not audio_path or not os.path.isfile(audio_path):
        return [0.18] * num_bars, 0.0

    ext = Path(audio_path).suffix.lower()
    duration_sec = 0.0

    if ext == ".wav":
        try:
            with wave.open(audio_path, "rb") as wf:
                nch = max(1, wf.getnchannels())
                sw = wf.getsampwidth()
                fr = wf.getframerate() or 44100
                nframes = wf.getnframes()
                duration_sec = nframes / float(fr)
                if sw in (2, 3, 4) and nframes >= num_bars:
                    import numpy as np
                    seg_frames = nframes // num_bars
                    sample_frames = min(seg_frames, 3072)
                    bins = []
                    frame_b = sw * nch
                    for i in range(num_bars):
                        wf.setpos(i * seg_frames)
                        raw = wf.readframes(sample_frames)
                        usable = len(raw) - (len(raw) % frame_b)
                        if usable <= 0:
                            bins.append(0.0)
                            continue
                        raw = raw[:usable]
                        if sw == 2:
                            vals = np.frombuffer(raw, dtype="<i2").astype(np.float32)[::nch] / 32768.0
                        elif sw == 3:
                            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)[::nch]
                            vals = (
                                b[:, 0].astype(np.int32)
                                | (b[:, 1].astype(np.int32) << 8)
                                | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
                            ).astype(np.float32) / 8388608.0
                        else:
                            vals = np.frombuffer(raw, dtype="<i4").astype(np.float32)[::nch] / 2147483648.0
                        if vals.size == 0:
                            bins.append(0.0)
                            continue
                        rms = float(np.sqrt(np.mean(vals * vals)))
                        pk = float(np.max(np.abs(vals)))
                        bins.append(0.62 * rms + 0.38 * pk)
                    return _normalize_waveform_bins(bins), round(duration_sec, 2)
        except Exception:
            pass

    if shutil.which("ffmpeg"):
        try:
            cmd = ["ffmpeg", "-v", "error", "-i", audio_path, "-ac", "1", "-ar", "4000", "-f", "s16le", "-"]
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=14)
            if len(out) >= num_bars * 2:
                arr = array.array("h")
                arr.frombytes(out[: len(out) - (len(out) % 2)])
                if duration_sec <= 0.0:
                    duration_sec = len(arr) / 4000.0
                bin_sz = max(1, len(arr) // num_bars)
                bins = []
                for i in range(num_bars):
                    seg = arr[i * bin_sz : (i + 1) * bin_sz]
                    if not seg:
                        bins.append(0.0)
                        continue
                    sq_sum = 0.0
                    peak = 0
                    for x in seg:
                        ax = -x if x < 0 else x
                        if ax > peak:
                            peak = ax
                        sq_sum += ax * ax
                    rms = math.sqrt(sq_sum / len(seg)) / 32768.0
                    pk = peak / 32768.0
                    bins.append(0.62 * rms + 0.38 * pk)
                return _normalize_waveform_bins(bins), round(duration_sec, 2)
        except Exception:
            pass

    seed_val = sum(ord(c) for c in os.path.basename(audio_path))
    fallback = [round(0.14 + 0.72 * abs(math.sin((i * 0.19) + seed_val) * math.cos(i * 0.07)), 3) for i in range(num_bars)]
    return fallback, round(duration_sec, 2)


def export_audio_format(src_path: str, dst_path: str, target_fmt: str, normalize: bool = False, metadata: dict = None) -> tuple:
    """Ses dosyasını WAV, MP3 (320k), Mastered MP3 (-14 LUFS), OGG (Vorbis) veya FLAC olarak dışa aktarır."""
    fmt = target_fmt.lower().strip().lstrip(".")
    if not src_path or not os.path.isfile(src_path):
        return False, "Kaynak ses dosyası bulunamadı."

    src_ext = Path(src_path).suffix.lower().lstrip(".")
    if src_ext == fmt and not normalize:
        try:
            shutil.copy2(src_path, dst_path)
            return True, f"{fmt.upper()} olarak kaydedildi: {Path(dst_path).name}"
        except Exception as e:
            return False, str(e)

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False, "Dönüştürme / mastering için sistemde 'ffmpeg' kurulu olmalıdır (sudo apt install ffmpeg)."

    cmd = [ffmpeg_bin, "-y", "-v", "error", "-i", src_path]
    if normalize:
        cmd.extend(["-af", "loudnorm=I=-14:TP=-1.0:LRA=11"])
    if fmt == "mp3":
        cmd.extend(["-codec:a", "libmp3lame", "-b:a", "320k"])
    elif fmt == "ogg":
        cmd.extend(["-codec:a", "libvorbis", "-q:a", "9"])
    elif fmt == "flac":
        cmd.extend(["-codec:a", "flac", "-compression_level", "5"])
    else:
        cmd.extend(["-codec:a", "pcm_s16le"])

    if isinstance(metadata, dict):
        if metadata.get("title"):
            cmd.extend(["-metadata", f"title={str(metadata['title'])[:120]}"])
        if metadata.get("model_name"):
            cmd.extend(["-metadata", f"artist=Linux AI Studio ({metadata['model_name']})"])
        if metadata.get("engine"):
            cmd.extend(["-metadata", f"album={str(metadata['engine']).upper()}"])
        if int(metadata.get("bpm") or 0) > 0:
            cmd.extend(["-metadata", f"TBPM={int(metadata['bpm'])}"])
        comment_parts = []
        if metadata.get("prompt"):
            comment_parts.append(f"Prompt: {str(metadata['prompt'])[:300]}")
        if metadata.get("musical_key") and metadata.get("musical_key") != "Auto":
            comment_parts.append(f"Key: {metadata['musical_key']}")
        if int(metadata.get("seed", -1)) >= 0:
            comment_parts.append(f"Seed: {metadata['seed']}")
        if comment_parts:
            cmd.extend(["-metadata", "comment=" + " | ".join(comment_parts)])
    cmd.append(dst_path)

    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
        if proc.returncode == 0 and os.path.isfile(dst_path):
            tag = f"{fmt.upper()} Mastered (-14 LUFS)" if normalize else fmt.upper()
            return True, f"{tag} olarak dışa aktarıldı: {Path(dst_path).name}"
        return False, f"ffmpeg hatası: {(proc.stderr or '').strip()[:200]}"
    except Exception as e:
        return False, str(e)


def eliminate_mid_track_silent_gaps(audio_path: str, max_silence_sec: float = 2.8, silence_db: float = -54.0, crossfade_sec: float = 0.30) -> bool:
    """
    Parça ortasında oluşan uzun ölü dijital sessizlikleri (-54 dB altı) tespit edip
    giriş/çıkışa dokunmadan crossfade ile temizce birleştirir (WAV 16-bit doğrudan işlenir).
    """
    if not audio_path or not os.path.isfile(audio_path):
        return False
    if Path(audio_path).suffix.lower() != ".wav":
        return False
    try:
        import numpy as np
        with wave.open(audio_path, "rb") as wf:
            n_ch = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            raw_bytes = wf.readframes(n_frames)

        if sampwidth != 2 or n_frames < sr * 6:
            return False

        pcm = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32).reshape((-1, n_ch))
        total_frames = pcm.shape[0]
        win_frames = max(256, int(sr * 0.05))
        n_wins = total_frames // win_frames
        if n_wins < 40:
            return False

        trimmed = pcm[:n_wins * win_frames].reshape((n_wins, win_frames, n_ch))
        rms_per_win = np.sqrt(np.mean(trimmed ** 2, axis=(1, 2)))
        thresh_amp = 32768.0 * (10.0 ** (silence_db / 20.0))
        is_silent = rms_per_win < thresh_amp

        min_silent_wins = max(10, int(max_silence_sec / 0.05))
        intro_guard = int(2.0 / 0.05)
        outro_guard = max(intro_guard + 1, n_wins - int(2.5 / 0.05))

        gaps = []
        i = intro_guard
        while i < outro_guard:
            if is_silent[i]:
                j = i
                while j < outro_guard and is_silent[j]:
                    j += 1
                if (j - i) >= min_silent_wins:
                    gaps.append((i, j))
                i = j
            else:
                i += 1
        if not gaps:
            return False

        keep_pad = int(sr * 0.14)
        cf_frames = max(64, int(sr * crossfade_sec))
        segments = []
        cursor = 0
        for gs, ge in gaps:
            cut_s = min(total_frames, gs * win_frames + keep_pad)
            cut_e = max(cut_s, ge * win_frames - keep_pad)
            if cut_e > cut_s + cf_frames:
                segments.append(pcm[cursor:cut_s])
                cursor = cut_e
        segments.append(pcm[cursor:])
        if len(segments) <= 1:
            return False

        out_arr = segments[0]
        for nxt in segments[1:]:
            if len(out_arr) > cf_frames and len(nxt) > cf_frames:
                fo = np.linspace(1.0, 0.0, cf_frames, dtype=np.float32)[:, None]
                fi = np.linspace(0.0, 1.0, cf_frames, dtype=np.float32)[:, None]
                blended = out_arr[-cf_frames:] * fo + nxt[:cf_frames] * fi
                out_arr = np.vstack([out_arr[:-cf_frames], blended, nxt[cf_frames:]])
            else:
                out_arr = np.vstack([out_arr, nxt])

        out_pcm16 = np.clip(out_arr, -32767, 32767).astype(np.int16)
        with wave.open(audio_path, "wb") as wf_out:
            wf_out.setnchannels(n_ch)
            wf_out.setsampwidth(2)
            wf_out.setframerate(sr)
            wf_out.writeframes(out_pcm16.tobytes())
        return True
    except Exception:
        return False


def process_audio_mastering(
    src_path: str,
    dst_path: str,
    trim_start: float = 0.0,
    trim_end: float = 0.0,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    bass_db: float = 0.0,
    mid_db: float = 0.0,
    treble_db: float = 0.0,
    stereo_width: float = 1.0,
    reverb_amt: float = 0.0,
    speed_rate: float = 1.0,
    pitch_semitones: float = 0.0,
    normalize_lufs: bool = False,
    total_duration: float = 0.0,
    metadata: dict = None,
) -> tuple:
    """FFmpeg DSP zinciri ile yıkıcı olmayan Mastering, 3-Bant EQ, Trim, Fade, Stereo, Reverb, Pitch Shift ve Tempo uygular."""
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "Mastering için sistemde 'ffmpeg' kurulu olmalıdır."
    if not os.path.isfile(src_path):
        return False, "Kaynak ses dosyası bulunamadı."

    cmd = [ffmpeg, "-y"]
    start_s = max(0.0, float(trim_start or 0.0))
    end_s = max(0.0, float(trim_end or 0.0))
    if start_s > 0.05:
        cmd.extend(["-ss", f"{start_s:.3f}"])
    if end_s > start_s + 0.5:
        cmd.extend(["-to", f"{end_s:.3f}"])
    cmd.extend(["-i", src_path])

    af = []
    if abs(float(bass_db)) >= 0.2:
        af.append(f"bass=g={float(bass_db):.1f}:f=100:w=0.6")
    if abs(float(mid_db)) >= 0.2:
        af.append(f"equalizer=f=1000:t=q:w=1.1:g={float(mid_db):.1f}")
    if abs(float(treble_db)) >= 0.2:
        af.append(f"treble=g={float(treble_db):.1f}:f=8000:w=0.6")

    sw = max(0.2, min(2.5, float(stereo_width or 1.0)))
    if abs(sw - 1.0) >= 0.05:
        af.append(f"extrastereo=m={sw:.2f}")

    rv = max(0.0, min(1.0, float(reverb_amt or 0.0)))
    if rv >= 0.05:
        dec1 = round(0.18 + rv * 0.32, 2)
        dec2 = round(0.10 + rv * 0.22, 2)
        af.append(f"aecho=0.82:0.86:55|110:{dec1}|{dec2}")

    sp = max(0.5, min(2.0, float(speed_rate or 1.0)))
    semi = max(-12.0, min(12.0, float(pitch_semitones or 0.0)))
    if abs(semi) >= 0.1:
        # Yarım ton (Pitch Shift): hızı bozmadan perdeyi kaydır (asetrate + aresample + telafi atempo)
        pitch_ratio = 2.0 ** (semi / 12.0)
        new_sr = max(11025, min(192000, int(round(44100 * pitch_ratio))))
        af.append(f"aresample=44100,asetrate={new_sr},aresample=44100")
        eff_tempo = sp / pitch_ratio
        # atempo filtresi 0.5..2.0 aralığı ister -> büyük kaymalarda zincirle
        while eff_tempo > 2.0:
            af.append("atempo=2.0")
            eff_tempo /= 2.0
        while eff_tempo < 0.5:
            af.append("atempo=0.5")
            eff_tempo /= 0.5
        if abs(eff_tempo - 1.0) >= 0.01:
            af.append(f"atempo={eff_tempo:.4f}")
    elif abs(sp - 1.0) >= 0.02:
        af.append(f"atempo={sp:.2f}")

    eff_dur = (end_s - start_s) if (end_s > start_s + 0.5) else max(0.0, float(total_duration or 0.0) - start_s)
    if eff_dur > 0:
        eff_dur = eff_dur / sp

    fi = max(0.0, float(fade_in or 0.0))
    fo = max(0.0, float(fade_out or 0.0))
    if fi >= 0.1:
        af.append(f"afade=t=in:st=0:d={fi:.2f}")
    if fo >= 0.1 and eff_dur > fo + 0.2:
        af.append(f"afade=t=out:st={max(0.0, eff_dur - fo):.2f}:d={fo:.2f}")

    if normalize_lufs:
        af.append("loudnorm=I=-14:TP=-1.0:LRA=11")

    if af:
        cmd.extend(["-af", ",".join(af)])

    ext = Path(dst_path).suffix.lower().lstrip(".")
    if ext == "mp3":
        cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
    elif ext == "flac":
        cmd.extend(["-c:a", "flac"])
    elif ext == "ogg":
        cmd.extend(["-c:a", "libvorbis", "-q:a", "8"])
    else:
        cmd.extend(["-c:a", "pcm_s16le"])

    if isinstance(metadata, dict):
        if metadata.get("title"):
            cmd.extend(["-metadata", f"title={str(metadata['title'])[:120]}"])
        if metadata.get("model_name"):
            cmd.extend(["-metadata", f"artist=Linux AI Studio ({metadata['model_name']})"])
        if int(metadata.get("bpm") or 0) > 0:
            cmd.extend(["-metadata", f"TBPM={int(metadata['bpm'])}"])

    cmd.append(dst_path)
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
        if res.returncode == 0 and os.path.isfile(dst_path):
            return True, f"Mastering tamamlandı: {os.path.basename(dst_path)}"
        return False, f"FFmpeg hatası: {(res.stderr or '')[-240:]}"
    except Exception as e:
        return False, str(e)


def inspect_audio_quality(audio_path: str) -> dict:
    """
    Ortak Ses Kalite Kapısı (Audio QA Gate):
    Üretilen WAV/MP3/FLAC/OGG dosyasının RMS, tepe genlik, clipping oranı ve süresini ölçer;
    sessiz/NaN veya aşırı patlamış (clipped) çıktıları tespit eder.
    """
    result = {
        "ok": True,
        "issue": "",
        "rms": 0.0,
        "peak": 0.0,
        "clip_ratio": 0.0,
        "duration_sec": 0.0,
    }
    if not audio_path or not os.path.isfile(audio_path):
        result["ok"] = False
        result["issue"] = "missing"
        return result

    try:
        import numpy as np
        p = Path(audio_path)
        vals = None
        sr = 44100
        n_ch = 2

        if p.suffix.lower() == ".wav":
            with wave.open(str(p), "rb") as wf:
                n_ch = max(1, wf.getnchannels())
                sw = wf.getsampwidth()
                sr = wf.getframerate() or 44100
                n_frames = wf.getnframes()
                raw = wf.readframes(n_frames)
            result["duration_sec"] = round(n_frames / float(sr), 2)
            if not raw:
                result["ok"] = False
                result["issue"] = "silent"
                return result
            if sw == 2:
                vals = np.frombuffer(raw[: len(raw) - (len(raw) % 2)], dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 3:
                rem = len(raw) % 3
                b = np.frombuffer(raw[: len(raw) - rem], dtype=np.uint8).reshape(-1, 3)
                vals = (
                    b[:, 0].astype(np.int32)
                    | (b[:, 1].astype(np.int32) << 8)
                    | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
                ).astype(np.float32) / 8388608.0
            elif sw == 4:
                vals = np.frombuffer(raw[: len(raw) - (len(raw) % 4)], dtype=np.int32).astype(np.float32) / 2147483648.0

        if vals is None and shutil.which("ffmpeg"):
            r = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(p), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20,
            )
            if r.returncode == 0 and r.stdout:
                vals = np.frombuffer(r.stdout[: len(r.stdout) - (len(r.stdout) % 2)], dtype=np.int16).astype(np.float32) / 32768.0
                result["duration_sec"] = round(len(vals) / 16000.0, 2)

        if vals is None or vals.size == 0:
            return result

        if not np.all(np.isfinite(vals)):
            result["ok"] = False
            result["issue"] = "nan"
            return result

        abs_v = np.abs(vals)
        rms = float(np.sqrt(np.mean(vals * vals)))
        peak = float(np.max(abs_v))
        clip_ratio = float(np.mean(abs_v >= 0.995))

        result["rms"] = round(rms, 5)
        result["peak"] = round(peak, 4)
        result["clip_ratio"] = round(clip_ratio, 5)

        if rms < 0.0003:
            result["ok"] = False
            result["issue"] = "silent"
        elif rms > 0.85 or clip_ratio > 0.08:
            result["ok"] = False
            result["issue"] = "clipped"
        elif 0.0 < result["duration_sec"] < 1.0:
            result["ok"] = False
            result["issue"] = "short"
        return result
    except Exception as e:
        logger.debug("Ses kalite analizi atlandı (%s): %s", audio_path, e)
        return result


def prepare_reference_audio(
    src_path: str,
    work_dir: Path,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    trim_silence: bool = True,
    normalize_lufs: bool = True,
) -> str:
    """
    Cover / Stil referans sesini motora vermeden önce baş/son sessizlikten arındırır
    ve -14 LUFS düzeyine normalize eder. FFmpeg yoksa veya hata olursa orijinali döndürür.
    """
    if not src_path or not os.path.isfile(src_path):
        return src_path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return src_path

    try:
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_wav = work_dir / "ref_prepared.wav"

        cmd = [ffmpeg, "-y", "-v", "error"]
        s_val = max(0.0, float(start_sec or 0.0))
        e_val = max(0.0, float(end_sec or 0.0))
        if s_val > 0.05:
            cmd.extend(["-ss", f"{s_val:.3f}"])
        if e_val > s_val + 1.0:
            cmd.extend(["-to", f"{e_val:.3f}"])
        cmd.extend(["-i", src_path])

        af = []
        if trim_silence and not (e_val > s_val + 1.0):
            af.append("silenceremove=start_periods=1:start_duration=0.15:start_threshold=-50dB")
        if normalize_lufs:
            af.append("loudnorm=I=-14:TP=-1.0:LRA=11")
        if af:
            cmd.extend(["-af", ",".join(af)])

        cmd.extend(["-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)])
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45)
        if proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 4096:
            return str(out_wav)
    except Exception as e:
        logger.debug("Referans ses ön-işleme atlandı: %s", e)
    return src_path

