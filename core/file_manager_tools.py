"""
Linux AI Studio — Güvenli AI Dosya Yöneticisi Araçları & Onaylı İşlem Motoru

Salt-okunur araçlar (otomatik çalışır):
  - list_directory      : Klasör içeriğini boyut ve tarihle listeler
  - find_files          : İndekslenmiş kütüphane/diskler veya belirli bir klasörde dosya arar
  - read_file_text      : Metin/kod/log/altyazı veya PDF/EPUB/DOCX/XLSX dosyalarını okur
  - disk_usage_report   : Bağlı Linux disklerini veya bir klasördeki en büyük alt klasör/dosyaları raporlar

Değiştiren / Silen araçlar (ASLA otomatik çalışmaz — Sohbet içinde kullanıcı onay kartı açar!):
  - edit_or_create_file : Dosya oluşturur veya unified diff önizlemesi + .bak yedeğiyle düzenler
  - move_or_rename_files: Tekli veya toplu dosya/klasör taşıma ve yeniden adlandırma
  - delete_files        : Varsayılan olarak Linux Çöp Kutusuna taşır (veya onaylı kalıcı silme)
  - create_directory    : Yeni klasör oluşturur
"""
import datetime
import difflib
import fnmatch
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

from core.library.indexer import list_mounted_disks
from core.library.parsers import extract_ebook_text, extract_office_text


# Kritik Linux sistem yolları: AI araçları bu dizinlere asla yazamaz, taşıyamaz veya silemez.
_HARD_BLOCKED_PREFIXES = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/lib32",
    "/boot",
    "/sys",
    "/proc",
    "/dev",
    "/var",
    "/opt",
    "/root",
    "/snap",
    "/lost+found",
)

_OFFICE_EXTS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".rtf"}
_EBOOK_EXTS = {".pdf", ".epub", ".fb2"}


