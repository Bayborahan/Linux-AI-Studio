"""Linux AI Studio — Yue2RunnerMixin müzik motoru boru hattı."""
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


class Yue2RunnerMixin:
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
        raw_lm_seed = int(params.get("lm_seed", -1))
        lm_seed_val = raw_lm_seed if raw_lm_seed >= 0 else seed_val
        duration = comp["duration"]
        steps = int(params.get("steps") or 24)
        dit_dev = self._resolve_device_arg(active_backend, params.get("dit_gpu", "auto"))

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(synth_bin.parent, active_backend, env)

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(6, i18n.tr("logs.music.preparing", engine=f"YuE 2 ({os.path.basename(model_path)})", backend=active_backend.upper()))

        with tempfile.TemporaryDirectory(prefix="las_yue2_") as tmp:
            work_dir = Path(tmp)
            ref_score_path = None
            ref_tokens_path = None

            # Referans Ses -> Cover (yue-transcribe -> --score) veya Stil/Devam (yue-tokenize -> --tokens)
            if ref_audio and os.path.isfile(ref_audio):
                eff_ref = prepare_reference_audio(ref_audio, work_dir, trim_silence=True, normalize_lufs=True)
                if eff_ref != ref_audio:
                    self.log_received.emit(i18n.tr("logs.music.yue_ref_norm"))
                if ref_mode == "cover":
                    tr_bin = synth_bin.parent / "yue-transcribe"
                    ss_cands = sorted(src_folder.glob("*SheetSage*.gguf"), key=lambda x: x.stat().st_size)
                    if tr_bin.is_file() and ss_cands:
                        out_abc = work_dir / "ref_score.abc"
                        tr_cmd = [str(tr_bin), "--model", str(ss_cands[0]), "--audio", eff_ref, "--out", str(out_abc)]
                        if dit_dev:
                            tr_cmd.extend(["--device", dit_dev])
                        self.log_received.emit(i18n.tr("logs.music.yue_cover_extract", model=ss_cands[0].name))
                        rc_t, _ = self._run_subprocess_stream(tr_cmd, env, str(work_dir), "yue-transcribe", 6, 6, i18n.tr("logs.music.stage_score_analyze"))
                        if rc_t == 0 and out_abc.is_file():
                            ref_score_path = out_abc
                else:
                    tk_bin = synth_bin.parent / "yue-tokenize"
                    tk_cands = sorted(src_folder.glob("*tokenizer*.gguf"), key=lambda x: x.stat().st_size)
                    if tk_bin.is_file() and tk_cands:
                        out_csv = work_dir / "ref_codes.csv"
                        tk_cmd = [str(tk_bin), "--model", str(tk_cands[0]), "--audio", eff_ref, "--out", str(out_csv)]
                        if dit_dev:
                            tk_cmd.extend(["--device", dit_dev])
                        self.log_received.emit(i18n.tr("logs.music.yue_tokenize", model=tk_cands[0].name))
                        rc_k, _ = self._run_subprocess_stream(tk_cmd, env, str(work_dir), "yue-tokenize", 6, 6, i18n.tr("logs.music.stage_tokenize"))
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
                "cot": "melody" if ref_score_path else "full",
                "output_format": yue_fmt,
                "lm_seed": lm_seed_val,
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
                "--lm-seed", str(lm_seed_val),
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
                i18n.tr(
                    "logs.music.yue_start",
                    backend=active_backend.upper(), dev=dit_dev or "Auto",
                    cfg=comp["cfg_dit"], temp=comp["temperature"], topk=comp["top_k"], topp=comp["top_p"], steps=steps,
                )
            )
            self.stage_changed.emit(2, i18n.tr("logs.music.stage_score"))
            self.generation_progress.emit(12, i18n.tr("logs.music.yue_compose", backend=active_backend.upper()))
            rc, lines = self._run_subprocess_stream(cmd, env, str(work_dir), "yue-synth", 12, 82, "YuE 2", detect_vae=True)
            if self._cancel_requested:
                self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                return
            if rc != 0:
                detail = " | ".join(lines[-3:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
                self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="yue-synth", code=rc, detail=detail))
                return

            produced = sorted(
                [f for f in work_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                key=lambda x: x.stat().st_mtime
            )
            if not produced:
                self.generation_finished.emit(False, i18n.tr("logs.music.no_output_file", tool="yue-synth"))
                return

            elapsed = round(time.monotonic() - t_start, 1)
            ts = int(time.time())
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "yue2")[:26]).strip("_") or "yue2"
            for idx, src_f in enumerate(produced):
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
                dst = out_dir / f"{slug}_{ts}_v{idx + 1}{src_f.suffix.lower()}"
                shutil.move(str(src_f), str(dst))
                self._emit_track_record(dst, params, "yue2", active_backend, seed_val + idx, steps, elapsed, idx, len(produced), duration or 60)

            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=len(produced), elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=len(produced), backend=active_backend.upper(), elapsed=f"{elapsed:.1f}"))
