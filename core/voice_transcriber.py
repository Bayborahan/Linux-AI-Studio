"""
Linux AI Studio — Yerel Sesli Sohbet (Jarvis Modu) & Medya / Podcast Transkript Motoru
PipeWire (pw-record) / PulseAudio (parecord) / ALSA (arecord) ile mikrofondan kayıt alır;
yerel whisper.cpp (`whisper-cli`) veya `whisper` CLI, harici/gömülü altyazılar ve `yt-dlp`
üzerinden [MM:SS] zaman damgalı metin dökümü çıkarır.
"""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

from core.library.parsers import find_external_subtitles, probe_media_metadata
from core.library.subtitles import extract_embedded_subtitle, parse_srt_cues
from core.web_tools import _vtt_or_srt_to_timestamped_lines, fetch_youtube_transcript


def find_whisper_backend() -> dict:
    """Sistemde kurulu yerel Whisper motorunu (whisper.cpp veya python whisper) ve modelini arar."""
    from core.engine_installer import get_engines_root
    eng_root = get_engines_root()
    search_bins = [
        str(eng_root / "Whisper" / "vulkan" / "whisper-cli"),
        str(eng_root / "Whisper" / "cuda" / "whisper-cli"),
        str(eng_root / "Whisper" / "cpu" / "whisper-cli"),
        shutil.which("whisper-cli"),
        shutil.which("whisper-cpp"),
        os.path.expanduser("~/.local/share/linux-ai-studio/engines/Whisper/vulkan/whisper-cli"),
        os.path.expanduser("~/.local/share/linux-ai-studio/engines/Whisper/cuda/whisper-cli"),
        os.path.expanduser("~/.local/share/linux-ai-studio/engines/Whisper/cpu/whisper-cli"),
        os.path.expanduser("~/.local/share/linux_ai_studio/engines/Whisper/vulkan/whisper-cli"),
        os.path.expanduser("~/.local/share/linux_ai_studio/engines/Whisper/cpu/whisper-cli"),
        os.path.expanduser("~/.local/share/linux_ai_studio/engines/whisper/whisper-cli"),
        os.path.expanduser("~/.local/share/linux_ai_studio/engines/whisper.cpp/build/bin/whisper-cli"),
    ]
    cpp_bin = next((b for b in search_bins if b and os.path.isfile(b) and os.access(b, os.X_OK)), "")

    model_dirs = [
        Path(os.path.expanduser("~/.local/share/linux_ai_studio/models/whisper")),
        Path(os.path.expanduser("~/.local/share/whisper")),
        Path(os.path.expanduser("~/.cache/whisper")),
        Path("/usr/share/whisper.cpp"),
    ]
    ggml_model = ""
    for d in model_dirs:
        if d.is_dir():
            cands = sorted(d.glob("ggml-*.bin"))
            if cands:
                ggml_model = str(cands[0])
                break

    if cpp_bin and ggml_model:
        return {"available": True, "engine": "whisper.cpp", "binary": cpp_bin, "model": ggml_model}

    py_whisper = shutil.which("whisper")
    if py_whisper:
        return {"available": True, "engine": "openai-whisper", "binary": py_whisper, "model": "base"}

    return {
        "available": False,
        "engine": "none",
        "binary": cpp_bin,
        "model": ggml_model,
        "install_hint": (
            "Yerel ses tanıma için `whisper-cli` (whisper.cpp) + ggml modeli (~/.local/share/whisper/ggml-base.bin) "
            "veya `pip install openai-whisper` kurulu olmalıdır."
        ),
    }


def parse_timestamp_to_seconds(ts_str: str) -> Optional[int]:
    """'[12:40]' veya '[1:04:15]' metnini toplam saniyeye çevirir."""
    m = re.match(r"^\[?(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\]?$", (ts_str or "").strip())
    if not m:
        return None
    hh = int(m.group(1) or 0)
    mm = int(m.group(2) or 0)
    ss = int(m.group(3) or 0)
    if ss >= 60:
        return None
    return hh * 3600 + mm * 60 + ss


