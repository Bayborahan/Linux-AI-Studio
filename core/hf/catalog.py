import os
from pathlib import Path
from core.config_manager import ConfigManager
from core.model_scanner import build_model_target_dir


_HTTPS = "https:" + "//"


HF_BASE = _HTTPS + "huggingface.co"


HF_API = HF_BASE + "/api"


HF_DOWNLOADS_DB = Path(os.path.expanduser("~/.config/linux_ai_studio/hf_downloads.json"))


HF_CATEGORY_TABS = [
    ("llm", "Dil Modelleri (LLM)"),
    ("photo", "Görsel Modeller"),
    ("music", "Müzik Modeller"),
    ("video", "Video Modeller"),
]


HF_SUBTABS = {
    "llm": [
        ("gguf", "GGUF"),
        ("cortiq", "Cortiq (.cmf)"),
        ("onnx_st", "SafeTensors / ONNX"),
    ],
    "photo": [
        ("gguf", "GGUF Ana Modeller"),
        ("onnx_st", "ONNX & SafeTensors"),
        ("cortiq", "Cortiq (.cmf)"),
        ("lora_vae", "LoRA & VAE / Ek"),
    ],
    "music": [
        ("gguf", "GGUF Ana Modeller"),
        ("onnx_st", "ONNX & SafeTensors"),
        ("cortiq", "Cortiq (.cmf)"),
        ("lora_vae", "LoRA & Codec / Ek"),
    ],
    "video": [
        ("gguf", "GGUF Ana Modeller"),
        ("onnx_st", "ONNX & SafeTensors"),
        ("cortiq", "Cortiq (.cmf)"),
        ("lora_vae", "LoRA & VAE / Ek"),
    ],
}


HF_QUICK_FILTERS = {
    "llm": ["Tümü", "Qwen3", "Llama", "DeepSeek", "Gemma", "Mistral", "GLM", "Vision", "Coder"],
    "photo": ["Tümü", "Flux", "SDXL", "Qwen-Image", "Z-Image", "SD 3.5", "Chroma"],
    "music": ["Tümü", "ACE-Step", "YuE", "HeartMuLa", "LeVo", "Kokoro", "Whisper", "TTS"],
    "video": ["Tümü", "Wan 2.2", "Wan 2.1", "LTX-2", "HunyuanVideo", "CogVideo", "I2V"],
}


HF_SORT_OPTIONS = [
    ("trendingScore", "🔥 Trendler"),
    ("downloads", "⬇ En Çok İndirilen"),
    ("likes", "❤ En Çok Beğenilen"),
    ("lastModified", "🆕 En Yeni"),
]


_VIDEO_PIPES = {"text-to-video", "image-to-video", "video-to-video"}


_PHOTO_PIPES = {"text-to-image", "image-to-image", "unconditional-image-generation", "inpainting"}


_MUSIC_PIPES = {"text-to-audio", "text-to-speech", "audio-to-audio", "automatic-speech-recognition"}


_LLM_PIPES = {"text-generation", "conversational", "image-text-to-text", "any-to-any", "text2text-generation"}


_VIDEO_KEYS = (
    "text-to-video", "image-to-video", "wan2", "wan-2", "wan_2", "ltx-video", "ltx2", "ltx-2", "ltxv",
    "hunyuanvideo", "hunyuan-video", "cogvideo", "mochi-1", "skyreels", "framepack", "cosmos-predict",
    "minimax-h3", "vace", "t2v", "i2v", "flf2v", "animate", "svd-xt", "animatediff", "pyramid-flow"
)


_PHOTO_KEYS = (
    "text-to-image", "image-to-image", "flux", "sdxl", "stable-diffusion", "sd-3", "sd3",
    "qwen-image", "qwen_image", "z-image", "z_image", "chroma", "lumina", "kolors", "kandinsky",
    "auraflow", "pixart", "playground-v", "hidream", "omnigen", "bagel", "sana", "imagine"
)


_MUSIC_KEYS = (
    "text-to-audio", "text-to-speech", "audio-to-audio", "ace-music", "acemusic", "v1-flash",
    "ace-step", "acestep", "yue-", "yue2",
    "heartmula", "levo2", "levo-", "minimax-music", "minimaxmusic", "kokoro", "chatterbox",
    "f5-tts", "orpheus-tts", "bark", "musicgen", "audioldm", "riffusion", "stable-audio",
    "whisper", "parler-tts", "cosyvoice", "fish-speech", "dia-1.6b", "spark-tts", "sesame-csm",
    "songgeneration", "diffrhythm", "vocoder", "encodec", "mimi-codec"
)


