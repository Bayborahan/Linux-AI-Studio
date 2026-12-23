import os
import re
import json
import struct
import shutil
import tempfile
import subprocess
from pathlib import Path
from PyQt6.QtCore import QThread, pyqtSignal
from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector
from core.music.engine import MusicEngineManager


def _vlq(n: int) -> bytes:
    """Standard MIDI Variable-Length Quantity."""
    n = max(0, int(n))
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def abc_to_midi(abc_text: str, midi_path: str) -> tuple:
    """
    Saf Python ABC nota -> Standart MIDI (.mid) dönüştürücü (harici bağımlılık yok).
    DAW'lara (LMMS, Ardour, Reaper, MuseScore) doğrudan sürüklenebilir .mid dosyası üretir.
    """
    if not abc_text or not abc_text.strip():
        return False, "Dönüştürülecek ABC nota metni boş."

    bpm = 120
    unit_den = 8  # L:1/8
    body_lines = []
    for raw in abc_text.splitlines():
        s = raw.strip()
        if not s or s.startswith("%"):
            continue
        if s.startswith("Q:"):
            m_q = re.search(r"(\d{2,3})", s)
            if m_q:
                bpm = max(40, min(240, int(m_q.group(1))))
        elif s.startswith("L:"):
            m_l = re.search(r"(\d+)\s*/\s*(\d+)", s)
            if m_l:
                unit_den = max(1, int(m_l.group(2)))
        elif re.match(r"^[A-Za-z]:", s):
            continue
        else:
            body_lines.append(s)

    body = " ".join(body_lines)
    # Akor simgelerini ("Am7") temizle ama notaları koru
    body = re.sub(r'"[^"]*"', " ", body)

    ppq = 480
    unit_ticks = max(60, int(round(ppq * (4.0 / unit_den))))
    base_pitch = {"C": 60, "D": 62, "E": 64, "F": 65, "G": 67, "A": 69, "B": 71,
                  "c": 72, "d": 74, "e": 76, "f": 77, "g": 79, "a": 81, "b": 83}

    note_pat = re.compile(r"(\^{1,2}|_{1,2}|=)?([A-Ga-gzZ])([,']*)(\d*(?:/\d*)?)")
    events = []  # (delta_tick, bytes)
    pending_rest = 0
    note_count = 0

    for m in note_pat.finditer(body):
        acc, letter, oct_mod, dur_str = m.groups()
        mult = 1.0
        if dur_str:
            if "/" in dur_str:
                a, b = dur_str.split("/", 1)
                num = float(a) if a else 1.0
                den = float(b) if b else 2.0
                mult = num / max(1.0, den)
            else:
                mult = float(dur_str)
        ticks = max(30, int(round(unit_ticks * mult)))

        if letter in ("z", "Z"):
            pending_rest += ticks
            continue

        midi_n = base_pitch.get(letter, 60)
        if acc == "^":
            midi_n += 1
        elif acc == "^^":
            midi_n += 2
        elif acc == "_":
            midi_n -= 1
        elif acc == "__":
            midi_n -= 2
        midi_n += oct_mod.count("'") * 12 - oct_mod.count(",") * 12
        midi_n = max(21, min(108, midi_n))

        events.append((pending_rest, bytes([0x90, midi_n, 92])))
        events.append((ticks, bytes([0x80, midi_n, 0])))
        pending_rest = 0
        note_count += 1

    if note_count == 0:
        return False, "ABC metninde geçerli nota bulunamadı."

    us_per_qn = int(round(60_000_000 / bpm))
    track_data = bytearray()
    # Tempo meta event
    track_data += b"\x00\xFF\x51\x03" + us_per_qn.to_bytes(3, "big")
    for dt, msg in events:
        track_data += _vlq(dt) + msg
    # End of track
    track_data += b"\x00\xFF\x2F\x00"

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq)
    track = b"MTrk" + struct.pack(">I", len(track_data)) + bytes(track_data)
    Path(midi_path).write_bytes(header + track)
    return True, f"✓ {note_count} nota MIDI olarak kaydedildi ({bpm} BPM): {Path(midi_path).name}"


def _find_music_model_file(music_root: str, patterns: tuple) -> Path:
    if not music_root or not os.path.isdir(music_root):
        return None
    cands = []
    for root, _, files in os.walk(music_root, followlinks=True):
        for fn in files:
            low = fn.lower()
            if low.endswith(".gguf") and any(p in low for p in patterns):
                cands.append(Path(root) / fn)
    if not cands:
        return None
    # Hızlı / dengeli quantı öne al
    cands.sort(key=lambda x: (0 if "q8" in x.name.lower() else 1, x.stat().st_size))
    return cands[0]


