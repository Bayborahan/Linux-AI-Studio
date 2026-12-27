"""
Linux AI Studio — Sohbet İçi YouTube Video Akış & Altyazı Çözücü (Reklamsız Native Oynatma)
yt-dlp (otomatik güncel ikili + JS runtime desteği) ve yerel 127.0.0.1 Range destekli
akış köprüsüyle QtMultimedia (QMediaPlayer) üzerinden HTTP 403 olmadan reklamsız oynatır.
"""
import http.server
import json
import os
import re
import secrets
import shutil
import socketserver
import stat
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from core.web_search_engines import DEFAULT_BROWSER_HEADERS, is_safe_public_url


APP_BIN_DIR = Path(os.path.expanduser("~/.config/linux_ai_studio/bin"))
YT_SUB_CACHE_DIR = Path(os.path.expanduser("~/.cache/linux_ai_studio/yt_subs"))
YT_DLP_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


# =====================================================================
# 1. YEREL 127.0.0.1 HTTP RANGE AKIŞ KÖPRÜSÜ (QMediaPlayer <-> YouTube)
# =====================================================================

class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _YouTubeStreamProxy:
    """
    QMediaPlayer'ın FFmpeg arka ucu YouTube'un istediği özel HTTP başlıklarını
    (User-Agent / Sec-Fetch-Mode / Cookie) göndermediği için 403 alabilir.
    Bu hafif loopback (127.0.0.1) köprüsü yalnızca aktif uygulama sürecine hizmet eder,
    yt-dlp'nin birebir HTTP başlıklarını ve Range (ileri/geri sarma) isteklerini iletir.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._routes = {}  # token -> {"url": str, "headers": dict, "ext": str, "ts": float}
        self._server = None
        self._port = 0

    def ensure_started(self) -> int:
        with self._lock:
            if self._server is not None and self._port > 0:
                return self._port

            proxy_ref = self

            class _Handler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, fmt, *args):
                    return

                def _resolve_entry(self):
                    clean_path = (self.path or "").split("?", 1)[0].strip("/")
                    parts = clean_path.split("/")
                    if len(parts) < 2 or parts[0] != "yt":
                        return None
                    tok = parts[1].split(".", 1)[0]
                    return proxy_ref._get_route(tok)

                def _serve_embed_page(self):
                    parsed_p = urlparse(self.path or "")
                    parts = [x for x in parsed_p.path.split("/") if x]
                    vid = parts[1] if len(parts) >= 2 else ""
                    if not _YT_ID_RE.match(vid):
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    qs = parse_qs(parsed_p.query)
                    hl = re.sub(r"[^a-zA-Z-]", "", (qs.get("hl") or ["tr"])[0])[:8] or "tr"
                    ap = "1" if (qs.get("autoplay") or ["1"])[0] == "1" else "0"
                    embed_src = (
                        f"https://www.youtube.com/embed/{vid}"
                        f"?autoplay={ap}&rel=0&modestbranding=1&playsinline=1&fs=1"
                        f"&hl={hl}&cc_load_policy=1&iv_load_policy=3"
                    )
                    html = (
                        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                        "<meta name='referrer' content='strict-origin-when-cross-origin'>"
                        "<style>html,body{margin:0;padding:0;width:100%;height:100%;background:#000;overflow:hidden;}"
                        "iframe{border:0;width:100%;height:100%;display:block;}</style></head><body>"
                        f"<iframe src='{embed_src}' "
                        "referrerpolicy='strict-origin-when-cross-origin' "
                        "allow='accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share; fullscreen' "
                        "allowfullscreen></iframe></body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(html)

                def _serve(self, head_only: bool = False):
                    if (self.path or "").startswith("/embed/"):
                        self._serve_embed_page()
                        return
                    entry = self._resolve_entry()
                    if not entry:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return

                    req_hdrs = dict(entry.get("headers") or {})
                    rng = self.headers.get("Range")
                    if rng:
                        req_hdrs["Range"] = rng

                    upstream = None
                    try:
                        upstream = requests.get(
                            entry["url"],
                            headers=req_hdrs,
                            stream=True,
                            timeout=(10, 30),
                            allow_redirects=True,
                        )
                        status = upstream.status_code
                        self.send_response(status)
                        ct = upstream.headers.get("Content-Type") or "video/mp4"
                        self.send_header("Content-Type", ct)
                        self.send_header("Accept-Ranges", upstream.headers.get("Accept-Ranges") or "bytes")
                        if upstream.headers.get("Content-Range"):
                            self.send_header("Content-Range", upstream.headers["Content-Range"])
                        if upstream.headers.get("Content-Length"):
                            self.send_header("Content-Length", upstream.headers["Content-Length"])
                        self.send_header("Connection", "close")
                        self.end_headers()

                        if not head_only and status in (200, 206):
                            for chunk in upstream.iter_content(chunk_size=65536):
                                if not chunk:
                                    continue
                                try:
                                    self.wfile.write(chunk)
                                except (BrokenPipeError, ConnectionResetError, OSError):
                                    break
                    except Exception:
                        try:
                            self.send_response(502)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                        except Exception:
                            pass
                    finally:
                        if upstream is not None:
                            try:
                                upstream.close()
                            except Exception:
                                pass

                def do_HEAD(self):
                    self._serve(head_only=True)

                def do_GET(self):
                    self._serve(head_only=False)

            srv = _ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            self._port = int(srv.server_address[1])
            self._server = srv
            threading.Thread(target=srv.serve_forever, name="las-yt-proxy", daemon=True).start()
            return self._port

    def _get_route(self, token: str):
        with self._lock:
            return self._routes.get(token)

    def register_stream(self, upstream_url: str, headers: dict = None, ext: str = "mp4") -> str:
        port = self.ensure_started()
        tok = secrets.token_urlsafe(12)
        safe_ext = re.sub(r"[^a-zA-Z0-9]", "", ext or "mp4")[:6] or "mp4"
        now = time.monotonic()
        with self._lock:
            # Eski kayıtları temizle (en fazla 24 aktif akış tut)
            if len(self._routes) > 24:
                stale = sorted(self._routes.items(), key=lambda kv: kv[1].get("ts", 0.0))[:8]
                for k, _ in stale:
                    self._routes.pop(k, None)
            self._routes[tok] = {
                "url": upstream_url,
                "headers": dict(headers or {}),
                "ext": safe_ext,
                "ts": now,
            }
        return f"http://127.0.0.1:{port}/yt/{tok}.{safe_ext}"


_LOCAL_STREAM_PROXY = _YouTubeStreamProxy()


def register_local_stream_proxy(upstream_url: str, headers: dict = None, ext: str = "mp4") -> str:
    """Harici video akışını yerel 127.0.0.1 Range destekli oynatma köprüsüne kaydeder."""
    if not upstream_url:
        return ""
    try:
        return _LOCAL_STREAM_PROXY.register_stream(upstream_url, headers=headers, ext=ext)
    except Exception:
        return upstream_url


def build_youtube_embed_url(url_or_id: str, lang: str = "tr", autoplay: bool = True) -> str:
    """
    Resmi YouTube gömülü oynatıcısını Error 153 (Referer eksikliği) olmadan yükleyen
    yerel loopback HTTP kapsayıcı adresini (http://127.0.0.1:<port>/embed/<vid>) döndürür.
    """
    vid = extract_youtube_video_id(url_or_id)
    if not vid:
        return ""
    safe_lang = re.sub(r"[^a-zA-Z-]", "", str(lang or "tr"))[:8] or "tr"
    ap = "1" if autoplay else "0"
    try:
        port = _LOCAL_STREAM_PROXY.ensure_started()
        return f"http://127.0.0.1:{port}/embed/{vid}?hl={safe_lang}&autoplay={ap}"
    except Exception:
        return (
            f"https://www.youtube.com/embed/{vid}"
            f"?autoplay={ap}&rel=0&modestbranding=1&playsinline=1&fs=1&hl={safe_lang}&cc_load_policy=1"
        )


def fetch_youtube_oembed_meta(url_or_id: str, timeout: int = 5) -> dict:
    """Resmi YouTube oEmbed API'si ile video başlığı, kanal adı ve kapak resmini ~150 ms'de getirir."""
    canon = canonical_youtube_url(url_or_id)
    vid = extract_youtube_video_id(canon)
    if not vid:
        return {}
    try:
        r = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": canon, "format": "json"},
            headers=DEFAULT_BROWSER_HEADERS,
            timeout=timeout,
        )
        if r.status_code == 200:
            d = r.json()
            if isinstance(d, dict):
                return {
                    "title": str(d.get("title") or "").strip(),
                    "channel": str(d.get("author_name") or "").strip(),
                    "thumbnail_url": str(d.get("thumbnail_url") or youtube_thumbnail_url(vid)).strip(),
                }
    except Exception:
        pass
    return {}


# =====================================================================
# 2. YOUTUBE URL & YT-DLP YARDIMCILARI
# =====================================================================

def extract_youtube_video_id(url: str) -> str:
    """YouTube watch, youtu.be, shorts, embed veya live bağlantılarından 11 haneli video ID çıkarır."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if _YT_ID_RE.match(raw):
        return raw
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host in ("m.youtube.com", "music.youtube.com", "youtube-nocookie.com"):
            host = "youtube.com"
        if host == "youtu.be":
            cand = parsed.path.strip("/").split("/")[0]
            return cand if _YT_ID_RE.match(cand) else ""
        if host == "youtube.com":
            qs = parse_qs(parsed.query)
            if "v" in qs and qs["v"]:
                cand = qs["v"][0].strip()
                if _YT_ID_RE.match(cand):
                    return cand
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
                cand = parts[1].strip()
                if _YT_ID_RE.match(cand):
                    return cand
    except Exception:
        pass
    return ""


def is_youtube_url(url: str) -> bool:
    return bool(extract_youtube_video_id(url))


def canonical_youtube_url(url_or_id: str) -> str:
    vid = extract_youtube_video_id(url_or_id)
    return f"https://www.youtube.com/watch?v={vid}" if vid else str(url_or_id or "").strip()


def youtube_thumbnail_url(url_or_id: str) -> str:
    vid = extract_youtube_video_id(url_or_id)
    return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else ""


def find_yt_dlp_binary() -> str:
    """
    Önce uygulamanın kendi güncel yt-dlp ikilisini (~/.config/linux_ai_studio/bin/yt-dlp),
    sonra ~/.local/bin/yt-dlp ve sistem PATH'indeki yt-dlp'yi arar.
    """
    for cand in (
        APP_BIN_DIR / "yt-dlp",
        Path(os.path.expanduser("~/.local/bin/yt-dlp")),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    sys_bin = shutil.which("yt-dlp")
    if sys_bin:
        return sys_bin
    return ""


def _find_js_runtime_args() -> list:
    """YouTube'un güncel JS imzalama çözücüsü için sistemdeki deno/node/bun/qjs çalışma zamanını ekler."""
    for rt in ("deno", "node", "bun", "qjs"):
        p = shutil.which(rt)
        if p:
            return ["--js-runtimes", f"{rt}:{p}", "--remote-components", "ejs:github"]
    return []


def install_yt_dlp_binary(timeout: int = 40, force_update: bool = False) -> dict:
    """
    Resmi en güncel tek-dosya Linux yt-dlp ikilisini (~3 MB)
    ~/.config/linux_ai_studio/bin/yt-dlp konumuna güvenle indirir/günceller.
    """
    target = APP_BIN_DIR / "yt-dlp"
    if not force_update and target.is_file() and os.access(str(target), os.X_OK):
        return {"ok": True, "binary": str(target), "installed": False}
    try:
        APP_BIN_DIR.mkdir(parents=True, exist_ok=True)
        tmp = APP_BIN_DIR / "yt-dlp.tmp"
        r = requests.get(
            YT_DLP_RELEASE_URL,
            headers={"User-Agent": "Linux-AI-Studio/2.0"},
            timeout=timeout,
            stream=True,
        )
        r.raise_for_status()
        total = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
                    total += len(chunk)
                    if total > 40 * 1024 * 1024:
                        raise RuntimeError("yt-dlp indirme boyutu beklenenden büyük.")
        if total < 50_000:
            raise RuntimeError("İndirilen yt-dlp dosyası eksik veya bozuk.")
        os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        os.replace(tmp, target)
        return {"ok": True, "binary": str(target), "installed": True, "bytes": total}
    except Exception as exc:
        try:
            tmp_p = APP_BIN_DIR / "yt-dlp.tmp"
            if tmp_p.exists():
                tmp_p.unlink()
        except OSError:
            pass
        return {"ok": False, "error": str(exc)}


def vtt_to_srt(vtt_text: str) -> str:
    """WebVTT altyazı içeriğini mevcut SRT ayrıştırıcıyla %100 uyumlu temiz SRT biçimine çevirir."""
    if not vtt_text:
        return ""
    time_re = re.compile(
        r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
    )
    tag_re = re.compile(r"<[^>]+>")

    cues = []
    cur_start = ""
    cur_end = ""
    cur_lines = []

    def _flush():
        nonlocal cur_start, cur_end, cur_lines
        if cur_start and cur_end and cur_lines:
            txt = "\n".join(cur_lines).strip()
            if txt:
                if cues and cues[-1][2] == txt and cues[-1][1] == cur_start:
                    cues[-1] = (cues[-1][0], cur_end, txt)
                else:
                    cues.append((cur_start, cur_end, txt))
        cur_start = ""
        cur_end = ""
        cur_lines = []

    for raw_ln in vtt_text.replace("\r\n", "\n").splitlines():
        s = raw_ln.strip()
        if not s:
            _flush()
            continue
        up = s.upper()
        if up.startswith(("WEBVTT", "KIND:", "LANGUAGE:", "STYLE", "NOTE")):
            continue
        m = time_re.search(s)
        if m:
            _flush()
            h1 = int(m.group(1) or 0)
            m1, s1, ms1 = int(m.group(2)), int(m.group(3)), int(m.group(4))
            h2 = int(m.group(5) or 0)
            m2, s2, ms2 = int(m.group(6)), int(m.group(7)), int(m.group(8))
            cur_start = f"{h1:02d}:{m1:02d}:{s1:02d},{ms1:03d}"
            cur_end = f"{h2:02d}:{m2:02d}:{s2:02d},{ms2:03d}"
            continue
        if cur_start:
            clean = tag_re.sub("", s).strip()
            clean = (
                clean.replace("&amp;", "&")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
                .replace("&quot;", '"')
                .replace("&#39;", "'")
                .replace("&nbsp;", " ")
            )
            if clean and (not cur_lines or cur_lines[-1] != clean):
                cur_lines.append(clean)

    _flush()
    out = []
    for idx, (st, en, txt) in enumerate(cues, start=1):
        out.append(f"{idx}\n{st} --> {en}\n{txt}\n")
    return "\n".join(out)


def _pick_subtitle_track(info: dict, preferred_lang: str = "tr") -> tuple:
    """yt-dlp JSON çıktısından en uygun (lang, ext, url) altyazı akışını seçer."""
    pref = (preferred_lang or "tr").strip().lower()[:2]
    lang_order = []
    for lg in (pref, f"{pref}-{pref.upper()}", "tr", "en", "en-orig", "en-US"):
        if lg and lg not in lang_order:
            lang_order.append(lg)

    for bucket_name in ("subtitles", "automatic_captions"):
        bucket = info.get(bucket_name) or {}
        if not isinstance(bucket, dict):
            continue
        keys_to_try = list(lang_order)
        for k in bucket.keys():
            kl = str(k).lower()
            if (kl.startswith(pref + "-") or kl.startswith("en-")) and k not in keys_to_try:
                keys_to_try.append(k)
        for lk in keys_to_try:
            tracks = bucket.get(lk)
            if not isinstance(tracks, list):
                continue
            for fmt_pref in ("vtt", "srt"):
                for tr in tracks:
                    if isinstance(tr, dict) and str(tr.get("ext") or "").lower() == fmt_pref and tr.get("url"):
                        return lk, fmt_pref, str(tr["url"])
    return "", "", ""


def _download_subtitle_to_cache(video_id: str, lang: str, ext: str, sub_url: str, timeout: int = 10) -> str:
    """YouTube altyazısını indirip temiz .srt olarak yerel önbelleğe kaydeder."""
    if not sub_url or not is_safe_public_url(sub_url)[0]:
        return ""
    try:
        YT_SUB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        r = requests.get(sub_url, headers=DEFAULT_BROWSER_HEADERS, timeout=timeout)
        if r.status_code != 200 or not r.text:
            return ""
        srt_txt = vtt_to_srt(r.text) if ext.lower() == "vtt" or r.text.lstrip().startswith("WEBVTT") else r.text
        if not srt_txt.strip():
            return ""
        safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", lang or "sub")[:12] or "sub"
        out_path = YT_SUB_CACHE_DIR / f"{video_id}.{safe_lang}.srt"
        out_path.write_text(srt_txt, encoding="utf-8")
        return str(out_path)
    except Exception:
        return ""


def _format_selector_for_quality(quality: str) -> str:
    """QMediaPlayer'ın tek URL ile hem görüntü hem ses çalabileceği en iyi progressive MP4 seçicisi."""
    q = str(quality or "720p").strip().lower()
    if q in ("360", "360p"):
        h = 360
    elif q in ("480", "480p"):
        h = 480
    elif q in ("1080", "1080p"):
        h = 1080
    else:
        h = 720
    return (
        f"best[height<={h}][protocol^=http][protocol!=m3u8_native][ext=mp4][vcodec!=none][acodec!=none]/"
        f"best[height<={h}][ext=mp4][vcodec!=none][acodec!=none]/"
        f"18/best[vcodec!=none][acodec!=none]/best"
    )


def _probe_stream_accessible(stream_url: str, headers: dict, timeout: int = 7) -> tuple:
    """Çözülen video akışının gerçekten HTTP 200/206 döndürdüğünü (403 olmadığını) hızla doğrular."""
    if not stream_url or not stream_url.startswith(("http://", "https://")):
        return False, 0
    try:
        probe_hdrs = dict(headers or {})
        probe_hdrs["Range"] = "bytes=0-2047"
        r = requests.get(stream_url, headers=probe_hdrs, timeout=timeout, stream=True, allow_redirects=True)
        code = int(r.status_code)
        r.close()
        return code in (200, 206), code
    except Exception:
        return False, 0


def _run_ytdlp_dump_json(ytdlp_bin: str, canon_u: str, fmt_sel: str, timeout: int) -> tuple:
    js_args = _find_js_runtime_args()
    cmd = [
        ytdlp_bin,
        "--no-playlist",
        "--no-warnings",
        "--no-update",
        *js_args,
        "--dump-single-json",
        "-f", fmt_sel,
        canon_u,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        err_line = (proc.stderr or "").strip().splitlines()[-1:] or ["yt-dlp akışı çözemedi."]
        return None, err_line[0][:240]
    try:
        return json.loads(proc.stdout), ""
    except Exception as exc:
        return None, str(exc)[:240]


def resolve_youtube_stream(
    url: str,
    preferred_lang: str = "tr",
    quality: str = "720p",
    fetch_subtitle: bool = True,
    probe_stream: bool = True,
    auto_update_on_403: bool = True,
    use_local_proxy: bool = True,
    timeout: int = 25,
) -> dict:
    """
    YouTube video URL'sini QMediaPlayer ile sohbet içinde doğrudan oynatılabilir
    birleşik akış bağlantısı + yerel 127.0.0.1 HTTP köprüsü + canlı altyazı dosyasına çözer.
    Sistemdeki apt yt-dlp eski olduğu için HTTP 403 alırsa en güncel yt-dlp'yi otomatik kurup bir kez yeniden dener.
    """
    raw_u = str(url or "").strip()
    vid = extract_youtube_video_id(raw_u)
    if not vid:
        return {"ok": False, "error": "Geçerli bir YouTube video bağlantısı değil.", "url": raw_u}

    canon_u = canonical_youtube_url(vid)
    ok_u, err_u = is_safe_public_url(canon_u)
    if not ok_u:
        return {"ok": False, "error": err_u, "url": canon_u}

    ytdlp = find_yt_dlp_binary()
    if not ytdlp:
        return {
            "ok": False,
            "missing_ytdlp": True,
            "video_id": vid,
            "url": canon_u,
            "thumbnail_url": youtube_thumbnail_url(vid),
            "error": "Sohbet içinde reklamsız YouTube oynatmak için yt-dlp gerekiyor (~3 MB).",
        }

    fmt_sel = _format_selector_for_quality(quality)
    try:
        info, err_msg = _run_ytdlp_dump_json(ytdlp, canon_u, fmt_sel, timeout=timeout)
        if not info:
            return {
                "ok": False,
                "video_id": vid,
                "url": canon_u,
                "thumbnail_url": youtube_thumbnail_url(vid),
                "error": err_msg,
            }

        def _extract_url_and_headers(d: dict) -> tuple:
            u = str(d.get("url") or d.get("manifest_url") or "").strip()
            hdrs = dict(d.get("http_headers") or {})
            if not u:
                req_fmts = d.get("requested_formats") or []
                if isinstance(req_fmts, list) and req_fmts:
                    u = str(req_fmts[0].get("url") or "").strip()
                    if not hdrs:
                        hdrs = dict(req_fmts[0].get("http_headers") or {})
            return u, hdrs

        stream_url, http_headers = _extract_url_and_headers(info)
        if not stream_url:
            return {
                "ok": False,
                "video_id": vid,
                "url": canon_u,
                "title": str(info.get("title") or ""),
                "thumbnail_url": str(info.get("thumbnail") or youtube_thumbnail_url(vid)),
                "error": "Oynatılabilir tekli video akışı bulunamadı.",
            }

        # Akış 403 dönüyorsa (ör. sistemdeki eski apt yt-dlp yüzünden) güncel yt-dlp'yi indirip 1 kez otomatik yenile!
        if probe_stream:
            ok_probe, status_code = _probe_stream_accessible(stream_url, http_headers)
            if not ok_probe and status_code == 403 and auto_update_on_403:
                app_bin = APP_BIN_DIR / "yt-dlp"
                need_dl = (os.path.abspath(ytdlp) != os.path.abspath(str(app_bin)))
                if not need_dl and app_bin.is_file():
                    try:
                        age_sec = time.time() - app_bin.stat().st_mtime
                        need_dl = age_sec > 86400
                    except OSError:
                        need_dl = True
                if need_dl:
                    upd = install_yt_dlp_binary(timeout=35, force_update=True)
                    if upd.get("ok") and upd.get("binary"):
                        info2, _ = _run_ytdlp_dump_json(upd["binary"], canon_u, fmt_sel, timeout=timeout)
                        if info2:
                            s2, h2 = _extract_url_and_headers(info2)
                            if s2:
                                ok2, status_code = _probe_stream_accessible(s2, h2)
                                if ok2:
                                    info, stream_url, http_headers = info2, s2, h2
                                    ok_probe = True
            if not ok_probe and status_code == 403:
                return {
                    "ok": False,
                    "stale_ytdlp": True,
                    "video_id": vid,
                    "url": canon_u,
                    "title": str(info.get("title") or vid),
                    "thumbnail_url": str(info.get("thumbnail") or youtube_thumbnail_url(vid)),
                    "error": "YouTube akışı HTTP 403 döndürdü (yt-dlp güncellemesi gerekiyor veya video bölgesel/yaş kısıtlı).",
                }

        sub_path = ""
        sub_lang = ""
        if fetch_subtitle:
            s_lang, s_ext, s_url = _pick_subtitle_track(info, preferred_lang=preferred_lang)
            if s_url:
                sub_path = _download_subtitle_to_cache(vid, s_lang, s_ext, s_url)
                if sub_path:
                    sub_lang = s_lang

        ext = str(info.get("ext") or "mp4")
        proto = str(info.get("protocol") or "").lower()
        playback_url = stream_url
        if use_local_proxy and "m3u8" not in proto and stream_url.startswith(("http://", "https://")):
            playback_url = register_local_stream_proxy(stream_url, headers=http_headers, ext=ext)

        return {
            "ok": True,
            "video_id": vid,
            "url": canon_u,
            "stream_url": stream_url,
            "playback_url": playback_url,
            "http_headers": http_headers,
            "title": str(info.get("title") or vid),
            "channel": str(info.get("channel") or info.get("uploader") or ""),
            "duration_sec": float(info.get("duration") or 0.0),
            "height": int(info.get("height") or 0),
            "ext": ext,
            "thumbnail_url": str(info.get("thumbnail") or youtube_thumbnail_url(vid)),
            "subtitle_path": sub_path,
            "subtitle_lang": sub_lang,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "video_id": vid,
            "url": canon_u,
            "thumbnail_url": youtube_thumbnail_url(vid),
            "error": "YouTube akışı çözülürken zaman aşımı oluştu.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "video_id": vid,
            "url": canon_u,
            "thumbnail_url": youtube_thumbnail_url(vid),
            "error": str(exc)[:240],
        }


def search_youtube_with_ytdlp(query: str, max_results: int = 4, timeout: int = 12) -> list:
    """yt-dlp varsa doğrudan YouTube aramasıyla (ytsearchN:) güvenilir video listesi döndürür."""
    q = str(query or "").strip()
    ytdlp = find_yt_dlp_binary()
    if not q or not ytdlp:
        return []
    lim = max(1, min(8, int(max_results or 4)))
    try:
        proc = subprocess.run(
            [ytdlp, "--flat-playlist", "--no-warnings", "--no-update", "--dump-json", f"ytsearch{lim}:{q}"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return []
        out = []
        for ln in (proc.stdout or "").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            vid = str(d.get("id") or "")
            if not _YT_ID_RE.match(vid):
                continue
            dur = int(d.get("duration") or 0)
            dur_s = f"{dur // 60}:{dur % 60:02d}" if dur > 0 else ""
            ch = str(d.get("channel") or d.get("uploader") or "")
            bits = [b for b in (ch, dur_s) if b]
            out.append({
                "title": str(d.get("title") or vid),
                "url": canonical_youtube_url(vid),
                "video_id": vid,
                "channel": ch,
                "duration_sec": dur,
                "thumbnail_url": youtube_thumbnail_url(vid),
                "snippet": " • ".join(bits) if bits else "YouTube",
                "engine": "youtube",
            })
        return out[:lim]
    except Exception:
        return []
