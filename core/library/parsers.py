"""
Linux AI Studio — Kütüphane & Kataloglar Dosya Çözümleyicileri (Sıfır Ağır Bağımlılık)
Desteklenen formatlar:
  - E-Kitaplar: EPUB (ZIP+XHTML), PDF (pdftotext/akış), TXT, MD, FB2, RTF
  - Ofis: DOCX, XLSX, PPTX, ODT, ODS, ODP, CSV, TSV (stdlib zipfile + ElementTree)
  - Müzik: MP3, FLAC, OGG, OPUS, WAV, M4A (ffprobe + dosya adı yedeği)
  - Film & Dizi: MKV, MP4, AVI, WEBM, MOV (sezon/bölüm ayrıştırma + ffprobe + altyazı tarama)
  - Fontlar: TTF, OTF, WOFF, WOFF2, TTC (TTF name tablosu / fc-query)
  - Resimler: PNG, JPG, WEBP, GIF, SVG, AVIF, BMP (Pillow boyut + EXIF)
  - Projeler: Git dalı, dil yığını, README özeti
  - Torrent: Saf Python Bencode (.torrent dosya ağacı, boyut, tracker, infohash)
"""
import csv
import hashlib
import html
import io
import json
import os
import re
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


# ---------------------------------------------------------------------------
# Yardımcı: HTML / XML temizleme
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_NL_RE = re.compile(r"\n{3,}")


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw or "", flags=re.DOTALL | re.IGNORECASE)
    txt = re.sub(r"<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", txt, flags=re.IGNORECASE)
    txt = _TAG_RE.sub(" ", txt)
    txt = html.unescape(txt)
    txt = _WS_RE.sub(" ", txt)
    txt = _NL_RE.sub("\n\n", txt)
    return txt.strip()


# ---------------------------------------------------------------------------
# 1) E-KİTAP ÇÖZÜMLEYİCİ (EPUB / PDF / TXT / MD / FB2)
# ---------------------------------------------------------------------------

def extract_ebook_text(file_path: str, max_chars: int = 32000) -> dict:
    """E-kitap dosyasından meta veriler (başlık, yazar, bölüm sayısı) ve metin içeriği çıkarır."""
    p = Path(file_path)
    ext = p.suffix.lower()
    meta = {"title": p.stem, "author": "", "chapters": 0, "text": "", "format": ext.lstrip(".").upper()}
    if not p.is_file():
        return meta

    try:
        if ext == ".epub":
            with zipfile.ZipFile(p, "r") as zf:
                names = zf.namelist()
                opf_name = next((n for n in names if n.lower().endswith(".opf")), "")
                spine_hrefs = []
                if opf_name:
                    opf_dir = os.path.dirname(opf_name)
                    root = ET.fromstring(zf.read(opf_name))
                    for el in root.iter():
                        tag = el.tag.split("}")[-1].lower()
                        if tag == "title" and (el.text or "").strip() and meta["title"] == p.stem:
                            meta["title"] = el.text.strip()
                        elif tag == "creator" and (el.text or "").strip() and not meta["author"]:
                            meta["author"] = el.text.strip()
                    manifest = {}
                    for el in root.iter():
                        if el.tag.split("}")[-1].lower() == "item":
                            iid = el.attrib.get("id", "")
                            href = el.attrib.get("href", "")
                            mtype = el.attrib.get("media-type", "")
                            if iid and href and ("html" in mtype or href.lower().endswith((".xhtml", ".html", ".htm"))):
                                full_h = os.path.normpath(os.path.join(opf_dir, href)).replace("\\", "/") if opf_dir else href
                                manifest[iid] = full_h
                    for el in root.iter():
                        if el.tag.split("}")[-1].lower() == "itemref":
                            idref = el.attrib.get("idref", "")
                            if idref in manifest:
                                spine_hrefs.append(manifest[idref])
                if not spine_hrefs:
                    spine_hrefs = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

                meta["chapters"] = len(spine_hrefs)
                parts = []
                tot = 0
                for href in spine_hrefs:
                    if href not in names:
                        continue
                    chunk = _strip_html(zf.read(href).decode("utf-8", errors="ignore"))
                    if chunk:
                        parts.append(chunk)
                        tot += len(chunk)
                        if tot >= max_chars:
                            break
                meta["text"] = "\n\n".join(parts)[:max_chars]

        elif ext == ".pdf":
            if shutil.which("pdftotext"):
                r = subprocess.run(
                    ["pdftotext", "-enc", "UTF-8", str(p), "-"],
                    capture_output=True, text=True, timeout=18,
                )
                if r.returncode == 0 and r.stdout:
                    meta["text"] = r.stdout.strip()[:max_chars]
            if not meta["text"]:
                # Hafif saf Python yedek metin çıkarıcı (küçük/sıkıştırmasız PDF'ler için)
                raw = p.read_bytes()[:4 * 1024 * 1024].decode("latin-1", errors="ignore")
                found = re.findall(r"\(([^()]{3,200})\)", raw)
                cleaned = " ".join(s for s in found if sum(ch.isalnum() for ch in s) >= 3)
                meta["text"] = cleaned[:max_chars]

        elif ext == ".fb2":
            root = ET.fromstring(p.read_bytes())
            for el in root.iter():
                t = el.tag.split("}")[-1].lower()
                if t == "book-title" and (el.text or "").strip():
                    meta["title"] = el.text.strip()
            paras = ["".join(el.itertext()).strip() for el in root.iter() if el.tag.split("}")[-1].lower() == "p"]
            meta["text"] = "\n\n".join(x for x in paras if x)[:max_chars]

        else:
            meta["text"] = p.read_text(encoding="utf-8", errors="ignore")[:max_chars]
    except Exception:
        pass
    return meta