def _human_size(num_bytes: int) -> str:
    b = float(max(0, int(num_bytes or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024.0 or unit == "TB":
            return f"{b:.1f} {unit}" if unit != "B" else f"{int(b)} B"
        b /= 1024.0
    return f"{int(num_bytes)} B"


def _normalize_path(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    return os.path.abspath(os.path.expanduser(s))


def is_protected_system_path(path: str, for_delete_or_move: bool = False) -> tuple:
    """
    Kritik Linux sistem dizinlerini ve bağlama noktası/ev dizini köklerini korur.
    Dönüş: (engelli_mi: bool, gerekce: str)
    """
    norm = _normalize_path(path)
    if not norm:
        return True, "Boş dosya yolu."

    real = os.path.realpath(norm)
    candidates = {norm.rstrip("/") or "/", real.rstrip("/") or "/"}

    for cand in candidates:
        if cand == "/":
            return True, "Kök dizin (/) üzerinde değiştirme veya silme yapılamaz."

        # /run altındaki her şey korumalı; sadece harici disk bağlama noktası /run/media/* hariç
        if cand == "/run" or (cand.startswith("/run/") and not cand.startswith("/run/media/")):
            return True, f"Sistem çalışma dizini korumalı: {cand}"

        for pref in _HARD_BLOCKED_PREFIXES:
            if cand == pref or cand.startswith(pref + "/"):
                return True, f"Kritik Linux sistem yolu korumalı: {cand}"

        if for_delete_or_move:
            home_dir = os.path.realpath(os.path.expanduser("~")).rstrip("/")
            protected_roots = {
                "/home",
                home_dir,
                "/mnt",
                "/media",
                "/run/media",
                "/tmp",
            }
            if cand in protected_roots:
                return True, f"Ana dizin veya bağlama kökü silinemez/taşınamaz: {cand}"
            # /mnt/<disk> veya /media/<user>/<disk> bağlama noktası köklerini koru
            if os.path.ismount(cand):
                return True, f"Bağlı disk kökü (mountpoint) doğrudan silinemez/taşınamaz: {cand}"

    return False, ""


# =====================================================================
# 1. SALT-OKUNUR ARAÇLAR (Onay gerekmeden otomatik çalışır)
# =====================================================================

def list_directory(
    path: str = "",
    max_depth: int = 1,
    max_entries: int = 120,
    include_hidden: bool = False,
) -> dict:
    """Bir klasörün alt klasör ve dosyalarını boyut + değiştirilme zamanıyla listeler."""
    target = _normalize_path(path or "~")
    if not os.path.exists(target):
        return {"ok": False, "path": target, "error": f"Klasör bulunamadı: {target}"}
    if not os.path.isdir(target):
        return {"ok": False, "path": target, "error": f"Belirtilen yol bir klasör değil: {target}"}

    depth_lim = max(1, min(3, int(max_depth or 1)))
    entry_lim = max(10, min(300, int(max_entries or 120)))
    entries = []
    truncated = False

    def _scan(cur_dir: str, cur_depth: int):
        nonlocal truncated
        try:
            with os.scandir(cur_dir) as it:
                items = list(it)
        except OSError:
            return

        # Klasörler üstte, sonra alfabetik
        items.sort(key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        for e in items:
            if not include_hidden and e.name.startswith("."):
                continue
            if len(entries) >= entry_lim:
                truncated = True
                return
            try:
                st = e.stat(follow_symlinks=False)
                is_dir = e.is_dir(follow_symlinks=False)
                size_b = 0 if is_dir else int(st.st_size)
                mtime = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            except OSError:
                is_dir = False
                size_b = 0
                mtime = ""

            entries.append({
                "name": e.name,
                "path": e.path,
                "is_dir": is_dir,
                "size_bytes": size_b,
                "size_human": "" if is_dir else _human_size(size_b),
                "mtime": mtime,
                "depth": cur_depth,
            })
            if is_dir and cur_depth < depth_lim and not truncated:
                _scan(e.path, cur_depth + 1)

    _scan(target, 1)
    return {
        "ok": True,
        "path": target,
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def find_files(
    query: str = "",
    root_dir: str = "",
    ext: str = "",
    min_size_mb: float = 0.0,
    modified_days: int = 0,
    limit: int = 40,
    library_mgr=None,
) -> dict:
    """
    İndekslenmiş kütüphanede (Diskler & Dosyalar dahil) veya belirtilen klasörde
    ad, uzantı, minimum boyut ve son değişiklik gününe göre dosya arar.
    """
    q = str(query or "").strip()
    ext_norm = str(ext or "").strip().lower()
    if ext_norm and not ext_norm.startswith("."):
        ext_norm = "." + ext_norm
    min_bytes = int(max(0.0, float(min_size_mb or 0.0)) * 1024 * 1024)
    lim = max(1, min(100, int(limit or 40)))
    cutoff_ts = (time.time() - int(modified_days) * 86400) if int(modified_days or 0) > 0 else 0.0

    results = []
    source_mode = "disk"

    # 1) Belirli bir root_dir verilmişse doğrudan dosya sisteminde hızlı tarama yap
    if root_dir:
        root_norm = _normalize_path(root_dir)
        if not os.path.isdir(root_norm):
            return {"ok": False, "error": f"Arama klasörü bulunamadı: {root_norm}"}
        q_low = q.lower()
        has_glob = any(ch in q_low for ch in ("*", "?", "["))
        scanned = 0
        max_scan = 40000
        skip_dirs = {".git", "__pycache__", "node_modules", ".cache", ".Trash-1000", "$RECYCLE.BIN", "System Volume Information"}

        for dp, dnames, fnames in os.walk(root_norm, followlinks=False):
            dnames[:] = [d for d in dnames if d not in skip_dirs]
            for fn in fnames:
                scanned += 1
                if scanned > max_scan:
                    break
                f_low = fn.lower()
                if ext_norm and not f_low.endswith(ext_norm):
                    continue
                if q_low:
                    if has_glob:
                        if not fnmatch.fnmatch(f_low, q_low):
                            continue
                    elif q_low not in f_low and q_low not in dp.lower():
                        continue
                fp = os.path.join(dp, fn)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                if min_bytes and st.st_size < min_bytes:
                    continue
                if cutoff_ts and st.st_mtime < cutoff_ts:
                    continue
                results.append({
                    "name": fn,
                    "path": fp,
                    "ext": Path(fn).suffix.lower(),
                    "size_bytes": int(st.st_size),
                    "size_human": _human_size(st.st_size),
                    "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                })
                if len(results) >= lim * 3:
                    break
            if scanned > max_scan or len(results) >= lim * 3:
                break

        if min_bytes > 0:
            results.sort(key=lambda r: r["size_bytes"], reverse=True)
        elif cutoff_ts > 0:
            results.sort(key=lambda r: r["mtime"], reverse=True)
        else:
            results.sort(key=lambda r: r["name"].lower())
        results = results[:lim]
        return {
            "ok": True,
            "source": source_mode,
            "root_dir": root_norm,
            "count": len(results),
            "items": results,
        }

    # 2) root_dir yoksa indekslenmiş kütüphane veritabanında (tüm kategoriler + files) ara
    if library_mgr is not None:
        source_mode = "library_index"
        try:
            candidates = (
                library_mgr.search(q, category="", limit=lim * 4)
                if q
                else library_mgr.list_items(
                    category="",
                    limit=lim * 4,
                    sort_by="size_desc" if min_bytes > 0 else ("mtime_desc" if cutoff_ts > 0 else "name"),
                )
            )
            seen_paths = set()
            for r in candidates:
                fp = r.get("path", "")
                if not fp or fp in seen_paths:
                    continue
                if ext_norm and (r.get("ext") or "").lower() != ext_norm:
                    continue
                sz = int(r.get("size_bytes") or 0)
                mt = float(r.get("mtime") or 0.0)
                if min_bytes and sz < min_bytes:
                    continue
                if cutoff_ts and mt < cutoff_ts:
                    continue
                seen_paths.add(fp)
                results.append({
                    "name": os.path.basename(fp) or r.get("title", ""),
                    "title": r.get("title", ""),
                    "category": r.get("category", ""),
                    "path": fp,
                    "ext": r.get("ext", ""),
                    "size_bytes": sz,
                    "size_human": _human_size(sz),
                    "mtime": datetime.datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M") if mt > 0 else "",
                })
                if len(results) >= lim:
                    break
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "source": source_mode,
        "count": len(results),
        "items": results,
    }


def read_file_text(
    file_path: str,
    start_line: int = 1,
    end_line: int = 200,
    max_chars: int = 16000,
) -> dict:
    """Metin/kod/konfigürasyon/altyazı veya PDF/EPUB/Ofis dosyalarının içeriğini okur."""
    fp = _normalize_path(file_path)
    if not fp or not os.path.exists(fp):
        return {"ok": False, "path": fp, "error": f"Dosya bulunamadı: {fp}"}
    if os.path.isdir(fp):
        return list_directory(fp, max_depth=1, max_entries=80)

    ext = Path(fp).suffix.lower()
    char_lim = max(1000, min(32000, int(max_chars or 16000)))
    try:
        st = os.stat(fp)
        size_b = int(st.st_size)
    except OSError as exc:
        return {"ok": False, "path": fp, "error": str(exc)}

    if ext in _EBOOK_EXTS:
        txt = extract_ebook_text(fp, max_chars=char_lim)
        return {"ok": True, "path": fp, "size_bytes": size_b, "format": ext, "content": txt}
    if ext in _OFFICE_EXTS:
        txt = extract_office_text(fp, max_chars=char_lim)
        return {"ok": True, "path": fp, "size_bytes": size_b, "format": ext, "content": txt}

    # İkili dosya kontrolü (ilk 4 KB içinde NUL baytı varsa reddet)
    try:
        with open(fp, "rb") as f:
            head = f.read(4096)
        if b"\x00" in head:
            return {
                "ok": False,
                "path": fp,
                "size_bytes": size_b,
                "error": f"Bu dosya metin değil ikili (binary) formatta ({ext or 'bilinmiyor'}).",
            }
    except OSError as exc:
        return {"ok": False, "path": fp, "error": str(exc)}

    if size_b > 10 * 1024 * 1024:
        return {
            "ok": False,
            "path": fp,
            "size_bytes": size_b,
            "error": f"Dosya çok büyük ({_human_size(size_b)}). Daha küçük bir aralık veya özetleme kullanın.",
        }

    raw_text = ""
    used_enc = "utf-8"
    for enc in ("utf-8-sig", "utf-8", "cp1254", "latin-1"):
        try:
            with open(fp, "r", encoding=enc) as f:
                raw_text = f.read()
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue

    lines = raw_text.splitlines()
    total_lines = len(lines)
    s_ln = max(1, int(start_line or 1))
    e_ln = max(s_ln, int(end_line or (s_ln + 199)))
    slice_lines = lines[s_ln - 1:e_ln]
    numbered = "\n".join(f"{i}: {ln}" for i, ln in enumerate(slice_lines, start=s_ln))
    truncated = False
    if len(numbered) > char_lim:
        numbered = numbered[:char_lim] + "\n... [kesildi]"
        truncated = True

    return {
        "ok": True,
        "path": fp,
        "encoding": used_enc,
        "size_bytes": size_b,
        "total_lines": total_lines,
        "start_line": s_ln,
        "end_line": min(e_ln, total_lines),
        "truncated": truncated or e_ln < total_lines,
        "content": numbered,
    }


def disk_usage_report(path: str = "", top_n: int = 12) -> dict:
    """
    Yol verilmezse sistemdeki tüm bağlı Linux disklerini (/proc/mounts + doluluk) listeler.
    Yol verilirse o disk/klasördeki en büyük alt klasörleri ve en büyük dosyaları raporlar.
    """
    n = max(3, min(30, int(top_n or 12)))
    if not str(path or "").strip():
        disks = list_mounted_disks()
        return {
            "ok": True,
            "mode": "mounted_disks",
            "count": len(disks),
            "disks": disks,
        }

    target = _normalize_path(path)
    if not os.path.isdir(target):
        return {"ok": False, "path": target, "error": f"Klasör bulunamadı: {target}"}

    part_info = {}
    try:
        stv = os.statvfs(target)
        total_b = int(stv.f_frsize * stv.f_blocks)
        free_b = int(stv.f_frsize * stv.f_bavail)
        used_b = max(0, total_b - free_b)
        part_info = {
            "total_gb": round(total_b / (1024 ** 3), 2),
            "used_gb": round(used_b / (1024 ** 3), 2),
            "free_gb": round(free_b / (1024 ** 3), 2),
            "used_pct": round((used_b / total_b) * 100.0, 1) if total_b > 0 else 0.0,
        }
    except OSError:
        pass

    dir_sizes = {}
    largest_files = []
    scanned_files = 0
    total_scanned_bytes = 0
    max_scan = 50000

    for dp, dnames, fnames in os.walk(target, followlinks=False):
        rel = os.path.relpath(dp, target)
        top_bucket = "(kök dosyalar)" if rel == "." else rel.split(os.sep, 1)[0]
        bucket_sum = 0
        for fn in fnames:
            scanned_files += 1
            if scanned_files > max_scan:
                break
            fp = os.path.join(dp, fn)
            try:
                st = os.stat(fp, follow_symlinks=False)
                sz = int(st.st_size)
            except OSError:
                continue
            bucket_sum += sz
            total_scanned_bytes += sz
            if len(largest_files) < n * 3 or sz > largest_files[-1][0]:
                largest_files.append((sz, fp))
                if len(largest_files) > n * 4:
                    largest_files.sort(key=lambda x: x[0], reverse=True)
                    largest_files = largest_files[:n * 2]
        dir_sizes[top_bucket] = dir_sizes.get(top_bucket, 0) + bucket_sum
        if scanned_files > max_scan:
            break

    largest_files.sort(key=lambda x: x[0], reverse=True)
    top_dirs = sorted(dir_sizes.items(), key=lambda x: x[1], reverse=True)[:n]
    return {
        "ok": True,
        "mode": "directory_usage",
        "path": target,
        "partition": part_info,
        "scanned_files": scanned_files,
        "truncated": scanned_files > max_scan,
        "total_scanned_bytes": total_scanned_bytes,
        "total_scanned_human": _human_size(total_scanned_bytes),
        "top_subdirs": [
            {"name": k, "size_bytes": v, "size_human": _human_size(v)} for k, v in top_dirs
        ],
        "largest_files": [
            {"path": p, "name": os.path.basename(p), "size_bytes": sz, "size_human": _human_size(sz)}
            for sz, p in largest_files[:n]
        ],
    }


# =====================================================================
# 2. ONAYLI DEĞİŞTİRME / TAŞIMA / SİLME PLANLAYICISI VE YÜRÜTÜCÜSÜ
# =====================================================================

def plan_file_action(tool_name: str, args: dict) -> dict:
    """
    AI'ın önerdiği dosya değiştirme / taşıma / silme / klasör oluşturma işlemini
    DİSKE HİÇBİR ŞEY YAZMADAN doğrular, sistem yolu korumasından geçirir ve
    sohbet onay kartı (InlineFileActionCard) için önizleme planı üretir.
    """
    fn = str(tool_name or "").strip().lower()
    args = dict(args or {})
    reason = str(args.get("reason") or "").strip()

    if fn == "create_directory":
        p = _normalize_path(args.get("path") or args.get("dir_path") or "")
        blocked, msg = is_protected_system_path(p, for_delete_or_move=False)
        if blocked:
            return {"ok": False, "action": fn, "error": msg}
        exists = os.path.isdir(p)
        return {
            "ok": True,
            "action": fn,
            "risk": "low",
            "title_tr": "Yeni Klasör Oluştur",
            "title_en": "Create Directory",
            "summary": f"{p}" + (" (zaten mevcut)" if exists else ""),
            "reason": reason,
            "target_path": p,
            "already_exists": exists,
            "items": [{"path": p, "exists": exists}],
            "diff_preview": "",
            "backup_default": False,
        }

    if fn == "edit_or_create_file":
        fp = _normalize_path(args.get("file_path") or args.get("path") or "")
        blocked, msg = is_protected_system_path(fp, for_delete_or_move=False)
        if blocked:
            return {"ok": False, "action": fn, "error": msg}
        if os.path.isdir(fp):
            return {"ok": False, "action": fn, "error": f"Belirtilen yol bir klasör: {fp}"}

        exists = os.path.isfile(fp)
        old_text = ""
        if exists:
            try:
                with open(fp, "rb") as f:
                    if b"\x00" in f.read(4096):
                        return {"ok": False, "action": fn, "error": "İkili (binary) dosya metin olarak düzenlenemez."}
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    old_text = f.read()
            except OSError as exc:
                return {"ok": False, "action": fn, "error": str(exc)}

        find_text = args.get("find_text")
        replace_text = args.get("replace_text")
        content = args.get("content")
        mode = str(args.get("mode") or "auto").strip().lower()

        if find_text is not None and str(find_text) != "":
            if not exists:
                return {"ok": False, "action": fn, "error": f"Değiştirilecek dosya bulunamadı: {fp}"}
            ft = str(find_text)
            rt = "" if replace_text is None else str(replace_text)
            if ft not in old_text:
                return {
                    "ok": False,
                    "action": fn,
                    "error": "Aranan metin (find_text) dosya içinde bulunamadı. Önce read_file_text ile satırları kontrol edin.",
                }
            new_text = old_text.replace(ft, rt)
            op_mode = "replace"
        elif mode == "append" and content is not None:
            new_text = old_text + str(content)
            op_mode = "append"
        elif content is not None:
            new_text = str(content)
            op_mode = "overwrite" if exists else "create"
        else:
            return {"ok": False, "action": fn, "error": "edit_or_create_file için 'content' veya 'find_text'+'replace_text' gereklidir."}

        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile=f"a/{os.path.basename(fp)}" if exists else "/dev/null",
                tofile=f"b/{os.path.basename(fp)}",
                lineterm="",
                n=3,
            )
        )
        if len(diff_lines) > 120:
            diff_preview = "\n".join(diff_lines[:120]) + f"\n... (+{len(diff_lines) - 120} satır daha)"
        else:
            diff_preview = "\n".join(diff_lines) if diff_lines else "(İçerik değişmedi)"

        return {
            "ok": True,
            "action": fn,
            "op_mode": op_mode,
            "risk": "medium" if exists else "low",
            "title_tr": "Dosyayı Düzenle" if exists else "Yeni Dosya Oluştur",
            "title_en": "Edit File" if exists else "Create New File",
            "summary": fp,
            "reason": reason,
            "file_path": fp,
            "exists": exists,
            "new_text": new_text,
            "old_size": len(old_text.encode("utf-8")),
            "new_size": len(new_text.encode("utf-8")),
            "items": [{"path": fp, "exists": exists, "mode": op_mode}],
            "diff_preview": diff_preview,
            "backup_default": exists,
        }

    if fn == "move_or_rename_files":
        raw_ops = args.get("operations")
        if not raw_ops and (args.get("source") or args.get("src")):
            raw_ops = [{"source": args.get("source") or args.get("src"), "destination": args.get("destination") or args.get("dst")}]
        if not isinstance(raw_ops, list) or not raw_ops:
            return {"ok": False, "action": fn, "error": "Taşınacak/yeniden adlandırılacak işlem listesi (operations) boş."}

        planned_ops = []
        any_overwrite = False
        for op in raw_ops[:50]:
            if not isinstance(op, dict):
                continue
            src = _normalize_path(op.get("source") or op.get("src") or "")
            dst = _normalize_path(op.get("destination") or op.get("dst") or "")
            if not src or not dst:
                return {"ok": False, "action": fn, "error": "Her taşıma işleminde source ve destination belirtilmelidir."}
            b_src, m_src = is_protected_system_path(src, for_delete_or_move=True)
            if b_src:
                return {"ok": False, "action": fn, "error": m_src}
            b_dst, m_dst = is_protected_system_path(dst, for_delete_or_move=False)
            if b_dst:
                return {"ok": False, "action": fn, "error": m_dst}
            if not os.path.exists(src):
                return {"ok": False, "action": fn, "error": f"Kaynak bulunamadı: {src}"}
            overwrites = os.path.exists(dst) and os.path.realpath(src) != os.path.realpath(dst) and not os.path.isdir(dst)
            if overwrites:
                any_overwrite = True
            planned_ops.append({
                "source": src,
                "destination": dst,
                "is_dir": os.path.isdir(src),
                "overwrites": overwrites,
            })

        if not planned_ops:
            return {"ok": False, "action": fn, "error": "Geçerli taşıma/adlandırma işlemi bulunamadı."}

        return {
            "ok": True,
            "action": fn,
            "risk": "medium",
            "title_tr": f"Taşı / Yeniden Adlandır ({len(planned_ops)} öğe)",
            "title_en": f"Move / Rename ({len(planned_ops)} items)",
            "summary": f"{planned_ops[0]['source']} → {planned_ops[0]['destination']}"
            + (f" (+{len(planned_ops) - 1})" if len(planned_ops) > 1 else ""),
            "reason": reason,
            "operations": planned_ops,
            "any_overwrite": any_overwrite,
            "items": planned_ops,
            "diff_preview": "",
            "backup_default": False,
        }

    if fn == "delete_files":
        raw_paths = args.get("paths")
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not raw_paths and args.get("path"):
            raw_paths = [args.get("path")]
        if not isinstance(raw_paths, list) or not raw_paths:
            return {"ok": False, "action": fn, "error": "Silinecek dosya veya klasör yolu (paths) belirtilmedi."}

        del_mode = str(args.get("mode") or "trash").strip().lower()
        if del_mode not in ("trash", "permanent"):
            del_mode = "trash"

        targets = []
        total_bytes = 0
        for rp in raw_paths[:50]:
            p = _normalize_path(rp)
            blocked, msg = is_protected_system_path(p, for_delete_or_move=True)
            if blocked:
                return {"ok": False, "action": fn, "error": msg}
            if not os.path.exists(p) and not os.path.islink(p):
                return {"ok": False, "action": fn, "error": f"Silinecek yol bulunamadı: {p}"}
            is_dir = os.path.isdir(p) and not os.path.islink(p)
            sz = 0
            if not is_dir:
                try:
                    sz = int(os.lstat(p).st_size)
                except OSError:
                    sz = 0
            else:
                # Klasör boyutunu hızlı tahmin et (en fazla 2000 dosya)
                cnt = 0
                for _dp, _dn, fns in os.walk(p, followlinks=False):
                    for fn_i in fns:
                        cnt += 1
                        if cnt > 2000:
                            break
                        try:
                            sz += os.lstat(os.path.join(_dp, fn_i)).st_size
                        except OSError:
                            pass
                    if cnt > 2000:
                        break
            total_bytes += sz
            targets.append({
                "path": p,
                "is_dir": is_dir,
                "size_bytes": sz,
                "size_human": _human_size(sz),
            })

        return {
            "ok": True,
            "action": fn,
            "risk": "danger" if del_mode == "permanent" else "high",
            "delete_mode": del_mode,
            "title_tr": (
                f"Kalıcı Olarak Sil ({len(targets)} öğe)"
                if del_mode == "permanent"
                else f"Çöp Kutusuna Taşı ({len(targets)} öğe)"
            ),
            "title_en": (
                f"Permanently Delete ({len(targets)} items)"
                if del_mode == "permanent"
                else f"Move to Trash ({len(targets)} items)"
            ),
            "summary": f"{len(targets)} öğe • {_human_size(total_bytes)}",
            "reason": reason,
            "targets": targets,
            "total_bytes": total_bytes,
            "total_human": _human_size(total_bytes),
            "items": targets,
            "diff_preview": "",
            "backup_default": False,
        }

    return {"ok": False, "action": fn, "error": f"Desteklenmeyen dosya işlemi: {fn}"}


def _move_to_trash(path: str) -> tuple:
    """
    Linux Freedesktop uyumlu Çöp Kutusuna taşıma.
    Önce `gio trash` dener (harici disklerde .Trash-1000 desteği); yoksa ~/.local/share/Trash kullanır.
    """
    gio_bin = shutil.which("gio")
    if gio_bin:
        try:
            proc = subprocess.run(
                [gio_bin, "trash", path],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0 and not os.path.exists(path):
                return True, "gio trash"
        except Exception:
            pass

    # Pure-Python Freedesktop Trash fallback
    trash_root = Path(os.path.expanduser("~/.local/share/Trash"))
    files_dir = trash_root / "files"
    info_dir = trash_root / "info"
    files_dir.mkdir(parents=True, exist_ok=True)
    info_dir.mkdir(parents=True, exist_ok=True)

    base = os.path.basename(path.rstrip("/")) or "item"
    stem, suf = os.path.splitext(base)
    dest_name = base
    n = 1
    while (files_dir / dest_name).exists() or (info_dir / f"{dest_name}.trashinfo").exists():
        dest_name = f"{stem}.{n}{suf}"
        n += 1

    dest_path = files_dir / dest_name
    info_path = info_dir / f"{dest_name}.trashinfo"
    del_date = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    info_txt = f"[Trash Info]\nPath={quote(path, safe='/')}\nDeletionDate={del_date}\n"
    info_path.write_text(info_txt, encoding="utf-8")
    shutil.move(path, str(dest_path))
    return True, str(dest_path)


def execute_file_action(plan: dict, create_backup: bool = True, delete_mode: str = "") -> dict:
    """
    Kullanıcı sohbet kartında 'Onayla ve Uygula' butonuna bastıktan sonra planı güvenle yürütür.
    """
    if not isinstance(plan, dict) or not plan.get("ok"):
        return {"ok": False, "error": (plan or {}).get("error") or "Geçersiz işlem planı."}

    action = str(plan.get("action") or "")

    try:
        if action == "create_directory":
            p = plan["target_path"]
            blocked, msg = is_protected_system_path(p, for_delete_or_move=False)
            if blocked:
                return {"ok": False, "error": msg}
            os.makedirs(p, exist_ok=True)
            return {"ok": True, "action": action, "path": p, "message": f"Klasör hazırlandı: {p}"}

        if action == "edit_or_create_file":
            fp = plan["file_path"]
            blocked, msg = is_protected_system_path(fp, for_delete_or_move=False)
            if blocked:
                return {"ok": False, "error": msg}

            parent = os.path.dirname(fp)
            if parent:
                os.makedirs(parent, exist_ok=True)

            backup_path = ""
            if create_backup and os.path.isfile(fp):
                backup_path = f"{fp}.bak"
                idx = 1
                while os.path.exists(backup_path):
                    backup_path = f"{fp}.bak.{idx}"
                    idx += 1
                shutil.copy2(fp, backup_path)

            tmp_path = f"{fp}.tmp.{os.getpid()}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(plan["new_text"])
            os.replace(tmp_path, fp)

            out = {
                "ok": True,
                "action": action,
                "file_path": fp,
                "op_mode": plan.get("op_mode", "edit"),
                "message": f"Dosya kaydedildi: {fp}",
            }
            if backup_path:
                out["backup_path"] = backup_path
                out["message"] += f" (Yedek: {os.path.basename(backup_path)})"
            return out

        if action == "move_or_rename_files":
            done = []
            for op in (plan.get("operations") or []):
                src = op["source"]
                dst = op["destination"]
                b1, m1 = is_protected_system_path(src, for_delete_or_move=True)
                b2, m2 = is_protected_system_path(dst, for_delete_or_move=False)
                if b1:
                    return {"ok": False, "error": m1, "completed": done}
                if b2:
                    return {"ok": False, "error": m2, "completed": done}
                dst_parent = os.path.dirname(dst)
                if dst_parent:
                    os.makedirs(dst_parent, exist_ok=True)
                shutil.move(src, dst)
                done.append({"source": src, "destination": dst})
            return {
                "ok": True,
                "action": action,
                "moved": done,
                "count": len(done),
                "message": f"{len(done)} öğe taşındı / yeniden adlandırıldı.",
            }

        if action == "delete_files":
            eff_mode = (delete_mode or plan.get("delete_mode") or "trash").strip().lower()
            if eff_mode not in ("trash", "permanent"):
                eff_mode = "trash"
            removed = []
            for t in (plan.get("targets") or []):
                p = t["path"]
                blocked, msg = is_protected_system_path(p, for_delete_or_move=True)
                if blocked:
                    return {"ok": False, "error": msg, "removed": removed}
                if not os.path.exists(p) and not os.path.islink(p):
                    continue
                if eff_mode == "trash":
                    _move_to_trash(p)
                else:
                    if os.path.isdir(p) and not os.path.islink(p):
                        shutil.rmtree(p)
                    else:
                        os.unlink(p)
                removed.append(p)

            msg_ok = (
                f"{len(removed)} öğe Çöp Kutusuna taşındı."
                if eff_mode == "trash"
                else f"{len(removed)} öğe kalıcı olarak silindi."
            )
            return {
                "ok": True,
                "action": action,
                "delete_mode": eff_mode,
                "removed": removed,
                "count": len(removed),
                "message": msg_ok,
            }

        return {"ok": False, "error": f"Bilinmeyen işlem: {action}"}
    except Exception as exc:
        return {"ok": False, "action": action, "error": str(exc)}


# =====================================================================
# 3. OPENAI TOOL ŞEMALARI
# =====================================================================

FILE_READ_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": (
                "List files and subfolders inside any local directory or mounted drive with sizes and timestamps. "
                "Read-only and runs automatically."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (e.g. '/mnt/Sirius', '~/Downloads')."},
                    "max_depth": {"type": "integer", "description": "Folder recursion depth (1 to 3, default 1)."},
                    "max_entries": {"type": "integer", "description": "Maximum entries to return (default 120)."},
                    "include_hidden": {"type": "boolean", "description": "Include dot-files/folders (default false)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_files",
            "description": (
                "Find files across the indexed Library/Disks catalog OR inside a specific folder (`root_dir`) "
                "by filename/keyword, extension, minimum size in MB, or recent modification days. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Filename, wildcard (e.g. '*.srt'), or keyword."},
                    "root_dir": {"type": "string", "description": "Optional specific folder/disk path to search directly."},
                    "ext": {"type": "string", "description": "Optional extension filter (e.g. '.pdf', '.mkv', '.srt')."},
                    "min_size_mb": {"type": "number", "description": "Optional minimum file size in MB (e.g. 500)."},
                    "modified_days": {"type": "integer", "description": "Optional: only files modified within last N days."},
                    "limit": {"type": "integer", "description": "Maximum results (default 40)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file_text",
            "description": (
                "Read text, source code, config, subtitle (.srt), log, or document (PDF/EPUB/DOCX/XLSX) contents "
                "from any local file with line numbers. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Absolute path to the file."},
                    "start_line": {"type": "integer", "description": "First line number (default 1)."},
                    "end_line": {"type": "integer", "description": "Last line number (default 200)."},
                    "max_chars": {"type": "integer", "description": "Max characters (default 16000)."},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "disk_usage_report",
            "description": (
                "Show all mounted Linux disks (with filesystem type, total/used/free GB) when `path` is empty, "
                "or find the largest subdirectories and files inside a specific disk/folder. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional folder/disk path (leave empty to list all mounted disks)."},
                    "top_n": {"type": "integer", "description": "Number of largest items to report (default 12)."},
                },
            },
        },
    },
]

FILE_MUTATING_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "edit_or_create_file",
            "description": (
                "Propose creating a new file or editing an existing text/code/config/subtitle file. "
                "ALWAYS displays an interactive diff preview & confirmation card to the user before modifying disk."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Absolute path to the file to create or edit."},
                    "content": {"type": "string", "description": "Full file content (for creating or replacing entire file)."},
                    "find_text": {"type": "string", "description": "Exact existing snippet to replace (for targeted edits)."},
                    "replace_text": {"type": "string", "description": "Replacement snippet when find_text is used."},
                    "mode": {"type": "string", "enum": ["auto", "overwrite", "append"], "description": "Write mode (default 'auto')."},
                    "reason": {"type": "string", "description": "Short explanation shown to the user on the approval card."},
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_or_rename_files",
            "description": (
                "Propose moving or renaming one or more files/folders (e.g. organizing Downloads or fixing filenames). "
                "ALWAYS shows an approval card with exact source -> destination preview to the user first."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "operations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "destination": {"type": "string"},
                            },
                            "required": ["source", "destination"],
                        },
                        "description": "List of {source, destination} move/rename operations.",
                    },
                    "reason": {"type": "string", "description": "Short explanation shown to the user."},
                },
                "required": ["operations"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_files",
            "description": (
                "Propose deleting one or more user files or folders. Defaults to safe recoverable Linux Trash (`mode='trash'`). "
                "ALWAYS displays a confirmation card to the user before anything is deleted."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of absolute file/folder paths to delete.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["trash", "permanent"],
                        "description": "Deletion mode: 'trash' (recoverable, default) or 'permanent'.",
                    },
                    "reason": {"type": "string", "description": "Short explanation shown to the user."},
                },
                "required": ["paths"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_directory",
            "description": (
                "Propose creating a new directory (including parent folders). "
                "ALWAYS displays a confirmation card to the user first."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute directory path to create."},
                    "reason": {"type": "string", "description": "Short explanation shown to the user."},
                },
                "required": ["path"],
            },
        },
    },
]

FILE_MANAGER_AGENT_TOOLS = FILE_READ_AGENT_TOOLS + FILE_MUTATING_AGENT_TOOLS
FILE_READ_TOOL_NAMES = {t["function"]["name"] for t in FILE_READ_AGENT_TOOLS}
FILE_MUTATING_TOOL_NAMES = {t["function"]["name"] for t in FILE_MUTATING_AGENT_TOOLS}
FILE_ALL_TOOL_NAMES = FILE_READ_TOOL_NAMES | FILE_MUTATING_TOOL_NAMES