_ADDON_KEYS = (
    "lora", "lycoris", "dora", "vae", "controlnet", "ip-adapter", "ip_adapter",
    "text-encoder", "text_encoder", "clip_l", "clip-l", "t5xxl", "umt5", "upscale",
    "esrgan", "codec", "vocoder", "adapter", "embedding", "textual-inversion"
)


_MODEL_FILE_EXTS = (".gguf", ".cmf", ".safetensors", ".onnx", ".onnx_data", ".pt", ".pth", ".bin")


_IGNORE_FILES = {
    "training_args.bin", "optimizer.pt", "scheduler.pt", "rng_state.pth",
    "scaler.pt", "tokenizer.bin", "vocab.bin", "spiece.model", "sentencepiece.bpe.model"
}


def get_hf_headers(token: str = "") -> dict:
    h = {"User-Agent": "Linux-AI-Studio/1.0"}
    tok = (token or ConfigManager().get("hf_token", "") or os.environ.get("HF_TOKEN", "")).strip()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _classify_repo_category(item: dict) -> str:
    """Bir Hugging Face deposunu kesin olarak tek bir kategoriye (video/music/photo/llm/other) atar."""
    rid = str(item.get("id") or item.get("modelId") or "").lower()
    pipe = str(item.get("pipeline_tag") or "").lower()
    tags = [str(t).lower() for t in (item.get("tags") or [])]
    tag_set = set(tags)
    blob = f"{rid} {' '.join(tags)}"

    # 1. Kesin pipeline_tag eşleşmeleri
    if pipe in _VIDEO_PIPES:
        return "video"
    if pipe in _MUSIC_PIPES:
        return "music"
    if pipe in _PHOTO_PIPES:
        # Video modelleri bazen diffusers/image etiketi taşıyabilir; önce video anahtarını denetle
        if any(k in rid for k in _VIDEO_KEYS):
            return "video"
        return "photo"
    if pipe in _LLM_PIPES:
        if any(k in rid for k in ("qwen-image", "qwen_image", "z-image", "flux", "sdxl", "wan2", "ltx-video", "hunyuanvideo")):
            pass
        else:
            return "llm"

    # 2. İsim ve etiket bazlı kesin sınıflandırma (pipeline_tag boş olan GGUF/CMF/LoRA depoları için)
    if any(k in blob for k in _VIDEO_KEYS):
        return "video"
    if any(k in blob for k in _MUSIC_KEYS):
        return "music"
    if any(k in blob for k in _PHOTO_KEYS) or "diffusers" in tag_set:
        return "photo"

    # 3. Diğer LLM sinyalleri
    llm_hints = (
        "gguf", "llama", "qwen", "deepseek", "gemma", "mistral", "phi-", "glm-",
        "command-r", "olmo", "yi-", "internlm", "baichuan", "smollm", "nemotron",
        "gpt-oss", "minimax", "kimi", "edge0", "nanbeige", "coder", "instruct",
        "chat", "transformers", "mlx", "exl2", "awq", "gptq", "cmf"
    )
    if any(k in blob for k in llm_hints):
        return "llm"
    return "other"


def _detect_repo_formats(item: dict) -> dict:
    """Depo dosya listesinden ve etiketlerinden gerçek formatları (gguf, cmf, onnx, safetensors, addon) çıkarır."""
    rid = str(item.get("id") or item.get("modelId") or "").lower()
    tags = [str(t).lower() for t in (item.get("tags") or [])]
    tag_set = set(tags)
    siblings = item.get("siblings") or []
    fnames = [str(s.get("rfilename") or "").lower() for s in siblings if isinstance(s, dict)]

    has_gguf = any(f.endswith(".gguf") for f in fnames) or ("gguf" in tag_set) or ("gguf" in rid)
    has_cmf = any(f.endswith(".cmf") for f in fnames) or ("cmf" in tag_set) or rid.endswith("-cmf") or ("-cmf" in rid) or ("cortiq" in rid)
    has_onnx = any(f.endswith(".onnx") for f in fnames) or ("onnx" in tag_set) or ("onnx" in rid)
    has_st = any(f.endswith(".safetensors") for f in fnames) or ("safetensors" in tag_set)

    # Eğer siblings geldiyse kesin dosya uzantısına güven (yanlış etiketleri ele!)
    if fnames:
        has_gguf = any(f.endswith(".gguf") for f in fnames)
        has_cmf = any(f.endswith(".cmf") for f in fnames)
        has_onnx = any(f.endswith(".onnx") for f in fnames)
        has_st = any(f.endswith(".safetensors") for f in fnames)

    is_addon = (
        any(k in rid for k in _ADDON_KEYS)
        or any(k in tag_set for k in ("lora", "lycoris", "controlnet", "vae", "textual-inversion", "adapter"))
    )
    return {
        "gguf": has_gguf,
        "cmf": has_cmf,
        "onnx": has_onnx,
        "safetensors": has_st,
        "addon": is_addon,
    }