# ---------------------------------------------------------------------------
# 2) OFİS BELGESİ ÇÖZÜMLEYİCİ (DOCX / XLSX / PPTX / ODT / ODS / CSV)
# ---------------------------------------------------------------------------

def extract_office_text(file_path: str, max_chars: int = 32000) -> dict:
    """Word, Excel, PowerPoint, LibreOffice ve CSV belgelerinden temiz metin/tablo çıkarır."""
    p = Path(file_path)
    ext = p.suffix.lower()
    out = {"title": p.stem, "format": ext.lstrip(".").upper(), "sheets_or_slides": 0, "text": ""}
    if not p.is_file():
        return out

    try:
        if ext == ".docx":
            with zipfile.ZipFile(p, "r") as zf:
                if "word/document.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("word/document.xml"))
                    paras = []
                    for pe in root.iter():
                        if pe.tag.endswith("}p") or pe.tag == "p":
                            line = "".join(pe.itertext()).strip()
                            if line:
                                paras.append(line)
                    out["text"] = "\n".join(paras)[:max_chars]

        elif ext == ".xlsx":
            with zipfile.ZipFile(p, "r") as zf:
                names = zf.namelist()
                shared = []
                if "xl/sharedStrings.xml" in names:
                    sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sr.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            shared.append("".join(si.itertext()))
                sheets = sorted(n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
                out["sheets_or_slides"] = len(sheets)
                blocks = []
                tot = 0
                for idx, sn in enumerate(sheets, 1):
                    sr = ET.fromstring(zf.read(sn))
                    rows_txt = [f"=== Sayfa {idx} ({os.path.basename(sn)}) ==="]
                    for row_el in sr.iter():
                        if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                            continue
                        vals = []
                        for c_el in row_el:
                            if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                                continue
                            ctype = c_el.attrib.get("t", "")
                            v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                raw_v = v_el.text
                                if ctype == "s":
                                    try:
                                        raw_v = shared[int(raw_v)]
                                    except Exception:
                                        pass
                                vals.append(raw_v)
                            else:
                                is_el = next((ch for ch in c_el if ch.tag.endswith("}is") or ch.tag == "is"), None)
                                if is_el is not None:
                                    vals.append("".join(is_el.itertext()))
                        if any(v.strip() for v in vals):
                            rows_txt.append(" | ".join(vals))
                            tot += sum(len(v) for v in vals) + 3
                            if tot >= max_chars:
                                break
                    blocks.append("\n".join(rows_txt))
                    if tot >= max_chars:
                        break
                out["text"] = "\n\n".join(blocks)[:max_chars]

        elif ext == ".pptx":
            with zipfile.ZipFile(p, "r") as zf:
                slides = sorted(
                    (n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
                    key=lambda x: int(re.search(r"(\d+)", os.path.basename(x)).group(1)),
                )
                out["sheets_or_slides"] = len(slides)
                blocks = []
                for idx, sn in enumerate(slides, 1):
                    sr = ET.fromstring(zf.read(sn))
                    texts = [el.text.strip() for el in sr.iter() if (el.tag.endswith("}t") or el.tag == "t") and (el.text or "").strip()]
                    if texts:
                        blocks.append(f"--- Slayt {idx} ---\n" + "\n".join(texts))
                out["text"] = "\n\n".join(blocks)[:max_chars]

        elif ext in (".odt", ".ods", ".odp"):
            with zipfile.ZipFile(p, "r") as zf:
                if "content.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("content.xml"))
                    lines = []
                    for el in root.iter():
                        t = el.tag.split("}")[-1].lower()
                        if t in ("p", "h", "table-row"):
                            txt = " | ".join(s.strip() for s in el.itertext() if s.strip())
                            if txt:
                                lines.append(txt)
                    out["text"] = "\n".join(lines)[:max_chars]

        elif ext in (".csv", ".tsv"):
            raw = p.read_text(encoding="utf-8", errors="ignore")[:max_chars * 2]
            delim = "\t" if ext == ".tsv" else ","
            reader = csv.reader(io.StringIO(raw), delimiter=delim)
            rows = [" | ".join(r) for _, r in zip(range(400), reader) if any(c.strip() for c in r)]
            out["text"] = "\n".join(rows)[:max_chars]
        else:
            out["text"] = p.read_text(encoding="utf-8", errors="ignore")[:max_chars]
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# 3) MÜZİK & VİDEO (FİLM / DİZİ) META VERİ + SEZON/BÖLÜM + ALTYAZI TARAYICI
# ---------------------------------------------------------------------------

_SERIES_PATTERNS = (
    re.compile(r"(?P<show>.+?)[.\s_-]+[Ss](?P<season>\d{1,2})[.\s_-]*[Ee](?P<ep>\d{1,3})\b"),
    re.compile(r"(?P<show>.+?)[.\s_-]+(?P<season>\d{1,2})x(?P<ep>\d{1,3})\b"),
    re.compile(r"(?P<show>.+?)[.\s_-]+Season[.\s_-]*(?P<season>\d{1,2})[.\s_-]*Episode[.\s_-]*(?P<ep>\d{1,3})\b", re.IGNORECASE),
)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa")


def parse_series_episode(filepath: str) -> dict:
    """Dosya ve üst klasör adından dizi adı, sezon ve bölüm numarasını çıkarır."""
    p = Path(filepath)
    stem = p.stem
    for pat in _SERIES_PATTERNS:
        m = pat.search(stem)
        if m:
            show = re.sub(r"[._]+", " ", m.group("show")).strip(" -_")
            if not show or show.lower().startswith(("season", "sezon", "s0", "s1")):
                show = p.parent.parent.name if p.parent.name.lower().startswith(("season", "sezon", "s0", "s1")) else p.parent.name
            return {
                "is_series": True,
                "series_name": re.sub(r"[._]+", " ", show).strip(),
                "season": int(m.group("season")),
                "episode": int(m.group("ep")),
            }
    return {"is_series": False, "series_name": "", "season": 0, "episode": 0}


def clean_media_title(filename: str) -> tuple:
    """Dosya adından temiz başlık ve (varsa) yıl bilgisini çıkarır."""
    stem = Path(filename).stem
    year = ""
    ym = _YEAR_RE.search(stem)
    if ym:
        year = ym.group(1)
    cleaned = re.sub(
        r"\b(2160p|1080p|720p|480p|4k|uhd|hdr10?|bluray|bdrip|brrip|web[-_.]?dl|webrip|hdtv|x264|x265|hevc|av1|aac|ac3|dts|ddp5\.?1|10bit|remux|proper|repack)\b.*",
        "",
        stem,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[._]+", " ", cleaned).strip(" -_()[]")
    return (cleaned or stem), year


_VIDEO_EXTS_SUB = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".wmv", ".flv")


def find_external_subtitles(video_path: str) -> list:
    """Videoyla aynı klasördeki veya Subs/Subtitles/Altyazı alt klasöründeki altyazıları bulur."""
    vp = Path(video_path)
    if not vp.parent.is_dir():
        return []
    vstem_low = vp.stem.lower()
    search_dirs = [vp.parent]
    for sub_name in ("Subs", "subs", "Subtitles", "subtitles", "SUBS", "Altyazi", "Altyazı", "altyazi", vp.stem):
        sd = vp.parent / sub_name
        if sd.is_dir():
            search_dirs.append(sd)

    # Klasörde tek video dosyası varsa adı farklı olsa da (örn. English.srt) aynı klasördeki altyazıyı eşleştir
    video_count_in_dir = 0
    try:
        for entry in os.scandir(vp.parent):
            if entry.is_file() and entry.name.lower().endswith(_VIDEO_EXTS_SUB):
                video_count_in_dir += 1
    except OSError:
        video_count_in_dir = 0
    single_video_folder = (video_count_in_dir <= 1)

    found = []
    seen = set()
    for d in search_dirs:
        try:
            for entry in os.scandir(d):
                if not entry.is_file():
                    continue
                low = entry.name.lower()
                if not low.endswith(_SUB_EXTS):
                    continue
                # Aynı klasörde birden fazla video varsa video kök adıyla eşleşmeli; tek video varsa tüm altyazıları al
                if d == vp.parent and (not single_video_folder) and not low.startswith(vstem_low[:min(len(vstem_low), 12)]):
                    continue
                ap = os.path.abspath(entry.path)
                if ap in seen:
                    continue
                seen.add(ap)
                lang = infer_subtitle_lang(entry.name)
                found.append({"path": ap, "filename": entry.name, "lang": lang})
        except OSError:
            continue
    return found


def infer_subtitle_lang(filename: str) -> str:
    low = (filename or "").lower()
    if re.search(r"(?:^|[._\-\s])(tr|tur|turkish|turkce|türkçe)(?:$|[._\-\s])", low):
        return "tr"
    if re.search(r"(?:^|[._\-\s])(en|eng|english)(?:$|[._\-\s])", low):
        return "en"
    if re.search(r"(?:^|[._\-\s])(de|deu|ger|german)(?:$|[._\-\s])", low):
        return "de"
    if re.search(r"(?:^|[._\-\s])(fr|fra|fre|french)(?:$|[._\-\s])", low):
        return "fr"
    if re.search(r"(?:^|[._\-\s])(es|spa|spanish)(?:$|[._\-\s])", low):
        return "es"
    if re.search(r"(?:^|[._\-\s])(ru|rus|russian)(?:$|[._\-\s])", low):
        return "ru"
    if re.search(r"(?:^|[._\-\s])(ja|jpn|japanese)(?:$|[._\-\s])", low):
        return "ja"
    return "unknown"


def probe_media_metadata(file_path: str, is_video: bool = False) -> dict:
    """ffprobe varsa ses/video meta verilerini (sanatçı, albüm, süre, çözünürlük, gömülü altyazı) okur."""
    info = {
        "title": "",
        "artist": "",
        "album": "",
        "genre": "",
        "year": "",
        "duration_sec": 0.0,
        "width": 0,
        "height": 0,
        "embedded_subs": [],
    }
    if not shutil.which("ffprobe"):
        return info
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(file_path)],
            capture_output=True, text=True, timeout=6,
        )
        if r.returncode != 0 or not r.stdout:
            return info
        data = json.loads(r.stdout)
        fmt = data.get("format") or {}
        tags = {str(k).lower(): str(v).strip() for k, v in (fmt.get("tags") or {}).items()}
        info["title"] = tags.get("title", "")
        info["artist"] = tags.get("artist") or tags.get("album_artist") or ""
        info["album"] = tags.get("album", "")
        info["genre"] = tags.get("genre", "")
        info["year"] = (tags.get("date") or tags.get("year") or "")[:4]
        try:
            info["duration_sec"] = round(float(fmt.get("duration") or 0.0), 1)
        except Exception:
            pass

        sub_idx = 0
        for st in (data.get("streams") or []):
            ctype = st.get("codec_type", "")
            if ctype == "video" and not info["width"]:
                info["width"] = int(st.get("width") or 0)
                info["height"] = int(st.get("height") or 0)
            elif is_video and ctype == "subtitle":
                stags = {str(k).lower(): str(v).strip() for k, v in (st.get("tags") or {}).items()}
                lang = (stags.get("language") or "und").lower()
                cname = (st.get("codec_name") or "").lower()
                # Metin tabanlı altyazı mı? (subrip/ass/webvtt/mov_text çıkarılıp çevrilebilir)
                text_based = cname in ("subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text")
                info["embedded_subs"].append({
                    "stream_index": int(st.get("index", sub_idx)),
                    "sub_index": sub_idx,
                    "lang": lang,
                    "title": stags.get("title", ""),
                    "codec": cname,
                    "text_based": text_based,
                })
                sub_idx += 1
    except Exception:
        pass
    return info


