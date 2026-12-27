"""
Linux AI Studio — Sıfır Bağımlılıklı Yerel Sesli Okuma (Local TTS)
Sistemdeki yerel Linux TTS araçlarını (espeak-ng, espeak, spd-say) algılar ve
sohbet yanıtlarını markdown/kod bloklarından arındırarak arka planda seslendirir.
"""
import os
import re
import shutil
import signal
import subprocess
import threading

from core.i18n import i18n
from core.logger import get_logger

logger = get_logger("local_tts")


def strip_markdown_for_speech(text: str) -> str:
    """Markdown, kod blokları, <think> blokları ve URL'leri temizleyerek doğal okuma metni üretir."""
    s = text or ""
    s = re.sub(r"<think>.*?</think>", " ", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"```.*?```", i18n.tr("logs.safety.tts_code_block"), s, flags=re.DOTALL)
    s = re.sub(r"<svg\b[^>]*>.*?</svg>", i18n.tr("logs.safety.tts_drawing"), s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(
        r"\[(?:GEN_PHOTO|GEN_MUSIC|GEN_VIDEO|RUN_CMD|PAINT_DRAW)\].*?\[/(?:GEN_PHOTO|GEN_MUSIC|GEN_VIDEO|RUN_CMD|PAINT_DRAW)\]",
        " ",
        s,
        flags=re.DOTALL | re.IGNORECASE,
    )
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
    """Tek oturumlu, anında ve kesin durdurulabilir arka plan yerel TTS okuyucusu."""
    _active_proc = None
    _active_kind = ""
    _last_kind = ""
    _active_on_done = None
    _generation = 0
    _lock = threading.Lock()

    @classmethod
    def _terminate_proc(cls, proc):
        if proc is None or proc.poll() is not None:
            return
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=0.18)
        except Exception:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    @classmethod
    def stop(cls):
        """Aktif sesli okumayı (espeak-ng / espeak / speech-dispatcher kuyruğu dahil) anında keser."""
        with cls._lock:
            cls._generation += 1
            proc = cls._active_proc
            kind = cls._active_kind or cls._last_kind
            prev_cb = cls._active_on_done
            cls._active_proc = None
            cls._active_kind = ""
            cls._active_on_done = None

        cls._terminate_proc(proc)

        # speech-dispatcher arka plan servisi spd-say kapansa bile kuyruğu okumaya devam eder; -C ile kesin iptal et!
        spd = shutil.which("spd-say")
        if spd and (kind == "spd-say" or proc is not None):
            try:
                subprocess.run([spd, "-C"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5)
            except Exception:
                pass

        if callable(prev_cb):
            try:
                prev_cb()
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

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:
            logger.debug("Yerel TTS başlatma hatası: %s", e)
            return False, str(e)

        with cls._lock:
            cls._generation += 1
            my_gen = cls._generation
            cls._active_proc = proc
            cls._active_kind = kind
            cls._last_kind = kind
            cls._active_on_done = on_done

        def _waiter():
            try:
                proc.wait()
            except Exception as e:
                logger.debug("Yerel TTS bekleme hatası: %s", e)
            finally:
                cb = None
                with cls._lock:
                    if cls._generation == my_gen and cls._active_proc is proc:
                        cls._active_proc = None
                        cls._active_kind = ""
                        cb = cls._active_on_done
                        cls._active_on_done = None
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

        threading.Thread(target=_waiter, daemon=True).start()
        return True, kind