def matches_category_and_subtab(item: dict, category: str, subtab: str) -> tuple:
    """
    Sıkı kategori & alt sekme izolasyonu:
    Hiçbir sekmede diğer kategorinin veya diğer formatın modeli görünmez!
    """
    cat = _classify_repo_category(item)
    if cat != category:
        return False, {}

    fmts = _detect_repo_formats(item)

    if subtab == "cortiq":
        return fmts["cmf"], fmts

    if subtab == "lora_vae":
        if not fmts["addon"]:
            return False, fmts
        # En az bir desteklenen ağırlık dosyası olsun
        if not (fmts["safetensors"] or fmts["gguf"] or fmts["onnx"] or fmts["cmf"]):
            return False, fmts
        return True, fmts

    if subtab == "gguf":
        if not fmts["gguf"]:
            return False, fmts
        # Medya ana modellerinde saf LoRA/VAE paketleri Ana Modeller sekmesine sızmasın
        if category in ("photo", "music", "video") and fmts["addon"]:
            rid = str(item.get("id") or "").lower()
            if any(k in rid for k in ("lora", "controlnet", "vae-only", "upscale")):
                return False, fmts
        return True, fmts

    if subtab == "onnx_st":
        if not (fmts["onnx"] or fmts["safetensors"]):
            return False, fmts
        # Yalnızca GGUF veya yalnızca CMF içeren depolar ONNX/SafeTensors sekmesine sızmasın
        if fmts["cmf"] and not (fmts["onnx"] or fmts["safetensors"]):
            return False, fmts
        if category in ("photo", "music", "video") and fmts["addon"]:
            return False, fmts
        # LLM tarafında saf LoRA adaptörlerini ana LLM listesinden çıkar
        if category == "llm" and fmts["addon"] and "lora" in str(item.get("id") or "").lower():
            return False, fmts
        return True, fmts

    return False, fmts


