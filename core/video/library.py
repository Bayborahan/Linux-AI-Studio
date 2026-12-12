import os
import re
import json
import shutil
import subprocess
from pathlib import Path
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.config_manager import ConfigManager

DEFAULT_VIDEO_OUTPUT_DIR = Path(os.path.expanduser("~/Videos/LinuxAIStudio"))
VIDEO_LIBRARY_DB = Path(os.path.expanduser("~/.config/linux_ai_studio/video_library.json"))
VIDEO_THUMBS_DIR = Path(os.path.expanduser("~/.config/linux_ai_studio/video_thumbs"))


def get_video_output_dir() -> Path:
    custom = ConfigManager().get("video_output_dir", "")
    out = Path(custom) if custom else DEFAULT_VIDEO_OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    return out


VIDEO_FAMILY_PRESETS = {
    "wan22": {
        "label": "Wan 2.2 (MoE)",
        "engine": "video_sd",
        "steps": 20, "cfg": 5.0, "flow_shift": 5.0, "fps": 16, "frames": 49,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 4, "min_vram_gb": 12,
    },
    "wan21": {
        "label": "Wan 2.1",
        "engine": "video_sd",
        "steps": 20, "cfg": 6.0, "flow_shift": 5.0, "fps": 16, "frames": 33,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 4, "min_vram_gb": 10,
    },
    "ltx": {
        "label": "LTX-Video / LTX-2",
        "engine": "video_ltx",
        "steps": 20, "cfg": 3.5, "flow_shift": 3.0, "fps": 24, "frames": 49,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 8, "min_vram_gb": 8,
    },
    "hunyuan_video": {
        "label": "HunyuanVideo",
        "engine": "video_sd",
        "steps": 20, "cfg": 6.0, "flow_shift": 7.0, "fps": 24, "frames": 49,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 4, "min_vram_gb": 12,
    },
    "minimax_h3": {
        "label": "MiniMax-H3",
        "engine": "video_sd",
        "steps": 20, "cfg": 5.0, "flow_shift": 3.0, "fps": 24, "frames": 49,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 4, "min_vram_gb": 12,
    },
    "cortiq": {
        "label": "Cortiq CMF",
        "engine": "cortiq",
        "steps": 16, "cfg": 4.0, "flow_shift": 3.0, "fps": 24, "frames": 33,
        "sampler": "euler", "moe_boundary": 0.875, "frame_step": 8, "min_vram_gb": 8,
    },
}

VIDEO_CAMERA_STYLES = [
    ("KAMERA HAREKETİ", [
        ("Slow Dolly In", "smooth slow dolly-in camera movement gradually approaching the subject"),
        ("Orbit Shot", "cinematic 360-degree orbital camera circling smoothly around the subject"),
        ("Drone Flyover", "sweeping high-altitude aerial drone flyover shot gliding over the scene"),
        ("Tracking Shot", "dynamic smooth tracking camera following the subject in motion"),
        ("Pan Left/Right", "steady horizontal cinematic camera pan revealing the wide environment"),
        ("Zoom Out", "dramatic slow pull-back zoom-out revealing the grand scale of the world"),
        ("Handheld", "authentic subtle handheld documentary camera motion with organic micro-shake"),
        ("Static Tripod", "locked-off static tripod camera with crisp environmental motion inside frame"),
    ]),
    ("SİNEMATİK ATMOSFER", [
        ("Cinematic Film", "35mm anamorphic cinema film, natural motion blur, rich filmic color grading, dramatic lighting"),
        ("Photorealistic", "ultra photorealistic live-action footage, realistic physics, natural lighting, sharp textures"),
        ("Slow Motion", "silky 120fps slow-motion capture, suspended particles, graceful fluid movement"),
        ("Timelapse", "dramatic hyperlapse timelapse with fast-moving clouds, shifting light and glowing trails"),
        ("Cyberpunk", "neon-lit rainy cyberpunk metropolis, glowing reflections, futuristic sci-fi atmosphere"),
        ("Dark Fantasy", "atmospheric gothic dark fantasy cinematography, volumetric fog, mystical ethereal lighting"),
        ("Anime", "fluid high-budget Japanese anime animation, expressive sakuga motion, vibrant cel-shaded lighting"),
        ("Sci-Fi Space", "epic deep-space sci-fi visual effects, cosmic nebula glow, cinematic IMAX scale"),
    ]),
]

