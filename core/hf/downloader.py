import os
import re
import json
import time
import socket
import threading
import concurrent.futures
from pathlib import Path
from urllib.parse import urlparse, urljoin, parse_qs, quote
import requests
from requests.adapters import HTTPAdapter
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from core.hf.catalog import HF_BASE, HF_DOWNLOADS_DB, get_hf_headers, resolve_download_target_dir
from core.hf.smart_helper import check_disk_space_for_download, verify_downloaded_file_integrity
from core.gguf_metadata import format_size_bytes
from core.logger import get_logger
from core.i18n import i18n

logger = get_logger("hf.downloader")


def _headers_for_url(url: str, base_headers: dict) -> dict:
    """
    Authorization başlığını yalnızca huggingface.co alan adına gönderir.
    Yönlendirilen imzalı S3 / R2 / XetHub CDN URL'lerine Authorization gönderilirse
    CDN 'Only one auth mechanism allowed' / HTTP 400-403 hatası verir.
    """
    h = dict(base_headers or {})
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if host and host != "huggingface.co" and not host.endswith(".huggingface.co"):
        h.pop("Authorization", None)
        h.pop("authorization", None)
    return h


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_BINARY_MODEL_EXTS = (".gguf", ".safetensors", ".cmf", ".onnx", ".onnx_data", ".pt", ".pth", ".bin")


def _extract_sha256_etag(resp_headers) -> str:
    """Hugging Face yanıt başlıklarından (X-Linked-Etag / ETag) 64 karakterlik SHA256 değerini ayıklar."""
    if not resp_headers:
        return ""
    for key in ("X-Linked-Etag", "x-linked-etag", "ETag", "etag"):
        val = resp_headers.get(key)
        if not val:
            continue
        s = str(val).strip()
        if s.startswith("W/") or s.startswith("w/"):
            s = s[2:].strip()
        s = s.strip('"').strip("'").lower()
        if _HEX64_RE.match(s):
            return s
    return ""


def _parse_content_range(cr_header: str):
    """'bytes start-end/total' başlığını (start, end, total_or_0) demetine çevirir."""
    m = _CONTENT_RANGE_RE.match((cr_header or "").strip())
    if not m:
        return None
    s = int(m.group(1))
    e = int(m.group(2))
    t = 0 if m.group(3) == "*" else int(m.group(3))
    return s, e, t


def _is_error_content_type(content_type: str, filename: str) -> bool:
    """İkili model indirirken sunucunun yanlışlıkla HTML/JSON/XML hata sayfası döndürdüğünü yakalar."""
    if not content_type:
        return False
    low_fn = (filename or "").lower()
    if not low_fn.endswith(_BINARY_MODEL_EXTS):
        return False
    ct = content_type.split(";", 1)[0].strip().lower()
    return ct in ("text/html", "text/plain", "application/xhtml+xml", "application/json", "application/xml", "text/xml")


def _estimate_signed_url_ttl(url: str, default_ttl: float = 240.0) -> float:
    """İmzalı CDN URL'sinin (Expires / X-Amz-Expires) süresini okuyup dolmadan 60 sn önce tazeleme süresi verir."""
    try:
        qs = parse_qs(urlparse(url).query)
        now = time.time()
        for k in ("Expires", "expires", "se"):
            if k in qs and qs[k]:
                val = qs[k][0]
                if val.isdigit():
                    rem = float(int(val)) - now
                    if 30.0 < rem < 86400.0:
                        return max(30.0, min(default_ttl, rem - 60.0))
        for k in ("X-Amz-Expires", "x-amz-expires"):
            if k in qs and qs[k] and qs[k][0].isdigit():
                exp_s = float(int(qs[k][0]))
                if exp_s > 60.0:
                    return max(30.0, min(default_ttl, exp_s - 60.0))
    except Exception:
        pass
    return default_ttl


def _force_abort_response(resp) -> None:
    """Bloklu soket okumasını anında (milisaniyeler içinde) keser; Duraklat/İptal beklemesini ortadan kaldırır."""
    if resp is None:
        return
    try:
        raw = getattr(resp, "raw", None)
        fp = getattr(raw, "_fp", None)
        raw_fp = getattr(fp, "fp", None)
        sock = getattr(raw_fp, "raw", None)
        sock = getattr(sock, "_sock", sock)
        if sock is not None and hasattr(sock, "shutdown"):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
    except Exception:
        pass
    try:
        resp.close()
    except Exception:
        pass


