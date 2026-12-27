"""
Linux AI Studio — Evrensel Bileşen Havuzu & Tensör DNA Eşleştirici (Photo / Video / Music)
Her klasörü kapalı bir ada gibi görmek yerine diskteki tüm model ve tekil bileşen
(Dil Kodlayıcı, VAE, Audio Codec, CLIP, mmproj, LoRA) dosyalarını ikili başlık
Tensör DNA'sıyla tek merkezde eşleştirir:
  1) Ana model tarafında: eksik slot için önce diskteki diğer klasörlerde uyumlu
     dosya arar (0 MB symlink ile tek tıkla bağlama veya stüdyodan doğrudan seçme).
  2) Tekil bileşen tarafında: kullanıcının indirdiği tekil sansürsüz Dil Kodlayıcı
     veya VAE dosyasının hangi kurulu ana modellerle uyumlu olduğunu listeler ve
     tek tıkla hedef modellere bağlar.
  3) 4 durumlu net slot tablosu (Hazır / Diskte Var / HF'den İndir / Uyumsuz) üretir.
"""
import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from core.i18n import i18n
from core.media_bundle_analyzer import (
    validate_companion_compatibility,
    is_uncensored_name,
)
from core.model_detective import check_tensor_math_compatibility


MAIN_ROLE_KEYS = {"cmf_all", "main_dit", "main_music", "main"}
COMPANION_ROLE_KEYS = {
    "vae", "vlm_encoder", "t5", "clip_l", "clip_g", "clip_vision",
    "mmproj", "lora", "controlnet", "upscaler",
    "audio_codec", "text_embedding", "music_lm",
}

_SLOT_LABELS = {
    "main_model": ("Ana Model (DiT / UNet / Sentez)", "Primary Model (DiT / UNet / Synth)"),
    "vlm_encoder": ("Dil Kodlayıcı (LLM / VLM)", "Text Encoder (LLM / VLM)"),
    "t5": ("Metin Kodlayıcı (T5 / UMT5)", "Text Encoder (T5 / UMT5)"),
    "clip_l": ("CLIP-L Kodlayıcı", "CLIP-L Encoder"),
    "clip_g": ("CLIP-G Kodlayıcı", "CLIP-G Encoder"),
    "clip_vision": ("CLIP Vision (I2V)", "CLIP Vision (I2V)"),
    "mmproj": ("Vision Projektör (mmproj)", "Vision Projector (mmproj)"),
    "vae": ("VAE (Görsel / Video Çözücü)", "VAE (Image / Video Decoder)"),
    "audio_codec": ("Ses Codec / Vocoder (VAE)", "Audio Codec / Vocoder (VAE)"),
    "text_embedding": ("Metin Gömme (Text Embedding)", "Text Embedding Encoder"),
    "music_lm": ("Beste / Söz Planlayıcı LM", "Music Planner / Lyrics LM"),
}

_MISSING_KEY_TO_ROLE = {
    "flux_vae": "vae",
    "flux3_klein_vae": "vae",
    "qwen_image_vae": "vae",
    "qwen_image_21_vae": "vae",
    "sdxl_vae": "vae",
    "wan_vae": "vae",
    "hunyuan_vae": "vae",
    "ltx_vae": "vae",
    "ace_music_decoder": "audio_codec",
    "ace_step_dit": "main_model",
    "ace_step_vae": "audio_codec",
    "yue2_vae": "audio_codec",
    "music_codec": "audio_codec",
    "clip_l": "clip_l",
    "clip_g": "clip_g",
    "clip_vision_h": "clip_vision",
    "t5_xxl": "t5",
    "umt5_xxl": "t5",
    "qwen_vl_enc": "vlm_encoder",
    "qwen3_4b_enc": "vlm_encoder",
    "qwen3_8b_enc": "vlm_encoder",
    "qwen3_vl_4b_enc": "vlm_encoder",
    "qwen3_vl_8b_enc": "vlm_encoder",
    "hunyuan_llm_enc": "vlm_encoder",
    "ace_step_emb": "text_embedding",
    "ace_music_lm": "music_lm",
    "music_lm": "music_lm",
}


def slot_label(role_key: str) -> str:
    tr_s, en_s = _SLOT_LABELS.get(role_key, (role_key, role_key))
    return i18n.pick(tr_s, en_s)