VIDEO_STYLE_PROMPT_MAP = {
    name: suffix for _, items in VIDEO_CAMERA_STYLES for name, suffix in items
}

VIDEO_ASPECT_RATIOS = [
    ("16:9", [(640, 384), (832, 480), (960, 544), (1280, 720)], (832, 480)),
    ("9:16", [(384, 640), (480, 832), (544, 960), (720, 1280)], (480, 832)),
    ("1:1",  [(480, 480), (512, 512), (640, 640), (768, 768)],  (512, 512)),
    ("4:3",  [(512, 384), (640, 480), (768, 576), (960, 720)],  (640, 480)),
    ("3:4",  [(384, 512), (480, 640), (576, 768), (720, 960)],  (480, 640)),
]

_MAIN_VID_HINTS = ("wan2", "wan-2", "wan_2", "ltx", "hunyuan", "cogvideo", "minimax", "mochi", "skyreels", "cosmos")
_HIGH_NOISE_HINTS = ("high_noise", "high-noise", "highnoise", "hn_")
_T5_LLM_HINTS = ("umt5", "t5xxl", "t5-v1", "t5_xxl", "t5", "llava", "llama", "gemma", "qwen")
_CLIP_V_HINTS = ("clip_vision", "clip-vision", "siglip")
_CLIP_L_HINTS = ("clip_l", "clip-l")
_AUDIO_VAE_HINTS = ("audio_vae", "audio-vae", "audiovae")
_AUDIO_ENC_HINTS = ("wav2vec", "audio_encoder", "audio-encoder")
_VAE_HINTS = ("vae",)
_LORA_HINTS = ("lora", "lycoris", "dora", "lightx2v", "causvid", "accel", "turbo_lora")


def detect_video_preset_key(bundle_name: str, main_filename: str, fmt: str = "") -> str:
    blob = f"{bundle_name} {main_filename}".lower()
    if fmt.upper() == "CMF" or blob.endswith(".cmf"):
        return "cortiq"
    if "wan2.2" in blob or "wan-2.2" in blob or "wan_2.2" in blob:
        return "wan22"
    if "wan" in blob:
        return "wan21"
    if "ltx" in blob:
        return "ltx"
    if "hunyuan" in blob:
        return "hunyuan_video"
    if "minimax" in blob or "h3" in blob:
        return "minimax_h3"
    return "wan21"


