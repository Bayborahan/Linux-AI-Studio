import os
import re
import json
from pathlib import Path
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.config_manager import ConfigManager

DEFAULT_PHOTO_OUTPUT_DIR = Path(os.path.expanduser("~/Pictures/LinuxAIStudio"))
PHOTO_LIBRARY_DB = Path(os.path.expanduser("~/.config/linux_ai_studio/photo_library.json"))


def get_photo_output_dir() -> Path:
    custom = ConfigManager().get("photo_output_dir", "")
    out = Path(custom) if custom else DEFAULT_PHOTO_OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    return out


# Her görsel model ailesinin resmi ideal parametreleri ve referans düzenleme modu
PHOTO_FAMILY_PRESETS = {
    "flux1_schnell": {
        "label": "FLUX.1 Schnell",
        "steps": 4, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.72, "min_vram_gb": 8,
    },
    "flux_kontext": {
        "label": "FLUX.1 Kontext (Edit)",
        "steps": 20, "cfg": 1.0, "guidance": 2.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "ref_image", "strength": 0.55, "min_vram_gb": 10,
    },
    "flux1_dev": {
        "label": "FLUX.1 Dev",
        "steps": 20, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.72, "min_vram_gb": 8,
    },
    "flux3_klein": {
        "label": "FLUX-3 Klein",
        "steps": 8, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "ref_image", "strength": 0.72, "min_vram_gb": 8,
    },
    "qwen_image_edit_turbo": {
        "label": "Qwen-Image-Edit (Turbo / Lightning)",
        "steps": 8, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "ref_image", "strength": 0.55, "min_vram_gb": 8,
    },
    "qwen_image_edit": {
        "label": "Qwen-Image-Edit (2509 / 2511)",
        "steps": 24, "cfg": 4.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "ref_image", "strength": 0.55, "min_vram_gb": 10,
    },
    "qwen_image_turbo": {
        "label": "Qwen-Image Turbo (T2I)",
        "steps": 8, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "qwen-image-2.1-turbo",
        "ref_mode": "init_img", "strength": 0.45, "min_vram_gb": 8,
    },
    "qwen_image": {
        "label": "Qwen-Image (T2I)",
        "steps": 24, "cfg": 4.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.45, "min_vram_gb": 10,
    },
    "z_image": {
        "label": "Z-Image",
        "steps": 12, "cfg": 1.0, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.72, "min_vram_gb": 6,
    },
    "sd35": {
        "label": "SD 3.5",
        "steps": 24, "cfg": 4.5, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.75, "min_vram_gb": 8,
    },
    "sdxl": {
        "label": "SDXL",
        "steps": 25, "cfg": 7.0, "guidance": 3.5,
        "sampler": "euler_a", "scheduler": "karras", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.75, "min_vram_gb": 6,
    },
    "sd15": {
        "label": "SD 1.5",
        "steps": 25, "cfg": 7.5, "guidance": 3.5,
        "sampler": "euler_a", "scheduler": "karras", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.75, "min_vram_gb": 4,
    },
    "cortiq": {
        "label": "Cortiq CMF",
        "steps": 16, "cfg": 3.5, "guidance": 3.5,
        "sampler": "euler", "scheduler": "auto", "sigmas": "",
        "ref_mode": "init_img", "strength": 0.75, "min_vram_gb": 6,
    },
}

