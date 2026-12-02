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
from PIL import Image, ImageFilter
from PIL.PngImagePlugin import PngInfo
from PyQt6.QtCore import QObject, pyqtSignal
from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector
from core.photo.library import get_photo_output_dir, STYLE_PROMPT_MAP
from core.logger import get_logger

logger = get_logger("photo.engine")


def normalize_lora_stack(lora_path: str = "", lora_weight: float = 0.85, loras: list = None) -> list:
    """Tekli veya çoklu LoRA listesini geçerli, tekilleştirilmiş [{path, weight}] yığınına çevirir."""
    stack = []
    seen = set()
    for item in (loras or []):
        if not isinstance(item, dict):
            continue
        p = str(item.get("path") or "").strip()
        if p and os.path.isfile(p) and p not in seen:
            seen.add(p)
            stack.append({"path": p, "weight": round(float(item.get("weight", 0.85)), 2)})
    lp = (lora_path or "").strip()
    if lp and os.path.isfile(lp) and lp not in seen:
        seen.add(lp)
        stack.insert(0, {"path": lp, "weight": round(float(lora_weight), 2)})
    return stack


def prepare_outpaint_canvas(
    src_path: str,
    pad_left: int = 0,
    pad_right: int = 0,
    pad_top: int = 0,
    pad_bottom: int = 0,
    out_dir: Path = None,
    max_edge: int = 1536,
) -> tuple:
    """
    Outpainting (Tuval Genişletme) için:
    - Orijinal görseli belirtilen yönlerde genişletir; yeni kenarları yumuşak bulanıklaştırılmış
      kenar uzantısıyla doldurur (sert siyah kenar çizgisi oluşturmaz).
    - Genişleyen bölgeyi beyaz (255 = üret), orijinal iç alanı siyah (0 = koru) olacak şekilde
      maske PNG'si üretir (6px geçiş bindirmesiyle).
    Dönen değer: (init_png_path, mask_png_path, out_w, out_h)
    """
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError("Outpainting için kaynak görsel bulunamadı.")
    target_dir = Path(out_dir) if out_dir else Path(tempfile.gettempdir())
    target_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(src_path) as raw_im:
        orig = raw_im.convert("RGB")
    ow, oh = orig.size

    pl = max(0, int(pad_left))
    pr = max(0, int(pad_right))
    pt = max(0, int(pad_top))
    pb = max(0, int(pad_bottom))
    if (pl + pr + pt + pb) <= 0:
        raise ValueError("En az bir yönde genişletme miktarı > 0 olmalıdır.")

    tot_w = ow + pl + pr
    tot_h = oh + pt + pb

    # Uzun kenarı max_edge içinde tut ve 64px katına hizala
    scale = min(1.0, float(max_edge) / float(max(tot_w, tot_h, 1)))
    final_w = max(256, int(round((tot_w * scale) / 64.0)) * 64)
    final_h = max(256, int(round((tot_h * scale) / 64.0)) * 64)

    sx = final_w / float(tot_w)
    sy = final_h / float(tot_h)
    new_ow = max(64, int(round(ow * sx)))
    new_oh = max(64, int(round(oh * sy)))
    off_x = max(0, min(final_w - new_ow, int(round(pl * sx))))
    off_y = max(0, min(final_h - new_oh, int(round(pt * sy))))

    resized_orig = orig.resize((new_ow, new_oh), Image.Resampling.LANCZOS) if (new_ow, new_oh) != (ow, oh) else orig

    # Kenar uzantılı yumuşak arka plan (difüzyonun ton/ışık devamlılığını kolaylaştırır)
    bg = resized_orig.resize((final_w, final_h), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=28))
    bg.paste(resized_orig, (off_x, off_y))

    # Maske: Beyaz (255) = yeni üretilecek alan, Siyah (0) = orijinal piksel
    seam = 6
    mask = Image.new("L", (final_w, final_h), 255)
    inner_x0 = off_x + (seam if off_x > 0 else 0)
    inner_y0 = off_y + (seam if off_y > 0 else 0)
    inner_x1 = off_x + new_ow - (seam if (off_x + new_ow) < final_w else 0)
    inner_y1 = off_y + new_oh - (seam if (off_y + new_oh) < final_h else 0)
    if inner_x1 > inner_x0 and inner_y1 > inner_y0:
        black_box = Image.new("L", (inner_x1 - inner_x0, inner_y1 - inner_y0), 0)
        mask.paste(black_box, (inner_x0, inner_y0))

    ts = int(time.time() * 1000)
    init_p = str(target_dir / f"outpaint_init_{ts}.png")
    mask_p = str(target_dir / f"outpaint_mask_{ts}.png")
    bg.save(init_p, format="PNG")
    mask.save(mask_p, format="PNG")
    return init_p, mask_p, final_w, final_h


def _embed_png_recipe(dst: Path, recipe: dict) -> bool:
    """PNG dosyasına eksiksiz üretim tarifini (prompt, negatif, model, steps, cfg, guidance, seed, sampler, scheduler, loras) gömer."""
    if not dst or dst.suffix.lower() != ".png" or not dst.is_file():
        return False
    try:
        with Image.open(dst) as im_meta:
            meta = PngInfo()
            for k, v in (recipe or {}).items():
                if v is None or v == "":
                    continue
                if isinstance(v, (list, dict)):
                    meta.add_text(str(k), json.dumps(v, ensure_ascii=False))
                else:
                    meta.add_text(str(k), str(v))
            im_meta.save(dst, format="PNG", pnginfo=meta)
        return True
    except Exception as e:
        logger.debug("PNG tarif metadatası yazılamadı (%s): %s", dst, e)
        return False



