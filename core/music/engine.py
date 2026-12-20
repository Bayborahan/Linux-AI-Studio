import os
import re
import json
import time
import random
import shutil
import signal
import tempfile
import subprocess
from pathlib import Path
from core.engine_installer import get_engines_root
from PyQt6.QtCore import QObject, pyqtSignal
from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector, build_ld_library_path
from core.i18n import i18n
from core.music.audio_utils import (
    WAVEFORM_BARS,
    get_music_output_dir,
    extract_waveform_and_duration,
    eliminate_mid_track_silent_gaps
)
from core.music.runners import (
    AceMusicRunnerMixin,
    AceStepRunnerMixin,
    Yue2RunnerMixin,
    MiniMaxRunnerMixin,
    LeVo2RunnerMixin,
    HeartMuLaRunnerMixin,
    CortiqRunnerMixin,
)
from core.music.prompt_adapter import (
    compile_prompt_for_engine,
    classify_vocal_intent,
)

NATIVE_MUSIC_BINS = {
    "ace_music": ("ace_music", ("am-synth", "am-server", "am-plan")),
    "ace_step": ("ace_step", ("ace-synth", "ace-server", "ace-lm")),
    "yue2": ("yue2", ("yue-synth", "yue-server", "yue-plan")),
    "levo2": ("levo2", ("levo-cli", "levo-render", "levo-cantor")),
    "heartmula": ("heartmula", ("mula-cli", "audiocpp_cli")),
    "minimax_music": ("minimax_music", ("mm-synth", "mm-server")),
}