def inspect_video_bundle(bundle: dict) -> dict:
    """Video model klasöründeki dosyaları kesin rollerine ayırır (Wan 2.2 High/Low Noise MoE dahil)."""
    files = list(bundle.get("files") or [])
    main_files, high_noise_files, text_enc_files, vae_files = [], [], [], []
    clip_vis_files, clip_l_files, audio_vae_files, audio_enc_files, lora_files = [], [], [], [], []

    for fi in files:
        fn = fi.get("filename", "")
        low = fn.lower()
        rk = fi.get("role_key", "")
        parent_low = Path(fi.get("path", "")).parent.name.lower()
        if rk == "config" or low.endswith((".json", ".txt", ".model", ".tiktoken", ".part")):
            continue
        if rk == "mmproj" or "mmproj" in low or rk == "prompt_upsampler":
            continue

        if rk == "lora" or any(k in low for k in _LORA_HINTS) or parent_low in ("lora", "loras"):
            lora_files.append(fi)
        elif any(k in low for k in _AUDIO_VAE_HINTS):
            audio_vae_files.append(fi)
        elif any(k in low for k in _AUDIO_ENC_HINTS):
            audio_enc_files.append(fi)
        elif rk == "clip_vision" or any(k in low for k in _CLIP_V_HINTS) or parent_low == "clip_vision":
            clip_vis_files.append(fi)
        elif any(k in low for k in _CLIP_L_HINTS):
            clip_l_files.append(fi)
        elif rk == "vae" or any(k in low for k in _VAE_HINTS) or parent_low in ("vae", "ae"):
            vae_files.append(fi)
        elif any(k in low for k in _HIGH_NOISE_HINTS) or parent_low in ("high_noise", "highnoise"):
            high_noise_files.append(fi)
        elif rk in ("t5", "vlm_encoder") or (any(k in low for k in _T5_LLM_HINTS) and not any(m in low for m in _MAIN_VID_HINTS)):
            text_enc_files.append(fi)
        elif any(k in low for k in _MAIN_VID_HINTS) or fi.get("is_primary") or low.endswith(".cmf"):
            main_files.append(fi)
        elif parent_low.startswith(("encoder", "text_encoder")):
            text_enc_files.append(fi)
        else:
            main_files.append(fi)

    if not main_files and high_noise_files:
        main_files = list(high_noise_files)

    # ASLA VAE / Encoder / mmproj / LoRA dosyasını sahte ana video modeli yapma!
    for lst in (main_files, high_noise_files, text_enc_files, vae_files, clip_vis_files, clip_l_files, audio_vae_files, audio_enc_files, lora_files):
        lst.sort(key=lambda x: (0 if x.get("compatible", True) else 1, int(x.get("size_bytes") or 0), x.get("filename", "").lower()))

    has_main = bool(main_files)
    first_m = main_files[0] if main_files else {}
    pkey = detect_video_preset_key(bundle.get("name", ""), first_m.get("filename", ""), first_m.get("format", ""))
    preset = VIDEO_FAMILY_PRESETS.get(pkey, VIDEO_FAMILY_PRESETS["wan21"])
    missing = bundle.get("missing_components") or []

    return {
        "bundle_name": bundle.get("name", "Video Model"),
        "folder_path": bundle.get("folder_path", ""),
        "preset_key": pkey,
        "family_label": preset["label"],
        "preset": dict(preset),
        "has_main_model": has_main,
        "is_companion_pack": bool(bundle.get("is_companion_pack", not has_main)),
        "companion_pack_label": bundle.get("companion_pack_label", ""),
        "main_files": main_files,
        "high_noise_files": high_noise_files,
        "text_enc_files": text_enc_files,
        "vae_files": vae_files,
        "clip_vis_files": clip_vis_files,
        "clip_l_files": clip_l_files,
        "audio_vae_files": audio_vae_files,
        "audio_enc_files": audio_enc_files,
        "lora_files": lora_files,
        "is_ready": has_main and len(missing) == 0,
        "missing_count": len(missing) + (0 if has_main else 1),
        "bundle_raw": bundle,
    }


def extract_video_metadata_and_thumb(video_path: str) -> tuple:
    """ffmpeg / ffprobe ile video çözünürlüğü, süresi, FPS ve kapak görselini (thumbnail) çıkarır."""
    w, h, fps, dur = 0, 0, 24.0, 0.0
    thumb_path = ""
    if not video_path or not os.path.isfile(video_path):
        return w, h, fps, dur, thumb_path

    if shutil.which("ffprobe"):
        try:
            out = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height,r_frame_rate,duration:format=duration",
                 "-of", "json", video_path],
                stderr=subprocess.DEVNULL, text=True, timeout=8
            )
            data = json.loads(out)
            st = (data.get("streams") or [{}])[0]
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            rfr = str(st.get("r_frame_rate") or "24/1")
            if "/" in rfr:
                a, b = rfr.split("/", 1)
                if float(b) > 0:
                    fps = round(float(a) / float(b), 2)
            dur = float(st.get("duration") or (data.get("format") or {}).get("duration") or 0.0)
        except Exception:
            pass

    if shutil.which("ffmpeg"):
        try:
            VIDEO_THUMBS_DIR.mkdir(parents=True, exist_ok=True)
            t_file = VIDEO_THUMBS_DIR / f"{Path(video_path).stem}_{abs(hash(video_path)) % 100000}.jpg"
            if not t_file.is_file():
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vframes", "1", "-vf", "scale=240:-1", str(t_file)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10
                )
            if t_file.is_file():
                thumb_path = str(t_file)
        except Exception:
            pass

    return w, h, fps, round(dur, 2), thumb_path


