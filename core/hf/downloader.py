import os
import json
import time
import threading
import concurrent.futures
from pathlib import Path
import requests
from requests.adapters import HTTPAdapter
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from core.hf.catalog import HF_BASE, HF_DOWNLOADS_DB, get_hf_headers, resolve_download_target_dir


class _MultiSegmentDownloadWorker(QThread):
    """
    6x Kayan Pencere (Sliding-Window) + %100 Sıralı Disk Yazımlı İndirici:
    - 6 kalıcı HTTP Range bağlantısı 8 MB'lık ardışık dilimleri paralel indirir (tam hat hızı).
    - Tek yazıcı dilimleri diske kesinlikle baştan sona sıralı yazar:
      f.truncate(file_size) yok, NTFS/fuseblk zero-fill donması yok, HDD kafa sıçraması yok, 2x disk alanı yok.
    - Kesinti / duraklatmada .part dosya boyutu kesin devam noktasıdır.
    """
    progress = pyqtSignal(str, dict)
    finished_task = pyqtSignal(str, bool, str)

    NUM_SEGMENTS = 6
    CHUNK_BYTES = 8 * 1024 * 1024      # Her Range dilimi 8 MB
    READ_BLOCK = 1024 * 1024           # 1 MB ham C-level soket okuması (düşük GIL yükü)
    MIN_MULTI_BYTES = 16 * 1024 * 1024 # 16 MB altı tek bağlantı

    def __init__(self, task: dict, parent=None):
        super().__init__(parent)
        self.task = dict(task)
        self._pause_flag = False
        self._cancel_flag = False
        self._cond = None

    def request_pause(self):
        self._pause_flag = True
        if self._cond is not None:
            with self._cond:
                self._cond.notify_all()

    def request_cancel(self):
        self._cancel_flag = True
        if self._cond is not None:
            with self._cond:
                self._cond.notify_all()

    def _emit_prog(self, downloaded: int, total: int, speed_bps: float, conn_label: str, status: str = "downloading", part_note: str = ""):
        pct = int(min(100, round((downloaded / total) * 100.0))) if total > 0 else 0
        eta_str = "—"
        if speed_bps > 1024 and total > downloaded:
            rem = int((total - downloaded) / speed_bps)
            if rem >= 3600:
                eta_str = f"{rem // 3600}sa {(rem % 3600) // 60}dk"
            elif rem >= 60:
                eta_str = f"{rem // 60}dk {rem % 60:02d}sn"
            else:
                eta_str = f"{rem}sn"
        self.progress.emit(self.task["task_id"], {
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "pct": pct,
            "speed_mbps": round(speed_bps / (1024 * 1024), 2),
            "eta": eta_str,
            "connections": conn_label,
            "status": status,
            "part_note": part_note
        })

    def run(self):
        repo_id = self.task["repo_id"]
        parts = self.task.get("parts") or []
        target_dir = Path(self.task["target_dir"])
        target_dir.mkdir(parents=True, exist_ok=True)
        headers = get_hf_headers()

        total_all = sum(int(p.get("size") or 0) for p in parts)
        done_prev_parts = 0

        try:
            for p_idx, part in enumerate(parts):
                if self._cancel_flag:
                    self._cleanup_partials(target_dir, parts)
                    self.finished_task.emit(self.task["task_id"], False, "cancelled")
                    return
                if self._pause_flag:
                    self.finished_task.emit(self.task["task_id"], False, "paused")
                    return

                rpath = part["rpath"]
                fname = os.path.basename(rpath)
                final_path = target_dir / fname
                part_path = target_dir / f"{fname}.part"
                meta_path = target_dir / f"{fname}.part.meta.json"
                part_note = f"Parça {p_idx + 1}/{len(parts)}" if len(parts) > 1 else ""

                expected_sz = int(part.get("size") or 0)
                if final_path.is_file() and (expected_sz == 0 or final_path.stat().st_size == expected_sz):
                    done_prev_parts += final_path.stat().st_size
                    self._emit_prog(done_prev_parts, max(total_all, done_prev_parts), 0.0, f"{self.NUM_SEGMENTS}x", "downloading", part_note)
                    continue

                dl_url = f"{HF_BASE}/{repo_id}/resolve/main/{rpath}"
                ok, real_sz, reason = self._download_single_file(
                    dl_url, final_path, part_path, meta_path, headers,
                    done_prev_parts, total_all, part_note
                )
                if not ok:
                    if reason == "cancelled":
                        self._cleanup_partials(target_dir, parts)
                    self.finished_task.emit(self.task["task_id"], False, reason)
                    return
                done_prev_parts += real_sz

            self._emit_prog(max(total_all, done_prev_parts), max(total_all, done_prev_parts), 0.0, "✓", "completed", "")
            self.finished_task.emit(self.task["task_id"], True, "completed")
        except Exception as e:
            self.finished_task.emit(self.task["task_id"], False, f"Hata: {e}")

    @staticmethod
    def _cleanup_partials(target_dir: Path, parts: list):
        for p in parts:
            fn = os.path.basename(p["rpath"])
            for suf in (".part", ".part.meta.json"):
                fp = target_dir / f"{fn}{suf}"
                if fp.exists():
                    try:
                        fp.unlink()
                    except Exception:
                        pass

    @staticmethod
    def _migrate_legacy_sparse_part(part_path: Path, meta_path: Path) -> int:
        """Eski 4x truncate/sparse .part dosyası varsa yalnızca kesintisiz ilk parçayı korur."""
        if not meta_path.is_file():
            return part_path.stat().st_size if part_path.is_file() else 0
        keep_bytes = 0
        try:
            mdata = json.loads(meta_path.read_text(encoding="utf-8"))
            segs = mdata.get("segments")
            if isinstance(segs, list) and segs and int(segs[0].get("start", 0)) == 0:
                keep_bytes = max(0, int(segs[0].get("cur", 0)))
        except Exception:
            keep_bytes = 0
        try:
            meta_path.unlink()
        except Exception:
            pass
        if part_path.is_file():
            try:
                if keep_bytes > 0 and keep_bytes <= part_path.stat().st_size:
                    with open(part_path, "r+b") as f:
                        f.truncate(keep_bytes)
                    return keep_bytes
                part_path.unlink()
            except Exception:
                pass
        return 0

    def _make_session(self, pool_size: int) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        return sess

    def _download_single_file(
        self, url: str, final_path: Path, part_path: Path, meta_path: Path,
        headers: dict, base_done: int, total_all: int, part_note: str
    ) -> tuple:
        sess = self._make_session(self.NUM_SEGMENTS + 2)
        probe_headers = dict(headers)
        probe_headers["Range"] = "bytes=0-0"
        real_url = url
        file_size = 0
        supports_range = False
        try:
            with sess.get(url, headers=probe_headers, stream=True, allow_redirects=True, timeout=25) as r:
                if r.status_code in (401, 403):
                    return False, 0, "Erişim reddedildi (HTTP 401/403). Kapılı (Gated) model için üstten HF Token ekleyin."
                r.raise_for_status()
                real_url = r.url
                if r.status_code == 206:
                    supports_range = True
                    cr = r.headers.get("Content-Range", "")
                    if "/" in cr:
                        try:
                            file_size = int(cr.split("/", 1)[1])
                        except Exception:
                            pass
                if file_size <= 0:
                    file_size = int(r.headers.get("Content-Length", "0") or 0)
        except Exception:
            sess.close()
            raise

        grand_total = max(total_all, base_done + file_size)
        existing = self._migrate_legacy_sparse_part(part_path, meta_path)

        try:
            if supports_range and file_size >= self.MIN_MULTI_BYTES:
                return self._download_sliding_window(
                    sess, real_url, final_path, part_path, headers,
                    file_size, existing, base_done, grand_total, part_note
                )
            return self._download_1x(
                sess, real_url, final_path, part_path, headers,
                file_size, existing, base_done, grand_total, part_note
            )
        finally:
            sess.close()

    def _download_1x(self, sess, url, final_path, part_path, headers, file_size, existing, base_done, grand_total, part_note):
        if file_size > 0 and existing == file_size and part_path.is_file():
            os.replace(part_path, final_path)
            return True, file_size, "ok"
        if file_size > 0 and existing > file_size:
            existing = 0

        req_h = dict(headers)
        mode = "wb"
        if existing > 0 and file_size > 0:
            req_h["Range"] = f"bytes={existing}-"
            mode = "ab"

        done = existing
        t_last = time.monotonic()
        b_last = done
        ema_spd = 0.0

        with sess.get(url, headers=req_h, stream=True, timeout=(15, 60)) as r:
            r.raise_for_status()
            if r.status_code == 200 and mode == "ab":
                mode = "wb"
                done = 0
                b_last = 0
            r.raw.decode_content = False
            with open(part_path, mode, buffering=4 * 1024 * 1024) as f:
                while True:
                    if self._cancel_flag:
                        return False, 0, "cancelled"
                    if self._pause_flag:
                        return False, 0, "paused"
                    chunk = r.raw.read(self.READ_BLOCK)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if (now - t_last) >= 0.50:
                        inst = (done - b_last) / max(0.05, now - t_last)
                        ema_spd = inst if ema_spd <= 0 else (0.65 * ema_spd + 0.35 * inst)
                        self._emit_prog(base_done + done, max(grand_total, base_done + done), ema_spd, "1x", "downloading", part_note)
                        t_last = now
                        b_last = done

        os.replace(part_path, final_path)
        return True, done, "ok"

    def _download_sliding_window(self, sess, url, final_path, part_path, headers, file_size, existing, base_done, grand_total, part_note):
        if existing == file_size and part_path.is_file():
            os.replace(part_path, final_path)
            return True, file_size, "ok"
        if existing > file_size or existing < 0:
            existing = 0

        chunks = []
        pos = existing
        while pos < file_size:
            end = min(pos + self.CHUNK_BYTES - 1, file_size - 1)
            chunks.append((pos, end))
            pos = end + 1

        total_chunks = len(chunks)
        n_workers = min(self.NUM_SEGMENTS, max(1, total_chunks))
        max_buffered = n_workers + 2  # Maks. ~64 MB RAM tamponu

        cond = threading.Condition()
        self._cond = cond
        speed_lock = threading.Lock()

        state = {
            "next_assign": 0,
            "next_write": 0,
            "ready": {},
            "errors": [],
            "live_bytes": existing,
            "written_bytes": existing,
        }

        def _fetch_worker():
            while True:
                with cond:
                    while (
                        (state["next_assign"] - state["next_write"]) >= max_buffered
                        and not self._cancel_flag and not self._pause_flag and not state["errors"]
                    ):
                        cond.wait(timeout=0.25)
                    if self._cancel_flag or self._pause_flag or state["errors"] or state["next_assign"] >= total_chunks:
                        return
                    c_idx = state["next_assign"]
                    state["next_assign"] += 1

                s_off, e_off = chunks[c_idx]
                expected_len = (e_off - s_off) + 1
                data = None
                last_ex = None

                for attempt in range(4):
                    if self._cancel_flag or self._pause_flag or state["errors"]:
                        return
                    added_this_try = 0
                    try:
                        req_h = dict(headers)
                        req_h["Range"] = f"bytes={s_off}-{e_off}"
                        with sess.get(url, headers=req_h, stream=True, timeout=(15, 45)) as r:
                            if r.status_code not in (200, 206):
                                raise RuntimeError(f"HTTP {r.status_code}")
                            buf = bytearray()
                            r.raw.decode_content = False
                            while len(buf) < expected_len:
                                if self._cancel_flag or self._pause_flag or state["errors"]:
                                    return
                                part_b = r.raw.read(min(self.READ_BLOCK, expected_len - len(buf)))
                                if not part_b:
                                    break
                                buf.extend(part_b)
                                added_this_try += len(part_b)
                                with speed_lock:
                                    state["live_bytes"] += len(part_b)
                            if len(buf) == expected_len:
                                data = bytes(buf)
                                break
                            raise RuntimeError(f"Eksik dilim ({len(buf)}/{expected_len})")
                    except Exception as ex:
                        last_ex = ex
                        if added_this_try > 0:
                            with speed_lock:
                                state["live_bytes"] = max(state["written_bytes"], state["live_bytes"] - added_this_try)
                        time.sleep(min(2.0, 0.5 * (attempt + 1)))

                if data is None:
                    with cond:
                        if not self._cancel_flag and not self._pause_flag:
                            state["errors"].append(f"Dilim #{c_idx + 1}: {last_ex}")
                        cond.notify_all()
                    return

                with cond:
                    state["ready"][c_idx] = data
                    cond.notify_all()

        mode = "r+b" if (existing > 0 and part_path.is_file()) else "wb"
        t_last = time.monotonic()
        b_last = existing
        ema_spd = 0.0
        conn_lbl = f"{n_workers}x"

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(_fetch_worker) for _ in range(n_workers)]
            try:
                with open(part_path, mode, buffering=4 * 1024 * 1024) as f:
                    if existing > 0 and mode == "r+b":
                        f.seek(existing)
                        f.truncate(existing)

                    while True:
                        to_write = []
                        with cond:
                            while (
                                state["next_write"] not in state["ready"]
                                and state["next_write"] < total_chunks
                                and not self._cancel_flag and not self._pause_flag and not state["errors"]
                            ):
                                cond.wait(timeout=0.45)
                                now = time.monotonic()
                                if (now - t_last) >= 0.50:
                                    with speed_lock:
                                        cur_b = min(file_size, state["live_bytes"])
                                    inst = max(0.0, (cur_b - b_last) / max(0.05, now - t_last))
                                    ema_spd = inst if ema_spd <= 0 else (0.65 * ema_spd + 0.35 * inst)
                                    self._emit_prog(base_done + cur_b, grand_total, ema_spd, conn_lbl, "downloading", part_note)
                                    t_last = now
                                    b_last = cur_b

                            while state["next_write"] in state["ready"]:
                                to_write.append(state["ready"].pop(state["next_write"]))
                                state["next_write"] += 1
                            if to_write:
                                cond.notify_all()

                            done_writing = (state["next_write"] >= total_chunks)
                            aborted = self._cancel_flag or self._pause_flag or bool(state["errors"])

                        # Diske sıralı yazım kilidin DIŞINDA yapılır -> ağ iş parçacıkları hiç beklemez!
                        for blk in to_write:
                            f.write(blk)
                            state["written_bytes"] += len(blk)

                        now = time.monotonic()
                        if (now - t_last) >= 0.50:
                            with speed_lock:
                                cur_b = min(file_size, max(state["written_bytes"], state["live_bytes"]))
                            inst = max(0.0, (cur_b - b_last) / max(0.05, now - t_last))
                            ema_spd = inst if ema_spd <= 0 else (0.65 * ema_spd + 0.35 * inst)
                            self._emit_prog(base_done + cur_b, grand_total, ema_spd, conn_lbl, "downloading", part_note)
                            t_last = now
                            b_last = cur_b

                        if done_writing or aborted:
                            break
                    f.flush()
            finally:
                with cond:
                    cond.notify_all()
                concurrent.futures.wait(futs)
                self._cond = None

        if self._cancel_flag:
            return False, 0, "cancelled"
        if self._pause_flag:
            self._emit_prog(base_done + state["written_bytes"], grand_total, 0.0, conn_lbl, "paused", part_note)
            return False, 0, "paused"
        if state["errors"]:
            return False, 0, state["errors"][0]
        if state["written_bytes"] == file_size:
            os.replace(part_path, final_path)
            return True, file_size, "ok"

        return False, 0, "İndirme tamamlanamadı, Devam Et ile sürdürebilirsiniz."