# Ekran görüntülerindeki 4 kategorili stil çipleri + prompt katkıları
STYLE_CATEGORIES = [
    ("PHOTOGRAPHY", [
        ("Cinematic", "cinematic film still, dramatic lighting, shallow depth of field, 35mm anamorphic lens, rich color grading"),
        ("Photorealistic", "ultra photorealistic photograph, hyper-detailed skin and textures, natural studio light, 8k raw photo"),
        ("Macro", "extreme macro photography, intricate micro-details, razor sharp focus, creamy bokeh background"),
        ("Polaroid", "vintage polaroid instant film photograph, soft warm grain, nostalgic analog color cast, slight vignette"),
        ("Drone View", "aerial drone photography from high altitude, sweeping wide perspective, crisp natural landscape"),
    ]),
    ("ART & PAINTING", [
        ("Oil Painting", "classical oil painting on canvas, expressive visible brushstrokes, rich impasto texture, museum masterpiece"),
        ("Watercolor", "delicate watercolor painting, translucent washes, soft pigment bleeds on textured paper, artistic brushwork"),
        ("Sketch", "detailed graphite pencil sketch on textured sketchbook paper, fine cross-hatching and expressive line art"),
        ("Ink Illustration", "intricate black ink illustration, crisp pen linework, dramatic hatching, editorial graphic novel style"),
        ("Pop Art", "bold vibrant pop art illustration, halftone dots, high contrast comic colors, retro graphic poster style"),
    ]),
    ("DIGITAL & 3D", [
        ("3D Render", "octane 3d render, physically based materials, global illumination, ray-traced reflections, unreal engine 5 quality"),
        ("Cyberpunk", "cyberpunk aesthetic, neon-drenched rain streets, glowing holograms, high-tech dystopian atmosphere"),
        ("Vaporwave", "retro vaporwave aesthetic, pastel magenta and cyan glow, 80s synthwave horizon, dreamy surreal atmosphere"),
        ("Low Poly", "stylized low-poly 3d geometric artwork, crisp faceted surfaces, clean studio lighting, modern indie game art"),
        ("Pixel Art", "detailed 16-bit pixel art, crisp sprite shading, curated retro color palette, nostalgic game scene"),
        ("Anime", "high-budget anime key visual, cel-shaded lighting, vibrant expressive artwork, studio anime quality"),
    ]),
    ("FANTASY & SCI-FI", [
        ("Steampunk", "ornate steampunk world, polished brass gears, Victorian clockwork machinery, warm steam-lit atmosphere"),
        ("Dark Fantasy", "atmospheric dark fantasy art, gothic medieval architecture, ominous mystical glow, dramatic chiaroscuro"),
        ("Sci-Fi Space", "epic sci-fi space art, massive cosmic nebula, sleek futuristic spacecraft, awe-inspiring cinematic scale"),
    ]),
]

STYLE_PROMPT_MAP = {
    name: suffix for _, items in STYLE_CATEGORIES for name, suffix in items
}

ASPECT_RATIOS = [
    ("1:1",  [(512, 512), (768, 768), (1024, 1024), (1280, 1280), (1536, 1536)], (1024, 1024)),
    ("3:4",  [(576, 768), (768, 1024), (896, 1152), (1152, 1536)], (768, 1024)),
    ("4:3",  [(768, 576), (1024, 768), (1152, 896), (1536, 1152)], (1024, 768)),
    ("9:16", [(576, 1024), (720, 1280), (768, 1344), (1080, 1920)], (768, 1344)),
    ("16:9", [(1024, 576), (1280, 720), (1344, 768), (1920, 1080)], (1344, 768)),
]

_MAIN_MODEL_HINTS = (
    "flux", "qwen-image", "qwen_image", "z-image", "z_image", "sdxl", "sd3",
    "sd-3", "chroma", "pony", "illustrious", "juggernaut", "realvis", "dreamshaper", "pixart"
)
_LLM_ENC_HINTS = (
    "qwen3-vl", "qwen3vl", "qwen2.5-vl", "qwen_2.5_vl", "qwen2vl", "qwen3-4b", "qwen3-8b",
    "mistral", "llama", "llava", "gemma", "t5xxl", "t5-v1", "t5_xxl", "umt5"
)
_CLIP_HINTS = ("clip_l", "clip-l", "clip_g", "clip-g", "open_clip", "clip-vit")
_VAE_HINTS = ("vae", "ae.safetensors", "ae.gguf", "taesd", "tae")
_LORA_HINTS = ("lora", "lycoris", "dora", "adapter")
_UPSCALE_HINTS = ("esrgan", "realesrgan", "upscal", "4x-", "2x-", "swinir", "ultrasharp")


def detect_photo_preset_key(bundle_name: str, main_filename: str, fmt: str = "") -> str:
    blob = f"{bundle_name} {main_filename}".lower()
    if fmt.upper() == "CMF" or blob.endswith(".cmf"):
        return "cortiq"
    if "flux-3" in blob or "flux3" in blob or "flux_3" in blob or "klein" in blob:
        return "flux3_klein"
    if "kontext" in blob:
        return "flux_kontext"
    if "flux" in blob and "schnell" in blob:
        return "flux1_schnell"
    if "flux" in blob:
        return "flux1_dev"
    is_qwen_blob = ("qwen-image" in blob or "qwen_image" in blob or "qwenimage" in blob)
    is_qwen_edit_blob = is_qwen_blob and any(k in blob for k in ("edit", "2509", "2511"))
    if is_qwen_edit_blob and any(k in blob for k in ("turbo", "lightning", "4step", "8step")):
        return "qwen_image_edit_turbo"
    if is_qwen_edit_blob:
        return "qwen_image_edit"
    if is_qwen_blob and "turbo" in blob:
        return "qwen_image_turbo"
    if is_qwen_blob:
        return "qwen_image"
    if "z-image" in blob or "z_image" in blob:
        return "z_image"
    if "sd3" in blob or "sd-3" in blob or "stable-diffusion-3" in blob:
        return "sd35"
    if "sdxl" in blob or "pony" in blob or "illustrious" in blob:
        return "sdxl"
    if "sd1.5" in blob or "sd-1.5" in blob or "v1-5" in blob:
        return "sd15"
    return "flux1_dev"