# ---------------------------------------------------------------------------
# 4) FONT ÇÖZÜMLEYİCİ (TTF / OTF)
# ---------------------------------------------------------------------------

def extract_font_metadata(file_path: str) -> dict:
    p = Path(file_path)
    meta = {"family": p.stem, "style": "Regular", "format": p.suffix.lstrip(".").upper()}
    if shutil.which("fc-query"):
        try:
            r = subprocess.run(
                ["fc-query", "--format=%{family[0]}||%{style[0]}", str(p)],
                capture_output=True, text=True, timeout=3,
            )
            if r.returncode == 0 and "||" in r.stdout:
                fam, sty = r.stdout.strip().split("||", 1)
                if fam.strip():
                    meta["family"] = fam.strip()
                if sty.strip():
                    meta["style"] = sty.strip()
                return meta
        except Exception:
            pass
    # Dosya adından stil çıkarımı
    low = p.stem.lower()
    for sty in ("BoldItalic", "Bold", "Italic", "SemiBold", "Medium", "Light", "Thin", "Black", "ExtraBold"):
        if sty.lower() in low:
            meta["style"] = sty
            break
    return meta


# ---------------------------------------------------------------------------
# 5) RESİM ÇÖZÜMLEYİCİ (Pillow boyut + EXIF)
# ---------------------------------------------------------------------------

