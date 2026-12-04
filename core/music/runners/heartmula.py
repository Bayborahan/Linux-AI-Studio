"""Linux AI Studio — HeartMuLaRunnerMixin müzik motoru boru hattı."""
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
from core.engine_installer import ensure_heartmula_model_specs
from core.music.audio_utils import (
    get_music_output_dir,
    eliminate_mid_track_silent_gaps,
    inspect_audio_quality,
)
from core.music.prompt_adapter import compile_prompt_for_engine


class HeartMuLaRunnerMixin:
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
        spec_dir = ensure_heartmula_model_specs(bin_path, family=family, log_cb=self.log_received.emit)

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
                "--top-p", str(comp["top_p"]),
                "--repetition-penalty", str(comp.get("repetition_penalty", 1.05)),
                "--guidance-scale", str(comp["cfg_lm"]),
                "--num-inference-steps", str(max(1, steps)),
                "--out-format", "pcm24",
                "--seed", str(s_now),
                "--out", out_wav,
            ]
            if str(params.get("vram_profile") or "auto") == "low":
                cmd.extend(["--session-option", "mem_saver=true"])
            if spec_dir is not None:
                cmd.extend(["--model-spec-override", str(spec_dir)])
            if backend_arg != "cpu":
                cmd.extend(["--device", "0"])
            rep_s = float(params.get("repaint_start") or 0.0)
            rep_e = float(params.get("repaint_end") or 0.0)
            if ref_audio and os.path.isfile(ref_audio):
                if ref_mode == "repaint":
                    cmd.extend(["--source-audio", ref_audio])
                    if rep_e > rep_s >= 0.0:
                        cmd.extend([
                            "--repaint-start", f"{rep_s:.2f}",
                            "--repaint-end", f"{rep_e:.2f}",
                            "--repaint-strength", f"{comp['cover_strength']:.2f}",
                        ])
                elif is_cover or ref_mode == "cover":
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
                    if "model spec not found" in joined_hm2 or "model contract spec not found" in joined_hm2:
                        self.generation_finished.emit(
                            False,
                            f"{family} hatası: audio.cpp için 'model_specs/{family}.json' sözleşme dosyası bulunamadı. "
                            "Ayarlar -> Motor Yönetimi'nden HeartMuLa motorunu güncelleyin veya internet bağlantısıyla tekrar deneyin."
                        )
                        return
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

            qa = inspect_audio_quality(out_wav)
            if not qa["ok"]:
                self.log_received.emit(f"[!] {family.upper()} Ses QA Uyarısı: {qa['issue']} (RMS={qa['rms']:.4f}, Peak={qa['peak']:.3f})")
            else:
                self.log_received.emit(f"[✓] {family.upper()} Ses QA: RMS={qa['rms']:.3f} • Peak={qa['peak']:.3f} • Süre={qa['duration_sec']}s")
            elapsed = round(time.monotonic() - t_start, 1)
            produced += 1
            self._emit_track_record(Path(out_wav), params, "heartmula", backend_arg, s_now, steps, elapsed, idx, batch_count, eff_duration)

        elapsed = round(time.monotonic() - t_start, 1)
        self.stage_changed.emit(5, "Tamamlandı")
        self.generation_progress.emit(100, f"✓ {produced} parça üretildi ({elapsed:.1f} sn)")
        self.generation_finished.emit(True, f"✓ {produced} parça üretildi ({backend_arg.upper()} • {elapsed:.1f} sn).")
