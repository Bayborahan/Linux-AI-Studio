import os
import time
import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PyQt6.QtCore import Qt
from core.hf.downloader import _MultiSegmentDownloadWorker


class _MockRangeServer:
    """Yerel HTTP Range sunucusu (opsiyonel yapay yavaşlatma / askıda bırakma destekli)."""
    def __init__(self, payload: bytes, stall_after_bytes: int = 0, stall_sec: float = 0.0):
        self.payload = payload
        self.stall_after_bytes = stall_after_bytes
        self.stall_sec = stall_sec
        self.probe_count = 0
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        srv_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_GET(self):
                rng = self.headers.get("Range", "")
                total = len(srv_ref.payload)
                if rng.startswith("bytes="):
                    s_part, e_part = rng[6:].split("-", 1)
                    start = int(s_part)
                    end = int(e_part) if e_part else (total - 1)
                    end = min(end, total - 1)
                    if start == 0 and end == 0:
                        with srv_ref._lock:
                            srv_ref.probe_count += 1
                    chunk = srv_ref.payload[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        if srv_ref.stall_sec > 0 and len(chunk) > 1024 and start >= srv_ref.stall_after_bytes:
                            # İlk 4 KB'ı yaz, sonra soketi kasıtlı olarak uzun süre beklet (Duraklat testi!)
                            self.wfile.write(chunk[:4096])
                            self.wfile.flush()
                            srv_ref._stop_ev.wait(timeout=srv_ref.stall_sec)
                            if srv_ref._stop_ev.is_set():
                                return
                            self.wfile.write(chunk[4096:])
                            self.wfile.flush()
                        else:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(total))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(srv_ref.payload)
                    except OSError:
                        pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/model.gguf"

    def close(self):
        self._stop_ev.set()
        self.httpd.shutdown()
        self.httpd.server_close()


class _FastTestWorker(_MultiSegmentDownloadWorker):
    NUM_SEGMENTS = 4
    CHUNK_BYTES = 128 * 1024        # Test hızı için 128 KB dilimler
    READ_BLOCK = 32 * 1024
    MIN_MULTI_BYTES = 256 * 1024

    def _make_session(self, pool_size: int = 2):
        sess = super()._make_session(pool_size)
        sess.trust_env = False
        return sess