def extract_image_metadata(file_path: str) -> dict:
    p = Path(file_path)
    meta = {"width": 0, "height": 0, "format": p.suffix.lstrip(".").upper(), "exif_date": "", "camera": ""}
    if p.suffix.lower() == ".svg":
        return meta
    try:
        from PIL import Image
        with Image.open(p) as im:
            meta["width"], meta["height"] = im.size
            exif = im.getexif() if hasattr(im, "getexif") else None
            if exif:
                meta["exif_date"] = str(exif.get(36867) or exif.get(306) or "")[:19]
                make = str(exif.get(271) or "").strip()
                model = str(exif.get(272) or "").strip()
                meta["camera"] = f"{make} {model}".strip()
    except Exception:
        pass
    return meta


# ---------------------------------------------------------------------------
# 6) PROJE KLASÖRÜ ÇÖZÜMLEYİCİ
# ---------------------------------------------------------------------------

_PROJECT_MARKERS = {
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
    "setup.py": "Python",
    "package.json": "Node.js/JS",
    "tsconfig.json": "TypeScript",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "CMakeLists.txt": "C/C++",
    "Makefile": "C/C++/Make",
    "pubspec.yaml": "Flutter/Dart",
    "pom.xml": "Java",
    "build.gradle": "Java/Kotlin",
    "composer.json": "PHP",
}