class MusicEngineManager(
    QObject,
    AceMusicRunnerMixin,
    AceStepRunnerMixin,
    Yue2RunnerMixin,
    MiniMaxRunnerMixin,
    LeVo2RunnerMixin,
    HeartMuLaRunnerMixin,
    CortiqRunnerMixin,
):
    """Yerel C++/Rust Müzik Motoru Yöneticisi (ACE Music V1 Flash, ACE-Step 1.5, YuE 2, MiniMax Music 3, LeVo 2, HeartMuLa/MuLaCover, Cortiq)."""
    generation_progress = pyqtSignal(int, str)
    stage_changed = pyqtSignal(int, str)
    log_received = pyqtSignal(str)
    track_generated = pyqtSignal(dict)
    generation_finished = pyqtSignal(bool, str)
    preload_state_changed = pyqtSignal(bool, str)

    _help_cache = {}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self.preload_process = None
        self._cancel_requested = False

    @classmethod
    def get_engine_root(cls, engine_key: str) -> Path:
        if engine_key == "cortiq":
            return get_engines_root() / "Cortiq"
        sub = NATIVE_MUSIC_BINS.get(engine_key, (engine_key, ()))[0]
        return get_engines_root() / "Music_TTS" / sub

    @classmethod
    def resolve_binary(cls, engine_key: str, preferred_backend: str = "vulkan", prefer_server: bool = False) -> tuple:
        if engine_key == "cortiq":
            p = cls.get_engine_root("cortiq") / "cortiq"
            return p, "cortiq"

        root = cls.get_engine_root(engine_key)
        cands = list(NATIVE_MUSIC_BINS.get(engine_key, (engine_key, ()))[1])
        if prefer_server:
            cands.sort(key=lambda n: ("server" not in n))
        pref = (preferred_backend or "vulkan").lower().split()[0]
        if pref not in ("vulkan", "cuda", "cpu"):
            pref = "vulkan"
        order = [pref] + [b for b in ("vulkan", "cuda", "cpu") if b != pref]

        for backend in order:
            b_dir = root / backend
            for name in cands:
                p = b_dir / name
                if p.is_file() and os.access(p, os.X_OK):
                    return p, backend
        return root / pref / (cands[0] if cands else engine_key), pref

    @classmethod
    def _get_help_text(cls, bin_path: Path) -> str:
        k = str(bin_path)
        if k in cls._help_cache:
            return cls._help_cache[k]
        out = ""
        try:
            env = os.environ.copy()
            env["LD_LIBRARY_PATH"] = build_ld_library_path(bin_path.parent, bin_path.parent.name, env)
            res = subprocess.run([str(bin_path), "--help"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=4)
            out = (res.stdout or "").lower()
        except Exception:
            pass
        cls._help_cache[k] = out
        return out

    def stop_generation(self):
        self._cancel_requested = True
        if self.process and self.process.poll() is None:
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
            except Exception:
                try:
                    self.process.terminate()
                except Exception:
                    pass

    def toggle_preload(self, params: dict):
        model_path = params.get("model_path", "")
        lm_path = params.get("lm_path", "")
        codec_path = params.get("codec_path", "")
        engine_key = params.get("engine_type", "ace_step")

        if not model_path or not os.path.isfile(model_path):
            self.preload_state_changed.emit(False, i18n.tr("logs.music.preload_invalid"))
            return

        self.log_received.emit(i18n.tr("logs.music.preload_warming", name=Path(model_path).name))
        warmed_mb = 0.0
        for fp in (model_path, lm_path, codec_path):
            if fp and os.path.isfile(fp):
                try:
                    sz = os.path.getsize(fp)
                    with open(fp, "rb") as f:
                        while f.read(8 * 1024 * 1024):
                            pass
                    warmed_mb += sz / (1024 * 1024)
                except Exception:
                    pass
        self.preload_state_changed.emit(True, i18n.tr("logs.music.preload_ready", gb=f"{warmed_mb / 1024:.2f}", engine=engine_key.upper()))

    @staticmethod
    def _resolve_device_arg(backend: str, gpu_key: str, fallback_gpu_key: str = "auto") -> str:
        eff_key = fallback_gpu_key if (not gpu_key or gpu_key == "none") else gpu_key
        if backend == "cpu" or eff_key == "cpu":
            return "CPU"
        all_gpus = HardwareDetector.get_gpu_details()
        if eff_key.startswith("gpu_"):
            try:
                idx = int(eff_key.split("_", 1)[1])
                if 0 <= idx < len(all_gpus):
                    g = all_gpus[idx]
                    if backend == "cuda":
                        lidx = HardwareDetector._vendor_local_index(g, all_gpus, "nvidia")
                        return f"CUDA{lidx}"
                    return f"Vulkan{g.get('vk_index', idx)}"
            except Exception:
                pass
        return ""

    def _build_env_for_gpu(self, backend: str, gpu_key: str, eng_dir: Path) -> dict:
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(eng_dir, backend, env)
        all_gpus = HardwareDetector.get_gpu_details()
        if gpu_key.startswith("gpu_"):
            try:
                idx = int(gpu_key.split("_", 1)[1])
                if 0 <= idx < len(all_gpus):
                    g = all_gpus[idx]
                    if backend == "vulkan":
                        env["GGML_VK_VISIBLE_DEVICES"] = str(g.get("vk_index", idx))
                    elif backend == "cuda":
                        env["CUDA_VISIBLE_DEVICES"] = HardwareDetector._vendor_local_index(g, all_gpus, "nvidia")
            except Exception:
                pass
        return env

    @staticmethod
    def _stage_selected_model_dir(stage_dir: Path, params: dict) -> list:
        linked = []
        stage_dir.mkdir(parents=True, exist_ok=True)

        def _link_file(fp: str):
            if not fp or not os.path.isfile(fp):
                return
            dst = stage_dir / os.path.basename(fp)
            if not dst.exists():
                try:
                    os.symlink(os.path.abspath(fp), dst)
                except OSError:
                    shutil.copy2(fp, dst)
                linked.append(dst.name)

        _link_file(params.get("model_path", ""))
        _link_file(params.get("lm_path", ""))
        _link_file(params.get("codec_path", ""))
        for enc in (params.get("encoder_paths") or []):
            _link_file(enc)

        src_folder = params.get("folder_path") or (str(Path(params["model_path"]).parent) if params.get("model_path") else "")
        if src_folder and os.path.isdir(src_folder):
            for item in Path(src_folder).iterdir():
                if item.is_file() and item.stat().st_size > 0 and item.suffix.lower() in (".json", ".txt", ".model", ".tiktoken"):
                    _link_file(str(item))
        return linked

    @staticmethod
    def _pick_best_output_format(bin_path: Path) -> tuple:
        """İkilinin desteklediği en yüksek kayıpsız ses formatını seçer (wav24 -> wav16 -> wav32 -> flac -> mp3)."""
        try:
            raw = bin_path.read_bytes()
            for fmt_key, ext in (("wav24", ".wav"), ("wav16", ".wav"), ("wav32", ".wav"), ("flac", ".flac")):
                if (b"\x00" + fmt_key.encode("ascii") + b"\x00") in raw:
                    return fmt_key, ext
        except Exception:
            pass
        return "mp3", ".mp3"

    def _emit_track_record(self, dst_path: Path, params: dict, engine_key: str, active_backend: str, seed_now: int, steps: int, elapsed: float, idx: int, total_cnt: int, fallback_dur: float):
        peaks, real_dur = extract_waveform_and_duration(str(dst_path), num_bars=WAVEFORM_BARS)
        title_seed = (params.get("prompt") or "").strip().split(",")[0][:42].strip() or i18n.tr("logs.music.default_title", engine=engine_key.upper())
        self.track_generated.emit({
            "id": f"trk_{int(time.time() * 1000)}_{idx}",
            "title": f"{title_seed}" + (f" #{idx + 1}" if total_cnt > 1 else ""),
            "path": os.path.abspath(str(dst_path)),
            "prompt": params.get("prompt", ""),
            "lyrics": (params.get("lyrics") or "").strip(),
            "engine": engine_key,
            "backend": active_backend.upper(),
            "model_name": os.path.basename(params.get("model_path", "")),
            "duration_sec": real_dur or float(fallback_dur),
            "gen_elapsed_sec": elapsed,
            "bpm": int(params.get("bpm") or 0),
            "musical_key": params.get("musical_key", "Auto"),
            "seed": seed_now,
            "steps": steps,
            "vocal_mode": params.get("vocal_mode", "auto"),
            "fidelity": int(params.get("fidelity", 75)),
            "creativity": int(params.get("creativity", 60)),
            "favorite": False,
            "created": int(time.time()),
            "peaks": peaks,
        })

    def _run_subprocess_stream(self, cmd: list, env: dict, cwd: str, tag: str, base_pct: int, span_pct: int, stage_lbl: str, detect_vae: bool = False) -> tuple:
        last_lines = []
        vae_notified = False
        cur_pct = base_pct
        self.log_received.emit(f"$ {' '.join(cmd)}")
        self.process = subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, cwd=cwd, start_new_session=True
        )
        for line in self.process.stdout:
            s = line.strip()
            if not s:
                continue
            self.log_received.emit(f"[{tag}] {s}")
            last_lines.append(s)
            if len(last_lines) > 12:
                last_lines.pop(0)
            low = s.lower()

            if tag == "mm-synth":
                m_fr = re.search(r"\[AR\]\s*Frame\s+(\d+)\s*/\s*(\d+)", s)
                m_wn = re.search(r"\[DiT\]\s*Window\s+(\d+)\s*/\s*(\d+)", s)
                if m_fr:
                    frac = min(1.0, int(m_fr.group(1)) / max(1.0, float(m_fr.group(2))))
                    cur_pct = max(cur_pct, int(12 + frac * 34))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_mm_frame", cur=m_fr.group(1), tot=m_fr.group(2)))
                    continue
                if m_wn:
                    cw, tw = int(m_wn.group(1)), max(1, int(m_wn.group(2)))
                    if cw == 1:
                        self.stage_changed.emit(3, "MiniMax DiT")
                    cur_pct = max(cur_pct, int(48 + (cw / float(tw)) * 38))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_mm_win", cur=cw, tot=tw))
                    continue

            if tag == "yue-synth":
                m_sc = re.search(r"\[AR\]\s*Score\s+(\d+)\s*/\s*(\d+)", s)
                m_sm = re.search(r"\[AR\]\s*Semantic\s+(\d+)\s*/\s*(\d+)", s)
                m_nr = re.search(r"\[NAR\]\s*Step\s+(\d+)\s*/\s*(\d+)", s)
                if m_sc:
                    frac = min(1.0, int(m_sc.group(1)) / max(1.0, float(m_sc.group(2))))
                    cur_pct = max(cur_pct, int(12 + frac * 16))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_yue_score", cur=m_sc.group(1), tot=m_sc.group(2)))
                    continue
                if m_sm:
                    frac = min(1.0, int(m_sm.group(1)) / max(1.0, float(m_sm.group(2))))
                    cur_pct = max(cur_pct, int(28 + frac * 28))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_yue_sem", cur=m_sm.group(1), tot=m_sm.group(2)))
                    continue
                if m_nr:
                    cs, ts = int(m_nr.group(1)), max(1, int(m_nr.group(2)))
                    if cs == 1:
                        self.stage_changed.emit(3, "DiT / NAR")
                    cur_pct = max(cur_pct, int(56 + (cs / float(ts)) * 34))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_nar_step", cur=cs, tot=ts))
                    continue

            if tag in ("heartmula", "mulacover"):
                m_up = re.search(r"upload_progress\s+([0-9.]+)", s)
                if m_up:
                    try:
                        pct_u = int(12 + min(1.0, float(m_up.group(1))) * 20)
                        cur_pct = max(cur_pct, pct_u)
                        self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_weights_pct", pct=int(float(m_up.group(1)) * 100)))
                        continue
                    except Exception:
                        pass
                if "heartcodec.flow" in low:
                    self.stage_changed.emit(4, "HeartCodec")
                    cur_pct = max(cur_pct, 80)
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_heartcodec"))
                    continue

            if detect_vae and (not vae_notified) and any(k in low for k in ("vae", "decode", "decoding", "tile", "waveform", "writing wav", "writing mp3")):
                vae_notified = True
                cur_pct = max(cur_pct, 82)
                self.stage_changed.emit(4, i18n.tr("logs.music.stage_vae"))
                self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_vae_decode"))

            m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", s)
            m_step = re.search(r"(?:step|iter|denoise|euler|generating)[^\d]{0,6}(\d+)\s*/\s*(\d+)", s, re.IGNORECASE)
            m_tok = re.search(r"(\d+)\s*(?:tok|tokens|codes)", s, re.IGNORECASE)

            if m_pct:
                try:
                    frac = min(1.0, max(0.0, float(m_pct.group(1)) / 100.0))
                    cur_pct = max(cur_pct, min(97, int(base_pct + frac * span_pct)))
                    lbl_now = i18n.tr("logs.music.stage_vae") if vae_notified else stage_lbl
                    self.generation_progress.emit(cur_pct, f"{lbl_now} ({int(frac * 100)}%)")
                except Exception:
                    pass
            elif m_step:
                try:
                    cs, ts = int(m_step.group(1)), max(1, int(m_step.group(2)))
                    frac = min(1.0, cs / float(ts))
                    cur_pct = max(cur_pct, min(95, int(base_pct + frac * span_pct)))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_step", stage=stage_lbl, cur=cs, tot=ts))
                except Exception:
                    pass
            elif m_tok and tag == "ace-lm":
                cur_pct = min(base_pct + span_pct - 2, cur_pct + 2)
                self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_codes", stage=stage_lbl, count=m_tok.group(1)))
            elif any(k in low for k in ("loaded", "loading", "encoding", "text encoder")):
                cur_pct = min(base_pct + max(5, span_pct // 5), cur_pct + 3)
                self.generation_progress.emit(cur_pct, i18n.tr("logs.music.prog_weights", stage=stage_lbl))

        rc = self.process.wait()
        self.process = None
        return rc, last_lines

    # =========================================================================
    # GENEL GİRİŞ NOKTASI
    # =========================================================================

    def generate_batch(self, params: dict):
        self._cancel_requested = False
        t_start = time.monotonic()
        engine_key = params.get("engine_type", "ace_step")
        model_path = params.get("model_path", "")

        alloc = ConfigManager().get("hardware_allocation", {}).get("music", {})
        hw_profile = HardwareDetector.build_runtime_profile("music", alloc)
        req_backend = str(params.get("backend") or hw_profile["backend"] or "vulkan").lower().split()[0]
        if params.get("dit_gpu") == "cpu":
            req_backend = "cpu"

        bin_path, active_backend = self.resolve_binary(engine_key, preferred_backend=req_backend)
        if not bin_path.is_file():
            msg = i18n.tr("logs.music.engine_missing", engine=engine_key, path=bin_path)
            self.log_received.emit(f"[!] {msg}")
            self.generation_finished.emit(False, msg)
            return

        if req_backend in ("vulkan", "cuda") and active_backend != req_backend and engine_key != "cortiq":
            self.log_received.emit(i18n.pick(
                f"[!] UYARI: '{engine_key}' için {req_backend.upper()} ikilisi kurulu değil; mevcut {active_backend.upper()} ikilisine ({bin_path}) düşüldü! "
                f"GPU hızlandırma için Ayarlar → Motor Yönetimi'nden bu motoru yeniden kurun.",
                f"[!] WARNING: {req_backend.upper()} binary for '{engine_key}' is not installed; falling back to {active_backend.upper()} ({bin_path})! "
                f"Reinstall this engine from Settings → Engine Management for GPU acceleration.",
            ))

        if not model_path or not os.path.isfile(model_path):
            msg = i18n.tr("logs.music.model_missing")
            self.log_received.emit(f"[!] {msg}")
            self.generation_finished.emit(False, msg)
            return

        runners = {
            "ace_music": self._run_acemusic_pipeline,
            "ace_step": self._run_acestep_request_pipeline,
            "yue2": self._run_yue2_request_pipeline,
            "minimax_music": self._run_minimax_pipeline,
            "levo2": self._run_levo2_pipeline,
            "heartmula": self._run_heartmula_pipeline,
        }
        fn = runners.get(engine_key)
        if fn:
            try:
                fn(bin_path, active_backend, params, t_start)
            except Exception as e:
                self.process = None
                self.log_received.emit(i18n.tr("logs.music.pipeline_err_log", engine=engine_key, err=e))
                self.generation_finished.emit(False, i18n.tr("logs.music.pipeline_err", engine=engine_key, err=e))
            return

        if engine_key == "cortiq":
            try:
                self._run_cortiq_music_pipeline(bin_path, params, t_start)
            except Exception as e:
                self.process = None
                self.log_received.emit(i18n.tr("logs.music.pipeline_err_log", engine="cortiq", err=e))
                self.generation_finished.emit(False, i18n.tr("logs.music.pipeline_err", engine="cortiq", err=e))
            return

        # Cortiq CMF yedeği
        out_dir = get_music_output_dir()
        ts = int(time.time())
        out_wav = str(out_dir / f"cortiq_{ts}.wav")
        comp = compile_prompt_for_engine("cortiq", params)
        cmd = [str(bin_path), "run", model_path, "--prompt", comp["prompt"], "--output", out_wav]
        env = self._build_env_for_gpu(active_backend, params.get("dit_gpu", "auto"), bin_path.parent)
        rc, lines = self._run_subprocess_stream(cmd, env, str(bin_path.parent), "cortiq", 10, 85, "Cortiq", detect_vae=True)
        if rc == 0 and os.path.isfile(out_wav):
            elapsed = round(time.monotonic() - t_start, 1)
            self._emit_track_record(Path(out_wav), params, "cortiq", active_backend, -1, 16, elapsed, 0, 1, 60)
            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_one", elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=1, backend="CORTIQ", elapsed=f"{elapsed:.1f}"))
        else:
            detail = " | ".join(lines[-2:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
            self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="Cortiq", code=rc, detail=detail))