def _composite_masked_output(orig_path: str, gen_path: Path, mask_path: str, feather_px: int = 10) -> bool:
    """Maske dışı pikselleri orijinal fotoğraftan yumuşak kenar geçişiyle %100 geri korur."""
    try:
        with Image.open(orig_path) as orig_im, Image.open(gen_path) as gen_im, Image.open(mask_path) as mask_im:
            orig_rgb = orig_im.convert("RGB")
            gen_rgb = gen_im.convert("RGB")
            # Çıktı ile orijinal boyut farklıysa üretim sonucunu orijinal fotoğrafa tam hizala
            if gen_rgb.size != orig_rgb.size:
                gen_rgb = gen_rgb.resize(orig_rgb.size, Image.Resampling.LANCZOS)
            mask_l = mask_im.convert("L")
            if mask_l.size != orig_rgb.size:
                mask_l = mask_l.resize(orig_rgb.size, Image.Resampling.BILINEAR)
            if feather_px > 0:
                blur_r = max(2, min(feather_px, int(min(orig_rgb.size) * 0.015) or 4))
                mask_l = mask_l.filter(ImageFilter.GaussianBlur(radius=blur_r))
            # Beyaz (255) = üretilen yeni piksel, Siyah (0) = orijinal piksel
            blended = Image.composite(gen_rgb, orig_rgb, mask_l)
            fmt = gen_path.suffix.lower()
            if fmt in (".jpg", ".jpeg"):
                blended.save(gen_path, format="JPEG", quality=94)
            elif fmt == ".webp":
                blended.save(gen_path, format="WEBP", quality=92)
            else:
                blended.save(gen_path, format="PNG")
            return True
    except Exception:
        return False