def inspect_project_dir(dir_path: str) -> dict:
    p = Path(dir_path)
    langs = []
    for marker, lang in _PROJECT_MARKERS.items():
        if (p / marker).is_file() and lang not in langs:
            langs.append(lang)
    git_branch = ""
    head_f = p / ".git" / "HEAD"
    if head_f.is_file():
        try:
            hd = head_f.read_text(encoding="utf-8", errors="ignore").strip()
            if hd.startswith("ref: refs/heads/"):
                git_branch = hd.split("ref: refs/heads/", 1)[1]
            else:
                git_branch = hd[:8]
        except OSError:
            pass
    readme_excerpt = ""
    for rn in ("README.md", "readme.md", "README.txt", "README"):
        rf = p / rn
        if rf.is_file():
            try:
                readme_excerpt = rf.read_text(encoding="utf-8", errors="ignore")[:1200].strip()
            except OSError:
                pass
            break
    return {
        "name": p.name,
        "languages": langs,
        "git_branch": git_branch,
        "readme_excerpt": readme_excerpt,
    }


# ---------------------------------------------------------------------------
# 7) TORRENT (.torrent) SAF PYTHON BENCODE ÇÖZÜMLEYİCİ
# ---------------------------------------------------------------------------

def _bdecode_at(buf: bytes, idx: int):
    ch = buf[idx:idx + 1]
    if ch == b"i":
        end = buf.index(b"e", idx + 1)
        return int(buf[idx + 1:end]), end + 1
    if ch == b"l":
        idx += 1
        res = []
        while buf[idx:idx + 1] != b"e":
            val, idx = _bdecode_at(buf, idx)
            res.append(val)
        return res, idx + 1
    if ch == b"d":
        idx += 1
        res = {}
        while buf[idx:idx + 1] != b"e":
            k, idx = _bdecode_at(buf, idx)
            v_start = idx
            v, idx = _bdecode_at(buf, idx)
            if k == b"info":
                res[b"_info_raw"] = buf[v_start:idx]
            res[k] = v
        return res, idx + 1
    if ch.isdigit():
        colon = buf.index(b":", idx)
        length = int(buf[idx:colon])
        s_start = colon + 1
        return buf[s_start:s_start + length], s_start + length
    raise ValueError(f"Invalid bencode at {idx}")


