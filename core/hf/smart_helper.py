"""
Linux AI Studio — Akıllı Hugging Face İndirme Yardımcısı
- Doğrudan HF URL / Repo ID ayrıştırma (https://huggingface.co/owner/repo veya owner/repo)
- Donanım (VRAM + RAM) bütçesine göre 'Sistemin İçin İdeal Quant' seçimi
- Diskteki mevcut VAE / Text Encoder / LoRA dosyalarını 0 MB sembolik bağ (symlink) ile pakete ekleme
- İndirme öncesi disk boş alan denetimi
- İndirme sonrası GGUF / SafeTensors başlık + LFS SHA256 bütünlük doğrulaması
"""
import hashlib
import json
import os
import re
import shutil
import struct
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from core.hf.file_roles import describe_hf_file


_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


def parse_hf_direct_repo(query: str) -> str:
    """
    Kullanıcı arama kutusuna doğrudan HF URL'si veya 'owner/repo' yazdıysa
    temiz 'owner/repo' döndürür; normal arama teriminde '' döndürür.
    """
    raw = (query or "").strip()
    if not raw or " " in raw:
        return ""

    # 1) URL biçimi: https://huggingface.co/owner/repo[/tree/main/...] veya hf.co/owner/repo
    if raw.startswith(("http://", "https://", "huggingface.co/", "www.huggingface.co/", "hf.co/")):
        url = raw if "://" in raw else f"https://{raw}"
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            if host not in ("huggingface.co", "www.huggingface.co", "hf.co"):
                return ""
            parts = [p for p in parsed.path.split("/") if p]
            # datasets/ veya spaces/ URL'lerini model olarak açma
            if len(parts) >= 2 and parts[0].lower() not in ("datasets", "spaces", "docs", "settings", "models", "collections"):
                owner, repo = parts[0], parts[1]
                if _REPO_SEGMENT_RE.match(owner) and _REPO_SEGMENT_RE.match(repo):
                    return f"{owner}/{repo}"
        except Exception:
            return ""
        return ""

    # 2) Doğrudan 'owner/repo' biçimi
    if raw.count("/") == 1:
        owner, repo = raw.split("/", 1)
        if _REPO_SEGMENT_RE.match(owner) and _REPO_SEGMENT_RE.match(repo):
            return f"{owner}/{repo}"
    return ""


def parse_human_size_to_bytes(size_str: str) -> int:
    """'5.03 GB', '336 MB', '640 KB' gibi okunabilir boyut metinlerini bayta çevirir."""
    if not size_str:
        return 0
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(TB|GB|MB|KB|B)\b", str(size_str).strip(), re.IGNORECASE)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}.get(unit, 1)
    return int(val * mult)


