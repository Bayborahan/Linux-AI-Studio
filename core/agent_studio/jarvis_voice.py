"""
Linux AI Studio — Jarvis Canlı Sesli Asistan, Ekran Görüntüsü Yakalama (Vision) & Audio Ducking
PipeWire/PulseAudio veya uygulama içi mini çalar sesini otomatik kısarak (ducking)
eller serbest Dinle -> Transkribe -> LLM -> Sesli Yanıt döngüsünü yönetir.
"""
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Tuple

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication

from core.i18n import i18n
from core.local_tts import LocalTTSSpeaker
from core.voice_transcriber import LinuxMicRecorder, find_whisper_backend, transcribe_audio_wav


def capture_screen_to_png(dst_path: str = "") -> Tuple[bool, str, str]:
    """
    Aktif Linux ekranının görüntüsünü (X11/Wayland) PNG olarak kaydeder.
    Önce Qt QScreen.grabWindow(0), başarısızsa grim / gnome-screenshot / scrot dener.
    """
    if not dst_path:
        out_dir = Path(tempfile.gettempdir()) / "linux_ai_studio_vision"
        out_dir.mkdir(parents=True, exist_ok=True)
        dst_path = str(out_dir / f"screen_{int(time.time() * 1000)}.png")

    # 1) Qt native ekran yakalama
    try:
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            pix = scr.grabWindow(0)
            if not pix.isNull() and pix.save(dst_path, "PNG") and os.path.getsize(dst_path) > 512:
                return True, dst_path, ""
    except Exception:
        pass

    # 2) Wayland / X11 CLI yedekleri
    for cmd in (
        (["grim", dst_path] if shutil.which("grim") else None),
        (["gnome-screenshot", "-f", dst_path] if shutil.which("gnome-screenshot") else None),
        (["spectacle", "-b", "-n", "-o", dst_path] if shutil.which("spectacle") else None),
        (["scrot", dst_path] if shutil.which("scrot") else None),
    ):
        if not cmd:
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
            if r.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 512:
                return True, dst_path, ""
        except Exception:
            continue

    return False, "", i18n.pick(
        "Ekran görüntüsü alınamadı (Wayland için 'grim' veya 'spectacle', X11 için 'scrot' kurulu olmalıdır).",
        "Could not capture screen (install 'grim'/'spectacle' on Wayland or 'scrot' on X11).",
    )


class _JarvisTranscribeWorker(QThread):
    done = pyqtSignal(bool, str)

    def __init__(self, wav_path: str, lang: str = "tr", parent=None):
        super().__init__(parent)
        self._wav = wav_path
        self._lang = lang

    def run(self):
        try:
            res = transcribe_audio_wav(self._wav, lang=self._lang)
            if res.get("ok") and (res.get("text") or "").strip():
                self.done.emit(True, str(res["text"]).strip())
            else:
                self.done.emit(False, str(res.get("error") or "Konuşma algılanamadı."))
        except Exception as exc:
            self.done.emit(False, str(exc))
        finally:
            try:
                if self._wav and os.path.isfile(self._wav):
                    os.unlink(self._wav)
            except OSError:
                pass


