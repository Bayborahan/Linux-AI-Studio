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
import zipfile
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
                "ebooks, music, movies, series, office docs, images, fonts, projects, torrents, and general disks/files ('files'). "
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
                        "enum": ["", "ebooks", "music", "movies", "series", "office", "images", "fonts", "projects", "torrents", "files"],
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
                "Check, extract embedded MKV subtitle, or REALLY auto-translate an existing subtitle file into the user's language "
                "(e.g. 'tr' or 'en') using Google Translate POST + Local LLM fallback while preserving exact timestamps and verifying "
                "that lines were genuinely translated. Set force_retranslate=true to fix an untranslated/mislabeled .tr.srt file."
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
                    "force_retranslate": {
                        "type": "boolean",
                        "description": "If true, ignore existing target-language subtitle and re-translate cleanly from source.",
                    },
                    "backend": {
                        "type": "string",
                        "enum": ["auto", "google", "llm"],
                        "description": "Translation backend ('auto' tries Google POST then active Local LLM; 'llm' translates 100% offline with local LLM).",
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
                "Multi-engine parallel live internet search (Google, Brave Search, DuckDuckGo HTML/Lite, SearXNG, Wikipedia) "
                "with consensus ranking and automatic rich content excerpts from top results. "
                "Use category='web' for general search, 'subtitles' for movie/TV subtitles (turkcealtyazi, OpenSubtitles, SubDL, Subsource), "
                "'forums' for Reddit/HackerNews/StackOverflow/Linux/TR forums, "
                "'images' for Openverse/Wikimedia/SearXNG images, 'videos' for YouTube/SearXNG videos, "
                "'books' for Open Library/Project Gutenberg/Internet Archive/arXiv books & papers, "
                "or 'torrents' for Internet Archive/Academic Torrents/FOSS/SearXNG open torrent & magnet files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query.",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["web", "subtitles", "forums", "images", "videos", "books", "torrents"],
                        "description": "Search vertical (default 'web').",
                    },
                    "engine": {
                        "type": "string",
                        "enum": ["auto", "google", "brave", "duckduckgo", "searxng", "wikipedia"],
                        "description": "Preferred engine when category='web' (default 'auto' runs Google + Brave + DuckDuckGo in parallel).",
                    },
                    "lang": {
                        "type": "string",
                        "description": "Preferred language ('tr' or 'en', default 'tr').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum results (default 8, max 15).",
                    },
                    "enrich_top": {
                        "type": "integer",
                        "description": "Number of top results (0-3) to auto-fetch clean page excerpts & download links in parallel (default 2 for web/subtitles).",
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
            "description": (
                "Fetch and read the clean article text of a public webpage URL returned by web_search or fetch_rss_news. "
                "Automatically resolves Google News wrapper URLs (news.google.com/rss/articles/...) to the real publisher page "
                "and extracts clean article text (JSON-LD articleBody / <article>). Pass title_hint when reading a news headline."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Public HTTP/HTTPS URL to read.",
                    },
                    "title_hint": {
                        "type": "string",
                        "description": "Optional article headline (strongly recommended for Google News links so the real publisher article is resolved accurately).",
                    },
                    "source_domain": {
                        "type": "string",
                        "description": "Optional publisher domain/URL (e.g. from RSS source_url).",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum text characters to return (default 12000).",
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
                "Perform multi-source deep internet research: searches across Google/Brave/DuckDuckGo/SearXNG, crawls top public pages in parallel, "
                "AND also finds relevant YouTube videos (displayed as playable inline video cards in Chat) so you can synthesize an in-depth cited report."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Research topic or question."},
                    "max_sources": {"type": "integer", "description": "Number of article sources to crawl (2 to 5, default 4)."},
                    "include_videos": {"type": "boolean", "description": "Also attach relevant playable YouTube videos (default true)."},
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
                "Fetch live breaking news & tech feeds with real publisher URLs: supports topics ('teknoloji', 'yapay zeka', 'linux', 'gündem'), "
                "direct clean feeds ('webtekno', 'technopat', 'shiftdelete', 'bbc', 'phoronix', 'arstechnica', 'hackernews', 'arxiv', 'reddit:linux'), "
                "Google News, or any custom RSS/Atom URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic_or_url": {
                        "type": "string",
                        "description": "Topic keyword (e.g. 'teknoloji', 'yapay zeka', 'linux', 'webtekno', 'hackernews', 'arxiv') or direct RSS/Atom URL.",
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
            "name": "play_youtube_video",
            "description": (
                "Open and play a YouTube video directly inside the Chat window using the built-in ad-free native video player "
                "(with fullscreen mode and live subtitles). Pass either a YouTube `url` OR a search `query` to find and play the top matching video."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "YouTube video URL (youtube.com/watch?v=... or youtu.be/...)."},
                    "query": {"type": "string", "description": "Optional search query if URL is not yet known; finds and plays the best YouTube match."},
                    "title": {"type": "string", "description": "Optional display title for the video."},
                    "target_lang": {"type": "string", "description": "Preferred live subtitle language ('tr' or 'en', default 'tr')."},
                    "quality": {"type": "string", "enum": ["360p", "480p", "720p"], "description": "Video quality (default '720p')."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_download_file",
            "description": (
                "Download a public file (e.g. subtitle .srt/.zip, document, archive) from an HTTP/HTTPS URL safely into "
                "Downloads/LinuxAIStudio or directly into a user's movie/library folder (save_dir / target_video_path). "
                "Automatically extracts .srt/.vtt subtitles from downloaded .zip files when extract_subtitles=true."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public HTTP/HTTPS file URL."},
                    "filename": {"type": "string", "description": "Optional custom filename."},
                    "save_dir": {
                        "type": "string",
                        "description": "Optional destination directory inside the user's home or indexed library folders (e.g. a movie folder).",
                    },
                    "target_video_path": {
                        "type": "string",
                        "description": "Optional local movie/episode path; saves/extracts downloaded subtitle directly alongside this video named <video>.<lang>.srt.",
                    },
                    "target_lang": {
                        "type": "string",
                        "description": "Subtitle language suffix when target_video_path is set (default 'tr').",
                    },
                    "extract_subtitles": {
                        "type": "boolean",
                        "description": "If true (default) and downloaded file is a .zip archive containing .srt/.vtt files, extract them into save_dir.",
                    },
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
            "name": "wayback_lookup",
            "description": (
                "Wayback Machine Time Machine (web.archive.org): search historical archived snapshots of a defunct, "
                "deleted, or older webpage by URL and optional year/date range (e.g., year_from='2010', year_to='2015', "
                "or target_date='2012-06-01'), and read the clean archived article text from that date."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Website or page URL to look up in Wayback Machine."},
                    "year_from": {"type": "string", "description": "Optional start year or YYYYMMDD (e.g. '2010')."},
                    "year_to": {"type": "string", "description": "Optional end year or YYYYMMDD (e.g. '2015')."},
                    "target_date": {"type": "string", "description": "Optional exact/target date to find the closest snapshot (e.g. '2012-05-15' or '2008')."},
                    "read_snapshot": {"type": "boolean", "description": "If true (default), fetch and extract clean text of the selected historical snapshot."},
                    "max_snapshots": {"type": "integer", "description": "Max historical snapshots to list (default 8, max 20)."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "internet_archive_search",
            "description": (
                "Search Internet Archive (archive.org) open collections for public-domain books/magazines ('texts'), "
                "historic/open software & Linux ISOs ('software'), audio ('audio'), classic/open movies ('movies'), "
                "images ('image'), or open datasets ('data'), with optional year range, official .torrent links, and direct file URLs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query for Internet Archive collections."},
                    "mediatype": {
                        "type": "string",
                        "enum": ["all", "texts", "software", "audio", "movies", "image", "data", "web"],
                        "description": "Filter by Archive.org media type (default 'all').",
                    },
                    "year_from": {"type": "string", "description": "Optional start year (e.g. '1990')."},
                    "year_to": {"type": "string", "description": "Optional end year (e.g. '2010')."},
                    "include_files": {"type": "boolean", "description": "If true, also fetch direct downloadable file lists (PDF/EPUB/ISO/MP3/.torrent) for top results."},
                    "limit": {"type": "integer", "description": "Max results (default 8, max 15)."},
                },
                "required": ["query"],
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

from core.file_manager_tools import FILE_MANAGER_AGENT_TOOLS

LIBRARY_AND_WEB_AGENT_TOOLS.extend(FILE_MANAGER_AGENT_TOOLS)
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


def web_search(
    query: str,
    max_results: int = 8,
    timeout: int = 12,
    category: str = "web",
    engine: str = "auto",
    lang: str = "tr",
    use_cache: bool = True,
    enrich_top: int = None,
) -> dict:
    """
    Çok-motorlu paralel canlı internet araması ve dikey uzman aramaları (10 dk oturum önbellekli):
      - category='web'       : Google + Brave + DuckDuckGo (HTML/Lite) + SearXNG + Wikipedia (konsensüs sıralı + üst sonuç zenginleştirme)
      - category='subtitles' : Türkçe/global film & dizi altyazı araması (turkcealtyazi, OpenSubtitles, SubDL, Subsource, Podnapisi)
      - category='forums'    : Reddit, Hacker News, StackOverflow, Linux/TR forumları
      - category='images'    : Openverse, Wikimedia Commons, SearXNG görsel araması
      - category='videos'    : SearXNG video, YouTube video araması
      - category='books'     : Open Library, Project Gutenberg, Internet Archive, arXiv
      - category='torrents'  : Internet Archive .torrent, Academic Torrents, FOSS & SearXNG files
    """
    from core.web_search_engines import search_internet_vertical, web_cache_get, web_cache_set

    cat_l = (category or "web").strip().lower()
    if enrich_top is None:
        eff_enrich = 2 if cat_l in ("web", "subtitles", "subtitle", "altyazi", "altyazı", "srt") else 0
    else:
        eff_enrich = max(0, min(3, int(enrich_top)))

    q_norm = (query or "").strip().lower()
    ck = f"search::{cat_l}::{(engine or 'auto').lower()}::{(lang or 'tr').lower()}::{max_results}::{eff_enrich}::{q_norm}"
    if use_cache and q_norm:
        cached = web_cache_get(ck)
        if cached:
            cached["from_cache"] = True
            return cached

    res = search_internet_vertical(
        query=query,
        category=category,
        max_results=max_results,
        lang=lang,
        engine=engine,
        timeout=timeout,
    )

    # Üst N sonucun temiz makale özetini + indirme bağlantılarını paralel çek (LLM'e çok daha zengin bağlam verir)
    if eff_enrich > 0 and res.get("ok") and res.get("results"):
        top_items = [it for it in res["results"][:eff_enrich] if it.get("url")]

        def _enrich_one(it):
            try:
                pg = fetch_webpage(
                    it["url"],
                    max_chars=1800,
                    timeout=min(6, timeout),
                    title_hint=str(it.get("title") or ""),
                    use_cache=use_cache,
                    include_links=True,
                )
                if pg.get("ok"):
                    excerpt = str(pg.get("content") or "").strip()
                    if len(excerpt) >= 120:
                        it["page_excerpt"] = excerpt[:1600]
                    dl_links = [lk for lk in (pg.get("links") or []) if lk.get("is_download")][:6]
                    if dl_links:
                        it["download_links"] = dl_links
            except Exception:
                pass

        if top_items:
            with ThreadPoolExecutor(max_workers=len(top_items)) as ex:
                list(ex.map(_enrich_one, top_items))

    if use_cache and q_norm and res.get("ok") and res.get("count", 0) > 0:
        web_cache_set(ck, res)
    return res


def fetch_webpage(
    url: str,
    max_chars: int = 12000,
    timeout: int = 12,
    title_hint: str = "",
    source_domain: str = "",
    use_cache: bool = True,
    include_links: bool = True,
) -> dict:
    """
    Genel bir web sayfasının temiz makale metnini ve önemli/indirilebilir bağlantılarını okur (SSRF korumalı):
      - Oturum içi 10 dakikalık önbellek & alan adı bazlı nazik hız sınırı uygular.
      - Google News aracı linklerini (news.google.com/rss/articles/...) otomatik olarak gerçek yayıncı adresine çözer.
      - JSON-LD articleBody / <article> / <main> öncelikli temiz içerik + indirme/sayfa bağlantıları çıkarır.
      - Geçici 403/429/503 veya erişim engeli durumunda Internet Archive Wayback Machine açık arşiv yedeğini
        ve başlık ipucu varsa açık alternatif kaynağı otomatik dener.
    """
    from core.web_search_engines import (
        DEFAULT_BROWSER_HEADERS,
        extract_clean_article,
        extract_page_links,
        fetch_wayback_snapshot_url,
        polite_domain_wait,
        resolve_google_news_url,
        web_cache_get,
        web_cache_set,
    )

    target_url = (url or "").strip()
    ok_u, err_u = _is_safe_public_url(target_url)
    if not ok_u:
        return {"ok": False, "url": target_url, "error": err_u}

    lim = max(1000, min(25000, int(max_chars or 12000)))
    cache_key = f"page::{target_url}::{lim}"
    if use_cache:
        cached = web_cache_get(cache_key)
        if cached:
            cached["from_cache"] = True
            return cached

    # Google News sarmalayıcı linki ise önce gerçek yayıncı adresini çöz
    resolved_from_gn = False
    if "news.google.com" in (urlparse(target_url).hostname or "").lower():
        real_u = resolve_google_news_url(
            target_url,
            title=title_hint,
            source_domain=source_domain,
            timeout=timeout,
        )
        if real_u:
            ok_r, _ = _is_safe_public_url(real_u)
            if ok_r:
                target_url = real_u
                resolved_from_gn = True

    def _try_wayback(orig_u: str):
        snap_u = fetch_wayback_snapshot_url(orig_u, timeout=min(8, timeout))
        if not snap_u or not _is_safe_public_url(snap_u)[0]:
            return None
        try:
            polite_domain_wait(snap_u)
            rw = requests.get(snap_u, headers=DEFAULT_BROWSER_HEADERS, timeout=timeout, allow_redirects=True)
            rw.raise_for_status()
            tw, cw = extract_clean_article(rw.text, url=orig_u, max_chars=lim)
            if cw and len(cw) >= 120:
                return {
                    "ok": True,
                    "url": orig_u,
                    "archive_url": snap_u,
                    "via_wayback": True,
                    "resolved_from_google_news": resolved_from_gn,
                    "title": tw,
                    "content": cw,
                }
        except Exception:
            return None
        return None

    try:
        polite_domain_wait(target_url)
        r = requests.get(
            target_url,
            headers=DEFAULT_BROWSER_HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
        r.raise_for_status()
        final_url = str(getattr(r, "url", "") or target_url)
        if final_url != target_url:
            ok_f, err_f = _is_safe_public_url(final_url)
            if not ok_f:
                return {"ok": False, "url": target_url, "error": err_f}

        title, content = extract_clean_article(r.text, url=final_url, max_chars=lim)
        page_links = extract_page_links(r.text, base_url=final_url, max_links=18) if include_links else []

        # Hâlâ Google News kabuğu veya çok kısa JS duvarı döndüyse başlık/Wayback yedeklerini dene
        if (
            len(content) < 120
            or "news.google.com" in final_url.lower()
            or title.lower() in ("google news", "google haberler")
        ):
            if title_hint and not resolved_from_gn:
                alt_u = resolve_google_news_url("", title=title_hint, source_domain=source_domain, timeout=timeout)
                if alt_u and alt_u != final_url and _is_safe_public_url(alt_u)[0]:
                    polite_domain_wait(alt_u)
                    r2 = requests.get(alt_u, headers=DEFAULT_BROWSER_HEADERS, timeout=timeout, allow_redirects=True)
                    if r2.status_code == 200 and r2.text:
                        t2, c2 = extract_clean_article(r2.text, url=str(getattr(r2, "url", "") or alt_u), max_chars=lim)
                        if len(c2) > len(content):
                            title, content, final_url = t2, c2, str(getattr(r2, "url", "") or alt_u)
                            if include_links:
                                page_links = extract_page_links(r2.text, base_url=final_url, max_links=18)
                            resolved_from_gn = True
            if len(content) < 120:
                wb = _try_wayback(final_url)
                if wb:
                    if use_cache:
                        web_cache_set(cache_key, wb)
                    return wb

        out = {
            "ok": True,
            "url": final_url,
            "resolved_from_google_news": resolved_from_gn,
            "title": title,
            "content": content,
        }
        if page_links:
            out["links"] = page_links
        if use_cache and content:
            web_cache_set(cache_key, out)
        return out
    except Exception as e:
        # 1) Geçici 403/429/503 durumunda Internet Archive Wayback Machine açık arşiv yedeğini dene
        wb = _try_wayback(target_url)
        if wb:
            if use_cache:
                web_cache_set(cache_key, wb)
            return wb

        # 2) Başlık ipucu varsa alternatif açık yayıncı kaynağı ara
        if title_hint and not resolved_from_gn:
            alt_u = resolve_google_news_url("", title=title_hint, source_domain="", timeout=timeout)
            if alt_u and alt_u != target_url and _is_safe_public_url(alt_u)[0]:
                try:
                    polite_domain_wait(alt_u)
                    r2 = requests.get(alt_u, headers=DEFAULT_BROWSER_HEADERS, timeout=timeout, allow_redirects=True)
                    r2.raise_for_status()
                    t2, c2 = extract_clean_article(r2.text, url=str(getattr(r2, "url", "") or alt_u), max_chars=lim)
                    if c2:
                        out = {
                            "ok": True,
                            "url": str(getattr(r2, "url", "") or alt_u),
                            "resolved_from_google_news": True,
                            "title": t2,
                            "content": c2,
                        }
                        if use_cache:
                            web_cache_set(cache_key, out)
                        return out
                except Exception:
                    pass
        return {"ok": False, "url": target_url, "error": str(e)}


def web_deep_research(topic: str, max_sources: int = 4, timeout: int = 12, include_videos: bool = True) -> dict:
    """
    Çok kaynaklı derin internet araştırması:
    Çoklu arama motoruyla arar, en iyi kamuya açık sayfaları paralel okur ve
    isteğe bağlı olarak konuyla ilgili YouTube videolarını da paralel getirir.
    """
    q = (topic or "").strip()
    if not q:
        return {"ok": False, "error": "Araştırma konusu boş.", "sources": [], "videos": []}
    n_src = max(2, min(5, int(max_sources or 4)))

    def _find_yt_videos() -> list:
        if not include_videos:
            return []
        from core.youtube_player import is_youtube_url, search_youtube_with_ytdlp
        vids = []
        seen_u = set()
        try:
            vr = web_search(q, max_results=6, category="videos", timeout=min(9, timeout))
            for it in (vr.get("results") or []):
                u = str(it.get("url") or "")
                if is_youtube_url(u) and u not in seen_u:
                    seen_u.add(u)
                    vids.append(it)
        except Exception:
            pass
        if len(vids) < 2:
            try:
                for it in search_youtube_with_ytdlp(q, max_results=4, timeout=min(9, timeout)):
                    u = str(it.get("url") or "")
                    if u and u not in seen_u:
                        seen_u.add(u)
                        vids.append(it)
            except Exception:
                pass
        return vids[:4]

    with ThreadPoolExecutor(max_workers=2) as pre_ex:
        sr_fut = pre_ex.submit(web_search, q, max_results=n_src + 3, timeout=timeout)
        vid_fut = pre_ex.submit(_find_yt_videos) if include_videos else None
        sr = sr_fut.result()
        videos = vid_fut.result() if vid_fut is not None else []

    candidates = [r for r in (sr.get("results") or []) if r.get("url")][:n_src]
    if not candidates and not videos:
        return {"ok": False, "topic": q, "error": "İnternet araması sonuç döndürmedi.", "sources": [], "videos": []}

    def _crawl(item):
        pg = fetch_webpage(
            item["url"],
            max_chars=4500,
            timeout=timeout,
            title_hint=str(item.get("title") or ""),
        )
        if pg.get("ok") and pg.get("content"):
            return {
                "title": pg.get("title") or item.get("title", ""),
                "url": pg.get("url") or item["url"],
                "engine": item.get("engine", ""),
                "snippet": item.get("snippet", ""),
                "excerpt": pg["content"][:3800],
            }
        return {
            "title": item.get("title", ""),
            "url": item["url"],
            "engine": item.get("engine", ""),
            "snippet": item.get("snippet", ""),
            "excerpt": item.get("snippet", ""),
        }

    sources = []
    if candidates:
        with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as ex:
            sources = list(ex.map(_crawl, candidates))

    out = {"ok": True, "topic": q, "source_count": len(sources), "sources": sources}
    if videos:
        out["videos"] = videos
        out["video_count"] = len(videos)
    return out


def fetch_rss_news(topic_or_url: str, lang: str = "tr", limit: int = 10, timeout: int = 12) -> dict:
    """
    Canlı RSS/Atom haberleri:
      - Doğrudan temiz yayıncı akışları (Webtekno, Technopat, ShiftDelete, BBC Türkçe, Phoronix, Ars Technica, HN, arXiv, Reddit)
      - Google News RSS (<source> yayıncı URL'si ve base64 link çözümleme destekli)
      - Herhangi bir özel RSS/Atom adresi
    """
    from core.web_search_engines import DIRECT_RSS_PRESETS, NAMED_RSS_SHORTCUTS, parse_rss_feed_xml

    raw_in = (topic_or_url or "").strip()
    if not raw_in:
        return {"ok": False, "error": "Konu veya RSS adresi boş.", "items": []}
    lim = max(1, min(20, int(limit or 10)))
    low = raw_in.lower()
    lg = (lang or "tr").lower()

    # 1) Doğrudan URL, kısayol veya Reddit alt dizini
    feed_targets = []  # [(source_label, feed_url)]
    if raw_in.startswith(("http://", "https://")):
        ok_u, err_u = _is_safe_public_url(raw_in)
        if not ok_u:
            return {"ok": False, "error": err_u, "items": []}
        feed_targets.append(("", raw_in))
    elif low in NAMED_RSS_SHORTCUTS:
        feed_targets.append((raw_in, NAMED_RSS_SHORTCUTS[low]))
    elif low.startswith("arxiv"):
        cat = low.split(":", 1)[1].strip() if ":" in low else "cs.AI"
        feed_targets.append((f"arXiv:{cat}", f"https://rss.arxiv.org/rss/{quote_plus(cat)}"))
    elif low.startswith("reddit:"):
        sub = re.sub(r"[^a-zA-Z0-9_]+", "", raw_in.split(":", 1)[1].strip())
        if sub:
            feed_targets.append((f"r/{sub}", f"https://www.reddit.com/r/{sub}/.rss"))
    else:
        # Geniş teknoloji/gündem sorgularında Google News'e ek olarak gerçek yayıncı linkli doğrudan RSS kaynaklarını da ekle!
        if any(k in low for k in ("teknoloji", "tech", "bilim", "yazılım", "yapay zeka")):
            preset_key = "tr_tech" if lg.startswith("tr") else "en_tech"
            feed_targets.extend(DIRECT_RSS_PRESETS[preset_key])
        elif any(k in low for k in ("gündem", "son dakika", "dünya", "world news", "breaking")):
            preset_key = "tr_news" if lg.startswith("tr") else "en_news"
            feed_targets.extend(DIRECT_RSS_PRESETS[preset_key])

        if lg.startswith("tr"):
            gn_url = f"https://news.google.com/rss/search?q={quote_plus(raw_in)}&hl=tr&gl=TR&ceid=TR:tr"
        else:
            gn_url = f"https://news.google.com/rss/search?q={quote_plus(raw_in)}&hl=en-US&gl=US&ceid=US:en"
        feed_targets.append(("", gn_url))

    primary_feed_url = feed_targets[0][1]
    all_items = []
    seen_titles = set()
    last_err = ""

    def _pull_one(src_lbl: str, f_url: str) -> list:
        r = requests.get(
            f_url,
            headers={"User-Agent": "Linux-AI-Studio/2.0 (+RSS)"},
            timeout=timeout,
        )
        r.raise_for_status()
        return parse_rss_feed_xml(r.content, limit=lim, source_override=src_lbl)

    if len(feed_targets) == 1:
        try:
            all_items = _pull_one(*feed_targets[0])
        except Exception as e:
            return {"ok": False, "feed_url": primary_feed_url, "error": str(e), "items": []}
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(feed_targets))) as ex:
            futs = [ex.submit(_pull_one, lbl, u) for lbl, u in feed_targets]
            for fut in futs:
                try:
                    for it in fut.result(timeout=timeout + 2):
                        tk = it["title"].lower()[:70]
                        if tk not in seen_titles:
                            seen_titles.add(tk)
                            all_items.append(it)
                except Exception as e:
                    last_err = str(e)

    if not all_items and last_err:
        return {"ok": False, "feed_url": primary_feed_url, "error": last_err, "items": []}

    return {"ok": True, "feed_url": primary_feed_url, "count": len(all_items[:lim]), "items": all_items[:lim]}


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
    from core.youtube_player import _find_js_runtime_args, find_yt_dlp_binary
    ytdlp_bin = find_yt_dlp_binary() or shutil.which("yt-dlp")
    if not ytdlp_bin:
        return {"ok": False, "error": "yt-dlp sistemde bulunamadı. Kurmak için: sudo apt install yt-dlp veya pip install yt-dlp"}

    tlang = (lang or "tr").strip().lower()
    sub_langs = f"{tlang},en,tr" if tlang not in ("tr", "en") else ("tr,en" if tlang == "tr" else "en,tr")
    try:
        with tempfile.TemporaryDirectory(prefix="las_yt_") as td:
            out_tpl = os.path.join(td, "vid.%(ext)s")
            cmd = [
                ytdlp_bin,
                "--no-update",
                *_find_js_runtime_args(),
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


def _is_allowed_save_dir(dir_path: Path) -> bool:
    """Kullanıcı ev dizini, /tmp veya Kütüphane'ye eklenmiş klasörler dışındaki sistem dizinlerine yazmayı engeller."""
    try:
        resolved = dir_path.resolve()
    except Exception:
        return False
    allowed_roots = [
        Path(os.path.expanduser("~")).resolve(),
        Path(tempfile.gettempdir()).resolve(),
    ]
    try:
        from core.config_manager import ConfigManager
        lib_folders = ConfigManager().get("library_folders", {}) or {}
        for lst in lib_folders.values():
            if isinstance(lst, list):
                for p in lst:
                    if str(p).strip():
                        allowed_roots.append(Path(os.path.expanduser(str(p))).resolve())
    except Exception:
        pass

    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def web_download_file(
    url: str,
    filename: str = "",
    save_dir: str = "",
    max_mb: int = 150,
    timeout: int = 30,
    target_video_path: str = "",
    target_lang: str = "tr",
    extract_subtitles: bool = True,
) -> dict:
    """
    SSRF ve dizin korumalı dosya indirici:
      - Varsayılan olarak Downloads/LinuxAIStudio içine indirir.
      - save_dir veya target_video_path verilirse (kullanıcı ev dizini veya indekslenmiş Kütüphane
        klasörü içinde olduğu doğrulandığında) doğrudan ilgili film/belge klasörüne kaydeder.
      - İndirilen dosya .zip arşiviyse ve içinde .srt/.vtt varsa otomatik olarak çıkarır;
        target_video_path verilmişse birincil altyazıyı <video>.<dil>.srt adıyla yanına kopyalar.
    """
    ok_u, err_u = _is_safe_public_url(url)
    if not ok_u:
        return {"ok": False, "url": url, "error": err_u}

    tvp = Path(os.path.expanduser(target_video_path)).resolve() if (target_video_path or "").strip() else None
    requested_dir = save_dir.strip() if (save_dir or "").strip() else (str(tvp.parent) if tvp and tvp.parent.is_dir() else "")

    if requested_dir:
        cand_dir = Path(os.path.expanduser(requested_dir))
        if not _is_allowed_save_dir(cand_dir):
            return {
                "ok": False,
                "url": url,
                "error": f"Güvenlik: hedef klasör kullanıcı ev dizini veya kütüphane klasörleri dışında ({requested_dir}).",
            }
        target_dir = cand_dir
    else:
        target_dir = Path(os.path.expanduser("~")) / "Downloads" / "LinuxAIStudio"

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
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"},
            stream=True,
            timeout=timeout,
            allow_redirects=True,
        ) as r:
            r.raise_for_status()
            ok_final, err_final = _is_safe_public_url(r.url)
            if not ok_final:
                return {"ok": False, "url": url, "error": err_final}
            # Content-Disposition dosya adı varsa ve özel filename verilmediyse kullan
            if not filename:
                hdrs = getattr(r, "headers", None)
                raw_cd = hdrs.get("Content-Disposition", "") if hasattr(hdrs, "get") else ""
                cd = raw_cd if isinstance(raw_cd, str) else ""
                m_cd = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cd, flags=re.IGNORECASE)
                if m_cd:
                    cd_name = re.sub(r"[^\w.\-]+", "_", os.path.basename(unquote(m_cd.group(1).strip()))).strip("._")
                    if cd_name:
                        dst = target_dir / cd_name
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

        extracted_subs = []
        installed_sub = ""
        tlang = (target_lang or "tr").strip().lower()
        if extract_subtitles and (dst.suffix.lower() == ".zip" or zipfile.is_zipfile(dst)):
            try:
                with zipfile.ZipFile(dst, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        bname = os.path.basename(info.filename)
                        if not bname or not bname.lower().endswith((".srt", ".vtt", ".ass", ".ssa")):
                            continue
                        safe_sub = re.sub(r"[^\w.\-\s()]+", "_", bname).strip("._ ") or "subtitle.srt"
                        out_sub = target_dir / safe_sub
                        out_sub.write_bytes(zf.read(info.filename))
                        extracted_subs.append(str(out_sub))
            except Exception:
                pass

        # target_video_path verildiyse birincil altyazıyı doğrudan <video>.<dil>.srt olarak konumlandır
        if tvp is not None:
            sub_source = None
            if extracted_subs:
                sub_source = Path(extracted_subs[0])
            elif dst.suffix.lower() in (".srt", ".vtt", ".ass", ".ssa"):
                sub_source = dst
            if sub_source and sub_source.is_file():
                named_dst = tvp.with_name(f"{tvp.stem}.{tlang}{sub_source.suffix.lower()}")
                if sub_source.resolve() != named_dst.resolve():
                    shutil.copy2(sub_source, named_dst)
                installed_sub = str(named_dst)

        out = {
            "ok": True,
            "url": url,
            "saved_path": str(dst),
            "size_bytes": written,
            "sha256": h.hexdigest(),
        }
        if extracted_subs:
            out["extracted_subtitles"] = extracted_subs
        if installed_sub:
            out["installed_subtitle_path"] = installed_sub
        return out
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


from core.internet_archive import internet_archive_search, wayback_lookup  # noqa: E402,F401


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