def inspect_photo_bundle(bundle: dict) -> dict:
    """
    Bir Görsel Model klasöründeki tüm dosyaları kesin rollerine ayırır:
      - main_files     : Ana DiT / UNet / Checkpoint / CMF quantları (encoders/ altına yanlışlıkla konulanlar dahil!)
      - llm_enc_files  : Qwen-VL / T5-XXL / Mistral / Gemma metin kodlayıcıları (--llm / --t5xxl)
      - clip_l_files   : CLIP-L kodlayıcıları (--clip_l)
      - clip_g_files   : CLIP-G kodlayıcıları (--clip_g)
      - vae_files      : VAE / ae.safetensors (--vae)
      - lora_files     : LoRA eklentileri
      - upscale_files  : ESRGAN / Upscaler modelleri
    """
    files = list(bundle.get("files") or [])
    main_files, llm_enc_files, mmproj_files, clip_l_files, clip_g_files, vae_files, lora_files, upscale_files = [], [], [], [], [], [], [], []

    for fi in files:
        fn = fi.get("filename", "")
        low = fn.lower()
        rk = fi.get("role_key", "")
        dna = fi.get("header_dna") or {}
        if rk == "mmproj" or "mmproj" in low or dna.get("kind") == "mmproj":
            mmproj_files.append(fi)
            continue
        if rk == "prompt_upsampler" or re.search(r"(^|[-_.\s])pup([-_.\s.]|$)|prompt[-_]?upsampl", low):
            continue
        parent_low = Path(fi.get("path", "")).parent.name.lower()
        if rk == "config" or low.endswith((".json", ".txt", ".model", ".tiktoken", ".part")):
            continue

        # 1) İkili başlıktan (Binary Header DNA) doğrulanmış rol varsa dosya adına bakmadan kesin yerleştir!
        if dna.get("ok") and rk in ("main_dit", "cmf_all", "vlm_encoder", "t5", "clip_l", "clip_g", "vae", "lora", "upscaler", "clip_vision", "controlnet"):
            if rk in ("main_dit", "cmf_all"):
                main_files.append(fi)
            elif rk in ("vlm_encoder", "t5"):
                llm_enc_files.append(fi)
            elif rk == "clip_g":
                clip_g_files.append(fi)
            elif rk == "clip_l":
                clip_l_files.append(fi)
            elif rk == "vae":
                vae_files.append(fi)
            elif rk == "lora":
                lora_files.append(fi)
            elif rk == "upscaler":
                upscale_files.append(fi)
            continue

        # 2) Başlık okunamayan eski formatlar (.ckpt/.bin/.cmf) için ad tabanlı yedek sınıflandırma
        if rk == "upscaler" or any(k in low for k in _UPSCALE_HINTS) or parent_low in ("upscale", "upscaler", "esrgan"):
            upscale_files.append(fi)
        elif rk == "lora" or any(k in low for k in _LORA_HINTS) or parent_low in ("lora", "loras"):
            lora_files.append(fi)
        elif rk == "vae" or any(k in low for k in _VAE_HINTS) or parent_low in ("vae", "ae"):
            vae_files.append(fi)
        elif rk == "clip_g" or "clip_g" in low or "clip-g" in low or "open_clip" in low:
            clip_g_files.append(fi)
        elif rk == "clip_l" or any(k in low for k in _CLIP_HINTS) or low.startswith("clip"):
            clip_l_files.append(fi)
        elif rk in ("vlm_encoder", "t5") or any(k in low for k in _LLM_ENC_HINTS):
            llm_enc_files.append(fi)
        elif rk in ("main_dit", "cmf_all") or any(k in low for k in _MAIN_MODEL_HINTS) or fi.get("is_primary") or low.endswith(".cmf"):
            main_files.append(fi)
        elif parent_low.startswith(("encoder", "text_encoder")):
            llm_enc_files.append(fi)
        else:
            main_files.append(fi)

    # ASLA VAE / Encoder / mmproj / LoRA dosyasını sahte ana model yapma!
    for lst in (main_files, llm_enc_files, mmproj_files, clip_l_files, clip_g_files, vae_files, lora_files, upscale_files):
        lst.sort(key=lambda x: (0 if x.get("compatible", True) else 1, int(x.get("size_bytes") or 0), x.get("filename", "").lower()))

    has_main = bool(main_files)
    first_main = main_files[0] if main_files else {}
    preset_key = detect_photo_preset_key(bundle.get("name", ""), first_main.get("filename", ""), first_main.get("format", ""))
    preset = PHOTO_FAMILY_PRESETS.get(preset_key, PHOTO_FAMILY_PRESETS["flux1_dev"])
    missing = bundle.get("missing_components") or []

    return {
        "bundle_name": bundle.get("name", "Model"),
        "folder_path": bundle.get("folder_path", ""),
        "preset_key": preset_key,
        "family_label": preset["label"],
        "preset": dict(preset),
        "has_main_model": has_main,
        "is_companion_pack": bool(bundle.get("is_companion_pack", not has_main)),
        "companion_pack_label": bundle.get("companion_pack_label", ""),
        "main_files": main_files,
        "llm_enc_files": llm_enc_files,
        "mmproj_files": mmproj_files,
        "clip_l_files": clip_l_files,
        "clip_g_files": clip_g_files,
        "vae_files": vae_files,
        "lora_files": lora_files,
        "upscale_files": upscale_files,
        "is_ready": has_main and len(missing) == 0,
        "missing_count": len(missing) + (0 if has_main else 1),
        "bundle_raw": bundle,
    }