def extract_bundle_primary_dna(bundle: dict) -> dict:
    """Paketin gerçek ana model dosyasının (asla VAE/Encoder/mmproj değil) ikili DNA'sını döndürür."""
    for f in (bundle.get("files") or []):
        rk = f.get("role_key", "")
        if rk in MAIN_ROLE_KEYS:
            dna = f.get("header_dna") or {}
            if dna.get("ok") and dna.get("kind") == "diffusion":
                return dna
    for f in (bundle.get("files") or []):
        if f.get("role_key") in MAIN_ROLE_KEYS and f.get("is_primary"):
            return f.get("header_dna") or {}
    return {}


def is_component_compatible_with_bundle(comp_fi: dict, target_bundle: dict) -> Tuple[bool, str]:
    """
    Tek merkezli uyumluluk sözleşmesi:
    Bir bileşen dosyasının (Encoder / VAE / CLIP / mmproj / Audio Codec) hedef ana model
    paketiyle hem aile hem ikili Tensör DNA açısından uyumlu olup olmadığını döndürür.
    """
    if not isinstance(comp_fi, dict) or not isinstance(target_bundle, dict):
        return False, ""
    if not target_bundle.get("has_main_model", True):
        return False, ""

    rk = str(comp_fi.get("role_key") or "")
    if rk not in COMPANION_ROLE_KEYS:
        return False, ""

    cat = str(target_bundle.get("category") or "").lower()
    fam_id = str(target_bundle.get("family_id") or "")
    folder_name = str(target_bundle.get("name") or Path(target_bundle.get("folder_path") or "").name)
    primary_dna = extract_bundle_primary_dna(target_bundle)
    comp_dna = comp_fi.get("header_dna") or {}
    fname = str(comp_fi.get("filename") or os.path.basename(comp_fi.get("path") or ""))

    # Kategori çapraz güvenliği: müzik audio_codec görsele, görsel 2D VAE müziğe uymaz
    if cat == "music" and rk in ("clip_l", "clip_g", "clip_vision", "controlnet", "upscaler", "mmproj"):
        return False, "Müzik modelleri görsel CLIP/mmproj bileşeni kullanmaz."
    if cat in ("photo", "video") and rk in ("audio_codec", "music_lm"):
        return False, "Görsel/Video modelleri müzik codec/LM bileşeni kullanmaz."

    # mmproj uyumu: yalnızca Vision LLM kullanan ailelerde (Qwen-Image / FLUX-3 Klein) anlamlıdır
    if rk == "mmproj":
        fn_low = fname.lower()
        fld_low = folder_name.lower()
        if fam_id == "qwen_image":
            is_v21 = ("2.1" in fld_low or "2_1" in fld_low)
            if is_v21 and ("qwen2.5" in fn_low or "qwen2_5" in fn_low):
                return False, "Qwen-Image 2.1 için Qwen3-VL mmproj gerekir."
            if (not is_v21) and ("qwen3" in fn_low):
                return False, "Qwen-Image 1.0 için Qwen2.5-VL mmproj gerekir."
            return ("qwen" in fn_low or "vl" in fn_low or comp_dna.get("kind") == "mmproj"), ""
        if fam_id == "flux3_klein":
            return ("qwen3" in fn_low or "klein" in fn_low or "flux" in fn_low), ""
        return False, "Bu model ailesi harici Vision Projektör (mmproj) kullanmaz."

    # Aile bazlı + ikili DNA kontrolü
    ok_fam, err_fam = validate_companion_compatibility(
        fam_id, cat, comp_fi, folder_name=folder_name, primary_dna=primary_dna
    )
    if not ok_fam:
        return False, err_fam

    # Evrensel tensör matematik denetimi (yeni/bilinmeyen modeller dahil)
    if primary_dna.get("ok") and comp_dna.get("ok"):
        ok_m, err_m = check_tensor_math_compatibility(
            primary_dna, comp_dna, rk, comp_name=fname, model_name=folder_name
        )
        if not ok_m:
            return False, err_m

    return True, ""


def _equivalent_roles(role_key: str) -> set:
    if role_key in ("vlm_encoder", "t5"):
        return {"vlm_encoder", "t5"}
    if role_key in ("vae", "audio_codec"):
        return {"vae", "audio_codec"}
    if role_key in ("text_embedding",):
        return {"text_embedding", "vlm_encoder"}
    return {role_key}


