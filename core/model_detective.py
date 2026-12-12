"""
Linux AI Studio — Evrensel Model Dedektifi (Zero-Hardcode Tensör DNA & HF README Çözümleyici)
Hiç duymadığımız, gelecekte çıkacak yepyeni görsel / video / müzik modelleri için bile:
  1) İkili başlık tensör şekillerinden (txt_in_dim, img_in_dim, vector_in_dim, is_3d_dit)
     matematiksel olarak uyumlu/uyumsuz Encoder ve VAE boyutlarını nokta atışı tespit eder.
  2) Hugging Face README.md ve base_model bilgisindeki gerçek VAE / Encoder / LoRA bağlantılarını
     otomatik ayıklayıp tek tıkla indirilebilir kartlara dönüştürür.
  3) Kullanıcının diskindeki mevcut dosyalardan matematiksel olarak uyumlu bileşenleri bulur.
"""
import os
import re
from pathlib import Path
from urllib.parse import unquote

from core.gguf_metadata import infer_quant_from_name
from core.media_header_inspector import inspect_media_header


def _pick_msg(tr_s: str, en_s: str) -> str:
    try:
        from core.i18n import i18n
        return i18n.pick(tr_s, en_s)
    except Exception:
        return tr_s


# ---------------------------------------------------------------------------
# 1) EVRENSEL MATEMATİKSEL TENSÖR DNA UYUMLULUK DENETLEYİCİSİ
# ---------------------------------------------------------------------------