class PhotoLibraryStore:
    """Üretilen ve içe aktarılan görselleri metadata (prompt, neg, seed, model, boyut, filtreler) ile saklar."""
    def __init__(self):
        self.path = PHOTO_LIBRARY_DB
        self.items = []
        self.load()

    def load(self):
        self.items = []
        dirty = False
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for it in data:
                        if isinstance(it, dict) and os.path.isfile(it.get("path", "")):
                            self.items.append(it)
                        else:
                            dirty = True
            except Exception:
                self.items = []

        known = {os.path.abspath(x["path"]) for x in self.items if x.get("path")}
        out_dir = get_photo_output_dir()
        for fp in sorted(out_dir.glob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
            if fp.is_file() and fp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                ap = os.path.abspath(str(fp))
                if ap not in known:
                    self.items.append({
                        "id": f"img_{int(fp.stat().st_mtime * 1000)}_{len(self.items)}",
                        "title": fp.stem,
                        "path": ap,
                        "prompt": "",
                        "negative_prompt": "",
                        "model_name": "",
                        "width": 0,
                        "height": 0,
                        "steps": 0,
                        "cfg": 0.0,
                        "seed": -1,
                        "elapsed_sec": 0.0,
                        "created": int(fp.stat().st_mtime),
                    })
                    known.add(ap)
                    dirty = True

        self.items.sort(key=lambda x: int(x.get("created", 0)), reverse=True)
        if dirty:
            self.save()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.items, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def add_item(self, rec: dict):
        self.items = [x for x in self.items if os.path.abspath(x.get("path", "")) != os.path.abspath(rec.get("path", ""))]
        self.items.insert(0, rec)
        self.save()

    def remove_item(self, item_id: str, delete_file: bool = False):
        target = None
        for i, it in enumerate(self.items):
            if it.get("id") == item_id:
                target = self.items.pop(i)
                break
        if target and delete_file and target.get("path") and os.path.isfile(target["path"]):
            try:
                os.remove(target["path"])
            except Exception:
                pass
        self.save()


class PhotoAIPromptWorker(QThread):
    """Bellekteki yerel LLM ile görsel promptu yazar veya zenginleştirir."""
    result_ready = pyqtSignal(str, str)  # (prompt_text, err)

    def __init__(self, port: int, api_key: str, seed_text: str, styles: list, family_label: str, parent=None):
        super().__init__(parent)
        self.port = port
        self.api_key = api_key
        self.seed_text = seed_text
        self.styles = list(styles or [])
        self.family_label = family_label

    def run(self):
        url = "http:" + f"//127.0.0.1:{self.port}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        style_hint = f" Desired styles: {', '.join(self.styles)}." if self.styles else ""
        sys_p = (
            f"You are an expert visual prompt engineer crafting vivid English image generation prompts for {self.family_label} "
            "(FLUX / Qwen-Image / SDXL). Describe subject, composition, lighting, camera angle, lens, colors, and atmosphere "
            "in one rich natural-language paragraph. Output ONLY the English prompt with no quotes or commentary."
        )
        u_p = f"Idea / base prompt: {self.seed_text or 'mysterious ancient moonlit temple in misty pine mountains'}.{style_hint}"
        payload = {
            "model": "local",
            "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": u_p}],
            "temperature": 0.78,
            "max_tokens": 350,
            "stream": False,
        }
        try:
            sess = requests.Session()
            sess.trust_env = False
            r = sess.post(url, headers=headers, json=payload, timeout=90)
            if r.status_code != 200:
                self.result_ready.emit("", f"LLM HTTP {r.status_code}")
                return
            txt = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content", "")
            txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL).strip().strip('"')
            self.result_ready.emit(txt, "")
        except Exception as e:
            self.result_ready.emit("", str(e))