def collect_disk_companions_from_bundles(all_bundles: Sequence[dict], category: str = "") -> List[dict]:
    """
    Taranmış tüm paketlerden (ana modeller + tekil bileşen paketleri) benzersiz
    gerçek bileşen dosyalarını toplar (0 ekstra disk I/O — mevcut header_dna önbelleğini kullanır).
    """
    seen_real = set()
    out: List[dict] = []
    cat_low = (category or "").lower()

    for b in (all_bundles or []):
        b_cat = str(b.get("category") or "").lower()
        if cat_low and b_cat and b_cat != cat_low:
            # Photo <-> Video arasında paylaşılan encoder/VAE'lere izin ver (örn. Wan/Qwen/T5),
            # ancak Music ile karıştırma.
            if not ({cat_low, b_cat} <= {"photo", "video"}):
                continue
        b_name = str(b.get("name") or Path(b.get("folder_path") or "").name)
        b_folder = str(b.get("folder_path") or "")
        for f in (b.get("files") or []):
            if f.get("corrupt") or int(f.get("size_bytes") or 0) <= 0:
                continue
            rk = str(f.get("role_key") or "")
            if rk not in COMPANION_ROLE_KEYS:
                continue
            fp = str(f.get("path") or "")
            if not fp or not os.path.isfile(fp):
                continue
            try:
                rp = os.path.realpath(fp)
            except OSError:
                rp = os.path.abspath(fp)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            rec = dict(f)
            rec["source_bundle"] = b_name
            rec["source_folder"] = b_folder
            rec["real_path"] = rp
            out.append(rec)
    return out


def find_compatible_disk_components(
    target_bundle: dict,
    wanted_role: str,
    all_bundles: Sequence[dict],
    exclude_same_folder: bool = True,
) -> List[dict]:
    """
    Hedef ana model paketi için diskteki DİĞER klasörlerde bulunan matematiksel olarak
    uyumlu bileşen dosyalarını (VAE / Encoder / CLIP / mmproj / Audio Codec) döndürür.
    """
    if not target_bundle or not target_bundle.get("has_main_model", True):
        return []
    target_folder = os.path.abspath(str(target_bundle.get("folder_path") or ""))
    target_reals = set()
    for f in (target_bundle.get("files") or []):
        p = str(f.get("path") or "")
        if p:
            try:
                target_reals.add(os.path.realpath(p))
            except OSError:
                target_reals.add(os.path.abspath(p))

    eq_roles = _equivalent_roles(wanted_role)
    cat = str(target_bundle.get("category") or "").lower()
    prefer_unc = is_uncensored_name(str(target_bundle.get("name") or ""))

    matches: List[dict] = []
    for comp in collect_disk_companions_from_bundles(all_bundles, category=cat):
        if comp.get("role_key") not in eq_roles:
            continue
        if exclude_same_folder:
            sf = os.path.abspath(str(comp.get("source_folder") or ""))
            if sf == target_folder or comp.get("real_path") in target_reals:
                continue
        ok, _ = is_component_compatible_with_bundle(comp, target_bundle)
        if ok:
            matches.append(comp)

    def _rank(c: dict):
        fn_low = str(c.get("filename") or "").lower()
        unc = is_uncensored_name(fn_low + " " + str(c.get("source_bundle") or ""))
        unc_score = 0 if (unc == prefer_unc) else 1
        same_cat = 0 if (str(c.get("category") or "").lower() == cat) else 1
        return (same_cat, unc_score, int(c.get("size_bytes") or 0), fn_low)

    matches.sort(key=_rank)
    return matches


