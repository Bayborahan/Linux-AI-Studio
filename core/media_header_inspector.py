import json
import os
import struct
from pathlib import Path

CACHE_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/media_header_cache.json"))
CACHE_SCHEMA_VER = 5

_MEM_CACHE = None
_CACHE_DIRTY = False

_GGUF_SCALAR_SIZES = {
    0: 1,   # UINT8
    1: 1,   # INT8
    2: 2,   # UINT16
    3: 2,   # INT16
    4: 4,   # UINT32
    5: 4,   # INT32
    6: 4,   # FLOAT32
    7: 1,   # BOOL
    10: 8,  # UINT64
    11: 8,  # INT64
    12: 8,  # FLOAT64
}

_GGUF_UNPACK_FMT = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h",
    4: "<I", 5: "<i", 6: "<f", 7: "<?",
    10: "<Q", 11: "<q", 12: "<d",
}

_WANTED_KV_PREFIXES = (
    "general.architecture",
    "general.type",
    "general.name",
    "general.file_type",
    "general.basename",
    "clip.vision.",
    "clip.has_vision_encoder",
    "tokenizer.ggml.model",
)
_WANTED_KV_SUFFIXES = (
    ".embedding_length",
    ".block_count",
    ".context_length",
    ".vocab_size",
    ".attention.head_count",
)

_LLM_ARCHS = {
    "llama", "qwen2", "qwen2vl", "qwen25vl", "qwen2_vl", "qwen3", "qwen3vl",
    "qwen3_vl", "qwen3moe", "qwen35", "qwen35moe", "gemma", "gemma2", "gemma3",
    "mistral", "mistral3", "phi2", "phi3", "deepseek", "deepseek2", "internlm2",
    "command-r", "cohere2", "smollm3", "baichuan", "starcoder2", "falcon", "mpt",
    "gpt2", "gptj", "gptneox", "bloom", "olmo2", "granite", "exaone", "minicpm3",
}

_DIFFUSION_ARCHS = {
    "flux", "flux2", "flux_klein", "sd3", "sd35", "sdxl", "sd1", "sd2",
    "chroma", "qwen_image", "z_image", "lumina2", "wan", "ltxv", "ltx",
    "hunyuan_video", "cosmos", "pixart", "aura_flow", "dit", "unet",
}


def _load_disk_cache() -> dict:
    global _MEM_CACHE
    if _MEM_CACHE is not None:
        return _MEM_CACHE
    try:
        if CACHE_PATH.is_file():
            raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("_ver") == CACHE_SCHEMA_VER:
                _MEM_CACHE = raw.get("entries") or {}
                return _MEM_CACHE
    except Exception:
        pass
    _MEM_CACHE = {}
    return _MEM_CACHE


def flush_header_cache():
    global _CACHE_DIRTY
    if not _CACHE_DIRTY or _MEM_CACHE is None:
        return
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        entries = _MEM_CACHE
        if len(entries) > 4000:
            entries = dict(list(entries.items())[-3000:])
        tmp = CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"_ver": CACHE_SCHEMA_VER, "entries": entries}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, CACHE_PATH)
        _CACHE_DIRTY = False
    except Exception:
        pass


def _read_gguf_str(f, keep: bool = True) -> str:
    b = f.read(8)
    if len(b) < 8:
        raise EOFError("GGUF string length EOF")
    n = struct.unpack("<Q", b)[0]
    if n > 128_000_000:
        raise ValueError("Unreasonable GGUF string length")
    if not keep:
        f.seek(n, os.SEEK_CUR)
        return ""
    if n > 4096:
        data = f.read(256)
        f.seek(n - 256, os.SEEK_CUR)
        return data.decode("utf-8", "ignore")
    return f.read(n).decode("utf-8", "ignore")


