"""
Linux AI Studio — Internet Archive & Wayback Machine ("Zaman Makinesi") Motoru
Sıfır ek bağımlılık (saf `requests` + resmi archive.org / web.archive.org API'leri):
  1) `wayback_lookup`: Kapanmış, değişmiş veya silinmiş web sayfalarının belirli bir
     tarih / yıl aralığındaki Wayback Machine CDX arşiv kayıtlarını listeler ve
     seçilen tarihteki temiz makale içeriğini okur.
  2) `internet_archive_search`: Internet Archive (archive.org) açık koleksiyonlarında
     (kitap, dergi, yazılım, ISO, ses, film, veri seti, resmi .torrent dosyaları)
     tarih ve medya türü filtresiyle arama yapar ve dosya bağlantılarını getirir.
"""
import re
from typing import Dict, List
from urllib.parse import quote

import requests

from core.i18n import i18n
from core.web_search_engines import extract_clean_article

_IA_HEADERS = {"User-Agent": "Linux-AI-Studio/2.0 (+InternetArchive-Client)"}
_VALID_MEDIATYPES = {"all", "texts", "software", "audio", "movies", "image", "data", "web"}


def _clean_digits(val: str, max_len: int = 14) -> str:
    return re.sub(r"[^0-9]", "", str(val or ""))[:max_len]


def _format_wb_timestamp(ts: str) -> str:
    d = _clean_digits(ts, 14)
    if len(d) >= 14:
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]} {d[8:10]}:{d[10:12]}"
    if len(d) >= 8:
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return d


def _normalize_target_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        if "." in u and " " not in u:
            u = "https://" + u
    return u