def find_compatible_models_for_component(
    comp_fi: dict,
    all_bundles: Sequence[dict],
    category: str = "",
) -> List[dict]:
    """
    Ters Eşleştirici: Tekil bir bileşen dosyasının (örn. sansürsüz Dil Kodlayıcı veya VAE)
    diskteki hangi kurulu ana modellerle uyumlu olduğunu listeler.
    Döner: [{"bundle": dict, "bundle_name": str, "folder_path": str, "already_linked": bool, "missing_this_role": bool}]
    """
    if not isinstance(comp_fi, dict):
        return []
    rk = str(comp_fi.get("role_key") or "")
    if rk not in COMPANION_ROLE_KEYS:
        return []
    src_path = str(comp_fi.get("path") or "")
    try:
        src_real = os.path.realpath(src_path) if src_path else ""
    except OSError:
        src_real = os.path.abspath(src_path) if src_path else ""
    src_folder = os.path.abspath(str(Path(src_path).parent)) if src_path else ""

    eq_roles = _equivalent_roles(rk)
    results = []
    for b in (all_bundles or []):
        if not b.get("has_main_model", True):
            continue
        if category and str(b.get("category") or "").lower() != category.lower():
            if not ({category.lower(), str(b.get("category") or "").lower()} <= {"photo", "video"}):
                continue
        b_folder = os.path.abspath(str(b.get("folder_path") or ""))
        if not b_folder or b_folder == src_folder:
            continue

        ok, _ = is_component_compatible_with_bundle(comp_fi, b)
        if not ok:
            continue

        already_linked = False
        has_valid_role = False
        for bf in (b.get("files") or []):
            bp = str(bf.get("path") or "")
            if bp:
                try:
                    if os.path.realpath(bp) == src_real or os.path.basename(bp) == os.path.basename(src_path):
                        already_linked = True
                except OSError:
                    pass
            if bf.get("role_key") in eq_roles and bf.get("compatible", True):
                has_valid_role = True

        results.append({
            "bundle": b,
            "bundle_name": str(b.get("name") or Path(b_folder).name),
            "folder_path": b_folder,
            "category": str(b.get("category") or ""),
            "family_label": str(b.get("family_label") or ""),
            "already_linked": already_linked,
            "missing_this_role": not has_valid_role,
        })

    # Önce bu role gerçekten ihtiyacı olan (eksik) modeller en üstte!
    results.sort(key=lambda r: (1 if r["already_linked"] else 0, 0 if r["missing_this_role"] else 1, r["bundle_name"].lower()))
    return results


def link_component_to_bundle(src_file_path: str, target_bundle_folder: str) -> Tuple[bool, str, str]:
    """
    Diskteki bir bileşen dosyasını hedef model klasörüne 0 MB sembolik bağlantı (symlink)
    olarak güvenli biçimde bağlar. Gerçek dosyaların üzerine asla yazmaz.
    Döner: (ok, dst_path, message)
    """
    src = Path(src_file_path)
    dst_dir = Path(target_bundle_folder)
    if not src.is_file():
        return False, "", i18n.pick(f"Kaynak dosya bulunamadı: {src_file_path}", f"Source file not found: {src_file_path}")
    if not dst_dir.is_dir():
        return False, "", i18n.pick(f"Hedef model klasörü bulunamadı: {target_bundle_folder}", f"Target bundle folder not found: {target_bundle_folder}")

    try:
        real_src = Path(os.path.realpath(str(src)))
    except OSError:
        real_src = src.resolve()

    dst = dst_dir / src.name
    if dst.is_symlink():
        try:
            if Path(os.path.realpath(str(dst))) == real_src:
                return True, str(dst), i18n.pick(f"Zaten bağlı: {dst.name}", f"Already linked: {dst.name}")
            dst.unlink()
        except OSError as exc:
            return False, "", str(exc)
    elif dst.exists():
        return True, str(dst), i18n.pick(f"Klasörde zaten mevcut: {dst.name}", f"Already exists in folder: {dst.name}")

    try:
        os.symlink(str(real_src), str(dst))
        return True, str(dst), i18n.pick(
            f"🔗 0 MB symlink ile bağlandı: {dst.name} → {dst_dir.name}",
            f"🔗 Linked via 0 MB symlink: {dst.name} → {dst_dir.name}",
        )
    except OSError as exc:
        return False, "", i18n.pick(f"Symlink oluşturulamadı: {exc}", f"Failed to create symlink: {exc}")


