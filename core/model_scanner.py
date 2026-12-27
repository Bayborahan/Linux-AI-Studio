import os
import re
import json
from pathlib import Path
from core.gguf_metadata import analyze_model_file
from core.hf.smart_helper import quick_check_model_file_integrity

VALID_EXTENSIONS = (".gguf", ".cmf", ".safetensors", ".onnx", ".pt", ".pth", ".bin")
IGNORE_FILENAMES = {
    "training_args.bin", "optimizer.pt", "scheduler.pt",
    "rng_state.pth", "scaler.pt", "tokenizer.bin", "vocab.bin"
}
IGNORE_SUFFIXES = (".part", ".tmp", ".incomplete", ".download", ".bak")
METADATA_CACHE_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/metadata_cache.json"))


def build_model_target_dir(category_root: str, publisher: str, model_repo: str, quant_subdir: str = "", create: bool = False) -> Path:
    """
    LM Studio / Hugging Face standart klasör düzeni:
      <category_root>/<publisher>/<model_repo>[/<quant_subdir>]
    Not: Sadece indirme gerçekten başlatıldığında create=True verilmelidir;
    HF kartında quantlar arasında gezinirken boş klasör oluşturmamalıdır!
    """
    def _clean(part: str) -> str:
        return re.sub(r"[^\w.\-+]+", "_", (part or "").strip()).strip("_") or "unknown"

    base = Path(category_root) / _clean(publisher) / _clean(model_repo)
    if quant_subdir:
        base = base / _clean(quant_subdir)
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


