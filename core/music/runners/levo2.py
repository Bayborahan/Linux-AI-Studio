"""Linux AI Studio — LeVo2RunnerMixin müzik motoru boru hattı."""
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


class LeVo2RunnerMixin:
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
            self.generation_finished.emit(False, i18n.tr("logs.music.levo_render_missing", path=render_bin))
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
            self.generation_finished.emit(False, i18n.tr("logs.music.levo_missing_parts", flow=flow_path or "NONE", vae=vae_path or "NONE"))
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
        env["LD_LIBRARY_PATH"] = build_ld_library_path(cli_bin.parent, active_backend, env)

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(5, i18n.tr("logs.music.preparing", engine="LeVo 2", backend=active_backend.upper()))
        self.log_received.emit(
            f"[+] LeVo 2: LM={os.path.basename(model_path)}, Flow={os.path.basename(flow_path)}, "
            f"VAE={os.path.basename(vae_path)} (Dur={eff_duration}s, Steps={steps}, CFG={cfg_val}) • prompt=[{comp['prompt']}]"
        )

        produced = 0
        with tempfile.TemporaryDirectory(prefix="las_levo2_") as tmp:
            work_dir = Path(tmp)
            lyrics_file = work_dir / "lyrics.txt"
            lyrics_file.write_text(comp["lyrics"], encoding="utf-8")

            for idx in range(batch_count):
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped"))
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
                self.generation_progress.emit(10, i18n.tr("logs.music.levo_stage1", take=take_lbl))
                rc1, l1 = self._run_subprocess_stream(cli_cmd, env, str(work_dir), "levo-cli", 10, 42, f"LeVo LM{take_lbl}")
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped"))
                    return
                if rc1 != 0 or not tok_file.is_file():
                    detail = " | ".join(l1[-3:]) if l1 else i18n.tr("logs.music.exit_code", code=rc1)
                    self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="levo-cli", code=rc1, detail=detail))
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
                self.generation_progress.emit(54, i18n.tr("logs.music.levo_stage2", take=take_lbl))
                rc2, l2 = self._run_subprocess_stream(ren_cmd, env, str(work_dir), "levo-render", 54, 42, f"LeVo Render{take_lbl}", detect_vae=True)
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped"))
                    return

                err_blob = " ".join(l2).lower()
                if (rc2 != 0 or not out_wav.is_file()) and active_backend != "cpu" and any(
                    k in err_blob for k in ("outofdevicememory", "cannot allocate vae", "exceeds device buffer", "failed to allocate")
                ):
                    self.log_received.emit(i18n.tr("logs.music.levo_cpu_fallback"))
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
                    self.stage_changed.emit(4, f"LeVo VAE (CPU){take_lbl}")
                    rc2, l2 = self._run_subprocess_stream(ren_cmd_cpu, cpu_env, str(work_dir), "levo-render-cpu", 72, 24, f"LeVo Render CPU{take_lbl}", detect_vae=True)
                    if self._cancel_requested:
                        self.generation_finished.emit(False, i18n.tr("logs.music.stopped"))
                        return

                if rc2 != 0 or not out_wav.is_file():
                    detail = " | ".join(l2[-3:]) if l2 else i18n.tr("logs.music.exit_code", code=rc2)
                    self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="levo-render", code=rc2, detail=detail))
                    return

                elapsed = round(time.monotonic() - t_start, 1)
                ts = int(time.time())
                slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "levo2")[:26]).strip("_") or "levo2"
                dst = out_dir / f"{slug}_{ts}_v{idx + 1}.wav"
                shutil.move(str(out_wav), str(dst))
                produced += 1
                self._emit_track_record(dst, params, "levo2", active_backend, s_now, steps, elapsed, idx, batch_count, eff_duration)

        elapsed = round(time.monotonic() - t_start, 1)
        self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
        self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=produced, elapsed=f"{elapsed:.1f}"))
        self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=produced, backend=active_backend.upper(), elapsed=f"{elapsed:.1f}"))