def resolve_photo_ref_capability(cfg: dict) -> dict:
    """
    Seçili görsel modelin ikili başlık (header_dna), dosya formatı, mimari preset ve
    mmproj durumunu harmanlayarak kesin referans görsel yeteneğini döndürür.
    """
    cfg = cfg or {}
    mpath = str(cfg.get("model_path") or "")
    mbase = os.path.basename(mpath).lower()
    bname = str(cfg.get("bundle_name") or "").lower()
    fmt = str(cfg.get("format") or "").upper()
    pkey = str(cfg.get("preset_key") or "").lower()
    flbl = str(cfg.get("family_label") or pkey or "Model")
    dna = cfg.get("header_dna") or {}
    dna_arch = str(dna.get("arch") or "").lower()
    dna_name = str(dna.get("general_name") or "").lower()
    has_mmproj = bool(cfg.get("has_mmproj", False))
    blob = f"{bname} {mbase} {dna_name} {dna_arch}"

    if not mpath:
        return {
            "mode": "none", "max_refs": 4, "ideal_refs": 4,
            "supports_ref": True, "needs_mmproj": False, "has_mmproj": False,
            "dna_tag": "", "label": flbl,
        }

    is_cmf = (fmt == "CMF") or mbase.endswith(".cmf")
    is_qwen_edit = pkey.startswith("qwen_image_edit") or (
        ("qwen" in blob) and any(k in blob for k in ("edit", "2509", "2511"))
    )
    is_flux_klein = (pkey == "flux3_klein") or (dna_arch in ("flux3_klein", "flux2", "flux_klein")) or any(
        k in blob for k in ("klein", "flux-3", "flux3", "flux_3", "flux-2", "flux2")
    )
    is_kontext = (pkey == "flux_kontext") or ("kontext" in blob)
    dna_tag = dna.get("summary") or (dna_arch.upper() if dna_arch else fmt)

    if is_cmf:
        if is_qwen_edit:
            return {
                "mode": "multi_ref", "max_refs": 4, "ideal_refs": 3,
                "supports_ref": True, "needs_mmproj": False, "has_mmproj": True,
                "dna_tag": dna_tag or "CMF Edit", "label": flbl,
            }
        return {
            "mode": "t2i_only", "max_refs": 0, "ideal_refs": 0,
            "supports_ref": False, "needs_mmproj": False, "has_mmproj": False,
            "dna_tag": dna_tag or "Cortiq CMF", "label": flbl,
        }

    if is_qwen_edit:
        return {
            "mode": "multi_ref", "max_refs": 4, "ideal_refs": 3,
            "supports_ref": True, "needs_mmproj": True, "has_mmproj": has_mmproj,
            "dna_tag": dna_tag, "label": flbl,
        }

    if is_flux_klein:
        return {
            "mode": "multi_ref", "max_refs": 4, "ideal_refs": 4,
            "supports_ref": True, "needs_mmproj": False, "has_mmproj": has_mmproj,
            "dna_tag": dna_tag, "label": flbl,
        }

    if is_kontext:
        return {
            "mode": "multi_ref", "max_refs": 2, "ideal_refs": 2,
            "supports_ref": True, "needs_mmproj": False, "has_mmproj": has_mmproj,
            "dna_tag": dna_tag, "label": flbl,
        }

    return {
        "mode": "single_img2img", "max_refs": 1, "ideal_refs": 1,
        "supports_ref": True, "needs_mmproj": False, "has_mmproj": has_mmproj,
        "dna_tag": dna_tag, "label": flbl,
    }
