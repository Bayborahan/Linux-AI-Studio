"""
Linux AI Studio — Chat-to-Studio Akıllı Orkestratör (Photo / Music / Video)
Sohbetteki dil modelinin kurulu yerel modelleri inceleyip en uygun modeli ve
parametreleri seçerek arka planda Görsel, Müzik ve Video üretmesini sağlar.
VRAM denetimi ve kullanıcı onay akışı ile düşük bellekli sistemleri korur.
"""
import json
import os
import re
from pathlib import Path
from typing import Optional

from core.config_manager import ConfigManager
from core.hardware_detector import HardwareDetector, read_drm_vram_used_gb
from core.i18n import i18n
from core.model_scanner import ModelScanner
from core.music.library import inspect_music_bundle
from core.music.prompt_adapter import ENGINE_CAPABILITIES
from core.photo.library import (
    PHOTO_FAMILY_PRESETS,
    STYLE_PROMPT_MAP,
    detect_photo_preset_key,
    inspect_photo_bundle,
)
from core.video.library import (
    VIDEO_ASPECT_RATIOS,
    VIDEO_FAMILY_PRESETS,
    VIDEO_STYLE_PROMPT_MAP,
    inspect_video_bundle,
)


# OpenAI-uyumlu native tool tanımları (ChatView'da run_terminal ile birleştirilir)
STUDIO_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_studio_models",
            "description": (
                "List locally installed image (photo), music, and video AI models in Linux AI Studio, "
                "including their capabilities, quants, readiness, and recommended settings. "
                "Call this first when the user asks to generate media or asks what studio models are available."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["all", "photo", "music", "video"],
                        "description": "Which studio category to inspect (default: 'all').",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": (
                "Generate or edit an image using Linux AI Studio's local Photo Studio engine (sd.cpp / Cortiq). "
                "Prepares a rich English visual prompt, picks the best installed model (T2I or Edit/Ref), "
                "sets ideal dimensions/steps/CFG, asks user confirmation with VRAM check, and displays the "
                "result both inline in Chat and in Photo Studio."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Detailed English visual prompt describing subject, composition, lighting, mood, and camera/art style.",
                    },
                    "negative_prompt": {
                        "type": "string",
                        "description": "Optional things to exclude (e.g. 'blurry, watermark, deformed').",
                    },
                    "style": {
                        "type": "string",
                        "description": "Optional style preset name (e.g. 'Cinematic', 'Photorealistic', 'Anime', 'Cyberpunk', 'Oil Painting', '3D Render').",
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "enum": ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"],
                        "description": "Desired aspect ratio (default: '1:1').",
                    },
                    "width": {
                        "type": "integer",
                        "description": "Optional explicit width in pixels (multiple of 64). Leave 0 to derive from aspect_ratio.",
                    },
                    "height": {
                        "type": "integer",
                        "description": "Optional explicit height in pixels (multiple of 64). Leave 0 to derive from aspect_ratio.",
                    },
                    "model_hint": {
                        "type": "string",
                        "description": "Optional preferred model or bundle name substring from list_studio_models (leave empty for auto-best).",
                    },
                    "ref_image": {
                        "type": "string",
                        "description": "Optional local image path to edit/reference (for image editing or style transfer).",
                    },
                    "steps": {
                        "type": "integer",
                        "description": "Optional inference steps (0 = use model's official ideal steps).",
                    },
                    "cfg": {
                        "type": "number",
                        "description": "Optional CFG scale (0 = use model's official ideal CFG).",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "Optional seed (-1 = random).",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_music",
            "description": (
                "Generate a full music track using Linux AI Studio's local Music Studio engine "
                "(ACE-Step 1.5, HeartMuLa, MiniMax Music 3, YuE 2, LeVo 2, Cortiq). "
                "Picks the best installed music model, compiles style/lyrics/BPM/key/duration, "
                "asks user confirmation with VRAM check, and displays an inline playable audio card in Chat and Music Studio."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "English music style/genre/instrument/mood description (e.g. 'uplifting 90s synthwave, 118 bpm, analog bass, warm pads, nostalgic').",
                    },
                    "lyrics": {
                        "type": "string",
                        "description": "Optional structured song lyrics with tags like [Intro], [Verse], [Chorus]. Leave empty for instrumental.",
                    },
                    "duration": {
                        "type": "integer",
                        "description": "Target track duration in seconds (e.g. 30, 60, 90, 120, 180). 0 = auto.",
                    },
                    "vocal_mode": {
                        "type": "string",
                        "enum": ["auto", "instrumental", "vocal_fx", "female", "male", "duet", "choir"],
                        "description": "Vocal mode (default: 'auto').",
                    },
                    "bpm": {
                        "type": "integer",
                        "description": "Optional tempo in BPM (0 = auto).",
                    },
                    "musical_key": {
                        "type": "string",
                        "description": "Optional musical key (e.g. 'C Major', 'A Minor', or 'Auto').",
                    },
                    "model_hint": {
                        "type": "string",
                        "description": "Optional preferred music model/engine name substring (leave empty for auto-best).",
                    },
                    "ref_audio": {
                        "type": "string",
                        "description": "Optional local reference audio file path for cover/style/extend.",
                    },
                    "ref_mode": {
                        "type": "string",
                        "enum": ["cover", "style", "extend", "repaint"],
                        "description": "Reference audio mode when ref_audio is provided.",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "Optional seed (-1 = random).",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video",
            "description": (
                "Generate a video clip using Linux AI Studio's local Video Studio engine "
                "(sd.cpp Video / Wan 2.1 / Wan 2.2 / LTX-2 / HunyuanVideo / Cortiq). "
                "Supports Text-to-Video (t2v) and Image-to-Video (i2v using a previously generated or attached image). "
                "Asks user confirmation with VRAM check and previews the video inline in Chat and Video Studio."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Detailed English scene, subject motion, camera trajectory, and lighting prompt.",
                    },
                    "negative_prompt": {
                        "type": "string",
                        "description": "Optional negative prompt (e.g. 'static, flickering, blurry, distorted').",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["t2v", "i2v"],
                        "description": "Video mode: 't2v' (text-to-video) or 'i2v' (image-to-video when init_image is given).",
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "enum": ["16:9", "9:16", "1:1", "4:3", "3:4"],
                        "description": "Video aspect ratio (default: '16:9').",
                    },
                    "width": {
                        "type": "integer",
                        "description": "Optional explicit width (0 = derive from aspect_ratio).",
                    },
                    "height": {
                        "type": "integer",
                        "description": "Optional explicit height (0 = derive from aspect_ratio).",
                    },
                    "duration": {
                        "type": "integer",
                        "description": "Desired clip duration in seconds (2 to 5, default: 3).",
                    },
                    "style": {
                        "type": "string",
                        "description": "Optional camera motion or cinematic style (e.g. 'Slow Dolly In', 'Drone Flyover', 'Cinematic Film', 'Cyberpunk').",
                    },
                    "model_hint": {
                        "type": "string",
                        "description": "Optional preferred video model name substring (leave empty for auto-best).",
                    },
                    "init_image": {
                        "type": "string",
                        "description": "Optional start frame image path for i2v mode.",
                    },
                    "steps": {
                        "type": "integer",
                        "description": "Optional inference steps (0 = use model ideal).",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "Optional seed (-1 = random).",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
]

STUDIO_TOOL_NAMES = {t["function"]["name"] for t in STUDIO_AGENT_TOOLS}

PHOTO_ASPECT_DIMS = {
    "1:1": (1024, 1024),
    "16:9": (1280, 704),
    "9:16": (704, 1280),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
    "3:2": (1216, 832),
    "2:3": (832, 1216),
    "21:9": (1344, 576),
}

_PHOTO_FAMILY_PRIORITY = {
    "qwen_image": 92,
    "qwen_image_turbo": 90,
    "flux1_dev": 88,
    "flux3_klein": 86,
    "z_image": 84,
    "flux1_schnell": 82,
    "sd35": 78,
    "sdxl": 74,
    "qwen_image_edit_turbo": 72,
    "qwen_image_edit": 70,
    "flux_kontext": 70,
    "cortiq": 68,
    "sd15": 55,
}

_PHOTO_EDIT_FAMILIES = {"qwen_image_edit", "qwen_image_edit_turbo", "flux_kontext", "flux3_klein"}

_MUSIC_ENGINE_PRIORITY = {
    "ace_music": 98,
    "ace_step": 95,
    "heartmula": 88,
    "minimax_music": 84,
    "yue2": 80,
    "levo2": 75,
    "cortiq": 68,
}

_VIDEO_FAMILY_PRIORITY = {
    "wan22": 95,
    "wan21": 88,
    "ltx": 86,
    "hunyuan_video": 82,
    "minimax_h3": 80,
    "cortiq": 70,
}


def _align_dim(val: int, step: int = 64, lo: int = 256, hi: int = 2048) -> int:
    v = max(lo, min(hi, int(val)))
    return max(lo, int(round(v / float(step))) * step)


def _pick_balanced_quant(files: list, prefer_mid: bool = True) -> dict:
    """Bir model paketindeki birden çok quant içinden en dengeli (Q4_K_M/Q5_K_M/Q6_K/Q8_0/FP8) dosyayı seçer."""
    if not files:
        return {}
    if len(files) == 1:
        return files[0]

    def _score(fi: dict) -> tuple:
        fn = (fi.get("filename") or "").lower()
        q = (fi.get("quant") or "").upper()
        sz = int(fi.get("size_bytes") or 0)
        sc = 0
        if "mulacover" in fn:
            sc -= 25
        if any(k in fn for k in ("q4_k_m", "q4_k_xl", "q5_k_m", "q6_k", "q8_0", "fp8")):
            sc += 40
        elif any(k in fn for k in ("q4_k", "q4_0", "q5_k", "bf16", "f16", "fp16")):
            sc += 28
        elif any(k in fn for k in ("q3_", "iq4")):
            sc += 18
        elif any(k in fn for k in ("q2_", "iq2", "iq1")):
            sc += 5
        if q in ("Q4_K_M", "Q5_K_M", "Q6_K", "Q8_0", "FP8"):
            sc += 10
        if prefer_mid:
            # Aşırı dev (>25GB) F32/BF16 dosyaları orta boy quantların arkasına at
            if sz > 24 * (1024 ** 3):
                sc -= 15
        return (sc, -sz)

    return max(files, key=_score)


def _match_style_name(style_raw: str, style_map: dict) -> list:
    """Kullanıcının/LLM'in verdiği stil adlarını mevcut stil haritasıyla esnek eşler."""
    if not style_raw:
        return []
    parts = [p.strip() for p in re.split(r"[,;/]+", str(style_raw)) if p.strip()]
    matched = []
    lower_map = {k.lower(): k for k in style_map}
    for p in parts:
        pl = p.lower()
        if pl in lower_map:
            matched.append(lower_map[pl])
            continue
        for kl, orig in lower_map.items():
            if pl in kl or kl in pl:
                matched.append(orig)
                break
    return list(dict.fromkeys(matched))[:3]


def _estimate_bundle_vram_gb(selected_files: list, min_vram_gb: float = 4.0) -> float:
    """Seçili ana ağırlık + eşlikçi dosyaların toplam boyutundan yaklaşık VRAM ihtiyacını (GB) hesaplar."""
    total_bytes = 0
    for f in selected_files:
        if not f:
            continue
        if isinstance(f, dict):
            total_bytes += int(f.get("size_bytes") or 0)
        elif isinstance(f, str) and os.path.isfile(f):
            try:
                total_bytes += os.path.getsize(f)
            except OSError:
                pass
    size_gb = total_bytes / (1024 ** 3)
    # Ağırlıkların ~1.15x aktivasyon/KV/VAE payı
    est = max(float(min_vram_gb or 4.0), round(size_gb * 1.15 + 0.8, 1))
    return round(est, 1)


def _probe_gpu_vram(category: str, hw_alloc: dict) -> dict:
    """Hedef kategorinin atandığı GPU'nun toplam/kullanılan/boş VRAM bilgisini okur."""
    info = {
        "backend": "vulkan",
        "gpu_name": "GPU",
        "total_gb": 0.0,
        "used_gb": 0.0,
        "free_gb": 0.0,
        "gpu_index": 0,
        "is_cpu_only": False,
    }
    try:
        profile = HardwareDetector.build_runtime_profile(category, hw_alloc or {})
        info["backend"] = profile.get("backend") or "vulkan"
        primary = (profile.get("resolved") or {}).get("primary") or {}
        info["gpu_name"] = primary.get("name") or "GPU"
        if info["backend"] == "cpu" or primary.get("mode") == "cpu":
            info["is_cpu_only"] = True
            return info
        gpus = HardwareDetector.get_gpu_details()
        if gpus:
            p_key = (profile.get("resolved") or {}).get("primary_key") or "auto"
            idx = 0
            if isinstance(p_key, str) and p_key.startswith("gpu_"):
                try:
                    idx = int(p_key.split("_", 1)[1])
                except Exception:
                    idx = 0
            idx = max(0, min(len(gpus) - 1, idx))
            g = gpus[idx]
            total_gb = float(g.get("effective_vram_gb") or g.get("vram_gb") or 0.0)
            used_gb = float(read_drm_vram_used_gb(g.get("drm_card", ""), is_igpu=bool(g.get("is_igpu"))) or 0.0)
            info["gpu_index"] = idx
            info["gpu_name"] = g.get("name") or info["gpu_name"]
            info["total_gb"] = round(total_gb, 1)
            info["used_gb"] = round(used_gb, 1)
            info["free_gb"] = round(max(0.0, total_gb - used_gb), 1)
    except Exception:
        pass
    return info


_STUDIO_TOOL_TO_CAT = {
    "generate_image": "photo",
    "create_image": "photo",
    "draw_image": "photo",
    "generate_music": "music",
    "create_music": "music",
    "compose_music": "music",
    "generate_video": "video",
    "create_video": "video",
    "list_studio_models": "list",
}


def _extract_studio_call_from_obj(obj) -> Optional[dict]:
    """Bir JSON nesnesinden (tool_name/name/tool/function + params/arguments/parameters/args) stüdyo çağrısı ayıklar."""
    if not isinstance(obj, dict):
        return None
    fn_block = obj.get("function") if isinstance(obj.get("function"), dict) else None
    raw_name = (
        obj.get("tool_name")
        or obj.get("name")
        or obj.get("tool")
        or obj.get("action")
        or (fn_block.get("name") if fn_block else "")
        or ""
    )
    name = str(raw_name).strip().lower()
    if name not in _STUDIO_TOOL_TO_CAT:
        return None

    cat = _STUDIO_TOOL_TO_CAT[name]
    canon_tool = (
        "list_studio_models" if cat == "list"
        else ("generate_image" if cat == "photo" else ("generate_music" if cat == "music" else "generate_video"))
    )

    raw_args = None
    for k in ("params", "arguments", "parameters", "args", "input"):
        if k in obj and obj[k] is not None:
            raw_args = obj[k]
            break
    if raw_args is None and fn_block:
        for k in ("arguments", "parameters", "params"):
            if k in fn_block and fn_block[k] is not None:
                raw_args = fn_block[k]
                break

    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            raw_args = {}
    if not isinstance(raw_args, dict):
        # Düz üst seviye anahtarlar (ör. {"tool_name": "generate_image", "prompt": "...", "aspect_ratio": "16:9"})
        skip = {"tool_name", "name", "tool", "action", "function", "type", "id"}
        raw_args = {k: v for k, v in obj.items() if k not in skip}

    if cat != "list" and not str(raw_args.get("prompt") or "").strip():
        return None
    return {"tool_name": canon_tool, "category": cat, "args": dict(raw_args)}


def _try_parse_json_relaxed(raw: str):
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass

    # Gemma-4 özel metin sınırlandırıcılarını (<|">...<|"> veya <|"... "|>) geçerli JSON dizelerine çevir
    s_norm = re.sub(
        r'<\|">(.*?)<\|">',
        lambda m: json.dumps(m.group(1), ensure_ascii=False),
        s,
        flags=re.DOTALL,
    )
    s_norm = re.sub(
        r'<\|"(.*?)"\|>',
        lambda m: json.dumps(m.group(1), ensure_ascii=False),
        s_norm,
        flags=re.DOTALL,
    )
    try:
        return json.loads(s_norm)
    except Exception:
        pass

    # Çift tırnaklı dizeleri geçici yer tutuculara alarak içlerindeki ':' / ',' karakterlerini koru
    placeholders = []

    def _stash_str(m):
        placeholders.append(m.group(0))
        return f'"__LAS_STR_{len(placeholders) - 1}__"'

    masked = re.sub(r'"(?:\\.|[^"\\])*"', _stash_str, s_norm, flags=re.DOTALL)
    # Tırnaksız anahtarları tırnakla (ör. {aspect_ratio:..., prompt:...})
    masked = re.sub(r'([{,]\s*)([a-zA-Z_][a-zA-Z0-9_]*)\s*:', r'\1"\2":', masked)
    # Python tarzı True/False/None ve sondaki fazla virgülleri temizle
    masked = re.sub(r'\bTrue\b', 'true', masked)
    masked = re.sub(r'\bFalse\b', 'false', masked)
    masked = re.sub(r'\bNone\b', 'null', masked)
    masked = re.sub(r',\s*([}\]])', r'\1', masked)

    def _restore_str(m):
        idx = int(m.group(1))
        return placeholders[idx] if 0 <= idx < len(placeholders) else m.group(0)

    restored = re.sub(r'"__LAS_STR_(\d+)__"', _restore_str, masked)
    try:
        return json.loads(restored)
    except Exception:
        return None


def _extract_balanced_brace_block(text: str, open_idx: int) -> Optional[str]:
    """open_idx konumundaki '{' karakterinden eşleşen '}' kapanışına kadar bloğu çıkarır."""
    if open_idx < 0 or open_idx >= len(text) or text[open_idx] != "{":
        return None
    depth = 0
    in_str = False
    esc = False
    i = open_idx
    n = len(text)
    while i < n:
        # Gemma-4 <|">...<|"> dize bloğunu tek parça atla
        if not in_str and text.startswith('<|">', i):
            end_tok = text.find('<|">', i + 4)
            if end_tok != -1:
                i = end_tok + 4
                continue
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[open_idx:i + 1]
        i += 1
    return None


def parse_fallback_studio_requests(text: str) -> list:
    """
    Native tool_calls üretmek yerine metin içine yazan küçük/yerel modellerin
    stüdyo çağrılarını yakalar:
      1) [GEN_PHOTO]...[/GEN_PHOTO], [GEN_MUSIC]...[/GEN_MUSIC], [GEN_VIDEO]...[/GEN_VIDEO]
      2) ```json / ```tool_call / ``` bloklarındaki {"tool_name": "generate_image", "params": {...}} vb.
      3) <tool_call>...</tool_call> ve <|call>...<call|> etiketleri (JSON veya Gemma-4 generate_image{...})
      4) Gemma/yerel metin biçimi: call:generate_image{...}, generate_image{...}, generate_image({...})
    """
    results = []
    seen_keys = set()
    if not text:
        return results

    def _add(item: Optional[dict]):
        if not item:
            return
        sig = (item["tool_name"], json.dumps(item.get("args") or {}, sort_keys=True, ensure_ascii=False))
        if sig not in seen_keys:
            seen_keys.add(sig)
            results.append(item)

    def _parse_call_snippet(snippet: str):
        s = (snippet or "").strip()
        if not s:
            return
        # Doğrudan JSON objesi veya listesi dene
        obj = _try_parse_json_relaxed(s)
        if isinstance(obj, dict):
            _add(_extract_studio_call_from_obj(obj))
            return
        if isinstance(obj, list):
            for el in obj:
                _add(_extract_studio_call_from_obj(el))
            return
        # İçinde (call:)?<tool_name>({...}) veya (call:)?<tool_name>{...} biçimi var mı?
        m = re.match(
            r'^(?:call\s*:\s*)?(list_studio_models|generate_image|create_image|draw_image|generate_music|create_music|compose_music|generate_video|create_video)\s*\(?\s*(\{.*\})\s*\)?$',
            s,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if m:
            tname = m.group(1).lower()
            body = _try_parse_json_relaxed(m.group(2))
            if isinstance(body, dict):
                _add(_extract_studio_call_from_obj({"tool_name": tname, "params": body}))

    # 1) [GEN_PHOTO] / [GEN_MUSIC] / [GEN_VIDEO] etiketleri
    tag_map = (
        ("GEN_PHOTO", "generate_image", "photo"),
        ("GEN_MUSIC", "generate_music", "music"),
        ("GEN_VIDEO", "generate_video", "video"),
    )
    for tag, tool_name, cat in tag_map:
        for m in re.finditer(rf"\[{tag}\](.*?)\[/{tag}\]", text, flags=re.DOTALL | re.IGNORECASE):
            raw = (m.group(1) or "").strip()
            if not raw:
                continue
            args = None
            if raw.startswith("{") and raw.endswith("}"):
                obj = _try_parse_json_relaxed(raw)
                if isinstance(obj, dict) and obj.get("prompt"):
                    args = obj
            if args is None:
                args = {"prompt": raw}
            _add({"tool_name": tool_name, "category": cat, "args": args})

    # 2) ```json / ```tool_call / ``` kod blokları, <tool_call>...</tool_call> ve <|call>...<call|>
    candidates = []
    for m in re.finditer(r"```(?:json|tool_call|tool|javascript|js)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1))
    for m in re.finditer(r"<tool_call>\s*(.*?)\s*</tool_call>", text, flags=re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1))
    for m in re.finditer(r"<\|call>\s*(.*?)\s*<call\|>", text, flags=re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1))

    for cand in candidates:
        _parse_call_snippet(cand)

    # 3) Metin içi serbest Gemma / fonksiyon çağrısı: call:generate_image{...}, generate_image{...}, generate_image({...})
    call_pat = re.compile(
        r"(?:call\s*:\s*|\b)(list_studio_models|generate_image|create_image|draw_image|generate_music|create_music|compose_music|generate_video|create_video)\s*\(?\s*\{",
        flags=re.IGNORECASE,
    )
    for m in call_pat.finditer(text):
        tname = m.group(1).lower()
        brace_pos = m.end() - 1
        body_raw = _extract_balanced_brace_block(text, brace_pos)
        if body_raw:
            obj = _try_parse_json_relaxed(body_raw)
            if isinstance(obj, dict):
                _add(_extract_studio_call_from_obj({"tool_name": tname, "params": obj}))

    return results


class StudioOrchestrator:
    """
    Kurulu Photo / Music / Video model paketlerini tarar, kullanıcı/LLM niyetine göre
    en uygun modeli ve parametreleri seçer ve VRAM-güvenli bir üretim planı oluşturur.
    """

    def __init__(self, config: Optional[ConfigManager] = None):
        if config is not None:
            self.config = config
        else:
            try:
                self.config = ConfigManager()
            except Exception:
                self.config = None

    def _cfg_get(self, key: str, default=None):
        if self.config is None:
            return default
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    def _get_model_paths(self, override_paths: Optional[dict] = None) -> dict:
        if isinstance(override_paths, dict):
            return override_paths
        paths = self._cfg_get("paths", None)
        if isinstance(paths, dict) and paths:
            return paths
        return self._cfg_get("model_paths", {}) or {}

    def scan_category_bundles(self, category: str, model_paths: Optional[dict] = None) -> list:
        paths = self._get_model_paths(model_paths)
        dir_path = paths.get(category, "")
        raw_bundles = []
        if dir_path and os.path.isdir(dir_path):
            raw_bundles.extend(ModelScanner.scan_media_bundles(dir_path, category=category))

        # Photo / Music / Video sekmeleriyle birebir uyumlu şekilde Cortiq (.cmf) klasörünü de tara
        cortiq_dir = paths.get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            try:
                from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
                seen = {b.get("path", "") for b in raw_bundles}
                for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                    cm_path = cm.get("path", "")
                    if (
                        cm.get("format") == "CMF"
                        and cm_path
                        and cm_path not in seen
                        and classify_cortiq_cmf_category(cm_path) == category
                    ):
                        raw_bundles.append(analyze_media_bundle(
                            folder_path=str(Path(cm_path).parent),
                            files_with_sizes=[(Path(cm_path), int(cm.get("size_bytes") or 0))],
                            category=category,
                            publisher=cm.get("publisher", ""),
                            model_folder=cm.get("model_folder", ""),
                            is_single_root_file=True,
                        ))
                        seen.add(cm_path)
            except Exception:
                pass

        inspected = []
        for b in raw_bundles:
            if category == "photo":
                ins = inspect_photo_bundle(b)
                ins["_has_mmproj"] = any(
                    (f.get("role_key") == "mmproj" or "mmproj" in str(f.get("filename", "")).lower())
                    for f in (b.get("files") or [])
                )
            elif category == "music":
                ins = inspect_music_bundle(b)
            elif category == "video":
                ins = inspect_video_bundle(b)
            else:
                continue
            # Yalnızca gerçek ana model dosyası bulunan çalıştırılabilir paketleri listele;
            # tekil bileşen klasörleri (_pool_bundles içinde ortak havuz olarak kalır).
            if not ins.get("has_main_model", True) or not ins.get("main_files"):
                continue
            ins["_pool_bundles"] = raw_bundles
            inspected.append(ins)
        return inspected

    @staticmethod
    def _pick_compat_or_pool(local_list: list, ins_bundle: dict, pool_role: str, balanced: bool = False) -> dict:
        compat_local = [f for f in (local_list or []) if f.get("compatible", True) and f.get("path")]
        if compat_local:
            return _pick_balanced_quant(compat_local) if balanced else compat_local[0]
        raw_b = ins_bundle.get("bundle_raw")
        pool_bs = ins_bundle.get("_pool_bundles") or []
        if raw_b and pool_bs and pool_role:
            try:
                from core.component_pool import find_compatible_disk_components
                matches = find_compatible_disk_components(raw_b, pool_role, pool_bs)
                if matches:
                    return _pick_balanced_quant(matches) if balanced else matches[0]
            except Exception:
                pass
        return {}

    def list_installed_models(self, category: str = "all", model_paths: Optional[dict] = None) -> dict:
        cats = ["photo", "music", "video"] if category == "all" else [category]
        out = {}
        for cat in cats:
            if cat not in ("photo", "music", "video"):
                continue
            items = []
            for b in self.scan_category_bundles(cat, model_paths=model_paths):
                main_names = [f.get("filename", "") for f in (b.get("main_files") or [])[:4]]
                if cat == "photo":
                    pkey = b.get("preset_key", "flux1_dev")
                    preset = b.get("preset") or {}
                    items.append({
                        "bundle": b.get("bundle_name", ""),
                        "family": b.get("family_label", pkey),
                        "preset_key": pkey,
                        "ready": bool(b.get("is_ready", True)),
                        "supports_edit": pkey in _PHOTO_EDIT_FAMILIES,
                        "ideal_steps": preset.get("steps", 20),
                        "ideal_cfg": preset.get("cfg", 1.0),
                        "min_vram_gb": preset.get("min_vram_gb", 8),
                        "quants": main_names,
                    })
                elif cat == "music":
                    ek = b.get("engine_key", "ace_step")
                    cap = ENGINE_CAPABILITIES.get(ek, {})
                    items.append({
                        "bundle": b.get("bundle_name", ""),
                        "engine": ek,
                        "label": b.get("engine_label", ek),
                        "ready": bool(b.get("is_ready", True)),
                        "max_sec": b.get("max_sec", 240),
                        "ref_modes": list(cap.get("ref_modes") or ()),
                        "min_vram_gb": b.get("min_vram_gb", 8),
                        "quants": main_names,
                    })
                elif cat == "video":
                    pkey = b.get("preset_key", "wan21")
                    preset = b.get("preset") or {}
                    items.append({
                        "bundle": b.get("bundle_name", ""),
                        "family": b.get("family_label", pkey),
                        "engine": preset.get("engine", "video_sd"),
                        "ready": bool(b.get("is_ready", True)),
                        "supports_i2v": bool(b.get("clip_vis_files")) or pkey in ("wan21", "wan22", "ltx"),
                        "fps": preset.get("fps", 16),
                        "min_vram_gb": preset.get("min_vram_gb", 10),
                        "quants": main_names,
                    })
            out[cat] = items
        return out

    # -------------------------------------------------------------------------
    # AKILLI MODEL SEÇİCİLER
    # -------------------------------------------------------------------------

    @staticmethod
    def select_best_photo_bundle(bundles: list, model_hint: str = "", has_ref: bool = False) -> Optional[dict]:
        if not bundles:
            return None
        hint = (model_hint or "").strip().lower()

        def _score(b: dict) -> tuple:
            sc = 0
            if b.get("is_ready", True):
                sc += 100
            pkey = b.get("preset_key", "flux1_dev")
            blob = (
                b.get("bundle_name", "") + " " + b.get("family_label", "") + " " + pkey + " "
                + " ".join(f.get("filename", "") for f in (b.get("main_files") or []))
            ).lower()
            if hint and hint in blob:
                sc += 250
            if has_ref:
                if pkey in _PHOTO_EDIT_FAMILIES:
                    sc += 120
                elif pkey == "cortiq" and "edit" not in blob:
                    sc -= 80
            sc += _PHOTO_FAMILY_PRIORITY.get(pkey, 60)
            return (sc, len(b.get("main_files") or []))

        return max(bundles, key=_score)

    @staticmethod
    def select_best_music_bundle(bundles: list, model_hint: str = "", has_ref: bool = False) -> Optional[dict]:
        if not bundles:
            return None
        hint = (model_hint or "").strip().lower()

        def _score(b: dict) -> tuple:
            sc = 0
            if b.get("is_ready", True):
                sc += 100
            ek = b.get("engine_key", "ace_step")
            blob = (
                b.get("bundle_name", "") + " " + b.get("engine_label", "") + " " + ek + " "
                + " ".join(f.get("filename", "") for f in (b.get("main_files") or []))
            ).lower()
            if hint and hint in blob:
                sc += 250
            cap = ENGINE_CAPABILITIES.get(ek, {})
            if has_ref:
                if cap.get("ref_modes"):
                    sc += 110
                else:
                    sc -= 40
            sc += _MUSIC_ENGINE_PRIORITY.get(ek, 60)
            return (sc, len(b.get("main_files") or []))

        return max(bundles, key=_score)

    @staticmethod
    def select_best_video_bundle(bundles: list, model_hint: str = "", mode: str = "t2v") -> Optional[dict]:
        if not bundles:
            return None
        hint = (model_hint or "").strip().lower()

        def _score(b: dict) -> tuple:
            sc = 0
            if b.get("is_ready", True):
                sc += 100
            pkey = b.get("preset_key", "wan21")
            blob = (
                b.get("bundle_name", "") + " " + b.get("family_label", "") + " " + pkey + " "
                + " ".join(f.get("filename", "") for f in (b.get("main_files") or []))
            ).lower()
            if hint and hint in blob:
                sc += 250
            if mode == "i2v":
                if b.get("clip_vis_files"):
                    sc += 80
                if pkey in ("wan22", "wan21", "ltx"):
                    sc += 40
            sc += _VIDEO_FAMILY_PRIORITY.get(pkey, 60)
            return (sc, len(b.get("main_files") or []))

        return max(bundles, key=_score)

    # -------------------------------------------------------------------------
    # PLAN OLUŞTURMA + VRAM DENETİMİ
    # -------------------------------------------------------------------------

    def _build_vram_assessment(
        self,
        category: str,
        selected_files: list,
        min_vram_gb: float,
        llm_loaded: bool = False,
        llm_vram_gb: float = 0.0,
        llm_gpu_index: Optional[int] = None,
    ) -> dict:
        hw_alloc = (self._cfg_get("hardware_allocation", {}) or {}).get(category, {}) or {}
        gpu_info = _probe_gpu_vram(category, hw_alloc)
        est_gb = _estimate_bundle_vram_gb(selected_files, min_vram_gb=min_vram_gb)

        same_gpu_as_llm = bool(
            llm_loaded
            and not gpu_info["is_cpu_only"]
            and (llm_gpu_index is None or llm_gpu_index == gpu_info["gpu_index"])
        )
        free_gb = gpu_info["free_gb"]
        total_gb = gpu_info["total_gb"]
        vram_tight = False
        warning_text = ""

        if not gpu_info["is_cpu_only"] and total_gb > 0:
            # Boş VRAM tahmin edilen medya belleğinin %115'inden azsa uyar
            if free_gb > 0 and est_gb > (free_gb * 0.88):
                vram_tight = True
            elif same_gpu_as_llm and (est_gb + llm_vram_gb) > (total_gb * 0.90):
                vram_tight = True

            if vram_tight:
                if same_gpu_as_llm:
                    warning_text = i18n.tr(
                        "chat.studio_vram_tight_llm",
                        est=f"{est_gb:.1f}",
                        free=f"{free_gb:.1f}",
                        total=f"{total_gb:.1f}",
                    )
                else:
                    warning_text = i18n.tr(
                        "chat.studio_vram_tight_low",
                        est=f"{est_gb:.1f}",
                        free=f"{free_gb:.1f}",
                        total=f"{total_gb:.1f}",
                    )

        return {
            "backend": gpu_info["backend"],
            "gpu_name": gpu_info["gpu_name"],
            "gpu_index": gpu_info["gpu_index"],
            "is_cpu_only": gpu_info["is_cpu_only"],
            "est_gb": est_gb,
            "free_gb": free_gb,
            "total_gb": total_gb,
            "vram_tight": vram_tight,
            "suggest_temp_unload_llm": bool(vram_tight and same_gpu_as_llm),
            "warning": warning_text,
        }

    def plan_generation(
        self,
        category: str,
        args: dict,
        llm_loaded: bool = False,
        llm_vram_gb: float = 0.0,
        llm_gpu_index: Optional[int] = None,
        fallback_ref_image: str = "",
        model_paths: Optional[dict] = None,
    ) -> dict:
        args = dict(args or {})
        cat = (category or "").strip().lower()
        if cat not in ("photo", "music", "video"):
            return {"ok": False, "error": f"Unknown studio category: {cat}"}

        bundles = self.scan_category_bundles(cat, model_paths=model_paths)
        if not bundles:
            return {
                "ok": False,
                "category": cat,
                "error": i18n.tr(f"chat.studio_no_models_{cat}"),
            }

        hw_alloc = (self._cfg_get("hardware_allocation", {}) or {}).get(cat, {}) or {}
        dit_gpu = hw_alloc.get("primary_gpu", "auto")
        te_gpu = hw_alloc.get("secondary_gpu", "none")

        if cat == "photo":
            return self._plan_photo(bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index, fallback_ref_image)
        if cat == "music":
            return self._plan_music(bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index)
        return self._plan_video(bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index, fallback_ref_image)

    def _plan_photo(self, bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index, fallback_ref_image):
        ref_image = (args.get("ref_image") or "").strip()
        if not ref_image and fallback_ref_image and os.path.isfile(fallback_ref_image):
            # Sadece prompt düzenleme/fotoğraf referansı ima ediyorsa ekli görseli otomatik bağla
            pl = (args.get("prompt") or "").lower()
            if any(k in pl for k in ("this photo", "this image", "the person", "change background", "edit", "replace", "bu foto", "görseli düzenle")):
                ref_image = fallback_ref_image
        if ref_image and not os.path.isfile(ref_image):
            ref_image = ""

        bundle = self.select_best_photo_bundle(bundles, model_hint=args.get("model_hint", ""), has_ref=bool(ref_image))
        main_fi = _pick_balanced_quant(bundle.get("main_files") or [])
        if not main_fi or not main_fi.get("path"):
            return {"ok": False, "category": "photo", "error": i18n.tr("chat.studio_no_models_photo")}

        preset_key = detect_photo_preset_key(
            bundle.get("bundle_name", ""),
            os.path.basename(main_fi.get("path", "")),
            main_fi.get("format", ""),
        ) or bundle.get("preset_key", "flux1_dev")
        preset = PHOTO_FAMILY_PRESETS.get(preset_key) or bundle.get("preset") or PHOTO_FAMILY_PRESETS["flux1_dev"]
        llm_enc = self._pick_compat_or_pool(bundle.get("llm_enc_files") or [], bundle, "vlm_encoder", balanced=True)
        clip_l = self._pick_compat_or_pool(bundle.get("clip_l_files") or [], bundle, "clip_l", balanced=False)
        clip_g = self._pick_compat_or_pool(bundle.get("clip_g_files") or [], bundle, "clip_g", balanced=False)
        vae_fi = self._pick_compat_or_pool(bundle.get("vae_files") or [], bundle, "vae", balanced=False)

        ar = str(args.get("aspect_ratio") or "1:1").strip()
        def_w, def_h = PHOTO_ASPECT_DIMS.get(ar, (1024, 1024))
        w = _align_dim(args.get("width") or def_w, step=64, lo=512, hi=1536)
        h = _align_dim(args.get("height") or def_h, step=64, lo=512, hi=1536)
        if preset_key == "sd15" and not args.get("width") and not args.get("height"):
            w, h = 512, 512

        req_steps = int(args.get("steps") or 0)
        steps = max(2, min(60, req_steps)) if req_steps > 0 else int(preset.get("steps", 20))
        req_cfg = float(args.get("cfg") or 0.0)
        cfg_scale = max(0.0, min(15.0, req_cfg)) if req_cfg > 0 else float(preset.get("cfg", 1.0))
        styles = _match_style_name(args.get("style", ""), STYLE_PROMPT_MAP)
        seed = int(args.get("seed", -1))

        vram = self._build_vram_assessment(
            "photo",
            [main_fi, llm_enc, clip_l, clip_g, vae_fi],
            min_vram_gb=float(preset.get("min_vram_gb", 8)),
            llm_loaded=llm_loaded,
            llm_vram_gb=llm_vram_gb,
            llm_gpu_index=llm_gpu_index,
        )

        params = {
            "bundle_name": bundle.get("bundle_name", ""),
            "model_path": main_fi["path"],
            "folder_path": bundle.get("folder_path", ""),
            "format": main_fi.get("format", ""),
            "header_dna": dict(main_fi.get("header_dna") or {}),
            "has_mmproj": bool(bundle.get("_has_mmproj", False)),
            "preset_key": preset_key,
            "family_label": preset.get("label", bundle.get("family_label", preset_key)),
            "llm_enc_path": llm_enc.get("path", ""),
            "clip_l_path": clip_l.get("path", ""),
            "clip_g_path": clip_g.get("path", ""),
            "vae_path": vae_fi.get("path", ""),
            "prompt": (args.get("prompt") or "").strip(),
            "negative_prompt": (args.get("negative_prompt") or "").strip(),
            "styles": styles,
            "width": w,
            "height": h,
            "steps": steps,
            "cfg_scale": cfg_scale,
            "guidance": float(preset.get("guidance", 3.5)),
            "sampler": preset.get("sampler", "euler"),
            "scheduler": preset.get("scheduler", "auto"),
            "sigmas": preset.get("sigmas", ""),
            "seed": seed,
            "batch_count": 1,
            "ref_image": ref_image,
            "ref_images": [ref_image] if ref_image else [],
            "ref_mode": "auto",
            "strength": float(preset.get("strength", 0.65)),
            "backend": vram["backend"],
            "dit_gpu": dit_gpu,
            "te_gpu": te_gpu,
            "auto_fit": True,
            "flash_attn": True,
            "vae_tiling": bool(vram["vram_tight"] or (w * h) > (1024 * 1024)),
            "offload_cpu": bool(vram["vram_tight"]),
            "live_preview": True,
            "output_format": "png",
            "filename_mode": "prompt",
        }
        style_txt = f" • {', '.join(styles)}" if styles else ""
        ref_txt = " • Edit/Ref" if ref_image else ""
        summary = f"{bundle.get('family_label', preset_key)} ({main_fi.get('filename', '')}) • {w}×{h} • {steps} steps{style_txt}{ref_txt}"
        return {
            "ok": True,
            "category": "photo",
            "tool_name": "generate_image",
            "bundle_name": bundle.get("bundle_name", ""),
            "family_label": bundle.get("family_label", preset_key),
            "model_filename": main_fi.get("filename", ""),
            "summary": summary,
            "params": params,
            "vram": vram,
        }

    def _plan_music(self, bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index):
        ref_audio = (args.get("ref_audio") or "").strip()
        if ref_audio and not os.path.isfile(ref_audio):
            ref_audio = ""

        bundle = self.select_best_music_bundle(bundles, model_hint=args.get("model_hint", ""), has_ref=bool(ref_audio))
        main_cands = list(bundle.get("main_files") or [])
        if not ref_audio:
            non_cover = [f for f in main_cands if "mulacover" not in (f.get("filename") or "").lower()]
            if non_cover:
                main_cands = non_cover
        main_fi = _pick_balanced_quant(main_cands)
        if not main_fi or not main_fi.get("path"):
            return {"ok": False, "category": "music", "error": i18n.tr("chat.studio_no_models_music")}

        eng_key = bundle.get("engine_key", "ace_step")
        cap = ENGINE_CAPABILITIES.get(eng_key, ENGINE_CAPABILITIES["ace_step"])
        lm_fi = self._pick_compat_or_pool(bundle.get("lm_files") or [], bundle, "music_lm", balanced=True)
        codec_fi = self._pick_compat_or_pool(bundle.get("codec_files") or [], bundle, "audio_codec", balanced=False)
        raw_encs = [f for f in (bundle.get("encoder_files") or []) if f.get("path")]
        if raw_encs:
            q8_encs = [e for e in raw_encs if "q8" in (e.get("filename") or "").lower()]
            enc_files = [q8_encs[0]["path"]] if q8_encs else [raw_encs[0]["path"]]
        else:
            enc_files = []

        lyrics = (args.get("lyrics") or "").strip()
        vocal_mode = str(args.get("vocal_mode") or "auto").strip().lower()
        if vocal_mode not in ("auto", "instrumental", "vocal_fx", "female", "male", "duet", "choir"):
            vocal_mode = "auto"
        req_dur = int(args.get("duration") or 0)
        max_sec = int(bundle.get("max_sec") or cap.get("max_sec", 240))
        min_sec = int(cap.get("min_sec", 30))
        duration = max(min_sec, min(max_sec, req_dur)) if req_dur > 0 else min(120, max_sec)
        bpm = max(0, min(240, int(args.get("bpm") or 0)))
        musical_key = str(args.get("musical_key") or "Auto").strip() or "Auto"

        low_fn = (main_fi.get("filename") or "").lower()
        if eng_key == "ace_step":
            if "sftturbo" in low_fn:
                steps = cap.get("ideal_steps_sftturbo", 16)
            elif "turbo" in low_fn:
                steps = cap.get("ideal_steps", 8)
            else:
                steps = cap.get("ideal_steps_sft", 50)
        else:
            steps = int(bundle.get("default_steps") or cap.get("ideal_steps", 20))

        vram = self._build_vram_assessment(
            "music",
            [main_fi, lm_fi, codec_fi],
            min_vram_gb=float(bundle.get("min_vram_gb", 8)),
            llm_loaded=llm_loaded,
            llm_vram_gb=llm_vram_gb,
            llm_gpu_index=llm_gpu_index,
        )

        params = {
            "engine": "auto",
            "engine_type": eng_key,
            "bundle_name": bundle.get("bundle_name", ""),
            "format": main_fi.get("format", ""),
            "model_path": main_fi["path"],
            "folder_path": bundle.get("folder_path", ""),
            "lm_path": lm_fi.get("path", ""),
            "codec_path": codec_fi.get("path", ""),
            "encoder_paths": enc_files,
            "prompt": (args.get("prompt") or "").strip(),
            "lyrics": lyrics,
            "duration": duration,
            "vocal_mode": vocal_mode,
            "bpm": bpm,
            "musical_key": musical_key,
            "steps": steps,
            "fidelity": int(args.get("fidelity") or cap.get("ideal_fidelity", 50)),
            "creativity": int(args.get("creativity") or cap.get("ideal_creativity", 50)),
            "seed": int(args.get("seed", -1)),
            "lm_seed": -1,
            "batch_count": 1,
            "ref_audio": ref_audio,
            "ref_mode": str(args.get("ref_mode") or "cover"),
            "backend": vram["backend"],
            "dit_gpu": dit_gpu,
            "lm_gpu": te_gpu,
            "vram_profile": "low" if vram["vram_tight"] else "auto",
            "raw_prompt": False,
        }
        bpm_txt = f" • {bpm} BPM" if bpm > 0 else ""
        voc_txt = f" • {vocal_mode}" if vocal_mode != "auto" else ""
        summary = f"{bundle.get('engine_label', eng_key)} ({main_fi.get('filename', '')}) • {duration}s{bpm_txt}{voc_txt}"
        return {
            "ok": True,
            "category": "music",
            "tool_name": "generate_music",
            "bundle_name": bundle.get("bundle_name", ""),
            "family_label": bundle.get("engine_label", eng_key),
            "model_filename": main_fi.get("filename", ""),
            "summary": summary,
            "params": params,
            "vram": vram,
        }

    def _plan_video(self, bundles, args, dit_gpu, te_gpu, llm_loaded, llm_vram_gb, llm_gpu_index, fallback_ref_image):
        init_img = (args.get("init_image") or "").strip()
        mode = str(args.get("mode") or "t2v").strip().lower()
        if init_img and os.path.isfile(init_img):
            mode = "i2v"
        elif mode == "i2v" and fallback_ref_image and os.path.isfile(fallback_ref_image):
            init_img = fallback_ref_image
        else:
            init_img = ""
            mode = "t2v"

        bundle = self.select_best_video_bundle(bundles, model_hint=args.get("model_hint", ""), mode=mode)
        main_fi = _pick_balanced_quant(bundle.get("main_files") or [])
        if not main_fi or not main_fi.get("path"):
            return {"ok": False, "category": "video", "error": i18n.tr("chat.studio_no_models_video")}

        pkey = bundle.get("preset_key", "wan21")
        preset = bundle.get("preset") or VIDEO_FAMILY_PRESETS["wan21"]
        hn_fi = _pick_balanced_quant(bundle.get("high_noise_files") or [])
        te_fi = self._pick_compat_or_pool(bundle.get("text_enc_files") or [], bundle, "t5", balanced=True)
        vae_fi = self._pick_compat_or_pool(bundle.get("vae_files") or [], bundle, "vae", balanced=False)
        clip_vis = self._pick_compat_or_pool(bundle.get("clip_vis_files") or [], bundle, "clip_vision", balanced=False)
        clip_l = self._pick_compat_or_pool(bundle.get("clip_l_files") or [], bundle, "clip_l", balanced=False)
        audio_vae = (bundle.get("audio_vae_files") or [{}])[0]
        audio_enc = (bundle.get("audio_enc_files") or [{}])[0]

        ar = str(args.get("aspect_ratio") or "16:9").strip()
        ar_defaults = {k: default_sz for k, _, default_sz in VIDEO_ASPECT_RATIOS}
        def_w, def_h = ar_defaults.get(ar, (832, 480))
        w = _align_dim(args.get("width") or def_w, step=32, lo=320, hi=1280)
        h = _align_dim(args.get("height") or def_h, step=32, lo=320, hi=1280)

        fps = int(preset.get("fps", 16))
        fstep = int(preset.get("frame_step", 4))
        dur_sec = max(2, min(5, int(args.get("duration") or 3)))
        frames = max(9, ((dur_sec * fps) // fstep) * fstep + 1)

        req_steps = int(args.get("steps") or 0)
        steps = max(4, min(40, req_steps)) if req_steps > 0 else int(preset.get("steps", 20))
        styles = _match_style_name(args.get("style", ""), VIDEO_STYLE_PROMPT_MAP)

        vram = self._build_vram_assessment(
            "video",
            [main_fi, hn_fi, te_fi, vae_fi, clip_vis],
            min_vram_gb=float(preset.get("min_vram_gb", 10)),
            llm_loaded=llm_loaded,
            llm_vram_gb=llm_vram_gb,
            llm_gpu_index=llm_gpu_index,
        )

        params = {
            "bundle_name": bundle.get("bundle_name", ""),
            "preset_key": pkey,
            "family_label": bundle.get("family_label", pkey),
            "engine_type": preset.get("engine", "video_sd"),
            "model_path": main_fi["path"],
            "folder_path": bundle.get("folder_path", ""),
            "high_noise_path": hn_fi.get("path", ""),
            "text_enc_path": te_fi.get("path", ""),
            "vae_path": vae_fi.get("path", ""),
            "clip_vis_path": clip_vis.get("path", ""),
            "clip_l_path": clip_l.get("path", ""),
            "audio_vae_path": audio_vae.get("path", ""),
            "audio_enc_path": audio_enc.get("path", ""),
            "prompt": (args.get("prompt") or "").strip(),
            "negative_prompt": (args.get("negative_prompt") or "").strip(),
            "styles": styles,
            "mode": mode,
            "init_img": init_img,
            "width": w,
            "height": h,
            "frames": frames,
            "fps": fps,
            "steps": steps,
            "cfg_scale": float(preset.get("cfg", 5.0)),
            "flow_shift": float(preset.get("flow_shift", 5.0)),
            "sampler": preset.get("sampler", "euler"),
            "moe_boundary": float(preset.get("moe_boundary", 0.875)),
            "seed": int(args.get("seed", -1)),
            "backend": vram["backend"],
            "dit_gpu": dit_gpu,
            "te_gpu": te_gpu,
            "auto_fit": True,
            "flash_attn": True,
            "vae_tiling": True,
            "temporal_tiling": True,
            "offload_cpu": bool(vram["vram_tight"]),
            "output_format": "mp4",
            "filename_mode": "prompt",
        }
        mode_lbl = "I2V" if mode == "i2v" else "T2V"
        summary = f"{bundle.get('family_label', pkey)} ({main_fi.get('filename', '')}) • {mode_lbl} • {w}×{h} • {frames}f @ {fps} FPS"
        return {
            "ok": True,
            "category": "video",
            "tool_name": "generate_video",
            "bundle_name": bundle.get("bundle_name", ""),
            "family_label": bundle.get("family_label", pkey),
            "model_filename": main_fi.get("filename", ""),
            "summary": summary,
            "params": params,
            "vram": vram,
        }