def _build_api_queries(category: str, subtab: str, user_query: str, sort_by: str) -> list:
    """Her (kategori, alt_sekme) çifti için hedefli Hugging Face API sorguları üretir."""
    q = (user_query or "").strip()
    base_expand = [
        ("expand[]", "tags"),
        ("expand[]", "pipeline_tag"),
        ("expand[]", "siblings"),
        ("expand[]", "downloads"),
        ("expand[]", "likes"),
        ("expand[]", "lastModified"),
        ("expand[]", "gated"),
        ("expand[]", "author"),
    ]

    def _mk(extra: list, limit: int = 50):
        params = list(base_expand) + [("sort", sort_by), ("direction", "-1"), ("limit", str(limit))]
        params.extend(extra)
        return params

    queries = []

    if subtab == "cortiq":
        if q:
            queries.append(_mk([("search", f"{q} cmf")], limit=60))
            queries.append(_mk([("author", "infosave"), ("search", q)], limit=40))
        else:
            queries.append(_mk([("author", "infosave")], limit=60))
            queries.append(_mk([("search", "cmf")], limit=60))
        return queries

    if category == "llm":
        if subtab == "gguf":
            extra = [("filter", "gguf")]
            if q:
                extra.append(("search", q))
            queries.append(_mk(extra, limit=70))
        else:  # onnx_st
            ex1 = [("pipeline_tag", "text-generation"), ("filter", "safetensors")]
            if q:
                ex1.append(("search", q))
            queries.append(_mk(ex1, limit=55))
            ex2 = [("pipeline_tag", "text-generation"), ("filter", "onnx")]
            if q:
                ex2.append(("search", q))
            queries.append(_mk(ex2, limit=30))

    elif category == "photo":
        if subtab == "gguf":
            if q:
                queries.append(_mk([("filter", "gguf"), ("search", q)], limit=60))
                queries.append(_mk([("pipeline_tag", "text-to-image"), ("search", f"{q} gguf")], limit=40))
            else:
                queries.append(_mk([("pipeline_tag", "text-to-image"), ("filter", "gguf")], limit=50))
                queries.append(_mk([("filter", "gguf"), ("search", "flux")], limit=35))
                queries.append(_mk([("filter", "gguf"), ("search", "qwen-image")], limit=25))
                queries.append(_mk([("filter", "gguf"), ("search", "z-image")], limit=25))
        elif subtab == "onnx_st":
            ex1 = [("pipeline_tag", "text-to-image"), ("filter", "safetensors")]
            if q:
                ex1.append(("search", q))
            queries.append(_mk(ex1, limit=55))
            ex2 = [("pipeline_tag", "text-to-image"), ("filter", "onnx")]
            if q:
                ex2.append(("search", q))
            queries.append(_mk(ex2, limit=30))
        elif subtab == "lora_vae":
            ex1 = [("pipeline_tag", "text-to-image"), ("filter", "lora")]
            if q:
                ex1.append(("search", q))
            queries.append(_mk(ex1, limit=50))
            queries.append(_mk([("pipeline_tag", "text-to-image"), ("search", f"{q} vae".strip())], limit=30))

    elif category == "music":
        if subtab == "gguf":
            if q:
                queries.append(_mk([("filter", "gguf"), ("search", q)], limit=60))
                queries.append(_mk([("search", f"{q} gguf")], limit=40))
            else:
                for kw in ("ace-step gguf", "yue gguf", "heartmula", "kokoro gguf", "whisper gguf", "tts gguf"):
                    queries.append(_mk([("search", kw)], limit=22))
        elif subtab == "onnx_st":
            ex1 = [("pipeline_tag", "text-to-audio")]
            ex2 = [("pipeline_tag", "text-to-speech")]
            if q:
                ex1.append(("search", q))
                ex2.append(("search", q))
            queries.append(_mk(ex1, limit=45))
            queries.append(_mk(ex2, limit=45))
            if not q:
                queries.append(_mk([("search", "ace-step")], limit=20))
        elif subtab == "lora_vae":
            if q:
                queries.append(_mk([("search", f"{q} codec")], limit=35))
                queries.append(_mk([("search", f"{q} vocoder")], limit=35))
                queries.append(_mk([("search", f"{q} audio lora")], limit=35))
            else:
                for kw in ("audio codec", "vocoder", "ace-step lora", "music vae"):
                    queries.append(_mk([("search", kw)], limit=25))

    elif category == "video":
        if subtab == "gguf":
            if q:
                queries.append(_mk([("filter", "gguf"), ("search", q)], limit=60))
                queries.append(_mk([("pipeline_tag", "text-to-video"), ("search", f"{q} gguf")], limit=35))
            else:
                queries.append(_mk([("pipeline_tag", "text-to-video"), ("filter", "gguf")], limit=40))
                queries.append(_mk([("pipeline_tag", "image-to-video"), ("filter", "gguf")], limit=35))
                for kw in ("wan2 gguf", "ltx gguf", "hunyuanvideo gguf"):
                    queries.append(_mk([("search", kw)], limit=25))
        elif subtab == "onnx_st":
            ex1 = [("pipeline_tag", "text-to-video")]
            ex2 = [("pipeline_tag", "image-to-video")]
            if q:
                ex1.append(("search", q))
                ex2.append(("search", q))
            queries.append(_mk(ex1, limit=45))
            queries.append(_mk(ex2, limit=45))
        elif subtab == "lora_vae":
            ex1 = [("pipeline_tag", "text-to-video"), ("filter", "lora")]
            if q:
                ex1.append(("search", q))
            queries.append(_mk(ex1, limit=45))
            queries.append(_mk([("search", f"{q} wan lora".strip())], limit=30))
            queries.append(_mk([("search", f"{q} video vae".strip())], limit=25))

    return queries


def resolve_download_target_dir(
    category: str, repo_id: str, file_format: str = "", quant_subdir: str = "", create: bool = False
) -> Path:
    """LM Studio / HF standart dizin düzeni: <category_root>/<publisher>/<model_repo>[/<quant_subdir>]"""
    paths = ConfigManager().get("paths", {})
    if file_format.upper() == "CMF" and category == "llm":
        root = paths.get("cortiq") or paths.get("llm") or os.path.expanduser("~/Documents/LinuxAIStudio/Models/Cortiq")
    else:
        root = paths.get(category) or paths.get("llm") or os.path.expanduser("~/Documents/LinuxAIStudio/Models/LLM")
    if "/" in repo_id:
        pub, repo = repo_id.split("/", 1)
    else:
        pub, repo = "huggingface", repo_id
    return build_model_target_dir(root, pub, repo, quant_subdir=quant_subdir, create=create)

