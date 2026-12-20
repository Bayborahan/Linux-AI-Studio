import os
import re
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
from core.video.library import (
    get_video_output_dir,
    VIDEO_STYLE_PROMPT_MAP,
    extract_video_metadata_and_thumb,
    export_video_format,
)


class VideoEngineManager(QObject):
    """
    Çoklu yerel video motoru yöneticisi:
      - sd.cpp Video (Wan 2.1 / Wan 2.2 MoE / LTX-2 / HunyuanVideo 1.5 / MiniMax-H3)
      - ltx.cpp Native (LTX-2.3 GGML + otomatik ffmpeg MP4 paketleme)
      - Cortiq CMF (animate)
    """
    generation_progress = pyqtSignal(int, str)
    stage_changed = pyqtSignal(int, str)
    log_received = pyqtSignal(str)
    video_generated = pyqtSignal(dict)
    generation_finished = pyqtSignal(bool, str)

    _help_cache = {}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self._cancel_requested = False

    @classmethod
    def resolve_binary(cls, engine_key: str, preferred_backend: str = "vulkan") -> tuple:
        root = get_engines_root()
        pref = (preferred_backend or "vulkan").lower().split()[0]
        if pref not in ("vulkan", "cuda", "cpu"):
            pref = "vulkan"
        order = [pref] + [b for b in ("vulkan", "cuda", "cpu") if b != pref]

        if engine_key == "cortiq":
            return root / "Cortiq" / "cortiq", "cortiq"

        if engine_key == "video_ltx":
            for b in order:
                for bn in ("ltx-generate", "ltx-cli", "ltx"):
                    p = root / "Video" / "ltx_cpp" / b / bn
                    if p.is_file() and os.access(p, os.X_OK):
                        return p, b
            return root / "Video" / "ltx_cpp" / pref / "ltx-generate", pref

        for base in (root / "Video" / "sd_video", root / "Photo"):
            for b in order:
                for bn in ("sd-cli", "sd"):
                    p = base / b / bn
                    if p.is_file() and os.access(p, os.X_OK):
                        return p, b
        return root / "Video" / "sd_video" / pref / "sd-cli", pref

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

    @staticmethod
    def _resolve_sd_device(backend: str, gpu_key: str, fallback_key: str = "auto") -> str:
        eff = fallback_key if (not gpu_key or gpu_key == "none") else gpu_key
        if backend == "cpu" or eff == "cpu":
            return "cpu"
        all_gpus = HardwareDetector.get_gpu_details()
        if eff == "multi_gpu" and len(all_gpus) >= 2:
            ids = []
            for g in all_gpus:
                if backend == "cuda":
                    ids.append(f"cuda{HardwareDetector._vendor_local_index(g, all_gpus, 'nvidia')}")
                else:
                    ids.append(f"vulkan{g.get('vk_index', g['index'])}")
            return "&".join(ids)
        if eff.startswith("gpu_"):
            try:
                idx = int(eff.split("_", 1)[1])
                if 0 <= idx < len(all_gpus):
                    g = all_gpus[idx]
                    if backend == "cuda":
                        return f"cuda{HardwareDetector._vendor_local_index(g, all_gpus, 'nvidia')}"
                    return f"vulkan{g.get('vk_index', idx)}"
            except Exception:
                pass
        return ""

    @staticmethod
    def _compose_prompt(raw_prompt: str, styles: list, lora_path: str, lora_weight: float) -> str:
        parts = []
        if (raw_prompt or "").strip():
            parts.append(raw_prompt.strip())
        for st in (styles or []):
            if st in VIDEO_STYLE_PROMPT_MAP:
                parts.append(VIDEO_STYLE_PROMPT_MAP[st])
        txt = ", ".join(parts) or "cinematic atmospheric motion scene, smooth natural lighting"
        if lora_path and os.path.isfile(lora_path):
            txt = f"{txt} <lora:{Path(lora_path).stem}:{lora_weight:.2f}>"
        return txt

    @staticmethod
    def _build_output_path(out_dir: Path, prompt: str, fmt: str, name_mode: str) -> Path:
        ext = fmt.lower().strip().lstrip(".")
        if ext not in ("mp4", "webm", "webp", "gif"):
            ext = "mp4"
        ts = time.strftime("%Y%m%d_%H%M%S")
        if name_mode == "date" or not (prompt or "").strip():
            stem = f"vid_{ts}"
        else:
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", prompt.strip()[:30]).strip("_") or "video"
            stem = f"{slug}_{ts}"
        return out_dir / f"{stem}.{ext}"

    def _run_process(self, cmd: list, env: dict, cwd: str, tag: str) -> tuple:
        last_lines = []
        cur_pct = 8
        self.log_received.emit(f"$ {' '.join(cmd)}")
        self.process = subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, cwd=cwd, start_new_session=True
        )
        for raw in self.process.stdout:
            s = raw.strip()
            if not s:
                continue
            self.log_received.emit(f"[{tag}] {s}")
            last_lines.append(s)
            if len(last_lines) > 14:
                last_lines.pop(0)
            low = s.lower()

            if any(k in low for k in ("loading", "t5", "umt5", "clip", "conditioner", "encode_prompt")):
                if cur_pct < 24:
                    cur_pct = max(cur_pct, 16)
                    self.stage_changed.emit(2, i18n.tr("logs.video.stage_encode"))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.video.prog_encode"))
            elif any(k in low for k in ("decode_first_stage", "vae decode", "decoding", "writing video", "muxing")):
                cur_pct = max(cur_pct, 88)
                self.stage_changed.emit(4, i18n.tr("logs.video.stage_vae"))
                self.generation_progress.emit(cur_pct, i18n.tr("logs.video.prog_vae"))

            m_load = re.search(r"(\d+)\s*/\s*(\d+)\s*-\s*[0-9.]+\s*(?:MB/s|GB/s|KB/s)", s, re.IGNORECASE)
            m_step = re.search(r"(\d+)\s*/\s*(\d+)\s*-\s*[0-9.]+\s*(?:s/it|it/s)", s, re.IGNORECASE) or re.search(r"step\s+(\d+)\s*/\s*(\d+)", s, re.IGNORECASE)
            m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", s)

            if m_load:
                try:
                    cl, tl = int(m_load.group(1)), max(1, int(m_load.group(2)))
                    if cur_pct < 24:
                        cur_pct = max(cur_pct, min(23, int(10 + (cl / float(tl)) * 13)))
                        self.stage_changed.emit(2, i18n.tr("logs.video.stage_load"))
                        self.generation_progress.emit(cur_pct, i18n.tr("logs.video.prog_weights", cur=cl, tot=tl))
                except Exception:
                    pass
            elif m_step:
                try:
                    cs, ts = int(m_step.group(1)), max(1, int(m_step.group(2)))
                    if cs == 1 or cur_pct < 25:
                        self.stage_changed.emit(3, i18n.tr("logs.video.stage_dit"))
                    cur_pct = max(cur_pct, min(86, int(25 + (cs / float(ts)) * 61)))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.video.prog_step", cur=cs, tot=ts))
                except Exception:
                    pass
            elif m_pct:
                try:
                    frac = min(1.0, max(0.0, float(m_pct.group(1)) / 100.0))
                    if cur_pct < 25:
                        self.stage_changed.emit(3, i18n.tr("logs.video.stage_dit"))
                    cur_pct = max(cur_pct, min(86, int(25 + frac * 61)))
                    self.generation_progress.emit(cur_pct, i18n.tr("logs.video.prog_pct", pct=int(frac * 100)))
                except Exception:
                    pass

        rc = self.process.wait()
        self.process = None
        return rc, last_lines

    def generate_video(self, params: dict):
        self._cancel_requested = False
        t_start = time.monotonic()

        model_path = params.get("model_path", "")
        if not model_path or not os.path.isfile(model_path):
            self.generation_finished.emit(False, i18n.tr("logs.video.model_missing"))
            return

        engine_key = str(params.get("engine_type") or "video_sd")
        if model_path.lower().endswith(".cmf"):
            engine_key = "cortiq"

        alloc = ConfigManager().get("hardware_allocation", {}).get("video", {}) or {}
        hw_profile = HardwareDetector.build_runtime_profile("video", alloc)
        req_backend = str(params.get("backend") or hw_profile["backend"] or "vulkan").lower().split()[0]
        if params.get("dit_gpu") == "cpu":
            req_backend = "cpu"

        bin_path, active_backend = self.resolve_binary(engine_key, preferred_backend=req_backend)
        if not bin_path.is_file():
            self.generation_finished.emit(False, i18n.tr("logs.video.engine_missing", engine=engine_key, path=bin_path))
            return

        if engine_key != "cortiq" and req_backend in ("vulkan", "cuda") and active_backend != req_backend:
            self.log_received.emit(i18n.pick(
                f"[!] UYARI: '{engine_key}' video motoru için {req_backend.upper()} ikilisi kurulu değil; {active_backend.upper()} ikilisine ({bin_path}) düşüldü! "
                f"Ayarlar → Motor Yönetimi'nden yeniden kurabilirsiniz.",
                f"[!] WARNING: {req_backend.upper()} binary for '{engine_key}' is not installed; falling back to {active_backend.upper()} ({bin_path})! "
                f"Reinstall from Settings → Engine Management for GPU acceleration.",
            ))

        raw_prompt = (params.get("prompt") or "").strip()
        neg_prompt = (params.get("negative_prompt") or "").strip()
        styles = params.get("styles") or []
        lora_path = (params.get("lora_path") or "").strip()
        lora_weight = float(params.get("lora_weight", 0.85))
        full_prompt = self._compose_prompt(raw_prompt, styles, lora_path, lora_weight)

        width = int(params.get("width") or 832)
        height = int(params.get("height") or 480)
        frames = int(params.get("frames") or 33)
        fps = int(params.get("fps") or 24)
        steps = int(params.get("steps") or 20)
        cfg_scale = float(params.get("cfg_scale", 5.0))
        flow_shift = float(params.get("flow_shift", 5.0))
        sampler = str(params.get("sampler") or "euler")
        moe_boundary = float(params.get("moe_boundary", 0.875))
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)

        mode = str(params.get("mode") or "t2v")
        init_img = (params.get("init_img") or "").strip()
        end_img = (params.get("end_img") or "").strip()
        audio_ref = (params.get("audio_ref") or "").strip()

        out_fmt = str(params.get("output_format") or "mp4").lower()
        name_mode = str(params.get("filename_mode") or "prompt").lower()
        out_dir = get_video_output_dir()
        final_dst = self._build_output_path(out_dir, raw_prompt, out_fmt, name_mode)

        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(bin_path.parent, active_backend, env)

        self.stage_changed.emit(1, i18n.tr("logs.video.stage_prep"))
        self.generation_progress.emit(5, i18n.tr("logs.video.preparing", engine=engine_key, backend=active_backend.upper()))

        with tempfile.TemporaryDirectory(prefix="las_video_") as tmp:
            work_dir = Path(tmp)
            raw_produced = None

            if engine_key == "cortiq":
                raw_out = work_dir / "cortiq_out.mp4"
                from core.config_manager import ConfigManager as _CM
                from core.hardware_detector import HardwareDetector as _HD
                _vp = locals().get("params") or locals().get("cfg") or {}
                _va = dict((_CM().get("hardware_allocation") or {}).get("video") or {})
                if _vp.get("dit_gpu") and _vp.get("dit_gpu") != "auto": _va["primary_gpu"] = _vp["dit_gpu"]
                env.update(_HD.build_cortiq_env(_HD.build_runtime_profile("video", _va), preferred_backend=str(_vp.get("backend") or _va.get("engine") or "vulkan")))
                cmd = [str(bin_path), "animate", model_path, "--prompt", full_prompt, "--width", str(width), "--height", str(height), "--frames", str(frames), "--steps", str(steps), "--seed", str(seed_val), "--out", str(raw_out)]
                rc, lines = self._run_process(cmd, env, str(work_dir), "cortiq")
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.video.stopped_by_user"))
                    return
                if rc == 0 and raw_out.is_file():
                    raw_produced = raw_out
                else:
                    self.generation_finished.emit(False, i18n.tr("logs.video.cortiq_err", detail=" | ".join(lines[-3:])))
                    return

            elif engine_key == "video_ltx":
                vae_path = (params.get("vae_path") or "").strip()
                t5_path = (params.get("text_enc_path") or "").strip()
                if not vae_path or not t5_path:
                    self.generation_finished.emit(False, i18n.tr("logs.video.ltx_missing_parts"))
                    return
                # ltx-generate: boyut 32'nin katı, frames 8*n+1
                lw = max(256, (width // 32) * 32)
                lh = max(256, (height // 32) * 32)
                lf = max(9, ((frames - 1) // 8) * 8 + 1)
                prefix = work_dir / "frame"
                help_txt = self._get_help_text(bin_path)

                # GPU seçimi (GGML_VK_VISIBLE_DEVICES)
                all_g = HardwareDetector.get_gpu_details()
                dg = params.get("dit_gpu", "auto")
                if active_backend == "vulkan" and dg.startswith("gpu_"):
                    try:
                        gi = int(dg.split("_", 1)[1])
                        if 0 <= gi < len(all_g):
                            env["GGML_VK_VISIBLE_DEVICES"] = str(all_g[gi].get("vk_index", gi))
                    except Exception:
                        pass

                cmd = [
                    str(bin_path),
                    "--dit", model_path,
                    "--vae", vae_path,
                    "--t5", t5_path,
                    "--prompt", full_prompt,
                    "--width", str(lw),
                    "--height", str(lh),
                    "--frames", str(lf),
                    "--steps", str(steps),
                    "--cfg", f"{cfg_scale:.2f}",
                    "--shift", f"{flow_shift:.2f}",
                    "--seed", str(seed_val),
                    "--out", str(prefix),
                ]
                if neg_prompt:
                    cmd.extend(["--neg", neg_prompt])
                if mode in ("i2v", "flf2v") and init_img and os.path.isfile(init_img) and "--start-frame" in help_txt:
                    cmd.extend(["--start-frame", init_img])
                if mode == "flf2v" and end_img and os.path.isfile(end_img) and "--end-frame" in help_txt:
                    cmd.extend(["--end-frame", end_img])

                rc, lines = self._run_process(cmd, env, str(work_dir), "ltx-generate")
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.video.stopped_by_user"))
                    return
                if rc != 0:
                    self.generation_finished.emit(False, i18n.tr("logs.video.ltx_err", code=rc, detail=" | ".join(lines[-3:])))
                    return

                # Tek video dosyası mı, yoksa kare dizisi (frame_*.png) mi oluştu?
                vids = sorted(f for f in work_dir.glob("*") if f.suffix.lower() in (".mp4", ".webm", ".avi"))
                if vids:
                    raw_produced = vids[0]
                else:
                    pngs = sorted(work_dir.glob("frame*.png"))
                    if pngs and shutil.which("ffmpeg"):
                        mux_mp4 = work_dir / "ltx_muxed.mp4"
                        self.stage_changed.emit(4, i18n.tr("logs.video.stage_mux"))
                        self.generation_progress.emit(92, i18n.tr("logs.video.ffmpeg_muxing", count=len(pngs)))
                        # Esnek glob ile kareleri birleştir
                        subprocess.run(
                            ["ffmpeg", "-y", "-v", "error", "-framerate", str(fps), "-pattern_type", "glob",
                             "-i", str(work_dir / "frame*.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(mux_mp4)],
                            check=False, timeout=120
                        )
                        if mux_mp4.is_file():
                            raw_produced = mux_mp4
                if raw_produced is None:
                    self.generation_finished.emit(False, i18n.tr("logs.video.ltx_no_output"))
                    return

            else:
                # sd.cpp Video (-M vid_gen -> .webm / .webp -> hedef format MP4/WebM/GIF)
                raw_ext = "webp" if out_fmt == "webp" else "webm"
                raw_out = work_dir / f"sd_vid.{raw_ext}"

                high_noise = (params.get("high_noise_path") or "").strip()
                text_enc = (params.get("text_enc_path") or "").strip()
                vae_path = (params.get("vae_path") or "").strip()
                clip_vis = (params.get("clip_vis_path") or "").strip()
                clip_l = (params.get("clip_l_path") or "").strip()
                audio_vae = (params.get("audio_vae_path") or "").strip()
                audio_enc = (params.get("audio_enc_path") or "").strip()

                dit_dev = self._resolve_sd_device(active_backend, params.get("dit_gpu", "auto"))
                te_dev = self._resolve_sd_device(active_backend, params.get("te_gpu", "none"), fallback_key=params.get("dit_gpu", "auto"))

                cmd = [str(bin_path), "-M", "vid_gen", "--diffusion-model", model_path]
                if high_noise and os.path.isfile(high_noise):
                    cmd.extend(["--high-noise-diffusion-model", high_noise, "--moe-boundary", f"{moe_boundary:.3f}"])
                if vae_path and os.path.isfile(vae_path):
                    cmd.extend(["--vae", vae_path])
                if text_enc and os.path.isfile(text_enc):
                    low_t = os.path.basename(text_enc).lower()
                    if "t5" in low_t:
                        cmd.extend(["--t5xxl", text_enc])
                    else:
                        cmd.extend(["--llm", text_enc])
                if clip_l and os.path.isfile(clip_l):
                    cmd.extend(["--clip_l", clip_l])
                if clip_vis and os.path.isfile(clip_vis):
                    cmd.extend(["--clip_vision", clip_vis])
                if audio_vae and os.path.isfile(audio_vae):
                    cmd.extend(["--audio-vae", audio_vae])
                if audio_enc and os.path.isfile(audio_enc):
                    cmd.extend(["--audio-encoder", audio_enc])
                if lora_path and os.path.isfile(lora_path):
                    cmd.extend(["--lora-model-dir", str(Path(lora_path).parent)])

                if active_backend == "cpu":
                    cmd.extend(["--backend", "cpu"])
                elif dit_dev:
                    if te_dev and te_dev != dit_dev:
                        cmd.extend(["--backend", f"diffusion={dit_dev},te={te_dev},vae={dit_dev}"])
                    else:
                        cmd.extend(["--backend", dit_dev])

                if params.get("auto_fit", True):
                    cmd.extend(["--auto-fit", "on"])
                if params.get("flash_attn", True):
                    cmd.extend(["--flash-attn", "on"])
                if params.get("vae_tiling", True):
                    cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512"])
                if params.get("temporal_tiling", True):
                    cmd.append("--temporal-tiling")
                if params.get("offload_cpu", False):
                    cmd.append("--offload-to-cpu")

                cmd.extend([
                    "-p", full_prompt,
                    "-W", str(width),
                    "-H", str(height),
                    "--video-frames", str(frames),
                    "--fps", str(fps),
                    "--steps", str(steps),
                    "--cfg-scale", f"{cfg_scale:.2f}",
                    "--flow-shift", f"{flow_shift:.2f}",
                    "--sampling-method", sampler,
                    "-s", str(seed_val),
                    "-o", str(raw_out),
                ])
                if neg_prompt:
                    cmd.extend(["-n", neg_prompt])
                if mode in ("i2v", "flf2v") and init_img and os.path.isfile(init_img):
                    cmd.extend(["-i", init_img])
                if mode == "flf2v" and end_img and os.path.isfile(end_img):
                    cmd.extend(["--end-img", end_img])
                if mode == "s2v" and audio_ref and os.path.isfile(audio_ref):
                    cmd.extend(["--audio", audio_ref])

                self.log_received.emit(
                    i18n.tr("logs.video.sd_start", backend=active_backend.upper(), w=width, h=height, frames=frames, fps=fps, steps=steps, cfg=cfg_scale)
                )
                rc, lines = self._run_process(cmd, env, str(work_dir), "sd-video")
                if self._cancel_requested:
                    self.generation_finished.emit(False, i18n.tr("logs.video.stopped_by_user"))
                    return
                if rc != 0 or not raw_out.is_file():
                    detail = " | ".join(lines[-3:]) if lines else i18n.tr("logs.music.exit_code", code=rc)
                    self.generation_finished.emit(False, i18n.tr("logs.video.sd_err", code=rc, detail=detail))
                    return
                raw_produced = raw_out

            # Hedef formata dönüştür / taşı (MP4 H.264 / WebM / GIF / WebP)
            self.stage_changed.emit(4, i18n.tr("logs.video.stage_pack"))
            self.generation_progress.emit(94, i18n.tr("logs.video.packing", fmt=out_fmt.upper()))
            ok_exp, msg_exp = export_video_format(str(raw_produced), str(final_dst), out_fmt)
            if not ok_exp:
                # ffmpeg yoksa ham dosyayı koru
                fallback_dst = out_dir / f"{final_dst.stem}{raw_produced.suffix}"
                shutil.move(str(raw_produced), str(fallback_dst))
                final_dst = fallback_dst

            rw, rh, rfps, rdur, thumb_p = extract_video_metadata_and_thumb(str(final_dst))
            elapsed = round(time.monotonic() - t_start, 1)
            self.video_generated.emit({
                "id": f"vid_{int(time.time() * 1000)}_{random.randint(10, 99)}",
                "title": final_dst.stem,
                "path": os.path.abspath(str(final_dst)),
                "thumb_path": thumb_p,
                "prompt": raw_prompt,
                "negative_prompt": neg_prompt,
                "model_name": os.path.basename(model_path),
                "engine": engine_key,
                "backend": active_backend.upper(),
                "width": rw or width,
                "height": rh or height,
                "fps": rfps or fps,
                "frames": frames,
                "duration_sec": rdur or round(frames / max(1.0, float(fps)), 2),
                "elapsed_sec": elapsed,
                "seed": seed_val,
                "created": int(time.time()),
            })
            self.stage_changed.emit(5, i18n.tr("logs.video.stage_done"))
            self.generation_progress.emit(100, i18n.tr("logs.video.done_prog", elapsed=f"{elapsed:.1f}"))
            self.generation_finished.emit(True, i18n.tr("logs.video.done", backend=active_backend.upper(), elapsed=f"{elapsed:.1f}", name=final_dst.name))
