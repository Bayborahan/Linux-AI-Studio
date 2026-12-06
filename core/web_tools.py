"""
Linux AI Studio — Canlı Web Arama, Web Sayfası Okuyucu & Kütüphane Sohbet Araç Şemaları
Yerel dil modeline hem canlı internet erişimi hem de kullanıcının indekslenmiş
Kütüphane (E-Kitap, Müzik, Film, Dizi, Ofis, Font, Resim, Proje, Torrent) arşivine tam hakimiyet kazandırır.
"""
import hashlib
import html
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests

# OpenAI-uyumlu native tool tanımları (ChatView'da Terminal ve Studio araçlarıyla birleştirilir)
LIBRARY_AND_WEB_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_library",
            "description": (
                "Search the user's locally indexed Library across all drives (NTFS/Btrfs/EXT4/etc.): "
                "ebooks, music, movies, series, office docs, images, fonts, projects, and torrents. "
                "Call this whenever the user asks to find, play, open, read, or summarize a local file, book, song, movie, series, font, or document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search keywords (title, artist, author, filename, series name, or topic).",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["", "ebooks", "music", "movies", "series", "office", "images", "fonts", "projects", "torrents"],
                        "description": "Optional category filter (empty = search all categories).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of results (default 12).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_library_item",
            "description": (
                "Extract and read full text/metadata from an indexed E-Book (EPUB/PDF/TXT), Office document "
                "(DOCX/XLSX/PPTX/ODT/CSV), Project folder, or .torrent file so you can summarize, analyze, or report on it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Exact absolute file/folder path returned by search_library.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum characters to extract (default 18000).",
                    },
                },
                "required": ["file_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_library_media",
            "description": (
                "Open and play/preview a local library item directly inside the Chat window "
                "(music with inline/mini player & playlist, movie/series with inline video player + auto subtitle overlay, "
                "font with live typography preview, or image with preview)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Exact absolute file path of the media/font/image to open.",
                    },
                    "media_type": {
                        "type": "string",
                        "enum": ["music", "movies", "series", "fonts", "images"],
                        "description": "Media type to display inline.",
                    },
                    "target_lang": {
                        "type": "string",
                        "description": "Preferred subtitle language for movies/series (e.g. 'tr' or 'en').",
                    },
                    "auto_subtitle": {
                        "type": "boolean",
                        "description": "If true for movies/series, automatically find, extract, or translate subtitles to target_lang.",
                    },
                    "playlist_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of additional audio file paths for AI DJ playlist playback.",
                    },
                },
                "required": ["file_path", "media_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_subtitle",
            "description": (
                "Check, extract embedded MKV subtitle, or auto-translate an existing subtitle file into the user's language "
                "(e.g. 'tr' or 'en') preserving exact timestamps, and save it alongside the movie/episode."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "video_path": {
                        "type": "string",
                        "description": "Absolute path to the local movie or TV episode file.",
                    },
                    "target_lang": {
                        "type": "string",
                        "description": "Target ISO language code (e.g. 'tr', 'en', 'de'). Default: 'tr'.",
                    },
                },
                "required": ["video_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "library_insights",
            "description": (
                "Get overview statistics of indexed library categories, find exact duplicate files (SHA256) to save disk space, "
                "or find the next unwatched episode of a TV series."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["counts", "duplicates", "next_episode"],
                        "description": "Insight type to run.",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional category filter for duplicates.",
                    },
                    "series_name": {
                        "type": "string",
                        "description": "Series name when action='next_episode'.",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the live internet (DuckDuckGo / Wikipedia) for up-to-date information, documentation, "
                "movie/book details, open-source projects, or news. Returns titles, URLs, and snippets."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Web search query.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum results (default 6, max 10).",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Fetch and read the clean text content of a public webpage URL returned by web_search or given by the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Public HTTP/HTTPS URL to read.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum text characters to return (default 10000).",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_deep_research",
            "description": (
                "Perform multi-source deep internet research: searches the web, crawls top public pages in parallel, "
                "and returns clean cited excerpts from multiple sources so you can synthesize an in-depth report with links."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Research topic or question."},
                    "max_sources": {"type": "integer", "description": "Number of sources to crawl (2 to 5, default 4)."},
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_rss_news",
            "description": (
                "Fetch live breaking news, tech feeds (Hacker News, arXiv, Google News), or any custom RSS/Atom feed URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic_or_url": {
                        "type": "string",
                        "description": "Topic keyword (e.g. 'yapay zeka', 'linux', 'hackernews', 'arxiv') or direct RSS/Atom URL.",
                    },
                    "lang": {"type": "string", "description": "Language code ('tr' or 'en'). Default 'tr'."},
                    "limit": {"type": "integer", "description": "Max items (default 10)."},
                },
                "required": ["topic_or_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_youtube_transcript",
            "description": (
                "Extract title, channel, duration, and timestamped transcript ([MM:SS] ...) from a YouTube video URL "
                "so you can summarize lectures, podcasts, or tutorials with clickable timestamps."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "YouTube video URL."},
                    "lang": {"type": "string", "description": "Preferred transcript language ('tr' or 'en')."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_download_file",
            "description": (
                "Download a public file from an HTTP/HTTPS URL safely into the user's Downloads/LinuxAIStudio folder "
                "and return the saved path, size, and SHA256."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public HTTP/HTTPS file URL."},
                    "filename": {"type": "string", "description": "Optional custom filename."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather_and_rates",
            "description": (
                "Get instant real-time public data without API keys: weather forecast ('weather'), "
                "currency exchange rates ('currency'), crypto prices ('crypto'), or GitHub repo stats ('github')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["weather", "currency", "crypto", "github"],
                        "description": "Type of live data to fetch.",
                    },
                    "query": {
                        "type": "string",
                        "description": "City name for weather (e.g. 'Istanbul'), base currency (e.g. 'USD'), coin (e.g. 'bitcoin'), or 'owner/repo' for github.",
                    },
                },
                "required": ["kind", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_user_memory",
            "description": (
                "Save an important long-term fact or preference about the user (e.g., OS/distro, favorite languages, "
                "music/movie taste, response style, ongoing projects) to persistent local memory across all future chats."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Concise fact to remember about the user."},
                    "category": {
                        "type": "string",
                        "enum": ["profile", "preferences", "tech_stack", "projects", "media_taste", "notes"],
                        "description": "Memory category.",
                    },
                },
                "required": ["fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_user_memory",
            "description": "Search or list saved long-term user memories and preferences.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search filter (empty returns recent memories)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python_data_lab",
            "description": (
                "Run analytical Python code (with matplotlib, numpy, csv, json, PIL) in an isolated Data Lab sandbox "
                "to compute exact statistics from CSV/Excel/JSON data and render high-resolution charts inline in Chat. "
                "Save charts into the pre-defined `OUTPUT_DIR` variable (e.g. plt.savefig(os.path.join(OUTPUT_DIR, 'chart.png')))."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python script to execute."},
                    "title": {"type": "string", "description": "Short analysis title displayed on the inline Data Lab card."},
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_system_doctor",
            "description": (
                "Run a fast, safe read-only Linux System Doctor diagnostic snapshot: CPU/GPU temperatures (sensors), "
                "RAM/Swap, disk usage, top resource-hungry processes, recent journalctl errors, and failed systemd services."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "focus": {
                        "type": "string",
                        "enum": ["all", "performance", "thermals", "errors", "disk", "network"],
                        "description": "Diagnostic focus area (default 'all').",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transcribe_media",
            "description": (
                "Transcribe a local video/audio/podcast file (or YouTube URL) into timestamped text ([MM:SS] ...) "
                "using existing subtitles, embedded MKV tracks, yt-dlp, or local Whisper so you can summarize with clickable timestamps."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Absolute local media file path OR YouTube URL."},
                    "lang": {"type": "string", "description": "Preferred language code ('tr' or 'en')."},
                },
                "required": ["source"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_live_artifact",
            "description": (
                "Open or update an interactive live mini-app / artifact (HTML+CSS+JS calculator, game, dashboard, timer, SVG) "
                "in the side-by-side Live Artifact Studio panel next to the chat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short title for the mini-app/artifact."},
                    "kind": {"type": "string", "enum": ["html", "svg", "markdown"], "description": "Artifact type (default 'html')."},
                    "code": {"type": "string", "description": "Complete self-contained HTML/CSS/JS or SVG source code."},
                },
                "required": ["title", "code"],
            },
        },
    },
]

LIBRARY_WEB_TOOL_NAMES = {t["function"]["name"] for t in LIBRARY_AND_WEB_AGENT_TOOLS}


def _is_safe_public_url(url: str) -> tuple:
    """SSRF koruması: yalnızca genel HTTP/HTTPS adreslerine izin verir (localhost / yerel ağları engeller)."""
    try:
        parsed = urlparse((url or "").strip())
        if parsed.scheme not in ("http", "https"):
            return False, "Yalnızca http:// veya https:// adresleri desteklenir."
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            return False, "Yerel ağ adreslerine erişim güvenlik nedeniyle engellendi."
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                ip = ipaddress.ip_address(info[4][0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                    return False, f"Özel/yerel IP adresine erişim engellendi ({ip})."
        except socket.gaierror:
            pass
        return True, ""
    except Exception as e:
        return False, str(e)


def _decode_ddg_href(href: str) -> str:
    h = html.unescape(href or "")
    if "uddg=" in h:
        try:
            qs = parse_qs(urlparse(h).query)
            if qs.get("uddg"):
                return unquote(qs["uddg"][0])
        except Exception:
            pass
    if h.startswith("//"):
        return "https:" + h
    return h


def web_search(query: str, max_results: int = 6, timeout: int = 12) -> dict:
    """
    Canlı internet araması yapar (DuckDuckGo HTML + Wikipedia API yedeği — API anahtarı gerekmez).
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Boş arama sorgusu.", "results": []}
    limit = max(1, min(10, int(max_results or 6)))
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    results = []

    # 1) DuckDuckGo HTML arama
    try:
        r = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": q, "kl": "wt-wt"},
            headers=headers,
            timeout=timeout,
        )
        if r.status_code == 200 and r.text:
            link_pat = re.compile(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
            snip_pat = re.compile(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>', re.DOTALL | re.IGNORECASE)
            links = link_pat.findall(r.text)
            snips = snip_pat.findall(r.text)
            for idx, (href, raw_title) in enumerate(links[:limit]):
                title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
                url = _decode_ddg_href(href)
                snip = html.unescape(re.sub(r"<[^>]+>", "", snips[idx])).strip() if idx < len(snips) else ""
                if title and url.startswith(("http://", "https://")):
                    results.append({"title": title, "url": url, "snippet": snip})
    except Exception:
        pass

    # 2) Yedek: Wikipedia OpenSearch API (DDG geçici yanıt vermezse)
    if not results:
        for lang in ("tr", "en"):
            try:
                rw = requests.get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    params={"action": "opensearch", "search": q, "limit": str(limit), "format": "json"},
                    headers={"User-Agent": "Linux-AI-Studio/1.0"},
                    timeout=8,
                )
                if rw.status_code == 200:
                    data = rw.json()
                    if isinstance(data, list) and len(data) >= 4:
                        for t, d, u in zip(data[1], data[2], data[3]):
                            results.append({"title": t, "url": u, "snippet": d})
                if results:
                    break
            except Exception:
                continue

    return {"ok": True, "query": q, "count": len(results), "results": results[:limit]}


def fetch_webpage(url: str, max_chars: int = 10000, timeout: int = 12) -> dict:
    """Genel bir web sayfasının temiz metnini okur (SSRF korumalı)."""
    ok_u, err_u = _is_safe_public_url(url)
    if not ok_u:
        return {"ok": False, "url": url, "error": err_u}
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"},
            timeout=timeout,
            allow_redirects=True,
        )
        r.raise_for_status()
        raw = r.text[:250000]
        tm = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.DOTALL | re.IGNORECASE)
        title = html.unescape(re.sub(r"\s+", " ", tm.group(1))).strip() if tm else url
        cleaned = re.sub(r"<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
        cleaned = html.unescape(re.sub(r"<[^>]+>", " ", cleaned))
        cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return {"ok": True, "url": r.url, "title": title, "content": cleaned[:max(1000, min(25000, int(max_chars or 10000)))]}
    except Exception as e:
        return {"ok": False, "url": url, "error": str(e)}


def web_deep_research(topic: str, max_sources: int = 4, timeout: int = 12) -> dict:
    """
    Çok kaynaklı derin internet araştırması:
    Arama yapar, en iyi kamuya açık sayfaları paralel okur ve kaynakçalı özet dosya döndürür.
    """
    q = (topic or "").strip()
    if not q:
        return {"ok": False, "error": "Araştırma konusu boş.", "sources": []}
    n_src = max(2, min(5, int(max_sources or 4)))
    sr = web_search(q, max_results=n_src + 2, timeout=timeout)
    candidates = [r for r in (sr.get("results") or []) if r.get("url")][:n_src]
    if not candidates:
        return {"ok": False, "topic": q, "error": "İnternet araması sonuç döndürmedi.", "sources": []}

    def _crawl(item):
        pg = fetch_webpage(item["url"], max_chars=4500, timeout=timeout)
        if pg.get("ok") and pg.get("content"):
            return {
                "title": pg.get("title") or item.get("title", ""),
                "url": pg.get("url") or item["url"],
                "snippet": item.get("snippet", ""),
                "excerpt": pg["content"][:3800],
            }
        return {
            "title": item.get("title", ""),
            "url": item["url"],
            "snippet": item.get("snippet", ""),
            "excerpt": item.get("snippet", ""),
        }

    with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as ex:
        sources = list(ex.map(_crawl, candidates))

    return {"ok": True, "topic": q, "source_count": len(sources), "sources": sources}


def fetch_rss_news(topic_or_url: str, lang: str = "tr", limit: int = 10, timeout: int = 12) -> dict:
    """Canlı RSS/Atom haberleri (Google News, Hacker News, arXiv veya özel RSS URL) çeker."""
    raw_in = (topic_or_url or "").strip()
    if not raw_in:
        return {"ok": False, "error": "Konu veya RSS adresi boş.", "items": []}
    lim = max(1, min(20, int(limit or 10)))
    low = raw_in.lower()
    if raw_in.startswith(("http://", "https://")):
        ok_u, err_u = _is_safe_public_url(raw_in)
        if not ok_u:
            return {"ok": False, "error": err_u, "items": []}
        feed_url = raw_in
    elif low in ("hn", "hackernews", "hacker news"):
        feed_url = "https://hnrss.org/frontpage"
    elif low.startswith("arxiv"):
        cat = low.split(":", 1)[1].strip() if ":" in low else "cs.AI"
        feed_url = f"https://rss.arxiv.org/rss/{quote_plus(cat)}"
    else:
        lg = (lang or "tr").lower()
        if lg.startswith("tr"):
            feed_url = f"https://news.google.com/rss/search?q={quote_plus(raw_in)}&hl=tr&gl=TR&ceid=TR:tr"
        else:
            feed_url = f"https://news.google.com/rss/search?q={quote_plus(raw_in)}&hl=en-US&gl=US&ceid=US:en"

    try:
        r = requests.get(
            feed_url,
            headers={"User-Agent": "Linux-AI-Studio/1.0 (+RSS)"},
            timeout=timeout,
        )
        r.raise_for_status()
        root = ET.fromstring(r.content)
        items = []
        # RSS <item> veya Atom <entry>
        for el in root.iter():
            tag = el.tag.split("}")[-1].lower()
            if tag not in ("item", "entry"):
                continue
            title = ""
            link = ""
            pub = ""
            desc = ""
            for ch in el:
                ct = ch.tag.split("}")[-1].lower()
                if ct == "title" and (ch.text or "").strip():
                    title = html.unescape(ch.text.strip())
                elif ct == "link":
                    href = ch.attrib.get("href", "").strip()
                    link = href or (ch.text or "").strip()
                elif ct in ("pubdate", "published", "updated") and (ch.text or "").strip():
                    pub = ch.text.strip()[:32]
                elif ct in ("description", "summary") and (ch.text or "").strip():
                    desc = html.unescape(re.sub(r"<[^>]+>", " ", ch.text)).strip()
                    desc = re.sub(r"\s+", " ", desc)[:240]
            if title:
                items.append({"title": title, "url": link, "published": pub, "summary": desc})
            if len(items) >= lim:
                break
        return {"ok": True, "feed_url": feed_url, "count": len(items), "items": items}
    except Exception as e:
        return {"ok": False, "feed_url": feed_url, "error": str(e), "items": []}


def _vtt_or_srt_to_timestamped_lines(raw_text: str, max_chars: int = 24000) -> str:
    """VTT/SRT altyazı metnini tekrarları temizleyerek [MM:SS] zaman damgalı satırlara dönüştürür."""
    time_re = re.compile(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,]\d{3}\s*-->\s*(?:(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})")
    lines_out = []
    cur_ts = ""
    last_clean = ""
    total_len = 0
    for ln in (raw_text or "").splitlines():
        s = ln.strip()
        if not s or s.upper().startswith(("WEBVTT", "KIND:", "LANGUAGE:")) or s.isdigit():
            continue
        tm = time_re.search(s)
        if tm:
            hh = int(tm.group(1) or 0)
            mm = int(tm.group(2) or 0) + hh * 60
            ss = int(tm.group(3) or 0)
            cur_ts = f"[{mm:02d}:{ss:02d}]"
            continue
        clean = html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        clean = re.sub(r"\s+", " ", clean)
        if not clean or clean == last_clean:
            continue
        last_clean = clean
        entry = f"{cur_ts} {clean}" if cur_ts else clean
        lines_out.append(entry)
        total_len += len(entry) + 1
        if total_len >= max_chars:
            break
    return "\n".join(lines_out)


def fetch_youtube_transcript(url: str, lang: str = "tr", max_chars: int = 24000) -> dict:
    """YouTube videosunun meta verilerini ve [MM:SS] zaman damgalı metin dökümünü yt-dlp ile çıkarır."""
    u = (url or "").strip()
    ok_u, err_u = _is_safe_public_url(u)
    if not ok_u:
        return {"ok": False, "error": err_u}
    if not shutil.which("yt-dlp"):
        return {"ok": False, "error": "yt-dlp sistemde bulunamadı. Kurmak için: sudo apt install yt-dlp veya pip install yt-dlp"}

    tlang = (lang or "tr").strip().lower()
    sub_langs = f"{tlang},en,tr" if tlang not in ("tr", "en") else ("tr,en" if tlang == "tr" else "en,tr")
    try:
        with tempfile.TemporaryDirectory(prefix="las_yt_") as td:
            out_tpl = os.path.join(td, "vid.%(ext)s")
            cmd = [
                "yt-dlp",
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs", sub_langs,
                "--sub-format", "vtt/srt/best",
                "--print", "%(title)s|||%(channel)s|||%(duration)s",
                "-o", out_tpl,
                u,
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
            title, channel, dur_str = "", "", "0"
            for ln in (r.stdout or "").splitlines():
                if "|||" in ln:
                    parts = ln.split("|||")
                    title = parts[0].strip()
                    channel = parts[1].strip() if len(parts) > 1 else ""
                    dur_str = parts[2].strip() if len(parts) > 2 else "0"
                    break
            sub_files = sorted(
                Path(td).glob("vid*.vtt"),
                key=lambda p: (f".{tlang}." not in p.name.lower(), p.name),
            ) or sorted(Path(td).glob("vid*.srt"))
            if not sub_files:
                return {
                    "ok": False,
                    "title": title,
                    "channel": channel,
                    "url": u,
                    "error": "Bu YouTube videosu için erişilebilir altyazı/döküm bulunamadı.",
                }
            raw_sub = sub_files[0].read_text(encoding="utf-8", errors="ignore")
            transcript = _vtt_or_srt_to_timestamped_lines(raw_sub, max_chars=max_chars)
            return {
                "ok": True,
                "url": u,
                "title": title or u,
                "channel": channel,
                "duration_sec": float(dur_str) if dur_str.replace(".", "", 1).isdigit() else 0.0,
                "subtitle_file": sub_files[0].name,
                "transcript": transcript,
            }
    except Exception as e:
        return {"ok": False, "url": u, "error": str(e)}


def web_download_file(url: str, filename: str = "", save_dir: str = "", max_mb: int = 150, timeout: int = 30) -> dict:
    """SSRF korumalı kamuya açık dosya indirici (Downloads/LinuxAIStudio içine güvenle kaydeder)."""
    ok_u, err_u = _is_safe_public_url(url)
    if not ok_u:
        return {"ok": False, "url": url, "error": err_u}
    target_dir = Path(save_dir) if save_dir else (Path(os.path.expanduser("~")) / "Downloads" / "LinuxAIStudio")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        target_dir = Path(tempfile.gettempdir()) / "LinuxAIStudio_Downloads"
        target_dir.mkdir(parents=True, exist_ok=True)

    raw_name = (filename or os.path.basename(urlparse(url).path) or f"download_{int(os.getpid())}.bin").strip()
    safe_name = re.sub(r"[^\w.\-]+", "_", os.path.basename(raw_name)).strip("._") or "downloaded_file.bin"
    dst = target_dir / safe_name
    max_bytes = max(1, int(max_mb)) * 1024 * 1024

    try:
        with requests.get(
            url,
            headers={"User-Agent": "Linux-AI-Studio/1.0"},
            stream=True,
            timeout=timeout,
            allow_redirects=True,
        ) as r:
            r.raise_for_status()
            ok_final, err_final = _is_safe_public_url(r.url)
            if not ok_final:
                return {"ok": False, "url": url, "error": err_final}
            h = hashlib.sha256()
            written = 0
            with open(dst, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        f.close()
                        dst.unlink(missing_ok=True)
                        return {"ok": False, "url": url, "error": f"Dosya {max_mb} MB güvenlik sınırını aştı."}
                    f.write(chunk)
                    h.update(chunk)
        return {
            "ok": True,
            "url": url,
            "saved_path": str(dst),
            "size_bytes": written,
            "sha256": h.hexdigest(),
        }
    except Exception as e:
        return {"ok": False, "url": url, "error": str(e)}


def get_weather_and_rates(kind: str, query: str, timeout: int = 10) -> dict:
    """API anahtarsız anlık hava durumu, döviz kuru, kripto veya GitHub repo verisi getirir."""
    k = (kind or "").strip().lower()
    q = (query or "").strip()
    headers = {"User-Agent": "Linux-AI-Studio/1.0"}
    try:
        if k == "weather":
            city = q or "Istanbul"
            r = requests.get(f"https://wttr.in/{quote_plus(city)}?format=j1", headers=headers, timeout=timeout)
            r.raise_for_status()
            data = r.json()
            cur = (data.get("current_condition") or [{}])[0]
            desc = ((cur.get("weatherDesc") or [{}])[0]).get("value", "")
            return {
                "ok": True,
                "kind": "weather",
                "city": city,
                "temp_c": cur.get("temp_C", ""),
                "feels_like_c": cur.get("FeelsLikeC", ""),
                "humidity": cur.get("humidity", ""),
                "wind_kmph": cur.get("windspeedKmph", ""),
                "condition": desc,
            }
        if k == "currency":
            base = (q or "USD").upper()[:5]
            r = requests.get(f"https://open.er-api.com/v6/latest/{quote_plus(base)}", headers=headers, timeout=timeout)
            r.raise_for_status()
            data = r.json()
            rates = data.get("rates") or {}
            pick = {c: rates[c] for c in ("TRY", "USD", "EUR", "GBP", "JPY", "CHF", "CAD") if c in rates}
            return {"ok": True, "kind": "currency", "base": base, "updated": data.get("time_last_update_utc", ""), "rates": pick}
        if k == "crypto":
            coin = (q or "bitcoin").lower().replace(" ", "-")
            r = requests.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": coin, "vs_currencies": "usd,try,eur", "include_24hr_change": "true"},
                headers=headers,
                timeout=timeout,
            )
            r.raise_for_status()
            return {"ok": True, "kind": "crypto", "query": coin, "prices": r.json()}
        if k == "github":
            repo = q.strip("/")
            if "/" not in repo:
                return {"ok": False, "error": "GitHub sorgusu 'sahip/repo' biçiminde olmalı (örn: ggerganov/llama.cpp)."}
            r = requests.get(f"https://api.github.com/repos/{repo}", headers=headers, timeout=timeout)
            r.raise_for_status()
            d = r.json()
            return {
                "ok": True,
                "kind": "github",
                "repo": d.get("full_name", repo),
                "description": d.get("description", ""),
                "stars": d.get("stargazers_count", 0),
                "forks": d.get("forks_count", 0),
                "open_issues": d.get("open_issues_count", 0),
                "language": d.get("language", ""),
                "updated_at": d.get("pushed_at", ""),
                "url": d.get("html_url", ""),
            }
        return {"ok": False, "error": f"Desteklenmeyen kind: {k}"}
    except Exception as e:
        return {"ok": False, "kind": k, "query": q, "error": str(e)}


def parse_fallback_lib_web_requests(text: str) -> list:
    """
    Native tool_calls üretmeyen küçük yerel modellerin (ör. Gemma-4 / Qwen) metin içinde
    ```json {"tool_name": "search_library", ...} ``` veya `<tool_call>web_search{...}</tool_call>`
    biçiminde yazdığı Kütüphane ve Web araç çağrılarını yakalar.
    """
    if not text:
        return []
    from core.studio_orchestrator import _extract_balanced_brace_block, _try_parse_json_relaxed

    found = []
    seen = set()

    def _collect(name: str, args: dict):
        fn = (name or "").strip().lower()
        if fn not in LIBRARY_WEB_TOOL_NAMES or not isinstance(args, dict):
            return
        sig = (fn, str(sorted(args.items())))
        if sig in seen:
            return
        seen.add(sig)
        found.append({"tool_name": fn, "args": args})

    def _from_obj(obj):
        if isinstance(obj, list):
            for it in obj:
                _from_obj(it)
            return
        if not isinstance(obj, dict):
            return
        fn_block = obj.get("function") if isinstance(obj.get("function"), dict) else None
        raw_name = (
            obj.get("tool_name")
            or obj.get("name")
            or obj.get("tool")
            or obj.get("action")
            or (fn_block.get("name") if fn_block else "")
            or ""
        )
        fn = str(raw_name).strip().lower()
        if fn not in LIBRARY_WEB_TOOL_NAMES:
            return
        raw_args = None
        for k in ("params", "arguments", "parameters", "args", "input"):
            if k in obj and obj[k] is not None:
                raw_args = obj[k]
                break
        if raw_args is None and fn_block:
            for k in ("arguments", "parameters", "params"):
                if k in fn_block and fn_block[k] is not None:
                    raw_args = fn_block[k]
                    break
        if isinstance(raw_args, str):
            raw_args = _try_parse_json_relaxed(raw_args) or {}
        if not isinstance(raw_args, dict):
            skip = {"tool_name", "name", "tool", "action", "function", "type", "id"}
            raw_args = {k: v for k, v in obj.items() if k not in skip}
        _collect(fn, raw_args)

    # 1) <tool_call>fn_name{...}</tool_call> veya <tool_call>{...}</tool_call>
    for m in re.finditer(r"<tool_call>\s*(?:([a-zA-Z0-9_.-]+)\s*)?(\{.*?\})\s*</tool_call>", text, flags=re.DOTALL | re.IGNORECASE):
        tname = (m.group(1) or "").strip()
        if ":" in tname:
            tname = tname.rsplit(":", 1)[-1]
        obj = _try_parse_json_relaxed(m.group(2))
        if tname and isinstance(obj, dict) and tname.lower() in LIBRARY_WEB_TOOL_NAMES:
            _collect(tname, obj)
        elif obj is not None:
            _from_obj(obj)

    # 2) ```json ... ``` blokları
    for m in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE):
        obj = _try_parse_json_relaxed(m.group(1))
        if obj is not None:
            _from_obj(obj)

    # 3) Çitsiz düz JSON nesneleri
    if not found:
        names_alt = "|".join(sorted(LIBRARY_WEB_TOOL_NAMES))
        for m in re.finditer(rf'\{{\s*"(?:tool_name|name|tool|action)"\s*:\s*"(?:{names_alt})"', text, flags=re.IGNORECASE):
            blk = _extract_balanced_brace_block(text, m.start())
            if blk:
                obj = _try_parse_json_relaxed(blk)
                if obj is not None:
                    _from_obj(obj)

    return found
