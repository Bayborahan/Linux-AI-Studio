"""
Linux AI Studio — Disk İçi Ortak Bileşen Havuzu & Sembolik Bağ Tekilleştirici (Symlink Dedup)
Birden fazla görsel/video/müzik model klasöründe tekrarlanan dev Encoder/VAE/Model
dosyalarını (SHA256 birebir eşleşme) tek bir kanonik kopyada toplayıp diğerlerini 0 MB
sembolik bağlantıya dönüştürerek onlarca GB disk alanı kazandırır.
"""
import hashlib
import os
from pathlib import Path

from core.gguf_metadata import format_size_bytes

format_bytes_human = format_size_bytes

_MODEL_EXTS = (".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".bin", ".ckpt")


def _sha256_head(path: Path, n_bytes: int = 65536) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read(n_bytes))
    return h.hexdigest()


def _sha256_full(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan_duplicate_model_files(search_roots: list, min_size_bytes: int = 50 * 1024 * 1024) -> dict:
    """
    Verilen model dizinlerindeki gerçek (sembolik bağ olmayan) birebir kopya dosyaları bulur.
    Dönüş: {"groups": [...], "duplicate_files": int, "reclaimable_bytes": int, "reclaimable_str": str}
    """
    by_size = {}
    seen_real = set()

    for root in (search_roots or []):
        if not root or not os.path.isdir(root):
            continue
        for cur, _dirs, files in os.walk(root):
            for fn in files:
                if not fn.lower().endswith(_MODEL_EXTS):
                    continue
                fp = Path(cur) / fn
                if fp.is_symlink():
                    continue
                try:
                    st = fp.stat()
                    key_ino = (st.st_dev, st.st_ino)
                    if key_ino in seen_real or st.st_size < min_size_bytes:
                        continue
                    seen_real.add(key_ino)
                    by_size.setdefault(int(st.st_size), []).append(fp)
                except OSError:
                    continue

    groups = []
    total_dups = 0
    total_reclaim = 0

    for sz, paths in sorted(by_size.items(), key=lambda kv: -kv[0]):
        if len(paths) < 2:
            continue
        by_head = {}
        for p in paths:
            try:
                by_head.setdefault(_sha256_head(p), []).append(p)
            except OSError:
                continue
        for h_paths in by_head.values():
            if len(h_paths) < 2:
                continue
            by_full = {}
            for p in h_paths:
                try:
                    by_full.setdefault(_sha256_full(p), []).append(p)
                except OSError:
                    continue
            for digest, f_paths in by_full.items():
                if len(f_paths) < 2:
                    continue
                f_paths.sort(key=lambda x: (len(str(x)), str(x)))
                reclaim = sz * (len(f_paths) - 1)
                total_dups += len(f_paths) - 1
                total_reclaim += reclaim
                groups.append({
                    "sha256": digest,
                    "filename": f_paths[0].name,
                    "size_bytes": sz,
                    "size_str": format_size_bytes(sz),
                    "reclaimable_bytes": reclaim,
                    "reclaimable_str": format_size_bytes(reclaim),
                    "canonical": str(f_paths[0]),
                    "duplicates": [str(p) for p in f_paths[1:]],
                })

    return {
        "groups": groups,
        "scanned_files": len(seen_real),
        "duplicate_files": total_dups,
        "reclaimable_bytes": total_reclaim,
        "reclaimable_str": format_size_bytes(total_reclaim),
    }


def apply_symlink_deduplication(groups: list) -> dict:
    """
    Her çift grupta kanonik dosyayı korur, diğer birebir kopyaları atomik olarak
    kanonik dosyaya işaret eden 0 MB sembolik bağlantılarla değiştirir.
    """
    linked = 0
    freed = 0
    errors = []

    for g in (groups or []):
        canon = Path(g["canonical"])
        if not canon.is_file() or canon.is_symlink():
            continue
        sz = int(g.get("size_bytes") or canon.stat().st_size)
        for dup_s in (g.get("duplicates") or []):
            dup = Path(dup_s)
            if not dup.is_file() or dup.is_symlink():
                continue
            tmp_link = dup.with_name(f".{dup.name}.las_dedup_link")
            try:
                if tmp_link.is_symlink() or tmp_link.exists():
                    tmp_link.unlink()
                os.symlink(os.path.abspath(str(canon)), str(tmp_link))
                os.replace(str(tmp_link), str(dup))
                linked += 1
                freed += sz
            except Exception as e:
                try:
                    if tmp_link.is_symlink() or tmp_link.exists():
                        tmp_link.unlink()
                except Exception:
                    pass
                errors.append(f"{dup.name}: {e}")

    return {
        "ok": len(errors) == 0,
        "linked_count": linked,
        "freed_bytes": freed,
        "freed_str": format_size_bytes(freed),
        "errors": errors,
    }