class JarvisVoiceController(QObject):
    """
    Eller serbest Jarvis sesli döngüsü:
      idle -> listening -> transcribing -> (transcript_ready -> LLM -> speak_reply) -> (opsiyonel tekrar listening)
    Konuşurken müzik çalar sesini otomatik kısar (audio ducking) ve bitince eski seviyesine döndürür.
    """
    state_changed = pyqtSignal(str, str)     # (state, status_text)
    transcript_ready = pyqtSignal(str)       # kullanıcı metni
    error_occurred = pyqtSignal(str)
    _tts_finished = pyqtSignal()

    def __init__(self, mini_player_bar=None, parent=None):
        super().__init__(parent)
        self._tts_finished.connect(self._on_tts_finished_ui)
        self.mini_player_bar = mini_player_bar
        self.recorder = LinuxMicRecorder()
        self.state = "idle"
        self.hands_free_loop = False
        self.audio_ducking = True
        self._saved_mini_vol = None
        self._tr_worker = None
        self._auto_stop_timer = QTimer(self)
        self._auto_stop_timer.setSingleShot(True)
        self._auto_stop_timer.timeout.connect(self.stop_listening_and_transcribe)

    def check_readiness(self) -> dict:
        w = find_whisper_backend()
        from core.local_tts import detect_local_tts_backend
        tts_kind, tts_bin = detect_local_tts_backend()
        rec_cmd = LinuxMicRecorder.detect_recorder_cmd("/tmp/probe.wav")
        return {
            "whisper_ok": bool(w.get("available")),
            "whisper_engine": w.get("engine", "none"),
            "tts_ok": bool(tts_bin),
            "tts_engine": tts_kind or "none",
            "mic_ok": bool(rec_cmd),
            "mic_tool": rec_cmd[0] if rec_cmd else "none",
        }

    def _duck_audio(self):
        if not self.audio_ducking or self.mini_player_bar is None:
            return
        try:
            if hasattr(self.mini_player_bar, "vol_slider"):
                cur = int(self.mini_player_bar.vol_slider.value())
                if self._saved_mini_vol is None and cur > 22:
                    self._saved_mini_vol = cur
                    self.mini_player_bar.vol_slider.setValue(18)
        except Exception:
            pass

    def _restore_audio(self):
        if self._saved_mini_vol is None or self.mini_player_bar is None:
            return
        try:
            if hasattr(self.mini_player_bar, "vol_slider"):
                self.mini_player_bar.vol_slider.setValue(int(self._saved_mini_vol))
        except Exception:
            pass
        self._saved_mini_vol = None

    def _set_state(self, st: str, msg: str):
        self.state = st
        self.state_changed.emit(st, msg)

    def start_listening(self, max_seconds: int = 8):
        if self.state == "listening":
            self.stop_listening_and_transcribe()
            return
        LocalTTSSpeaker.stop()
        self._duck_audio()
        ok, info = self.recorder.start()
        if not ok:
            self._restore_audio()
            self._set_state("idle", f"⚠ {info}")
            self.error_occurred.emit(str(info))
            return
        self._set_state("listening", i18n.pick("🎙️ Jarvis dinliyor... (konuşun veya tekrar tıklayın)", "🎙️ Jarvis is listening... (speak or click again)"))
        self._auto_stop_timer.start(max(3000, int(max_seconds) * 1000))

    def stop_listening_and_transcribe(self):
        self._auto_stop_timer.stop()
        if self.state != "listening":
            return
        wav = self.recorder.stop()
        if not wav or not os.path.isfile(wav):
            self._restore_audio()
            self._set_state("idle", i18n.pick("Kayıt alınamadı.", "No audio captured."))
            return
        self._set_state("transcribing", i18n.pick("🧠 Ses metne çevriliyor (Whisper)...", "🧠 Transcribing speech (Whisper)..."))
        self._tr_worker = _JarvisTranscribeWorker(wav, lang=i18n.current_lang or "tr", parent=self)
        self._tr_worker.done.connect(self._on_transcribed)
        self._tr_worker.start()

    def _on_transcribed(self, ok: bool, text: str):
        if not ok:
            self._restore_audio()
            self._set_state("idle", f"⚠ {text}")
            self.error_occurred.emit(text)
            return
        self._set_state("thinking", i18n.pick(f"💬 '{text}' — Jarvis düşünüyor...", f"💬 '{text}' — Jarvis is thinking..."))
        self.transcript_ready.emit(text)

    def speak_reply(self, reply_text: str):
        self._set_state("speaking", i18n.pick("🔊 Jarvis yanıtlıyor...", "🔊 Jarvis is speaking..."))
        ok, msg = LocalTTSSpeaker.speak(
            reply_text,
            lang=i18n.current_lang or "tr",
            on_done=self._tts_finished.emit,
        )
        if not ok:
            self._restore_audio()
            self._set_state("idle", f"⚠ {msg}")

    def _on_tts_finished_ui(self):
        self._restore_audio()
        if self.hands_free_loop:
            QTimer.singleShot(450, lambda: self.start_listening(max_seconds=8))
        else:
            self._set_state("idle", i18n.pick("Hazır", "Ready"))

    def stop_all(self):
        self.hands_free_loop = False
        self._auto_stop_timer.stop()
        if self.state == "listening":
            self.recorder.stop()
        LocalTTSSpeaker.stop()
        self._restore_audio()
        self._set_state("idle", i18n.pick("Durduruldu", "Stopped"))
