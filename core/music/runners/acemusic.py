"""Linux AI Studio — AceMusicRunnerMixin (ACE Music V1 Flash / ServeurpersoCom/acemusic.cpp) boru hattı."""
import os
import re
import json
import time
import random
import shutil
import tempfile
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


class AceMusicRunnerMixin:
    """
    ServeurpersoCom/acemusic.cpp (`am-synth`) yerel C++/GGML boru hattı:
      - Looped Qwen3.5-2B Planner LM (`--lm ACE-Music-V1-Flash-lm-*.gguf`)
      - 2B Flow-Matching DiT (`--dit ACE-Music-V1-Flash-dit-*.gguf`)
      - 48 kHz Stereo Audio Decoder (`--decoder ACE-Music-V1-Flash-decoder-F32.gguf`)
      - Opsiyonel SheetSage2 / Cover transkripsiyon (`--score` / `--transcriber`)
    """

    @staticmethod
    def _find_acemusic_companion(folder: Path, patterns: tuple, exclude_path: str = "") -> str:
        if not folder or not folder.is_dir():
            return ""
        cands = []
        for p in sorted(folder.rglob("*.gguf")):
            if not p.is_file():
                continue
            if exclude_path and os.path.abspath(str(p)) == os.path.abspath(exclude_path):
                continue
            low = p.name.lower()
            if any(k in low for k in patterns):
                cands.append(p)
        if not cands:
            return ""
        # Öncelik: Q8_0 / F32 / BF16 -> boyut
        def _rank(fp: Path):
            ln = fp.name.lower()
            if "f32" in ln or "q8_0" in ln:
                return (0, ln)
            if "q6_k" in ln or "bf16" in ln:
                return (1, ln)
            return (2, ln)
        cands.sort(key=_rank)
        return str(cands[0])

    def _run_acemusic_pipeline(self, synth_bin: Path, active_backend: str, params: dict, t_start: float):
        comp = compile_prompt_for_engine("ace_music", params)
        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        raw_lm_seed = int(params.get("lm_seed", -1))
        lm_seed_base = raw_lm_seed if raw_lm_seed >= 0 else seed_val

        duration = int(comp.get("duration") or 0)
        steps = int(params.get("steps") or 30)
        vram_prof = str(params.get("vram_profile") or "auto")
        ref_audio = (params.get("ref_audio") or "").strip()
        ref_mode = str(params.get("ref_mode") or "cover")

        dit_path = (params.get("model_path") or "").strip()
        src_folder = Path(params.get("folder_path") or (Path(dit_path).parent if dit_path else ""))

        lm_path = (params.get("lm_path") or "").strip()
        if not (lm_path and os.path.isfile(lm_path)):
            lm_path = self._find_acemusic_companion(src_folder, ("-lm-", "_lm_", "-lm.", "_lm."), exclude_path=dit_path)

        decoder_path = (params.get("codec_path") or "").strip()
        if not (decoder_path and os.path.isfile(decoder_path)):
            decoder_path = self._find_acemusic_companion(src_folder, ("decoder", "vae", "codec"), exclude_path=dit_path)

        missing_parts = []
        if not (dit_path and os.path.isfile(dit_path)):
            missing_parts.append("DiT (ACE-Music-V1-Flash-dit-*.gguf)")
        if not (lm_path and os.path.isfile(lm_path)):
            missing_parts.append("Planner LM (ACE-Music-V1-Flash-lm-*.gguf)")
        if not (decoder_path and os.path.isfile(decoder_path)):
            missing_parts.append("Audio Decoder (ACE-Music-V1-Flash-decoder-F32.gguf)")
        if missing_parts:
            msg = i18n.pick(
                f"ACE Music V1 Flash için zorunlu model dosyası eksik: {', '.join(missing_parts)}. Modeller sekmesinden eksik bileşeni indirebilirsiniz.",
                f"Missing required ACE Music V1 Flash model file(s): {', '.join(missing_parts)}. Download missing components from the Models tab.",
            )
            self.log_received.emit(f"[!] {msg}")
            self.generation_finished.emit(False, msg)
            return

        transcriber_path = self._find_acemusic_companion(src_folder, ("sheetsage",), exclude_path=dit_path)
        dit_gpu = params.get("dit_gpu", "auto")
        dit_dev = self._resolve_device_arg(active_backend, dit_gpu)

        out_dir = get_music_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(synth_bin.parent, active_backend, env)

        self.stage_changed.emit(1, i18n.tr("logs.music.stage_prep"))
        self.generation_progress.emit(6, i18n.tr("logs.music.preparing", engine="ACE Music V1 Flash", backend=active_backend.upper()))
        self.log_received.emit(
            f"[+] ACE Music V1 Flash ({active_backend.upper()} • Dev={dit_dev or 'Auto'} • "
            f"DiT={os.path.basename(dit_path)} • LM={os.path.basename(lm_path)} • Dec={os.path.basename(decoder_path)})"
        )

        synth_help = self._get_help_text(synth_bin)
        am_fmt, am_ext = self._pick_best_output_format(synth_bin)

        dit_vram_gb = 0.0
        if dit_gpu.startswith("gpu_"):
            try:
                g_list = HardwareDetector.get_gpu_details()
                g_i = int(dit_gpu.split("_", 1)[1])
                if 0 <= g_i < len(g_list):
                    dit_vram_gb = float(g_list[g_i].get("effective_vram_gb") or 0.0)
            except Exception:
                pass
        low_vram_needed = (vram_prof == "low") or (0.0 < dit_vram_gb <= 8.5)

        with tempfile.TemporaryDirectory(prefix="las_acemusic_") as tmp:
            work_dir = Path(tmp)
            ref_score_path = None
            eff_ref = ""

            if ref_audio and os.path.isfile(ref_audio):
                eff_ref = prepare_reference_audio(ref_audio, work_dir, trim_silence=True, normalize_lufs=True)
                if eff_ref != ref_audio:
                    self.log_received.emit(i18n.tr("logs.music.ref_normalized"))
                if ref_mode == "cover" and transcriber_path:
                    tr_bin = synth_bin.parent / "am-transcribe"
                    if tr_bin.is_file() and os.access(tr_bin, os.X_OK):
                        out_abc = work_dir / "ref_score.abc"
                        tr_cmd = [str(tr_bin), "--model", transcriber_path, "--audio", eff_ref, "--out", str(out_abc)]
                        if dit_dev:
                            tr_cmd.extend(["--device", dit_dev])
                        rc_t, _ = self._run_subprocess_stream(
                            tr_cmd, env, str(work_dir), "am-transcribe", 6, 6, i18n.tr("logs.music.stage_score_analyze")
                        )
                        if rc_t == 0 and out_abc.is_file():
                            ref_score_path = out_abc

            produced = 0
            for idx in range(batch_count):
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                    return

                s_now = seed_val + idx
                lm_s_now = lm_seed_base if raw_lm_seed >= 0 else s_now
                out_audio = work_dir / f"acemusic_{idx}{am_ext}"

                req_obj = {
                    "caption": comp["prompt"],
                    "lyrics": comp["lyrics"],
                    "output_format": am_fmt,
                    "steps": steps,
                    "cfg": comp["cfg_dit"],
                    "guidance": comp["cfg_lm"],
                    "guidance_scale": comp["cfg_dit"],
                    "seed": s_now,
                    "lm_seed": lm_s_now,
                    "temperature": comp["temperature"],
                    "lm_temperature": comp["temperature"],
                    "top_k": comp["top_k"],
                    "top_p": comp["top_p"],
                }
                if duration > 0:
                    req_obj["duration"] = float(duration)
                if comp.get("bpm", 0) > 0:
                    req_obj["bpm"] = int(comp["bpm"])
                if comp.get("musical_key") and comp["musical_key"] != "Auto":
                    req_obj["keyscale"] = comp["musical_key"]
                if comp.get("timesignature"):
                    req_obj["timesignature"] = comp["timesignature"]
                if comp.get("vocal_language"):
                    req_obj["vocal_language"] = comp["vocal_language"]
                if comp.get("negative_prompt"):
                    req_obj["negative_prompt"] = comp["negative_prompt"]

                req_json = work_dir / f"request_{idx}.json"
                req_json.write_text(json.dumps(req_obj, indent=2, ensure_ascii=False), encoding="utf-8")

                cmd = [str(synth_bin)]
                if "--lm" in synth_help or "--dit" in synth_help or not synth_help:
                    cmd.extend(["--lm", lm_path, "--dit", dit_path, "--decoder", decoder_path])
                elif "--models" in synth_help:
                    stage_dir = work_dir / f"models_{idx}"
                    self._stage_selected_model_dir(stage_dir, params)
                    cmd.extend(["--models", str(stage_dir)])
                else:
                    cmd.extend(["--lm", lm_path, "--dit", dit_path, "--decoder", decoder_path])

                cmd.extend(["--request", str(req_json), "--out", str(out_audio)])

                if dit_dev and ("--device" in synth_help or not synth_help):
                    cmd.extend(["--device", dit_dev])
                if "--steps" in synth_help:
                    cmd.extend(["--steps", str(steps)])
                if "--seed" in synth_help:
                    cmd.extend(["--seed", str(s_now)])
                if "--lm-seed" in synth_help:
                    cmd.extend(["--lm-seed", str(lm_s_now)])
                if duration > 0 and "--duration" in synth_help:
                    cmd.extend(["--duration", str(duration)])
                if low_vram_needed:
                    if "--low-vram" in synth_help:
                        cmd.append("--low-vram")
                    if "--vae-chunk" in synth_help:
                        cmd.extend(["--vae-chunk", "512"])
                if ref_score_path and "--score" in synth_help:
                    cmd.extend(["--score", str(ref_score_path)])
                if transcriber_path and "--transcriber" in synth_help:
                    cmd.extend(["--transcriber", transcriber_path])
                if eff_ref:
                    if "--src-audio" in synth_help and ref_mode == "cover":
                        cmd.extend(["--src-audio", eff_ref])
                    elif "--ref-audio" in synth_help:
                        cmd.extend(["--ref-audio", eff_ref])
                    elif "--audio" in synth_help and not ref_score_path:
                        cmd.extend(["--audio", eff_ref])

                self.stage_changed.emit(2, i18n.tr("logs.music.stage_lm"))
                self.generation_progress.emit(14, i18n.pick(
                    f"ACE Music V1 Flash ({active_backend.upper()}) beste & sentez çalışıyor...",
                    f"ACE Music V1 Flash ({active_backend.upper()}) planning & synthesizing...",
                ))
                rc, lines = self._run_subprocess_stream(
                    cmd, env, str(work_dir), "am-synth", 14, 80, "ACE Music Flash", detect_vae=True
                )
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.music.stopped_by_user"))
                    return
                if rc != 0:
                    detail = " | ".join(lines[-3:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
                    self.generation_finished.emit(False, i18n.tr("logs.music.err_with_code", tool="am-synth", code=rc, detail=detail))
                    return

                found_audio = [out_audio] if out_audio.is_file() else sorted(
                    [f for f in work_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")],
                    key=lambda x: x.stat().st_mtime,
                    reverse=True,
                )[:1]
                if found_audio:
                    src_f = found_audio[0]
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
                    ts = int(time.time())
                    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (params.get("prompt") or "acemusic")[:26]).strip("_") or "acemusic"
                    dst = out_dir / f"{slug}_{ts}_v{idx + 1}{src_f.suffix.lower()}"
                    shutil.move(str(src_f), str(dst))
                    elapsed = round(time.monotonic() - t_start, 1)
                    produced += 1
                    self._emit_track_record(dst, params, "ace_music", active_backend, s_now, steps, elapsed, idx, batch_count, duration or 180)

            if produced == 0:
                self.generation_finished.emit(False, i18n.tr("logs.music.no_output_file", tool="am-synth"))
                return
            elapsed = round(time.monotonic() - t_start, 1)
            self.stage_changed.emit(5, i18n.tr("logs.music.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.music.done_progress_n", count=produced, elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.music.done_finished_n", count=produced, backend=active_backend.upper(), elapsed=f"{elapsed:.1f}"))
