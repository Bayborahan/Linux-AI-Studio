"""Linux AI Studio — CortiqRunnerMixin müzik motoru boru hattı."""
import os
import re
import json
import time
import random
import shutil
import tempfile
import subprocess
from pathlib import Path
from core.hardware_detector import HardwareDetector
from core.i18n import i18n
from core.music.audio_utils import (
    get_music_output_dir,
    eliminate_mid_track_silent_gaps,
)
from core.music.prompt_adapter import compile_prompt_for_engine


class CortiqRunnerMixin:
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

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(8, i18n.tr("logs.music.cortiq_start", steps=steps, dur=eff_dur))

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
                self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                return
            if rc != 0 or not out_wav.is_file():
                detail = " | ".join(lines[-3:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
                self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="cortiq music", code=rc, detail=detail))
                return

            eliminate_mid_track_silent_gaps(str(out_wav), max_silence_sec=2.8, silence_db=-54.0, crossfade_sec=0.30)
            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "cortiq")[:26]).strip("_") or "cortiq"
            dst = out_dir / f"{slug}_{ts}.wav"
            shutil.move(str(out_wav), str(dst))
            self._emit_track_record(dst, params, "cortiq", backend, seed_val, steps, elapsed, 0, 1, eff_dur)
            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=1, elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=1, backend="CORTIQ CMF", elapsed=f"{elapsed:.1f}"))
