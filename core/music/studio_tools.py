"""
Linux AI Studio — Müzik Studio İleri Prodüksiyon Araçları:
  1. Kusursuz Döngü (Seamless Crossfade Loop) & Fade-In / Fade-Out (Saf NumPy — FFmpeg olmadan da çalışır)
  2. DJ Crossfade Mixtape / Parça Birleştirici (2+ parçayı eşit-güç geçişiyle birleştirir)
  3. Albüm Kapağı Oluşturucu (Pillow yedek kapak) & Ses Meta Verisine Kapak Gömme (ID3/FLAC)
  4. Müzik Klibi / Ses Reaktif Visualizer MP4 Dışa Aktarma (16:9 YouTube & 9:16 Shorts/Reels)
  5. İsteğe Bağlı Yapay Zeka Tabanlı Stem Ayrıştırıcı Köprüsü (Demucs htdemucs / htdemucs_6s)
"""
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from core.music.audio_utils import extract_waveform_and_duration
from core.music.stem_midi import (
    decode_audio_to_stereo_f32,
    get_stem_defs,
    save_stereo_f32_wav,
)
from core.music.stem_mixer import soft_limit_stereo


# =====================================================================
# 1. KUSURSUZ DÖNGÜ (SEAMLESS CROSSFADE LOOP) & FADE-IN / FADE-OUT
# =====================================================================

