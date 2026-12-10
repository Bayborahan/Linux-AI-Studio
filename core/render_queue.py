"""
Linux AI Studio — Stüdyo Toplu Üretim Kuyruğu (Batch Render Queue)
Görsel (Photo), Müzik (Music) ve Video (Video) üretim işlerini kalıcı olarak
sıraya alır ve arka planda tek tek (GPU'yu boğmadan) sırayla işler.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal


def _default_queue_path() -> Path:
    cfg_dir = Path.home() / ".config" / "linux_ai_studio"
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg_dir / ".rq_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return cfg_dir / "render_queue.json"
    except OSError:
        return Path(tempfile.gettempdir()) / "linux_ai_studio_render_queue.json"


class StudioRenderQueue:
    """Kalıcı JSON tabanlı çoklu stüdyo üretim kuyruğu deposu."""

    VALID_KINDS = ("photo", "music", "video")
    VALID_STATUSES = ("pending", "running", "done", "failed", "cancelled")

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = Path(store_path) if store_path else _default_queue_path()
        self._lock = threading.RLock()
        self._jobs: List[Dict] = []
        self.load()

    def load(self) -> List[Dict]:
        with self._lock:
            try:
                if self.store_path.is_file():
                    raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        self._jobs = [j for j in raw if isinstance(j, dict) and j.get("id")]
                        # Önceki oturumda yarıda kalan 'running' işleri 'pending' yap
                        for j in self._jobs:
                            if j.get("status") == "running":
                                j["status"] = "pending"
                        return list(self._jobs)
            except Exception:
                pass
            self._jobs = []
            return []

    def save(self) -> bool:
        with self._lock:
            try:
                self.store_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.store_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._jobs, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(str(tmp), str(self.store_path))
                return True
            except OSError:
                return False

    def enqueue(self, kind: str, title: str, params: Dict) -> Dict:
        k = (kind or "photo").strip().lower()
        if k not in self.VALID_KINDS:
            k = "photo"
        job = {
            "id": f"rq_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}",
            "kind": k,
            "title": (title or params.get("prompt") or f"{k.upper()} job")[:96],
            "params": dict(params or {}),
            "status": "pending",
            "progress": 0,
            "output_path": "",
            "error": "",
            "created_at": int(time.time()),
            "finished_at": 0,
        }
        with self._lock:
            self._jobs.append(job)
            self.save()
        return dict(job)

    def enqueue_batch_prompts(self, kind: str, prompts: List[str], base_params: Dict) -> List[Dict]:
        added = []
        for idx, pr in enumerate(prompts):
            text = (pr or "").strip()
            if not text:
                continue
            p = dict(base_params or {})
            p["prompt"] = text
            added.append(self.enqueue(kind, f"[{idx + 1}] {text[:64]}", p))
        return added

    def list_jobs(self) -> List[Dict]:
        with self._lock:
            return [dict(j) for j in self._jobs]

    def get_job(self, job_id: str) -> Optional[Dict]:
        with self._lock:
            for j in self._jobs:
                if j["id"] == job_id:
                    return dict(j)
        return None

    def next_pending(self) -> Optional[Dict]:
        with self._lock:
            for j in self._jobs:
                if j.get("status") == "pending":
                    return dict(j)
        return None

    def update_job(self, job_id: str, **fields) -> Optional[Dict]:
        with self._lock:
            for j in self._jobs:
                if j["id"] == job_id:
                    j.update(fields)
                    self.save()
                    return dict(j)
        return None

    def remove_job(self, job_id: str) -> bool:
        with self._lock:
            before = len(self._jobs)
            self._jobs = [j for j in self._jobs if j["id"] != job_id]
            if len(self._jobs) != before:
                self.save()
                return True
        return False

    def move_job(self, job_id: str, delta: int) -> bool:
        with self._lock:
            idx = next((i for i, j in enumerate(self._jobs) if j["id"] == job_id), -1)
            if idx < 0:
                return False
            new_idx = max(0, min(len(self._jobs) - 1, idx + int(delta)))
            if new_idx == idx:
                return False
            item = self._jobs.pop(idx)
            self._jobs.insert(new_idx, item)
            self.save()
            return True

    def clear_finished(self) -> int:
        with self._lock:
            before = len(self._jobs)
            self._jobs = [j for j in self._jobs if j.get("status") in ("pending", "running")]
            removed = before - len(self._jobs)
            if removed:
                self.save()
            return removed

    def reset_failed(self) -> int:
        with self._lock:
            count = 0
            for j in self._jobs:
                if j.get("status") in ("failed", "cancelled"):
                    j["status"] = "pending"
                    j["progress"] = 0
                    j["error"] = ""
                    count += 1
            if count:
                self.save()
            return count


def _send_desktop_notification(title: str, body: str):
    """Masaüstü bildirimi gönderir (notify-send varsa; sessizce yok sayar)."""
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Linux AI Studio", title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


class RenderQueueWorker(QThread):
    """Kuyruktaki bekleyen tüm Photo / Music / Video işlerini sırayla işler."""

    job_started = pyqtSignal(str, str)            # job_id, title
    job_progress = pyqtSignal(str, int, str)      # job_id, pct, status_msg
    job_finished = pyqtSignal(str, bool, str, str)  # job_id, ok, output_path, message
    queue_finished = pyqtSignal(int, int)         # done_count, failed_count
    log_line = pyqtSignal(str)

    def __init__(
        self,
        queue: StudioRenderQueue,
        executor: Optional[Callable[[Dict, Callable[[int, str], None]], tuple]] = None,
        notify_on_complete: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.queue = queue
        self._custom_executor = executor
        self.notify_on_complete = notify_on_complete
        self._stop_flag = False
        self._pause_flag = False
        self._active_engine = None

    def request_pause(self, paused: bool = True):
        self._pause_flag = bool(paused)

    def is_paused(self) -> bool:
        return self._pause_flag

    def request_stop(self):
        self._stop_flag = True
        self._pause_flag = False
        eng = self._active_engine
        if eng and hasattr(eng, "stop_generation"):
            try:
                eng.stop_generation()
            except Exception:
                pass

    def _run_real_engine(self, job: Dict, on_prog: Callable[[int, str], None]) -> tuple:
        kind = job.get("kind", "photo")
        params = dict(job.get("params") or {})
        result = {"ok": False, "path": "", "msg": ""}

        if kind == "photo":
            from core.photo.engine import PhotoEngineManager
            eng = PhotoEngineManager()
            self._active_engine = eng
            eng.generation_progress.connect(lambda p, m: on_prog(int(p), str(m)))
            eng.log_received.connect(lambda s: self.log_line.emit(str(s)))
            eng.image_generated.connect(lambda rec: result.__setitem__("path", str(rec.get("path", ""))))
            eng.generation_finished.connect(
                lambda ok, msg: (result.__setitem__("ok", bool(ok)), result.__setitem__("msg", str(msg)))
            )
            eng.generate_image(params)
        elif kind == "music":
            from core.music.engine import MusicEngineManager
            eng = MusicEngineManager()
            self._active_engine = eng
            eng.generation_progress.connect(lambda p, m: on_prog(int(p), str(m)))
            eng.log_received.connect(lambda s: self.log_line.emit(str(s)))
            eng.track_generated.connect(lambda rec: result.__setitem__("path", str(rec.get("path", ""))))
            eng.generation_finished.connect(
                lambda ok, msg: (result.__setitem__("ok", bool(ok)), result.__setitem__("msg", str(msg)))
            )
            eng.generate_batch(params)
        elif kind == "video":
            from core.video.engine import VideoEngineManager
            eng = VideoEngineManager()
            self._active_engine = eng
            eng.generation_progress.connect(lambda p, m: on_prog(int(p), str(m)))
            eng.log_received.connect(lambda s: self.log_line.emit(str(s)))
            eng.video_generated.connect(lambda rec: result.__setitem__("path", str(rec.get("path", ""))))
            eng.generation_finished.connect(
                lambda ok, msg: (result.__setitem__("ok", bool(ok)), result.__setitem__("msg", str(msg)))
            )
            eng.generate_video(params)
        else:
            return False, "", f"Unknown job kind: {kind}"

        self._active_engine = None
        return result["ok"], result["path"], result["msg"]

    def run(self):
        done_cnt = 0
        fail_cnt = 0
        while not self._stop_flag:
            while self._pause_flag and not self._stop_flag:
                self.msleep(120)
            if self._stop_flag:
                break

            job = self.queue.next_pending()
            if not job:
                break

            jid = job["id"]
            self.queue.update_job(jid, status="running", progress=1, error="")
            self.job_started.emit(jid, job.get("title", ""))
            self.log_line.emit(f"[Queue] ▶ {job.get('kind', '').upper()} — {job.get('title', '')}")

            def _prog(pct: int, msg: str):
                self.queue.update_job(jid, progress=int(pct))
                self.job_progress.emit(jid, int(pct), msg)

            try:
                if self._custom_executor is not None:
                    ok, out_path, msg = self._custom_executor(job, _prog)
                else:
                    ok, out_path, msg = self._run_real_engine(job, _prog)
            except Exception as exc:
                ok, out_path, msg = False, "", str(exc)

            if self._stop_flag and not ok:
                self.queue.update_job(jid, status="cancelled", error=msg or "Stopped by user", finished_at=int(time.time()))
                self.job_finished.emit(jid, False, out_path, msg or "Cancelled")
                break

            if ok:
                done_cnt += 1
                self.queue.update_job(
                    jid, status="done", progress=100, output_path=out_path, error="", finished_at=int(time.time())
                )
            else:
                fail_cnt += 1
                self.queue.update_job(
                    jid, status="failed", output_path=out_path, error=msg, finished_at=int(time.time())
                )
            self.job_finished.emit(jid, ok, out_path, msg)

        if self.notify_on_complete and (done_cnt + fail_cnt) > 0:
            _send_desktop_notification(
                "Linux AI Studio — Üretim Kuyruğu Tamamlandı",
                f"Başarılı: {done_cnt} • Hatalı: {fail_cnt}",
            )
        self.queue_finished.emit(done_cnt, fail_cnt)