def build_slot_status_matrix(bundle: dict, all_bundles: Sequence[dict]) -> List[dict]:
    """
    Bir model paketi için 4 durumlu slot tablosu üretir:
      - 'ready'       : 🟢 Klasörde uyumlu dosya mevcut
      - 'disk_match'  : 🔗 Eksik ama diskinizdeki başka bir klasörde uyumlu dosya var (0 MB Bağla)
      - 'missing'     : ⬇️ Eksik (HF'den indirilebilir)
      - 'incompatible': ❌ Klasörde yalnızca uyumsuz dosya var (silinmeli + yenisi bağlanmalı/indirilmeli)
    """
    files = list(bundle.get("files") or [])
    missing_specs = list(bundle.get("missing_components") or [])
    has_main = bool(bundle.get("has_main_model", True))

    slots: List[dict] = []

    # 1) Ana Model Slotu
    main_ok = [f for f in files if f.get("role_key") in MAIN_ROLE_KEYS and not f.get("corrupt", False)]
    main_corrupt = [f for f in files if f.get("role_key") in MAIN_ROLE_KEYS and f.get("corrupt", False)]
    if has_main and main_ok:
        slots.append({
            "role_key": "main_model",
            "role_label": slot_label("main_model"),
            "state": "ready",
            "local_files": main_ok,
            "incompatible_files": [],
            "corrupt_files": main_corrupt,
            "disk_matches": [],
            "missing_spec": None,
        })
    elif main_corrupt:
        slots.append({
            "role_key": "main_model",
            "role_label": slot_label("main_model"),
            "state": "corrupt",
            "local_files": [],
            "incompatible_files": [],
            "corrupt_files": main_corrupt,
            "disk_matches": [],
            "missing_spec": None,
        })
    else:
        slots.append({
            "role_key": "main_model",
            "role_label": slot_label("main_model"),
            "state": "missing",
            "local_files": [],
            "incompatible_files": [],
            "corrupt_files": [],
            "disk_matches": [],
            "missing_spec": None,
        })

    if not has_main:
        return slots

    # 2) Mevcut veya eksik tüm yardımcı bileşen rollerini topla
    handled_roles = set()
    # Önce klasördeki bileşen rollerini grupla
    for rk in ("vlm_encoder", "t5", "clip_l", "clip_g", "clip_vision", "mmproj", "vae", "audio_codec", "text_embedding", "music_lm"):
        ok_list = [f for f in files if f.get("role_key") == rk and f.get("compatible", True) and not f.get("corrupt", False)]
        corrupt_list = [f for f in files if f.get("role_key") == rk and f.get("corrupt", False)]
        bad_list = [f for f in files if f.get("role_key") == rk and not f.get("compatible", True) and not f.get("corrupt", False)]
        if not ok_list and not bad_list and not corrupt_list:
            continue
        handled_roles.add(rk)
        if ok_list:
            slots.append({
                "role_key": rk,
                "role_label": slot_label(rk),
                "state": "ready",
                "local_files": ok_list,
                "incompatible_files": bad_list,
                "corrupt_files": corrupt_list,
                "disk_matches": [],
                "missing_spec": None,
            })
        elif corrupt_list and not bad_list:
            disk_m = find_compatible_disk_components(bundle, rk, all_bundles)
            slots.append({
                "role_key": rk,
                "role_label": slot_label(rk),
                "state": "corrupt",
                "local_files": [],
                "incompatible_files": [],
                "corrupt_files": corrupt_list,
                "disk_matches": disk_m,
                "missing_spec": None,
            })
        else:
            disk_m = find_compatible_disk_components(bundle, rk, all_bundles)
            slots.append({
                "role_key": rk,
                "role_label": slot_label(rk),
                "state": "incompatible",
                "local_files": [],
                "incompatible_files": bad_list,
                "corrupt_files": corrupt_list,
                "disk_matches": disk_m,
                "missing_spec": None,
            })

    # 3) Eksik (missing_components) listesini ekle ve diskteki uyumlu dosyalarla zenginleştir
    for ms in missing_specs:
        mkey = str(ms.get("key") or "")
        rk = _MISSING_KEY_TO_ROLE.get(mkey, "")
        if not rk:
            if "vae" in mkey:
                rk = "vae"
            elif "enc" in mkey:
                rk = "vlm_encoder"
            else:
                rk = "vae"
        disk_m = find_compatible_disk_components(bundle, rk, all_bundles)
        existing_bad = next((s for s in slots if s["role_key"] == rk and s["state"] == "incompatible"), None)
        if existing_bad is not None:
            existing_bad["missing_spec"] = ms
            if not existing_bad["disk_matches"]:
                existing_bad["disk_matches"] = disk_m
            continue
        if rk in handled_roles:
            continue
        handled_roles.add(rk)
        slots.append({
            "role_key": rk,
            "role_label": ms.get("role_label") or slot_label(rk),
            "state": "disk_match" if disk_m else "missing",
            "local_files": [],
            "incompatible_files": [],
            "disk_matches": disk_m,
            "missing_spec": ms,
        })

    return slots