def _describe_expected_encoder(txt_in_dim: int, vector_in_dim: int = 0) -> str:
    known = {
        12288: "Qwen3-8B (4096d × 3 katman)",
        7680: "Qwen3-4B (2560d × 3 katman)",
        15360: "Mistral-Small-24B (5120d × 3 katman)",
        2560: "Qwen3-4B (2560d)",
        3584: "Qwen2.5-VL-7B (3584d)",
        4096: "T5-XXL / Qwen3-8B (4096d)" if vector_in_dim else "4096d Dil Kodlayıcı (Qwen3-8B / T5-XXL)",
    }
    if txt_in_dim in known:
        return known[txt_in_dim]
    if txt_in_dim > 0 and txt_in_dim % 3 == 0 and (txt_in_dim // 3) in (2048, 2560, 3072, 3584, 4096, 5120):
        return f"{txt_in_dim // 3}d Dil Kodlayıcı (3 katman → {txt_in_dim})"
    return f"{txt_in_dim}d Dil Kodlayıcı"


def check_tensor_math_compatibility(
    primary_dna: dict,
    comp_dna: dict,
    role_key: str,
    comp_name: str = "",
    model_name: str = "",
) -> tuple:
    """
    Model adı sabit kodlu listede OLMASA BİLE ana difüzyon dosyasının tensör boyutları ile
    ek bileşenin (Encoder / VAE / CLIP) tensör boyutlarını matematiksel olarak doğrular.
    Dönüş: (is_compatible: bool, reason: str)
    """
    if not isinstance(primary_dna, dict) or not primary_dna.get("ok"):
        return True, ""
    if not isinstance(comp_dna, dict) or not comp_dna.get("ok"):
        return True, ""

    txt_in = int(primary_dna.get("txt_in_dim") or 0)
    img_in = int(primary_dna.get("img_in_dim") or 0)
    vec_in = int(primary_dna.get("vector_in_dim") or 0)
    is_3d_dit = bool(primary_dna.get("is_3d_dit", False))
    m_lbl = model_name or primary_dna.get("arch") or "Model"
    c_lbl = comp_name or comp_dna.get("summary") or role_key

    # A) Dil Kodlayıcı (LLM / VLM / T5) matematiksel boyut uyumu
    if role_key in ("vlm_encoder", "t5") and txt_in > 0:
        e_dim = int(comp_dna.get("embed_dim") or 0)
        if e_dim > 0:
            # Doğrudan eşleşme (txt_in == embed_dim) veya çoklu gizli katman birleştirme (2x / 3x / 4x)
            exact_or_mult = (txt_in == e_dim) or (txt_in % e_dim == 0 and (txt_in // e_dim) in (2, 3, 4))
            if not exact_or_mult:
                exp_desc = _describe_expected_encoder(txt_in, vec_in)
                return False, _pick_msg(
                    f"⚠ Tensör Boyut Uyumsuzluğu: '{m_lbl}' (txt_in={txt_in}) için {exp_desc} gerekir; '{c_lbl}' ({e_dim}d) matematiksel olarak uyumsuz.",
                    f"⚠ Tensor Dimension Mismatch: '{m_lbl}' (txt_in={txt_in}) requires {exp_desc}; '{c_lbl}' ({e_dim}d) is mathematically incompatible.",
                )

    # B) VAE kanal sayısı ve 2D/3D uyumu
    if role_key == "vae":
        v_ch = int(comp_dna.get("vae_channels") or 0)
        v_3d = bool(comp_dna.get("is_3d_vae", False))
        p_arch = str(primary_dna.get("arch") or "").lower()
        m_low = str(m_lbl or "").lower()
        is_qwen_21 = ("qwen" in m_low and ("2.1" in m_low or "2_1" in m_low)) or (p_arch == "qwen_image" and img_in == 256)
        if is_qwen_21 and v_ch > 0:
            if v_ch != 64:
                return False, _pick_msg(
                    f"⚠ VAE Kanal Uyumsuzluğu: '{m_lbl}' (Qwen-Image 2.1) 64-kanallı VAE (qwen_image_2.1_vae_bf16.safetensors) gerektirir; '{c_lbl}' {v_ch}-kanallı.",
                    f"⚠ VAE Channel Mismatch: '{m_lbl}' (Qwen-Image 2.1) requires 64-channel VAE (qwen_image_2.1_vae_bf16.safetensors); '{c_lbl}' is {v_ch}-channel.",
                )
        elif img_in in (64, 128, 256) and v_ch > 0:
            # 2x2 patchify (8x VAE: 64->16ch, 128->32ch, 256->64ch) VEYA 1x1 patchify (16x VAE: 64->64ch)
            if p_arch in ("flux", "chroma", "z_image"):
                allowed = (16,) if img_in == 64 else (img_in // 4,)
            elif p_arch == "flux3_klein":
                allowed = (32,) if img_in == 128 else (img_in // 4,)
            else:
                allowed = (img_in // 4, img_in)
            if v_ch not in allowed:
                exp_str = "/".join(str(x) for x in allowed)
                return False, _pick_msg(
                    f"⚠ VAE Kanal Uyumsuzluğu: '{m_lbl}' (img_in={img_in}) {exp_str}-kanallı VAE gerektirir; '{c_lbl}' {v_ch}-kanallı.",
                    f"⚠ VAE Channel Mismatch: '{m_lbl}' (img_in={img_in}) requires a {exp_str}-channel VAE; '{c_lbl}' is {v_ch}-channel.",
                )
        if is_3d_dit and v_ch > 0 and not v_3d:
            return False, _pick_msg(
                f"⚠ 3D Video VAE Gerekli: '{m_lbl}' 3D video difüzyon modelidir; '{c_lbl}' 2D görsel VAE'dir.",
                f"⚠ 3D Video VAE Required: '{m_lbl}' is a 3D video diffusion model; '{c_lbl}' is a 2D image VAE.",
            )

    # C) Pooled CLIP (vector_in) kontrolü
    if role_key == "clip_g" and vec_in == 768:
        return False, _pick_msg(
            f"⚠ CLIP-G Gerekmiyor: '{m_lbl}' (vector_in=768) yalnızca CLIP-L (768d) kullanır.",
            f"⚠ CLIP-G Not Used: '{m_lbl}' (vector_in=768) only uses CLIP-L (768d).",
        )

    return True, ""


# ---------------------------------------------------------------------------
# 2) BİLİNMEYEN / YENİ MODELLER İÇİN TENSÖR DNA'DAN EKSİK BİLEŞEN ÇIKARIMI
# ---------------------------------------------------------------------------

def infer_missing_from_tensor_dna(primary_dna: dict, present_roles: set, category: str) -> tuple:
    """
    Yerleşik aile kataloğumuzda olmayan yepyeni bir modelin (generic_photo / generic_video)
    ikili başlık tensörlerinden eksik bileşen anahtarlarını ve/veya dinamik DNA reçetelerini çıkarır.
    Dönüş: (catalog_keys: list[str], custom_specs: list[dict])
    """
    catalog_keys = []
    custom_specs = []
    if not isinstance(primary_dna, dict) or not primary_dna.get("ok") or primary_dna.get("kind") != "diffusion":
        return catalog_keys, custom_specs

    txt_in = int(primary_dna.get("txt_in_dim") or 0)
    img_in = int(primary_dna.get("img_in_dim") or 0)
    vec_in = int(primary_dna.get("vector_in_dim") or 0)
    is_3d_dit = bool(primary_dna.get("is_3d_dit", False))

    # 1) VAE çıkarımı
    if "vae" not in present_roles:
        if is_3d_dit or category == "video":
            catalog_keys.append("wan_vae")
        elif img_in == 128:
            catalog_keys.append("flux3_klein_vae")
        elif img_in == 64:
            catalog_keys.append("flux_vae")
        elif img_in > 0 and img_in % 4 == 0:
            exp_ch = img_in // 4
            custom_specs.append({
                "key": f"dna_vae_{exp_ch}ch",
                "role_label": f"Image VAE ({exp_ch}-ch • Tensor DNA)",
                "desc_en": f"Detected from binary tensor header (img_in={img_in}): requires a {exp_ch}-channel VAE. Use 'Scan HF Repo' to fetch the matching file.",
                "variations": [],
            })

    # 2) Dil Kodlayıcı (Encoder) çıkarımı
    if "vlm_encoder" not in present_roles and "t5" not in present_roles:
        if txt_in == 12288:
            catalog_keys.append("qwen3_8b_enc")
        elif txt_in in (7680, 2560):
            catalog_keys.append("qwen3_vl_4b_enc")
        elif txt_in == 3584:
            catalog_keys.append("qwen_vl_enc")
        elif txt_in == 4096:
            catalog_keys.append("t5_xxl" if vec_in else "qwen3_8b_enc")
        elif txt_in > 0:
            exp_desc = _describe_expected_encoder(txt_in, vec_in)
            custom_specs.append({
                "key": f"dna_enc_{txt_in}",
                "role_label": f"Text Encoder ({exp_desc} • Tensor DNA)",
                "desc_en": f"Detected from binary tensor header (txt_in={txt_in}): requires {exp_desc}. Use 'Scan HF Repo' to fetch from Hugging Face.",
                "variations": [],
            })

    # 3) Pooled CLIP çıkarımı
    if vec_in == 768 and "clip_l" not in present_roles:
        catalog_keys.append("clip_l")
    elif vec_in == 2048:
        if "clip_l" not in present_roles:
            catalog_keys.append("clip_l")
        if "clip_g" not in present_roles:
            catalog_keys.append("clip_g")

    return catalog_keys, custom_specs


# ---------------------------------------------------------------------------
# 3) HUGGING FACE README.md OTOMATİK BİLEŞEN LİNKİ ÇÖZÜMLEYİCİ
# ---------------------------------------------------------------------------

_HF_FILE_URL_RE = re.compile(
    r"https?://huggingface\.co/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:blob|resolve)/main/([^\s\)\"'<>]+\.(?:safetensors|gguf|pt|pth|ckpt))",
    re.IGNORECASE,
)


def _classify_readme_link_role(rpath: str, category: str) -> str:
    low = (rpath or "").lower()
    fname = os.path.basename(low)
    if any(k in low for k in ("lora", "lycoris", "adapter")):
        return "lora"
    if any(k in low for k in ("vae", "dcae")) or re.match(r"^ae([._-]|$)", fname) or (
        category == "music" and any(k in low for k in ("vocoder", "codec", "xcodec"))
    ):
        return "vae"
    if any(k in low for k in (
        "text_encoder", "text-encoder", "encoder", "t5", "umt5", "clip",
        "qwen3-", "qwen3_", "qwen2.5", "qwen_2.5", "llava", "llama", "mistral", "gemma",
    )):
        return "encoder"
    return ""


def extract_companions_from_readme(readme_text: str, repo_id: str, category: str) -> list:
    """
    Herhangi bir Hugging Face README.md içindeki doğrudan VAE / Encoder / LoRA indirme linklerini
    ayıklayıp HF çekmecesi için hazır bileşen grupları döndürür.
    """
    if not readme_text or category not in ("photo", "video", "music"):
        return []

    by_group = {"encoder": [], "vae": [], "lora": []}
    seen = set()
    cur_repo_low = (repo_id or "").strip().lower()

    for m in _HF_FILE_URL_RE.finditer(readme_text):
        rid = m.group(1).strip()
        rpath = unquote(m.group(2).strip().split("?", 1)[0])
        sig = (rid.lower(), rpath.lower())
        if sig in seen:
            continue
        seen.add(sig)

        role_g = _classify_readme_link_role(rpath, category)
        if not role_g:
            continue
        # Aynı repodaki ana dosyaları tekrar ekleme (zaten dosya listesinde var)
        if rid.lower() == cur_repo_low and role_g not in ("vae", "encoder", "lora"):
            continue

        fname = os.path.basename(rpath)
        ext = Path(fname).suffix.lower()
        fmt = "GGUF" if ext == ".gguf" else ("SafeTensors" if ext == ".safetensors" else ext.lstrip(".").upper())
        q = infer_quant_from_name(fname) or fmt
        is_unc = any(k in f"{rid} {fname}".lower() for k in ("uncensored", "abliterated", "heretic", "nsfw"))
        by_group[role_g].append({
            "label": f"{fname}  ({rid})",
            "quant": q,
            "format": fmt,
            "size": "HF README",
            "repo_id": rid,
            "rpath": rpath,
            "uncensored": is_unc,
        })

    label_map = {
        "encoder": (
            "README Text / Audio Encoder" if category == "music" else "README Text / LLM Encoder"
        ),
        "vae": (
            "README Audio VAE / Codec" if category == "music"
            else ("README Video 3D VAE" if category == "video" else "README Image VAE")
        ),
        "lora": "README LoRA / Adapter (Optional)",
    }

    groups = []
    for rg in ("encoder", "vae", "lora"):
        items = by_group[rg]
        if not items:
            continue
        groups.append({
            "key": f"readme_{rg}",
            "role_group": rg,
            "role_label": label_map[rg],
            "desc_en": f"Automatically discovered from this model's Hugging Face README.md ({len(items)} link(s)).",
            "optional": (rg == "lora"),
            "has_uncensored": any(v.get("uncensored") for v in items),
            "variations": items[:10],
            "from_readme": True,
        })
    return groups


# ---------------------------------------------------------------------------
# 4) DİSKTE TENSÖR DNA İLE UYUMLU MEVCUT BİLEŞEN BULUCU (0 MB SYMLINK)
# ---------------------------------------------------------------------------

def find_local_compatible_by_dna(primary_dna: dict, role_key: str, search_roots: list, max_scan: int = 300) -> list:
    """
    Kullanıcının diskindeki Photo/Video/LLM klasörlerinde, verilen difüzyon modelinin
    tensör DNA'sına matematiksel olarak uyan mevcut Encoder/VAE dosyalarını bulur.
    """
    if not isinstance(primary_dna, dict) or not primary_dna.get("ok"):
        return []
    want_kind = "vae" if role_key == "vae" else ("llm" if role_key == "vlm_encoder" else role_key)
    matches = []
    seen = set()
    scanned = 0

    for root in (search_roots or []):
        if not root or not os.path.isdir(root):
            continue
        for cur, _dirs, files in os.walk(root):
            for fn in files:
                if not fn.lower().endswith((".gguf", ".safetensors")):
                    continue
                scanned += 1
                if scanned > max_scan:
                    return matches
                fp = os.path.abspath(os.path.join(cur, fn))
                if fp in seen:
                    continue
                seen.add(fp)
                dna = inspect_media_header(fp)
                if not dna.get("ok"):
                    continue
                if want_kind == "vae" and dna.get("kind") != "vae":
                    continue
                if want_kind in ("llm", "t5") and dna.get("kind") not in ("llm", "t5"):
                    continue
                ok_m, _ = check_tensor_math_compatibility(primary_dna, dna, role_key, comp_name=fn)
                if ok_m:
                    matches.append({"path": fp, "filename": fn, "dna": dna})
    return matches
