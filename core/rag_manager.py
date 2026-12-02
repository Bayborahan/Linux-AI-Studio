import os
import re
import sqlite3
import subprocess
from core.logger import get_logger

logger = get_logger("rag_manager")

RAG_DB_PATH = os.path.expanduser("~/.config/linux_ai_studio/rag_sandbox.db")
SUPPORTED_EXTS = {
    ".txt", ".md", ".py", ".c", ".cpp", ".h", ".hpp", ".rs", ".go",
    ".js", ".ts", ".json", ".yaml", ".yml", ".sh", ".ini", ".cfg", ".csv", ".log", ".pdf"
}


class RAGManager:
    def __init__(self, db_path=RAG_DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _get_conn(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS rag_sources (
                    source_path TEXT PRIMARY KEY,
                    filename TEXT,
                    chunk_count INTEGER
                )
            """)
            try:
                cur.execute("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks USING fts5(
                        source_path,
                        filename,
                        chunk_index,
                        content
                    )
                """)
                self.has_fts5 = True
            except Exception:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS rag_chunks (
                        source_path TEXT,
                        filename TEXT,
                        chunk_index INTEGER,
                        content TEXT
                    )
                """)
                self.has_fts5 = False
            conn.commit()

    def _extract_text_from_file(self, file_path):
        ext = os.path.splitext(file_path)[1].lower()
        if ext == ".pdf":
            try:
                return subprocess.check_output(["pdftotext", file_path, "-"], stderr=subprocess.DEVNULL, text=True, timeout=20)
            except Exception as e:
                logger.warning("PDF metin çıkarma başarısız (%s): %s", file_path, e)
                return ""
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        except Exception as e:
            logger.warning("Belge okuma hatası (%s): %s", file_path, e)
            return ""

    def _split_into_chunks(self, text, chunk_size=1100, overlap=180):
        clean = re.sub(r"\n{3,}", "\n\n", text.strip())
        if not clean:
            return []
        chunks = []
        start = 0
        n = len(clean)
        while start < n:
            end = min(n, start + chunk_size)
            piece = clean[start:end].strip()
            if len(piece) > 30:
                chunks.append(piece)
            if end >= n:
                break
            start = max(start + 1, end - overlap)
        return chunks

    def add_file(self, file_path):
        file_path = os.path.abspath(file_path)
        if not os.path.isfile(file_path):
            return 0
        if os.path.splitext(file_path)[1].lower() not in SUPPORTED_EXTS:
            return 0
        chunks = self._split_into_chunks(self._extract_text_from_file(file_path))
        if not chunks:
            return 0
        fn = os.path.basename(file_path)
        with self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM rag_sources WHERE source_path = ?", (file_path,))
            cur.execute("DELETE FROM rag_chunks WHERE source_path = ?", (file_path,))
            cur.execute("INSERT INTO rag_sources VALUES (?, ?, ?)", (file_path, fn, len(chunks)))
            for idx, ch in enumerate(chunks):
                cur.execute("INSERT INTO rag_chunks VALUES (?, ?, ?, ?)", (file_path, fn, idx + 1, ch))
            conn.commit()
        return len(chunks)

    def add_directory(self, folder_path, max_files=120):
        total_chunks, file_cnt = 0, 0
        ignore_dirs = {".git", "__pycache__", "node_modules", "venv", ".venv", "build", "dist", "engines"}
        for root, dirs, files in os.walk(folder_path):
            dirs[:] = [d for d in dirs if d not in ignore_dirs]
            for f in files:
                if os.path.splitext(f)[1].lower() in SUPPORTED_EXTS:
                    full_p = os.path.join(root, f)
                    if os.path.getsize(full_p) <= 15 * 1024 * 1024:
                        added = self.add_file(full_p)
                        if added > 0:
                            total_chunks += added
                            file_cnt += 1
                            if file_cnt >= max_files:
                                return file_cnt, total_chunks
        return file_cnt, total_chunks

    def clear_all(self):
        with self._get_conn() as conn:
            conn.execute("DELETE FROM rag_sources")
            conn.execute("DELETE FROM rag_chunks")
            conn.commit()

    def get_summary(self):
        with self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT filename, chunk_count, source_path FROM rag_sources ORDER BY filename")
            rows = cur.fetchall()
            return rows, sum(r[1] for r in rows)

    def query_relevant_chunks(self, query_text, top_k=4):
        words = [w.lower() for w in re.findall(r"\w{3,}", query_text) if len(w) >= 3]
        if not words:
            return []
        with self._get_conn() as conn:
            cur = conn.cursor()
            if getattr(self, "has_fts5", False):
                fts_query = " OR ".join(f'"{w}"' for w in words[:8])
                try:
                    cur.execute(
                        "SELECT filename, chunk_index, content FROM rag_chunks WHERE rag_chunks MATCH ? ORDER BY rank LIMIT ?",
                        (fts_query, top_k)
                    )
                    res = cur.fetchall()
                    if res:
                        return res
                except Exception as e:
                    logger.debug("FTS5 araması yedek LIKE sorgusuna düştü: %s", e)
            like_clauses = " OR ".join(["LOWER(content) LIKE ? ESCAPE '\\'" for _ in words[:6]])
            params = [
                f"%{w.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%').replace('_', chr(92) + '_')}%"
                for w in words[:6]
            ] + [top_k]
            cur.execute(f"SELECT filename, chunk_index, content FROM rag_chunks WHERE {like_clauses} LIMIT ?", params)
            return cur.fetchall()

    def build_augmented_prompt(self, user_query, top_k=4):
        hits = self.query_relevant_chunks(user_query, top_k=top_k)
        if not hits:
            return user_query, []
        ctx_blocks, used_files = [], []
        for fn, c_idx, content in hits:
            ctx_blocks.append(f"--- [Kaynak: {fn} | Bölüm #{c_idx}] ---\n{content}")
            if fn not in used_files:
                used_files.append(fn)
        augmented = (
            "Aşağıdaki yerel belge ve kaynak kod parçalarını (RAG Kum Havuzu) dikkate alarak kullanıcının sorusunu yanıtla:\n\n"
            f"{chr(10).join(ctx_blocks)}\n\n"
            f"Kullanıcı Sorusu: {user_query}"
        )
        return augmented, used_files
