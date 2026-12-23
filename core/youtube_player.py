"""
Linux AI Studio — Sohbet İçi YouTube Video Akış & Altyazı Çözücü (Reklamsız Native Oynatma)
yt-dlp aracılığıyla seçilen YouTube videosunun doğrudan QtMultimedia (QMediaPlayer) uyumlu
birleşik akış bağlantısını, meta verilerini ve VTT/SRT altyazılarını çözer.
"""
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from core.web_search_engines import DEFAULT_BROWSER_HEADERS, is_safe_public_url


APP_BIN_DIR = Path(os.path.expanduser("~/.config/linux_ai_studio/bin"))
YT_SUB_CACHE_DIR = Path(os.path.expanduser("~/.cache/linux_ai_studio/yt_subs"))
YT_DLP_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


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
    """Sistemde veya uygulamanın kendi bin klasöründe kurulu yt-dlp ikilisini bulur."""
    sys_bin = shutil.which("yt-dlp")
    if sys_bin:
        return sys_bin
    for cand in (
        APP_BIN_DIR / "yt-dlp",
        Path(os.path.expanduser("~/.local/bin/yt-dlp")),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return ""


def install_yt_dlp_binary(timeout: int = 40) -> dict:
    """
    Sistemde yt-dlp yoksa resmi tek-dosya Linux ikilisini (~3 MB)
    ~/.config/linux_ai_studio/bin/yt-dlp konumuna güvenle indirip çalıştırılabilir yapar.
    """
    existing = find_yt_dlp_binary()
    if existing:
        return {"ok": True, "binary": existing, "installed": False}
    try:
        APP_BIN_DIR.mkdir(parents=True, exist_ok=True)
        target = APP_BIN_DIR / "yt-dlp"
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
        # Önce tercih edilen dil kodlarını, sonra prefix eşleşmelerini dene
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
    """QMediaPlayer'ın tek URL ile hem görüntü hem ses çalabileceği en iyi akış seçicisi."""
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
        f"best[height<={h}][ext=mp4][vcodec!=none][acodec!=none]/"
        f"best[height<={h}][vcodec!=none][acodec!=none]/"
        f"best[ext=mp4][vcodec!=none][acodec!=none]/"
        f"18/best"
    )


def resolve_youtube_stream(
    url: str,
    preferred_lang: str = "tr",
    quality: str = "720p",
    fetch_subtitle: bool = True,
    timeout: int = 25,
) -> dict:
    """
    YouTube video URL'sini QMediaPlayer ile sohbet içinde doğrudan oynatılabilir
    birleşik akış bağlantısı + meta veri + canlı altyazı dosyasına çözer.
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
    cmd = [
        ytdlp,
        "--no-playlist",
        "--no-warnings",
        "--dump-single-json",
        "-f", fmt_sel,
        canon_u,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            err_line = (proc.stderr or "").strip().splitlines()[-1:] or ["yt-dlp akışı çözemedi."]
            return {
                "ok": False,
                "video_id": vid,
                "url": canon_u,
                "thumbnail_url": youtube_thumbnail_url(vid),
                "error": err_line[0][:240],
            }

        info = json.loads(proc.stdout)
        stream_url = str(info.get("url") or info.get("manifest_url") or "").strip()
        if not stream_url:
            # Bazı durumlarda requested_formats içinde tekli akış dönebilir
            req_fmts = info.get("requested_formats") or []
            if isinstance(req_fmts, list) and req_fmts:
                stream_url = str(req_fmts[0].get("url") or "").strip()

        if not stream_url:
            return {
                "ok": False,
                "video_id": vid,
                "url": canon_u,
                "title": str(info.get("title") or ""),
                "thumbnail_url": str(info.get("thumbnail") or youtube_thumbnail_url(vid)),
                "error": "Oynatılabilir tekli video akışı bulunamadı.",
            }

        sub_path = ""
        sub_lang = ""
        if fetch_subtitle:
            s_lang, s_ext, s_url = _pick_subtitle_track(info, preferred_lang=preferred_lang)
            if s_url:
                sub_path = _download_subtitle_to_cache(vid, s_lang, s_ext, s_url)
                if sub_path:
                    sub_lang = s_lang

        return {
            "ok": True,
            "video_id": vid,
            "url": canon_u,
            "stream_url": stream_url,
            "title": str(info.get("title") or vid),
            "channel": str(info.get("channel") or info.get("uploader") or ""),
            "duration_sec": float(info.get("duration") or 0.0),
            "height": int(info.get("height") or 0),
            "ext": str(info.get("ext") or "mp4"),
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
            [ytdlp, "--flat-playlist", "--no-warnings", "--dump-json", f"ytsearch{lim}:{q}"],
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