class HFDownloadManager(QObject):
    """Çoklu indirme kuyruğu yöneticisi (Aynı anda 1 dosya x 6 paralel bağlantı, %100 sıralı disk yazımı)."""
    task_added = pyqtSignal(dict)
    task_updated = pyqtSignal(str, dict)
    task_removed = pyqtSignal(str)
    download_completed = pyqtSignal(dict)
    active_count_changed = pyqtSignal(int)

    MAX_CONCURRENT_FILES = 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tasks = {}
        self._workers = {}
        self._load_db()

    def _load_db(self):
        if HF_DOWNLOADS_DB.is_file():
            try:
                saved = json.loads(HF_DOWNLOADS_DB.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    for tid, t in saved.items():
                        if isinstance(t, dict):
                            if t.get("status") in ("downloading", "queued"):
                                t["status"] = "paused"
                                t["speed_mbps"] = 0.0
                                t["eta"] = "Duraklatıldı"
                            self.tasks[tid] = t
            except Exception:
                pass

    def _save_db(self):
        try:
            HF_DOWNLOADS_DB.parent.mkdir(parents=True, exist_ok=True)
            tmp = HF_DOWNLOADS_DB.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.tasks, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, HF_DOWNLOADS_DB)
        except Exception:
            pass

    def active_count(self) -> int:
        return sum(1 for t in self.tasks.values() if t.get("status") in ("downloading", "queued"))

    def total_speed_mbps(self) -> float:
        return round(sum(float(t.get("speed_mbps") or 0.0) for t in self.tasks.values() if t.get("status") == "downloading"), 2)

    def enqueue_download(self, repo_id: str, category: str, file_info: dict, custom_target_dir: str = "") -> str:
        if custom_target_dir:
            target_dir = Path(custom_target_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
        else:
            quant_sub = file_info.get("subdir") or ""
            target_dir = resolve_download_target_dir(category, repo_id, file_info.get("format", ""), quant_subdir=quant_sub)
        tid = f"dl_{int(time.time() * 1000)}_{len(self.tasks)}"
        task = {
            "task_id": tid,
            "repo_id": repo_id,
            "category": category,
            "display_name": file_info["display_name"],
            "format": file_info.get("format", ""),
            "quant": file_info.get("quant", ""),
            "parts": file_info.get("parts") or [],
            "parts_count": int(file_info.get("parts_count", 1)),
            "target_dir": str(target_dir),
            "total_bytes": int(file_info.get("size_bytes") or 0),
            "downloaded_bytes": 0,
            "pct": 0,
            "speed_mbps": 0.0,
            "eta": "Kuyrukta...",
            "connections": "6x",
            "status": "queued",
            "part_note": "",
            "error": "",
            "created": int(time.time())
        }
        self.tasks[tid] = task
        self._save_db()
        self.task_added.emit(dict(task))
        self._pump_queue()
        return tid

    def _pump_queue(self):
        running = len(self._workers)
        if running < self.MAX_CONCURRENT_FILES:
            for tid, t in sorted(self.tasks.items(), key=lambda kv: kv[1].get("created", 0)):
                if running >= self.MAX_CONCURRENT_FILES:
                    break
                if t.get("status") == "queued" and tid not in self._workers:
                    self._start_worker(tid)
                    running += 1
        self.active_count_changed.emit(self.active_count())

    def _start_worker(self, tid: str):
        task = self.tasks.get(tid)
        if not task:
            return
        task["status"] = "downloading"
        task["error"] = ""
        self.task_updated.emit(tid, dict(task))

        w = _MultiSegmentDownloadWorker(task, parent=self)
        w.progress.connect(self._on_worker_progress)
        w.finished_task.connect(self._on_worker_finished)
        self._workers[tid] = w
        w.start()
        self.active_count_changed.emit(self.active_count())

    def pause_task(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        if tid in self._workers:
            self._workers[tid].request_pause()
        elif t.get("status") == "queued":
            t["status"] = "paused"
            t["eta"] = "Duraklatıldı"
            self._save_db()
            self.task_updated.emit(tid, dict(t))
            self.active_count_changed.emit(self.active_count())

    def resume_task(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        if t.get("status") in ("paused", "error"):
            t["status"] = "queued"
            t["error"] = ""
            t["eta"] = "Kuyrukta..."
            self._save_db()
            self.task_updated.emit(tid, dict(t))
            self._pump_queue()

    def cancel_task(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        if tid in self._workers:
            self._workers[tid].request_cancel()
        else:
            _MultiSegmentDownloadWorker._cleanup_partials(Path(t["target_dir"]), t.get("parts") or [])
            t["status"] = "cancelled"
            t["speed_mbps"] = 0.0
            self._save_db()
            self.task_updated.emit(tid, dict(t))
            self.active_count_changed.emit(self.active_count())

    def remove_task(self, tid: str):
        if tid in self._workers:
            self._workers[tid].request_cancel()
            return
        if tid in self.tasks:
            del self.tasks[tid]
            self._save_db()
            self.task_removed.emit(tid)
            self.active_count_changed.emit(self.active_count())

    def clear_finished(self):
        to_rm = [tid for tid, t in self.tasks.items() if t.get("status") in ("completed", "cancelled")]
        for tid in to_rm:
            self.remove_task(tid)

    def shutdown(self):
        for w in list(self._workers.values()):
            w.request_pause()
        for w in list(self._workers.values()):
            w.wait(1500)
        self._save_db()

    def _on_worker_progress(self, tid: str, info: dict):
        t = self.tasks.get(tid)
        if not t:
            return
        t.update(info)
        self.task_updated.emit(tid, dict(t))

    def _on_worker_finished(self, tid: str, ok: bool, reason: str):
        w = self._workers.pop(tid, None)
        if w:
            w.deleteLater()
        t = self.tasks.get(tid)
        if t:
            t["speed_mbps"] = 0.0
            if ok:
                t["status"] = "completed"
                t["pct"] = 100
                t["eta"] = "Tamamlandı ✓"
                self._save_db()
                self.task_updated.emit(tid, dict(t))
                self.download_completed.emit(dict(t))
            elif reason == "paused":
                t["status"] = "paused"
                t["eta"] = "Duraklatıldı"
                self._save_db()
                self.task_updated.emit(tid, dict(t))
            elif reason == "cancelled":
                t["status"] = "cancelled"
                t["eta"] = "İptal edildi"
                self._save_db()
                self.task_updated.emit(tid, dict(t))
            else:
                t["status"] = "error"
                t["error"] = reason
                t["eta"] = "Hata"
                self._save_db()
                self.task_updated.emit(tid, dict(t))
        self._pump_queue()