def pick_ideal_quant_file(files: list, vram_gb: float, ram_gb: float, category: str = "llm") -> str:
    """
    Depodaki ana model dosyaları içinden sistemin VRAM + RAM bütçesine göre
    en dengeli kalite/hız quant'ının display_name değerini döndürür.
    """
    if not files:
        return ""

    # Önce yalnızca ana model ağırlıklarını süz (VAE/Encoder/LoRA dosyalarını dışarıda bırak)
    main_cands = []
    for f in files:
        if not isinstance(f, dict):
            continue
        dn = f.get("display_name") or ""
        rp = f.get("rpath") or dn
        rg = describe_hf_file(dn, rp, category, f.get("quant", ""), f.get("format", ""))["role_group"]
        if rg == "main":
            main_cands.append(f)
    if not main_cands:
        main_cands = [f for f in files if isinstance(f, dict) and f.get("display_name")]
    if len(main_cands) <= 1:
        return main_cands[0]["display_name"] if main_cands else ""

    eff_vram = max(0.0, float(vram_gb or 0.0))
    eff_ram = max(8.0, float(ram_gb or 16.0))
    # Medya (photo/video/music) modellerinde encoder + VAE de bellek kullanacağı için ana modele ~%68 pay bırak
    gpu_budget = eff_vram * (0.68 if category in ("photo", "video", "music") else 0.78)
    hybrid_budget = (eff_vram + eff_ram) * 0.72

    def _quant_quality_rank(q_str: str, fn_low: str) -> int:
        q = (q_str or "").upper()
        if any(k in q or k in fn_low for k in ("Q8_0", "q8_0", "FP8", "fp8")):
            return 85
        if any(k in q or k in fn_low for k in ("Q6_K", "q6_k")):
            return 82
        if any(k in q or k in fn_low for k in ("Q5_K_M", "q5_k_m", "Q5_K_XL", "q5_k_xl")):
            return 78
        if any(k in q or k in fn_low for k in ("Q4_K_M", "q4_k_m", "Q4_K_XL", "q4_k_xl", "UD-Q4_K_XL")):
            return 76
        if any(k in q or k in fn_low for k in ("BF16", "F16", "FP16", "bf16", "f16", "fp16")):
            return 72
        if any(k in q or k in fn_low for k in ("Q4_K", "q4_k", "IQ4_XS", "iq4_xs", "Q4_0", "q4_0")):
            return 68
        if any(k in q or k in fn_low for k in ("Q3_K_M", "q3_k_m", "Q3_K_L", "q3_k_l")):
            return 54
        if any(k in q or k in fn_low for k in ("Q2_K", "q2_k", "IQ2", "iq2")):
            return 32
        if any(k in q or k in fn_low for k in ("IQ1", "iq1")):
            return 15
        if "F32" in q or "f32" in fn_low:
            return 40
        return 60

    def _score(f: dict) -> tuple:
        sz_gb = int(f.get("size_bytes") or 0) / (1024 ** 3)
        q = str(f.get("quant") or "")
        fn_low = str(f.get("display_name") or "").lower()
        qrank = _quant_quality_rank(q, fn_low)

        fit_tier = 0
        if sz_gb > 0:
            if gpu_budget > 0 and sz_gb <= gpu_budget:
                fit_tier = 3  # Doğrudan GPU VRAM'e rahat sığar!
            elif sz_gb <= hybrid_budget:
                fit_tier = 2  # Hibrit GPU+RAM sığar
            else:
                fit_tier = 1  # Büyük (disk/swap riskli)

        # Büyük VRAM sistemlerde (ör. 32-48GB) Q8_0/Q6_K'yi ödüllendir, küçük VRAM'de (<=12GB) Q4_K_M/Q5_K_M'yi ödüllendir
        sweet_bonus = 0
        if fit_tier == 3:
            if eff_vram >= 24.0 and qrank >= 80:
                sweet_bonus = 18
            elif 10.0 <= eff_vram < 24.0 and 74 <= qrank <= 83:
                sweet_bonus = 16
            elif eff_vram < 10.0 and 68 <= qrank <= 78:
                sweet_bonus = 16
        elif fit_tier == 2 and 68 <= qrank <= 78:
            sweet_bonus = 12

        # Çok aşırı şişkin F32 veya çok düşük kalite IQ1/Q2 dosyalarını geri at
        if "f32" in fn_low and sz_gb > 8.0:
            sweet_bonus -= 25
        if "mulacover" in fn_low:
            sweet_bonus -= 20

        # Tercih: önce sığma sınıfı, sonra kalite+tatlı-nokta skoru, eşitlikte orta-kompakt boyut
        return (fit_tier, qrank + sweet_bonus, -abs(sz_gb - max(4.0, gpu_budget * 0.55)))

    best = max(main_cands, key=_score)
    return best.get("display_name") or ""


