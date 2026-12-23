"""
Linux AI Studio — Çok-Motorlu Evrensel İnternet Arama, Haber Çözücü & Dikey Kaynak Motoru
Sıfır ek pip bağımlılığı (yalnızca requests + stdlib) ile yerel dil modeline gerçek internet hakimiyeti sağlar:
  - Çoklu paralel genel arama: Google + Brave Search + DuckDuckGo (HTML & Lite) + SearXNG + Wikipedia (konsensüs sıralamalı)
  - Google News şifreli/aracı linklerini gerçek yayıncı adresine çözümleme + JSON-LD/<article> temiz makale & link ayıklayıcı
  - Doğrudan temiz TR/EN teknoloji ve gündem RSS akışları (Webtekno, Technopat, ShiftDelete, BBC Türkçe, Phoronix, Ars Technica, HN, arXiv)
  - Dikey uzman aramaları:
      * forums    : Reddit JSON, Hacker News Algolia, StackOverflow/StackExchange, Linux/TR forumları
      * images    : Openverse, Wikimedia Commons, SearXNG görsel araması
      * videos    : SearXNG video, YouTube video araması (fetch_youtube_transcript uyumlu)
      * books     : Open Library, Project Gutenberg (Gutendex), Internet Archive Texts, arXiv
      * torrents  : Internet Archive .torrent arşivi, Academic Torrents, FOSS/Linux torrentleri & SearXNG files
      * subtitles : Türkçe/global altyazı kaynakları (turkcealtyazi, OpenSubtitles, SubDL, Subsource, Podnapisi)
"""
import base64
import html
import ipaddress
import json
import os
import re
import socket
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import requests

# ---------------------------------------------------------------------------
# Oturum İçi Web Önbelleği (10 dk TTL) & Alan Adı Nazik Hız Sınırı (Polite Throttling)
# ---------------------------------------------------------------------------
_WEB_CACHE_LOCK = threading.Lock()
_WEB_CACHE = {}           # key -> (ts_monotonic, value_dict)
_WEB_CACHE_TTL = 600.0    # 10 dakika
_WEB_CACHE_MAX = 160

_DOMAIN_LOCK = threading.Lock()
_DOMAIN_LAST_HIT = {}     # host -> monotonic timestamp
_DOMAIN_MIN_GAP = 0.65    # Aynı alan adına peş peşe aşırı yüklenmeyi önleyen nazik bekleme (sn)


def clear_web_cache() -> None:
    """Oturum içi web önbelleğini temizler (testler veya manuel yenileme için)."""
    with _WEB_CACHE_LOCK:
        _WEB_CACHE.clear()


def web_cache_get(key: str):
    if not key:
        return None
    now = time.monotonic()
    with _WEB_CACHE_LOCK:
        entry = _WEB_CACHE.get(key)
        if not entry:
            return None
        ts, val = entry
        if (now - ts) > _WEB_CACHE_TTL:
            _WEB_CACHE.pop(key, None)
            return None
        return dict(val) if isinstance(val, dict) else val