class MusicAudioAnalyzerWorker(QThread):
    """
    Verilen bir ses dosyasını (WAV/MP3/FLAC/OGG) yerel C++ motorlarla analiz eder:
      1) ace-understand  -> Stil/Caption, Şarkı Sözleri (Vokal Metni), BPM, Müzikal Ton, Dil
      2) yue-transcribe  -> ABC Nota & Akor Transkripsiyonu (SheetSage2 + MERT-v2)
    """
    progress = pyqtSignal(str)
    finished_analysis = pyqtSignal(dict, str)  # (result_dict, err)

    def __init__(self, audio_path: str, do_understand: bool = True, do_transcribe: bool = True, parent=None):
        super().__init__(parent)
        self.audio_path = audio_path
        self.do_understand = do_understand
        self.do_transcribe = do_transcribe

    def _resolve_device(self, backend: str) -> str:
        alloc = ConfigManager().get("hardware_allocation", {}).get("music", {}) or {}
        g_key = alloc.get("primary_gpu", "auto")
        return MusicEngineManager._resolve_device_arg(backend, g_key)

    def run(self):
        cfg = ConfigManager()
        music_root = cfg.get("paths", {}).get("music", "")
        alloc = cfg.get("hardware_allocation", {}).get("music", {}) or {}
        pref_backend = str(alloc.get("engine") or "vulkan").lower().split()[0]
        if pref_backend not in ("vulkan", "cuda", "cpu"):
            pref_backend = "vulkan"

        res = {
            "audio_path": self.audio_path,
            "caption": "",
            "lyrics": "",
            "bpm": 0,
            "keyscale": "",
            "vocal_language": "",
            "abc_score": "",
            "notes": [],
        }

        try:
            # 1) ACE-Step Understand: Stil + Sözler + BPM + Ton
            if self.do_understand:
                ace_dir = MusicEngineManager.get_engine_root("ace_step")
                u_bin = None
                u_bk = pref_backend
                for bk in ([pref_backend] + [b for b in ("vulkan", "cuda", "cpu") if b != pref_backend]):
                    cand = ace_dir / bk / "ace-understand"
                    if cand.is_file() and os.access(cand, os.X_OK):
                        u_bin, u_bk = cand, bk
                        break

                ace_lm = _find_music_model_file(music_root, ("acestep-5hz-lm", "ace-step", "acestep"))
                if u_bin and ace_lm:
                    ace_bundle_dir = ace_lm.parent
                    self.progress.emit(f"🎧 ACE-Understand çalışıyor ({u_bk.upper()}) — Stil, Sözler, BPM ve Ton çıkarılıyor...")
                    with tempfile.TemporaryDirectory(prefix="las_understand_") as tmp:
                        out_json = Path(tmp) / "understood.json"
                        dev = self._resolve_device(u_bk)
                        cmd = [str(u_bin), "--models", str(ace_bundle_dir), "--src-audio", self.audio_path, "-o", str(out_json)]
                        if dev:
                            cmd.extend(["--device", dev])
                        env = os.environ.copy()
                        env["LD_LIBRARY_PATH"] = f"{u_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"
                        proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
                        if out_json.is_file():
                            data = json.loads(out_json.read_text(encoding="utf-8", errors="ignore"))
                            res["caption"] = str(data.get("caption") or "").strip()
                            res["lyrics"] = str(data.get("lyrics") or "").strip()
                            res["bpm"] = int(data.get("bpm") or 0)
                            res["keyscale"] = str(data.get("keyscale") or "").strip()
                            res["vocal_language"] = str(data.get("vocal_language") or "").strip()
                            res["notes"].append("✓ Stil, Sözler, BPM ve Ton çıkarıldı (ace-understand)")
                        else:
                            res["notes"].append(f"⚠ ace-understand çıktı üretmedi (kod {proc.returncode}): {(proc.stdout or '').strip()[-180:]}")
                else:
                    res["notes"].append("ℹ ace-understand veya ACE-Step model klasörü bulunamadı.")

            # 2) YuE2 / ACE Music Transcribe (SheetSage2 + MERT-v2): ABC Nota & Akorlar
            if self.do_transcribe:
                t_bin = None
                t_bk = pref_backend
                t_tool_name = "yue-transcribe"
                for eng_key, bin_name in (("yue2", "yue-transcribe"), ("ace_music", "am-transcribe")):
                    eng_dir = MusicEngineManager.get_engine_root(eng_key)
                    for bk in ([pref_backend] + [b for b in ("vulkan", "cuda", "cpu") if b != pref_backend]):
                        cand = eng_dir / bk / bin_name
                        if cand.is_file() and os.access(cand, os.X_OK):
                            t_bin, t_bk, t_tool_name = cand, bk, bin_name
                            break
                    if t_bin:
                        break

                ss_model = _find_music_model_file(music_root, ("sheetsage2", "sheetsage"))
                if t_bin and ss_model:
                    self.progress.emit(f"🎼 {t_tool_name} çalışıyor ({t_bk.upper()}) — Melodi & Akor notaları çıkarılıyor...")
                    with tempfile.TemporaryDirectory(prefix="las_transcribe_") as tmp:
                        out_abc = Path(tmp) / "score.abc"
                        dev = self._resolve_device(t_bk)
                        cmd = [str(t_bin), "--model", str(ss_model), "--audio", self.audio_path, "--out", str(out_abc)]
                        if dev:
                            cmd.extend(["--device", dev])
                        env = os.environ.copy()
                        env["LD_LIBRARY_PATH"] = f"{t_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"
                        proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
                        if out_abc.is_file():
                            res["abc_score"] = out_abc.read_text(encoding="utf-8", errors="ignore").strip()
                            res["notes"].append(f"✓ ABC Nota & Akorlar çıkarıldı ({t_tool_name} / SheetSage2)")
                        else:
                            res["notes"].append(f"⚠ {t_tool_name} çıktı üretmedi (kod {proc.returncode}): {(proc.stdout or '').strip()[-180:]}")
                else:
                    res["notes"].append("ℹ yue-transcribe / am-transcribe veya SheetSage2 GGUF modeli bulunamadı.")

            self.finished_analysis.emit(res, "")
        except Exception as e:
            self.finished_analysis.emit(res, str(e))
