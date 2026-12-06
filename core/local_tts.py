"""
Linux AI Studio — Sıfır Bağımlılıklı Yerel Sesli Okuma (Local TTS)
Sistemdeki yerel Linux TTS araçlarını (espeak-ng, espeak, spd-say) algılar ve
sohbet yanıtlarını markdown/kod bloklarından arındırarak arka planda seslendirir.
"""
import os
import re
import shutil
import signal
import threading
import subprocess
from core.logger import get_logger
from core.i18n import i18n

logger = get_logger("local_tts")


def strip_markdown_for_speech(text: str) -> str:
    """Markdown, kod blokları, <think> blokları ve URL'leri temizleyerek doğal okuma metni üretir."""
    s = text or ""
    s = re.sub(r"<think>.*?</think>", " ", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"```.*?```", i18n.tr("logs.safety.tts_code_block"), s, flags=re.DOTALL)
    s = re.sub(r"<svg\b[^>]*>.*?</svg>", i18n.tr("logs.safety.tts_drawing"), s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"\[(?:GEN_PHOTO|GEN_MUSIC|GEN_VIDEO|RUN_CMD|PAINT_DRAW)\].*?\[/(?:GEN_PHOTO|GEN_MUSIC|GEN_VIDEO|RUN_CMD|PAINT_DRAW)\]", " ", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"[`*_#>|~]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:4000]


def detect_local_tts_backend() -> tuple:
    """Kurulu yerel TTS motorunu (kind, binary_path) olarak döndürür."""
    for bin_name in ("espeak-ng", "espeak", "spd-say"):
        path = shutil.which(bin_name)
        if path:
            return bin_name, path
    return "", ""


class LocalTTSSpeaker:
    """Tek oturumlu, güvenli durdurulabilir arka plan yerel TTS okuyucusu."""
    _active_proc = None
    _lock = threading.Lock()

    @classmethod
    def stop(cls):
        with cls._lock:
            proc = cls._active_proc
            cls._active_proc = None
        if proc and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass

    @classmethod
    def is_speaking(cls) -> bool:
        with cls._lock:
            return bool(cls._active_proc and cls._active_proc.poll() is None)

    @classmethod
    def speak(cls, raw_text: str, lang: str = "tr", on_done=None) -> tuple:
        cls.stop()
        kind, bin_path = detect_local_tts_backend()
        if not bin_path:
            return False, i18n.tr("logs.safety.tts_missing")

        clean = strip_markdown_for_speech(raw_text)
        if not clean:
            return False, i18n.tr("logs.safety.tts_empty")

        voice = "tr" if (lang or "tr").lower().startswith("tr") else "en"
        if kind in ("espeak-ng", "espeak"):
            cmd = [bin_path, "-v", voice, "-s", "160", clean]
        else:
            cmd = [bin_path, "-l", voice, "-w", clean]

        def _worker():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                with cls._lock:
                    cls._active_proc = proc
                proc.wait()
            except Exception as e:
                logger.debug("Yerel TTS hatası: %s", e)
            finally:
                with cls._lock:
                    if cls._active_proc and cls._active_proc.poll() is not None:
                        cls._active_proc = None
                if callable(on_done):
                    try:
                        on_done()
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True).start()
        return True, kind