def find_existing_local_companion(filename: str, search_roots: list, exclude_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Verilen yardımcı dosya adını (ör. qwen_image_2.1_vae_bf16.safetensors veya Qwen3-VL-8B-...gguf)
    kullanıcının mevcut model dizinlerinde arar; başka bir klasörde zaten sağlam kopyası varsa yolunu döndürür.
    """
    target_name = os.path.basename(filename or "").strip()
    if not target_name:
        return None
    target_low = target_name.lower()
    excl_abs = os.path.abspath(str(exclude_dir)) if exclude_dir else ""

    visited_inodes = set()
    for root in (search_roots or []):
        if not root or not os.path.isdir(root):
            continue
        for cur_root, dirnames, filenames in os.walk(root, followlinks=False):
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
            if excl_abs and os.path.abspath(cur_root).startswith(excl_abs):
                continue

            for fn in filenames:
                if fn.lower() != target_low:
                    continue
                fp = Path(cur_root) / fn
                try:
                    real_fp = fp.resolve(strict=True)
                    if real_fp.is_file() and real_fp.stat().st_size > 1024:
                        return real_fp
                except OSError:
                    continue
    return None


def link_local_companion_to_bundle(src_file: Path, target_bundle_dir: Path) -> tuple:
    """
    Diskte zaten mevcut olan bir VAE / Encoder / LoRA dosyasını 0 MB ek disk kullanımıyla
    sembolik bağ (symlink) olarak hedef model paketi klasörüne bağlar.
    Dönüş: (ok: bool, dst_path: Path, status: str)
    """
    try:
        src = Path(src_file).resolve(strict=True)
        if not src.is_file():
            return False, Path(target_bundle_dir), "source_missing"
        tdir = Path(target_bundle_dir)
        tdir.mkdir(parents=True, exist_ok=True)
        dst = tdir / src.name
        if dst.exists() or dst.is_symlink():
            try:
                if dst.resolve() == src:
                    return True, dst, "already_linked"
            except OSError:
                pass
            if dst.is_file() and dst.stat().st_size > 1024:
                return True, dst, "already_exists"
            try:
                dst.unlink()
            except OSError:
                pass
        os.symlink(str(src), str(dst))
        return True, dst, "linked"
    except OSError as e:
        return False, Path(target_bundle_dir), str(e)


def check_disk_space_for_download(
    target_dir: Path, required_bytes: int, safety_margin_bytes: int = 256 * 1024 * 1024
) -> dict:
    """Hedef diskin boş alanını kontrol eder (var olmayan alt klasörlerde üst mevcut dizine çıkar)."""
    req = max(0, int(required_bytes or 0))
    probe = Path(target_dir) if target_dir else Path.home()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(str(probe))
        free_b = int(usage.free)
        ok = (req <= 0) or (free_b >= (req + safety_margin_bytes))
        return {
            "ok": ok,
            "free_bytes": free_b,
            "required_bytes": req,
            "mount_dir": str(probe),
        }
    except OSError as e:
        return {
            "ok": True,
            "free_bytes": 0,
            "required_bytes": req,
            "mount_dir": str(probe),
            "error": str(e),
        }


def verify_downloaded_file_integrity(
    file_path: Path, expected_sha256: str = "", expected_size: int = 0
) -> tuple:
    """
    İndirilen model dosyasının bütünlüğünü doğrular:
      1) Dosya varlığı + boyut kontrolü
      2) GGUF ('GGUF' sihirli baytları) veya SafeTensors (geçerli JSON başlık uzunluğu) yapı denetimi
      3) HF LFS SHA256 karma değeri mevcutsa akışlı SHA256 doğrulaması
    Dönüş: (ok: bool, code: str, detail: str)
    """
    p = Path(file_path)
    if not p.is_file():
        return False, "missing", "Dosya bulunamadı"
    try:
        actual_size = p.stat().st_size
    except OSError as e:
        return False, "io_error", str(e)

    if actual_size <= 0:
        return False, "empty", "Dosya boş (0 bayt)"
    if expected_size and expected_size > 0 and actual_size != int(expected_size):
        return False, "size_mismatch", f"Boyut uyuşmuyor ({actual_size} != {expected_size})"

    low = p.name.lower()
    # Format başlığı doğrulaması
    try:
        if low.endswith(".gguf"):
            if actual_size < 24:
                return False, "corrupt_gguf", "GGUF dosyası kesilmiş (<24 bayt)"
            with open(p, "rb") as f:
                magic = f.read(4)
            if magic != b"GGUF":
                return False, "corrupt_gguf", f"Geçersiz GGUF başlığı: {magic!r}"
        elif low.endswith(".safetensors"):
            if actual_size < 16:
                return False, "corrupt_safetensors", "SafeTensors dosyası kesilmiş (<16 bayt)"
            with open(p, "rb") as f:
                hdr_len = struct.unpack("<Q", f.read(8))[0]
                if hdr_len < 2 or hdr_len > min(actual_size - 8, 128 * 1024 * 1024):
                    return False, "corrupt_safetensors", f"Geçersiz SafeTensors başlık uzunluğu: {hdr_len}"
                raw_hdr = f.read(hdr_len)
            parsed_hdr = json.loads(raw_hdr.decode("utf-8"))
            if not isinstance(parsed_hdr, dict):
                return False, "corrupt_safetensors", "SafeTensors JSON başlığı bozuk"
    except Exception as e:
        return False, "corrupt_header", f"Başlık doğrulama hatası: {e}"

    # LFS SHA256 karma doğrulaması (varsa)
    exp_sha = (expected_sha256 or "").strip().lower()
    if len(exp_sha) == 64 and all(c in "0123456789abcdef" for c in exp_sha):
        try:
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while True:
                    blk = f.read(4 * 1024 * 1024)
                    if not blk:
                        break
                    h.update(blk)
            got_sha = h.hexdigest().lower()
            if got_sha != exp_sha:
                return False, "sha256_mismatch", f"SHA256 uyuşmuyor ({got_sha[:12]} != {exp_sha[:12]})"
            return True, "sha256_ok", f"SHA256 ✓ ({got_sha[:10]}…)"
        except Exception as e:
            return False, "sha256_error", str(e)

    return True, "header_ok", "Header ✓"