def extract_clickable_timestamps(text: str, limit: int = 24) -> list:
    """Metindeki [MM:SS] zaman damgalarını bağlam etiketleriyle birlikte çıkarır."""
    found = []
    seen_sec = set()
    for ln in (text or "").splitlines():
        for m in re.finditer(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]", ln):
            ts = m.group(1)
            sec = parse_timestamp_to_seconds(ts)
            if sec is None or sec in seen_sec:
                continue
            seen_sec.add(sec)
            after = ln[m.end():].strip(" -–—:*")
            label = (after[:48] + "…") if len(after) > 48 else after
            found.append({"ts": ts, "seconds": sec, "label": label})
            if len(found) >= limit:
                return found
    return found


class LinuxMicRecorder:
    """PipeWire (pw-record), PulseAudio (parecord) veya ALSA (arecord) ile 16 kHz mono WAV kaydı."""

    def __init__(self):
        self._proc = None
        self._wav_path = ""

    @staticmethod
    def detect_recorder_cmd(out_wav: str) -> list:
        if shutil.which("pw-record"):
            return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", out_wav]
        if shutil.which("parecord"):
            return ["parecord", "--rate=16000", "--channels=1", "--file-format=wav", out_wav]
        if shutil.which("arecord"):
            return ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", out_wav]
        return []

    def is_recording(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> tuple:
        if self.is_recording():
            return True, self._wav_path
        tmp_dir = Path(tempfile.gettempdir()) / "linux_ai_studio_voice"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        wav = str(tmp_dir / f"mic_{int(time.time() * 1000)}.wav")
        cmd = self.detect_recorder_cmd(wav)
        if not cmd:
            return False, "Sistemde mikrofon kaydedici bulunamadı (pw-record / parecord / arecord)."
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._wav_path = wav
            return True, wav
        except Exception as e:
            self._proc = None
            return False, str(e)

    def stop(self) -> str:
        wav = self._wav_path
        if self._proc is not None:
            try:
                self._proc.send_signal(signal.SIGINT)
                self._proc.wait(timeout=2.5)
            except Exception:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=1.5)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None
        return wav if (wav and os.path.isfile(wav) and os.path.getsize(wav) > 100) else ""