def _read_or_skip_gguf_val(f, vtype: int, keep: bool):
    if vtype in _GGUF_SCALAR_SIZES:
        sz = _GGUF_SCALAR_SIZES[vtype]
        if not keep:
            f.seek(sz, os.SEEK_CUR)
            return None
        b = f.read(sz)
        if len(b) < sz:
            raise EOFError("GGUF scalar EOF")
        return struct.unpack(_GGUF_UNPACK_FMT[vtype], b)[0]
    if vtype == 8:
        return _read_gguf_str(f, keep=keep)
    if vtype == 9:
        hdr = f.read(12)
        if len(hdr) < 12:
            raise EOFError("GGUF array EOF")
        elem_type, count = struct.unpack("<IQ", hdr)
        if elem_type in _GGUF_SCALAR_SIZES:
            f.seek(_GGUF_SCALAR_SIZES[elem_type] * count, os.SEEK_CUR)
            return count if keep else None
        if elem_type == 8:
            for _ in range(count):
                b = f.read(8)
                if len(b) < 8:
                    raise EOFError("GGUF str array EOF")
                n = struct.unpack("<Q", b)[0]
                f.seek(n, os.SEEK_CUR)
            return count if keep else None
        for _ in range(count):
            _read_or_skip_gguf_val(f, elem_type, keep=False)
        return count if keep else None
    raise ValueError(f"Unknown GGUF type {vtype}")


def _want_kv(key: str) -> bool:
    if key == "tokenizer.ggml.tokens":
        return True
    if any(key.startswith(p) for p in _WANTED_KV_PREFIXES):
        return True
    if any(key.endswith(s) for s in _WANTED_KV_SUFFIXES):
        return True
    return False


def _detect_diffusion_arch_from_tensors(tlist: list, shapes: dict, is_ggml: bool = False) -> str:
    """Tensör adları ve şekillerinden ana difüzyon mimarisini kesin çıkarır."""
    joined = " ".join(tlist[:120]).lower()
    tset = set(t.lower() for t in tlist)

    if any(k in joined for k in ("noise_refiner.", "context_refiner.", "cap_embedder.")):
        return "z_image"
    if "joint_blocks." in joined:
        return "sd35"
    if any(k in joined for k in ("transformer_blocks.0.img_mod", "img_mod.1.weight", "txt_mod.1.weight")):
        return "qwen_image"
    if "flux3." in joined or "ref_image_patch_embedder" in joined or "ref_image_refiner" in joined:
        return "flux3_klein"
    if "double_blocks." in joined or "single_blocks." in joined:
        if "distilled_guidance_layer" in joined:
            return "chroma"
        # FLUX.1 (16ch -> patch2x2 = 64) vs FLUX-2/3 Klein (32ch -> patch2x2 = 128)
        for tk, sh in shapes.items():
            if tk.lower().endswith("img_in.weight") and len(sh) >= 2:
                in_dim = sh[0] if is_ggml else sh[1]
                if in_dim == 128 or 128 in sh[:2]:
                    return "flux3_klein"
                if in_dim == 64:
                    return "flux"
        return "flux"
    if "patch_embedding." in joined and ("blocks.0.self_attn" in joined or "text_embedding." in joined):
        return "wan"
    if "model.diffusion_model.input_blocks." in joined or any(t.startswith("input_blocks.") for t in tset):
        # SDXL label_emb / conditioner.embedders.1 vs SD1.5
        if "label_emb" in joined or "conditioner.embedders.1" in joined:
            return "sdxl"
        return "sd15"
    if "transformer_blocks." in joined and ("adaln_single" in joined or "caption_projection" in joined):
        return "ltx"
    return ""