class TestHFDownloader(unittest.TestCase):
    def test_sliding_window_download_exact_integrity(self):
        payload = b"GGUF" + os.urandom(900 * 1024 - 4)  # 900 KB -> 8 dilim x 4 worker
        expected_sha = hashlib.sha256(payload).hexdigest()
        srv = _MockRangeServer(payload)
        try:
            with tempfile.TemporaryDirectory() as td:
                task = {
                    "task_id": "t_full",
                    "repo_id": "test/repo",
                    "target_dir": td,
                    "parts": [{"rpath": "model.gguf", "size": len(payload), "sha256": expected_sha, "url": srv.url}],
                }
                w = _FastTestWorker(task)
                res = {}
                w.finished_task.connect(lambda tid, ok, reason: res.update({"ok": ok, "reason": reason}))
                w.run()

                self.assertTrue(res.get("ok"), f"İndirme başarısız: {res}")
                final_fp = Path(td) / "model.gguf"
                self.assertTrue(final_fp.is_file())
                actual_sha = hashlib.sha256(final_fp.read_bytes()).hexdigest()
                self.assertEqual(actual_sha, expected_sha)
        finally:
            srv.close()

    def test_instant_pause_on_stalled_sockets_and_fast_cached_resume(self):
        payload = b"GGUF" + os.urandom(1024 * 1024 - 4)  # 1 MB
        expected_sha = hashlib.sha256(payload).hexdigest()
        # 256 KB'tan sonra tüm bağlantıları 15 sn askıya alan sunucu
        stalling_srv = _MockRangeServer(payload, stall_after_bytes=256 * 1024, stall_sec=15.0)
        try:
            with tempfile.TemporaryDirectory() as td:
                task = {
                    "task_id": "t_pause",
                    "repo_id": "test/repo",
                    "target_dir": td,
                    "parts": [{"rpath": "model.gguf", "size": len(payload), "sha256": expected_sha, "url": stalling_srv.url}],
                }
                w1 = _FastTestWorker(task)
                res1 = {}
                w1.finished_task.connect(
                    lambda tid, ok, reason: res1.update({"ok": ok, "reason": reason}),
                    Qt.ConnectionType.DirectConnection,
                )

                t_runner = threading.Thread(target=w1.run, daemon=True)
                t_runner.start()
                time.sleep(0.35)

                t_pause_req = time.monotonic()
                w1.request_pause()
                t_runner.join(timeout=3.0)
                pause_dt = time.monotonic() - t_pause_req

                self.assertFalse(t_runner.is_alive(), "Duraklatma sonrası iş parçacığı kilitli kaldı!")
                self.assertLess(pause_dt, 1.5, f"Duraklatma çok yavaş ({pause_dt:.2f}s)!")
                self.assertEqual(res1.get("reason"), "paused")

                # Şimdi sunucunun askısını kaldır ve önbellekli URL ile kaldığı yerden devam ettir
                stalling_srv.stall_sec = 0.0
                stalling_srv._stop_ev.set()
                probes_before = stalling_srv.probe_count

                res2 = {}
                task_resume = dict(task)
                task_resume["_probe_cache"] = w1.task.get("_probe_cache") or {}
                w2 = _FastTestWorker(task_resume)
                w2.finished_task.connect(lambda tid, ok, reason: res2.update({"ok": ok, "reason": reason}))
                w2.run()

                self.assertTrue(res2.get("ok"), f"Devam Et başarısız: {res2}")
                # Önbellek sayesinde ek 0-0 probe isteği yapılmadı!
                self.assertEqual(stalling_srv.probe_count, probes_before)
                final_fp = Path(td) / "model.gguf"
                self.assertEqual(hashlib.sha256(final_fp.read_bytes()).hexdigest(), expected_sha)
        finally:
            stalling_srv.close()

    def test_gated_redirect_expired_401_bad_200_and_live_x_linked_etag(self):
        """
        Kapılı (gated) model senaryosu:
          - /resolve -> 302 ile /cdn?sig=v1 (X-Linked-Etag canlı SHA256 taşır)
          - /cdn?sig=v1 -> ilk dilimden sonra HTTP 401 (süre dolumu) veya HTTP 200 (bozuk Range) döner
          - İndirici bozuk HTTP 200 verisini ASLA dosyaya yazmaz, imzalı URL'yi /cdn?sig=v2 ile yeniler
          - part['sha256'] eski/bayat olsa bile canlı X-Linked-Etag ile doğrulayıp dosyayı silmeden tamamlar.
        """
        payload = b"GGUF" + os.urandom(640 * 1024 - 4)  # 640 KB -> 5 dilim
        real_sha = hashlib.sha256(payload).hexdigest()
        stale_sha = "0" * 64
        state = {"resolve_hits": 0, "v1_hits": 0}
        lock = threading.Lock()

        class GatedHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_HEAD(self):
                if self.path.startswith("/resolve"):
                    self.send_response(302)
                    self.send_header("Location", "/cdn?sig=v2")
                    self.send_header("X-Linked-Etag", f'"{real_sha}"')
                    self.send_header("X-Linked-Size", str(len(payload)))
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()

            def do_GET(self):
                rng = self.headers.get("Range", "")
                total = len(payload)
                if self.path.startswith("/resolve"):
                    with lock:
                        state["resolve_hits"] += 1
                        sig = "v1" if state["resolve_hits"] == 1 else "v2"
                    self.send_response(302)
                    self.send_header("Location", f"/cdn?sig={sig}")
                    self.send_header("X-Linked-Etag", f'"{real_sha}"')
                    self.send_header("X-Linked-Size", str(total))
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return

                if "sig=v1" in self.path and rng.startswith("bytes="):
                    s_part, e_part = rng[6:].split("-", 1)
                    start = int(s_part)
                    end = int(e_part) if e_part else (total - 1)
                    if not (start == 0 and end == 0):
                        with lock:
                            state["v1_hits"] += 1
                            hit = state["v1_hits"]
                        if hit == 1:
                            # Bozuk Range yanıtı: s_off > 0 olmasına rağmen HTTP 200 + 0. bayttan veri!
                            self.send_response(200)
                            self.send_header("Content-Length", str(total))
                            self.send_header("Connection", "close")
                            self.end_headers()
                            try:
                                self.wfile.write(payload[:256 * 1024])
                            except OSError:
                                pass
                            return
                        # İmzalı URL süresi doldu -> HTTP 401
                        self.send_response(401)
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return

                if rng.startswith("bytes="):
                    s_part, e_part = rng[6:].split("-", 1)
                    start = int(s_part)
                    end = min(int(e_part) if e_part else (total - 1), total - 1)
                    chunk = payload[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(chunk)
                    except OSError:
                        pass
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(total))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(payload)
                    except OSError:
                        pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), GatedHandler)
        httpd.daemon_threads = True
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                task = {
                    "task_id": "t_gated",
                    "repo_id": "org/gated-uncensored",
                    "target_dir": td,
                    "parts": [{
                        "rpath": "model.gguf",
                        "size": len(payload),
                        "sha256": stale_sha,
                        "url": f"http://127.0.0.1:{httpd.server_port}/resolve/main/model.gguf",
                    }],
                }
                w = _FastTestWorker(task)
                res = {}
                w.finished_task.connect(lambda tid, ok, reason: res.update({"ok": ok, "reason": reason}))
                w.run()

                self.assertTrue(res.get("ok"), f"Kapılı model indirme kurtarma başarısız: {res}")
                self.assertGreaterEqual(state["resolve_hits"], 2)
                final_fp = Path(td) / "model.gguf"
                self.assertTrue(final_fp.is_file())
                self.assertEqual(hashlib.sha256(final_fp.read_bytes()).hexdigest(), real_sha)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