def create_seamless_loop_wav(
    src_path: str,
    dst_path: str,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    crossfade_sec: float = 1.5,
    fade_in_sec: float = 0.0,
    fade_out_sec: float = 0.0,
    sr: int = 44100,
) -> tuple:
    """
    Seçilen aralığın son `crossfade_sec` kısmını başına eşit-güç (cos/sin) eğrisiyle
    yedirerek döngü sınırında sıfır çıtırtılı kusursuz bir Loop WAV dosyası üretir.
    """
    if not src_path or not os.path.isfile(src_path):
        return False, "Kaynak ses dosyası bulunamadı."
    try:
        pcm, actual_sr = decode_audio_to_stereo_f32(src_path, sr=sr)
        n_tot = pcm.shape[0]
        if n_tot < actual_sr // 2:
            return False, "Ses dosyası döngü oluşturmak için çok kısa."

        s_idx = max(0, min(n_tot - 1, int(round(max(0.0, float(start_sec or 0.0)) * actual_sr))))
        e_idx = n_tot if (not end_sec or float(end_sec) <= float(start_sec or 0.0) + 0.3) else min(n_tot, int(round(float(end_sec) * actual_sr)))
        seg = pcm[s_idx:e_idx].copy()
        n = seg.shape[0]
        if n < actual_sr // 2:
            return False, "Seçilen aralık en az 0.5 saniye olmalıdır."

        cf_frames = int(round(max(0.0, float(crossfade_sec or 0.0)) * actual_sr))
        cf_frames = min(cf_frames, n // 3)

        if cf_frames >= 64:
            # Kuyruğu kesip başlangıca eşit-güç crossfade ile yedir (döngü ucu başlangıçla birebir örtüşür)
            t = np.linspace(0.0, math.pi * 0.5, cf_frames, dtype=np.float32)[:, None]
            fade_in_w = np.sin(t)
            fade_out_w = np.cos(t)
            head = seg[:cf_frames]
            tail = seg[-cf_frames:]
            blended_head = head * fade_in_w + tail * fade_out_w
            out = np.vstack([blended_head, seg[cf_frames:-cf_frames]])
        else:
            out = seg

        # Opsiyonel giriş/çıkış yumuşatma (Fade-In / Fade-Out)
        fi_f = min(out.shape[0] // 2, int(round(max(0.0, float(fade_in_sec or 0.0)) * actual_sr)))
        if fi_f > 8:
            out[:fi_f] *= np.linspace(0.0, 1.0, fi_f, dtype=np.float32)[:, None]
        fo_f = min(out.shape[0] // 2, int(round(max(0.0, float(fade_out_sec or 0.0)) * actual_sr)))
        if fo_f > 8:
            out[-fo_f:] *= np.linspace(1.0, 0.0, fo_f, dtype=np.float32)[:, None]

        out = soft_limit_stereo(out, threshold=0.90, ceiling=0.98)
        save_stereo_f32_wav(dst_path, out, sr=actual_sr)
        dur = out.shape[0] / float(actual_sr)
        return True, f"Kusursuz döngü oluşturuldu ({dur:.1f} sn)."
    except Exception as exc:
        return False, str(exc)


# =====================================================================
# 2. DJ CROSSFADE MIXTAPE / PARÇA BİRLEŞTİRİCİ
# =====================================================================

def merge_tracks_crossfade_wav(
    track_paths: list,
    dst_path: str,
    crossfade_sec: float = 4.0,
    sr: int = 44100,
) -> tuple:
    """
    2 veya daha fazla ses dosyasını eşit-güç (cos/sin) DJ crossfade geçişleriyle
    tek bir kesintisiz stereo WAV seti halinde birleştirir.
    """
    valid = [p for p in (track_paths or []) if p and os.path.isfile(p)]
    if len(valid) < 2:
        return False, "Birleştirme için en az 2 geçerli ses dosyası seçin."
    try:
        cf_target = max(0.0, min(15.0, float(crossfade_sec or 0.0)))
        out = None
        for idx, p in enumerate(valid):
            arr, actual_sr = decode_audio_to_stereo_f32(p, sr=sr)
            if arr.shape[0] < 64:
                continue
            # Her parçayı nazikçe aynı tavan seviyesine yaklaştır (sert zıplama olmasın)
            pk = float(np.max(np.abs(arr))) if arr.size else 0.0
            if pk > 0.05:
                arr = arr * min(1.35, 0.92 / pk)
            if out is None:
                out = arr
                continue
            cf_frames = int(round(cf_target * actual_sr))
            cf_frames = min(cf_frames, out.shape[0] // 2, arr.shape[0] // 2)
            if cf_frames >= 64:
                t = np.linspace(0.0, math.pi * 0.5, cf_frames, dtype=np.float32)[:, None]
                blended = out[-cf_frames:] * np.cos(t) + arr[:cf_frames] * np.sin(t)
                out = np.vstack([out[:-cf_frames], blended, arr[cf_frames:]])
            else:
                out = np.vstack([out, arr])

        if out is None or out.shape[0] == 0:
            return False, "Ses dosyaları okunamadı."

        out = soft_limit_stereo(out, threshold=0.90, ceiling=0.98)
        save_stereo_f32_wav(dst_path, out, sr=sr)
        dur = out.shape[0] / float(sr)
        return True, f"{len(valid)} parça {cf_target:.1f} sn crossfade ile birleştirildi ({dur:.1f} sn)."
    except Exception as exc:
        return False, str(exc)


# =====================================================================
# 3. ALBÜM KAPAĞI YEDEK ÜRETİCİ, META VERİYE GÖMME & MP4 KLİP DİŞA AKTARMA
# =====================================================================

def generate_default_cover_png(dst_png: str, title: str = "Linux AI Studio", subtitle: str = "", size: tuple = (1280, 720)) -> str:
    """Kullanıcı kapak seçmediyse Pillow ile modern karanlık stüdyo albüm kapağı oluşturur."""
    from PIL import Image, ImageDraw, ImageFont

    w, h = int(size[0]), int(size[1])
    img = Image.new("RGB", (w, h), (10, 15, 28))
    draw = ImageDraw.Draw(img)

    # Modern degrade arka plan
    for y in range(h):
        frac = y / float(max(1, h - 1))
        r = int(12 + 24 * frac)
        g = int(18 + 20 * (1.0 - abs(frac - 0.5) * 2.0))
        b = int(38 + 46 * (1.0 - frac))
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    # Merkezde yumuşak neon halka
    cx, cy = w // 2, int(h * 0.40)
    rad = int(min(w, h) * 0.22)
    draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(56, 189, 248), width=4)
    rad2 = int(rad * 0.72)
    draw.ellipse([cx - rad2, cy - rad2, cx + rad2, cy + rad2], outline=(168, 85, 247), width=3)

    # Başlık metni
    font_big = None
    font_sm = None
    for fp in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    ):
        if os.path.isfile(fp):
            font_big = ImageFont.truetype(fp, max(26, int(min(w, h) * 0.055)))
            font_sm = ImageFont.truetype(fp, max(16, int(min(w, h) * 0.028)))
            break
    if font_big is None:
        font_big = ImageFont.load_default()
        font_sm = ImageFont.load_default()

    clean_t = str(title or "Linux AI Studio")[:46]
    clean_s = str(subtitle or "Linux AI Studio • Music Studio")[:60]

    tb = draw.textbbox((0, 0), clean_t, font=font_big)
    tw = tb[2] - tb[0]
    draw.text(((w - tw) // 2, int(h * 0.10)), clean_t, fill=(241, 245, 249), font=font_big)

    sb = draw.textbbox((0, 0), clean_s, font=font_sm)
    sw = sb[2] - sb[0]
    draw.text(((w - sw) // 2, int(h * 0.18)), clean_s, fill=(148, 163, 184), font=font_sm)

    Path(dst_png).parent.mkdir(parents=True, exist_ok=True)
    img.save(dst_png, "PNG")
    return dst_png


def embed_cover_art_metadata(audio_path: str, cover_image_path: str, title: str = "", artist: str = "") -> tuple:
    """Albüm kapağını ve başlık/sanatçı bilgisini ses dosyasına (MP3/FLAC/M4A) gömer."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "Kapak gömmek için sistemde 'ffmpeg' kurulu olmalıdır."
    if not os.path.isfile(audio_path) or not os.path.isfile(cover_image_path):
        return False, "Ses veya kapak görseli bulunamadı."

    ext = Path(audio_path).suffix.lower()
    if ext == ".wav":
        # WAV kapsayıcısı gömülü albüm kapağını standart desteklemez -> yanına yüksek kaliteli MP3 kopyası öner
        dst_mp3 = str(Path(audio_path).with_suffix(".mp3"))
        cmd = [
            ffmpeg, "-y", "-i", audio_path, "-i", cover_image_path,
            "-map", "0:a", "-map", "1:v",
            "-c:a", "libmp3lame", "-b:a", "320k",
            "-c:v", "mjpeg", "-id3v2_version", "3",
            "-metadata:s:v", "title=Album cover",
            "-metadata:s:v", "comment=Cover (front)",
        ]
        if title:
            cmd.extend(["-metadata", f"title={title[:120]}"])
        if artist:
            cmd.extend(["-metadata", f"artist={artist[:120]}"])
        cmd.append(dst_mp3)
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode == 0 and os.path.isfile(dst_mp3):
            return True, f"Kapaklı MP3 kaydedildi: {dst_mp3}"
        return False, (res.stderr or "FFmpeg hatası")[-240:]

    tmp_out = str(Path(audio_path).with_name(Path(audio_path).stem + ".covertmp" + ext))
    cmd = [
        ffmpeg, "-y", "-i", audio_path, "-i", cover_image_path,
        "-map", "0:a", "-map", "1:v", "-c:a", "copy", "-c:v", "mjpeg",
        "-disposition:v:0", "attached_pic",
    ]
    if ext == ".mp3":
        cmd.extend(["-id3v2_version", "3"])
    if title:
        cmd.extend(["-metadata", f"title={title[:120]}"])
    if artist:
        cmd.extend(["-metadata", f"artist={artist[:120]}"])
    cmd.append(tmp_out)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode == 0 and os.path.isfile(tmp_out):
            os.replace(tmp_out, audio_path)
            return True, "Albüm kapağı ses dosyasına gömüldü."
        if os.path.exists(tmp_out):
            os.unlink(tmp_out)
        return False, (res.stderr or "FFmpeg hatası")[-240:]
    except Exception as exc:
        if os.path.exists(tmp_out):
            try:
                os.unlink(tmp_out)
            except OSError:
                pass
        return False, str(exc)


def render_music_visualizer_video(
    audio_path: str,
    dst_mp4: str,
    title: str = "",
    artist: str = "Linux AI Studio",
    cover_image_path: str = "",
    aspect: str = "16:9",
    style: str = "waves",
    progress_cb=None,
) -> tuple:
    """
    Kapak görseli + canlı ses reaktif dalga formu/frekans çubukları ile
    YouTube (1280x720 16:9) veya Shorts/Reels (720x1280 9:16) MP4 müzik klibi üretir.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "MP4 klip dışa aktarmak için sistemde 'ffmpeg' kurulu olmalıdır (sudo apt install ffmpeg)."
    if not audio_path or not os.path.isfile(audio_path):
        return False, "Kaynak ses dosyası bulunamadı."

    is_vertical = str(aspect or "16:9").strip() == "9:16"
    w, h = (720, 1280) if is_vertical else (1280, 720)
    vis_h = 220 if is_vertical else 180
    vis_y = h - vis_h - (110 if is_vertical else 36)

    tmp_cover = ""
    try:
        if progress_cb:
            progress_cb(12, "Kapak görseli hazırlanıyor...")
        use_cover = cover_image_path if (cover_image_path and os.path.isfile(cover_image_path)) else ""
        if not use_cover:
            fd, tmp_cover = tempfile.mkstemp(prefix="las_cover_", suffix=".png")
            os.close(fd)
            use_cover = generate_default_cover_png(tmp_cover, title=title or Path(audio_path).stem, subtitle=artist, size=(w, h))

        st = str(style or "waves").strip().lower()
        if st == "bars":
            vis_filter = f"[1:a]showfreqs=s={w}x{vis_h}:mode=bar:ascale=log:fscale=log:colors=#38bdf8|#a855f7,format=rgba[vis]"
        else:
            vis_filter = f"[1:a]showwaves=s={w}x{vis_h}:mode=cline:rate=25:colors=#38bdf8|#c084fc,format=rgba[vis]"

        filter_complex = (
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=rgba[bg];"
            f"{vis_filter};"
            f"[bg][vis]overlay=0:{vis_y}:shortest=1,format=yuv420p[vout]"
        )

        if progress_cb:
            progress_cb(35, "FFmpeg ile MP4 müzik klibi işleniyor...")

        Path(dst_mp4).parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            ffmpeg, "-y",
            "-loop", "1", "-framerate", "25", "-i", use_cover,
            "-i", audio_path,
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart",
            dst_mp4,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if res.returncode != 0 or not os.path.isfile(dst_mp4):
            return False, f"FFmpeg klip hatası: {(res.stderr or '')[-260:]}"

        if progress_cb:
            progress_cb(100, "MP4 klip hazır!")
        return True, f"MP4 müzik klibi oluşturuldu: {dst_mp4}"
    except Exception as exc:
        return False, str(exc)
    finally:
        if tmp_cover and os.path.exists(tmp_cover):
            try:
                os.unlink(tmp_cover)
            except OSError:
                pass


# =====================================================================
# 4. İSTEĞE BAĞLI NÖRAL DEMUCS STEM AYRIŞTIRICI KÖPRÜSÜ
# =====================================================================

def detect_demucs_cli() -> list:
    """Sistemde veya mevcut Python ortamında kurulu Demucs CLI komutunu bulur (yoksa boş liste)."""
    bin_p = shutil.which("demucs")
    if bin_p:
        return [bin_p]
    try:
        r = subprocess.run(
            [sys.executable, "-m", "demucs", "--help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r.returncode == 0:
            return [sys.executable, "-m", "demucs"]
    except Exception:
        pass
    return []


def separate_stems_demucs(audio_path: str, out_dir: Path, progress_cb=None, num_stems: int = 4) -> tuple:
    """
    Sistemde Demucs kuruluysa htdemucs (4 kanal) veya htdemucs_6s (6 kanal) ile
    yapay zeka tabanlı stüdyo kalitesinde enstrüman kanalları üretir.
    """
    cmd_base = detect_demucs_cli()
    if not cmd_base:
        raise RuntimeError("Demucs kurulu değil (kurmak için: pip install demucs).")

    n_st = 6 if int(num_stems or 4) >= 6 else 4
    model_name = "htdemucs_6s" if n_st >= 6 else "htdemucs"
    defs = get_stem_defs(n_st)

    if progress_cb:
        progress_cb(15, f"Demucs AI ({model_name}) ile kanallar ayrıştırılıyor...")

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="las_demucs_") as td:
        cmd = [*cmd_base, "-n", model_name, "-o", td, audio_path]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Demucs hatası: {(proc.stderr or proc.stdout or '')[-260:]}")

        stem_src_dir = Path(td) / model_name / Path(audio_path).stem
        if not stem_src_dir.is_dir():
            # Alt klasör adı farklıysa ilk alt dizini bul
            cands = list((Path(td) / model_name).glob("*"))
            stem_src_dir = cands[0] if cands else stem_src_dir

        # Demucs htdemucs_6s çıktıları: vocals, drums, bass, guitar, piano, other
        # Bizim 6-stem düzenimizle eşleştir:
        demucs_map_4 = {"vocals": "vocals.wav", "drums": "drums.wav", "bass": "bass.wav", "other": "other.wav"}
        demucs_map_6 = {
            "vocals": "vocals.wav",
            "kick": "drums.wav",
            "percussion": "other.wav",
            "bass": "bass.wav",
            "piano_mid": "piano.wav",
            "synth_high": "guitar.wav",
        }
        mapping = demucs_map_6 if n_st >= 6 else demucs_map_4

        stems_info = {}
        dur_sec = 0.0
        for idx, (k, lbl_tr, lbl_en, col) in enumerate(defs):
            if progress_cb:
                progress_cb(65 + idx * 4, f"Demucs kanalı işleniyor: {lbl_tr}...")
            src_wav = stem_src_dir / mapping.get(k, f"{k}.wav")
            if not src_wav.is_file():
                continue
            dst_wav = str(out_dir / f"{k}.wav")
            shutil.copy2(str(src_wav), dst_wav)
            peaks, sdur = extract_waveform_and_duration(dst_wav, num_bars=180)
            dur_sec = max(dur_sec, sdur)
            stems_info[k] = {
                "key": k,
                "label_tr": lbl_tr,
                "label_en": lbl_en,
                "color": col,
                "path": dst_wav,
                "peaks": peaks,
                "duration_sec": sdur,
            }

        if not stems_info:
            raise RuntimeError("Demucs çıktı kanalları bulunamadı.")
        return stems_info, f"Demucs AI ({model_name})", dur_sec