class _MultiSegmentDownloadWorker(QThread):
    """
    6x Kayan Pencere (Sliding-Window) + %100 Sıralı Disk Yazımlı Hızlı & Kararlı İndirici:
    - Her iş parçacığı kendi izole HTTP oturumunu kullanır (havuz kilidi çekişmesi yok).
    - Yavaşlayan/tıkanan (CDN throttle) TCP bağlantısını otomatik tespit edip taze bağlantıyla yeniler.
    - Head-of-line tıkanmasında bekleyen ilk dilim için taze bağlantıda ikiz (hedged) istek açar.
    - Duraklat / İptal anında tüm aktif soketleri kapatır (<150 ms tepki) ve Devam Et'te önbellekli
      yönlendirme URL'siyle anında kaldığı yerden başlar.
    """
    progress = pyqtSignal(str, dict)
    finished_task = pyqtSignal(str, bool, str)

    NUM_SEGMENTS = 6
    CHUNK_BYTES = 4 * 1024 * 1024      # 4 MB dilim -> hızlı dönüş, düşük head-of-line riski
    READ_BLOCK = 256 * 1024            # 256 KB okuma -> anlık duraklatma & pürüzsüz hız ölçümü
    MIN_MULTI_BYTES = 12 * 1024 * 1024 # 12 MB altı tek bağlantı
    CONNECT_TIMEOUT = 10
    READ_TIMEOUT = 12
    STALL_SEC = 5.5                    # 5.5 sn veri gelmeyen bağlantıyı yenile
    THROTTLE_CHECK_SEC = 4.0           # 4 sn sonunda diğerlerinden çok yavaş kalan bağlantıyı tazele
    HEDGE_AFTER_SEC = 6.5              # next_write dilimi 6.5 sn gecikirse ikiz istek aç
    RECYCLE_AFTER_CHUNKS = 14          # Uzun süreli CDN throttle'a karşı periyodik taze TCP bağlantısı
    PROBE_CACHE_TTL = 300.0            # 5 dk içinde Devam Et'te ek HEAD/0-0 gecikmesini atla

    def __init__(self, task: dict, protected_part_paths: set = None, parent=None):
        super().__init__(parent)
        self.task = dict(task)
        self._protected_part_paths = set(protected_part_paths or ())
        self._pause_flag = False
        self._cancel_flag = False
        self._stop_event = threading.Event()
        self._cond = None
        self._net_lock = threading.Lock()
        self._active_resps = set()
        self._active_sessions = set()
        self._last_probe_sha = ""
        self._last_probe_size = 0

    def _register_resp(self, resp):
        with self._net_lock:
            self._active_resps.add(resp)

    def _unregister_resp(self, resp):
        with self._net_lock:
            self._active_resps.discard(resp)

    def _register_session(self, sess):
        with self._net_lock:
            self._active_sessions.add(sess)

    def _unregister_session(self, sess):
        with self._net_lock:
            self._active_sessions.discard(sess)

    def _abort_active_network(self):
        with self._net_lock:
            resps = list(self._active_resps)
            sessions = list(self._active_sessions)
        for r in resps:
            _force_abort_response(r)
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def request_pause(self):
        self._pause_flag = True
        self._stop_event.set()
        if self._cond is not None:
            with self._cond:
                self._cond.notify_all()
        threading.Thread(target=self._abort_active_network, daemon=True).start()

    def request_cancel(self):
        self._cancel_flag = True
        self._stop_event.set()
        if self._cond is not None:
            with self._cond:
                self._cond.notify_all()
        threading.Thread(target=self._abort_active_network, daemon=True).start()

    def _emit_prog(
        self, downloaded: int, total: int, speed_bps: float,
        conn_label: str, status: str = "downloading", part_note: str = "",
        extra: dict = None,
    ):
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
        elif status == "downloading":
            eta_str = "Bağlanıyor..."
        payload = {
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "pct": pct,
            "speed_mbps": round(speed_bps / (1024 * 1024), 2),
            "eta": eta_str,
            "connections": conn_label,
            "status": status,
            "part_note": part_note,
        }
        if extra:
            payload.update(extra)
        self.progress.emit(self.task["task_id"], payload)

    def run(self):
        repo_id = self.task["repo_id"]
        parts = self.task.get("parts") or []
        target_dir = Path(self.task["target_dir"])
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            headers = get_hf_headers()
        except Exception:
            headers = {"User-Agent": "LinuxAIStudio/1.0"}

        total_all = sum(int(p.get("size") or 0) for p in parts)
        done_prev_parts = 0

        try:
            last_verify_note = ""
            for p_idx, part in enumerate(parts):
                if self._cancel_flag:
                    self._cleanup_partials(target_dir, parts, protected_paths=self._protected_part_paths)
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
                part_note = i18n.tr("logs.hf.part_label", idx=p_idx + 1, total=len(parts)) if len(parts) > 1 else ""

                expected_sz = int(part.get("size") or 0)
                expected_sha = str(part.get("sha256") or "").strip().lower()
                if final_path.is_file() and (expected_sz == 0 or final_path.stat().st_size == expected_sz):
                    ok_ex, _vc_ex, vnote_ex = verify_downloaded_file_integrity(final_path, expected_sha256="", expected_size=expected_sz)
                    if ok_ex:
                        done_prev_parts += final_path.stat().st_size
                        last_verify_note = vnote_ex
                        self._emit_prog(done_prev_parts, max(total_all, done_prev_parts), 0.0, f"{self.NUM_SEGMENTS}x", "downloading", part_note)
                        continue
                    try:
                        final_path.unlink()
                    except OSError:
                        pass

                # İndirme öncesi hedef disk boş alan kontrolü
                already_part = part_path.stat().st_size if part_path.is_file() else 0
                need_b = max(0, expected_sz - already_part)
                if need_b > 0:
                    dchk = check_disk_space_for_download(target_dir, need_b)
                    if not dchk.get("ok", True):
                        msg_d = i18n.tr(
                            "logs.hf.disk_space_err",
                            "Yetersiz disk alanı ({mount}): Gerekli {need}, Boş {free}.",
                            mount=dchk.get("mount_dir", str(target_dir)),
                            need=format_size_bytes(need_b),
                            free=format_size_bytes(dchk.get("free_bytes", 0)),
                        )
                        self.finished_task.emit(self.task["task_id"], False, msg_d)
                        return

                dl_url = part.get("url") or f"{HF_BASE}/{repo_id}/resolve/main/{quote(rpath, safe='/')}"
                self._last_probe_sha = ""
                self._last_probe_size = 0
                ok, real_sz, reason = self._download_single_file(
                    dl_url, final_path, part_path, meta_path, headers,
                    done_prev_parts, total_all, part_note, rpath
                )
                if not ok:
                    if reason == "cancelled":
                        self._cleanup_partials(target_dir, parts, protected_paths=self._protected_part_paths)
                    self.finished_task.emit(self.task["task_id"], False, reason)
                    return

                # İndirme sonrası GGUF/SafeTensors başlık + canlı X-Linked-Etag / HF LFS SHA256 bütünlük doğrulaması
                self._emit_prog(
                    done_prev_parts + real_sz,
                    max(total_all, done_prev_parts + real_sz),
                    0.0,
                    "🛡",
                    "verifying",
                    part_note,
                )
                live_sha = (self._last_probe_sha or "").strip().lower()
                # Canlı X-Linked-Etag varsa (güncel revizyonun gerçek SHA256'sı) öncelikli kullan; yoksa tree/main LFS oid'ini kullan
                effective_sha = live_sha if _HEX64_RE.match(live_sha) else expected_sha
                effective_sz = real_sz if (live_sha and live_sha != expected_sha and real_sz > 0) else (expected_sz if expected_sz > 0 else real_sz)

                ok_v, v_code, v_detail = verify_downloaded_file_integrity(
                    final_path,
                    expected_sha256=effective_sha,
                    expected_size=effective_sz,
                )
                # Eğer SHA256 uyuşmazlığı çıktıysa (örn. indirme sırasında eski tree/main önbelleği veya repo güncellemesi),
                # multi-GB dosyayı silmeden ÖNCE Hugging Face'ten taze canlı X-Linked-Etag'i bir kez daha doğrula!
                if not ok_v and v_code == "sha256_mismatch":
                    fresh_sha = self._fetch_live_sha256(dl_url, headers)
                    alt_candidates = [s for s in (fresh_sha, expected_sha, live_sha) if _HEX64_RE.match(s) and s != effective_sha]
                    for alt_sha in alt_candidates:
                        ok_alt, _vc_alt, vd_alt = verify_downloaded_file_integrity(
                            final_path,
                            expected_sha256=alt_sha,
                            expected_size=real_sz if real_sz > 0 else effective_sz,
                        )
                        if ok_alt:
                            logger.info(
                                "HF canlı ETag doğrulaması başarılı (%s): eski meta=%s, canlı=%s",
                                fname, effective_sha[:12], alt_sha[:12],
                            )
                            ok_v, v_code, v_detail = ok_alt, _vc_alt, vd_alt
                            break

                if not ok_v:
                    logger.warning(
                        "HF dosya bütünlük doğrulaması başarısız (%s, kod=%s): %s",
                        fname, v_code, v_detail,
                    )
                    try:
                        final_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    err_v = i18n.tr(
                        "logs.hf.integrity_err",
                        "Bozuk dosya tespit edildi ve temizlendi ({detail}). 'Devam Et' ile tekrar indirebilirsiniz.",
                        detail=v_detail,
                    )
                    self.finished_task.emit(self.task["task_id"], False, err_v)
                    return

                last_verify_note = v_detail
                done_prev_parts += real_sz

            self._emit_prog(
                max(total_all, done_prev_parts),
                max(total_all, done_prev_parts),
                0.0,
                "✓",
                "completed",
                "",
                extra={"verified_note": last_verify_note},
            )
            self.finished_task.emit(self.task["task_id"], True, "completed")
        except Exception as e:
            if self._cancel_flag:
                self._cleanup_partials(target_dir, parts, protected_paths=self._protected_part_paths)
                self.finished_task.emit(self.task["task_id"], False, "cancelled")
            elif self._pause_flag:
                self.finished_task.emit(self.task["task_id"], False, "paused")
            else:
                logger.warning("İndirme hatası (%s): %s", self.task.get("task_id"), e)
                self.finished_task.emit(self.task["task_id"], False, f"Hata: {e}")

    @staticmethod
    def _cleanup_partials(target_dir: Path, parts: list, protected_paths: set = None):
        """
        Yalnızca iptal edilen göreve ait .part/.meta.json dosyalarını siler:
        - Tamamlanmış başka quant dosyalarına ASLA dokunmaz.
        - Başka aktif/kuyruktaki görevin kullandığı (protected_paths) .part dosyalarını korur.
        - Silme sonrası tamamen boş kalan quant/repo alt klasörünü (boşsa) temizler.
        """
        prot = {os.path.normpath(str(x)) for x in (protected_paths or ())}
        for p in parts:
            fn = os.path.basename(p["rpath"])
            for suf in (".part", ".part.meta.json"):
                fp = target_dir / f"{fn}{suf}"
                if os.path.normpath(str(fp)) in prot:
                    continue
                if fp.exists():
                    try:
                        fp.unlink()
                    except Exception:
                        pass
        # Yalnızca tamamen boşsa quant alt klasörünü (ve gerekirse boş repo klasörünü) kaldır
        cur = Path(target_dir)
        for _ in range(2):
            try:
                if cur.is_dir() and not any(cur.iterdir()):
                    cur.rmdir()
                    cur = cur.parent
                else:
                    break
            except OSError:
                break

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

    def _make_session(self, pool_size: int = 2) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        self._register_session(sess)
        return sess

    def _close_session(self, sess):
        if sess is None:
            return
        self._unregister_session(sess)
        try:
            sess.close()
        except Exception:
            pass

    def _fetch_live_sha256(self, orig_url: str, headers: dict) -> str:
        """Hugging Face'ten yalnızca tek bir HEAD isteğiyle güncel X-Linked-Etag (SHA256) değerini alır."""
        sess = self._make_session(1)
        r = None
        try:
            h = _headers_for_url(orig_url, headers)
            h["Accept-Encoding"] = "identity"
            r = sess.head(orig_url, headers=h, allow_redirects=False, timeout=(self.CONNECT_TIMEOUT, 12))
            self._register_resp(r)
            sha = _extract_sha256_etag(r.headers)
            if sha:
                return sha
            # Bazı sunucular HEAD'de ETag vermeyebilir; yönlendirme yoksa GET 0-0 dene
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("Location") or ""
                if loc:
                    next_u = urljoin(orig_url, loc)
                    r2 = sess.head(next_u, headers=_headers_for_url(next_u, headers), allow_redirects=True, timeout=(self.CONNECT_TIMEOUT, 12))
                    try:
                        return _extract_sha256_etag(r2.headers)
                    finally:
                        try:
                            r2.close()
                        except Exception:
                            pass
            return ""
        except Exception:
            return ""
        finally:
            if r is not None:
                self._unregister_resp(r)
                try:
                    r.close()
                except Exception:
                    pass
            self._close_session(sess)

    def _probe_url(self, orig_url: str, headers: dict, filename: str = "") -> tuple:
        """(ok, real_url, file_size, supports_range, err_msg) — ayrıca canlı X-Linked-Etag SHA256 değerini yakalar."""
        sess = self._make_session(2)
        probe_headers = _headers_for_url(orig_url, headers)
        probe_headers["Range"] = "bytes=0-0"
        probe_headers["Accept-Encoding"] = "identity"
        real_url = orig_url
        file_size = 0
        supports_range = False
        live_sha = ""
        r = None
        try:
            # 1. Adım: allow_redirects=False ile HF'nin kendi 302 yanıtındaki X-Linked-Etag / X-Linked-Size başlıklarını yakala
            r = sess.get(orig_url, headers=probe_headers, stream=True, allow_redirects=False, timeout=(self.CONNECT_TIMEOUT, 15))
            self._register_resp(r)
            if r.status_code == 401:
                has_auth = "Authorization" in probe_headers
                if has_auth:
                    return False, orig_url, 0, False, i18n.tr(
                        "logs.hf.token_invalid_err",
                        "HTTP 401: Kayıtlı Hugging Face token'ı geçersiz veya süresi dolmuş. 'HF Hesabı / Token' penceresinden yenileyin.",
                    )
                return False, orig_url, 0, False, i18n.tr("logs.hf.gated_err")
            if r.status_code == 403:
                has_auth = "Authorization" in probe_headers
                if has_auth:
                    return False, orig_url, 0, False, i18n.tr(
                        "logs.hf.gated_license_err",
                        "HTTP 403: Token geçerli ancak bu kapılı (gated) modelin lisansını Hugging Face sayfasında onaylamanız veya Fine-grained token'da 'Read access to public gated repos' iznini açmanız gerekiyor.",
                    )
                return False, orig_url, 0, False, i18n.tr("logs.hf.gated_err")

            live_sha = _extract_sha256_etag(r.headers)
            try:
                linked_sz = int(r.headers.get("X-Linked-Size") or 0)
            except Exception:
                linked_sz = 0

            # 2. Adım: Yönlendirme varsa (imzalı CDN / XetHub CAS-Bridge), Authorization'ı güvenli biçimde çıkararak hedefi yokla
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                next_url = urljoin(orig_url, r.headers["Location"])
                self._unregister_resp(r)
                try:
                    r.close()
                except Exception:
                    pass
                r = None

                cdn_headers = _headers_for_url(next_url, headers)
                cdn_headers["Range"] = "bytes=0-0"
                cdn_headers["Accept-Encoding"] = "identity"
                r = sess.get(next_url, headers=cdn_headers, stream=True, allow_redirects=True, timeout=(self.CONNECT_TIMEOUT, 15))
                self._register_resp(r)
                if not live_sha:
                    for hist in (r.history or []):
                        live_sha = _extract_sha256_etag(hist.headers)
                        if live_sha:
                            break
                if not live_sha:
                    live_sha = _extract_sha256_etag(r.headers)

            if r.status_code in (401, 403):
                return False, orig_url, 0, False, i18n.tr(
                    "logs.hf.gated_license_err",
                    "HTTP 403: Token geçerli ancak bu kapılı (gated) modelin lisansını Hugging Face sayfasında onaylamanız veya Fine-grained token'da 'Read access to public gated repos' iznini açmanız gerekiyor.",
                )
            r.raise_for_status()
            if _is_error_content_type(r.headers.get("Content-Type", ""), filename):
                return False, orig_url, 0, False, i18n.tr(
                    "logs.hf.gated_license_err",
                    "Sunucu ikili model dosyası yerine hata/yetkilendirme sayfası döndürdü (Content-Type: HTML/JSON). Token ve model lisans onayını kontrol edin.",
                )

            real_url = r.url
            if r.status_code == 206:
                supports_range = True
                parsed_cr = _parse_content_range(r.headers.get("Content-Range", ""))
                if parsed_cr and parsed_cr[2] > 0:
                    file_size = parsed_cr[2]
            if file_size <= 0 and linked_sz > 0:
                file_size = linked_sz
            if file_size <= 0:
                file_size = int(r.headers.get("Content-Length", "0") or 0)

            if live_sha:
                self._last_probe_sha = live_sha
            if file_size > 0:
                self._last_probe_size = file_size
            return True, real_url, file_size, supports_range, ""
        finally:
            if r is not None:
                self._unregister_resp(r)
                try:
                    r.close()
                except Exception:
                    pass
            self._close_session(sess)

    def _download_single_file(
        self, url: str, final_path: Path, part_path: Path, meta_path: Path,
        headers: dict, base_done: int, total_all: int, part_note: str, cache_key: str = ""
    ) -> tuple:
        existing = self._migrate_legacy_sparse_part(part_path, meta_path)

        # Önbellekte taze çözümlenmiş URL varsa Devam Et'te ekstra 1-3 sn probe gecikmesini atla!
        probe_cache = self.task.get("_probe_cache") or {}
        cached = probe_cache.get(cache_key) if isinstance(probe_cache, dict) else None
        real_url = url
        file_size = 0
        supports_range = False
        used_cache = False

        if (
            isinstance(cached, dict)
            and cached.get("real_url")
            and int(cached.get("file_size") or 0) > 0
            and (time.time() - float(cached.get("ts") or 0.0)) < self.PROBE_CACHE_TTL
        ):
            real_url = cached["real_url"]
            file_size = int(cached["file_size"])
            supports_range = bool(cached.get("supports_range", False))
            if cached.get("live_sha"):
                self._last_probe_sha = str(cached["live_sha"])
            used_cache = True
        else:
            ok_p, real_url, file_size, supports_range, err_p = self._probe_url(url, headers, filename=final_path.name)
            if self._cancel_flag:
                return False, 0, "cancelled"
            if self._pause_flag:
                return False, 0, "paused"
            if not ok_p:
                return False, 0, err_p
            if cache_key and file_size > 0:
                probe_cache = dict(probe_cache)
                probe_cache[cache_key] = {
                    "real_url": real_url,
                    "file_size": file_size,
                    "supports_range": supports_range,
                    "live_sha": self._last_probe_sha,
                    "ts": time.time(),
                }
                self.task["_probe_cache"] = probe_cache

        grand_total = max(total_all, base_done + file_size)
        self._emit_prog(
            base_done + existing, grand_total, 0.0,
            f"{self.NUM_SEGMENTS}x" if (supports_range and file_size >= self.MIN_MULTI_BYTES) else "1x",
            "downloading", part_note,
            extra={"_probe_cache": self.task.get("_probe_cache") or {}},
        )

        if supports_range and file_size >= self.MIN_MULTI_BYTES:
            ok_sw, sz_sw, rsn_sw = self._download_sliding_window(
                url, real_url, final_path, part_path, headers,
                file_size, existing, base_done, grand_total, part_note,
                allow_reprobe=used_cache or True,
            )
            if ok_sw or rsn_sw != "fallback_1x":
                return ok_sw, sz_sw, rsn_sw
            # Sunucu Range başlığını yok sayıp HTTP 200 döndürdüyse bozuk parça yazmadan 1x sıralı akışa geç
            logger.warning("Sunucu Range isteğine 200 OK döndürdü; güvenli 1x sıralı indirmeye geçiliyor: %s", final_path.name)
            existing = part_path.stat().st_size if part_path.is_file() else 0
            ok_p2, real_url2, file_size2, _, err_p2 = self._probe_url(url, headers, filename=final_path.name)
            if ok_p2 and real_url2:
                real_url = real_url2
                if file_size2 > 0:
                    file_size = file_size2
        return self._download_1x(
            url, real_url, final_path, part_path, headers,
            file_size, existing, base_done, grand_total, part_note
        )

    def _download_1x(self, orig_url, url, final_path, part_path, headers, file_size, existing, base_done, grand_total, part_note):
        if file_size > 0 and existing == file_size and part_path.is_file():
            os.replace(part_path, final_path)
            return True, file_size, "ok"
        if file_size > 0 and existing > file_size:
            existing = 0

        cur_url = url
        for attempt in range(2):
            req_h = _headers_for_url(cur_url, headers)
            req_h["Accept-Encoding"] = "identity"
            mode = "wb"
            if existing > 0 and file_size > 0:
                req_h["Range"] = f"bytes={existing}-"
                mode = "ab"

            done = existing
            t_last = time.monotonic()
            b_last = done
            ema_spd = 0.0
            sess = self._make_session(2)
            r = None
            try:
                r = sess.get(cur_url, headers=req_h, stream=True, timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT * 2))
                self._register_resp(r)
                if r.status_code in (400, 401, 403, 410) and attempt == 0 and orig_url and cur_url != orig_url:
                    ok_r, new_u, new_sz, _, _ = self._probe_url(orig_url, headers, filename=final_path.name)
                    if ok_r and new_u:
                        cur_url = new_u
                        if new_sz > 0:
                            file_size = new_sz
                        continue
                r.raise_for_status()
                if _is_error_content_type(r.headers.get("Content-Type", ""), final_path.name):
                    raise RuntimeError("Sunucu model yerine HTML/JSON hata sayfası döndürdü")
                ce = (r.headers.get("Content-Encoding") or "").strip().lower()
                if ce and ce != "identity":
                    raise RuntimeError(f"Beklenmeyen Content-Encoding: {ce}")
                if r.status_code == 200 and mode == "ab":
                    mode = "wb"
                    done = 0
                    b_last = 0
                elif r.status_code == 206 and mode == "ab":
                    pcr = _parse_content_range(r.headers.get("Content-Range", ""))
                    if pcr and pcr[0] != existing:
                        mode = "wb"
                        done = 0
                        b_last = 0
                        raise RuntimeError(f"Content-Range ofset uyuşmuyor ({pcr[0]} != {existing})")
                r.raw.decode_content = False
                with open(part_path, mode, buffering=2 * 1024 * 1024) as f:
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
                        if (now - t_last) >= 0.30:
                            inst = (done - b_last) / max(0.05, now - t_last)
                            ema_spd = inst if ema_spd <= 0 else (0.60 * ema_spd + 0.40 * inst)
                            self._emit_prog(base_done + done, max(grand_total, base_done + done), ema_spd, "1x", "downloading", part_note)
                            t_last = now
                            b_last = done
                if self._cancel_flag:
                    return False, 0, "cancelled"
                if self._pause_flag:
                    return False, 0, "paused"
                os.replace(part_path, final_path)
                return True, done, "ok"
            finally:
                if r is not None:
                    self._unregister_resp(r)
                    try:
                        r.close()
                    except Exception:
                        pass
                self._close_session(sess)
        return False, 0, i18n.tr("logs.hf.incomplete_err")

    def _download_sliding_window(
        self, orig_url, initial_url, final_path, part_path, headers,
        file_size, existing, base_done, grand_total, part_note, allow_reprobe: bool = True
    ):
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
        # Daha geniş kayan pencere (3x): tek yavaş parça hızlı iş parçacıklarını kilitlemez!
        max_buffered = max(12, n_workers * 3)

        cond = threading.Condition()
        self._cond = cond
        speed_lock = threading.Lock()
        url_lock = threading.Lock()
        now_m = time.monotonic()
        url_box = {
            "url": initial_url,
            "last_refresh": now_m,
            "refresh_at": now_m + _estimate_signed_url_ttl(initial_url),
        }

        state = {
            "next_assign": 0,
            "next_write": 0,
            "ready": {},
            "in_flight_since": {},   # c_idx -> monotonic start time
            "hedged": set(),         # c_idx already hedged once
            "errors": [],
            "range_broken": False,
            "live_bytes": existing,
            "written_bytes": existing,
            "ema_spd": 0.0,
        }

        def _refresh_signed_url(failed_url: str = "", force: bool = False):
            if not allow_reprobe or self._cancel_flag or self._pause_flag:
                return
            with url_lock:
                # Başka bir worker bu URL'yi zaten tazelediyse tekrar probe yapma
                if failed_url and url_box["url"] != failed_url:
                    return
                min_gap = 1.0 if force else 5.0
                if (time.monotonic() - url_box["last_refresh"]) < min_gap:
                    return
                url_box["last_refresh"] = time.monotonic()
            try:
                ok_r, new_u, _, _, _ = self._probe_url(orig_url, headers, filename=final_path.name)
                if ok_r and new_u:
                    t_now = time.monotonic()
                    with url_lock:
                        url_box["url"] = new_u
                        url_box["last_refresh"] = t_now
                        url_box["refresh_at"] = t_now + _estimate_signed_url_ttl(new_u)
                    logger.debug("İndirme CDN yönlendirme URL'si tazelendi.")
            except Exception as e:
                logger.debug("URL tazeleme atlandı: %s", e)

        def _fetch_one_chunk(c_idx: int, worker_sess, force_fresh: bool = False) -> tuple:
            """Tek bir 4 MB dilimi çeker. (data_or_None, should_recycle_session, last_err)"""
            s_off, e_off = chunks[c_idx]
            expected_len = (e_off - s_off) + 1
            last_ex = None
            recycle = force_fresh
            range_200_strikes = 0

            for attempt in range(5):
                if self._cancel_flag or self._pause_flag or state["errors"] or state["range_broken"]:
                    return None, True, "aborted"
                with cond:
                    if c_idx in state["ready"] or c_idx < state["next_write"]:
                        return None, False, "already_done"

                # Kapılı (gated) modellerde kısa ömürlü imzalı CDN URL'si dolmadan proaktif tazele
                if allow_reprobe and orig_url:
                    with url_lock:
                        need_proactive = (url_box["url"] != orig_url) and (time.monotonic() >= url_box["refresh_at"])
                    if need_proactive:
                        _refresh_signed_url()

                added_this_try = 0
                r = None
                use_sess = worker_sess
                own_sess = False
                if recycle or attempt > 0 or use_sess is None:
                    use_sess = self._make_session(1)
                    own_sess = True

                try:
                    with url_lock:
                        cur_url = url_box["url"]
                    req_h = _headers_for_url(cur_url, headers)
                    req_h["Range"] = f"bytes={s_off}-{e_off}"
                    req_h["Accept-Encoding"] = "identity"
                    if attempt > 0 or force_fresh:
                        req_h["Connection"] = "close"

                    r = use_sess.get(
                        cur_url,
                        headers=req_h,
                        stream=True,
                        timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
                    )
                    self._register_resp(r)
                    if r.status_code in (400, 401, 403, 410) and allow_reprobe:
                        _refresh_signed_url(failed_url=cur_url, force=True)
                        raise RuntimeError(f"HTTP {r.status_code} (imzalı URL yenilendi)")
                    if _is_error_content_type(r.headers.get("Content-Type", ""), final_path.name):
                        if allow_reprobe:
                            _refresh_signed_url(failed_url=cur_url, force=True)
                        raise RuntimeError(f"Geçersiz Content-Type ({r.headers.get('Content-Type')})")
                    ce = (r.headers.get("Content-Encoding") or "").strip().lower()
                    if ce and ce != "identity":
                        raise RuntimeError(f"Beklenmeyen Content-Encoding ({ce})")

                    # KRİTİK BÜTÜNLÜK KALKANI:
                    # s_off > 0 iken HTTP 200 (baştan akış) veya yanlış Content-Range ASLA yazılmaz!
                    if r.status_code == 200:
                        if s_off > 0 or expected_len < file_size:
                            range_200_strikes += 1
                            if allow_reprobe:
                                _refresh_signed_url(failed_url=cur_url, force=True)
                            if range_200_strikes >= 2:
                                with cond:
                                    state["range_broken"] = True
                                    cond.notify_all()
                                return None, True, "fallback_1x"
                            raise RuntimeError(f"Range isteğine HTTP 200 döndü (ofset={s_off}, 206 bekleniyordu)")
                    elif r.status_code == 206:
                        pcr = _parse_content_range(r.headers.get("Content-Range", ""))
                        if pcr is not None:
                            cr_s, cr_e, cr_tot = pcr
                            if cr_s != s_off or cr_e != e_off or (cr_tot > 0 and file_size > 0 and cr_tot != file_size):
                                if allow_reprobe:
                                    _refresh_signed_url(failed_url=cur_url, force=True)
                                raise RuntimeError(
                                    f"Content-Range uyuşmuyor ({cr_s}-{cr_e}/{cr_tot} != {s_off}-{e_off}/{file_size})"
                                )
                    else:
                        raise RuntimeError(f"HTTP {r.status_code}")

                    buf = bytearray()
                    r.raw.decode_content = False
                    t_chunk_start = time.monotonic()
                    t_last_data = t_chunk_start

                    while len(buf) < expected_len:
                        if self._cancel_flag or self._pause_flag or state["errors"] or state["range_broken"]:
                            return None, True, "aborted"
                        with cond:
                            if c_idx in state["ready"] or c_idx < state["next_write"]:
                                return None, False, "already_done"

                        part_b = r.raw.read(min(self.READ_BLOCK, expected_len - len(buf)))
                        now = time.monotonic()
                        if not part_b:
                            break
                        buf.extend(part_b)
                        added_this_try += len(part_b)
                        t_last_data = now
                        with speed_lock:
                            state["live_bytes"] += len(part_b)
                            global_spd = state["ema_spd"]

                        # Yavaşlayan / CDN-throttled TCP bağlantısı tespiti (yavaş ev internetini bozmaz!)
                        elapsed_c = now - t_chunk_start
                        if elapsed_c >= self.THROTTLE_CHECK_SEC and len(buf) < expected_len:
                            my_spd = len(buf) / max(0.1, elapsed_c)
                            # Hat hızlıyken (>1.2 MB/s) tek bağlantı sürünüyorsa veya bağlantı tamamen ölmüşse (<8 KB/s) tazele!
                            if (
                                global_spd > 1.2 * 1024 * 1024
                                and my_spd < max(180 * 1024, global_spd / (n_workers * 4.5))
                            ) or my_spd < 8 * 1024:
                                logger.debug(
                                    "Yavaş TCP bağlantısı yenileniyor (dilim #%d: %.0f KB/s, toplam %.1f MB/s)",
                                    c_idx, my_spd / 1024.0, global_spd / (1024 * 1024),
                                )
                                _force_abort_response(r)
                                raise RuntimeError("Throttled connection recycled")
                        if (now - t_last_data) >= self.STALL_SEC:
                            _force_abort_response(r)
                            raise RuntimeError("Socket stalled")

                    if len(buf) == expected_len:
                        return bytes(buf), (own_sess or recycle), None
                    raise RuntimeError(f"Eksik dilim ({len(buf)}/{expected_len})")
                except Exception as ex:
                    last_ex = ex
                    recycle = True
                    if added_this_try > 0:
                        with speed_lock:
                            state["live_bytes"] = max(state["written_bytes"], state["live_bytes"] - added_this_try)
                    if self._cancel_flag or self._pause_flag:
                        return None, True, "aborted"
                    # Kısa, kesilebilir bekleme (Duraklat anında 0ms'de uyanır!)
                    self._stop_event.wait(timeout=min(1.2, 0.25 * (attempt + 1)))
                finally:
                    if r is not None:
                        self._unregister_resp(r)
                        try:
                            r.close()
                        except Exception:
                            pass
                    if own_sess:
                        self._close_session(use_sess)

            return None, True, str(last_ex)

        def _fetch_worker():
            worker_sess = self._make_session(1)
            chunks_on_sess = 0
            try:
                while True:
                    with cond:
                        while (
                            (state["next_assign"] - state["next_write"]) >= max_buffered
                            and not self._cancel_flag and not self._pause_flag and not state["errors"] and not state["range_broken"]
                        ):
                            cond.wait(timeout=0.20)
                        if self._cancel_flag or self._pause_flag or state["errors"] or state["range_broken"] or state["next_assign"] >= total_chunks:
                            return
                        c_idx = state["next_assign"]
                        state["next_assign"] += 1
                        state["in_flight_since"][c_idx] = time.monotonic()

                    # Uzun süreli bağlantılarda CDN hız düşürmesini önlemek için periyodik taze oturum
                    if chunks_on_sess >= self.RECYCLE_AFTER_CHUNKS:
                        self._close_session(worker_sess)
                        worker_sess = self._make_session(1)
                        chunks_on_sess = 0

                    data, should_recycle, err = _fetch_one_chunk(c_idx, worker_sess, force_fresh=False)
                    chunks_on_sess += 1
                    if should_recycle:
                        self._close_session(worker_sess)
                        worker_sess = self._make_session(1)
                        chunks_on_sess = 0

                    if err == "already_done":
                        continue
                    if self._cancel_flag or self._pause_flag:
                        return
                    if data is None:
                        if err == "fallback_1x" or state["range_broken"]:
                            return
                        with cond:
                            if not self._cancel_flag and not self._pause_flag and not state["range_broken"]:
                                state["errors"].append(f"Dilim #{c_idx + 1}: {err}")
                            cond.notify_all()
                        return

                    with cond:
                        state["in_flight_since"].pop(c_idx, None)
                        if c_idx >= state["next_write"] and c_idx not in state["ready"]:
                            state["ready"][c_idx] = data
                        cond.notify_all()
            finally:
                self._close_session(worker_sess)

        def _hedge_chunk(c_idx: int):
            """Head-of-line tıkanmasını kırmak için geciken ilk dilimi taze bağlantıda paralel çeker."""
            data, _, err = _fetch_one_chunk(c_idx, None, force_fresh=True)
            if data is not None and not self._cancel_flag and not self._pause_flag:
                with cond:
                    state["in_flight_since"].pop(c_idx, None)
                    if c_idx >= state["next_write"] and c_idx not in state["ready"]:
                        state["ready"][c_idx] = data
                    cond.notify_all()

        mode = "r+b" if (existing > 0 and part_path.is_file()) else "wb"
        t_last = time.monotonic()
        b_last = existing
        conn_lbl = f"{n_workers}x"

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=n_workers + 2)
        futs = [pool.submit(_fetch_worker) for _ in range(n_workers)]
        try:
            with open(part_path, mode, buffering=4 * 1024 * 1024) as f:
                if existing > 0 and mode == "r+b":
                    f.seek(existing)
                    f.truncate(existing)

                while True:
                    to_write = []
                    hedge_target = None
                    with cond:
                        while (
                            state["next_write"] not in state["ready"]
                            and state["next_write"] < total_chunks
                            and not self._cancel_flag and not self._pause_flag and not state["errors"] and not state["range_broken"]
                        ):
                            # Geciken ilk dilim tespiti -> ikiz (hedged) istek aç
                            nw = state["next_write"]
                            t_started = state["in_flight_since"].get(nw)
                            if (
                                t_started is not None
                                and nw not in state["hedged"]
                                and len(state["ready"]) >= 2
                                and (time.monotonic() - t_started) >= self.HEDGE_AFTER_SEC
                            ):
                                state["hedged"].add(nw)
                                hedge_target = nw
                                break

                            cond.wait(timeout=0.25)
                            now = time.monotonic()
                            if (now - t_last) >= 0.30:
                                with speed_lock:
                                    cur_b = min(file_size, state["live_bytes"])
                                inst = max(0.0, (cur_b - b_last) / max(0.05, now - t_last))
                                prev_ema = state["ema_spd"]
                                ema = inst if prev_ema <= 0 else (0.55 * prev_ema + 0.45 * inst)
                                with speed_lock:
                                    state["ema_spd"] = ema
                                self._emit_prog(base_done + cur_b, grand_total, ema, conn_lbl, "downloading", part_note)
                                t_last = now
                                b_last = cur_b

                        while state["next_write"] in state["ready"]:
                            to_write.append(state["ready"].pop(state["next_write"]))
                            state["in_flight_since"].pop(state["next_write"], None)
                            state["hedged"].discard(state["next_write"])
                            state["next_write"] += 1
                        if to_write:
                            cond.notify_all()

                        done_writing = (state["next_write"] >= total_chunks)
                        aborted = self._cancel_flag or self._pause_flag or bool(state["errors"]) or bool(state["range_broken"])

                    if hedge_target is not None and not aborted:
                        logger.debug("Head-of-line kurtarma: dilim #%d için ikiz istek açıldı", hedge_target)
                        futs.append(pool.submit(_hedge_chunk, hedge_target))

                    # Diske sıralı yazım kilidin DIŞINDA yapılır -> ağ iş parçacıkları hiç beklemez!
                    for blk in to_write:
                        f.write(blk)
                        state["written_bytes"] += len(blk)

                    now = time.monotonic()
                    if (now - t_last) >= 0.30:
                        with speed_lock:
                            cur_b = min(file_size, max(state["written_bytes"], state["live_bytes"]))
                        inst = max(0.0, (cur_b - b_last) / max(0.05, now - t_last))
                        prev_ema = state["ema_spd"]
                        ema = inst if prev_ema <= 0 else (0.55 * prev_ema + 0.45 * inst)
                        with speed_lock:
                            state["ema_spd"] = ema
                        self._emit_prog(base_done + cur_b, grand_total, ema, conn_lbl, "downloading", part_note)
                        t_last = now
                        b_last = cur_b

                    if done_writing or aborted:
                        break
                f.flush()
        finally:
            if self._cancel_flag or self._pause_flag or state["errors"] or state["range_broken"]:
                self._stop_event.set()
                self._abort_active_network()
            with cond:
                cond.notify_all()
            # Duraklat/İptal anında soketler zaten kesildi; en fazla 0.5 sn bekle, arayüzü hiç kitleme!
            wait_sec = 0.5 if (self._cancel_flag or self._pause_flag) else 5.0
            concurrent.futures.wait(futs, timeout=wait_sec)
            pool.shutdown(wait=False, cancel_futures=True)
            self._cond = None

        if self._cancel_flag:
            return False, 0, "cancelled"
        if self._pause_flag:
            self._emit_prog(base_done + state["written_bytes"], grand_total, 0.0, conn_lbl, "paused", part_note)
            return False, 0, "paused"
        if state["range_broken"]:
            self._stop_event.clear()
            return False, 0, "fallback_1x"
        if state["errors"]:
            return False, 0, state["errors"][0]
        if state["written_bytes"] == file_size:
            os.replace(part_path, final_path)
            return True, file_size, "ok"

        return False, 0, i18n.tr("logs.hf.incomplete_err")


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
                            if t.get("status") in ("downloading", "queued", "pausing", "verifying"):
                                t["status"] = "paused"
                                t["speed_mbps"] = 0.0
                                t["eta"] = i18n.tr("logs.hf.eta_paused")
                            self.tasks[tid] = t
            except Exception:
                pass

    def _save_db(self):
        try:
            HF_DOWNLOADS_DB.parent.mkdir(parents=True, exist_ok=True)
            # İç geçici önbellekleri diske yazma
            clean = {
                tid: {k: v for k, v in t.items() if not k.startswith("_")}
                for tid, t in self.tasks.items()
            }
            tmp = HF_DOWNLOADS_DB.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, HF_DOWNLOADS_DB)
        except Exception:
            pass

    def active_count(self) -> int:
        return sum(1 for t in self.tasks.values() if t.get("status") in ("downloading", "queued", "verifying"))

    def total_speed_mbps(self) -> float:
        return round(sum(float(t.get("speed_mbps") or 0.0) for t in self.tasks.values() if t.get("status") == "downloading"), 2)

    def _protected_part_paths_excluding(self, exclude_tid: str) -> set:
        """Diğer aktif/kuyruktaki/duraklatılmış görevlerin kullandığı .part yollarını döndürür."""
        prot = set()
        for tid, t in self.tasks.items():
            if tid == exclude_tid:
                continue
            if t.get("status") not in ("downloading", "queued", "paused"):
                continue
            tdir = Path(t.get("target_dir") or "")
            for p in (t.get("parts") or []):
                fn = os.path.basename(p.get("rpath") or "")
                if fn:
                    prot.add(os.path.normpath(str(tdir / f"{fn}.part")))
                    prot.add(os.path.normpath(str(tdir / f"{fn}.part.meta.json")))
        return prot

    def enqueue_download(self, repo_id: str, category: str, file_info: dict, custom_target_dir: str = "") -> str:
        if custom_target_dir:
            target_dir = Path(custom_target_dir)
        else:
            quant_sub = file_info.get("subdir") or ""
            target_dir = resolve_download_target_dir(
                category, repo_id, file_info.get("format", ""), quant_subdir=quant_sub, create=False
            )

        # Aynı hedef klasör + aynı parça listesi için çakışan ikinci görev açma (dosya bozulmasını önler!)
        req_parts = file_info.get("parts") or []
        req_sig = (os.path.normpath(str(target_dir)), tuple(sorted(os.path.basename(p.get("rpath") or "") for p in req_parts)))
        for existing_tid, et in self.tasks.items():
            if et.get("status") not in ("downloading", "queued", "paused"):
                continue
            e_sig = (
                os.path.normpath(str(et.get("target_dir") or "")),
                tuple(sorted(os.path.basename(p.get("rpath") or "") for p in (et.get("parts") or []))),
            )
            if e_sig == req_sig and req_parts:
                if et.get("status") == "paused":
                    self.resume_task(existing_tid)
                return existing_tid

        tid = f"dl_{int(time.time() * 1000)}_{len(self.tasks)}"
        task = {
            "task_id": tid,
            "repo_id": repo_id,
            "category": category,
            "display_name": file_info["display_name"],
            "format": file_info.get("format", ""),
            "quant": file_info.get("quant", ""),
            "parts": req_parts,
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
        task["eta"] = i18n.tr("logs.hf.eta_connecting")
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
            t["status"] = "paused"
            t["speed_mbps"] = 0.0
            t["eta"] = i18n.tr("logs.hf.eta_paused")
            self.task_updated.emit(tid, dict(t))
            self._workers[tid].request_pause()
            self.active_count_changed.emit(self.active_count())
        elif t.get("status") == "queued":
            t["status"] = "paused"
            t["eta"] = i18n.tr("logs.hf.eta_paused")
            self._save_db()
            self.task_updated.emit(tid, dict(t))
            self.active_count_changed.emit(self.active_count())

    def resume_task(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        if t.get("status") in ("paused", "error"):
            was_error = (t.get("status") == "error")
            # Eski iş parçacığı hâlâ kapanıyorsa çakışmadan ayrıl, yenisi anında başlasın!
            old_w = self._workers.pop(tid, None)
            if old_w is not None:
                try:
                    old_w.progress.disconnect(self._on_worker_progress)
                    old_w.finished_task.disconnect(self._on_worker_finished)
                except Exception:
                    pass
                old_w.request_pause()
                old_w.wait(800)
                old_w.deleteLater()
            if was_error:
                # Hata sonrası yeniden başlatmada süresi dolmuş imzalı URL önbelleğini temizle
                t.pop("_probe_cache", None)
            t["status"] = "queued"
            t["error"] = ""
            t["eta"] = i18n.tr("logs.hf.eta_connecting")
            self._save_db()
            self.task_updated.emit(tid, dict(t))
            self._pump_queue()

    def cancel_task(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        prot = self._protected_part_paths_excluding(tid)
        if tid in self._workers:
            self._workers[tid]._protected_part_paths = prot
            t["status"] = "cancelled"
            t["speed_mbps"] = 0.0
            t["eta"] = i18n.tr("logs.hf.eta_cancelling")
            self.task_updated.emit(tid, dict(t))
            self._workers[tid].request_cancel()
        else:
            _MultiSegmentDownloadWorker._cleanup_partials(
                Path(t["target_dir"]), t.get("parts") or [], protected_paths=prot
            )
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
            w.wait(1000)
        self._save_db()

    def _on_worker_progress(self, tid: str, info: dict):
        t = self.tasks.get(tid)
        if not t:
            return
        # Kullanıcı az önce Duraklat/İptal bastıysa eski sinyal akışının durumu geri çevirmesini engelle
        if t.get("status") in ("paused", "cancelled") and info.get("status") == "downloading":
            return
        t.update(info)
        self.task_updated.emit(tid, dict(t))

    def _on_worker_finished(self, tid: str, ok: bool, reason: str):
        sender = self.sender()
        cur_w = self._workers.get(tid)
        if cur_w is not None and sender is not None and cur_w is not sender:
            return
        w = self._workers.pop(tid, None)
        if w:
            w.deleteLater()
        t = self.tasks.get(tid)
        if t:
            t["speed_mbps"] = 0.0
            if ok:
                t["status"] = "completed"
                t["pct"] = 100
                t["eta"] = i18n.tr("logs.hf.eta_done")
                self._save_db()
                self.task_updated.emit(tid, dict(t))
                self.download_completed.emit(dict(t))
            elif reason == "paused":
                t["status"] = "paused"
                t["eta"] = i18n.tr("logs.hf.eta_paused")
                self._save_db()
                self.task_updated.emit(tid, dict(t))
            elif reason == "cancelled":
                t["status"] = "cancelled"
                t["eta"] = i18n.tr("logs.hf.eta_cancelled")
                self._save_db()
                self.task_updated.emit(tid, dict(t))
            else:
                t["status"] = "error"
                t["error"] = reason
                t["eta"] = i18n.pick("Hata", "Error")
                self._save_db()
                self.task_updated.emit(tid, dict(t))
        self._pump_queue()