def _inspect_gguf(filepath: str) -> dict:
    kv = {}
    tensor_names = []
    tensor_shapes = {}
    has_tokenizer = False
    n_tensors = 0
    n_kv = 0

    with open(filepath, "rb") as f:
        if f.read(4) != b"GGUF":
            return {"ok": False}
        ver, n_tensors, n_kv = struct.unpack("<IQQ", f.read(20))
        if ver not in (2, 3) or n_kv > 1_000_000:
            return {"ok": False}

        for _ in range(n_kv):
            key = _read_gguf_str(f, keep=True)
            tb = f.read(4)
            if len(tb) < 4:
                break
            vtype = struct.unpack("<I", tb)[0]
            if key.startswith("tokenizer.ggml."):
                has_tokenizer = True
            keep = _want_kv(key)
            val = _read_or_skip_gguf_val(f, vtype, keep=keep)
            if keep and val is not None:
                kv[key] = val

        # Tüm tensör başlıklarını okumak çok hızlıdır (en fazla 1500 tensör tara)
        scan_limit = min(int(n_tensors), 1500)
        for _ in range(scan_limit):
            tname = _read_gguf_str(f, keep=True)
            nb = f.read(4)
            if len(nb) < 4:
                break
            ndims = struct.unpack("<I", nb)[0]
            if ndims > 8:
                break
            dims = list(struct.unpack(f"<{ndims}Q", f.read(8 * ndims))) if ndims else []
            f.seek(12, os.SEEK_CUR)  # ggml_type (4) + offset (8)
            tensor_names.append(tname)
            tl = tname.lower()
            if any(k in tl for k in (
                "img_in.weight", "txt_in.weight", "vector_in.", "y_embedder.",
                "patch_embedding.weight", "conv_in.weight", "conv1.weight",
                "conv2.bias", "conv1.bias", "decoder.conv1.bias",
                "token_embd.weight", "token_embedding.weight", "lora_", "cap_embedder",
            )):
                tensor_shapes[tname] = dims

    arch = str(kv.get("general.architecture") or "").lower().strip()
    gtype = str(kv.get("general.type") or "").lower().strip()
    gname = str(kv.get("general.name") or "").lower().strip()
    vocab_size = int(kv.get("tokenizer.ggml.tokens") or kv.get(f"{arch}.vocab_size") or 0)
    emb_dim = int(kv.get(f"{arch}.embedding_length") or 0)
    block_count = int(kv.get(f"{arch}.block_count") or 0)
    if emb_dim == 0:
        for k, v in kv.items():
            if k.endswith(".embedding_length") and isinstance(v, int):
                emb_dim = v
                break
    if block_count == 0:
        for k, v in kv.items():
            if k.endswith(".block_count") and isinstance(v, int):
                block_count = v
                break

    joined_t = " ".join(tensor_names[:160]).lower()
    is_vl = ("vl" in arch) or ("vl" in gname) or bool(kv.get("clip.has_vision_encoder"))

    kind = "unknown"
    dna_arch = arch
    vae_channels = 0
    is_3d_vae = False
    txt_in_dim = 0
    img_in_dim = 0
    vector_in_dim = 0
    is_3d_dit = False
    summary = ""

    # 1) LoRA / Adapter
    if gtype == "adapter" or any(".lora_a" in t.lower() or ".lora_b" in t.lower() or "lora_up" in t.lower() for t in tensor_names[:80]):
        kind = "lora"
        summary = "LoRA Adapter (GGUF)"

    # 2) Vision Projektör (mmproj)
    elif arch == "clip" or any(k.startswith("clip.vision.") for k in kv) or any(t.startswith(("v.blk.", "mm.", "visual.blocks.")) for t in tensor_names[:40]):
        kind = "mmproj"
        summary = "Vision Projector / mmproj (GGUF)"

    # 3) T5 / UMT5 Metin Kodlayıcı
    elif arch in ("t5", "t5encoder", "umt5") or ("enc.blk.0." in joined_t and "token_embd.weight" in joined_t):
        kind = "t5"
        dna_arch = "umt5" if (vocab_size >= 200000 or "umt5" in arch or "umt5" in gname) else "t5xxl"
        summary = f"{'UMT5-XXL' if dna_arch == 'umt5' else 'T5-XXL'} Encoder (dim={emb_dim or '?'})"

    # 4) CLIP-L / CLIP-G (GGUF)
    elif any("text_model.embeddings.token_embedding.weight" in t.lower() for t in tensor_names[:40]):
        dim = 0
        for tk, sh in tensor_shapes.items():
            if "token_embedding.weight" in tk.lower() and sh:
                dim = sh[0]
        emb_dim = emb_dim or dim
        kind = "clip_g" if emb_dim >= 1024 else "clip_l"
        dna_arch = kind
        summary = f"{'CLIP-G' if kind == 'clip_g' else 'CLIP-L'} (dim={emb_dim})"

    # 5) LLM / VLM Metin Kodlayıcı (token_embd + blk.0 veya bilinen LLM mimarisi)
    elif (arch in _LLM_ARCHS) or (has_tokenizer and ("token_embd.weight" in joined_t or "blk.0.attn_q." in joined_t)):
        kind = "llm"
        dna_arch = arch or "llm"
        if emb_dim == 0:
            for tk, sh in tensor_shapes.items():
                if tk.lower() == "token_embd.weight" and sh:
                    emb_dim = int(sh[0])
        tag = f"{dna_arch.upper()}"
        if emb_dim:
            tag += f" (dim={emb_dim})"
        summary = f"LLM/VLM Text Encoder: {tag}"

    # 6) VAE (GGUF)
    elif any("decoder.conv_in.weight" in t.lower() or "decoder.conv1.weight" in t.lower() for t in tensor_names[:80]) and not any(
        k in joined_t for k in ("double_blocks.", "joint_blocks.", "transformer_blocks.", "noise_refiner.", "model.diffusion_model.")
    ):
        kind = "vae"
        for tk, sh in tensor_shapes.items():
            tl = tk.lower()
            if tl.endswith("decoder.conv_in.weight") and len(sh) >= 4:
                vae_channels = int(sh[2])  # GGML [kW, kH, in_c, out_c]
            elif tl.endswith("decoder.conv1.weight") and len(sh) >= 5:
                vae_channels = int(sh[3])  # GGML [kW, kH, kT, in_c, out_c]
                is_3d_vae = True
        dna_arch = "vae_3d" if is_3d_vae else "vae_2d"
        summary = f"{'3D ' if is_3d_vae else ''}{vae_channels or '?'}-ch VAE (GGUF)"

    # 7) Ana Difüzyon Modeli (DiT / UNet)
    else:
        det_diff = _detect_diffusion_arch_from_tensors(tensor_names, tensor_shapes, is_ggml=True)
        if det_diff or arch in _DIFFUSION_ARCHS or (n_kv <= 12 and n_tensors >= 80 and not has_tokenizer):
            kind = "diffusion"
            dna_arch = det_diff or arch or "diffusion"
            for tk, sh in tensor_shapes.items():
                tl = tk.lower()
                if len(sh) >= 2:
                    if tl.endswith("txt_in.weight") or tl.endswith("cap_embedder.1.weight") or tl.endswith("cap_embedder.0.weight"):
                        txt_in_dim = int(sh[0])
                    elif tl.endswith("img_in.weight"):
                        img_in_dim = int(sh[0])
                    elif tl.endswith("vector_in.in_layer.weight") or tl.endswith("y_embedder.mlp.0.weight"):
                        vector_in_dim = int(sh[0])
                if tl.endswith("patch_embedding.weight") and len(sh) >= 5:
                    is_3d_dit = True
            extra = []
            if txt_in_dim:
                extra.append(f"txt_in={txt_in_dim}")
            if img_in_dim:
                extra.append(f"img_in={img_in_dim}")
            if vector_in_dim:
                extra.append(f"vec={vector_in_dim}")
            summary = f"Diffusion DiT/UNet ({dna_arch}" + (f", {', '.join(extra)}" if extra else "") + ")"

    return {
        "ok": True,
        "format": "GGUF",
        "kind": kind,
        "arch": dna_arch,
        "embed_dim": int(emb_dim or 0),
        "txt_in_dim": int(txt_in_dim or 0),
        "img_in_dim": int(img_in_dim or 0),
        "vector_in_dim": int(vector_in_dim or 0),
        "is_3d_dit": bool(is_3d_dit),
        "vae_channels": int(vae_channels or 0),
        "is_3d_vae": bool(is_3d_vae),
        "is_vl": bool(is_vl),
        "block_count": int(block_count or 0),
        "vocab_size": int(vocab_size or 0),
        "general_name": gname[:120],
        "n_tensors": int(n_tensors),
        "n_kv": int(n_kv),
        "summary": summary,
    }


