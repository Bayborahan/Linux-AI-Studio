"""
Linux AI Studio — İkinci Beyin (Canlı Klasör İzleyici + Hibrit FTS5 & Karakter N-Gram Vektör RAG)
Obsidian notları, Markdown klasörleri ve kod projelerini arka planda değişiklik bazlı
indeksler; sıfır ek model gereksinimiyle NumPy kosinüs benzerliği + FTS5 hibrit araması sunar.
"""
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

from core.logger import get_logger
from core.rag_manager import RAGManager, SUPPORTED_EXTS

logger = get_logger("agent_studio.second_brain")

SECOND_BRAIN_CFG = Path(os.path.expanduser("~/.config/linux_ai_studio/second_brain.json"))
_IGNORE_DIRS = {".git", "__pycache__", "node_modules", "venv", ".venv", "build", "dist", "engines", ".obsidian"}


def _char_trigram_vec(text: str, dim: int = 256) -> np.ndarray:
    """Hafif, dil-bağımsız hashing karakter 3-gram vektörü (Türkçe ekler ve yazım farklarına dayanıklı)."""
    s = re.sub(r"\s+", " ", (text or "").lower()).strip()
    v = np.zeros(dim, dtype=np.float32)
    if len(s) < 3:
        return v
    for i in range(len(s) - 2):
        tri = s[i:i + 3]
        h = (ord(tri[0]) * 131 + ord(tri[1]) * 31 + ord(tri[2])) % dim
        v[h] += 1.0
    norm = float(np.linalg.norm(v))
    if norm > 1e-6:
        v /= norm
    return v


class SecondBrainManager:
    """Canlı izlenen klasörler + değişiklik bazlı otomatik indeksleme + hibrit RAG araması."""

    def __init__(self, rag_manager: RAGManager = None, cfg_path: Path = SECOND_BRAIN_CFG):
        self.rag = rag_manager or RAGManager()
        self.cfg_path = Path(cfg_path)
        self.watched_folders: List[str] = []
        self._fingerprints: Dict[str, Tuple[int, int]] = {}  # path -> (mtime, size)
        self._load()

    def _load(self):
        if self.cfg_path.is_file():
            try:
                data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.watched_folders = [str(x) for x in (data.get("watched_folders") or []) if x]
                    fps = data.get("fingerprints") or {}
                    if isinstance(fps, dict):
                        self._fingerprints = {k: (int(v[0]), int(v[1])) for k, v in fps.items() if isinstance(v, list) and len(v) == 2}
            except Exception as exc:
                logger.warning("İkinci Beyin yapılandırması okunamadı: %s", exc)

    def _save(self):
        try:
            self.cfg_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cfg_path.with_suffix(".json.tmp")
            payload = {
                "watched_folders": self.watched_folders,
                "fingerprints": {k: [v[0], v[1]] for k, v in self._fingerprints.items()},
                "updated_at": int(time.time()),
            }
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.cfg_path)
        except Exception as exc:
            logger.warning("İkinci Beyin yapılandırması kaydedilemedi: %s", exc)

    def add_folder(self, folder_path: str) -> dict:
        fp = os.path.abspath(os.path.expanduser(str(folder_path or "").strip()))
        if not fp or not os.path.isdir(fp):
            return {"ok": False, "error": f"Geçerli klasör değil: {fp}"}
        if fp not in self.watched_folders:
            self.watched_folders.append(fp)
            self._save()
        return self.sync_watched_folders()

    def remove_folder(self, folder_path: str) -> bool:
        fp = os.path.abspath(os.path.expanduser(str(folder_path or "").strip()))
        if fp in self.watched_folders:
            self.watched_folders.remove(fp)
            self._fingerprints = {k: v for k, v in self._fingerprints.items() if not k.startswith(fp + os.sep)}
            self._save()
            return True
        return False

    def sync_watched_folders(self, max_files_per_folder: int = 250) -> dict:
        """Yalnızca yeni veya değişmiş dosyaları artımlı (incremental) olarak yeniden indeksler."""
        added_files = 0
        added_chunks = 0
        scanned = 0
        for folder in list(self.watched_folders):
            if not os.path.isdir(folder):
                continue
            per_f = 0
            for root, dirs, files in os.walk(folder):
                dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS and not d.startswith(".")]
                for fname in files:
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in SUPPORTED_EXTS:
                        continue
                    full_p = os.path.abspath(os.path.join(root, fname))
                    try:
                        st = os.stat(full_p)
                    except OSError:
                        continue
                    if st.st_size <= 0 or st.st_size > 15 * 1024 * 1024:
                        continue
                    scanned += 1
                    per_f += 1
                    sig = (int(st.st_mtime), int(st.st_size))
                    if self._fingerprints.get(full_p) != sig:
                        ch = self.rag.add_file(full_p)
                        if ch > 0:
                            added_files += 1
                            added_chunks += ch
                        self._fingerprints[full_p] = sig
                    if per_f >= max_files_per_folder:
                        break
                if per_f >= max_files_per_folder:
                    break
        if added_files > 0:
            self._save()
        rows, total_chunks = self.rag.get_summary()
        return {
            "ok": True,
            "updated_files": added_files,
            "updated_chunks": added_chunks,
            "scanned": scanned,
            "total_files": len(rows),
            "total_chunks": total_chunks,
        }

    def hybrid_query(self, query_text: str, top_k: int = 5) -> List[tuple]:
        """FTS5 adaylarını + karakter 3-gram kosinüs benzerliğini harmanlayarak en alakalı parçaları döndürür."""
        q = (query_text or "").strip()
        if not q:
            return []
        # 1) FTS5 geniş aday havuzu
        candidates = list(self.rag.query_relevant_chunks(q, top_k=max(12, top_k * 3)))
        # 2) FTS5 boş dönerse (ör. ek almış Türkçe kelimeler) son parçalardan doğrudan tara
        if not candidates:
            try:
                with self.rag._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT filename, chunk_index, content FROM rag_chunks LIMIT 250")
                    candidates = cur.fetchall()
            except Exception:
                candidates = []

        if not candidates:
            return []

        qv = _char_trigram_vec(q)
        scored = []
        seen = set()
        for rank_idx, (fn, cidx, content) in enumerate(candidates):
            key = (fn, cidx)
            if key in seen:
                continue
            seen.add(key)
            sim = float(np.dot(qv, _char_trigram_vec(content[:1600])))
            fts_bonus = max(0.0, 0.25 - rank_idx * 0.015) if rank_idx < 15 else 0.0
            scored.append((sim + fts_bonus, fn, cidx, content))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [(fn, cidx, content) for sc, fn, cidx, content in scored[:top_k] if sc > 0.05]