def wayback_lookup(
    url: str,
    year_from: str = "",
    year_to: str = "",
    target_date: str = "",
    read_snapshot: bool = True,
    max_snapshots: int = 8,
    max_chars: int = 8000,
    timeout: int = 14,
) -> dict:
    """
    Wayback Machine Zaman Makinesi:
      - Verilen URL için CDX API üzerinden tarih aralığındaki (year_from..year_to)
        arşivlenmiş 200 OK kopyalarını listeler.
      - `target_date` (örn. '2012', '2014-06-15') verilirse o tarihe en yakın kopyayı bulur.
      - `read_snapshot=True` iken en uygun kopyanın temiz metnini çıkarıp döndürür.
    """
    from core.web_tools import _is_safe_public_url

    norm_url = _normalize_target_url(url)
    if not norm_url:
        return {"ok": False, "error": i18n.pick("Geçerli bir web adresi (URL) girin.", "Please provide a valid URL.")}

    ok_u, err_u = _is_safe_public_url(norm_url)
    if not ok_u:
        return {"ok": False, "url": norm_url, "error": err_u}

    lim = max(1, min(20, int(max_snapshots or 8)))
    ts_from = _clean_digits(year_from, 14)
    ts_to = _clean_digits(year_to, 14)
    ts_target = _clean_digits(target_date, 14)
    if len(ts_to) == 4:
        ts_to += "1231235959"
    if len(ts_from) == 4:
        ts_from += "0101000000"

    snapshots: List[Dict] = []
    seen_ts = set()
    chosen_snap: Dict = {}

    # 1) Belirli bir hedef tarih istendiyse Availability API ile en yakın kaydı nokta atışı bul
    if ts_target:
        try:
            r_av = requests.get(
                "https://archive.org/wayback/available",
                params={"url": norm_url, "timestamp": ts_target},
                headers=_IA_HEADERS,
                timeout=timeout,
            )
            if r_av.status_code == 200:
                closest = ((r_av.json().get("archived_snapshots") or {}).get("closest") or {})
                if closest.get("available") and closest.get("url"):
                    cts = str(closest.get("timestamp") or "")
                    chosen_snap = {
                        "timestamp": cts,
                        "date": _format_wb_timestamp(cts),
                        "archive_url": str(closest["url"]),
                        "original_url": norm_url,
                        "status": str(closest.get("status") or "200"),
                    }
                    snapshots.append(chosen_snap)
                    seen_ts.add(cts)
        except Exception:
            pass

    # 2) Wayback CDX API ile tarih aralığındaki tüm temiz HTML kayıtlarını çek (ay başına 1 özet)
    cdx_params = [
        ("url", norm_url),
        ("output", "json"),
        ("fl", "timestamp,original,statuscode,mimetype"),
        ("filter", "statuscode:200"),
        ("filter", "mimetype:text/html"),
        ("collapse", "timestamp:6"),
        ("limit", str(lim)),
    ]
    if ts_from:
        cdx_params.append(("from", ts_from))
    if ts_to:
        cdx_params.append(("to", ts_to))

    cdx_err = ""
    try:
        r_cdx = requests.get(
            "https://web.archive.org/cdx/search/cdx",
            params=cdx_params,
            headers=_IA_HEADERS,
            timeout=timeout,
        )
        if r_cdx.status_code == 200:
            rows = r_cdx.json() or []
            # İlk satır başlık: ['timestamp', 'original', 'statuscode', 'mimetype']
            for row in rows[1:]:
                if not isinstance(row, list) or len(row) < 2:
                    continue
                ts = str(row[0] or "").strip()
                orig = str(row[1] or norm_url).strip()
                st_code = str(row[2] if len(row) > 2 else "200")
                if not ts or ts in seen_ts:
                    continue
                seen_ts.add(ts)
                snapshots.append({
                    "timestamp": ts,
                    "date": _format_wb_timestamp(ts),
                    "archive_url": f"https://web.archive.org/web/{ts}/{orig}",
                    "original_url": orig,
                    "status": st_code,
                })
                if len(snapshots) >= lim:
                    break
        else:
            cdx_err = f"Wayback CDX HTTP {r_cdx.status_code}"
    except Exception as exc:
        cdx_err = str(exc)

    # 3) CDX boş döndüyse Availability API (en son arşiv kaydı) ile son bir deneme
    if not snapshots:
        try:
            r_last = requests.get(
                "https://archive.org/wayback/available",
                params={"url": norm_url},
                headers=_IA_HEADERS,
                timeout=timeout,
            )
            if r_last.status_code == 200:
                closest = ((r_last.json().get("archived_snapshots") or {}).get("closest") or {})
                if closest.get("available") and closest.get("url"):
                    cts = str(closest.get("timestamp") or "")
                    snapshots.append({
                        "timestamp": cts,
                        "date": _format_wb_timestamp(cts),
                        "archive_url": str(closest["url"]),
                        "original_url": norm_url,
                        "status": str(closest.get("status") or "200"),
                    })
        except Exception:
            pass

    if not snapshots:
        return {
            "ok": False,
            "url": norm_url,
            "snapshots": [],
            "error": cdx_err or i18n.pick(
                "Wayback Machine arşivinde bu URL ve tarih aralığı için kayıt bulunamadı.",
                "No archived snapshots found on Wayback Machine for this URL and date range.",
            ),
        }

    # Hangi kopya okunacak? Hedef tarih seçilmişse o; yoksa aralığın son (en güncel) kopyası
    if not chosen_snap:
        chosen_snap = snapshots[-1]

    result = {
        "ok": True,
        "url": norm_url,
        "snapshot_count": len(snapshots),
        "snapshots": snapshots,
        "selected_snapshot": chosen_snap,
        "title": "",
        "content": "",
    }

    if read_snapshot and chosen_snap.get("archive_url"):
        ts_sel = chosen_snap.get("timestamp", "")
        orig_sel = chosen_snap.get("original_url", norm_url)
        # id_ eki Wayback üst araç çubuğunu çıkarıp saf orijinal HTML'i verir
        raw_wb_url = (
            f"https://web.archive.org/web/{ts_sel}id_/{orig_sel}"
            if ts_sel else chosen_snap["archive_url"]
        )
        try:
            rp = requests.get(raw_wb_url, headers=_IA_HEADERS, timeout=timeout, allow_redirects=True)
            if rp.status_code == 200 and rp.text:
                title, content = extract_clean_article(
                    rp.text,
                    url=chosen_snap["archive_url"],
                    max_chars=max(1000, min(18000, int(max_chars or 8000))),
                )
                result["title"] = title
                result["content"] = content
        except Exception as exc:
            result["read_warning"] = str(exc)

    return result