class ModelScanner:
    _cache_mem = None

    @classmethod
    def invalidate_cache(cls):
        cls._cache_mem = None

    @classmethod
    def _load_cache(cls) -> dict:
        if cls._cache_mem is not None:
            return cls._cache_mem
        if METADATA_CACHE_PATH.is_file():
            try:
                data = json.loads(METADATA_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cls._cache_mem = data
                    return cls._cache_mem
            except Exception:
                pass
        cls._cache_mem = {}
        return cls._cache_mem

    @classmethod
    def _save_cache(cls):
        if cls._cache_mem is None:
            return
        try:
            METADATA_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            METADATA_CACHE_PATH.write_text(
                json.dumps(cls._cache_mem, ensure_ascii=False),
                encoding="utf-8"
            )
        except Exception:
            pass

    @staticmethod
    def _extract_hierarchy(root_path: Path, file_path: Path) -> tuple:
        """
        <root>/<publisher>/<model_folder>[/<quant_folder>]/<file> yapısından
        (publisher, model_folder, quant_folder) üçlüsünü çıkarır.
        """
        try:
            rel_parts = file_path.relative_to(root_path).parts
        except ValueError:
            return "", file_path.parent.name, ""

        # rel_parts son elemanı dosya adıdır
        dirs = rel_parts[:-1]
        if len(dirs) >= 3:
            return dirs[0], dirs[1], dirs[2]
        if len(dirs) == 2:
            return dirs[0], dirs[1], ""
        if len(dirs) == 1:
            return "", dirs[0], ""
        return "", "", ""

    @classmethod
    def scan_directory(cls, directory: str, category: str = "llm") -> list:
        """
        LM Studio ve Hugging Face çok katmanlı klasör yapısını (sembolik bağlar dahil) tarar:
          <root>/<publisher>/<model_repo>[/<quant>]/<files>
        - Parçalı GGUF ve SafeTensors dosyalarını tek model kartında birleştirir.
        - Aynı klasör veya bir üst klasördeki mmproj dosyalarını eşleştirir.
        - Metadata önbelleği ile büyük koleksiyonlarda bile anlık listeleme sağlar.
        """
        if not directory or not os.path.isdir(directory):
            return []

        root_path = Path(directory)
        raw_files = []
        visited_inodes = set()

        for cur_root, dirnames, filenames in os.walk(directory, followlinks=True):
            # Döngüsel sembolik bağ koruması
            try:
                st = os.stat(cur_root)
                ino = (st.st_dev, st.st_ino)
                if ino in visited_inodes:
                    dirnames[:] = []
                    continue
                visited_inodes.add(ino)
            except OSError:
                dirnames[:] = []
                continue

            # İçerdeki gizli sistem/cache klasörlerini atla (.git, .cache, .huggingface vb.)
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]

            for fname in filenames:
                low = fname.lower()
                if low.startswith(".") or low in IGNORE_FILENAMES or low.endswith(IGNORE_SUFFIXES):
                    continue
                if not any(low.endswith(ext) for ext in VALID_EXTENSIONS):
                    continue
                fp = Path(cur_root) / fname
                try:
                    fsize = fp.stat().st_size
                except OSError:
                    if os.path.islink(fp):
                        fsize = 0
                    else:
                        continue
                # Çok küçük yardımcı .bin/.pt dosyalarını ele (0 bayt bozuk dosyaları ASLA atlama!)
                if low.endswith((".bin", ".pt", ".pth")) and 0 < fsize < 100 * 1024:
                    continue
                raw_files.append((fp, fsize))

        # mmproj dosyalarını dizin bazında topla
        mmproj_by_dir = {}
        model_files = []
        for fp, fsize in raw_files:
            if "mmproj" in fp.name.lower():
                mmproj_by_dir.setdefault(str(fp.parent), []).append(str(fp))
            else:
                model_files.append((fp, fsize))

        # Parçalı GGUF ve SafeTensors dosyalarını grupla (örn. -00001-of-00004.gguf / .safetensors)
        split_pattern = re.compile(r"^(.*)-(\d{4,5})-of-(\d{4,5})\.(gguf|safetensors)$", re.IGNORECASE)
        split_groups = {}
        standalone_files = []

        for fp, fsize in model_files:
            m = split_pattern.match(fp.name)
            if m:
                key = (str(fp.parent), m.group(1).lower(), m.group(4).lower())
                part_idx = int(m.group(2))
                split_groups.setdefault(key, []).append((part_idx, fp, fsize))
            else:
                standalone_files.append((fp, fsize))

        cache = cls._load_cache()
        cache_dirty = False
        models = []

        def _get_or_analyze(fp: Path, total_sz: int, parts_cnt: int = 1, missing_shards: list = None, corrupt_parts: list = None) -> dict:
            nonlocal cache_dirty
            paired_mm = cls._find_matching_mmproj(fp, mmproj_by_dir)
            pub, m_folder, q_folder = cls._extract_hierarchy(root_path, fp)
            try:
                mtime = int(fp.stat().st_mtime)
            except OSError:
                mtime = 0
            ok_int, c_code, c_reason = quick_check_model_file_integrity(fp)
            if corrupt_parts:
                ok_int = False
                c_code = corrupt_parts[0][1]
                c_reason = f"{os.path.basename(corrupt_parts[0][0])}: {corrupt_parts[0][2]}"
            m_shards = list(missing_shards or [])
            ckey = f"v8|{fp}|{category}|{mtime}|{total_sz}|{paired_mm}|{pub}|{m_folder}|{q_folder}|{parts_cnt}|{ok_int}|{c_code}|{len(m_shards)}"
            cached = cache.get(ckey)
            if isinstance(cached, dict):
                info = dict(cached)
            else:
                info = analyze_model_file(
                    str(fp),
                    category=category,
                    total_size_bytes=total_sz,
                    paired_mmproj=paired_mm,
                    publisher=pub,
                    model_folder=m_folder,
                    quant_folder=q_folder,
                    parts_count=parts_cnt
                )
                if parts_cnt > 1:
                    info["parts_count"] = parts_cnt
                info["corrupt"] = not ok_int
                info["corrupt_code"] = "" if ok_int else c_code
                info["corrupt_reason"] = "" if ok_int else c_reason
                info["missing_shards"] = m_shards
                info["guessed_repo"] = f"{pub}/{m_folder}" if (pub and m_folder) else ""
                cache[ckey] = info
                cache_dirty = True
            return info

        for fp, fsize in standalone_files:
            models.append(_get_or_analyze(fp, fsize, parts_cnt=1))

        for (_, stem_l, ext_l), parts in split_groups.items():
            parts.sort(key=lambda x: x[0])
            first_fp = parts[0][1]
            total_sz = sum(sz for _, _, sz in parts)
            m0 = split_pattern.match(first_fp.name)
            m_shards = []
            if m0:
                orig_stem, pad_len, tot_n, orig_ext = m0.group(1), len(m0.group(2)), int(m0.group(3)), m0.group(4)
                found_idxs = {idx for idx, _, _ in parts}
                if 1 < tot_n <= 128:
                    for idx_i in range(1, tot_n + 1):
                        if idx_i not in found_idxs:
                            m_shards.append(f"{orig_stem}-{idx_i:0{pad_len}d}-of-{tot_n:0{pad_len}d}.{orig_ext}")
            c_parts = []
            for _, pfp, _ in parts:
                ok_p, pc, pr = quick_check_model_file_integrity(pfp)
                if not ok_p:
                    c_parts.append((str(pfp), pc, pr))
            models.append(_get_or_analyze(first_fp, total_sz, parts_cnt=len(parts), missing_shards=m_shards, corrupt_parts=c_parts))

        if cache_dirty:
            cls._save_cache()

        models.sort(key=lambda x: ((x.get("publisher") or "zzz").lower(), x["name"].lower()))
        return models

    _COMPONENT_SUBDIRS = {
        "vae", "ae", "unet", "transformer", "transformers", "dit", "diffusion_model", "diffusion_models",
        "text_encoder", "text_encoder_2", "text_encoder_3", "text_encoders",
        "clip", "clip_l", "clip_g", "clip_vision", "t5", "umt5", "llm", "vlm",
        "tokenizer", "tokenizer_2", "tokenizer_3", "scheduler", "feature_extractor", "image_encoder",
        "safety_checker", "prior", "decoder", "encoder", "audio_vae", "vocoder", "codec", "neural_codec",
        "lora", "loras", "controlnet", "upscale", "upscaler", "refiner", "adapter", "adapters",
        "split_files", "weights", "model", "models", "checkpoints", "gguf", "onnx", "safetensors",
        "fp16", "bf16", "fp8", "fp4", "q4", "q5", "q6", "q8", "quant", "quants",
        "high_noise", "low_noise", "highnoise", "lownoise", "stage1", "stage2", "stage_1", "stage_2",
        "components", "files"
    }
    _MULTI_MODEL_CONTAINERS = {"diffusion_models", "checkpoints", "unet", "models", "gguf", "safetensors"}
    _SHARED_COMPANION_CONTAINERS = {"vae", "ae", "text_encoders", "text_encoder", "clip", "clip_vision", "t5", "umt5"}

    @classmethod
    def _is_component_subdir(cls, name: str) -> bool:
        low = (name or "").strip().lower()
        if low in cls._COMPONENT_SUBDIRS:
            return True
        return low.startswith(("text_encoder", "tokenizer", "stage", "high_noise", "low_noise", "split_"))

    @staticmethod
    def _companion_matches_family(comp_info: dict, family_id: str, primary_stem_low: str) -> bool:
        rk = comp_info["role_key"]
        fn = comp_info["filename"].lower()
        if rk == "config":
            return False
        if family_id == "flux3_klein":
            return rk in ("clip_l", "vlm_encoder", "t5") or (rk == "vae" and ("flux" in fn or "ae" in fn))
        if family_id == "flux":
            return rk in ("clip_l", "t5") or (rk == "vae" and ("ae" in fn or "flux" in fn)) or ("flux" in fn)
        if family_id == "chroma":
            return rk == "t5" or (rk == "vae" and ("ae" in fn or "flux" in fn)) or ("chroma" in fn)
        if family_id == "qwen_image":
            return (rk == "vae" and "qwen" in fn) or (rk == "vlm_encoder" and "qwen" in fn) or ("qwen" in fn)
        if family_id == "z_image":
            return (rk == "vae" and ("ae" in fn or "z-image" in fn or "z_image" in fn)) or (rk == "vlm_encoder" and "qwen" in fn) or ("z-image" in fn or "z_image" in fn)
        if family_id == "sd35":
            return rk in ("clip_l", "clip_g", "t5") or ("sd3" in fn)
        if family_id in ("wan21", "wan22"):
            return (rk == "vae" and "wan" in fn) or (rk == "t5" and "umt5" in fn) or rk == "clip_vision" or ("wan" in fn)
        if family_id == "ltx":
            return (rk == "vae" and "ltx" in fn) or (rk in ("t5", "vlm_encoder") and ("t5" in fn or "gemma" in fn)) or ("ltx" in fn)
        if family_id == "hunyuan_video":
            return (rk == "vae" and "hunyuan" in fn) or (rk == "vlm_encoder" and ("llava" in fn or "llama" in fn)) or rk == "clip_l" or ("hunyuan" in fn)
        # Genel eşleşme: ortak isim ön eki
        toks = [t for t in re.split(r"[-_.\s]+", primary_stem_low) if len(t) >= 3]
        return any(t in fn for t in toks[:3])

    @classmethod
    def scan_media_bundles(cls, directory: str, category: str = "photo") -> list:
        """
        Müzik, Görsel ve Video modelleri için klasör ve ana çalıştırma dosyası bazlı akıllı gruplama:
        1) <root>/<ModelAdı>/... (içinde doğrudan dosya, model_index.json veya vae/unet/transformer/text_encoder alt klasörü varsa)
           -> tüm alt klasörlerle birlikte TEK model kartı.
        2) <root>/<Yayıncı>/<ModelAdı>/... -> tüm alt klasörlerle birlikte TEK model kartı.
        3) <root>/ içinde klasörsüz duran dosyalar -> parçalı ağırlıklar birleşir, yardımcı VAE/CLIP/T5 dosyaları
           ayrı kart kalabalığı yapmadan uyumlu ana modelin paketine bağlanır.
        """
        from core.media_bundle_analyzer import analyze_media_bundle, classify_media_file, detect_media_family

        if not directory or not os.path.isdir(directory):
            return []

        base_dir = Path(directory)
        root_resolved = base_dir.resolve()
        collected = []  # (fp, fsize, rel_parts)
        visited_inodes = set()

        for cur_root, dirnames, filenames in os.walk(directory, followlinks=True):
            try:
                st = os.stat(cur_root)
                ino = (st.st_dev, st.st_ino)
                if ino in visited_inodes:
                    dirnames[:] = []
                    continue
                visited_inodes.add(ino)
            except OSError:
                dirnames[:] = []
                continue

            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]

            for fname in filenames:
                low = fname.lower()
                if low.startswith(".") or low in IGNORE_FILENAMES or low.endswith(IGNORE_SUFFIXES):
                    continue
                if not any(low.endswith(ext) for ext in VALID_EXTENSIONS):
                    continue
                fp = Path(cur_root) / fname
                try:
                    fsize = fp.stat().st_size
                except OSError:
                    if os.path.islink(fp):
                        fsize = 0
                    else:
                        continue
                if low.endswith((".bin", ".pt", ".pth")) and 0 < fsize < 100 * 1024:
                    continue

                try:
                    rel_parts = fp.relative_to(base_dir).parts
                except Exception:
                    try:
                        rel_parts = fp.resolve().relative_to(root_resolved).parts
                    except Exception:
                        rel_parts = (fp.name,)

                collected.append((fp, fsize, rel_parts))

        if not collected:
            return []

        # İlk tarama: hangi 1. seviye klasörler (d0) doğrudan model dosyası veya Diffusers/bileşen yapısı içeriyor?
        d0_has_direct_files = set()
        d0_children_dirs = {}
        for _, _, rp in collected:
            dirs = rp[:-1]
            if len(dirs) == 1:
                d0_has_direct_files.add(dirs[0])
            elif len(dirs) >= 2:
                d0_children_dirs.setdefault(dirs[0], set()).add(dirs[1])

        def _is_d0_single_model(d0: str) -> bool:
            if d0.lower() in cls._MULTI_MODEL_CONTAINERS:
                return False
            if d0 in d0_has_direct_files:
                return True
            d0_path = base_dir / d0
            if (d0_path / "model_index.json").is_file() or (d0_path / "config.json").is_file():
                return True
            kids = d0_children_dirs.get(d0, set())
            if kids and any(cls._is_component_subdir(k) for k in kids):
                return True
            return False

        # Dosyaları klasör bazlı grupla; kök dosyalar ve paylaşılan bileşen klasörleri ayrı ele alınır
        folder_groups = {}      # key -> {"folder_path", "publisher", "model_folder", "files": [(fp, sz)]}
        loose_files = []        # [(fp, sz)] -> doğrudan kökte veya diffusion_models/checkpoints altında tekil duranlar
        shared_companions = []  # [(fp, sz)] -> kökteki shared vae/text_encoders/clip klasörlerinden gelenler

        for fp, fsize, rp in collected:
            dirs = rp[:-1]
            if len(dirs) == 0:
                loose_files.append((fp, fsize))
                continue

            d0 = dirs[0]
            d0_low = d0.lower()

            if d0_low in cls._SHARED_COMPANION_CONTAINERS and len(dirs) == 1:
                shared_companions.append((fp, fsize))
                continue

            if d0_low in cls._MULTI_MODEL_CONTAINERS:
                if len(dirs) == 1:
                    loose_files.append((fp, fsize))
                else:
                    # <root>/diffusion_models/<ModelName>/... -> <ModelName> tek paket
                    bkey = ("m_sub", d0, dirs[1])
                    entry = folder_groups.setdefault(bkey, {
                        "folder_path": str(base_dir / d0 / dirs[1]),
                        "publisher": "",
                        "model_folder": dirs[1],
                        "files": []
                    })
                    entry["files"].append((fp, fsize))
                continue

            if _is_d0_single_model(d0):
                # <root>/<ModelName>/... (tüm alt klasörler dahil!) -> TEK MODEL KARTI
                bkey = ("model1", d0)
                entry = folder_groups.setdefault(bkey, {
                    "folder_path": str(base_dir / d0),
                    "publisher": "",
                    "model_folder": d0,
                    "files": []
                })
                entry["files"].append((fp, fsize))
            else:
                # <root>/<Publisher>/<ModelName>/... (tüm alt klasörler dahil!) -> TEK MODEL KARTI
                d1 = dirs[1] if len(dirs) >= 2 else d0
                bkey = ("model2", d0, d1)
                entry = folder_groups.setdefault(bkey, {
                    "folder_path": str(base_dir / d0 / d1),
                    "publisher": d0,
                    "model_folder": d1,
                    "files": []
                })
                entry["files"].append((fp, fsize))

        bundles = []

        # 1) Klasör bazlı paketleri oluştur (varsa shared sibling vae/clip/t5 dosyalarını eksik kontrolü için eşle)
        shared_classified = [(fp, sz, classify_media_file(str(fp), sz, category)) for fp, sz in shared_companions]

        for entry in folder_groups.values():
            if not entry["files"]:
                continue
            files_list = list(entry["files"])
            if shared_classified:
                fnames = [fp.name for fp, _ in files_list]
                _, _, fam_id = detect_media_family(entry["model_folder"], fnames, category)
                existing_names = {fp.name.lower() for fp, _ in files_list}
                for sfp, ssz, sclf in shared_classified:
                    if sfp.name.lower() not in existing_names and cls._companion_matches_family(sclf, fam_id, entry["model_folder"].lower()):
                        files_list.append((sfp, ssz))
                        existing_names.add(sfp.name.lower())

            bundles.append(analyze_media_bundle(
                folder_path=entry["folder_path"],
                files_with_sizes=files_list,
                category=category,
                publisher=entry["publisher"],
                model_folder=entry["model_folder"],
                is_single_root_file=False
            ))

        # 2) Doğrudan kök dizinde (klasörsüz) duran dosyaları akıllı eşleştir
        if loose_files:
            split_pat = re.compile(r"^(.*)-(\d{4,5})-of-(\d{4,5})\.(gguf|safetensors)$", re.IGNORECASE)
            shard_groups = {}
            solo_loose = []
            for fp, sz in loose_files:
                m = split_pat.match(fp.name)
                if m:
                    skey = (str(fp.parent), m.group(1).lower(), m.group(4).lower())
                    shard_groups.setdefault(skey, []).append((int(m.group(2)), fp, sz))
                else:
                    solo_loose.append((fp, sz))

            # Her bir parçalı grubu tek temsilci öğeye dönüştür
            primary_units = []    # [{"stem": str, "files": [(fp, sz)], "folder": str}]
            companion_units = []  # [(fp, sz, clf_dict)]

            for (_, stem_l, _), plist in shard_groups.items():
                plist.sort(key=lambda x: x[0])
                first_fp = plist[0][1]
                clf = classify_media_file(str(first_fp), sum(x[2] for x in plist), category)
                u_files = [(x[1], x[2]) for x in plist]
                if clf["is_primary"]:
                    primary_units.append({"stem": re.sub(r"-\d{4,5}-of-\d{4,5}$", "", first_fp.stem, flags=re.IGNORECASE), "files": u_files, "folder": str(first_fp.parent)})
                else:
                    for xfp, xsz in u_files:
                        companion_units.append((xfp, xsz, clf))

            for fp, sz in solo_loose:
                clf = classify_media_file(str(fp), sz, category)
                if clf["is_primary"]:
                    primary_units.append({"stem": fp.stem, "files": [(fp, sz)], "folder": str(fp.parent)})
                else:
                    companion_units.append((fp, sz, clf))

            # Paylaşılan companion klasörlerindeki dosyaları da kök eşleştirmeye dahil et
            all_root_comps = companion_units + shared_classified
            used_comp_paths = set()

            if primary_units:
                for pu in primary_units:
                    f_list = list(pu["files"])
                    fnames = [x[0].name for x in f_list]
                    _, _, fam_id = detect_media_family(pu["stem"], fnames, category)
                    seen_p = {str(x[0]) for x in f_list}
                    for cfp, csz, cclf in all_root_comps:
                        # Tek ana model varsa tüm non-lora yardımcıları ona bağla; çoksa aileye göre eşleştir
                        match_ok = (
                            (len(primary_units) == 1 and cclf["role_key"] != "lora")
                            or cls._companion_matches_family(cclf, fam_id, pu["stem"].lower())
                        )
                        if match_ok and str(cfp) not in seen_p:
                            f_list.append((cfp, csz))
                            seen_p.add(str(cfp))
                            used_comp_paths.add(str(cfp))

                    bundles.append(analyze_media_bundle(
                        folder_path=pu["folder"],
                        files_with_sizes=f_list,
                        category=category,
                        publisher="",
                        model_folder=pu["stem"],
                        is_single_root_file=True
                    ))

                # Eşleşmeyen kök yardımcı dosyaları (örn. bağımsız LoRA'lar) varsa tek bir 'Ek Dosyalar' paketinde topla
                leftover = [(cfp, csz) for cfp, csz, _ in companion_units if str(cfp) not in used_comp_paths]
                if leftover:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(base_dir),
                        files_with_sizes=leftover,
                        category=category,
                        publisher="",
                        model_folder="Ek Dosyalar (LoRA / VAE / Encoders)",
                        is_single_root_file=False
                    ))
            elif companion_units:
                # Kök dizinde yalnızca LoRA/VAE dosyaları varsa tek grup olarak göster
                bundles.append(analyze_media_bundle(
                    folder_path=str(base_dir),
                    files_with_sizes=[(x[0], x[1]) for x in companion_units],
                    category=category,
                    publisher="",
                    model_folder="Ek Dosyalar (LoRA / VAE / Encoders)",
                    is_single_root_file=False
                ))

        bundles.sort(key=lambda x: ((x.get("publisher") or "zzz").lower(), x["name"].lower()))
        return bundles

    @staticmethod
    def _find_matching_mmproj(model_fp: Path, mmproj_by_dir: dict) -> str:
        # Önce aynı klasöre, yoksa bir üst klasöre bak (LM Studio quant alt klasörü durumu)
        candidates = mmproj_by_dir.get(str(model_fp.parent), [])
        if not candidates:
            candidates = mmproj_by_dir.get(str(model_fp.parent.parent), [])
        if not candidates:
            return ""
        if len(candidates) == 1:
            return candidates[0]
        stem_tokens = set(re.split(r"[-_.\s]+", model_fp.stem.lower()))
        best, best_score = "", -1
        for c in candidates:
            c_tokens = set(re.split(r"[-_.\s]+", Path(c).stem.lower()))
            score = len(stem_tokens & c_tokens)
            if score > best_score:
                best, best_score = c, score
        return best