def export_video_format(src_path: str, dst_path: str, target_fmt: str) -> tuple:
    """Videoyu MP4 (H.264), WebM (VP9), Animated WebP veya yüksek kaliteli GIF olarak dışa aktarır."""
    if not src_path or not os.path.isfile(src_path):
        return False, "Kaynak video dosyası bulunamadı."
    fmt = target_fmt.lower().strip().lstrip(".")
    if Path(src_path).suffix.lower().lstrip(".") == fmt:
        try:
            shutil.copy2(src_path, dst_path)
            return True, f"✓ {fmt.upper()} olarak kaydedildi: {Path(dst_path).name}"
        except Exception as e:
            return False, str(e)

    ff = shutil.which("ffmpeg")
    if not ff:
        return False, "Format dönüşümü için 'ffmpeg' kurulu olmalıdır."

    cmd = [ff, "-y", "-v", "error", "-i", src_path]
    if fmt == "mp4":
        cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-c:a", "aac", "-b:a", "192k"])
    elif fmt == "webm":
        cmd.extend(["-c:v", "libvpx-vp9", "-crf", "26", "-b:v", "0", "-c:a", "libopus"])
    elif fmt == "gif":
        cmd.extend(["-vf", "fps=15,scale=640:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"])
    elif fmt == "webp":
        cmd.extend(["-vcodec", "libwebp", "-loop", "0", "-q:v", "80"])
    cmd.append(dst_path)

    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
        if proc.returncode == 0 and os.path.isfile(dst_path):
            return True, f"✓ {fmt.upper()} olarak dışa aktarıldı: {Path(dst_path).name}"
        return False, f"ffmpeg hatası: {(proc.stderr or '').strip()[:200]}"
    except Exception as e:
        return False, str(e)


class VideoLibraryStore:
    """Üretilen ve içe aktarılan videoları metadata + thumbnail ile saklar."""
    def __init__(self):
        self.path = VIDEO_LIBRARY_DB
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
                            if not it.get("thumb_path") or not os.path.isfile(it.get("thumb_path", "")):
                                w, h, fps, dur, tp = extract_video_metadata_and_thumb(it["path"])
                                it["thumb_path"] = tp
                                if w > 0:
                                    it["width"], it["height"] = w, h
                                if dur > 0:
                                    it["duration_sec"] = dur
                                dirty = True
                            self.items.append(it)
                        else:
                            dirty = True
            except Exception:
                self.items = []

        known = {os.path.abspath(x["path"]) for x in self.items if x.get("path")}
        out_dir = get_video_output_dir()
        for fp in sorted(out_dir.glob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
            if fp.is_file() and fp.suffix.lower() in (".mp4", ".webm", ".mkv", ".avi", ".webp", ".gif"):
                ap = os.path.abspath(str(fp))
                if ap not in known:
                    w, h, fps, dur, tp = extract_video_metadata_and_thumb(ap)
                    self.items.append({
                        "id": f"vid_{int(fp.stat().st_mtime * 1000)}_{len(self.items)}",
                        "title": fp.stem,
                        "path": ap,
                        "thumb_path": tp,
                        "prompt": "",
                        "negative_prompt": "",
                        "model_name": "",
                        "engine": "local",
                        "width": w, "height": h, "fps": fps, "frames": 0,
                        "duration_sec": dur, "elapsed_sec": 0.0, "seed": -1,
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


class VideoAIPromptWorker(QThread):
    """Yerel LLM ile sinematik video istemi (kamera hareketi + sahne dinamiği + ışık) yazar."""
    result_ready = pyqtSignal(str, str)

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
        st_hint = f" Camera & visual style: {', '.join(self.styles)}." if self.styles else ""
        sys_p = (
            f"You are an expert cinematography director writing vivid English video generation prompts for {self.family_label} "
            "(Wan 2.2 / LTX-2 / HunyuanVideo). Describe subject motion, camera trajectory, environmental dynamics, lighting, "
            "and atmosphere in one cohesive paragraph. Output ONLY the English prompt without quotes or commentary."
        )
        u_p = f"Scene idea: {self.seed_text or 'lone traveler walking across misty volcanic highlands at twilight'}.{st_hint}"
        payload = {
            "model": "local",
            "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": u_p}],
            "temperature": 0.78,
            "max_tokens": 350,
            "stream": False,
        }
        try:
            sess = requests.Session(); sess.trust_env = False
            r = sess.post(url, headers=headers, json=payload, timeout=90)
            if r.status_code != 200:
                self.result_ready.emit("", f"LLM HTTP {r.status_code}")
                return
            txt = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content", "")
            txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL).strip().strip('"')
            self.result_ready.emit(txt, "")
        except Exception as e:
            self.result_ready.emit("", str(e))
