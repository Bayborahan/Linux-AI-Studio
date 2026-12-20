"""Linux AI Studio — MiniMaxRunnerMixin müzik motoru boru hattı."""
import os
import re
import json
import time
import random
import shutil
import tempfile
import subprocess
from pathlib import Path
from core.hardware_detector import HardwareDetector, build_ld_library_path
from core.i18n import i18n
from core.music.audio_utils import (
    get_music_output_dir,
    eliminate_mid_track_silent_gaps,
)
from core.music.prompt_adapter import compile_prompt_for_engine


class MiniMaxRunnerMixin:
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
        raw_lm_seed = int(params.get("lm_seed", -1))
        lm_seed_base = raw_lm_seed if raw_lm_seed >= 0 else seed_val
        duration = int(comp.get("duration") or 0)
        if duration <= 0:
            spoken_lns = [ln for ln in (comp.get("lyrics") or "").splitlines() if ln.strip() and not ln.strip().startswith("[")]
            duration = max(120, min(240, len(spoken_lns) * 7 + 30)) if spoken_lns else 180
        steps = int(params.get("steps") or 30)
        dit_dev = self._resolve_device_arg(active_backend, params.get("dit_gpu", "auto"))

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(synth_bin.parent, active_backend, env)

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(6, i18n.tr("logs.music.preparing", engine="MiniMax Music 3", backend=active_backend.upper()))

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
            self.log_received.emit(i18n.tr("logs.music.mm_bundle", files=", ".join(linked)))

            work_dir = tmp_path / "work"
            work_dir.mkdir(parents=True, exist_ok=True)
            mm_fmt, mm_ext = self._pick_best_output_format(synth_bin)
            produced = 0

            for idx in range(batch_count):
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                    return
                s_now = seed_val + idx
                lm_s_now = lm_seed_base if raw_lm_seed >= 0 else s_now
                out_f = work_dir / f"mm_{idx}{mm_ext}"
                # mm-synth kesin JSON anahtarları: caption, lyrics, output_format, lm_cfg, dit_cfg, lm_seed, seed, steps, duration
                req_obj = {
                    "caption": comp["prompt"],
                    "lyrics": comp["lyrics"],
                    "output_format": mm_fmt,
                    "steps": steps,
                    "seed": s_now,
                    "lm_seed": lm_s_now,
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
                    "--lm-seed", str(lm_s_now),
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
                    i18n.tr(
                        "logs.music.mm_req",
                        fmt=mm_fmt, lm_cfg=comp["cfg_lm"], dit_cfg=comp["cfg_dit"],
                        temp=comp["temperature"], topk=comp["top_k"], dur=duration or "Auto",
                    )
                )
                self.stage_changed.emit(2, "MiniMax LM")
                self.generation_progress.emit(12, i18n.tr("logs.music.mm_lm_run", backend=active_backend.upper()))
                rc, lines = self._run_subprocess_stream(cmd, env, str(work_dir), "mm-synth", 12, 82, "MiniMax", detect_vae=True)
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                    return
                if rc != 0:
                    detail = " | ".join(lines[-3:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
                    self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="mm-synth", code=rc, detail=detail))
                    return

                found_audio = [out_f] if out_f.is_file() else sorted(
                    [f for f in work_dir.glob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                    key=lambda x: x.stat().st_mtime, reverse=True
                )[:1]
                if found_audio:
                    rms_val = self._measure_audio_rms(found_audio[0])
                    if rms_val is not None and (rms_val < 0.0002 or rms_val > 0.85):
                        kind_s = i18n.tr("logs.music.mm_silent") if rms_val < 0.0002 else i18n.tr("logs.music.mm_clipped", rms=f"{rms_val:.2f}")
                        cur_m = os.path.basename(params.get("model_path", ""))
                        cur_lm = os.path.basename(params.get("lm_path", ""))
                        alt_hint = ""
                        if src_folder and os.path.isdir(src_folder):
                            alts = [p.name for p in sorted(Path(src_folder).glob("*transformer*.gguf")) if p.name != cur_m]
                            if alts:
                                alt_hint = i18n.tr("logs.music.mm_alt_hint", alt=alts[0])
                        models_lbl = cur_m + (f" + {cur_lm}" if cur_lm else "")
                        warn_msg = i18n.tr("logs.music.mm_nan_warn", kind=kind_s, models=models_lbl, hint=alt_hint)
                        self.log_received.emit(f"[!] {warn_msg}")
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
                self.generation_finished.emit(False, i18n.tr("logs.music.no_output_file", tool="mm-synth"))
                return
            elapsed = round(time.monotonic() - t_start, 1)
            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=produced, elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=produced, backend=active_backend.upper(), elapsed=f"{elapsed:.1f}"))
