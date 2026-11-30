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
from core.hardware_detector import HardwareDetector
from core.music.audio_utils import (
    WAVEFORM_BARS,
    get_music_output_dir,
    extract_waveform_and_duration,
    eliminate_mid_track_silent_gaps
)
from core.music.prompt_adapter import (
    compile_prompt_for_engine,
    classify_vocal_intent,
)

NATIVE_MUSIC_BINS = {
    "ace_step": ("ace_step", ("ace-synth", "ace-server", "ace-lm")),
    "yue2": ("yue2", ("yue-synth", "yue-server", "yue-plan")),
    "levo2": ("levo2", ("levo-cli", "levo-render", "levo-cantor")),
    "heartmula": ("heartmula", ("mula-cli", "audiocpp_cli")),
    "minimax_music": ("minimax_music", ("mm-synth", "mm-server")),
}


class MusicEngineManager(QObject):
    """5 Yerel C++/Rust Müzik Motoru Yöneticisi (ACE-Step 1.5, YuE 2, MiniMax Music 3, LeVo 2, HeartMuLa/MuLaCover)."""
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
            env["LD_LIBRARY_PATH"] = f"{bin_path.parent}:{env.get('LD_LIBRARY_PATH', '')}"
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
            self.preload_state_changed.emit(False, "Ön-yükleme için geçerli bir müzik modeli seçin.")
            return

        self.log_received.emit(f"[⚡] Seçili quant dosyaları OS önbelleğine (mmap) ısıtılıyor: {Path(model_path).name}")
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
        self.preload_state_changed.emit(True, f"✓ Paket bellekte hazır ({warmed_mb / 1024:.2f} GB ön-yüklendi • {engine_key.upper()})")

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
        env["LD_LIBRARY_PATH"] = f"{eng_dir}:{env.get('LD_LIBRARY_PATH', '')}"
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
        title_seed = (params.get("prompt") or "").strip().split(",")[0][:42].strip() or f"{engine_key.upper()} Parça"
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
                    self.generation_progress.emit(cur_pct, f"MiniMax LM • Kare {m_fr.group(1)}/{m_fr.group(2)}")
                    continue
                if m_wn:
                    cw, tw = int(m_wn.group(1)), max(1, int(m_wn.group(2)))
                    if cw == 1:
                        self.stage_changed.emit(3, "MiniMax DiT")
                    cur_pct = max(cur_pct, int(48 + (cw / float(tw)) * 38))
                    self.generation_progress.emit(cur_pct, f"MiniMax DiT • Pencere {cw}/{tw}")
                    continue

            if tag == "yue-synth":
                m_sc = re.search(r"\[AR\]\s*Score\s+(\d+)\s*/\s*(\d+)", s)
                m_sm = re.search(r"\[AR\]\s*Semantic\s+(\d+)\s*/\s*(\d+)", s)
                m_nr = re.search(r"\[NAR\]\s*Step\s+(\d+)\s*/\s*(\d+)", s)
                if m_sc:
                    frac = min(1.0, int(m_sc.group(1)) / max(1.0, float(m_sc.group(2))))
                    cur_pct = max(cur_pct, int(12 + frac * 16))
                    self.generation_progress.emit(cur_pct, f"Nota (Score) {m_sc.group(1)}/{m_sc.group(2)}")
                    continue
                if m_sm:
                    frac = min(1.0, int(m_sm.group(1)) / max(1.0, float(m_sm.group(2))))
                    cur_pct = max(cur_pct, int(28 + frac * 28))
                    self.generation_progress.emit(cur_pct, f"Semantik Kodlar {m_sm.group(1)}/{m_sm.group(2)}")
                    continue
                if m_nr:
                    cs, ts = int(m_nr.group(1)), max(1, int(m_nr.group(2)))
                    if cs == 1:
                        self.stage_changed.emit(3, "DiT / NAR Sentez")
                    cur_pct = max(cur_pct, int(56 + (cs / float(ts)) * 34))
                    self.generation_progress.emit(cur_pct, f"NAR Sentez • Adım {cs}/{ts}")
                    continue

            if tag in ("heartmula", "mulacover"):
                m_up = re.search(r"upload_progress\s+([0-9.]+)", s)
                if m_up:
                    try:
                        pct_u = int(12 + min(1.0, float(m_up.group(1))) * 20)
                        cur_pct = max(cur_pct, pct_u)
                        self.generation_progress.emit(cur_pct, f"Ağırlıklar yükleniyor (%{int(float(m_up.group(1)) * 100)})")
                        continue
                    except Exception:
                        pass
                if "heartcodec.flow" in low:
                    self.stage_changed.emit(4, "HeartCodec Ses")
                    cur_pct = max(cur_pct, 80)
                    self.generation_progress.emit(cur_pct, "HeartCodec ses dalgasını çözümlüyor...")
                    continue

            if detect_vae and (not vae_notified) and any(k in low for k in ("vae", "decode", "decoding", "tile", "waveform", "writing wav", "writing mp3")):
                vae_notified = True
                cur_pct = max(cur_pct, 82)
                self.stage_changed.emit(4, "VAE Ses Çözümleme")
                self.generation_progress.emit(cur_pct, "VAE ses dalgasını çözümlüyor...")

            m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", s)
            m_step = re.search(r"(?:step|iter|denoise|euler|generating)[^\d]{0,6}(\d+)\s*/\s*(\d+)", s, re.IGNORECASE)
            m_tok = re.search(r"(\d+)\s*(?:tok|tokens|codes)", s, re.IGNORECASE)

            if m_pct:
                try:
                    frac = min(1.0, max(0.0, float(m_pct.group(1)) / 100.0))
                    cur_pct = max(cur_pct, min(97, int(base_pct + frac * span_pct)))
                    lbl_now = "VAE Ses Çözümleme" if vae_notified else stage_lbl
                    self.generation_progress.emit(cur_pct, f"{lbl_now} (%{int(frac * 100)})")
                except Exception:
                    pass
            elif m_step:
                try:
                    cs, ts = int(m_step.group(1)), max(1, int(m_step.group(2)))
                    frac = min(1.0, cs / float(ts))
                    cur_pct = max(cur_pct, min(95, int(base_pct + frac * span_pct)))
                    self.generation_progress.emit(cur_pct, f"{stage_lbl} • Adım {cs}/{ts}")
                except Exception:
                    pass
            elif m_tok and tag == "ace-lm":
                cur_pct = min(base_pct + span_pct - 2, cur_pct + 2)
                self.generation_progress.emit(cur_pct, f"{stage_lbl} • {m_tok.group(1)} kod üretildi")
            elif any(k in low for k in ("loaded", "loading", "encoding", "text encoder")):
                cur_pct = min(base_pct + max(5, span_pct // 5), cur_pct + 3)
                self.generation_progress.emit(cur_pct, f"{stage_lbl} • Ağırlıklar yükleniyor...")

        rc = self.process.wait()
        self.process = None
        return rc, last_lines

    # =========================================================================
    # 1. ACE-STEP 1.5 (ace-lm + ace-synth)
    # =========================================================================
    def _run_acestep_request_pipeline(self, synth_bin: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("ace_step", params)
        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)

        duration = int(comp.get("duration") or 0)
        steps = int(params.get("steps") or 8)
        vram_prof = str(params.get("vram_profile") or "auto")
        ref_audio = (params.get("ref_audio") or "").strip()
        ref_mode = str(params.get("ref_mode") or "cover")
        lora_path = (params.get("lora_path") or "").strip()
        lora_weight = float(params.get("lora_weight", 0.85))

        low_mname = os.path.basename(params.get("model_path", "")).lower()
        is_sftturbo = "sftturbo" in low_mname
        is_pure_turbo = ("turbo" in low_mname) and (not is_sftturbo)
        if is_pure_turbo and steps > 12:
            self.log_received.emit(f"[i] ACE-Step Turbo modeli için adım sayısı {steps} -> 8 olarak optimize edildi (ses kalitesi koruması).")
            steps = 8
        guidance_scale = comp["cfg_dit"]
        shift_val = float(comp.get("shift", 3.0))
        ace_fmt, _ = self._pick_best_output_format(synth_bin)

        has_ref = bool(ref_audio and os.path.isfile(ref_audio))
        task_map = {"cover": "cover", "style": "text2music", "extend": "extend", "repaint": "repaint"}
        req_obj = {
            "output_format": ace_fmt,
            "caption": comp["prompt"],
            "lyrics": comp["lyrics"],
            **({"duration": float(duration)} if duration > 0 else {}),
            "bpm": comp["bpm"],
            "keyscale": "" if comp["musical_key"] == "Auto" else comp["musical_key"],
            "timesignature": "",
            "vocal_language": comp.get("vocal_language", ""),
            "use_cot_caption": bool(comp.get("use_cot_caption", False)),
            "seed": seed_val,
            "lm_seed": seed_val,
            "inference_steps": steps,
            "guidance_scale": guidance_scale,
            "shift": shift_val,
            "lm_temperature": comp["temperature"],
            "lm_top_k": comp["top_k"],
            "lm_top_p": comp["top_p"],
            "lm_cfg_scale": comp["cfg_lm"],
            "lm_batch_size": batch_count,
            "synth_batch_size": 1,
            "task_type": task_map.get(ref_mode, "cover") if has_ref else "text2music",
        }
        if has_ref and ref_mode in ("cover", "extend", "repaint"):
            req_obj["audio_cover_strength"] = comp["cover_strength"]
        if params.get("lm_path") and os.path.isfile(params["lm_path"]):
            req_obj["lm_model"] = os.path.basename(params["lm_path"])
        if params.get("model_path") and os.path.isfile(params["model_path"]):
            req_obj["synth_model"] = os.path.basename(params["model_path"])
        if lora_path and os.path.isfile(lora_path):
            req_obj["adapter"] = os.path.basename(lora_path)
            req_obj["adapter_scale"] = round(lora_weight, 2)

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = f"{synth_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"

        lm_bin = synth_bin.parent / "ace-lm"
        use_lm = bool(params.get("lm_path") and os.path.isfile(params["lm_path"]) and lm_bin.is_file() and os.access(lm_bin, os.X_OK))

        dit_gpu = params.get("dit_gpu", "auto")
        lm_gpu = params.get("lm_gpu", "none")
        dit_dev = self._resolve_device_arg(active_backend, dit_gpu)
        lm_dev = self._resolve_device_arg(active_backend, lm_gpu, fallback_gpu_key=dit_gpu)

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(6, f"ACE-Step hazırlanıyor ({active_backend.upper()})...")

        with tempfile.TemporaryDirectory(prefix="las_acestep_") as tmp:
            tmp_path = Path(tmp)
            stage_dir = tmp_path / "models"
            linked = self._stage_selected_model_dir(stage_dir, params)
            self.log_received.emit(
                f"[+] ACE-Step ({active_backend.upper()} • DiT={dit_dev or 'Oto'} • LM={lm_dev or 'Oto'} • "
                f"LM_CFG={comp['cfg_lm']} • Temp={comp['temperature']} • TopK={comp['top_k']}): {', '.join(linked)}"
            )

            work_dir = tmp_path / "work"
            work_dir.mkdir(parents=True, exist_ok=True)
            req_json = work_dir / "request.json"
            req_json.write_text(json.dumps(req_obj, indent=2, ensure_ascii=False), encoding="utf-8")

            synth_requests = [str(req_json)]

            if use_lm:
                lm_help = self._get_help_text(lm_bin)
                lm_cmd = [str(lm_bin), "--models", str(stage_dir), "--request", str(req_json)]
                if lm_dev and "--device" in lm_help:
                    lm_cmd.extend(["--device", lm_dev])

                self.stage_changed.emit(2, "Beste LLM")
                self.generation_progress.emit(12, "Beste LLM (ace-lm) şarkı yapısını planlıyor...")
                rc_lm, lm_lines = self._run_subprocess_stream(lm_cmd, env, str(work_dir), "ace-lm", 12, 34, "Beste LLM")
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                    return
                if rc_lm != 0:
                    err_hint = " | ".join(lm_lines[-3:]) if lm_lines else f"çıkış kodu {rc_lm}"
                    self.generation_finished.emit(False, f"ace-lm hatası (kod {rc_lm}): {err_hint}")
                    return

                new_jsons = sorted(
                    [str(f) for f in work_dir.glob("*.json") if f.resolve() != req_json.resolve()],
                    key=lambda x: os.path.basename(x)
                )
                if new_jsons:
                    use_cot = bool(comp.get("use_cot_caption", False))
                    last_em = {}
                    for j_idx, jp in enumerate(new_jsons):
                        try:
                            em = json.loads(Path(jp).read_text(encoding="utf-8"))
                            if not use_cot:
                                em["caption"] = comp["prompt"]
                            # duration'a dokunma: ace-lm'nin ürettiği 5Hz audio_codes uzunluğuyla birebir uyumlu kalmalı
                            em["inference_steps"] = steps
                            em["guidance_scale"] = guidance_scale
                            em["shift"] = shift_val
                            em["seed"] = seed_val + j_idx
                            if comp.get("is_instrumental"):
                                em["lyrics"] = "[Instrumental]"
                                em["vocal_language"] = "unknown"
                            if params.get("model_path") and os.path.isfile(params["model_path"]):
                                em["synth_model"] = os.path.basename(params["model_path"])
                            Path(jp).write_text(json.dumps(em, indent=2, ensure_ascii=False), encoding="utf-8")
                            last_em = em
                        except Exception:
                            pass
                    c_cnt = len(str(last_em.get("audio_codes", "")).split())
                    eff_d = last_em.get("duration", duration)
                    cot_lbl = "CoT-Gen" if use_cot else "Locked"
                    self.log_received.emit(
                        f"[✓] ACE-Step request0.json hazır ({eff_d}s • {c_cnt} kod • {cot_lbl} • "
                        f"DiT_CFG={guidance_scale} • shift={shift_val} • steps={steps} • lm_top_k={comp['top_k']})."
                    )
                    synth_requests = new_jsons
            elif batch_count > 1:
                synth_requests = []
                for bi in range(batch_count):
                    r_copy = dict(req_obj)
                    r_copy["seed"] = seed_val + bi
                    r_copy["lm_batch_size"] = 1
                    rp = work_dir / f"request_{bi}.json"
                    rp.write_text(json.dumps(r_copy, indent=2, ensure_ascii=False), encoding="utf-8")
                    synth_requests.append(str(rp))

            synth_cmd = [str(synth_bin), "--models", str(stage_dir), "--request", *synth_requests]
            if dit_dev:
                synth_cmd.extend(["--device", dit_dev])
            if lora_path and os.path.isfile(lora_path):
                synth_cmd.extend(["--adapters", str(Path(lora_path).parent)])
            if has_ref:
                synth_cmd.extend(["--src-audio" if ref_mode in ("cover", "extend", "repaint") else "--ref-audio", ref_audio])
            synth_help = self._get_help_text(synth_bin)
            dit_vram_gb = 0.0
            if dit_gpu.startswith("gpu_"):
                try:
                    g_list = HardwareDetector.get_gpu_details()
                    g_i = int(dit_gpu.split("_", 1)[1])
                    if 0 <= g_i < len(g_list):
                        dit_vram_gb = float(g_list[g_i].get("effective_vram_gb") or 0.0)
                except Exception:
                    pass
            eff_synth_dur = float(locals().get("eff_d") or duration or 180)
            low_vram_needed = (vram_prof == "low") or (0.0 < dit_vram_gb <= 8.5 and eff_synth_dur >= 180)
            if low_vram_needed:
                if "--vae-chunk" in synth_help:
                    synth_cmd.extend(["--vae-chunk", "512"])
                if "--no-batch-cfg" in synth_help:
                    synth_cmd.append("--no-batch-cfg")

            self.stage_changed.emit(3, "DiT Sentez")
            self.generation_progress.emit(48 if use_lm else 18, "DiT ses sentezi (ace-synth) çalışıyor...")
            rc_s, s_lines = self._run_subprocess_stream(
                synth_cmd, env, str(work_dir), "ace-synth",
                48 if use_lm else 18, 42 if use_lm else 72, "DiT Sentez", detect_vae=True
            )
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                return
            if rc_s != 0:
                err_hint = " | ".join(s_lines[-3:]) if s_lines else f"çıkış kodu {rc_s}"
                self.generation_finished.emit(False, f"ace-synth hatası (kod {rc_s}): {err_hint}")
                return

            produced_files = sorted(
                [f for f in work_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                key=lambda x: x.stat().st_mtime
            )
            if not produced_files:
                self.generation_finished.emit(False, "ace-synth tamamlandı fakat ses dosyası oluşmadı.")
                return

            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "acestep")[:26]).strip("_") or "acestep"
            for idx, src_f in enumerate(produced_files):
                if eliminate_mid_track_silent_gaps(str(src_f), max_silence_sec=2.8, silence_db=-54.0, crossfade_sec=0.30):
                    self.log_received.emit("[✓] DSP: Parça ortasındaki >2.8 sn ölü dijital sessizlik otomatik temizlendi.")
                dst_path = out_dir / f"{slug}_{ts}_v{idx + 1}{src_f.suffix.lower()}"
                shutil.move(str(src_f), str(dst_path))
                self._emit_track_record(dst_path, params, "ace_step", active_backend, seed_val + idx, steps, elapsed, idx, len(produced_files), duration or 30)

            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ {len(produced_files)} parça üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ {len(produced_files)} parça üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")

    # =========================================================================
    # 2. YuE 2 (yue-synth + opsiyonel yue-transcribe Cover / yue-tokenize Ref)
    # =========================================================================
    def _run_yue2_request_pipeline(self, synth_bin: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("yue2", params)
        model_path = params.get("model_path", "")
        codec_path = params.get("codec_path", "")
        lora_path = (params.get("lora_path") or "").strip()
        ref_audio = (params.get("ref_audio") or "").strip()
        ref_mode = str(params.get("ref_mode") or "cover")
        src_folder = Path(params.get("folder_path") or Path(model_path).parent)

        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        duration = comp["duration"]
        steps = int(params.get("steps") or 24)
        dit_dev = self._resolve_device_arg(active_backend, params.get("dit_gpu", "auto"))

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = f"{synth_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(6, f"YuE 2 hazırlanıyor ({os.path.basename(model_path)} • {active_backend.upper()})...")

        with tempfile.TemporaryDirectory(prefix="las_yue2_") as tmp:
            work_dir = Path(tmp)
            ref_score_path = None
            ref_tokens_path = None

            # Referans Ses -> Cover (yue-transcribe -> --score) veya Stil/Devam (yue-tokenize -> --tokens)
            if ref_audio and os.path.isfile(ref_audio):
                if ref_mode == "cover":
                    tr_bin = synth_bin.parent / "yue-transcribe"
                    ss_cands = sorted(src_folder.glob("*SheetSage*.gguf"), key=lambda x: x.stat().st_size)
                    if tr_bin.is_file() and ss_cands:
                        out_abc = work_dir / "ref_score.abc"
                        tr_cmd = [str(tr_bin), "--model", str(ss_cands[0]), "--audio", ref_audio, "--out", str(out_abc)]
                        if dit_dev:
                            tr_cmd.extend(["--device", dit_dev])
                        self.log_received.emit(f"[+] YuE 2 Cover: Referans sesten nota çıkarılıyor ({ss_cands[0].name})...")
                        rc_t, _ = self._run_subprocess_stream(tr_cmd, env, str(work_dir), "yue-transcribe", 6, 6, "Nota Analizi")
                        if rc_t == 0 and out_abc.is_file():
                            ref_score_path = out_abc
                else:
                    tk_bin = synth_bin.parent / "yue-tokenize"
                    tk_cands = sorted(src_folder.glob("*tokenizer*.gguf"), key=lambda x: x.stat().st_size)
                    if tk_bin.is_file() and tk_cands:
                        out_csv = work_dir / "ref_codes.csv"
                        tk_cmd = [str(tk_bin), "--model", str(tk_cands[0]), "--audio", ref_audio, "--out", str(out_csv)]
                        if dit_dev:
                            tk_cmd.extend(["--device", dit_dev])
                        self.log_received.emit(f"[+] YuE 2 Stil/Devam: Referans ses tokenize ediliyor ({tk_cands[0].name})...")
                        rc_k, _ = self._run_subprocess_stream(tk_cmd, env, str(work_dir), "yue-tokenize", 6, 6, "Ses Tokenizasyon")
                        if rc_k == 0 and out_csv.is_file():
                            ref_tokens_path = out_csv

            yue_fmt, yue_ext = self._pick_best_output_format(synth_bin)
            out_audio = work_dir / f"song{yue_ext}"

            # yue-synth kesin JSON anahtarları: style, lyrics, cot, output_format, lm_seed, seed, steps, cfg_scale, temperature, top_k, top_p
            req_obj = {
                "style": comp["prompt"],
                "tags": comp["prompt"],
                "caption": comp["prompt"],
                "lyrics": comp["lyrics"],
                "cot": "full",
                "output_format": yue_fmt,
                "lm_seed": seed_val,
                "seed": seed_val,
                "steps": steps,
                "lm_batch_size": batch_count,
                "synth_batch_size": 1,
                "cfg_scale": comp["cfg_dit"],
                "temperature": comp["temperature"],
                "top_k": comp["top_k"],
                "top_p": comp["top_p"],
                "abc_sampling": comp["abc_sampling"],
                "semantic_sampling": comp["semantic_sampling"],
            }
            if duration > 0:
                req_obj["duration"] = float(duration)
            if lora_path and os.path.isfile(lora_path):
                req_obj["adapter"] = os.path.basename(lora_path)
                req_obj["adapter_scale"] = round(float(params.get("lora_weight", 0.85)), 2)

            req_json = work_dir / "request.json"
            req_json.write_text(json.dumps(req_obj, indent=2, ensure_ascii=False), encoding="utf-8")

            cmd = [str(synth_bin), "--model", model_path]
            if codec_path and os.path.isfile(codec_path):
                cmd.extend(["--vae", codec_path])
            cmd.extend([
                "--request", str(req_json),
                "--out", str(out_audio),
                "--steps", str(steps),
                "--lm-seed", str(seed_val),
                "--seed", str(seed_val),
            ])
            if duration > 0:
                cmd.extend(["--duration", str(duration)])
            if dit_dev:
                cmd.extend(["--device", dit_dev])
            yue_help = self._get_help_text(synth_bin)
            if "--max-seq" in yue_help:
                cmd.extend(["--max-seq", str(int(comp.get("yue_max_seq") or 16384))])
            if ref_score_path:
                cmd.extend(["--score", str(ref_score_path)])
            if ref_tokens_path:
                cmd.extend(["--tokens", str(ref_tokens_path)])
            if lora_path and os.path.isfile(lora_path):
                cmd.extend(["--adapters", str(Path(lora_path).parent)])

            self.log_received.emit(
                f"[+] YuE 2 başlatılıyor ({active_backend.upper()} • Cihaz={dit_dev or 'Oto'} • "
                f"CFG={comp['cfg_dit']} • Temp={comp['temperature']} • TopK={comp['top_k']} • TopP={comp['top_p']} • Adım={steps})"
            )
            self.stage_changed.emit(2, "Nota & Kodlar")
            self.generation_progress.emit(12, f"YuE 2 nota ve ses kodlarını besteliyor ({active_backend.upper()})...")
            rc, lines = self._run_subprocess_stream(cmd, env, str(work_dir), "yue-synth", 12, 82, "YuE 2 Sentez", detect_vae=True)
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                return
            if rc != 0:
                detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                self.generation_finished.emit(False, f"yue-synth hatası (kod {rc}): {detail}")
                return

            produced = sorted(
                [f for f in work_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                key=lambda x: x.stat().st_mtime
            )
            if not produced:
                self.generation_finished.emit(False, "yue-synth tamamlandı fakat ses dosyası bulunamadı.")
                return

            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "yue2")[:26]).strip("_") or "yue2"
            for idx, src_f in enumerate(produced):
                dst = out_dir / f"{slug}_{ts}_v{idx + 1}{src_f.suffix.lower()}"
                shutil.move(str(src_f), str(dst))
                self._emit_track_record(dst, params, "yue2", active_backend, seed_val + idx, steps, elapsed, idx, len(produced), duration or 60)

            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ {len(produced)} parça üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ {len(produced)} parça üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")

    # =========================================================================
    # 3. MiniMax Music 3 (mm-synth --request JSON: lm_cfg, dit_cfg, wav24)
    # =========================================================================
    @staticmethod
    def _measure_audio_rms(audio_path: Path):
        """WAV/MP3/FLAC ciktisinin ortalama ses genligini (RMS) hizlica olcer (sessiz/NaN veya clip tespiti)."""
        try:
            import wave
            import numpy as np
            if audio_path.suffix.lower() == ".wav":
                with wave.open(str(audio_path), "rb") as w:
                    sw = w.getsampwidth()
                    raw = w.readframes(w.getnframes())
                if not raw:
                    return 0.0
                if sw == 3:
                    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
                    vals = (
                        b[:, 0].astype(np.int32)
                        | (b[:, 1].astype(np.int32) << 8)
                        | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
                    ).astype(np.float32) / 8388608.0
                elif sw == 2:
                    vals = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                else:
                    return None
                return float(np.sqrt(np.mean(vals ** 2))) if vals.size else 0.0
            if shutil.which("ffmpeg"):
                r = subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(audio_path), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15
                )
                if r.returncode == 0 and r.stdout:
                    vals = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
                    return float(np.sqrt(np.mean(vals ** 2))) if vals.size else 0.0
        except Exception:
            pass
        return None

    def _run_minimax_pipeline(self, synth_bin: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("minimax_music", params)
        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        duration = int(comp.get("duration") or 0)
        if duration <= 0:
            spoken_lns = [ln for ln in (comp.get("lyrics") or "").splitlines() if ln.strip() and not ln.strip().startswith("[")]
            duration = max(120, min(240, len(spoken_lns) * 7 + 30)) if spoken_lns else 180
        steps = int(params.get("steps") or 30)
        dit_dev = self._resolve_device_arg(active_backend, params.get("dit_gpu", "auto"))

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = f"{synth_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(6, f"MiniMax Music 3 hazırlanıyor ({active_backend.upper()})...")

        with tempfile.TemporaryDirectory(prefix="las_minimax_") as tmp:
            tmp_path = Path(tmp)
            stage_dir = tmp_path / "models"
            linked = self._stage_selected_model_dir(stage_dir, params)
            src_folder = params.get("folder_path") or (str(Path(params["model_path"]).parent) if params.get("model_path") else "")
            if src_folder and os.path.isdir(src_folder):
                for key_pat in ("language_model", "vocoder", "condition_encoder", "rvq_depth"):
                    if not any(key_pat in n.lower() for n in linked):
                        if key_pat == "rvq_depth":
                            cands = sorted(Path(src_folder).glob(f"*{key_pat}*.gguf"), key=lambda x: (0 if "q8" in x.name.lower() else 1, x.stat().st_size))
                        else:
                            cands = sorted(Path(src_folder).glob(f"*{key_pat}*.gguf"), key=lambda x: x.stat().st_size, reverse=True)
                        if cands:
                            dst = stage_dir / cands[0].name
                            if not dst.exists():
                                os.symlink(os.path.abspath(str(cands[0])), dst)
                                linked.append(cands[0].name)
            self.log_received.emit(f"[+] MiniMax Music 3 paketi (--models): {', '.join(linked)}")

            work_dir = tmp_path / "work"
            work_dir.mkdir(parents=True, exist_ok=True)
            mm_fmt, mm_ext = self._pick_best_output_format(synth_bin)
            produced = 0

            for idx in range(batch_count):
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                    return
                s_now = seed_val + idx
                out_f = work_dir / f"mm_{idx}{mm_ext}"
                # mm-synth kesin JSON anahtarları: caption, lyrics, output_format, lm_cfg, dit_cfg, lm_seed, seed, steps, duration
                req_obj = {
                    "caption": comp["prompt"],
                    "lyrics": comp["lyrics"],
                    "output_format": mm_fmt,
                    "steps": steps,
                    "seed": s_now,
                    "lm_seed": s_now,
                    "lm_cfg": comp["cfg_lm"],
                    "dit_cfg": comp["cfg_dit"],
                    "lm_temperature": comp["temperature"],
                    "temperature": comp["temperature"],
                    "lm_top_k": comp["top_k"],
                    "top_k": comp["top_k"],
                    "lm_top_p": comp["top_p"],
                    "top_p": comp["top_p"],
                }
                if duration > 0:
                    req_obj["duration"] = float(duration)

                req_json = work_dir / f"request_{idx}.json"
                req_json.write_text(json.dumps(req_obj, indent=2, ensure_ascii=False), encoding="utf-8")

                cmd = [
                    str(synth_bin), "--models", str(stage_dir),
                    "--request", str(req_json),
                    "--out", str(out_f),
                    "--steps", str(steps),
                    "--seed", str(s_now),
                    "--lm-seed", str(s_now),
                ]
                if duration > 0:
                    cmd.extend(["--duration", str(duration)])
                mm_help = self._get_help_text(synth_bin)
                if "--max-seq" in mm_help:
                    opt_seq = max(2048, min(16384, int((duration or 180) * 28) + 1024))
                    cmd.extend(["--max-seq", str(opt_seq)])
                if dit_dev:
                    cmd.extend(["--device", dit_dev])

                self.log_received.emit(
                    f"[i] MiniMax İstek JSON (Format={mm_fmt}, lm_cfg={comp['cfg_lm']}, dit_cfg={comp['cfg_dit']}, "
                    f"Temp={comp['temperature']}, TopK={comp['top_k']}, Süre={duration or 'Otonom'})"
                )
                self.stage_changed.emit(2, "MiniMax LM")
                self.generation_progress.emit(12, f"MiniMax LM ses kodlarını üretiyor ({active_backend.upper()})...")
                rc, lines = self._run_subprocess_stream(cmd, env, str(work_dir), "mm-synth", 12, 82, "MiniMax Sentez", detect_vae=True)
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                    return
                if rc != 0:
                    detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                    self.generation_finished.emit(False, f"mm-synth hatası (kod {rc}): {detail}")
                    return

                found_audio = [out_f] if out_f.is_file() else sorted(
                    [f for f in work_dir.glob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                    key=lambda x: x.stat().st_mtime, reverse=True
                )[:1]
                if found_audio:
                    rms_val = self._measure_audio_rms(found_audio[0])
                    if rms_val is not None and (rms_val < 0.0002 or rms_val > 0.85):
                        kind_s = "tamamen sessiz (NaN)" if rms_val < 0.0002 else f"aşırı kırpılmış/patlamış (RMS={rms_val:.2f})"
                        cur_m = os.path.basename(params.get("model_path", ""))
                        cur_lm = os.path.basename(params.get("lm_path", ""))
                        alt_hint = ""
                        if src_folder and os.path.isdir(src_folder):
                            alts = [p.name for p in sorted(Path(src_folder).glob("*transformer*.gguf")) if p.name != cur_m]
                            if alts:
                                alt_hint = f" Sağ panelden alternatif quant seçmeyi deneyin (örn. {alts[0]})."
                        warn_msg = (
                            f"MiniMax Music 3 {kind_s} çıktı üretti ({cur_m}"
                            + (f" + {cur_lm}" if cur_lm else "")
                            + f"). Seçili quant dosyası sayısal taşmaya (NaN) yol açıyor olabilir.{alt_hint}"
                        )
                        self.log_received.emit(f"[HATA] {warn_msg}")
                        self.generation_finished.emit(False, warn_msg)
                        return
                    ts = int(time.time())
                    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "minimax")[:26]).strip("_") or "minimax"
                    dst = out_dir / f"{slug}_{ts}_v{idx + 1}{found_audio[0].suffix.lower()}"
                    shutil.move(str(found_audio[0]), str(dst))
                    elapsed = round(time.monotonic() - t_start, 1)
                    produced += 1
                    self._emit_track_record(dst, params, "minimax_music", active_backend, s_now, steps, elapsed, idx, batch_count, duration or 180)

            if produced == 0:
                self.generation_finished.emit(False, "mm-synth tamamlandı fakat ses dosyası oluşmadı.")
                return
            elapsed = round(time.monotonic() - t_start, 1)
            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ {produced} parça üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ {produced} parça üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")

    # =========================================================================
    # 4. LeVo 2 (levo-cli -> levo-render + Vulkan VAE limit aşımında CPU kurtarma)
    # =========================================================================
    @staticmethod
    def _resolve_levo_backend_args(active_backend: str, gpu_key: str, fallback_gpu_key: str = "auto") -> list:
        eff_key = fallback_gpu_key if (not gpu_key or gpu_key == "none") else gpu_key
        if active_backend == "cpu" or eff_key == "cpu":
            return ["--backend", "cpu"]
        b_flag = "cuda" if active_backend == "cuda" else "gpu"
        args = ["--backend", b_flag]
        all_gpus = HardwareDetector.get_gpu_details()
        if eff_key.startswith("gpu_"):
            try:
                idx = int(eff_key.split("_", 1)[1])
                if 0 <= idx < len(all_gpus):
                    g = all_gpus[idx]
                    dev_id = HardwareDetector._vendor_local_index(g, all_gpus, "nvidia") if active_backend == "cuda" else str(g.get("vk_index", idx))
                    args.extend(["--device", str(dev_id)])
            except Exception:
                pass
        return args

    def _run_levo2_pipeline(self, cli_bin: Path, active_backend: str, params: dict, t_start: float):
        render_bin = cli_bin.parent / "levo-render"
        if not (render_bin.is_file() and os.access(render_bin, os.X_OK)):
            self.generation_finished.emit(False, f"levo-render ikilisi bulunamadı: {render_bin}")
            return

        comp = compile_prompt_for_engine("levo2", params)
        model_path = params.get("model_path", "")
        src_folder = Path(params.get("folder_path") or Path(model_path).parent)
        chosen_codec = (params.get("codec_path") or "").strip()
        vram_prof = str(params.get("vram_profile") or "auto")

        flow_path, vae_path = "", ""
        if chosen_codec and os.path.isfile(chosen_codec):
            low_c = os.path.basename(chosen_codec).lower()
            if "flow" in low_c:
                flow_path = chosen_codec
            elif "vae" in low_c:
                vae_path = chosen_codec

        if not vae_path:
            vae_cands = sorted(src_folder.glob("*vae*.gguf"), key=lambda x: x.stat().st_size)
            if vae_cands:
                vae_path = str(vae_cands[0])
        if not flow_path:
            flow_cands = sorted(src_folder.glob("*flow*.gguf"), key=lambda x: x.stat().st_size)
            if flow_cands:
                flow_path = str(flow_cands[-1] if vram_prof == "high" else flow_cands[0])

        if not flow_path or not vae_path:
            self.generation_finished.emit(False, f"LeVo 2 flow/vae eksik (flow={flow_path or 'YOK'}, vae={vae_path or 'YOK'}).")
            return

        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        eff_duration = comp["duration"] if comp["duration"] > 0 else 120
        steps = int(params.get("steps") or 20)
        cfg_val = comp["cfg_dit"]

        dit_gpu = params.get("dit_gpu", "auto")
        lm_gpu = params.get("lm_gpu", "none")
        lm_hw_args = self._resolve_levo_backend_args(active_backend, lm_gpu, fallback_gpu_key=dit_gpu)
        ren_hw_args = self._resolve_levo_backend_args(active_backend, dit_gpu)

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = f"{cli_bin.parent}:{env.get('LD_LIBRARY_PATH', '')}"

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(5, f"LeVo 2 hazırlanıyor ({active_backend.upper()})...")
        self.log_received.emit(
            f"[+] LeVo 2: LM={os.path.basename(model_path)}, Flow={os.path.basename(flow_path)}, "
            f"VAE={os.path.basename(vae_path)} (Süre={eff_duration}s, Adım={steps}, CFG={cfg_val}) • prompt=[{comp['prompt']}]"
        )

        produced = 0
        with tempfile.TemporaryDirectory(prefix="las_levo2_") as tmp:
            work_dir = Path(tmp)
            lyrics_file = work_dir / "lyrics.txt"
            lyrics_file.write_text(comp["lyrics"], encoding="utf-8")

            for idx in range(batch_count):
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim durduruldu.")
                    return

                s_now = seed_val + idx
                tok_file = work_dir / f"tokens_{idx}.npy"
                out_wav = work_dir / f"song_{idx}.wav"
                take_lbl = f" ({idx + 1}/{batch_count})" if batch_count > 1 else ""

                cli_cmd = [
                    str(cli_bin),
                    "--model", model_path,
                    "--lyrics", str(lyrics_file),
                    "--prompt", comp["prompt"],
                    "--duration", str(eff_duration),
                    "--output", str(tok_file),
                    "--seed", str(s_now),
                    "--progress", "plain",
                    "--progress-interval", "1",
                    *lm_hw_args,
                ]
                if int(params.get("creativity", 60)) <= 15:
                    cli_cmd.append("--greedy")

                self.stage_changed.emit(2, f"LeVo LM{take_lbl}")
                self.generation_progress.emit(10, f"Aşama 1/2: LeVo 2 tokenları üretiyor{take_lbl}...")
                rc1, l1 = self._run_subprocess_stream(cli_cmd, env, str(work_dir), "levo-cli", 10, 42, f"LeVo LM{take_lbl}")
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim durduruldu.")
                    return
                if rc1 != 0 or not tok_file.is_file():
                    detail = " | ".join(l1[-3:]) if l1 else f"çıkış kodu {rc1}"
                    self.generation_finished.emit(False, f"levo-cli hatası (kod {rc1}): {detail}")
                    return

                ren_cmd = [
                    str(render_bin),
                    str(tok_file),
                    "--flow-model", flow_path,
                    "--vae-model", vae_path,
                    "--output", str(out_wav),
                    "--steps", str(steps),
                    "--cfg", str(cfg_val),
                    "--seed", str(s_now),
                    "--progress", "plain",
                    "--progress-interval", "1",
                    *ren_hw_args,
                ]
                self.stage_changed.emit(3, f"LeVo Flow/VAE{take_lbl}")
                self.generation_progress.emit(54, f"Aşama 2/2: LeVo 2 Flow & VAE sentezliyor{take_lbl}...")
                rc2, l2 = self._run_subprocess_stream(ren_cmd, env, str(work_dir), "levo-render", 54, 42, f"LeVo Render{take_lbl}", detect_vae=True)
                if self._cancel_requested:
                    self.generation_finished.emit(False, "Üretim durduruldu.")
                    return

                err_blob = " ".join(l2).lower()
                if (rc2 != 0 or not out_wav.is_file()) and active_backend != "cpu" and any(
                    k in err_blob for k in ("outofdevicememory", "cannot allocate vae", "exceeds device buffer", "failed to allocate")
                ):
                    self.log_received.emit(
                        "[!] GPU sürücüsü tek-buffer limitine takıldı. Üretilen tokenlar korunarak CPU kurtarma ile tamamlanıyor..."
                    )
                    cpu_ren_bin = cli_bin.parent.parent / "cpu" / "levo-render"
                    use_ren = cpu_ren_bin if (cpu_ren_bin.is_file() and os.access(cpu_ren_bin, os.X_OK)) else render_bin
                    cpu_env = dict(env)
                    cpu_env["LD_LIBRARY_PATH"] = f"{use_ren.parent}:{os.environ.get('LD_LIBRARY_PATH', '')}"
                    ren_cmd_cpu = [
                        str(use_ren), str(tok_file),
                        "--flow-model", flow_path, "--vae-model", vae_path,
                        "--output", str(out_wav), "--steps", str(steps),
                        "--cfg", str(cfg_val), "--seed", str(s_now),
                        "--progress", "plain", "--progress-interval", "1", "--backend", "cpu",
                    ]
                    self.stage_changed.emit(4, f"LeVo VAE (CPU Kurtarma){take_lbl}")
                    rc2, l2 = self._run_subprocess_stream(ren_cmd_cpu, cpu_env, str(work_dir), "levo-render-cpu", 72, 24, f"LeVo Render CPU{take_lbl}", detect_vae=True)
                    if self._cancel_requested:
                        self.generation_finished.emit(False, "Üretim durduruldu.")
                        return

                if rc2 != 0 or not out_wav.is_file():
                    detail = " | ".join(l2[-3:]) if l2 else f"çıkış kodu {rc2}"
                    self.generation_finished.emit(False, f"levo-render hatası (kod {rc2}): {detail}")
                    return

                elapsed = round(time.monotonic() - t_start, 1)
                ts = int(time.time())
                slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "levo2")[:26]).strip("_") or "levo2"
                dst = out_dir / f"{slug}_{ts}_v{idx + 1}.wav"
                shutil.move(str(out_wav), str(dst))
                produced += 1
                self._emit_track_record(dst, params, "levo2", active_backend, s_now, steps, elapsed, idx, batch_count, eff_duration)

        elapsed = round(time.monotonic() - t_start, 1)
        self.stage_changed.emit(5, "Tamamlandı")
        self.generation_progress.emit(100, f"✓ {produced} LeVo 2 parçası üretildi ({elapsed:.1f} sn)")
        self.generation_finished.emit(True, f"✓ {produced} parça üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")

    # =========================================================================
    # 5. HeartMuLa & MuLaCover (audiocpp_cli: 24-bit WAV, CFG, Temp, Top-K/P, Cover)
    # =========================================================================
    def _run_heartmula_pipeline(self, bin_path: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("heartmula", params)
        model_path = params.get("model_path", "")
        low_m = os.path.basename(model_path).lower()
        ref_audio = (params.get("ref_audio") or "").strip()
        ref_mode = str(params.get("ref_mode") or "cover")
        is_cover = "mulacover" in low_m
        family = "mulacover" if is_cover else "heartmula"

        if is_cover and (not ref_audio or not os.path.isfile(ref_audio)):
            self.generation_finished.emit(
                False,
                "MuLaCover modeli referans ses gerektirir. Sol panelden 'Referans Ses / Cover' seçin veya heartmula-*.gguf quantını kullanın."
            )
            return

        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        eff_duration = comp["duration"] if comp["duration"] > 0 else 120
        steps = int(params.get("steps") or 10)

        out_dir = get_music_output_dir()
        env = self._build_env_for_gpu(active_backend, params.get("dit_gpu", "auto"), bin_path.parent)
        backend_arg = active_backend if active_backend in ("vulkan", "cuda", "cpu") else "vulkan"

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(6, f"{family.upper()} hazırlanıyor ({backend_arg.upper()})...")
        self.log_received.emit(
            f"[+] audio.cpp ({family}): model={os.path.basename(model_path)}, backend={backend_arg}, "
            f"süre={eff_duration}s, CFG={comp['cfg_lm']}, Temp={comp['temperature']}, TopK={comp['top_k']}, "
            f"etiketler=[{comp['prompt']}]"
        )

        produced = 0
        for idx in range(batch_count):
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim durduruldu.")
                return
            s_now = seed_val + idx
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or family)[:26]).strip("_") or family
            out_wav = str(out_dir / f"{slug}_{ts}_v{idx + 1}.wav")
            take_lbl = f" ({idx + 1}/{batch_count})" if batch_count > 1 else ""

            cmd = [
                str(bin_path),
                "--task", "gen",
                "--family", family,
                "--model", model_path,
                "--backend", backend_arg,
                "--log",
                "--load-progress", "1",
                "--lyrics", comp["lyrics"],
                "--request-option", f"tags={comp['prompt']}",
                "--duration-seconds", str(eff_duration),
                "--temperature", str(comp["temperature"]),
                "--top-k", str(comp["top_k"]),
                "--guidance-scale", str(comp["cfg_lm"]),
                "--out-format", "pcm24",
                "--seed", str(s_now),
                "--out", out_wav,
            ]
            if backend_arg != "cpu":
                cmd.extend(["--device", "0"])
            if ref_audio and os.path.isfile(ref_audio):
                if is_cover or ref_mode == "cover":
                    cmd.extend(["--source-audio", ref_audio])
                else:
                    cmd.extend(["--style-ref", ref_audio])
            if eff_duration > 240 and not is_cover:
                cmd.extend(["--request-option", "infinite_mode=true"])

            self.stage_changed.emit(3, f"{family.upper()} Sentez{take_lbl}")
            self.generation_progress.emit(12, f"{family.upper()} sentezleniyor{take_lbl} ({backend_arg.upper()})...")
            rc, lines = self._run_subprocess_stream(
                cmd, env, str(bin_path.parent), family, 12, 82, f"{family.upper()}{take_lbl}", detect_vae=True
            )
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim durduruldu.")
                return
            if rc != 0 or not os.path.isfile(out_wav):
                joined_hm = "\n".join(lines).lower()
                if "no finite logits" in joined_hm and "f16" not in os.path.basename(model_path).lower():
                    f16_cand = Path(model_path).parent / f"{family}-f16.gguf"
                    if f16_cand.is_file() and str(f16_cand) != model_path:
                        self.log_received.emit(
                            f"[!] {os.path.basename(model_path)} bu audio.cpp sürümünde NaN/Inf (no finite logits) üretti -> "
                            f"otomatik olarak {f16_cand.name} (FP16) ile yeniden deneniyor..."
                        )
                        model_path = str(f16_cand)
                        cmd = [model_path if (i > 0 and cmd[i - 1] == "--model") else a for i, a in enumerate(cmd)]
                        self.generation_progress.emit(14, f"{family.upper()} FP16 yedeği ile sentezleniyor{take_lbl}...")
                        rc, lines = self._run_subprocess_stream(
                            cmd, env, str(bin_path.parent), family, 14, 82, f"{family.upper()} FP16{take_lbl}", detect_vae=True
                        )
                        if self._cancel_requested:
                            self.generation_finished.emit(False, "Üretim durduruldu.")
                            return
                if rc != 0 or not os.path.isfile(out_wav):
                    joined_hm2 = "\n".join(lines).lower()
                    if "no finite logits" in joined_hm2:
                        self.generation_finished.emit(
                            False,
                            f"{family} hatası: {os.path.basename(model_path)} sayısal taşma (no finite logits) üretti. "
                            f"Bu audio.cpp sürümünde {family}-f16.gguf (FP16) dosyasını kullanın."
                        )
                        return
                    detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                    self.generation_finished.emit(False, f"{family} hatası (kod {rc}): {detail}")
                    return

            elapsed = round(time.monotonic() - t_start, 1)
            produced += 1
            self._emit_track_record(Path(out_wav), params, "heartmula", backend_arg, s_now, steps, elapsed, idx, batch_count, eff_duration)

        elapsed = round(time.monotonic() - t_start, 1)
        self.stage_changed.emit(5, "Tamamlandı")
        self.generation_progress.emit(100, f"✓ {produced} parça üretildi ({elapsed:.1f} sn)")
        self.generation_finished.emit(True, f"✓ {produced} parça üretildi ({backend_arg.upper()} • {elapsed:.1f} sn).")

    # =========================================================================
    # GENEL GİRİŞ NOKTASI
    # =========================================================================

    # =========================================================================
    # 6. Cortiq (.cmf) Tek Dosya Müzik Motoru (cortiq music)
    # =========================================================================
    def _run_cortiq_music_pipeline(self, cortiq_bin: Path, params: dict, t_start: float):
        comp = compile_prompt_for_engine("cortiq", params)
        model_path = params.get("model_path", "")
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        eff_dur = max(10, min(360, int(comp["duration"] or 120)))
        steps = max(4, int(params.get("steps") or 8))

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["RUST_LOG"] = "info"
        backend = str(params.get("backend") or "vulkan").lower()
        dit_gpu = str(params.get("dit_gpu") or "auto")
        if backend == "cpu" or dit_gpu == "cpu":
            env["CMF_GPU"] = "0"
        elif dit_gpu.startswith("gpu_"):
            try:
                all_gpus = HardwareDetector.get_gpu_details()
                idx = int(dit_gpu.split("_", 1)[1])
                if 0 <= idx < len(all_gpus):
                    gname = all_gpus[idx].get("name", "")
                    mt = re.search(r"(780M|680M|890M|RX\s*\d{3,4}\s*X?T?|RTX\s*\d{3,4}|GTX\s*\d{3,4}|Phoenix|Navi\d+)", gname, re.IGNORECASE)
                    if mt:
                        env["CMF_GPU_ADAPTER"] = mt.group(1)
            except Exception:
                pass

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(8, f"Cortiq Music (.cmf) başlatılıyor ({steps} adım • {eff_dur}s)...")

        with tempfile.TemporaryDirectory(prefix="las_cortiq_music_") as tmp:
            out_wav = Path(tmp) / "cortiq_song.wav"
            cmd = [
                str(cortiq_bin), "music",
                "--prompt", comp["prompt"],
                "--seconds", str(eff_dur),
                "--steps", str(steps),
                "--seed", str(seed_val),
                "--out", str(out_wav),
            ]
            if comp["lyrics"] and comp["lyrics"].strip().lower() != "[instrumental]":
                cmd.extend(["--lyrics", comp["lyrics"].strip()])
            cmd.append(model_path)

            self.stage_changed.emit(3, "Cortiq DiT")
            rc, lines = self._run_subprocess_stream(cmd, env, str(tmp), "cortiq-music", 14, 80, "Cortiq Music", detect_vae=True)
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                return
            if rc != 0 or not out_wav.is_file():
                detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                self.generation_finished.emit(False, f"cortiq music hatası (kod {rc}): {detail}")
                return

            eliminate_mid_track_silent_gaps(str(out_wav), max_silence_sec=2.8, silence_db=-54.0, crossfade_sec=0.30)
            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "cortiq")[:26]).strip("_") or "cortiq"
            dst = out_dir / f"{slug}_{ts}.wav"
            shutil.move(str(out_wav), str(dst))
            self._emit_track_record(dst, params, "cortiq", backend, seed_val, steps, elapsed, 0, 1, eff_dur)
            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ 1 parça üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ 1 parça üretildi (CORTIQ CMF • {elapsed:.1f} sn).")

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
            msg = f"{engine_key} yerel müzik motoru kurulu değil ({bin_path}). Ayarlar -> Motor Yönetimi'nden kurun."
            self.log_received.emit(f"[HATA] {msg}")
            self.generation_finished.emit(False, msg)
            return

        if not model_path or not os.path.isfile(model_path):
            msg = "Seçili müzik model dosyası bulunamadı. Sağdaki Model Paneli'nden bir model seçin."
            self.log_received.emit(f"[HATA] {msg}")
            self.generation_finished.emit(False, msg)
            return

        runners = {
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
                self.log_received.emit(f"[HATA] {engine_key} boru hattı hatası: {e}")
                self.generation_finished.emit(False, f"{engine_key} hatası: {e}")
            return

        # Cortiq CMF yedeği
        out_dir = get_music_output_dir()
        ts = int(time.time())
        out_wav = str(out_dir / f"cortiq_{ts}.wav")
        comp = compile_prompt_for_engine("cortiq", params)
        cmd = [str(bin_path), "run", model_path, "--prompt", comp["prompt"], "--output", out_wav]
        env = self._build_env_for_gpu(active_backend, params.get("dit_gpu", "auto"), bin_path.parent)
        rc, lines = self._run_subprocess_stream(cmd, env, str(bin_path.parent), "cortiq", 10, 85, "Cortiq Sentez", detect_vae=True)
        if rc == 0 and os.path.isfile(out_wav):
            elapsed = round(time.monotonic() - t_start, 1)
            self._emit_track_record(Path(out_wav), params, "cortiq", active_backend, -1, 16, elapsed, 0, 1, 60)
            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ Parça üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ Parça üretildi ({elapsed:.1f} sn).")
        else:
            detail = " | ".join(lines[-2:]) if lines else f"çıkış kodu {rc}"
            self.generation_finished.emit(False, f"Cortiq hatası (kod {rc}): {detail}")