class PhotoEngineManager(QObject):
    """
    Yerel stable-diffusion.cpp (sd-cli: Vulkan/CUDA/CPU) + Cortiq CMF görsel üretim,
    Magic Edit (Ref/Img2Img) ve Upscaler yöneticisi.
    """
    generation_progress = pyqtSignal(int, str)
    stage_changed = pyqtSignal(int, str)
    log_received = pyqtSignal(str)
    preview_updated = pyqtSignal(str)
    image_generated = pyqtSignal(dict)
    generation_finished = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self._cancel_requested = False

    @classmethod
    def get_sd_binary(cls, backend: str = "vulkan") -> Path:
        base_dir = get_engines_root() / "Photo" / backend.lower()
        for name in ("sd-cli", "sd"):
            p = base_dir / name
            if p.is_file() and os.access(p, os.X_OK):
                return p
        return base_dir / "sd-cli"

    @classmethod
    def resolve_binary(cls, preferred_backend: str = "vulkan", is_cmf: bool = False) -> tuple:
        if is_cmf:
            p = get_engines_root() / "Cortiq" / "cortiq"
            return p, "cortiq"
        pref = (preferred_backend or "vulkan").lower().split()[0]
        if pref not in ("vulkan", "cuda", "cpu"):
            pref = "vulkan"
        for b in [pref] + [x for x in ("vulkan", "cuda", "cpu") if x != pref]:
            p = cls.get_sd_binary(b)
            if p.is_file() and os.access(p, os.X_OK):
                return p, b
        return cls.get_sd_binary(pref), pref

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
    def _build_output_path(out_dir: Path, prompt: str, fmt: str, name_mode: str, suffix_tag: str = "") -> Path:
        ext = "jpg" if fmt.lower() in ("jpg", "jpeg") else ("webp" if fmt.lower() == "webp" else "png")
        ts = time.strftime("%Y%m%d_%H%M%S")
        if name_mode == "date" or not (prompt or "").strip():
            stem = f"img_{ts}"
        else:
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", prompt.strip()[:32]).strip("_") or "image"
            stem = f"{slug}_{ts}"
        if suffix_tag:
            stem = f"{stem}_{suffix_tag}"
        return out_dir / f"{stem}.{ext}"

    @staticmethod
    def _compose_prompt(raw_prompt: str, styles: list, lora_path: str = "", lora_weight: float = 0.85, loras: list = None) -> str:
        parts = []
        if (raw_prompt or "").strip():
            parts.append(raw_prompt.strip())
        for st in (styles or []):
            if st in STYLE_PROMPT_MAP:
                parts.append(STYLE_PROMPT_MAP[st])
        txt = ", ".join(parts) or "masterpiece, high detail atmospheric landscape"
        stack = normalize_lora_stack(lora_path=lora_path, lora_weight=lora_weight, loras=loras)
        for lr in stack:
            stem = Path(lr["path"]).stem
            txt = f"{txt} <lora:{stem}:{float(lr['weight']):.2f}>"
        return txt

    def _run_process(self, cmd: list, env: dict, cwd: str, preview_file: Path = None) -> tuple:
        last_lines = []
        last_prev_mtime = 0.0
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
            s = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", s)
            log_tag = "cortiq" if os.path.basename(cmd[0]).lower() == "cortiq" else "sd-cli"
            self.log_received.emit(f"[{log_tag}] {s}")
            last_lines.append(s)
            if len(last_lines) > 14:
                last_lines.pop(0)
            low = s.lower()

            if any(k in low for k in ("loading", "clip", "t5", "llm", "conditioning", "encode_prompt")):
                if cur_pct < 24:
                    cur_pct = max(cur_pct, 16)
                    self.stage_changed.emit(2, "Metin Kodlama")
                    self.generation_progress.emit(cur_pct, "Model & Metin kodlayıcı çalışıyor...")
            elif any(k in low for k in ("decode_first_stage", "decoding latents", "vae decode", "saving image", "save result")):
                cur_pct = max(cur_pct, 88)
                self.stage_changed.emit(4, "VAE Çözümleme")
                self.generation_progress.emit(cur_pct, "VAE görseli çözümlüyor...")

            m_load = re.search(r"(\d+)\s*/\s*(\d+)\s*-\s*[0-9.]+\s*(?:MB/s|GB/s|KB/s)", s, re.IGNORECASE)
            m_step = re.search(r"(\d+)\s*/\s*(\d+)\s*-\s*[0-9.]+\s*(?:s/it|it/s)", s, re.IGNORECASE) or re.search(r"step\s+(\d+)\s*/\s*(\d+)", s, re.IGNORECASE)
            m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", s)
            if m_load:
                try:
                    cl, tl = int(m_load.group(1)), max(1, int(m_load.group(2)))
                    if cur_pct < 24:
                        cur_pct = max(cur_pct, min(23, int(10 + (cl / float(tl)) * 13)))
                        self.stage_changed.emit(2, "Model Yükleme")
                        self.generation_progress.emit(cur_pct, f"Ağırlıklar yükleniyor ({cl}/{tl})")
                except Exception:
                    pass
            elif m_step:
                try:
                    cs, ts = int(m_step.group(1)), max(1, int(m_step.group(2)))
                    if cs == 1 or cur_pct < 25:
                        self.stage_changed.emit(3, "DiT Sentez")
                    cur_pct = max(cur_pct, min(86, int(25 + (cs / float(ts)) * 61)))
                    self.generation_progress.emit(cur_pct, f"DiT Sentez • Adım {cs}/{ts}")
                except Exception:
                    pass
            elif m_pct:
                try:
                    frac = min(1.0, max(0.0, float(m_pct.group(1)) / 100.0))
                    if cur_pct < 24:
                        self.stage_changed.emit(3, "DiT Sentez")
                    cur_pct = max(cur_pct, min(86, int(24 + frac * 62)))
                    self.generation_progress.emit(cur_pct, f"Sentezleniyor (%{int(frac * 100)})")
                except Exception:
                    pass

            if preview_file and preview_file.is_file():
                try:
                    mt = preview_file.stat().st_mtime
                    if mt > last_prev_mtime and preview_file.stat().st_size > 256:
                        last_prev_mtime = mt
                        self.preview_updated.emit(str(preview_file))
                except Exception:
                    pass

        rc = self.process.wait()
        self.process = None
        return rc, last_lines

    def generate_image(self, params: dict):
        self._cancel_requested = False
        t_start = time.monotonic()

        model_path = params.get("model_path", "")
        if not model_path or not os.path.isfile(model_path):
            self.generation_finished.emit(False, "Seçili görsel model dosyası bulunamadı. Sağ panelden bir model seçin.")
            return

        is_cmf = model_path.lower().endswith(".cmf") or str(params.get("format", "")).upper() == "CMF"
        alloc = ConfigManager().get("hardware_allocation", {}).get("photo", {}) or {}
        hw_profile = HardwareDetector.build_runtime_profile("photo", alloc)
        req_backend = str(params.get("backend") or hw_profile["backend"] or "vulkan").lower().split()[0]
        if params.get("dit_gpu") == "cpu":
            req_backend = "cpu"

        bin_path, active_backend = self.resolve_binary(preferred_backend=req_backend, is_cmf=is_cmf)
        if not bin_path.is_file():
            self.generation_finished.emit(False, f"Görsel motoru kurulu değil ({bin_path}). Ayarlar -> Motor Yönetimi'nden kurun.")
            return

        raw_prompt = (params.get("prompt") or "").strip()
        neg_prompt = (params.get("negative_prompt") or "").strip()
        styles = params.get("styles") or []
        lora_path = (params.get("lora_path") or "").strip()
        lora_weight = float(params.get("lora_weight", 0.85))
        lora_stack = normalize_lora_stack(lora_path=lora_path, lora_weight=lora_weight, loras=params.get("loras"))
        if not raw_prompt and str(params.get("edit_mode") or "").lower() == "restore":
            raw_prompt = (
                "high resolution photo restoration, sharp natural details, clean skin texture, "
                "remove noise, scratches and compression artifacts, preserve exact face, identity and composition"
            )
        full_prompt = self._compose_prompt(raw_prompt, styles, loras=lora_stack)

        width = int(params.get("width") or 1024)
        height = int(params.get("height") or 1024)
        steps = int(params.get("steps") or 20)
        cfg_scale = float(params.get("cfg_scale", 1.0))
        guidance = float(params.get("guidance", 3.5))
        sampler = str(params.get("sampler") or "euler")
        scheduler = str(params.get("scheduler") or "auto")
        sigmas = str(params.get("sigmas") or "").strip()
        base_seed = int(params.get("seed", -1))
        seed_val = base_seed if base_seed >= 0 else random.randint(1, 2_000_000_000)
        batch_count = max(1, min(4, int(params.get("batch_count", 1))))
        strength = float(params.get("strength", 0.72))
        raw_refs = params.get("ref_images")
        ref_images = [str(x).strip() for x in raw_refs if str(x).strip() and os.path.isfile(str(x).strip())] if isinstance(raw_refs, list) else []
        ref_image = (params.get("ref_image") or "").strip()
        if ref_image and os.path.isfile(ref_image) and ref_image not in ref_images:
            ref_images.insert(0, ref_image)
        ref_mode = str(params.get("ref_mode") or "auto")
        edit_mode = str(params.get("edit_mode") or "").lower()
        mask_path = str(params.get("mask_path") or "").strip()
        if mask_path and not os.path.isfile(mask_path):
            mask_path = ""
        preset_key = str(params.get("preset_key") or "flux1_dev")
        out_fmt = str(params.get("output_format") or "png").lower()
        name_mode = str(params.get("filename_mode") or "prompt").lower()

        out_dir = get_photo_output_dir()
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = f"{bin_path.parent}:{env.get('LD_LIBRARY_PATH', '')}"

        self.stage_changed.emit(1, "Hazırlık")
        self.generation_progress.emit(5, f"Görsel motoru hazırlanıyor ({active_backend.upper()})...")

        # Cortiq CMF tek-dosya akışı (Z-Image / MOSS / Lumina / Qwen-Image CMF)
        if is_cmf:
            m_low = os.path.basename(model_path).lower()
            is_qwen_cmf = ("qwen" in m_low)
            is_z_turbo = ("z-image" in m_low or "z_image" in m_low) and ("turbo" in m_low)

            # Seçili donanıma göre (sağ çekmece veya Ayarlar) Cortiq GPU ortam değişkenlerini ata
            eff_alloc = dict(alloc)
            if params.get("dit_gpu") and params.get("dit_gpu") != "auto":
                eff_alloc["primary_gpu"] = params["dit_gpu"]
            eff_hw = HardwareDetector.build_runtime_profile("photo", eff_alloc)
            c_env = HardwareDetector.build_cortiq_env(eff_hw, preferred_backend=active_backend)
            env.update(c_env)
            env["CMF_ZIMAGE_PROF"] = "1"

            # Cortiq PNG/JPEG/PPM destekler; WebP istendiyse geçici PNG üretip çevir
            want_webp = (out_fmt == "webp")
            final_out = self._build_output_path(out_dir, raw_prompt, out_fmt, name_mode)
            cmf_out = final_out.with_suffix(".png") if want_webp else final_out

            cmf_w = max(256, (width // 16) * 16)
            cmf_h = max(256, (height // 16) * 16)
            cmf_steps = 8 if (is_z_turbo and steps == 16) else steps

            cmd = [
                str(bin_path), "imagine", model_path,
                "--prompt", full_prompt,
                "--width", str(cmf_w),
                "--height", str(cmf_h),
                "--steps", str(cmf_steps),
                "--seed", str(seed_val),
                "--out", str(cmf_out),
            ]
            if batch_count > 1:
                cmd.extend(["--num-images", str(batch_count)])
            if neg_prompt:
                cmd.extend(["--negative-prompt", neg_prompt])
            if is_z_turbo:
                # Z-Image-Turbo resmi tarifi: CFG=0 tek geçiş (negatif istem yoksa eski 3.5 varsayılanını ez)
                eff_cfg = 0.0 if (cfg_scale <= 1.0 or (abs(cfg_scale - 3.5) < 0.01 and not neg_prompt)) else cfg_scale
                cmd.extend(["--cfg", f"{eff_cfg:g}"])
            elif is_qwen_cmf:
                if cfg_scale > 1.0 and neg_prompt:
                    cmd.extend(["--cfg", f"{cfg_scale:g}"])
            elif cfg_scale >= 0.0:
                cmd.extend(["--cfg", f"{cfg_scale:g}"])

            if ref_images:
                if is_qwen_cmf and ("edit" in m_low or "2509" in m_low or "2511" in m_low):
                    for rp in ref_images:
                        cmd.extend(["--image", rp])
                    self.log_received.emit(f"[+] Cortiq Qwen-Image-Edit Referans ({len(ref_images)} görsel): " + ", ".join(os.path.basename(x) for x in ref_images))
                else:
                    self.generation_finished.emit(
                        False,
                        f"⚠ {os.path.basename(model_path)} (Cortiq CMF) yalnızca Metinden Görsel (T2I) destekler; "
                        "verilen fotoğrafı/yüzü koruyarak düzenleyemez. Fotoğraf düzenleme için Qwen-Image-Edit (GGUF + mmproj), "
                        "FLUX.1-Kontext veya Maske Inpaint destekli bir GGUF modeli seçin."
                    )
                    return

            self.log_received.emit(
                f"[+] Cortiq CMF ({env.get('CMF_GPU', 'auto')} • GPU={env.get('CMF_GPU_ADAPTER', 'auto')} • "
                f"Bütçe={env.get('CMF_GPU_VRAM_MB', 'auto')}MB • {cmf_w}x{cmf_h} • {cmf_steps} adım • Seed={seed_val})"
            )
            rc, lines = self._run_process(cmd, env, str(bin_path.parent))
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                return

            produced_cmf = []
            if rc == 0:
                if batch_count > 1:
                    for bi in range(batch_count):
                        cand = cmf_out.with_name(f"{cmf_out.stem}_{bi}{cmf_out.suffix}")
                        if cand.is_file():
                            produced_cmf.append(cand)
                if not produced_cmf and cmf_out.is_file():
                    produced_cmf.append(cmf_out)

            if rc == 0 and produced_cmf:
                elapsed = round(time.monotonic() - t_start, 1)
                for idx_c, pf in enumerate(produced_cmf):
                    dst_p = pf
                    if want_webp:
                        dst_p = pf.with_suffix(".webp")
                        try:
                            with Image.open(pf) as im:
                                im.save(dst_p, format="WEBP", quality=92)
                            pf.unlink(missing_ok=True)
                        except Exception:
                            dst_p = pf
                    rw, rh = cmf_w, cmf_h
                    try:
                        with Image.open(dst_p) as im:
                            rw, rh = im.size
                    except Exception:
                        pass
                    _embed_png_recipe(dst_p, {
                        "prompt": raw_prompt,
                        "negative_prompt": neg_prompt,
                        "model": os.path.basename(model_path),
                        "steps": cmf_steps,
                        "cfg": f"{cfg_scale:.2f}",
                        "seed": seed_val + idx_c,
                        "engine": f"cortiq-{active_backend}",
                    })
                    self._emit_result(dst_p, raw_prompt, neg_prompt, model_path, rw, rh, cmf_steps, cfg_scale, seed_val + idx_c, elapsed, f"cortiq-{active_backend}")
                self.stage_changed.emit(5, "Tamamlandı")
                self.generation_progress.emit(100, f"✓ Görsel üretildi ({elapsed:.1f} sn)")
                self.generation_finished.emit(True, f"✓ Cortiq CMF görsel üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")
            else:
                joined_c = "\n".join(lines).lower()
                if "context is lost" in joined_c or "cs has been cancelled" in joined_c:
                    self.generation_finished.emit(
                        False,
                        "⚠ Linux amdgpu 2sn zaman aşımı (ring timeout) GPU'yu sıfırladı. "
                        "Büyük çözünürlüklerde (512px+) GRUB'a 'amdgpu.lockup_timeout=60000' ekleyip yeniden başlatın veya GGUF (sd.cpp) kullanın."
                    )
                else:
                    detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                    self.generation_finished.emit(False, f"Cortiq hatası: {detail}")
            return

        # stable-diffusion.cpp (sd-cli) tam boru hattı
        llm_enc = (params.get("llm_enc_path") or "").strip()
        clip_l = (params.get("clip_l_path") or "").strip()
        clip_g = (params.get("clip_g_path") or "").strip()
        vae_path = (params.get("vae_path") or "").strip()

        # Ayrı bileşenler (FLUX / Qwen-Image / Z-Image / SD3.5) varsa --diffusion-model, tek parça checkpoint ise -m
        has_companions = any(p and os.path.isfile(p) for p in (llm_enc, clip_l, clip_g, vae_path))
        dit_dev = self._resolve_sd_device(active_backend, params.get("dit_gpu", "auto"))
        te_dev = self._resolve_sd_device(active_backend, params.get("te_gpu", "none"), fallback_key=params.get("dit_gpu", "auto"))

        with tempfile.TemporaryDirectory(prefix="las_photo_") as tmp:
            work_dir = Path(tmp)
            prev_file = work_dir / "live_preview.png"
            out_ext = "jpg" if out_fmt in ("jpg", "jpeg") else ("webp" if out_fmt == "webp" else "png")
            out_pattern = work_dir / (f"gen_%03d.{out_ext}" if batch_count > 1 else f"gen.{out_ext}")

            cmd = [str(bin_path), "-M", "img_gen"]
            if has_companions:
                cmd.extend(["--diffusion-model", model_path])
            else:
                cmd.extend(["-m", model_path])

            if vae_path and os.path.isfile(vae_path):
                cmd.extend(["--vae", vae_path])
            if clip_l and os.path.isfile(clip_l):
                cmd.extend(["--clip_l", clip_l])
            if clip_g and os.path.isfile(clip_g):
                cmd.extend(["--clip_g", clip_g])
            llm_vision_path = ""
            if llm_enc and os.path.isfile(llm_enc):
                low_e = os.path.basename(llm_enc).lower()
                if "t5" in low_e:
                    cmd.extend(["--t5xxl", llm_enc])
                else:
                    cmd.extend(["--llm", llm_enc])
                    # Aynı encoders/ veya paket klasöründe eşleşen Qwen-VL mmproj (vision) dosyası varsa --llm_vision bağla
                    search_dirs = [Path(llm_enc).parent]
                    if params.get("folder_path") and os.path.isdir(params["folder_path"]):
                        fp_dir = Path(params["folder_path"])
                        for cand_d in (fp_dir, fp_dir / "encoders", fp_dir.parent):
                            if cand_d.is_dir() and cand_d not in search_dirs:
                                search_dirs.append(cand_d)
                    mm_cands = []
                    for sd in search_dirs:
                        for f in sd.glob("*.gguf"):
                            fl = f.name.lower()
                            if "mmproj" in fl or ("vision" in fl and "clip" not in fl):
                                mm_cands.append(f)
                    if mm_cands:
                        mm_cands.sort(key=lambda x: ("f16" not in x.name.lower() and "bf16" not in x.name.lower(), x.stat().st_size))
                        llm_vision_path = str(mm_cands[0])
                        cmd.extend(["--llm_vision", llm_vision_path])
                        self.log_received.emit(f"[+] Vision Projektör (--llm_vision): {mm_cands[0].name}")

            if lora_stack:
                unique_dirs = {str(Path(lr["path"]).parent) for lr in lora_stack}
                if len(unique_dirs) == 1:
                    cmd.extend(["--lora-model-dir", next(iter(unique_dirs))])
                else:
                    lora_stage = work_dir / "loras"
                    lora_stage.mkdir(parents=True, exist_ok=True)
                    for lr in lora_stack:
                        dst_l = lora_stage / Path(lr["path"]).name
                        if not dst_l.exists():
                            try:
                                os.symlink(os.path.abspath(lr["path"]), dst_l)
                            except OSError:
                                shutil.copy2(lr["path"], dst_l)
                    cmd.extend(["--lora-model-dir", str(lora_stage)])
                lora_summary = ", ".join(f"{Path(lr['path']).stem}:{lr['weight']:.2f}" for lr in lora_stack)
                self.log_received.emit(f"[+] Aktif LoRA Yığını ({len(lora_stack)}): {lora_summary}")

            # Dinamik modül-bazlı cihaz ataması (--backend)
            if active_backend == "cpu":
                cmd.extend(["--backend", "cpu"])
            elif dit_dev:
                if te_dev and te_dev != dit_dev:
                    cmd.extend(["--backend", f"diffusion={dit_dev},te={te_dev},vae={dit_dev}"])
                else:
                    cmd.extend(["--backend", dit_dev])

            # Bellek & hız optimizasyonları
            if params.get("auto_fit", True):
                cmd.extend(["--auto-fit", "on"])
            if params.get("flash_attn", True):
                cmd.extend(["--flash-attn", "on"])
            use_tiling = bool(params.get("vae_tiling", False))
            if not use_tiling and active_backend != "cpu":
                need_safe_tile = (width * height) > (1024 * 1024)
                if not need_safe_tile:
                    try:
                        all_g = HardwareDetector.get_gpu_details()
                        dg = params.get("dit_gpu", "auto")
                        gi = int(dg.split("_", 1)[1]) if dg.startswith("gpu_") else 0
                        if 0 <= gi < len(all_g) and float(all_g[gi].get("effective_vram_gb") or 0) <= 10.5:
                            need_safe_tile = (width * height) >= (1024 * 768) or preset_key.startswith("qwen_image")
                    except Exception:
                        pass
                if need_safe_tile:
                    use_tiling = True
                    self.log_received.emit(f"[i] Yüksek çözünürlük / VRAM koruması ({width}x{height}): --vae-tiling (512x512) otomatik etkinleştirildi.")
            if use_tiling:
                cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512"])
            if params.get("offload_cpu", False):
                cmd.append("--offload-to-cpu")

            cmd.extend([
                "-p", full_prompt,
                "-W", str(width),
                "-H", str(height),
                "--steps", str(steps),
                "--cfg-scale", f"{cfg_scale:.2f}",
                "-s", str(seed_val),
                "-b", str(batch_count),
                "--sampling-method", sampler,
                "--compression-quality", "92",
                "-o", str(out_pattern),
            ])
            if params.get("live_preview", True):
                cmd.extend(["--preview", "proj", "--preview-path", str(prev_file), "--preview-interval", "2"])
            if neg_prompt:
                cmd.extend(["-n", neg_prompt])
            if preset_key.startswith("flux"):
                cmd.extend(["--guidance", f"{guidance:.2f}"])
            if scheduler and scheduler != "auto":
                cmd.extend(["--scheduler", scheduler])
            if sigmas:
                cmd.extend(["--sigmas", sigmas])

            # Referans Görsel / Çoklu Karma, Magic Edit & Inpaint Maske yönlendirmesi
            used_ref_flag = False
            base_cmd_no_ref = list(cmd)
            if ref_images:
                m_base_low = os.path.basename(model_path).lower()
                folder_low = str(params.get("folder_path") or "").lower()
                is_qwen_edit = preset_key.startswith("qwen_image_edit") or (
                    "qwen" in m_base_low and any(k in m_base_low for k in ("edit", "2509", "2511"))
                )
                is_qwen_2511 = is_qwen_edit and ("2511" in m_base_low or "2511" in folder_low)
                native_ref_models = ("qwen_image_edit", "qwen_image_edit_turbo", "flux3_klein", "flux_kontext")

                if mask_path:
                    # Bölgesel Inpainting (--mask): üretim sonrası maske dışı pikseller orijinalden %100 geri birleştirilir
                    if edit_mode == "restore":
                        eff_str = min(max(strength, 0.35), 0.55)
                    else:
                        eff_str = min(max(strength, 0.58), 0.85)
                    cmd.extend(["-i", ref_images[0], "--mask", mask_path, "--strength", f"{eff_str:.2f}"])
                    self.log_received.emit(
                        f"[+] Bölgesel Inpaint (--init-img + --mask, güç={eff_str:.2f}): {os.path.basename(ref_images[0])} "
                        "(maske dışı pikseller %100 korunacak)"
                    )
                else:
                    use_ref_flag = (ref_mode == "ref_image") or (
                        ref_mode == "auto" and preset_key in native_ref_models
                    )
                    if use_ref_flag:
                        used_ref_flag = True
                        if is_qwen_2511:
                            cmd.extend(["--model-args", "qwen_image_zero_cond_t=true"])
                            self.log_received.emit("[+] Qwen-Image-Edit 2511 tespit edildi: --model-args qwen_image_zero_cond_t=true eklendi.")
                        if is_qwen_edit and not llm_vision_path:
                            self.log_received.emit(
                                "[!] UYARI: Qwen-Image-Edit için Qwen2.5-VL mmproj (--llm_vision) bulunamadı! "
                                "Yüz ve kimlik tutarlılığı için encoders/ klasörüne uyumlu mmproj GGUF ekleyin."
                            )
                        elif preset_key not in native_ref_models:
                            self.log_received.emit(
                                f"[!] Uyarı: Seçili model ({os.path.basename(model_path)}) yerel Edit/Ref modeli değil (T2I). "
                                "Yüz koruma ve çoklu görsel düzenleme için Qwen-Image-Edit (2509/2511) veya FLUX.1-Kontext önerilir."
                            )
                        for rp in ref_images:
                            cmd.extend(["-r", rp])
                        inc_ref_note = ""
                        if len(ref_images) > 1:
                            try:
                                _h = subprocess.run([str(bin_path), "--help"], capture_output=True, text=True, timeout=4)
                                if "--increase-ref-index" in ((_h.stdout or "") + (_h.stderr or "")):
                                    cmd.append("--increase-ref-index")
                                    inc_ref_note = " • --increase-ref-index"
                            except Exception:
                                pass
                        names_s = ", ".join(f"#{i + 1}: {os.path.basename(rp)}" for i, rp in enumerate(ref_images))
                        self.log_received.emit(f"[+] Yerel Referans Düzenleme ({len(ref_images)} görsel • --ref-image{inc_ref_note}): {names_s}")
                    else:
                        eff_str = min(max(strength, 0.15), 0.90)
                        cmd.extend(["-i", ref_images[0], "--strength", f"{eff_str:.2f}"])
                        if len(ref_images) > 1:
                            self.log_received.emit(
                                f"[!] UYARI: Seçili model ({os.path.basename(model_path)}) yalnızca tek görsel Img2Img destekliyor; "
                                "2. referans görsel kullanılmayacak! Çoklu görsel / yüz aktarma için Qwen-Image-Edit (2509/2511 + mmproj) "
                                "veya FLUX.2-Klein seçip 'Çoklu Ref (-r)' modunu kullanın."
                            )
                        else:
                            self.log_received.emit(
                                f"[+] Görselden Düzenleme (--init-img, güç={eff_str:.2f}): {os.path.basename(ref_images[0])} "
                                "(Yüzü %100 korumak için üst bardaki 'Maske' fırçasıyla sadece değişecek yeri boyayabilirsiniz)"
                            )

            self.log_received.emit(
                f"[+] sd-cli ({active_backend.upper()} • {width}x{height} • {steps} adım • CFG={cfg_scale} • "
                f"Sampler={sampler} • Seed={seed_val} • Batch={batch_count})"
            )
            rc, lines = self._run_process(cmd, env, str(work_dir), preview_file=(prev_file if params.get("live_preview", True) else None))

            # Güvenlik Ağı: -r başarısız olursa çoklu referansta 2. görseli sessizce yutma -> net hata ver!
            if rc != 0 and used_ref_flag and ref_images and not self._cancel_requested:
                if len(ref_images) > 1:
                    self.generation_finished.emit(
                        False,
                        f"⚠ {os.path.basename(model_path)} çoklu referans (--ref-image) modunu desteklemiyor "
                        "(veya Qwen2.5-VL mmproj eksik). Yüz aktarma / çoklu görsel düzenleme için "
                        "Qwen-Image-Edit (2509/2511 + mmproj) veya FLUX.2-Klein kullanın."
                    )
                    return
                fb_str = min(max(strength, 0.25), 0.42)
                self.log_received.emit(
                    f"[!] Model --ref-image (-r) desteklemedi (kod {rc}) -> Yüzü fazla bozmamak için düşük güçlü Img2Img (--init-img, güç={fb_str:.2f}) deneniyor..."
                )
                fb_cmd = list(base_cmd_no_ref) + ["-i", ref_images[0], "--strength", f"{fb_str:.2f}"]
                rc, lines = self._run_process(fb_cmd, env, str(work_dir), preview_file=(prev_file if params.get("live_preview", True) else None))
            if self._cancel_requested:
                self.generation_finished.emit(False, "Üretim kullanıcı tarafından durduruldu.")
                return
            if rc != 0:
                joined_low = "\n".join(lines).lower()
                if "vae tensor" in joined_low and ("not in model metadata" in joined_low or "wrong shape" in joined_low):
                    vn = os.path.basename(vae_path) if vae_path else "VAE"
                    msg_e = f"⚠ Uyumsuz VAE dosyası ({vn}): Bu VAE seçili model mimarisi ({params.get('family_label', preset_key)}) ile uyuşmuyor. Sağ panelden veya Modeller sekmesinden bu modele uygun VAE'yi seçin."
                elif "metadata validation failed" in joined_low or ("conditioner" in joined_low and "failed" in joined_low):
                    en = os.path.basename(llm_enc) if llm_enc else "Encoder"
                    msg_e = f"⚠ Uyumsuz Metin Kodlayıcı / Bileşen ({en}): Seçili ek dosya bu model mimarisi ({params.get('family_label', preset_key)}) ile uyuşmuyor."
                elif any(k in joined_low for k in ("outofdevicememory", "devicelost", "out of memory", "failed to allocate")):
                    msg_e = "⚠ Bellek / VRAM sınırı aşıldı: Sağ panelden '--offload-to-cpu' ve 'VAE Tiling' seçeneklerini açın veya çözünürlüğü düşürün."
                else:
                    detail = " | ".join(lines[-3:]) if lines else f"çıkış kodu {rc}"
                    msg_e = f"sd-cli hatası (kod {rc}): {detail}"
                self.generation_finished.emit(False, msg_e)
                return

            produced = sorted(
                [f for f in work_dir.glob("*") if f.is_file() and f.name != "live_preview.png" and f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")],
                key=lambda x: x.stat().st_mtime
            )
            if not produced:
                self.generation_finished.emit(False, "sd-cli tamamlandı fakat çıktı görseli oluşmadı.")
                return

            elapsed = round(time.monotonic() - t_start, 1)
            for idx, src_f in enumerate(produced):
                tag = f"v{idx + 1}" if len(produced) > 1 else ""
                dst = self._build_output_path(out_dir, raw_prompt, out_fmt, name_mode, suffix_tag=tag)
                shutil.move(str(src_f), str(dst))
                if mask_path and ref_images and os.path.isfile(ref_images[0]):
                    feather_val = int(params.get('mask_feather', 10))
                    if _composite_masked_output(ref_images[0], dst, mask_path, feather_px=feather_val):
                        self.log_received.emit("[✓] Maske dışı orijinal pikseller %100 korundu (yumuşak geçişli birleştirme).")
                rw, rh = width, height
                try:
                    with Image.open(dst) as im:
                        rw, rh = im.size
                except Exception:
                    pass
                _embed_png_recipe(dst, {
                    "prompt": raw_prompt,
                    "negative_prompt": neg_prompt,
                    "model": os.path.basename(model_path),
                    "steps": steps,
                    "cfg": f"{cfg_scale:.2f}",
                    "guidance": f"{guidance:.2f}",
                    "seed": seed_val + idx,
                    "sampler": sampler,
                    "scheduler": scheduler,
                    "strength": f"{strength:.2f}" if ref_images else "",
                    "loras": [{"name": Path(lr["path"]).name, "weight": lr["weight"]} for lr in lora_stack] if lora_stack else "",
                })
                self._emit_result(dst, raw_prompt, neg_prompt, model_path, rw, rh, steps, cfg_scale, seed_val + idx, elapsed, active_backend)

            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ {len(produced)} görsel üretildi ({elapsed:.1f} sn)")
            self.generation_finished.emit(True, f"✓ {len(produced)} görsel üretildi ({active_backend.upper()} • {elapsed:.1f} sn).")

    def upscale_image(self, src_image: str, upscale_model: str = "", backend: str = "vulkan", dit_gpu: str = "auto", factor: int = 2):
        """ESRGAN modeli varsa sd-cli -M upscale ile, yoksa yüksek kaliteli Lanczos 2x ile büyütür."""
        self._cancel_requested = False
        t_start = time.monotonic()
        if not src_image or not os.path.isfile(src_image):
            self.generation_finished.emit(False, "Büyütülecek kaynak görsel bulunamadı.")
            return

        out_dir = get_photo_output_dir()
        dst = out_dir / f"{Path(src_image).stem}_up{factor}x_{int(time.time())}.png"
        self.stage_changed.emit(1, "Upscaler")
        self.generation_progress.emit(15, "Görsel çözünürlüğü yükseltiliyor...")

        if upscale_model and os.path.isfile(upscale_model):
            bin_path, active_backend = self.resolve_binary(preferred_backend=backend, is_cmf=False)
            if bin_path.is_file():
                env = os.environ.copy()
                env["LD_LIBRARY_PATH"] = f"{bin_path.parent}:{env.get('LD_LIBRARY_PATH', '')}"
                dev = self._resolve_sd_device(active_backend, dit_gpu)
                cmd = [str(bin_path), "-M", "upscale", "--upscale-model", upscale_model, "-i", src_image, "-o", str(dst)]
                if dev:
                    cmd.extend(["--backend", dev])
                self.log_received.emit(f"[+] ESRGAN Upscaler başlatılıyor: {os.path.basename(upscale_model)}")
                rc, lines = self._run_process(cmd, env, str(bin_path.parent))
                if rc == 0 and dst.is_file():
                    elapsed = round(time.monotonic() - t_start, 1)
                    with Image.open(dst) as im:
                        rw, rh = im.size
                    self._emit_result(dst, f"Upscaled ({Path(src_image).stem})", "", upscale_model, rw, rh, 1, 1.0, -1, elapsed, active_backend)
                    self.stage_changed.emit(5, "Tamamlandı")
                    self.generation_progress.emit(100, f"✓ Upscale tamamlandı ({rw}x{rh} • {elapsed:.1f} sn)")
                    self.generation_finished.emit(True, f"✓ ESRGAN Upscale tamamlandı: {rw}x{rh}")
                    return
                detail = " | ".join(lines[-2:]) if lines else f"kod {rc}"
                self.generation_finished.emit(False, f"Upscale hatası: {detail}")
                return

        # ESRGAN seçili değilse keskinleştirilmiş 2x Lanczos yedek büyütme
        try:
            from PIL import ImageEnhance
            with Image.open(src_image) as im:
                nw, nh = im.width * factor, im.height * factor
                up = im.convert("RGB").resize((nw, nh), Image.Resampling.LANCZOS)
                up = ImageEnhance.Sharpness(up).enhance(1.18)
                up.save(dst, "PNG")
            elapsed = round(time.monotonic() - t_start, 1)
            self._emit_result(dst, f"Upscaled {factor}x ({Path(src_image).stem})", "", "Lanczos-2x", nw, nh, 1, 1.0, -1, elapsed, "CPU")
            self.stage_changed.emit(5, "Tamamlandı")
            self.generation_progress.emit(100, f"✓ {factor}x Büyütüldü ({nw}x{nh})")
            self.generation_finished.emit(True, f"✓ Görsel {factor}x büyütüldü ({nw}x{nh}). ESRGAN modeli seçerek yapay zeka upscale de yapabilirsiniz.")
        except Exception as e:
            self.generation_finished.emit(False, f"Upscale hatası: {e}")

    def _emit_result(self, dst: Path, prompt: str, neg: str, model_path: str, w: int, h: int, steps: int, cfg: float, seed: int, elapsed: float, backend: str):
        self.image_generated.emit({
            "id": f"img_{int(time.time() * 1000)}_{random.randint(10, 99)}",
            "title": dst.stem,
            "path": os.path.abspath(str(dst)),
            "prompt": prompt,
            "negative_prompt": neg,
            "model_name": os.path.basename(model_path),
            "backend": backend.upper(),
            "width": w,
            "height": h,
            "steps": steps,
            "cfg": cfg,
            "seed": seed,
            "elapsed_sec": elapsed,
            "created": int(time.time()),
        })
