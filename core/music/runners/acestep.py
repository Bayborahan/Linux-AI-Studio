"""Linux AI Studio — AceStepRunnerMixin müzik motoru boru hattı."""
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
    inspect_audio_quality,
    prepare_reference_audio,
)
from core.music.prompt_adapter import compile_prompt_for_engine


class AceStepRunnerMixin:
    def _run_acestep_request_pipeline(self, synth_bin: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("ace_step", params)
        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        raw_lm_seed = int(params.get("lm_seed", -1))
        lm_seed_val = raw_lm_seed if raw_lm_seed >= 0 else seed_val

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
            self.log_received.emit(i18n.tr("logs.music.acestep_turbo_opt", steps=steps))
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
            "timesignature": comp.get("timesignature", ""),
            "vocal_language": comp.get("vocal_language", ""),
            "use_cot_caption": bool(comp.get("use_cot_caption", False)),
            "seed": seed_val,
            "lm_seed": lm_seed_val,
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
        if comp.get("negative_prompt"):
            req_obj["lm_negative_prompt"] = comp["negative_prompt"]
        rep_s = float(params.get("repaint_start") or 0.0)
        rep_e = float(params.get("repaint_end") or 0.0)
        if has_ref and ref_mode in ("cover", "extend", "repaint"):
            req_obj["audio_cover_strength"] = comp["cover_strength"]
        if has_ref and ref_mode == "repaint" and rep_e > rep_s >= 0.0:
            req_obj["repainting_start"] = round(rep_s, 2)
            req_obj["repainting_end"] = round(rep_e, 2)
        if params.get("lm_path") and os.path.isfile(params["lm_path"]):
            req_obj["lm_model"] = os.path.basename(params["lm_path"])
        if params.get("model_path") and os.path.isfile(params["model_path"]):
            req_obj["synth_model"] = os.path.basename(params["model_path"])
        if lora_path and os.path.isfile(lora_path):
            req_obj["adapter"] = os.path.basename(lora_path)
            req_obj["adapter_scale"] = round(lora_weight, 2)

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(synth_bin.parent, active_backend, env)

        lm_bin = synth_bin.parent / "ace-lm"
        use_lm = bool(params.get("lm_path") and os.path.isfile(params["lm_path"]) and lm_bin.is_file() and os.access(lm_bin, os.X_OK))

        dit_gpu = params.get("dit_gpu", "auto")
        lm_gpu = params.get("lm_gpu", "none")
        dit_dev = self._resolve_device_arg(active_backend, dit_gpu)
        lm_dev = self._resolve_device_arg(active_backend, lm_gpu, fallback_gpu_key=dit_gpu)

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(6, i18n.tr("logs.music.preparing", engine="ACE-Step", backend=active_backend.upper()))

        with tempfile.TemporaryDirectory(prefix="las_acestep_") as tmp:
            tmp_path = Path(tmp)
            stage_dir = tmp_path / "models"
            linked = self._stage_selected_model_dir(stage_dir, params)
            self.log_received.emit(
                f"[+] ACE-Step ({active_backend.upper()} • DiT={dit_dev or 'Auto'} • LM={lm_dev or 'Auto'} • "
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

                lm_stage = i18n.tr("logs.music.stage_lm")
                self.stage_changed.emit(2, lm_stage)
                self.generation_progress.emit(12, i18n.tr("logs.music.acestep_lm_plan"))
                rc_lm, lm_lines = self._run_subprocess_stream(lm_cmd, env, str(work_dir), "ace-lm", 12, 34, lm_stage)
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                    return
                if rc_lm != 0:
                    err_hint = " | ".join(lm_lines[-3:]) if lm_lines else i18n.tr("logs.music.exit_code", code=rc_lm)
                    self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="ace-lm", code=rc_lm, detail=err_hint))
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
                            if comp.get("timesignature"):
                                em["timesignature"] = comp["timesignature"]
                            if has_ref and ref_mode == "repaint" and rep_e > rep_s >= 0.0:
                                em["repainting_start"] = round(rep_s, 2)
                                em["repainting_end"] = round(rep_e, 2)
                            if comp.get("is_instrumental"):
                                em["lyrics"] = comp["lyrics"] or "[Instrumental]"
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
                        i18n.tr(
                            "logs.music.acestep_req_ready",
                            dur=eff_d, codes=c_cnt, cot=cot_lbl,
                            cfg=guidance_scale, shift=shift_val, steps=steps, topk=comp["top_k"],
                        )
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
                eff_ref = ref_audio
                if ref_mode in ("cover", "style"):
                    eff_ref = prepare_reference_audio(ref_audio, work_dir, trim_silence=True, normalize_lufs=True)
                    if eff_ref != ref_audio:
                        self.log_received.emit(i18n.tr("logs.music.ref_normalized"))
                synth_cmd.extend(["--src-audio" if ref_mode in ("cover", "extend", "repaint") else "--ref-audio", eff_ref])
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

            dit_stage = i18n.tr("logs.music.stage_dit")
            self.stage_changed.emit(3, dit_stage)
            self.generation_progress.emit(48 if use_lm else 18, i18n.tr("logs.music.acestep_synth_run"))
            rc_s, s_lines = self._run_subprocess_stream(
                synth_cmd, env, str(work_dir), "ace-synth",
                48 if use_lm else 18, 42 if use_lm else 72, dit_stage, detect_vae=True
            )
            if self._cancel_requested:
                self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                return
            if rc_s != 0:
                err_hint = " | ".join(s_lines[-3:]) if s_lines else i18n.tr("logs.music.exit_code", code=rc_s)
                self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="ace-synth", code=rc_s, detail=err_hint))
                return

            produced_files = sorted(
                [f for f in work_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                key=lambda x: x.stat().st_mtime
            )
            if not produced_files:
                self.generation_finished.emit(False, i18n.tr("logs.music.no_output_file", tool="ace-synth"))
                return

            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "acestep")[:26]).strip("_") or "acestep"
            for idx, src_f in enumerate(produced_files):
                if eliminate_mid_track_silent_gaps(str(src_f), max_silence_sec=2.8, silence_db=-54.0, crossfade_sec=0.30):
                    self.log_received.emit(i18n.tr("logs.music.dsp_silence_trimmed"))
                qa = inspect_audio_quality(str(src_f))
                if not qa["ok"]:
                    self.log_received.emit(
                        i18n.tr(
                            "logs.music.qa_warn",
                            name=src_f.name, issue=qa["issue"],
                            rms=f"{qa['rms']:.4f}", peak=f"{qa['peak']:.3f}", clip=f"{qa['clip_ratio']*100:.1f}",
                        )
                    )
                else:
                    self.log_received.emit(
                        i18n.tr(
                            "logs.music.qa_ok",
                            name=src_f.name, rms=f"{qa['rms']:.3f}", peak=f"{qa['peak']:.3f}", dur=qa["duration_sec"],
                        )
                    )
                dst_path = out_dir / f"{slug}_{ts}_v{idx + 1}{src_f.suffix.lower()}"
                shutil.move(str(src_f), str(dst_path))
                self._emit_track_record(dst_path, params, "ace_step", active_backend, seed_val + idx, steps, elapsed, idx, len(produced_files), duration or 30)

            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=len(produced_files), elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=len(produced_files), backend=active_backend.upper(), elapsed=f"{elapsed:.1f}"))