def parse_torrent_file(file_path: str) -> dict:
    """Yerel .torrent dosyasından ad, toplam boyut, dosya listesi, tracker ve infohash çıkarır."""
    p = Path(file_path)
    out = {"name": p.stem, "total_bytes": 0, "file_count": 0, "files": [], "tracker": "", "infohash": ""}
    if not p.is_file():
        return out
    try:
        raw = p.read_bytes()
        root, _ = _bdecode_at(raw, 0)
        if not isinstance(root, dict):
            return out
        info = root.get(b"info")
        if isinstance(root.get(b"_info_raw"), bytes):
            out["infohash"] = hashlib.sha1(root[b"_info_raw"]).hexdigest()
        ann = root.get(b"announce")
        if isinstance(ann, bytes):
            out["tracker"] = ann.decode("utf-8", errors="ignore")
        if isinstance(info, dict):
            nm = info.get(b"name.utf-8") or info.get(b"name")
            if isinstance(nm, bytes):
                out["name"] = nm.decode("utf-8", errors="ignore")
            if b"files" in info and isinstance(info[b"files"], list):
                flist = []
                tot = 0
                for fe in info[b"files"]:
                    if not isinstance(fe, dict):
                        continue
                    flen = int(fe.get(b"length") or 0)
                    pparts = [x.decode("utf-8", errors="ignore") for x in (fe.get(b"path.utf-8") or fe.get(b"path") or []) if isinstance(x, bytes)]
                    tot += flen
                    flist.append({"path": "/".join(pparts), "size": flen})
                out["total_bytes"] = tot
                out["file_count"] = len(flist)
                out["files"] = flist[:60]
            else:
                flen = int(info.get(b"length") or 0)
                out["total_bytes"] = flen
                out["file_count"] = 1
                out["files"] = [{"path": out["name"], "size": flen}]
    except Exception:
        pass
    return out