def transcribe_audio_wav(wav_path: str, lang: str = "tr", max_chars: int = 24000) -> dict:
    """Yerel Whisper motoruyla 16 kHz WAV ses dosyasını metne (ve zaman damgalarına) çevirir."""
    if not wav_path or not os.path.isfile(wav_path):
        return {"ok": False, "error": "Ses dosyası bulunamadı."}
    be = find_whisper_backend()
    if not be["available"]:
        return {"ok": False, "error": be["install_hint"], "needs_whisper": True}

    tlang = (lang or "tr").strip().lower()[:2]
    try:
        with tempfile.TemporaryDirectory(prefix="las_wh_") as td:
            if be["engine"] == "whisper.cpp":
                out_base = os.path.join(td, "out")
                cmd = [
                    be["binary"],
                    "-m", be["model"],
                    "-f", wav_path,
                    "-l", tlang,
                    "-osrt",
                    "-of", out_base,
                ]
                from core.hardware_detector import build_ld_library_path
                wh_dir = Path(be["binary"]).parent
                wh_env = os.environ.copy()
                wh_env["LD_LIBRARY_PATH"] = build_ld_library_path(wh_dir, wh_dir.name, wh_env)
                r = subprocess.run(cmd, env=wh_env, capture_output=True, text=True, timeout=180)
                srt_p = Path(out_base + ".srt")
                if srt_p.is_file():
                    raw = srt_p.read_text(encoding="utf-8", errors="ignore")
                    ts_txt = _vtt_or_srt_to_timestamped_lines(raw, max_chars=max_chars)
                    plain = re.sub(r"\[\d{2}:\d{2}\]\s*", "", ts_txt).replace("\n", " ").strip()
                    return {"ok": True, "engine": "whisper.cpp", "text": plain, "transcript": ts_txt}
                txt = (r.stdout or "").strip()
                if r.returncode == 0 and txt:
                    return {"ok": True, "engine": "whisper.cpp", "text": txt, "transcript": txt}
                return {"ok": False, "error": (r.stderr or "Whisper.cpp başarısız oldu.")[-400:]}

            # openai-whisper CLI
            cmd = [
                be["binary"], wav_path,
                "--language", tlang,
                "--model", be["model"],
                "--output_format", "srt",
                "--output_dir", td,
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            srts = list(Path(td).glob("*.srt"))
            if srts:
                raw = srts[0].read_text(encoding="utf-8", errors="ignore")
                ts_txt = _vtt_or_srt_to_timestamped_lines(raw, max_chars=max_chars)
                plain = re.sub(r"\[\d{2}:\d{2}\]\s*", "", ts_txt).replace("\n", " ").strip()
                return {"ok": True, "engine": "openai-whisper", "text": plain, "transcript": ts_txt}
            return {"ok": False, "error": (r.stderr or "Whisper başarısız oldu.")[-400:]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def transcribe_media(source: str, lang: str = "tr", max_chars: int = 24000) -> dict:
    """
    Evrensel medya transkript aracı:
      - YouTube / HTTP URL -> yt-dlp ile [MM:SS] zaman damgalı döküm
      - Yerel video/ses -> Önce mevcut .srt/.vtt, sonra MKV gömülü altyazı, en son ffmpeg + yerel Whisper!
    """
    src = (source or "").strip()
    if not src:
        return {"ok": False, "error": "Medya kaynağı (dosya yolu veya YouTube URL) boş."}

    if src.startswith(("http://", "https://")):
        return fetch_youtube_transcript(src, lang=lang, max_chars=max_chars)

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"Medya dosyası bulunamadı: {src}"}

    tlang = (lang or "tr").strip().lower()

    # 1) Harici .srt/.vtt varsa anında [MM:SS] döküme çevir
    ext_subs = find_external_subtitles(str(p))
    if ext_subs:
        ext_subs.sort(key=lambda s: (s.get("lang") != tlang, s.get("lang") != "en"))
        chosen = ext_subs[0]
        raw = Path(chosen["path"]).read_text(encoding="utf-8", errors="ignore")
        ts_txt = _vtt_or_srt_to_timestamped_lines(raw, max_chars=max_chars)
        if ts_txt:
            return {
                "ok": True,
                "source": str(p),
                "method": "external_subtitle",
                "subtitle_path": chosen["path"],
                "transcript": ts_txt,
            }

    # 2) MKV/MP4 gömülü altyazı varsa ffmpeg ile çıkar
    if p.suffix.lower() in (".mkv", ".mp4", ".mov", ".webm", ".m4v", ".avi"):
        pm = probe_media_metadata(str(p), is_video=True)
        emb = [e for e in (pm.get("embedded_subs") or []) if e.get("text_based")]
        if emb:
            emb.sort(key=lambda e: (not str(e.get("lang", "")).startswith(tlang), e.get("sub_index", 0)))
            with tempfile.TemporaryDirectory(prefix="las_sub_") as td:
                tmp_srt = Path(td) / "track.srt"
                if extract_embedded_subtitle(str(p), emb[0]["sub_index"], tmp_srt):
                    raw = tmp_srt.read_text(encoding="utf-8", errors="ignore")
                    ts_txt = _vtt_or_srt_to_timestamped_lines(raw, max_chars=max_chars)
                    if ts_txt:
                        return {
                            "ok": True,
                            "source": str(p),
                            "method": "embedded_subtitle",
                            "transcript": ts_txt,
                        }

    # 3) Ses dosyası / altyazısız video -> ffmpeg 16kHz mono WAV + yerel Whisper
    if not shutil.which("ffmpeg"):
        return {"ok": False, "source": str(p), "error": "Ses çıkarmak için ffmpeg sistemde bulunamadı."}
    be = find_whisper_backend()
    if not be["available"]:
        return {
            "ok": False,
            "source": str(p),
            "needs_whisper": True,
            "error": (
                "Bu medya dosyasında hazır altyazı bulunamadı ve yerel Whisper kurulu değil. "
                + be["install_hint"]
            ),
        }

    with tempfile.TemporaryDirectory(prefix="las_aud_") as td:
        wav_p = os.path.join(td, "audio_16k.wav")
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", str(p), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_p],
            capture_output=True, text=True, timeout=90,
        )
        if r.returncode != 0 or not os.path.isfile(wav_p):
            return {"ok": False, "source": str(p), "error": "ffmpeg ses dönüşümü başarısız oldu."}
        res = transcribe_audio_wav(wav_p, lang=tlang, max_chars=max_chars)
        res["source"] = str(p)
        res["method"] = be["engine"]
        return res
