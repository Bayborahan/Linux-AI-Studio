"""
Linux AI Studio — Kalıcı Uzun Süreli Kullanıcı Hafızası (SQLite)
Sohbetler arasında kullanıcının tercihlerini, donanımını, projelerini, müzik/film zevkini
ve yanıt stilini yerel olarak hatırlar; kullanıcı dilediği gibi düzenleyip silebilir.
"""
import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

USER_MEMORY_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/user_memory.db"))

MEMORY_CATEGORIES = (
    ("profile", "👤 Profil"),
    ("preferences", "⚙️ Tercihler"),
    ("tech_stack", "💻 Teknoloji & Sistem"),
    ("projects", "📁 Projeler"),
    ("media_taste", "🎬 Medya & Zevkler"),
    ("notes", "📝 Notlar"),
)
VALID_MEMORY_CATEGORIES = {k for k, _ in MEMORY_CATEGORIES}


class UserMemoryStore:
    """Sohbetler arası kalıcı, yerel, tam kontrollü SQLite kullanıcı bellek deposu."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else USER_MEMORY_DB_PATH
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        except OSError:
            fallback = Path(tempfile.gettempdir()) / "linux_ai_studio_user_memory.db"
            conn = sqlite3.connect(str(fallback), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'notes',
                    fact TEXT NOT NULL UNIQUE,
                    source TEXT DEFAULT 'chat',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mem_cat ON user_memories(category)")
            conn.commit()

    def add_memory(self, fact: str, category: str = "notes", source: str = "chat") -> dict:
        clean = " ".join((fact or "").strip().split())
        if not clean:
            return {"ok": False, "error": "Boş hafıza kaydı eklenemez."}
        cat = (category or "notes").strip().lower()
        if cat not in VALID_MEMORY_CATEGORIES:
            cat = "notes"
        now = int(time.time())
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id, category, fact FROM user_memories WHERE lower(fact) = lower(?)",
                (clean,),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE user_memories SET category = ?, updated_at = ? WHERE id = ?",
                    (cat, now, existing["id"]),
                )
                conn.commit()
                return {"ok": True, "id": int(existing["id"]), "fact": existing["fact"], "category": cat, "duplicate": True}
            cur = conn.execute(
                "INSERT INTO user_memories (category, fact, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (cat, clean[:400], source, now, now),
            )
            conn.commit()
            return {"ok": True, "id": int(cur.lastrowid), "fact": clean[:400], "category": cat, "duplicate": False}

    def list_memories(self, query: str = "", category: str = "", limit: int = 100) -> list:
        q = (query or "").strip().lower()
        cat = (category or "").strip().lower()
        lim = max(1, min(300, int(limit or 100)))
        sql = "SELECT id, category, fact, source, created_at, updated_at FROM user_memories WHERE 1=1"
        params = []
        if cat and cat in VALID_MEMORY_CATEGORIES:
            sql += " AND category = ?"
            params.append(cat)
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            sql += " AND lower(fact) LIKE ? ESCAPE '\\'"
            params.append(like)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def update_memory(self, mem_id: int, fact: str, category: str = "") -> bool:
        clean = " ".join((fact or "").strip().split())
        if not clean:
            return False
        now = int(time.time())
        with self._lock, self._connect() as conn:
            if category and category in VALID_MEMORY_CATEGORIES:
                cur = conn.execute(
                    "UPDATE user_memories SET fact = ?, category = ?, updated_at = ? WHERE id = ?",
                    (clean[:400], category, now, int(mem_id)),
                )
            else:
                cur = conn.execute(
                    "UPDATE user_memories SET fact = ?, updated_at = ? WHERE id = ?",
                    (clean[:400], now, int(mem_id)),
                )
            conn.commit()
            return cur.rowcount > 0

    def delete_memory(self, mem_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM user_memories WHERE id = ?", (int(mem_id),))
            conn.commit()
            return cur.rowcount > 0

    def clear_all(self):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM user_memories")
            conn.commit()

    def count(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM user_memories").fetchone()[0])

    def build_system_prompt_block(self, max_items: int = 24) -> str:
        """Sistem istemine eklenecek kompakt kullanıcı hafıza özeti üretir."""
        items = self.list_memories(limit=max_items)
        if not items:
            return ""
        lines = ["\n\n[Kullanıcı Hakkında Kalıcı Yerel Hafıza]"]
        for it in items:
            lines.append(f"- [{it['category']}] {it['fact']}")
        lines.append(
            "Not: Kullanıcı yeni, kalıcı bir kişisel tercih/bilgi paylaştığında `save_user_memory` aracını kullanabilirsin."
        )
        return "\n".join(lines)