def internet_archive_search(
    query: str,
    mediatype: str = "all",
    year_from: str = "",
    year_to: str = "",
    include_files: bool = False,
    limit: int = 8,
    timeout: int = 14,
) -> dict:
    """
    Internet Archive (archive.org) resmi Advanced Search API'si ile açık arşiv araması:
      - Kitaplar (`texts`), tarihi/açık yazılımlar (`software`), ses (`audio`),
        kamu malı filmler (`movies`), görseller (`image`), veri setleri (`data`) ve web.
      - Her öğe için detay sayfası ve resmi açık koleksiyon `.torrent` bağlantısı üretir.
      - `include_files=True` ise ilk sonuçların doğrudan dosya listesini (PDF/EPUB/ISO/MP3/.torrent) de ekler.
    """
    q_clean = (query or "").strip()
    if not q_clean:
        return {"ok": False, "error": i18n.pick("Arama sorgusu boş.", "Search query is empty."), "results": []}

    mt = (mediatype or "all").strip().lower()
    if mt not in _VALID_MEDIATYPES:
        mt = "all"
    lim = max(1, min(15, int(limit or 8)))

    # Lucene sorgusunu güvenli biçimde oluştur
    safe_q = re.sub(r"[\r\n]+", " ", q_clean).strip()
    clauses = [f"({safe_q})"]
    if mt != "all":
        clauses.append(f"mediatype:{mt}")
    yf = _clean_digits(year_from, 4)
    yt = _clean_digits(year_to, 4)
    if yf or yt:
        lo = f"{yf}-01-01" if len(yf) == 4 else "*"
        hi = f"{yt}-12-31" if len(yt) == 4 else "*"
        clauses.append(f"date:[{lo} TO {hi}]")

    lucene_q = " AND ".join(clauses)
    params = [
        ("q", lucene_q),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("fl[]", "date"),
        ("fl[]", "mediatype"),
        ("fl[]", "description"),
        ("fl[]", "downloads"),
        ("sort[]", "downloads desc"),
        ("rows", str(lim)),
        ("page", "1"),
        ("output", "json"),
    ]

    try:
        r = requests.get(
            "https://archive.org/advancedsearch.php",
            params=params,
            headers=_IA_HEADERS,
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json() or {}
        resp_obj = data.get("response") or {}
        docs = resp_obj.get("docs") or []
        total_found = int(resp_obj.get("numFound") or len(docs))
    except Exception as exc:
        return {"ok": False, "query": q_clean, "error": str(exc), "results": []}

    results: List[Dict] = []
    for doc in docs[:lim]:
        ident = str(doc.get("identifier") or "").strip()
        if not ident:
            continue
        raw_desc = doc.get("description")
        if isinstance(raw_desc, list):
            raw_desc = " ".join(str(x) for x in raw_desc)
        desc = re.sub(r"<[^>]+>", " ", str(raw_desc or ""))
        desc = re.sub(r"\s+", " ", desc).strip()[:280]

        raw_creator = doc.get("creator")
        if isinstance(raw_creator, list):
            raw_creator = ", ".join(str(x) for x in raw_creator[:3])

        q_ident = quote(ident, safe="")
        item = {
            "identifier": ident,
            "title": str(doc.get("title") or ident).strip(),
            "creator": str(raw_creator or "").strip(),
            "date": str(doc.get("date") or "")[:10],
            "mediatype": str(doc.get("mediatype") or ""),
            "downloads": int(doc.get("downloads") or 0),
            "description": desc,
            "details_url": f"https://archive.org/details/{q_ident}",
            "torrent_url": f"https://archive.org/download/{q_ident}/{q_ident}_archive.torrent",
        }
        results.append(item)

    if include_files and results:
        for item in results[:2]:
            ident = item["identifier"]
            q_ident = quote(ident, safe="")
            try:
                rf = requests.get(
                    f"https://archive.org/metadata/{q_ident}/files",
                    headers=_IA_HEADERS,
                    timeout=min(10, timeout),
                )
                if rf.status_code == 200:
                    flist = (rf.json().get("result") or [])
                    picked = []
                    for f in flist:
                        nm = str(f.get("name") or "")
                        if not nm or nm.endswith(("_meta.xml", "_meta.sqlite", "_files.xml", ".thumb.jpg")):
                            continue
                        ext = nm.lower().rsplit(".", 1)[-1] if "." in nm else ""
                        if ext in ("pdf", "epub", "txt", "mp3", "flac", "ogg", "mp4", "mkv", "iso", "zip", "tar", "gz", "torrent", "djvu"):
                            picked.append({
                                "name": nm,
                                "size_bytes": int(f.get("size") or 0) if str(f.get("size") or "").isdigit() else 0,
                                "download_url": f"https://archive.org/download/{q_ident}/{quote(nm, safe='/')}",
                            })
                        if len(picked) >= 8:
                            break
                    item["files"] = picked
            except Exception:
                pass

    return {
        "ok": True,
        "query": q_clean,
        "mediatype": mt,
        "total_found": total_found,
        "count": len(results),
        "results": results,
    }