def _inspect_safetensors(filepath: str) -> dict:
    with open(filepath, "rb") as f:
        hb = f.read(8)
        if len(hb) < 8:
            return {"ok": False}
        hlen = struct.unpack("<Q", hb)[0]
        if hlen <= 0 or hlen > 64_000_000:
            return {"ok": False}
        raw = f.read(hlen)
    hdr = json.loads(raw.decode("utf-8", "ignore"))
    meta = hdr.get("__metadata__") if isinstance(hdr.get("__metadata__"), dict) else {}
    keys = [k for k in hdr.keys() if k != "__metadata__"]
    shapes = {k: (hdr[k].get("shape") or []) for k in keys if isinstance(hdr.get(k), dict)}
    if not keys:
        return {"ok": False}

    low_keys = [k.lower() for k in keys]
    joined = " ".join(low_keys[:200])

    kind = "unknown"
    dna_arch = ""
    emb_dim = 0
    txt_in_dim = 0
    img_in_dim = 0
    vector_in_dim = 0
    is_3d_dit = False
    vae_channels = 0
    is_3d_vae = False
    vocab_size = 0
    summary = ""

    # 1) LoRA / Adapter
    lora_hits = sum(1 for k in low_keys[:120] if any(s in k for s in ("lora_up", "lora_down", "lora_a", "lora_b", "hada_w1", "lokr_w1", ".alpha")))
    if lora_hits >= max(3, min(len(low_keys), 120) // 4):
        kind = "lora"
        summary = "LoRA Adapter (SafeTensors)"

    # 2) ControlNet
    elif any(k.startswith(("controlnet_", "control_blocks.", "input_hint_block.")) for k in low_keys[:80]):
        kind = "controlnet"
        summary = "ControlNet (SafeTensors)"

    # 3) Upscaler (ESRGAN / RealESRGAN / SwinIR)
    elif any("rdb1." in k or "conv_first.weight" == k or "model.1.sub." in k for k in low_keys[:60]) and "decoder.conv_in.weight" not in low_keys:
        kind = "upscaler"
        summary = "Image Upscaler (SafeTensors)"

    # 4) CLIP Vision
    elif any("vision_model.embeddings.patch_embedding.weight" in k for k in low_keys) and not any("text_model.embeddings." in k for k in low_keys):
        kind = "clip_vision"
        dna_arch = "clip_vision"
        summary = "CLIP Vision Encoder"

    # 5) CLIP-L / CLIP-G Text Encoder
    elif any("text_model.embeddings.token_embedding.weight" in k for k in low_keys) and not any("double_blocks." in k or "model.diffusion_model." in k for k in low_keys[:80]):
        for k, sh in shapes.items():
            if "token_embedding.weight" in k.lower() and len(sh) >= 2:
                vocab_size = int(sh[0])
                emb_dim = int(sh[1])
                break
        kind = "clip_g" if emb_dim >= 1024 else "clip_l"
        dna_arch = kind
        summary = f"{'CLIP-G' if kind == 'clip_g' else 'CLIP-L'} (dim={emb_dim})"

    # 6) T5 / UMT5 Encoder
    elif any("encoder.block.0." in k for k in low_keys[:80]) and any(k.endswith("shared.weight") or "embed_tokens.weight" in k for k in low_keys[:80]):
        kind = "t5"
        for k, sh in shapes.items():
            if (k.endswith("shared.weight") or "embed_tokens.weight" in k.lower()) and len(sh) >= 2:
                vocab_size = int(sh[0])
                emb_dim = int(sh[1])
                break
        dna_arch = "umt5" if vocab_size >= 200000 else "t5xxl"
        summary = f"{'UMT5-XXL' if dna_arch == 'umt5' else 'T5-XXL'} (dim={emb_dim})"

    # 7) Ana Difüzyon Modeli (önce kontrol et ki tek-dosya checkpoint içindeki VAE ile karışmasın)
    elif any(s in joined for s in (
        "double_blocks.", "single_blocks.", "joint_blocks.", "transformer_blocks.",
        "noise_refiner.", "context_refiner.", "model.diffusion_model.", "patch_embedding.",
    )):
        det_diff = _detect_diffusion_arch_from_tensors(keys, shapes, is_ggml=False)
        kind = "diffusion"
        dna_arch = det_diff or "diffusion"
        for tk, sh in shapes.items():
            tl = tk.lower()
            if len(sh) >= 2:
                if tl.endswith("txt_in.weight") or tl.endswith("cap_embedder.1.weight") or tl.endswith("cap_embedder.0.weight"):
                    txt_in_dim = int(sh[1])
                elif tl.endswith("img_in.weight"):
                    img_in_dim = int(sh[1])
                elif tl.endswith("vector_in.in_layer.weight") or tl.endswith("y_embedder.mlp.0.weight"):
                    vector_in_dim = int(sh[1])
            if tl.endswith("patch_embedding.weight") and len(sh) >= 5:
                is_3d_dit = True
        extra = []
        if txt_in_dim:
            extra.append(f"txt_in={txt_in_dim}")
        if img_in_dim:
            extra.append(f"img_in={img_in_dim}")
        if vector_in_dim:
            extra.append(f"vec={vector_in_dim}")
        summary = f"Diffusion DiT/UNet ({dna_arch}" + (f", {', '.join(extra)}" if extra else "") + ")"

    # 8) VAE (2D: decoder.conv_in.weight | 3D Causal Wan/Qwen: conv1.weight + decoder.conv1.weight)
    elif any(k.endswith("decoder.conv_in.weight") or k.endswith("decoder.conv1.weight") for k in low_keys):
        kind = "vae"
        for k, sh in shapes.items():
            kl = k.lower()
            if kl.endswith("decoder.conv_in.weight") and len(sh) >= 4:
                vae_channels = int(sh[1])  # PyTorch [out_c, in_c, kH, kW]
                is_3d_vae = len(sh) >= 5
                break
            if kl.endswith("decoder.conv1.weight") and len(sh) >= 4:
                vae_channels = int(sh[1])  # PyTorch [out_c, in_c, kT, kH, kW]
                is_3d_vae = (len(sh) >= 5) or any(x.endswith("conv2.weight") or x.endswith("conv2.bias") for x in low_keys)
                break
        if not vae_channels:
            for k, sh in shapes.items():
                kl = k.lower()
                if kl.endswith("conv2.bias") and len(sh) >= 1 and int(sh[0]) in (4, 16, 32, 48, 64):
                    vae_channels = int(sh[0])
                    is_3d_vae = True
                    break
                if kl.endswith("conv1.bias") and not ("decoder." in kl or "encoder." in kl) and len(sh) >= 1 and int(sh[0]) in (32, 64, 96, 128):
                    vae_channels = int(sh[0]) // 2
                    is_3d_vae = True
                    break
        dna_arch = "vae_3d" if is_3d_vae else "vae_2d"
        summary = f"{'3D Causal ' if is_3d_vae else ''}{vae_channels or '?'}-ch VAE"

    # 9) LLM Text Encoder (SafeTensors formatında)
    elif any("model.embed_tokens.weight" in k for k in low_keys[:40]) and any("model.layers.0." in k for k in low_keys[:80]):
        kind = "llm"
        for k, sh in shapes.items():
            if k.lower().endswith("embed_tokens.weight") and len(sh) >= 2:
                vocab_size = int(sh[0])
                emb_dim = int(sh[1])
                break
        dna_arch = "llm"
        summary = f"LLM Text Encoder (dim={emb_dim})"

    return {
        "ok": True,
        "format": "SafeTensors",
        "kind": kind,
        "arch": dna_arch,
        "embed_dim": int(emb_dim or 0),
        "txt_in_dim": int(txt_in_dim or 0),
        "img_in_dim": int(img_in_dim or 0),
        "vector_in_dim": int(vector_in_dim or 0),
        "is_3d_dit": bool(is_3d_dit),
        "vae_channels": int(vae_channels or 0),
        "is_3d_vae": bool(is_3d_vae),
        "is_vl": False,
        "block_count": 0,
        "vocab_size": int(vocab_size or 0),
        "general_name": str(meta.get("modelspec.title") or meta.get("ss_output_name") or "").lower()[:120],
        "n_tensors": len(keys),
        "n_kv": len(meta),
        "summary": summary,
    }


def inspect_media_header(filepath: str) -> dict:
    """GGUF veya SafeTensors dosya başlığından kesin ikili DNA bilgisini önbellekli olarak döndürür."""
    global _CACHE_DIRTY
    p = Path(filepath)
    ext = p.suffix.lower()
    if ext not in (".gguf", ".safetensors") or not p.is_file():
        return {"ok": False}

    try:
        st = p.stat()
        ckey = f"{os.path.abspath(filepath)}|{st.st_size}|{st.st_mtime_ns}"
    except Exception:
        return {"ok": False}

    cache = _load_disk_cache()
    hit = cache.get(ckey)
    if isinstance(hit, dict) and hit.get("ok"):
        return hit

    try:
        res = _inspect_gguf(filepath) if ext == ".gguf" else _inspect_safetensors(filepath)
    except Exception:
        res = {"ok": False}

    if res.get("ok"):
        cache[ckey] = res
        _CACHE_DIRTY = True
    return res