def web_cache_set(key: str, val) -> None:
    if not key:
        return
    now = time.monotonic()
    with _WEB_CACHE_LOCK:
        if len(_WEB_CACHE) >= _WEB_CACHE_MAX:
            # En eski %25 girdiyi temizle
            oldest = sorted(_WEB_CACHE.items(), key=lambda kv: kv[1][0])[: max(1, _WEB_CACHE_MAX // 4)]
            for k_old, _ in oldest:
                _WEB_CACHE.pop(k_old, None)
        _WEB_CACHE[key] = (now, dict(val) if isinstance(val, dict) else val)


def polite_domain_wait(url: str, min_gap: float = _DOMAIN_MIN_GAP) -> None:
    """Aynı alan adına art arda hızlı istek atıp geçici 429/403 hız sınırı yememek için nazik bekleme."""
    try:
        host = (urlparse(url).hostname or "").strip().lower()
    except Exception:
        return
    if not host or host in ("127.0.0.1", "localhost"):
        return
    sleep_for = 0.0
    with _DOMAIN_LOCK:
        now = time.monotonic()
        last = _DOMAIN_LAST_HIT.get(host, 0.0)
        elapsed = now - last
        if elapsed < min_gap:
            sleep_for = min_gap - elapsed
            _DOMAIN_LAST_HIT[host] = now + sleep_for
        else:
            _DOMAIN_LAST_HIT[host] = now
    if sleep_for > 0.0:
        time.sleep(min(sleep_for, 1.5))


def fetch_wayback_snapshot_url(target_url: str, timeout: int = 8) -> str:
    """
    Bir haber/makale sayfası geçici 403/429/503 döndürdüğünde Internet Archive
    Wayback Machine kamuya açık arşiv kopyasının URL'sini (varsa) döndürür.
    """
    u = (target_url or "").strip()
    if not u.startswith(("http://", "https://")):
        return ""
    try:
        r = requests.get(
            "https://archive.org/wayback/available",
            params={"url": u},
            headers=API_HEADERS,
            timeout=timeout,
        )
        if r.status_code != 200:
            return ""
        data = r.json()
        closest = ((data.get("archived_snapshots") or {}).get("closest") or {})
        if closest.get("available") and closest.get("url"):
            snap = str(closest["url"]).strip()
            if snap.startswith("http://"):
                snap = "https://" + snap[7:]
            return snap
    except Exception:
        pass
    return ""

DEFAULT_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

API_HEADERS = {
    "User-Agent": "Linux-AI-Studio/2.0 (https://github.com/Linux-AI-Studio; local desktop assistant)",
    "Accept": "application/json",
}

# Varsayılan herkese açık SearXNG örnekleri (kullanıcının kendi yerel/özel URL'si her zaman 1. sıradadır)
PUBLIC_SEARXNG_INSTANCES = [
    "https://searx.be",
    "https://search.sapti.me",
    "https://priv.au",
    "https://paulgo.io",
]

# Google News aracısına takılmayan doğrudan temiz RSS kaynakları
DIRECT_RSS_PRESETS = {
    "tr_tech": [
        ("Webtekno", "https://www.webtekno.com/rss.xml"),
        ("Technopat", "https://www.technopat.net/feed/"),
        ("ShiftDelete", "https://shiftdelete.net/feed"),
    ],
    "en_tech": [
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/technology-lab"),
        ("Phoronix", "https://www.phoronix.com/rss.php"),
        ("Hacker News", "https://hnrss.org/frontpage"),
    ],
    "tr_news": [
        ("BBC Türkçe", "https://feeds.bbci.co.uk/turkce/rss.xml"),
        ("DW Türkçe", "https://rss.dw.com/xml/rss-tur-all"),
    ],
    "en_news": [
        ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
        ("NPR News", "https://feeds.npr.org/1001/rss.xml"),
    ],
}

NAMED_RSS_SHORTCUTS = {
    "hn": "https://hnrss.org/frontpage",
    "hackernews": "https://hnrss.org/frontpage",
    "hacker news": "https://hnrss.org/frontpage",
    "phoronix": "https://www.phoronix.com/rss.php",
    "webtekno": "https://www.webtekno.com/rss.xml",
    "technopat": "https://www.technopat.net/feed/",
    "shiftdelete": "https://shiftdelete.net/feed",
    "bbc": "https://feeds.bbci.co.uk/turkce/rss.xml",
    "bbc turkce": "https://feeds.bbci.co.uk/turkce/rss.xml",
    "bbc türkçe": "https://feeds.bbci.co.uk/turkce/rss.xml",
    "arstechnica": "https://feeds.arstechnica.com/arstechnica/technology-lab",
    "ars technica": "https://feeds.arstechnica.com/arstechnica/technology-lab",
}


def is_safe_public_url(url: str) -> tuple:
    """SSRF koruması: yalnızca kamuya açık HTTP/HTTPS adreslerine izin verir."""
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


def get_configured_searxng_urls() -> list:
    """Ayarlar'daki özel/yerel SearXNG URL'sini (varsa en başta) + açık yedek örnekleri döndürür."""
    urls = []
    try:
        from core.config_manager import ConfigManager
        custom = str(ConfigManager().get("searxng_url", "") or "").strip().rstrip("/")
        if custom.startswith(("http://", "https://")):
            urls.append(custom)
    except Exception:
        pass
    for u in PUBLIC_SEARXNG_INSTANCES:
        if u not in urls:
            urls.append(u)
    return urls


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


def _clean_html_text(raw: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    return re.sub(r"\s+", " ", txt).strip()


def _normalize_url_key(url: str) -> str:
    try:
        p = urlparse((url or "").strip())
        host = (p.hostname or "").lower().removeprefix("www.")
        path = p.path.rstrip("/")
        return f"{host}{path}"
    except Exception:
        return (url or "").strip().lower()


# ---------------------------------------------------------------------------
# 1) ÇOKLU ARAMA MOTORU ARKA UÇLARI (Google / Brave / DDG HTML & Lite / SearXNG / Wikipedia)
# ---------------------------------------------------------------------------

def _query_single_searxng(base: str, params: dict, max_results: int, timeout: float) -> list:
    try:
        r = requests.get(
            f"{base.rstrip('/')}/search",
            params=params,
            headers={"User-Agent": DEFAULT_BROWSER_HEADERS["User-Agent"], "Accept": "application/json"},
            timeout=timeout,
        )
        if r.status_code != 200:
            return []
        data = r.json()
        raw_items = data.get("results") if isinstance(data, dict) else None
        if not isinstance(raw_items, list) or not raw_items:
            return []
        out = []
        for it in raw_items[: max_results * 2]:
            if not isinstance(it, dict):
                continue
            url = str(it.get("url") or "").strip()
            title = str(it.get("title") or "").strip()
            if not title and not url:
                continue
            rec = {
                "title": title or url,
                "url": url,
                "snippet": _clean_html_text(str(it.get("content") or ""))[:380],
                "engine": f"searxng:{it.get('engine') or 'meta'}",
            }
            if it.get("img_src"):
                rec["image_url"] = str(it["img_src"])
            if it.get("thumbnail_src") or it.get("thumbnail"):
                rec["thumbnail_url"] = str(it.get("thumbnail_src") or it.get("thumbnail"))
            if it.get("magnetlink"):
                rec["magnet"] = str(it["magnetlink"])
            if it.get("torrentfile"):
                rec["torrent_url"] = str(it["torrentfile"])
            if it.get("filesize") or it.get("size"):
                rec["size"] = str(it.get("filesize") or it.get("size"))
            if it.get("seed") is not None:
                rec["seeders"] = it.get("seed")
            if it.get("leech") is not None:
                rec["leechers"] = it.get("leech")
            if it.get("publishedDate"):
                rec["published"] = str(it["publishedDate"])[:24]
            out.append(rec)
            if len(out) >= max_results:
                break
        return out
    except Exception:
        return []


def search_searxng(
    query: str,
    categories: str = "general",
    max_results: int = 8,
    lang: str = "tr",
    timeout: int = 5,
    custom_instances: list = None,
) -> list:
    """SearXNG JSON API (/search?format=json) üzerinden paralel yarışla hızlı arama yapar."""
    q = (query or "").strip()
    if not q:
        return []
    instances = list(custom_instances) if custom_instances is not None else get_configured_searxng_urls()
    if not instances:
        return []
    params = {
        "q": q,
        "format": "json",
        "categories": categories or "general",
    }
    if lang:
        params["language"] = "tr-TR" if str(lang).lower().startswith("tr") else str(lang)

    targets = instances[:3]
    if len(targets) == 1:
        return _query_single_searxng(targets[0], params, max_results, timeout)

    with ThreadPoolExecutor(max_workers=len(targets)) as ex:
        futs = [ex.submit(_query_single_searxng, b, params, max_results, min(5.0, float(timeout))) for b in targets]
        for fut in as_completed(futs, timeout=min(6.0, float(timeout) + 1.0)):
            try:
                res = fut.result()
                if res:
                    return res
            except Exception:
                continue
    return []


def search_google(query: str, max_results: int = 8, lang: str = "tr", timeout: int = 9) -> list:
    """
    Google temel HTML araması (gbv=1). CAPTCHA / consent / sorry engeli gelirse
    hiçbir aşma denemesi yapmadan temizce boş liste döndürür.
    """
    q = (query or "").strip()
    if not q:
        return []
    is_tr = str(lang or "tr").lower().startswith("tr")
    hl = "tr" if is_tr else "en"
    gl = "TR" if is_tr else "US"
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7" if is_tr else "en-US,en;q=0.9",
        }
        r = requests.get(
            "https://www.google.com/search",
            params={"q": q, "hl": hl, "gl": gl, "gbv": "1", "num": str(min(15, max_results + 4))},
            headers=headers,
            timeout=timeout,
            allow_redirects=True,
        )
        final_u = str(getattr(r, "url", "") or "").lower()
        body = r.text or ""
        if r.status_code != 200 or not body:
            return []
        if any(blk in final_u for blk in ("/sorry/", "consent.google")) or "unusual traffic" in body.lower() or "recaptcha" in body.lower():
            return []

        results = []
        seen = set()

        def _extract_target(href: str) -> str:
            h = html.unescape(href or "").strip()
            if h.startswith("/url?"):
                qs = parse_qs(urlparse(h).query)
                cand = (qs.get("q") or qs.get("url") or [""])[0]
                return unquote(cand).strip()
            if h.startswith(("http://", "https://")):
                return h
            return ""

        # 1) Klasik gbv=1 bağlantıları: <a href="/url?q=https://..."><h3 ...>Başlık</h3></a> veya düz metin
        pat = re.compile(
            r'<a[^>]+href=["\']((?:/url\?[^"\']+|https?://[^"\']+))["\'][^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE,
        )
        for m in pat.finditer(body):
            raw_href, inner = m.group(1), m.group(2)
            url = _extract_target(raw_href)
            if not url.startswith(("http://", "https://")):
                continue
            host = (urlparse(url).hostname or "").lower()
            if not host or any(g in host for g in ("google.com", "googleusercontent.com", "gstatic.com", "googleapis.com")):
                continue
            # Başlık h3 veya anlamlı anchor metni olmalı
            h3m = re.search(r"<h3[^>]*>(.*?)</h3>", inner, flags=re.DOTALL | re.IGNORECASE)
            title = _clean_html_text(h3m.group(1) if h3m else inner)
            if not title or len(title) < 4:
                continue
            k = _normalize_url_key(url)
            if not k or k in seen:
                continue
            seen.add(k)

            # Bağlantıyı takip eden 1200 karakter içindeki ilk temiz özet metnini çıkar
            after = body[m.end(): m.end() + 1400]
            after_no_tags = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", after, flags=re.DOTALL | re.IGNORECASE)
            # Sonraki sonuç bloğuna taşma
            next_hit = re.search(r'<a[^>]+href=["\']/url\?q=http', after_no_tags, flags=re.IGNORECASE)
            if next_hit:
                after_no_tags = after_no_tags[: next_hit.start()]
            snip = _clean_html_text(after_no_tags)
            # URL kırıntısını baştan temizle
            snip = re.sub(r"^https?://\S+\s*", "", snip).strip()
            if snip.startswith(title):
                snip = snip[len(title):].strip(" -·•|")

            results.append({
                "title": title[:200],
                "url": url,
                "snippet": snip[:360],
                "engine": "google",
            })
            if len(results) >= max_results:
                break
        return results
    except Exception:
        return []


def search_brave(query: str, max_results: int = 8, lang: str = "tr", timeout: int = 9) -> list:
    """Brave Search HTML araması (bağımsız dizin, zengin özetler, yüksek erişilebilirlik)."""
    q = (query or "").strip()
    if not q:
        return []
    is_tr = str(lang or "tr").lower().startswith("tr")
    try:
        headers = {
            "User-Agent": DEFAULT_BROWSER_HEADERS["User-Agent"],
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7" if is_tr else "en-US,en;q=0.9",
        }
        r = requests.get(
            "https://search.brave.com/search",
            params={"q": q, "source": "web"},
            headers=headers,
            timeout=timeout,
        )
        body = r.text or ""
        if r.status_code != 200 or not body or "captcha" in body.lower():
            return []

        results = []
        seen = set()
        # Brave snippet kartlarını bölerek başlık + URL + açıklamayı eşleştir
        blocks = re.split(r'data-type=["\']web["\']', body)
        for blk in blocks[1:]:
            chunk = blk[:4500]
            am = re.search(
                r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>',
                chunk,
                flags=re.DOTALL | re.IGNORECASE,
            )
            if not am:
                continue
            url = html.unescape(am.group(1)).strip()
            host = (urlparse(url).hostname or "").lower()
            if not host or "brave.com" in host:
                continue
            k = _normalize_url_key(url)
            if not k or k in seen:
                continue
            tm = re.search(r'class=["\'][^"\']*title[^"\']*["\'][^>]*>(.*?)</(?:div|span|a)>', chunk, flags=re.DOTALL | re.IGNORECASE)
            title = _clean_html_text(tm.group(1) if tm else am.group(2))
            if not title or len(title) < 3:
                continue
            dm = re.search(
                r'class=["\'][^"\']*(?:snippet-description|content|description)[^"\']*["\'][^>]*>(.*?)</(?:div|p|span)>',
                chunk,
                flags=re.DOTALL | re.IGNORECASE,
            )
            snip = _clean_html_text(dm.group(1)) if dm else ""
            seen.add(k)
            results.append({
                "title": title[:200],
                "url": url,
                "snippet": snip[:380],
                "engine": "brave",
            })
            if len(results) >= max_results:
                break
        return results
    except Exception:
        return []


def search_duckduckgo(query: str, max_results: int = 8, timeout: int = 10) -> list:
    """DuckDuckGo HTML + Lite çift katmanlı arama."""
    q = (query or "").strip()
    if not q:
        return []
    results = []

    # 1) DuckDuckGo HTML
    try:
        r = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": q, "kl": "wt-wt"},
            headers=DEFAULT_BROWSER_HEADERS,
            timeout=timeout,
        )
        if r.status_code == 200 and r.text:
            link_pat = re.compile(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
            snip_pat = re.compile(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>', re.DOTALL | re.IGNORECASE)
            links = link_pat.findall(r.text)
            snips = snip_pat.findall(r.text)
            for idx, (href, raw_title) in enumerate(links[:max_results]):
                title = _clean_html_text(raw_title)
                url = _decode_ddg_href(href)
                snip = _clean_html_text(snips[idx]) if idx < len(snips) else ""
                if title and url.startswith(("http://", "https://")):
                    results.append({"title": title, "url": url, "snippet": snip[:300], "engine": "duckduckgo"})
    except Exception:
        pass

    if results:
        return results

    # 2) DuckDuckGo Lite yedeği
    try:
        r2 = requests.post(
            "https://lite.duckduckgo.com/lite/",
            data={"q": q},
            headers=DEFAULT_BROWSER_HEADERS,
            timeout=timeout,
        )
        if r2.status_code == 200 and r2.text:
            l_pat = re.compile(r'<a[^>]+class=["\']result-link["\'][^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)
            s_pat = re.compile(r'<td[^>]+class=["\']result-snippet["\'][^>]*>(.*?)</td>', re.DOTALL | re.IGNORECASE)
            links = l_pat.findall(r2.text)
            snips = s_pat.findall(r2.text)
            for idx, (href, raw_title) in enumerate(links[:max_results]):
                title = _clean_html_text(raw_title)
                url = _decode_ddg_href(href)
                snip = _clean_html_text(snips[idx]) if idx < len(snips) else ""
                if title and url.startswith(("http://", "https://")):
                    results.append({"title": title, "url": url, "snippet": snip[:300], "engine": "duckduckgo-lite"})
    except Exception:
        pass

    return results


def search_wikipedia(query: str, max_results: int = 6, timeout: int = 8) -> list:
    """Wikipedia OpenSearch API (TR + EN)."""
    q = (query or "").strip()
    if not q:
        return []
    out = []
    for lg in ("tr", "en"):
        try:
            rw = requests.get(
                f"https://{lg}.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": q, "limit": str(max_results), "format": "json"},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if rw.status_code == 200:
                data = rw.json()
                if isinstance(data, list) and len(data) >= 4:
                    for t, d, u in zip(data[1], data[2], data[3]):
                        out.append({"title": t, "url": u, "snippet": d, "engine": f"wikipedia:{lg}"})
            if out:
                break
        except Exception:
            continue
    return out[:max_results]


def multi_engine_web_search(
    query: str,
    max_results: int = 8,
    engine: str = "auto",
    lang: str = "tr",
    timeout: int = 10,
) -> dict:
    """
    Çoklu paralel arama motoru orkestratörü (Bing kaldırıldı; Google + Brave + DuckDuckGo + SearXNG + Wikipedia):
      - 'auto': Google + Brave + DuckDuckGo (+ özel SearXNG yapılandırılmışsa) tek seferde paralel çalıştırır,
        birden fazla motorun ortak bulduğu URL'leri konsensüs puanıyla öne çıkarır.
      - 'google' / 'brave' / 'duckduckgo' / 'searxng' / 'wikipedia': belirli motoru önceliklendirir.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Boş arama sorgusu.", "results": [], "engines_used": []}

    limit = max(1, min(15, int(max_results or 8)))
    eng = (engine or "auto").strip().lower()

    by_key = {}
    order_keys = []
    used_engines = []

    def _add(items: list, weight: int = 1):
        for rank_idx, it in enumerate(items or []):
            u = str(it.get("url") or "").strip()
            k = _normalize_url_key(u)
            if not k:
                continue
            en = str(it.get("engine") or "").split(":")[0]
            if en and en not in used_engines:
                used_engines.append(en)
            if k in by_key:
                existing = by_key[k]
                existing["_score"] += weight * max(1, 10 - rank_idx) + 12  # Konsensüs bonusu
                if len(str(it.get("snippet") or "")) > len(str(existing.get("snippet") or "")):
                    existing["snippet"] = it.get("snippet") or existing.get("snippet", "")
                if en and en not in existing["_engines"]:
                    existing["_engines"].append(en)
            else:
                rec = dict(it)
                rec["_score"] = weight * max(1, 10 - rank_idx) + (2 if len(str(rec.get("snippet") or "")) >= 80 else 0)
                rec["_engines"] = [en] if en else []
                by_key[k] = rec
                order_keys.append(k)

    if eng == "google":
        _add(search_google(q, limit, lang=lang, timeout=timeout), weight=3)
    elif eng == "brave":
        _add(search_brave(q, limit, lang=lang, timeout=timeout), weight=2)
    elif eng == "searxng":
        _add(search_searxng(q, "general", limit, lang=lang, timeout=timeout), weight=2)
    elif eng == "wikipedia":
        _add(search_wikipedia(q, limit, timeout=timeout), weight=1)
    elif eng == "duckduckgo":
        _add(search_duckduckgo(q, limit, timeout=timeout), weight=2)
    else:
        custom_sx = []
        try:
            from core.config_manager import ConfigManager
            c_url = str(ConfigManager().get("searxng_url", "") or "").strip().rstrip("/")
            if c_url.startswith(("http://", "https://")):
                custom_sx = [c_url]
        except Exception:
            pass

        tasks = [
            ("google", 3, lambda: search_google(q, limit, lang=lang, timeout=min(9, timeout))),
            ("brave", 2, lambda: search_brave(q, limit, lang=lang, timeout=min(9, timeout))),
            ("ddg", 2, lambda: search_duckduckgo(q, limit, timeout=timeout)),
        ]
        if custom_sx:
            tasks.insert(0, ("searxng", 3, lambda: search_searxng(q, "general", limit, lang=lang, timeout=min(6, timeout), custom_instances=custom_sx)))

        with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
            futs = [(name, wt, ex.submit(fn)) for name, wt, fn in tasks]
            for _, wt, fut in futs:
                try:
                    _add(fut.result(timeout=timeout + 2), weight=wt)
                except Exception:
                    pass

        # Yeterli sonuç yoksa açık SearXNG örneklerini paralel yarışla dene
        if len(by_key) < max(2, limit // 2) and not custom_sx:
            _add(search_searxng(q, "general", limit, lang=lang, timeout=min(5, timeout)), weight=2)

    # Son çare Wikipedia yedeği
    if not by_key:
        _add(search_wikipedia(q, limit, timeout=min(8, timeout)), weight=1)

    ranked = sorted(by_key.values(), key=lambda r: r.get("_score", 0), reverse=True)
    final_results = []
    for rec in ranked[:limit]:
        clean_rec = {k: v for k, v in rec.items() if not k.startswith("_")}
        if len(rec.get("_engines") or []) > 1:
            clean_rec["engines"] = list(rec["_engines"])
        final_results.append(clean_rec)

    return {
        "ok": True,
        "query": q,
        "engine_mode": eng,
        "engines_used": used_engines,
        "count": len(final_results),
        "results": final_results,
    }


# ---------------------------------------------------------------------------
# 2) GOOGLE NEWS GERÇEK LINK ÇÖZÜCÜ + TEMİZ MAKALE AYIKLAYICI
# ---------------------------------------------------------------------------

def decode_google_news_base64_url(gn_url: str) -> str:
    """
    Eski/düz base64 protobuf kodlu Google News RSS makale linklerinden (CBMi...)
    doğrudan gerçek yayıncı URL'sini (https://...) ayıklar.
    """
    try:
        parsed = urlparse(gn_url or "")
        if "news.google.com" not in (parsed.hostname or "").lower():
            return ""
        parts = [p for p in parsed.path.split("/") if p]
        token = ""
        for idx, p in enumerate(parts):
            if p in ("articles", "read") and idx + 1 < len(parts):
                token = parts[idx + 1]
                break
        if not token:
            return ""
        pad = "=" * ((4 - len(token) % 4) % 4)
        raw = base64.urlsafe_b64decode(token + pad)
        # Protobuf içinde gömülü düz ASCII URL ara
        m = re.search(rb"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]{8,}", raw)
        if m:
            cand = m.group(0).decode("ascii", errors="ignore").rstrip("\x00\x01\x02\x03")
            if "news.google.com" not in cand.lower():
                return cand
    except Exception:
        pass
    return ""


def resolve_google_news_url(
    gn_url: str,
    title: str = "",
    source_domain: str = "",
    timeout: int = 10,
) -> str:
    """
    news.google.com/rss/articles/... aracı adresini gerçek haber sitesi URL'sine çevirir:
      1) Base64 protobuf doğrudan çözümleme
      2) Sayfa içindeki canonical / og:url / yönlendirme bağlantısı kontrolü
      3) Başlık + yayıncı domain ile çoklu arama motoru (Bing RSS + DDG) üzerinden gerçek makaleyi bulma
    """
    # 1) Hızlı yerel base64 çözümleme
    decoded = decode_google_news_base64_url(gn_url)
    if decoded:
        return decoded

    # 2) Başlık verilmediyse Google News sayfasının <title> etiketinden başlığı çekmeyi dene
    hint_title = (title or "").strip()
    if not hint_title and gn_url:
        try:
            r = requests.get(gn_url, headers=DEFAULT_BROWSER_HEADERS, timeout=min(8, timeout), allow_redirects=True)
            if r.url and "news.google.com" not in (urlparse(r.url).hostname or "").lower() and "consent.google" not in r.url.lower():
                return r.url
            if r.status_code == 200 and r.text:
                # Bazen HTML içinde doğrudan gerçek link meta/a olarak geçer
                m_can = re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https?://[^"\']+)["\']', r.text, re.IGNORECASE)
                if m_can and "news.google.com" not in m_can.group(1).lower():
                    return html.unescape(m_can.group(1))
                tm = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.DOTALL | re.IGNORECASE)
                if tm:
                    t_clean = _clean_html_text(tm.group(1))
                    if t_clean and t_clean.lower() not in ("google news", "google haberler"):
                        hint_title = t_clean
        except Exception:
            pass

    # 3) Başlık (+ varsa yayıncı domaini) ile çok-motorlu arama yaparak asıl haberi nokta atışı bul!
    if hint_title:
        # Google News başlıkları genelde "Haber Başlığı - Yayıncı Adı" biçimindedir
        clean_t = re.sub(r"\s*[-|–—]\s*[^-|–—]{2,45}$", "", hint_title).strip() or hint_title
        dom = ""
        if source_domain:
            dom = (urlparse(source_domain).hostname or source_domain).lower().removeprefix("www.")
        q = f'"{clean_t[:95]}" site:{dom}' if dom else clean_t[:110]
        sr = multi_engine_web_search(q, max_results=5, engine="auto", timeout=timeout)
        for item in (sr.get("results") or []):
            u = str(item.get("url") or "")
            if u and "news.google.com" not in u.lower():
                return u
        # site: filtresi çok dar kaldıysa domain olmadan tekrar dene
        if dom:
            sr2 = multi_engine_web_search(clean_t[:110], max_results=5, engine="auto", timeout=timeout)
            for item in (sr2.get("results") or []):
                u = str(item.get("url") or "")
                if u and "news.google.com" not in u.lower():
                    return u

    return ""


def extract_clean_article(raw_html: str, url: str = "", max_chars: int = 12000) -> tuple:
    """
    HTML sayfasından reklam/menü kalabalığını eleyerek (title, clean_text) çıkarır:
      1) JSON-LD `articleBody` (haber ve blog sitelerinin %80+'ında tam temiz metin bulunur!)
      2) `<article>` veya `<main>` ana gövde bloğu
      3) Genel HTML gövdesi + OpenGraph / meta description yedeği
    """
    raw = (raw_html or "")[:400000]
    tm = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.DOTALL | re.IGNORECASE)
    title = _clean_html_text(tm.group(1)) if tm else url

    # 1) JSON-LD articleBody denetimi
    ld_texts = []
    for m in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        raw,
        flags=re.DOTALL | re.IGNORECASE,
    ):
        try:
            obj = json.loads(m.group(1).strip())
            stack = obj if isinstance(obj, list) else [obj]
            while stack:
                cur = stack.pop()
                if isinstance(cur, list):
                    stack.extend(cur)
                elif isinstance(cur, dict):
                    if isinstance(cur.get("@graph"), list):
                        stack.extend(cur["@graph"])
                    body = cur.get("articleBody")
                    if isinstance(body, str) and len(body.strip()) >= 180:
                        ld_texts.append(html.unescape(body.strip()))
                    if not title or title == url:
                        hl = cur.get("headline")
                        if isinstance(hl, str) and hl.strip():
                            title = html.unescape(hl.strip())
        except Exception:
            continue

    if ld_texts:
        best_ld = max(ld_texts, key=len)
        best_ld = re.sub(r"[ \t\r\f\v]+", " ", best_ld)
        best_ld = re.sub(r"\n{3,}", "\n\n", best_ld).strip()
        if len(best_ld) >= 220:
            return title, best_ld[:max_chars]

    # 2) <article> / <main> öncelikli temizleme
    body_src = raw
    m_art = re.search(r"<article\b[^>]*>(.*?)</article>", raw, flags=re.DOTALL | re.IGNORECASE)
    if m_art and len(m_art.group(1)) >= 300:
        body_src = m_art.group(1)
    else:
        m_main = re.search(r"<main\b[^>]*>(.*?)</main>", raw, flags=re.DOTALL | re.IGNORECASE)
        if m_main and len(m_main.group(1)) >= 300:
            body_src = m_main.group(1)

    cleaned = re.sub(
        r"<(script|style|noscript|svg|nav|footer|header|aside|form|button)[^>]*>.*?</\1>",
        " ",
        body_src,
        flags=re.DOTALL | re.IGNORECASE,
    )
    cleaned = re.sub(r"<!--.*?-->", " ", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"<(br|p|div|li|tr|h[1-6]|blockquote)[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = html.unescape(re.sub(r"<[^>]+>", " ", cleaned))
    cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    # Gövde çok kısa kaldıysa og:description / meta description ile destekle
    if len(cleaned) < 160:
        m_og = re.search(
            r'<meta[^>]+(?:property=["\']og:description["\']|name=["\']description["\'])[^>]+content=["\']([^"\']+)["\']',
            raw,
            flags=re.IGNORECASE,
        )
        if m_og:
            og_desc = html.unescape(m_og.group(1)).strip()
            if og_desc and og_desc not in cleaned:
                cleaned = f"{og_desc}\n\n{cleaned}".strip()

    return title, cleaned[:max_chars]


def extract_page_links(raw_html: str, base_url: str = "", max_links: int = 20) -> list:
    """
    Web sayfasındaki tıklanabilir bağlantıları (özellikle .srt/.vtt/.zip/.pdf/.torrent indirme
    ve ana içerik bağlantılarını) önceliklendirerek çıkarır.
    """
    raw = (raw_html or "")[:300000]
    cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
    pat = re.compile(r'<a[^>]+href=["\']([^"\'#][^"\']*)["\'][^>]*>(.*?)</a>', re.DOTALL | re.IGNORECASE)

    download_kw = (".srt", ".vtt", ".ass", ".zip", ".rar", ".gz", ".pdf", ".epub", ".torrent", "download", "indir", "subtitle", "altyazi", "altyazı")
    skip_kw = ("javascript:", "mailto:", "tel:", "facebook.com/sharer", "twitter.com/intent", "accounts.google", "login", "signup", "register")

    scored = []
    seen = set()
    for href, inner in pat.findall(cleaned):
        h = html.unescape(href or "").strip()
        if not h or any(sk in h.lower() for sk in skip_kw):
            continue
        abs_u = urljoin(base_url, h) if base_url else h
        if not abs_u.startswith(("http://", "https://")):
            continue
        k = _normalize_url_key(abs_u)
        if not k or k in seen:
            continue
        seen.add(k)
        txt = _clean_html_text(inner)[:140]
        low_blob = (abs_u + " " + txt).lower()
        is_dl = any(dk in low_blob for dk in download_kw)
        if not txt and not is_dl:
            continue
        score = (10 if is_dl else 0) + (2 if len(txt) >= 8 else 0)
        scored.append((score, {"text": txt or os.path.basename(urlparse(abs_u).path) or abs_u, "url": abs_u, "is_download": is_dl}))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:max_links]]


def parse_rss_feed_xml(xml_bytes: bytes, limit: int = 10, source_override: str = "") -> list:
    """RSS/Atom XML içeriğini başlık, link, kaynak yayıncı (source_url), tarih ve özetle ayrıştırır."""
    root = ET.fromstring(xml_bytes)
    items = []
    for el in root.iter():
        tag = el.tag.split("}")[-1].lower()
        if tag not in ("item", "entry"):
            continue
        title = ""
        link = ""
        pub = ""
        desc = ""
        src_name = source_override
        src_url = ""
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
                desc = _clean_html_text(ch.text)[:260]
            elif ct == "source":
                if (ch.text or "").strip():
                    src_name = html.unescape(ch.text.strip())
                if ch.attrib.get("url"):
                    src_url = ch.attrib["url"].strip()
        if title:
            # Google News eski düz base64 linkiyse anında gerçek linke çevir!
            resolved = decode_google_news_base64_url(link) if "news.google.com" in link.lower() else ""
            rec = {
                "title": title,
                "url": resolved or link,
                "published": pub,
                "summary": desc,
            }
            if src_name:
                rec["source"] = src_name
            if src_url:
                rec["source_url"] = src_url
            items.append(rec)
        if len(items) >= limit:
            break
    return items


# ---------------------------------------------------------------------------
# 3) DİKEY UZMAN ARAMALARI (Forum / Görsel / Video / Kitap / Açık Torrent)
# ---------------------------------------------------------------------------

def search_forums(query: str, max_results: int = 10, lang: str = "tr", timeout: int = 10) -> dict:
    """Reddit JSON, Hacker News Algolia, StackOverflow, GitHub Issues ve Linux/TR forumlarında arar."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "forums", "error": "Boş sorgu.", "results": []}
    limit = max(1, min(15, int(max_results or 10)))
    results = []
    seen = set()

    def _add(it: dict):
        k = _normalize_url_key(it.get("url", ""))
        if k and k not in seen:
            seen.add(k)
            results.append(it)

    def _reddit():
        out = []
        try:
            r = requests.get(
                "https://www.reddit.com/search.json",
                params={"q": q, "sort": "relevance", "limit": str(min(8, limit))},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                children = ((r.json().get("data") or {}).get("children") or [])
                for ch in children:
                    d = ch.get("data") or {}
                    title = str(d.get("title") or "").strip()
                    perm = str(d.get("permalink") or "").strip()
                    if not title or not perm:
                        continue
                    out.append({
                        "title": f"[r/{d.get('subreddit', '')}] {title}",
                        "url": f"https://www.reddit.com{perm}",
                        "snippet": str(d.get("selftext") or "")[:240].replace("\n", " "),
                        "score": int(d.get("score") or 0),
                        "comments": int(d.get("num_comments") or 0),
                        "engine": "reddit",
                    })
        except Exception:
            pass
        return out

    def _hn():
        out = []
        try:
            r = requests.get(
                "https://hn.algolia.com/api/v1/search",
                params={"query": q, "tags": "story", "hitsPerPage": str(min(6, limit))},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                for h in (r.json().get("hits") or []):
                    title = str(h.get("title") or "").strip()
                    oid = str(h.get("objectID") or "").strip()
                    url = str(h.get("url") or (f"https://news.ycombinator.com/item?id={oid}" if oid else "")).strip()
                    if title and url:
                        out.append({
                            "title": f"[HN] {title}",
                            "url": url,
                            "discussion_url": f"https://news.ycombinator.com/item?id={oid}" if oid else url,
                            "snippet": f"Points: {h.get('points') or 0} • Comments: {h.get('num_comments') or 0}",
                            "score": int(h.get("points") or 0),
                            "comments": int(h.get("num_comments") or 0),
                            "engine": "hackernews",
                        })
        except Exception:
            pass
        return out

    def _stackoverflow():
        out = []
        try:
            r = requests.get(
                "https://api.stackexchange.com/2.3/search/advanced",
                params={"order": "desc", "sort": "relevance", "q": q, "site": "stackoverflow", "pagesize": str(min(6, limit))},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                for it in (r.json().get("items") or []):
                    title = html.unescape(str(it.get("title") or "").strip())
                    link = str(it.get("link") or "").strip()
                    if title and link:
                        ans = int(it.get("answer_count") or 0)
                        acc = "✓ Çözüldü" if it.get("is_answered") else ""
                        out.append({
                            "title": f"[StackOverflow] {title}",
                            "url": link,
                            "snippet": f"Skor: {it.get('score') or 0} • Yanıt: {ans} {acc}".strip(),
                            "score": int(it.get("score") or 0),
                            "comments": ans,
                            "engine": "stackoverflow",
                        })
        except Exception:
            pass
        return out

    def _web_forums():
        fq = f"{q} (site:reddit.com OR site:technopat.net OR site:bbs.archlinux.org OR site:stackoverflow.com OR site:github.com)"
        return search_google(fq, max_results=min(6, limit), lang=lang, timeout=timeout) or search_brave(fq, max_results=min(6, limit), lang=lang, timeout=timeout)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fn) for fn in (_reddit, _hn, _stackoverflow, _web_forums)]
        for fut in futs:
            try:
                for item in fut.result(timeout=timeout + 2):
                    _add(item)
            except Exception:
                pass

    return {"ok": True, "category": "forums", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_images(query: str, max_results: int = 8, lang: str = "tr", timeout: int = 10) -> dict:
    """Openverse, Wikimedia Commons ve SearXNG üzerinden görsel arar."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "images", "error": "Boş görsel sorgusu.", "results": []}
    limit = max(1, min(12, int(max_results or 8)))
    results = []
    seen = set()

    def _add(it: dict):
        u = str(it.get("image_url") or it.get("url") or "").strip()
        if u and u not in seen:
            seen.add(u)
            results.append(it)

    def _openverse():
        out = []
        try:
            r = requests.get(
                "https://api.openverse.org/v1/images/",
                params={"q": q, "page_size": str(min(8, limit))},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                for it in (r.json().get("results") or []):
                    img_u = str(it.get("url") or "").strip()
                    if not img_u:
                        continue
                    out.append({
                        "title": str(it.get("title") or q).strip(),
                        "image_url": img_u,
                        "thumbnail_url": str(it.get("thumbnail") or img_u),
                        "url": str(it.get("foreign_landing_url") or img_u),
                        "creator": str(it.get("creator") or ""),
                        "license": str(it.get("license") or ""),
                        "width": int(it.get("width") or 0),
                        "height": int(it.get("height") or 0),
                        "engine": "openverse",
                    })
        except Exception:
            pass
        return out

    def _wikimedia():
        out = []
        try:
            r = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": q,
                    "gsrnamespace": "6",
                    "gsrlimit": str(min(8, limit)),
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime",
                    "iiurlwidth": "480",
                    "format": "json",
                },
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                pages = ((r.json().get("query") or {}).get("pages") or {}).values()
                for p in pages:
                    infos = p.get("imageinfo") or []
                    if not infos:
                        continue
                    ii = infos[0]
                    mime = str(ii.get("mime") or "")
                    if not mime.startswith("image/"):
                        continue
                    out.append({
                        "title": str(p.get("title") or "").removeprefix("File:"),
                        "image_url": str(ii.get("url") or ""),
                        "thumbnail_url": str(ii.get("thumburl") or ii.get("url") or ""),
                        "url": str(ii.get("descriptionurl") or ii.get("url") or ""),
                        "width": int(ii.get("width") or 0),
                        "height": int(ii.get("height") or 0),
                        "engine": "wikimedia",
                    })
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [
            ex.submit(_openverse),
            ex.submit(_wikimedia),
            ex.submit(lambda: search_searxng(q, "images", min(6, limit), lang=lang, timeout=min(7, timeout))),
        ]
        for fut in futs:
            try:
                for it in fut.result(timeout=timeout + 2):
                    _add(it)
            except Exception:
                pass

    return {"ok": True, "category": "images", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_videos(query: str, max_results: int = 8, lang: str = "tr", timeout: int = 10) -> dict:
    """SearXNG video + Google/Brave/DDG YouTube video araması (dönen YouTube linkleri fetch_youtube_transcript ile özetlenebilir)."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "videos", "error": "Boş video sorgusu.", "results": []}
    limit = max(1, min(12, int(max_results or 8)))
    results = []
    seen = set()

    def _add(it: dict):
        k = _normalize_url_key(it.get("url", ""))
        if k and k not in seen:
            seen.add(k)
            results.append(it)

    def _yt_google():
        items = search_google(f"{q} site:youtube.com/watch", max_results=limit, lang=lang, timeout=timeout)
        if not items:
            items = search_brave(f"{q} site:youtube.com/watch", max_results=limit, lang=lang, timeout=timeout)
        out = []
        for it in items:
            u = it.get("url", "")
            m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", u)
            if m:
                vid = m.group(1)
                it["thumbnail_url"] = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                it["video_id"] = vid
            it["engine"] = "youtube-google"
            out.append(it)
        return out

    def _yt_ddg():
        items = search_duckduckgo(f"{q} site:youtube.com/watch", max_results=limit, timeout=timeout)
        for it in items:
            m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", it.get("url", ""))
            if m:
                it["thumbnail_url"] = f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
                it["video_id"] = m.group(1)
            it["engine"] = "youtube-ddg"
        return items

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [
            ex.submit(lambda: search_searxng(q, "videos", min(6, limit), lang=lang, timeout=min(6, timeout))),
            ex.submit(_yt_google),
            ex.submit(_yt_ddg),
        ]
        for fut in futs:
            try:
                for it in fut.result(timeout=timeout + 2):
                    _add(it)
            except Exception:
                pass

    return {"ok": True, "category": "videos", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_books(query: str, max_results: int = 10, lang: str = "tr", timeout: int = 10) -> dict:
    """Açık kitaplık ve akademik kaynaklar: Open Library, Project Gutenberg (Gutendex), Internet Archive Texts ve arXiv."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "books", "error": "Boş kitap sorgusu.", "results": []}
    limit = max(1, min(15, int(max_results or 10)))
    results = []
    seen = set()

    def _add(it: dict):
        k = (str(it.get("title") or "").lower()[:60], str(it.get("engine") or ""))
        u = _normalize_url_key(it.get("url", ""))
        if u and u not in seen and k not in seen:
            seen.add(u)
            seen.add(k)
            results.append(it)

    def _openlibrary():
        out = []
        try:
            r = requests.get(
                "https://openlibrary.org/search.json",
                params={"q": q, "limit": str(min(6, limit)), "fields": "key,title,author_name,first_publish_year,cover_i,ia,subject"},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                for d in (r.json().get("docs") or []):
                    title = str(d.get("title") or "").strip()
                    key = str(d.get("key") or "").strip()
                    if not title or not key:
                        continue
                    authors = ", ".join(str(a) for a in (d.get("author_name") or [])[:3])
                    year = d.get("first_publish_year") or ""
                    cov = f"https://covers.openlibrary.org/b/id/{d['cover_i']}-M.jpg" if d.get("cover_i") else ""
                    ia_ids = d.get("ia") or []
                    read_url = f"https://archive.org/details/{ia_ids[0]}" if ia_ids else f"https://openlibrary.org{key}"
                    out.append({
                        "title": title,
                        "authors": authors,
                        "year": str(year),
                        "url": f"https://openlibrary.org{key}",
                        "download_url": read_url,
                        "thumbnail_url": cov,
                        "snippet": f"Yazar: {authors or '—'} • Yıl: {year or '—'}",
                        "engine": "openlibrary",
                    })
        except Exception:
            pass
        return out

    def _gutenberg():
        out = []
        try:
            r = requests.get(
                "https://gutendex.com/books/",
                params={"search": q},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                for b in (r.json().get("results") or [])[: min(5, limit)]:
                    title = str(b.get("title") or "").strip()
                    bid = b.get("id")
                    if not title or not bid:
                        continue
                    authors = ", ".join(str(a.get("name") or "") for a in (b.get("authors") or [])[:2])
                    fmts = b.get("formats") or {}
                    epub = fmts.get("application/epub+zip") or fmts.get("text/html") or fmts.get("text/plain; charset=utf-8") or ""
                    out.append({
                        "title": f"[Gutenberg] {title}",
                        "authors": authors,
                        "url": f"https://www.gutenberg.org/ebooks/{bid}",
                        "download_url": epub,
                        "thumbnail_url": str(fmts.get("image/jpeg") or ""),
                        "snippet": f"Yazar: {authors or '—'} • İndirme: {b.get('download_count') or 0} • Ücretsiz Kamu Malı EPUB/TXT",
                        "engine": "gutenberg",
                    })
        except Exception:
            pass
        return out

    def _archive_books():
        out = []
        try:
            r = requests.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": f"({q}) AND mediatype:texts",
                    "fl[]": ["identifier", "title", "creator", "year", "downloads"],
                    "rows": str(min(5, limit)),
                    "output": "json",
                },
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                docs = ((r.json().get("response") or {}).get("docs") or [])
                for d in docs:
                    ident = str(d.get("identifier") or "").strip()
                    title = str(d.get("title") or ident).strip()
                    if not ident:
                        continue
                    creator = d.get("creator") or ""
                    if isinstance(creator, list):
                        creator = ", ".join(str(x) for x in creator[:2])
                    out.append({
                        "title": f"[Archive.org] {title}",
                        "authors": str(creator),
                        "year": str(d.get("year") or ""),
                        "url": f"https://archive.org/details/{ident}",
                        "download_url": f"https://archive.org/download/{ident}",
                        "torrent_url": f"https://archive.org/download/{ident}/{ident}_archive.torrent",
                        "snippet": f"Yazar: {creator or '—'} • Yıl: {d.get('year') or '—'} • İndirme: {d.get('downloads') or 0}",
                        "engine": "archive.org",
                    })
        except Exception:
            pass
        return out

    def _arxiv():
        out = []
        try:
            r = requests.get(
                "https://export.arxiv.org/api/query",
                params={"search_query": f"all:{q}", "start": "0", "max_results": str(min(4, limit))},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200 and r.content:
                root = ET.fromstring(r.content)
                for entry in root.iter():
                    if entry.tag.split("}")[-1].lower() != "entry":
                        continue
                    title, link, summary, pub = "", "", "", ""
                    authors = []
                    for ch in entry:
                        ct = ch.tag.split("}")[-1].lower()
                        if ct == "title" and ch.text:
                            title = re.sub(r"\s+", " ", ch.text).strip()
                        elif ct == "id" and ch.text:
                            link = ch.text.strip()
                        elif ct == "summary" and ch.text:
                            summary = re.sub(r"\s+", " ", ch.text).strip()[:240]
                        elif ct == "published" and ch.text:
                            pub = ch.text.strip()[:10]
                        elif ct == "author":
                            for ac in ch:
                                if ac.tag.split("}")[-1].lower() == "name" and ac.text:
                                    authors.append(ac.text.strip())
                    if title and link:
                        pdf_u = link.replace("/abs/", "/pdf/") + ".pdf" if "/abs/" in link else link
                        out.append({
                            "title": f"[arXiv] {title}",
                            "authors": ", ".join(authors[:3]),
                            "year": pub[:4],
                            "url": link,
                            "download_url": pdf_u,
                            "snippet": summary,
                            "engine": "arxiv",
                        })
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fn) for fn in (_openlibrary, _gutenberg, _archive_books, _arxiv)]
        for fut in futs:
            try:
                for it in fut.result(timeout=timeout + 2):
                    _add(it)
            except Exception:
                pass

    return {"ok": True, "category": "books", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_open_torrents(query: str, max_results: int = 10, lang: str = "tr", timeout: int = 10) -> dict:
    """
    Açık erişimli / yasal torrent ve magnet araması:
      1) Kullanıcının Ayarlar'da tanımladığı kendi SearXNG sunucusunun `files` kategorisi (varsa 1. sırada!)
      2) Internet Archive açık BitTorrent kataloğu (kitap, belgesel, ses, açık yazılım, veri seti .torrent dosyaları)
      3) Academic Torrents (bilimsel veri setleri, açık yapay zeka modelleri & akademik makaleler)
      4) FOSS / Linux dağıtım torrent araması (Bing RSS + SearXNG)
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "torrents", "error": "Boş torrent sorgusu.", "results": []}
    limit = max(1, min(15, int(max_results or 10)))
    results = []
    seen = set()

    def _add(it: dict):
        k = _normalize_url_key(it.get("torrent_url") or it.get("magnet") or it.get("url") or "")
        if k and k not in seen:
            seen.add(k)
            results.append(it)

    def _searxng_files():
        return search_searxng(q, categories="files", max_results=min(8, limit), lang=lang, timeout=min(7, timeout))

    def _archive_torrents():
        out = []
        try:
            r = requests.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": q,
                    "fl[]": ["identifier", "title", "mediatype", "item_size", "downloads", "year"],
                    "rows": str(min(6, limit)),
                    "output": "json",
                },
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200:
                docs = ((r.json().get("response") or {}).get("docs") or [])
                for d in docs:
                    ident = str(d.get("identifier") or "").strip()
                    if not ident:
                        continue
                    title = str(d.get("title") or ident).strip()
                    mtype = str(d.get("mediatype") or "archive")
                    sz_b = int(d.get("item_size") or 0)
                    sz_str = f"{sz_b / (1024**3):.2f} GB" if sz_b >= 1024**3 else (f"{sz_b / (1024**2):.1f} MB" if sz_b > 0 else "—")
                    t_url = f"https://archive.org/download/{ident}/{ident}_archive.torrent"
                    out.append({
                        "title": f"[Archive.org • {mtype}] {title}",
                        "url": f"https://archive.org/details/{ident}",
                        "torrent_url": t_url,
                        "size": sz_str,
                        "snippet": f"Tür: {mtype} • Boyut: {sz_str} • İndirme: {d.get('downloads') or 0} • Doğrudan .torrent mevcut",
                        "engine": "archive.org-torrent",
                    })
        except Exception:
            pass
        return out

    def _academic_torrents():
        out = []
        try:
            r = requests.get(
                "https://academictorrents.com/browse.php",
                params={"search": q, "format": "json"},
                headers=API_HEADERS,
                timeout=timeout,
            )
            if r.status_code == 200 and r.text.strip().startswith(("{", "[")):
                data = r.json()
                rows = data if isinstance(data, list) else (data.get("results") or [])
                for row in rows[: min(5, limit)]:
                    if not isinstance(row, dict):
                        continue
                    name = str(row.get("name") or row.get("title") or "").strip()
                    ih = str(row.get("infohash") or row.get("hash") or "").strip()
                    if not name or not ih:
                        continue
                    mag = f"magnet:?xt=urn:btih:{ih}&dn={quote_plus(name)}"
                    out.append({
                        "title": f"[AcademicTorrents] {name}",
                        "url": f"https://academictorrents.com/details/{ih}",
                        "torrent_url": f"https://academictorrents.com/download/{ih}.torrent",
                        "magnet": mag,
                        "infohash": ih,
                        "size": str(row.get("size") or ""),
                        "seeders": row.get("seeders"),
                        "engine": "academictorrents",
                    })
        except Exception:
            pass
        return out

    def _foss_torrents():
        fq = f"{q} (site:fosstorrents.com OR site:linuxtracker.org OR site:academictorrents.com)"
        items = search_google(fq, max_results=min(5, limit), lang=lang, timeout=timeout) or search_brave(fq, max_results=min(5, limit), lang=lang, timeout=timeout)
        for it in items:
            it["engine"] = "foss-torrents"
        return items

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fn) for fn in (_searxng_files, _archive_torrents, _academic_torrents, _foss_torrents)]
        for fut in futs:
            try:
                for it in fut.result(timeout=timeout + 2):
                    _add(it)
            except Exception:
                pass

    return {"ok": True, "category": "torrents", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_subtitles(query: str, max_results: int = 10, lang: str = "tr", timeout: int = 10) -> dict:
    """
    Film ve diziler için uzman altyazı araması:
    turkcealtyazi.org, opensubtitles.org, subdl.com, subsource.net, podnapisi.net, yifysubtitles.ch
    kaynaklarında Google + Brave + DuckDuckGo paralel araması yapar.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "category": "subtitles", "error": "Boş altyazı sorgusu.", "results": []}
    limit = max(1, min(15, int(max_results or 10)))
    is_tr = str(lang or "tr").lower().startswith("tr")
    lang_hint = "türkçe altyazı srt" if is_tr else f"{lang} subtitle srt"
    site_q = (
        f"{q} {lang_hint} "
        "(site:turkcealtyazi.org OR site:opensubtitles.org OR site:subdl.com OR site:subsource.net OR site:podnapisi.net OR site:yifysubtitles.ch)"
    )

    results = []
    seen = set()

    def _add(items: list):
        for it in items or []:
            k = _normalize_url_key(it.get("url", ""))
            if k and k not in seen:
                seen.add(k)
                results.append(it)

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [
            ex.submit(search_google, site_q, limit, lang, min(9, timeout)),
            ex.submit(search_brave, site_q, limit, lang, min(9, timeout)),
            ex.submit(search_duckduckgo, f"{q} {lang_hint}", limit, timeout),
        ]
        for fut in futs:
            try:
                _add(fut.result(timeout=timeout + 2))
            except Exception:
                pass

    return {"ok": True, "category": "subtitles", "query": q, "count": len(results[:limit]), "results": results[:limit]}


def search_internet_vertical(
    query: str,
    category: str = "web",
    max_results: int = 8,
    lang: str = "tr",
    engine: str = "auto",
    timeout: int = 10,
) -> dict:
    """Tek noktadan dikey internet araması (web / forums / images / videos / books / torrents / subtitles)."""
    cat = (category or "web").strip().lower()
    if cat in ("forum", "forums", "reddit", "community", "discussion"):
        return search_forums(query, max_results=max_results, lang=lang, timeout=timeout)
    if cat in ("image", "images", "photo", "photos", "resim", "görsel"):
        return search_images(query, max_results=max_results, lang=lang, timeout=timeout)
    if cat in ("video", "videos", "youtube"):
        return search_videos(query, max_results=max_results, lang=lang, timeout=timeout)
    if cat in ("book", "books", "kitap", "paper", "papers", "academic", "arxiv"):
        return search_books(query, max_results=max_results, lang=lang, timeout=timeout)
    if cat in ("torrent", "torrents", "magnet", "files"):
        return search_open_torrents(query, max_results=max_results, lang=lang, timeout=timeout)
    if cat in ("subtitle", "subtitles", "altyazi", "altyazı", "srt"):
        return search_subtitles(query, max_results=max_results, lang=lang, timeout=timeout)
    return multi_engine_web_search(query, max_results=max_results, engine=engine, lang=lang, timeout=timeout)
