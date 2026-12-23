"""
Linux AI Studio — SQLite FTS5 Kütüphane İndeksleyici (NTFS / Btrfs / EXT4 / exFAT / XFS / NAS)
9 kategori: E-Kitaplar, Müzik, Filmler, Diziler, Ofis, Fontlar, Resimler, Projeler, Torrentler.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.config_manager import ConfigManager
from core.library.parsers import (
    _PROJECT_MARKERS,
    clean_media_title,
    extract_ebook_text,
    extract_font_metadata,
    extract_image_metadata,
    extract_office_text,
    find_external_subtitles,
    inspect_project_dir,
    parse_series_episode,
    parse_torrent_file,
    probe_media_metadata,
)

LIBRARY_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/library.db"))

LIBRARY_CATEGORIES = [
    {
        "key": "ebooks",
        "icon": "📖",
        "tr": "E-Kitaplar",
        "en": "E-Books",
        "exts": (".epub", ".pdf", ".fb2", ".txt", ".md", ".rtf", ".cbz", ".cbr", ".mobi", ".azw", ".azw3", ".djvu", ".chm"),
    },
    {
        "key": "music",
        "icon": "🎵",
        "tr": "Müzik",
        "en": "Music",
        "exts": (".mp3", ".flac", ".ogg", ".opus", ".wav", ".m4a", ".m4b", ".aac", ".wma", ".aiff", ".aif", ".alac", ".ape", ".wv", ".mid", ".midi", ".dsf"),
    },
    {
        "key": "movies",
        "icon": "🎬",
        "tr": "Filmler",
        "en": "Movies",
        "exts": (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".m2ts", ".mts", ".wmv", ".flv", ".mpg", ".mpeg", ".vob", ".3gp", ".ogv", ".rmvb", ".divx", ".iso"),
    },
    {
        "key": "series",
        "icon": "📺",
        "tr": "Diziler",
        "en": "TV Series",
        "exts": (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".m2ts", ".mts", ".wmv", ".flv", ".mpg", ".mpeg", ".vob", ".3gp", ".ogv", ".rmvb", ".divx"),
    },
    {
        "key": "office",
        "icon": "📊",
        "tr": "Ofis",
        "en": "Office",
        "exts": (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".csv", ".tsv", ".pdf", ".rtf", ".txt", ".json", ".xml", ".yaml", ".yml"),
    },
    {
        "key": "images",
        "icon": "🖼",
        "tr": "Resimler",
        "en": "Images",
        "exts": (".png", ".jpg", ".jpeg", ".jfif", ".webp", ".avif", ".gif", ".bmp", ".svg", ".tiff", ".tif", ".heic", ".heif", ".ico", ".psd", ".raw", ".cr2", ".nef", ".arw", ".dng", ".tga"),
    },
    {
        "key": "fonts",
        "icon": "🔤",
        "tr": "Fontlar",
        "en": "Fonts",
        "exts": (".ttf", ".otf", ".woff", ".woff2", ".ttc"),
    },
    {
        "key": "projects",
        "icon": "💻",
        "tr": "Projeler",
        "en": "Projects",
        "exts": (),  # Klasör bazlı proje tespiti
    },
    {
        "key": "torrents",
        "icon": "🧲",
        "tr": "Torrent",
        "en": "Torrents",
        "exts": (".torrent",),
    },
    {
        "key": "files",
        "icon": "💾",
        "tr": "Diskler & Dosyalar",
        "en": "Disks & Files",
        "exts": ("*",),  # Uzantı sınırı olmadan tüm dosyalar
    },
]

CATEGORY_BY_KEY = {c["key"]: c for c in LIBRARY_CATEGORIES}

_GLOBAL_SKIP_DIR_NAMES = {
    ".git", ".hg", ".svn", ".Trash-1000", "$RECYCLE.BIN",
    "System Volume Information", "lost+found", ".Spotlight-V100", ".fseventsd",
}

_PROJECT_SKIP_DIR_NAMES = _GLOBAL_SKIP_DIR_NAMES | {
    "node_modules", "__pycache__", ".venv", "venv", ".cache", ".tox", "target", "build", "dist",
}

_SKIP_DIR_NAMES = _PROJECT_SKIP_DIR_NAMES

_TEXT_EXCERPT_EXTS = {
    ".txt", ".md", ".py", ".sh", ".bash", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".log", ".srt", ".vtt", ".csv", ".tsv", ".xml", ".html", ".css", ".js", ".ts",
    ".c", ".cpp", ".h", ".hpp", ".rs", ".go", ".java", ".sql",
}


def list_mounted_disks() -> list:
    """Linux /proc/mounts üzerinden gerçek yerel ve harici disk bağlama noktalarını doluluk bilgisiyle döndürür."""
    virtual_fs = {
        "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "pstore",
        "efivarfs", "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "mqueue",
        "hugetlbfs", "autofs", "ramfs", "squashfs", "overlay", "nsfs", "binfmt_misc",
        "rpc_pipefs", "fuse.portal", "fuse.gvfsd-fuse", "portal",
    }
    skip_prefixes = ("/proc", "/sys", "/dev", "/run/user", "/snap", "/var/lib/docker", "/boot")
    seen_mps = set()
    disks = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, raw_mp, fstype = parts[0], parts[1], parts[2]
                mp = raw_mp.replace("\\040", " ")
                if fstype.lower() in virtual_fs:
                    continue
                if any(mp == sp or mp.startswith(sp + "/") for sp in skip_prefixes):
                    continue
                if mp in seen_mps or not os.path.isdir(mp):
                    continue
                # Yalnızca gerçek disk veya ağ paylaşımlarını göster
                if not (dev.startswith("/dev/") or ":" in dev or dev.startswith("//") or mp.startswith(("/mnt/", "/media/", "/run/media/"))):
                    continue
                seen_mps.add(mp)
                try:
                    du = os.statvfs(mp)
                    total = int(du.f_blocks * du.f_frsize)
                    free = int(du.f_bavail * du.f_frsize)
                    used = max(0, total - int(du.f_bfree * du.f_frsize))
                    if total <= 0:
                        continue
                    pct = round((used / float(total)) * 100.0, 1)
                except OSError:
                    continue
                label = os.path.basename(mp.rstrip("/")) or ("Kök (/)" if mp == "/" else mp)
                disks.append({
                    "mount_point": mp,
                    "label": label,
                    "device": dev,
                    "fs_type": fstype.upper(),
                    "total_bytes": total,
                    "used_bytes": used,
                    "free_bytes": free,
                    "pct_used": pct,
                })
    except Exception:
        pass
    # Kullanıcı ev dizinini de hızlı erişim seçeneği olarak ekle (ayrı disk değilse)
    home = os.path.abspath(os.path.expanduser("~"))
    if home not in seen_mps and os.path.isdir(home):
        try:
            du = os.statvfs(home)
            total = int(du.f_blocks * du.f_frsize)
            free = int(du.f_bavail * du.f_frsize)
            used = max(0, total - int(du.f_bfree * du.f_frsize))
            disks.insert(0, {
                "mount_point": home,
                "label": os.path.basename(home) or "Home",
                "device": "home",
                "fs_type": detect_mount_filesystem(home),
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
                "pct_used": round((used / float(total)) * 100.0, 1) if total > 0 else 0.0,
            })
        except OSError:
            pass
    # /mnt ve /media disklerini öne al, kök (/) en sona gelsin
    disks.sort(key=lambda d: (1 if d["mount_point"] == "/" else 0, d["mount_point"]))
    return disks


def detect_mount_filesystem(path_str: str) -> str:
    """Linux /proc/mounts üzerinden bir klasörün bağlı olduğu dosya sistemini (ext4, btrfs, ntfs3, exfat...) döndürür."""
    try:
        target = os.path.abspath(path_str)
        best_mp = ""
        best_fs = ""
        with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mp = parts[1].replace("\\040", " ")
                fstype = parts[2]
                if target == mp or target.startswith(mp.rstrip("/") + "/"):
                    if len(mp) > len(best_mp):
                        best_mp = mp
                        best_fs = fstype
        return best_fs.upper() if best_fs else "LOCAL"
    except Exception:
        return "LOCAL"


class LibraryManager:
    """
    SQLite FTS5 destekli yüksek hızlı yerel Kütüphane veritabanı ve artımlı indeksleyici.
    NTFS / Btrfs / EXT4 / exFAT / XFS / NAS fark etmeksizin tüm bağlı klasörleri indeksler.
    """

    def __init__(self, db_path: Optional[Path] = None, config: Optional[ConfigManager] = None):
        self.db_path = Path(db_path) if db_path else LIBRARY_DB_PATH
        self._lock = threading.Lock()
        if config is not None:
            self.config = config
        else:
            try:
                self.config = ConfigManager()
            except Exception:
                self.config = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS library_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    path TEXT NOT NULL,
                    root_dir TEXT NOT NULL,
                    name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    ext TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    mtime INTEGER DEFAULT 0,
                    author TEXT DEFAULT '',
                    album TEXT DEFAULT '',
                    series_name TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0,
                    year TEXT DEFAULT '',
                    duration_sec REAL DEFAULT 0.0,
                    width INTEGER DEFAULT 0,
                    height INTEGER DEFAULT 0,
                    meta_json TEXT DEFAULT '{}',
                    excerpt TEXT DEFAULT '',
                    indexed_at INTEGER DEFAULT 0,
                    UNIQUE(category, path)
                )
            """)
            # Eski şemadan (path TEXT NOT NULL UNIQUE) çoklu kategori destekli UNIQUE(category, path) şemasına güvenli geçiş
            tbl_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='library_items'"
            ).fetchone()
            tbl_sql = str(tbl_row["sql"] if tbl_row else "")
            if "UNIQUE(category, path)" not in tbl_sql and "path TEXT NOT NULL UNIQUE" in tbl_sql:
                conn.execute("DROP TABLE IF EXISTS library_items_mig")
                conn.execute("""
                    CREATE TABLE library_items_mig (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        category TEXT NOT NULL,
                        path TEXT NOT NULL,
                        root_dir TEXT NOT NULL,
                        name TEXT NOT NULL,
                        title TEXT NOT NULL,
                        ext TEXT DEFAULT '',
                        size_bytes INTEGER DEFAULT 0,
                        mtime INTEGER DEFAULT 0,
                        author TEXT DEFAULT '',
                        album TEXT DEFAULT '',
                        series_name TEXT DEFAULT '',
                        season INTEGER DEFAULT 0,
                        episode INTEGER DEFAULT 0,
                        year TEXT DEFAULT '',
                        duration_sec REAL DEFAULT 0.0,
                        width INTEGER DEFAULT 0,
                        height INTEGER DEFAULT 0,
                        meta_json TEXT DEFAULT '{}',
                        excerpt TEXT DEFAULT '',
                        indexed_at INTEGER DEFAULT 0,
                        UNIQUE(category, path)
                    )
                """)
                conn.execute("""
                    INSERT OR IGNORE INTO library_items_mig (
                        id, category, path, root_dir, name, title, ext, size_bytes, mtime,
                        author, album, series_name, season, episode, year,
                        duration_sec, width, height, meta_json, excerpt, indexed_at
                    )
                    SELECT
                        id, category, path, root_dir, name, title, ext, size_bytes, mtime,
                        author, album, series_name, season, episode, year,
                        duration_sec, width, height, meta_json, excerpt, indexed_at
                    FROM library_items
                """)
                conn.execute("DROP TABLE library_items")
                conn.execute("ALTER TABLE library_items_mig RENAME TO library_items")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_cat ON library_items(category)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_path ON library_items(path)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_root ON library_items(root_dir)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_series ON library_items(series_name, season, episode)")
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(
                    title, name, author, album, series_name, excerpt, path,
                    content='library_items', content_rowid='id',
                    tokenize='unicode61 remove_diacritics 2'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS watch_progress (
                    path TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    series_name TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0,
                    position_sec REAL DEFAULT 0.0,
                    duration_sec REAL DEFAULT 0.0,
                    updated_at INTEGER DEFAULT 0
                )
            """)
            conn.commit()

    # ---- Klasör Yönetimi ----
    def get_folders(self) -> dict:
        raw = {}
        if self.config is not None:
            try:
                raw = self.config.get("library_folders", {}) or {}
            except Exception:
                raw = {}
        out = {}
        for c in LIBRARY_CATEGORIES:
            vals = raw.get(c["key"], [])
            out[c["key"]] = [str(p) for p in vals if str(p).strip()] if isinstance(vals, list) else []
        return out

    def add_folder(self, category: str, folder_path: str) -> bool:
        if category not in CATEGORY_BY_KEY or not folder_path:
            return False
        norm = os.path.abspath(os.path.expanduser(folder_path))
        if not os.path.isdir(norm):
            return False
        folders = self.get_folders()
        if norm not in folders[category]:
            folders[category].append(norm)
            if self.config is not None:
                self.config.set("library_folders", folders)
            return True
        return False

    def remove_folder(self, category: str, folder_path: str) -> bool:
        if category not in CATEGORY_BY_KEY or not folder_path:
            return False
        raw_in = str(folder_path).strip()
        norm = os.path.abspath(os.path.expanduser(raw_in))
        folders = self.get_folders()
        cat_list = folders.get(category, [])
        matched = []
        kept = []
        for p in cat_list:
            p_norm = os.path.abspath(os.path.expanduser(p))
            if p == raw_in or p_norm == norm or p.rstrip("/") == raw_in.rstrip("/"):
                matched.append(p)
            else:
                kept.append(p)
        if not matched:
            return False
        folders[category] = kept
        if self.config is not None:
            self.config.set("library_folders", folders)
        with self._lock, self._connect() as conn:
            roots_to_del = list({norm, raw_in, *matched, *(os.path.abspath(os.path.expanduser(m)) for m in matched)})
            for rdel in roots_to_del:
                conn.execute("DELETE FROM library_items WHERE category = ? AND root_dir = ?", (category, rdel))
                prefix = rdel.rstrip("/") + "/"
                conn.execute("DELETE FROM library_items WHERE category = ? AND path LIKE ?", (category, prefix + "%"))
            self._rebuild_fts(conn)
            conn.commit()
        return True

    @staticmethod
    def _rebuild_fts(conn: sqlite3.Connection):
        conn.execute("INSERT INTO library_fts(library_fts) VALUES('rebuild')")

    # ---- Artımlı İndeksleme (Duraklat / Devam Et / Durdur Destekli) ----
    def index_category(self, category: str, progress_cb=None, cancel_check=None, pause_check=None) -> dict:
        if category not in CATEGORY_BY_KEY:
            return {"added": 0, "updated": 0, "removed": 0, "total": 0, "cancelled": False}
        cat_spec = CATEGORY_BY_KEY[category]
        exts = set(cat_spec["exts"])
        roots = [r for r in self.get_folders().get(category, []) if os.path.isdir(r)]

        with self._lock, self._connect() as conn:
            existing_map = {
                row["path"]: (int(row["mtime"] or 0), int(row["size_bytes"] or 0))
                for row in conn.execute("SELECT path, mtime, size_bytes FROM library_items WHERE category = ?", (category,))
            }

        seen_paths = set()
        added = 0
        updated = 0
        scanned = 0
        batch_upserts = []

        def _flush():
            if not batch_upserts:
                return
            with self._lock, self._connect() as conn:
                conn.executemany("""
                    INSERT INTO library_items (
                        category, path, root_dir, name, title, ext, size_bytes, mtime,
                        author, album, series_name, season, episode, year,
                        duration_sec, width, height, meta_json, excerpt, indexed_at
                    ) VALUES (
                        :category, :path, :root_dir, :name, :title, :ext, :size_bytes, :mtime,
                        :author, :album, :series_name, :season, :episode, :year,
                        :duration_sec, :width, :height, :meta_json, :excerpt, :indexed_at
                    )
                    ON CONFLICT(category, path) DO UPDATE SET
                        root_dir=excluded.root_dir,
                        name=excluded.name, title=excluded.title, ext=excluded.ext,
                        size_bytes=excluded.size_bytes, mtime=excluded.mtime,
                        author=excluded.author, album=excluded.album,
                        series_name=excluded.series_name, season=excluded.season,
                        episode=excluded.episode, year=excluded.year,
                        duration_sec=excluded.duration_sec, width=excluded.width,
                        height=excluded.height, meta_json=excluded.meta_json,
                        excerpt=excluded.excerpt, indexed_at=excluded.indexed_at
                """, batch_upserts)
                conn.commit()
            batch_upserts.clear()

        def _wait_if_paused() -> bool:
            """Duraklatıldıysa bekle; iptal edildiyse True döner."""
            if pause_check and pause_check():
                _flush()
                while pause_check():
                    if cancel_check and cancel_check():
                        return True
                    time.sleep(0.1)
            return bool(cancel_check and cancel_check())

        for root in roots:
            if _wait_if_paused():
                break
            visited_realpaths = set()
            visited_inodes = set()
            allow_all_exts = ("*" in exts)
            skip_dirs = _PROJECT_SKIP_DIR_NAMES if category in ("projects", "files") else _GLOBAL_SKIP_DIR_NAMES

            if category == "projects":
                # Proje klasörlerini tespit et (kökün kendisi veya 5 derinliğe kadar alt klasörler)
                proj_dirs = self._discover_projects(root, max_depth=5)
                for pd in proj_dirs:
                    if _wait_if_paused():
                        break
                    ap = os.path.abspath(pd)
                    seen_paths.add(ap)
                    scanned += 1
                    try:
                        st = os.stat(ap)
                        mtime = int(st.st_mtime)
                    except OSError:
                        continue
                    prev = existing_map.get(ap)
                    if prev and prev[0] == mtime:
                        continue
                    pinfo = inspect_project_dir(ap)
                    row = {
                        "category": "projects",
                        "path": ap,
                        "root_dir": root,
                        "name": pinfo["name"],
                        "title": pinfo["name"],
                        "ext": "DIR",
                        "size_bytes": 0,
                        "mtime": mtime,
                        "author": pinfo.get("git_branch", ""),
                        "album": ", ".join(pinfo.get("languages") or []),
                        "series_name": "",
                        "season": 0,
                        "episode": 0,
                        "year": "",
                        "duration_sec": 0.0,
                        "width": 0,
                        "height": 0,
                        "meta_json": json.dumps(pinfo, ensure_ascii=False),
                        "excerpt": pinfo.get("readme_excerpt", "")[:1000],
                        "indexed_at": int(time.time()),
                    }
                    batch_upserts.append(row)
                    if prev:
                        updated += 1
                    else:
                        added += 1
                    if progress_cb and (scanned % 10 == 0 or scanned == 1):
                        progress_cb(category, scanned, ap)
                continue

            for cur_root, dirnames, filenames in os.walk(root, followlinks=True):
                if _wait_if_paused():
                    break
                try:
                    real_d = os.path.realpath(cur_root)
                    if real_d in visited_realpaths:
                        dirnames[:] = []
                        continue
                    visited_realpaths.add(real_d)
                    st_d = os.stat(cur_root)
                    if st_d.st_ino and st_d.st_ino > 0:
                        ino = (st_d.st_dev, st_d.st_ino)
                        if ino in visited_inodes:
                            dirnames[:] = []
                            continue
                        visited_inodes.add(ino)
                except OSError:
                    dirnames[:] = []
                    continue

                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in skip_dirs]

                for fname in filenames:
                    if _wait_if_paused():
                        break
                    if fname.startswith("."):
                        continue
                    ext = os.path.splitext(fname)[1].lower()
                    if not allow_all_exts and ext not in exts:
                        continue
                    ap = os.path.abspath(os.path.join(cur_root, fname))
                    try:
                        st = os.stat(ap)
                        fsize = int(st.st_size)
                        mtime = int(st.st_mtime)
                    except OSError:
                        continue
                    if fsize <= 0 and not allow_all_exts:
                        continue

                    seen_paths.add(ap)
                    scanned += 1
                    prev = existing_map.get(ap)
                    if prev and prev[0] == mtime and prev[1] == fsize:
                        if progress_cb and (scanned % 50 == 0):
                            progress_cb(category, scanned, ap)
                        continue

                    row = self._build_item_row(category, ap, root, fname, ext, fsize, mtime)
                    batch_upserts.append(row)
                    if prev:
                        updated += 1
                    else:
                        added += 1
                    if len(batch_upserts) >= 40:
                        _flush()
                    if progress_cb and (scanned % 15 == 0 or scanned == 1):
                        progress_cb(category, scanned, ap)

        _flush()

        # Silinmiş dosyaları veritabanından temizle (iptal edilmediyse)
        was_cancelled = bool(cancel_check and cancel_check())
        removed = 0
        if not was_cancelled:
            stale = [p for p in existing_map.keys() if p not in seen_paths]
            if stale:
                with self._lock, self._connect() as conn:
                    for i in range(0, len(stale), 200):
                        chunk = stale[i:i + 200]
                        qmarks = ",".join("?" for _ in chunk)
                        conn.execute(f"DELETE FROM library_items WHERE category = ? AND path IN ({qmarks})", [category] + chunk)
                    conn.commit()
                removed = len(stale)

        with self._lock, self._connect() as conn:
            self._rebuild_fts(conn)
            total = conn.execute("SELECT COUNT(*) FROM library_items WHERE category = ?", (category,)).fetchone()[0]
            conn.commit()
        return {"added": added, "updated": updated, "removed": removed, "total": int(total), "cancelled": was_cancelled}

    @staticmethod
    def _discover_projects(root: str, max_depth: int = 3) -> list:
        found = []
        root_p = Path(root)

        def _is_project(d: Path) -> bool:
            if (d / ".git").exists():
                return True
            return any((d / m).is_file() for m in _PROJECT_MARKERS)

        if _is_project(root_p):
            return [str(root_p)]

        def _walk(cur: Path, depth: int):
            if depth > max_depth:
                return
            try:
                for entry in os.scandir(cur):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name.startswith(".") or entry.name in _SKIP_DIR_NAMES:
                        continue
                    sub = Path(entry.path)
                    if _is_project(sub):
                        found.append(str(sub))
                    else:
                        _walk(sub, depth + 1)
            except OSError:
                pass

        _walk(root_p, 1)
        return found

    @staticmethod
    def _build_item_row(category: str, ap: str, root: str, fname: str, ext: str, fsize: int, mtime: int) -> dict:
        row = {
            "category": category,
            "path": ap,
            "root_dir": root,
            "name": fname,
            "title": Path(fname).stem,
            "ext": ext.lstrip(".").upper(),
            "size_bytes": fsize,
            "mtime": mtime,
            "author": "",
            "album": "",
            "series_name": "",
            "season": 0,
            "episode": 0,
            "year": "",
            "duration_sec": 0.0,
            "width": 0,
            "height": 0,
            "meta_json": "{}",
            "excerpt": "",
            "indexed_at": int(time.time()),
        }

        rel_dir_tokens = ""
        try:
            rel_p = os.path.relpath(os.path.dirname(ap), root)
            if rel_p and rel_p != ".":
                rel_dir_tokens = re.sub(r"[\\/_.\-]+", " ", rel_p).strip()
        except Exception:
            rel_dir_tokens = ""

        if category == "ebooks":
            eb = extract_ebook_text(ap, max_chars=2400)
            row["title"] = eb.get("title") or row["title"]
            row["author"] = eb.get("author") or ""
            row["excerpt"] = " ".join(x for x in (rel_dir_tokens, (eb.get("text") or "")[:1200]) if x)[:1400]
            row["meta_json"] = json.dumps({"chapters": eb.get("chapters", 0), "format": eb.get("format", "")}, ensure_ascii=False)

        elif category == "office":
            of = extract_office_text(ap, max_chars=2400)
            row["excerpt"] = " ".join(x for x in (rel_dir_tokens, (of.get("text") or "")[:1200]) if x)[:1400]
            row["meta_json"] = json.dumps({"sheets_or_slides": of.get("sheets_or_slides", 0), "format": of.get("format", "")}, ensure_ascii=False)

        elif category == "music":
            pm = probe_media_metadata(ap, is_video=False)
            artist = pm.get("artist") or ""
            title = pm.get("title") or ""
            if not title:
                stem = Path(fname).stem
                if " - " in stem:
                    a_p, t_p = stem.split(" - ", 1)
                    artist = artist or a_p.strip()
                    title = t_p.strip()
                else:
                    title = stem
            row["title"] = title
            row["author"] = artist
            row["album"] = pm.get("album") or Path(ap).parent.name
            row["year"] = pm.get("year") or ""
            row["duration_sec"] = float(pm.get("duration_sec") or 0.0)
            row["excerpt"] = " ".join(x for x in (rel_dir_tokens, artist, title, row["album"], pm.get("genre", "")) if x)
            row["meta_json"] = json.dumps({"genre": pm.get("genre", "")}, ensure_ascii=False)

        elif category in ("movies", "series"):
            clean_t, yr = clean_media_title(fname)
            ser = parse_series_episode(ap)
            pm = probe_media_metadata(ap, is_video=True)
            subs = find_external_subtitles(ap)
            row["title"] = clean_t
            row["year"] = yr or pm.get("year", "")
            row["duration_sec"] = float(pm.get("duration_sec") or 0.0)
            row["width"] = int(pm.get("width") or 0)
            row["height"] = int(pm.get("height") or 0)
            if ser["is_series"]:
                row["series_name"] = ser["series_name"]
                row["season"] = ser["season"]
                row["episode"] = ser["episode"]
                row["title"] = f"{ser['series_name']} S{ser['season']:02d}E{ser['episode']:02d}"
            elif category == "series":
                row["series_name"] = Path(ap).parent.name
            meta_obj = {
                "external_subs": subs,
                "embedded_subs": pm.get("embedded_subs") or [],
            }
            sub_langs = sorted({s.get("lang", "") for s in subs if s.get("lang")} | {s.get("lang", "") for s in meta_obj["embedded_subs"] if s.get("lang")})
            row["excerpt"] = " ".join(x for x in (rel_dir_tokens, row["series_name"], clean_t, yr, " ".join(sub_langs)) if x)
            row["meta_json"] = json.dumps(meta_obj, ensure_ascii=False)

        elif category == "fonts":
            fm = extract_font_metadata(ap)
            row["title"] = fm["family"]
            row["author"] = fm["style"]
            row["excerpt"] = f"{fm['family']} {fm['style']} {fm['format']}"
            row["meta_json"] = json.dumps(fm, ensure_ascii=False)

        elif category == "images":
            im = extract_image_metadata(ap)
            row["width"] = int(im.get("width") or 0)
            row["height"] = int(im.get("height") or 0)
            row["year"] = (im.get("exif_date") or "")[:4]
            row["author"] = im.get("camera") or ""
            row["excerpt"] = f"{fname} {row['width']}x{row['height']} {im.get('camera', '')}"
            row["meta_json"] = json.dumps(im, ensure_ascii=False)

        elif category == "torrents":
            tm = parse_torrent_file(ap)
            row["title"] = tm["name"]
            row["size_bytes"] = int(tm["total_bytes"] or fsize)
            row["author"] = tm.get("tracker", "")
            sample_files = ", ".join(x["path"] for x in (tm.get("files") or [])[:12])
            row["excerpt"] = f"{tm['name']} {sample_files}"[:1000]
            row["meta_json"] = json.dumps(tm, ensure_ascii=False)

        elif category == "files":
            row["title"] = fname
            row["author"] = os.path.basename(os.path.dirname(ap))
            excerpt_parts = [rel_dir_tokens, fname, row["ext"]]
            if ext in _TEXT_EXCERPT_EXTS and 0 < fsize <= 256 * 1024:
                try:
                    snippet = Path(ap).read_text(encoding="utf-8", errors="ignore")[:700]
                    if snippet.strip():
                        excerpt_parts.append(snippet.strip())
                except Exception:
                    pass
            row["excerpt"] = " ".join(p for p in excerpt_parts if p)[:1200]
            row["meta_json"] = json.dumps({"parent_dir": os.path.dirname(ap)}, ensure_ascii=False)

        return row

    def index_all(self, progress_cb=None, cancel_check=None, pause_check=None) -> dict:
        summary = {}
        for c in LIBRARY_CATEGORIES:
            if cancel_check and cancel_check():
                break
            summary[c["key"]] = self.index_category(
                c["key"],
                progress_cb=progress_cb,
                cancel_check=cancel_check,
                pause_check=pause_check,
            )
        return summary

    # ---- Arama, Listeleme & İstatistik ----
    def get_counts(self) -> dict:
        counts = {c["key"]: 0 for c in LIBRARY_CATEGORIES}
        with self._lock, self._connect() as conn:
            for row in conn.execute("SELECT category, COUNT(*) AS cnt FROM library_items GROUP BY category"):
                counts[row["category"]] = int(row["cnt"])
        return counts

    def get_folder_stats(self, category: str) -> dict:
        """Seçili kategoride her bağlı kök klasör için (dosya sayısı, toplam bayt) istatistiğini döndürür."""
        stats = {}
        with self._lock, self._connect() as conn:
            for row in conn.execute(
                "SELECT root_dir, COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS sz "
                "FROM library_items WHERE category = ? GROUP BY root_dir",
                (category,),
            ):
                stats[str(row["root_dir"])] = {"count": int(row["cnt"]), "size_bytes": int(row["sz"])}
        return stats

    def get_category_stats(self, category: str) -> dict:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS sz "
                "FROM library_items WHERE category = ?",
                (category,),
            ).fetchone()
            return {"count": int(row["cnt"] or 0), "size_bytes": int(row["sz"] or 0)}

    def list_items(self, category: str = "", query: str = "", limit: int = 80, offset: int = 0, sort_by: str = "default") -> list:
        q = (query or "").strip()
        if q:
            return self.search(q, category=category, limit=limit)
        with self._lock, self._connect() as conn:
            if sort_by == "size_desc":
                order = "size_bytes DESC, title COLLATE NOCASE ASC"
            elif sort_by == "mtime_desc":
                order = "mtime DESC, title COLLATE NOCASE ASC"
            elif sort_by == "name":
                order = "title COLLATE NOCASE ASC"
            elif category == "series":
                order = "series_name ASC, season ASC, episode ASC, title ASC"
            else:
                order = "title COLLATE NOCASE ASC"

            if category and category in CATEGORY_BY_KEY:
                rows = conn.execute(
                    f"SELECT * FROM library_items WHERE category = ? ORDER BY {order} LIMIT ? OFFSET ?",
                    (category, int(limit), int(offset)),
                ).fetchall()
            else:
                if sort_by == "default":
                    order = "indexed_at DESC, title COLLATE NOCASE ASC"
                rows = conn.execute(
                    f"SELECT * FROM library_items ORDER BY {order} LIMIT ? OFFSET ?",
                    (int(limit), int(offset)),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _fold_search_text(text: str) -> str:
        s = (text or "").replace("İ", "i").replace("I", "i").lower()
        tr_map = str.maketrans("çğıöşü", "cgiosu")
        s = s.translate(tr_map)
        s = re.sub(r"[^\w\s]+", " ", s)
        return re.sub(r"\s+", " ", s).strip()

    def search(self, query: str, category: str = "", limit: int = 25) -> list:
        q = (query or "").strip()
        if not q:
            return self.list_items(category=category, limit=limit)

        _noise = {
            "film", "filmi", "filmini", "dizi", "dizisi", "bolum", "bolumu", "sarki", "sarkisi",
            "kitap", "kitabi", "ac", "oynat", "izle", "cal", "movie", "series", "episode", "song", "play", "open",
        }
        raw_tokens = [re.sub(r'["\'*():^]', "", tok) for tok in re.split(r"[\s._\-/\\]+", q) if tok.strip()]
        raw_tokens = [t for t in raw_tokens if t]
        folded_all = [self._fold_search_text(t) for t in raw_tokens if self._fold_search_text(t)]
        meaningful = [t for t, ft in zip(raw_tokens, folded_all) if ft not in _noise]
        tokens = meaningful if meaningful else raw_tokens
        folded_tokens = [self._fold_search_text(t) for t in tokens if self._fold_search_text(t)]

        fts_and = " AND ".join(f'"{t}"*' for t in tokens) if tokens else ""
        fts_or = " OR ".join(f'"{t}"*' for t in tokens) if len(tokens) > 1 else ""
        has_cat = bool(category and category in CATEGORY_BY_KEY)

        def _score_item(item: dict) -> tuple:
            t_fold = self._fold_search_text(item.get("title", ""))
            n_fold = self._fold_search_text(item.get("name", ""))
            p_fold = self._fold_search_text(item.get("path", ""))
            blob = " ".join(
                self._fold_search_text(str(item.get(k, "")))
                for k in ("title", "name", "path", "author", "album", "series_name", "excerpt")
            )
            hits = sum(1 for ft in folded_tokens if ft in blob)
            title_hits = sum(1 for ft in folded_tokens if ft in t_fold or ft in n_fold)
            path_hits = sum(1 for ft in folded_tokens if ft in p_fold)
            return (hits, title_hits, path_hits)

        results = []
        with self._lock, self._connect() as conn:
            # 1) FTS5 sıkı AND araması
            if fts_and:
                try:
                    if has_cat:
                        rows = conn.execute("""
                            SELECT li.* FROM library_fts f
                            JOIN library_items li ON li.id = f.rowid
                            WHERE library_fts MATCH ? AND li.category = ?
                            ORDER BY bm25(library_fts) LIMIT ?
                        """, (fts_and, category, int(limit))).fetchall()
                    else:
                        rows = conn.execute("""
                            SELECT li.* FROM library_fts f
                            JOIN library_items li ON li.id = f.rowid
                            WHERE library_fts MATCH ?
                            ORDER BY bm25(library_fts) LIMIT ?
                        """, (fts_and, int(limit))).fetchall()
                    results = [self._row_to_dict(r) for r in rows]
                except sqlite3.OperationalError:
                    results = []

            # 2) Token bazlı LIKE araması (path / alt klasör adları dahil — yeniden indeksleme olmadan da bulur!)
            if not results and tokens:
                conds = []
                params = []
                if has_cat:
                    conds.append("category = ?")
                    params.append(category)
                tok_clauses = []
                for tok in tokens[:5]:
                    lp = f"%{tok}%"
                    tok_clauses.append(
                        "(title LIKE ? OR name LIKE ? OR path LIKE ? OR author LIKE ? OR album LIKE ? OR series_name LIKE ? OR excerpt LIKE ?)"
                    )
                    params.extend([lp] * 7)
                sql_and = "SELECT * FROM library_items WHERE " + " AND ".join(conds + tok_clauses) + " ORDER BY title COLLATE NOCASE ASC LIMIT ?"
                rows = conn.execute(sql_and, params + [int(limit)]).fetchall()
                results = [self._row_to_dict(r) for r in rows]

            # 3) FTS5 gevşek OR araması (çok kelimeli sorgularda en yüksek eşleşmeli sonuçları öne al)
            if not results and fts_or:
                try:
                    if has_cat:
                        rows = conn.execute("""
                            SELECT li.* FROM library_fts f
                            JOIN library_items li ON li.id = f.rowid
                            WHERE library_fts MATCH ? AND li.category = ?
                            ORDER BY bm25(library_fts) LIMIT ?
                        """, (fts_or, category, max(int(limit) * 2, 40))).fetchall()
                    else:
                        rows = conn.execute("""
                            SELECT li.* FROM library_fts f
                            JOIN library_items li ON li.id = f.rowid
                            WHERE library_fts MATCH ?
                            ORDER BY bm25(library_fts) LIMIT ?
                        """, (fts_or, max(int(limit) * 2, 40))).fetchall()
                    cands = [self._row_to_dict(r) for r in rows]
                    cands.sort(key=_score_item, reverse=True)
                    results = [c for c in cands if _score_item(c)[0] > 0][:int(limit)]
                except sqlite3.OperationalError:
                    results = []

            # 4) Türkçe / aksan duyarsız alt klasör + dosya adı taraması (ör. "yuzuklerin" <-> "Yüzüklerin")
            if not results and folded_tokens:
                if has_cat:
                    all_rows = conn.execute(
                        "SELECT * FROM library_items WHERE category = ? LIMIT 4000", (category,)
                    ).fetchall()
                else:
                    all_rows = conn.execute("SELECT * FROM library_items LIMIT 4000").fetchall()
                scored = []
                for r in all_rows:
                    d = self._row_to_dict(r)
                    sc = _score_item(d)
                    if sc[0] > 0:
                        scored.append((sc, d))
                scored.sort(key=lambda x: x[0], reverse=True)
                # Tüm tokenları eşleştiren varsa sadece onları önceliklendir
                full_matches = [d for sc, d in scored if sc[0] == len(folded_tokens)]
                results = (full_matches or [d for _, d in scored])[:int(limit)]

        return results

    def get_item_by_path(self, file_path: str) -> Optional[dict]:
        ap = os.path.abspath(file_path)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM library_items WHERE path = ?", (ap,)).fetchone()
        return self._row_to_dict(row) if row else None

    def read_item_content(self, file_path: str, max_chars: int = 24000) -> dict:
        """E-Kitap, Ofis, Proje veya Torrent öğesinin tam içeriğini sohbet/LLM için okur."""
        item = self.get_item_by_path(file_path)
        p = Path(file_path)
        if not p.exists():
            return {"ok": False, "error": f"Dosya bulunamadı: {file_path}"}
        cat = (item or {}).get("category", "")
        ext = p.suffix.lower()
        if cat == "projects" or p.is_dir():
            pinfo = inspect_project_dir(str(p))
            return {"ok": True, "category": "projects", "title": pinfo["name"], "meta": pinfo, "content": pinfo.get("readme_excerpt", "")[:max_chars]}
        if cat == "torrents" or ext == ".torrent":
            tinfo = parse_torrent_file(str(p))
            return {"ok": True, "category": "torrents", "title": tinfo["name"], "meta": tinfo, "content": json.dumps(tinfo, ensure_ascii=False)[:max_chars]}
        if cat == "ebooks" or ext in (".epub", ".fb2", ".txt", ".md"):
            eb = extract_ebook_text(str(p), max_chars=max_chars)
            return {"ok": True, "category": "ebooks", "title": eb["title"], "author": eb["author"], "chapters": eb["chapters"], "content": eb["text"]}
        if cat == "office" or ext in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".csv", ".tsv"):
            of = extract_office_text(str(p), max_chars=max_chars)
            return {"ok": True, "category": "office", "title": of["title"], "content": of["text"]}
        if ext == ".pdf":
            eb = extract_ebook_text(str(p), max_chars=max_chars)
            return {"ok": True, "category": cat or "ebooks", "title": eb["title"], "content": eb["text"]}
        return {"ok": True, "category": cat, "title": p.stem, "meta": item or {}, "content": (item or {}).get("excerpt", "")}

    # ---- İzleme / Kaldığım Yer Takibi ----
    def save_watch_progress(self, path: str, category: str, position_sec: float = 0.0, duration_sec: float = 0.0):
        item = self.get_item_by_path(path) or {}
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO watch_progress (path, category, series_name, season, episode, position_sec, duration_sec, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    position_sec=excluded.position_sec,
                    duration_sec=excluded.duration_sec,
                    updated_at=excluded.updated_at
            """, (
                os.path.abspath(path), category,
                item.get("series_name", ""), int(item.get("season", 0)), int(item.get("episode", 0)),
                float(position_sec), float(duration_sec), int(time.time()),
            ))
            conn.commit()

    def get_next_episode(self, series_query: str) -> Optional[dict]:
        """Bir dizide en son izlenen bölümden sonraki bölümü (veya ilk bölümü) döndürür."""
        eps = self.search(series_query, category="series", limit=100)
        if not eps:
            return None
        eps.sort(key=lambda x: (x.get("season", 0), x.get("episode", 0), x.get("name", "")))
        with self._lock, self._connect() as conn:
            watched = conn.execute(
                "SELECT path, season, episode FROM watch_progress WHERE category = 'series' ORDER BY updated_at DESC LIMIT 20"
            ).fetchall()
        ep_paths = {e["path"]: idx for idx, e in enumerate(eps)}
        for w in watched:
            if w["path"] in ep_paths:
                idx = ep_paths[w["path"]]
                return eps[idx + 1] if (idx + 1) < len(eps) else eps[idx]
        return eps[0]

    # ---- Çift Dosya (Duplicate) Tarayıcı ----
    def find_duplicates(self, category: str = "", limit_groups: int = 30) -> list:
        """Aynı boyuttaki dosyaları kısmi + tam SHA256 ile karşılaştırarak birebir kopya gruplarını döndürür."""
        with self._lock, self._connect() as conn:
            if category and category in CATEGORY_BY_KEY:
                rows = conn.execute("""
                    SELECT path, name, category, size_bytes FROM library_items
                    WHERE category = ? AND size_bytes > 4096
                    AND size_bytes IN (
                        SELECT size_bytes FROM library_items WHERE category = ? AND size_bytes > 4096
                        GROUP BY size_bytes HAVING COUNT(*) > 1
                    )
                    ORDER BY size_bytes DESC LIMIT 400
                """, (category, category)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT path, name, category, size_bytes FROM library_items
                    WHERE size_bytes > 4096
                    AND size_bytes IN (
                        SELECT size_bytes FROM library_items WHERE size_bytes > 4096
                        GROUP BY size_bytes HAVING COUNT(*) > 1
                    )
                    ORDER BY size_bytes DESC LIMIT 400
                """).fetchall()

        by_size = {}
        for r in rows:
            by_size.setdefault(int(r["size_bytes"]), []).append(dict(r))

        dup_groups = []
        for sz, items in sorted(by_size.items(), key=lambda kv: -kv[0]):
            by_head = {}
            for it in items:
                p = Path(it["path"])
                if not p.is_file():
                    continue
                try:
                    with open(p, "rb") as f:
                        head = hashlib.sha256(f.read(65536)).hexdigest()
                    by_head.setdefault(head, []).append(it)
                except OSError:
                    continue
            for _, h_items in by_head.items():
                if len(h_items) < 2:
                    continue
                by_full = {}
                for it in h_items:
                    try:
                        h = hashlib.sha256()
                        with open(it["path"], "rb") as f:
                            while True:
                                b = f.read(1024 * 1024)
                                if not b:
                                    break
                                h.update(b)
                        by_full.setdefault(h.hexdigest(), []).append(it)
                    except OSError:
                        continue
                for digest, d_items in by_full.items():
                    if len(d_items) >= 2:
                        dup_groups.append({
                            "sha256": digest[:16],
                            "size_bytes": sz,
                            "wasted_bytes": sz * (len(d_items) - 1),
                            "files": d_items,
                        })
                        if len(dup_groups) >= limit_groups:
                            return dup_groups
        return dup_groups

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        try:
            d["meta"] = json.loads(d.get("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
        return d


class LibraryIndexWorker(QThread):
    """Arka planda kütüphane klasörlerini duraklatılabilir/iptal edilebilir biçimde tarayan iş parçacığı."""
    progress = pyqtSignal(str, int, str)  # (category, scanned_count, current_path)
    paused_changed = pyqtSignal(bool)     # True = duraklatıldı, False = devam ediyor
    finished_index = pyqtSignal(dict)     # summary dict

    def __init__(self, manager: LibraryManager, category: str = "", parent=None):
        super().__init__(parent)
        self.manager = manager
        self.category = category
        self._cancel = False
        self._paused = False

    def pause(self):
        if not self._paused:
            self._paused = True
            self.paused_changed.emit(True)

    def resume(self):
        if self._paused:
            self._paused = False
            self.paused_changed.emit(False)

    def is_paused(self) -> bool:
        return self._paused

    def cancel(self):
        self._cancel = True
        self._paused = False

    def run(self):
        def _cb(cat, cnt, path):
            self.progress.emit(cat, cnt, path)

        if self.category:
            res = {
                self.category: self.manager.index_category(
                    self.category,
                    progress_cb=_cb,
                    cancel_check=lambda: self._cancel,
                    pause_check=lambda: self._paused,
                )
            }
        else:
            res = self.manager.index_all(
                progress_cb=_cb,
                cancel_check=lambda: self._cancel,
                pause_check=lambda: self._paused,
            )
        self.finished_index.emit(res)
