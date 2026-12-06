"""
Linux AI Studio — Akıllı 3 Kademeli Altyazı Motoru (SRT / VTT / MKV Gömülü / Otomatik Çeviri)
  1) Video klasöründe veya Subs/ içinde hedef dilde altyazı varsa anında döner.
  2) MKV/MP4 içine gömülü hedef dilde altyazı varsa ffmpeg ile yanına .srt çıkarır.
  3) Başka dilde (ör. İngilizce) harici veya gömülü altyazı varsa zaman damgalarını %100 koruyarak
     otomatik hedef dile çevirir ve <video>.<dil>.srt olarak kaydeder.
  4) Sohbet içi video oynatıcı için O(log N) gerçek zamanlı altyazı satırı eşleyici sunar.
"""
import bisect
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import requests

from core.library.parsers import find_external_subtitles, infer_subtitle_lang, probe_media_metadata

_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>|\{\\[^}]+\}")

_LANG_ISO3_MAP = {
    "tr": {"tr", "tur", "turkish"},
    "en": {"en", "eng", "english"},
    "de": {"de", "deu", "ger", "german"},
    "fr": {"fr", "fra", "fre", "french"},
    "es": {"es", "spa", "spanish"},
    "ru": {"ru", "rus", "russian"},
    "ja": {"ja", "jpn", "japanese"},
}


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    ms_pad = (ms + "000")[:3]
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms_pad)


def _fmt_srt_ms(ms: int) -> str:
    ms = max(0, int(ms))
    h = ms // 3600000
    rem = ms % 3600000
    m = rem // 60000
    rem %= 60000
    s = rem // 1000
    rem %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"


def _read_text_auto_encoding(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def parse_srt_cues(sub_path: str) -> list:
    """
    .srt veya .vtt dosyasını [(start_ms, end_ms, clean_text), ...] listesine çevirir.
    """
    p = Path(sub_path)
    if not p.is_file():
        return []
    txt = _read_text_auto_encoding(p).replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", txt)
    cues = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.split("\n") if ln.strip()]
        if not lines:
            continue
        t_idx = -1
        tm = None
        for i, ln in enumerate(lines[:3]):
            m = _TIME_RE.search(ln)
            if m:
                t_idx = i
                tm = m
                break
        if tm is None:
            continue
        start_ms = _to_ms(tm.group(1), tm.group(2), tm.group(3), tm.group(4))
        end_ms = _to_ms(tm.group(5), tm.group(6), tm.group(7), tm.group(8))
        body = "\n".join(lines[t_idx + 1:])
        body = _TAG_STRIP_RE.sub("", body).strip()
        if body:
            cues.append((start_ms, end_ms, body))
    cues.sort(key=lambda x: x[0])
    return cues


def lookup_cue_at(cues: list, pos_ms: int) -> str:
    """Verilen milisaniye konumunda aktif altyazı metnini O(log N) hızla bulur."""
    if not cues:
        return ""
    starts = [c[0] for c in cues]
    idx = bisect.bisect_right(starts, pos_ms) - 1
    if 0 <= idx < len(cues):
        s_ms, e_ms, txt = cues[idx]
        if s_ms <= pos_ms <= e_ms:
            return txt
    return ""


def write_srt_cues(cues: list, out_path: Path):
    lines = []
    for i, (s_ms, e_ms, txt) in enumerate(cues, 1):
        lines.append(f"{i}\n{_fmt_srt_ms(s_ms)} --> {_fmt_srt_ms(e_ms)}\n{txt.strip()}\n")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def extract_embedded_subtitle(video_path: str, sub_index: int, out_srt_path: Path) -> bool:
    """ffmpeg ile MKV/MP4 içine gömülü metin tabanlı altyazıyı .srt dosyasına çıkarır."""
    if not shutil.which("ffmpeg"):
        return False
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(video_path), "-map", f"0:s:{int(sub_index)}", str(out_srt_path)],
            capture_output=True, text=True, timeout=60,
        )
        return r.returncode == 0 and out_srt_path.is_file() and out_srt_path.stat().st_size > 16
    except Exception:
        return False


def _translate_batch_google(lines: list, target_lang: str) -> Optional[list]:
    """Hızlı ücretsiz Google Translate endpoint'i ile toplu altyazı bloğu çevirir (zaman damgalarına dokunmaz)."""
    sep = "\n<<<LAS_SUB_SEP>>>\n"
    joined = sep.join(lines)
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": joined},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        data = r.json()
        full = "".join(seg[0] for seg in (data[0] or []) if isinstance(seg, list) and seg and seg[0])
        parts = re.split(r"\s*<<<\s*LAS_SUB_SEP\s*>>>\s*", full)
        if len(parts) == len(lines):
            return [p.strip() or orig for p, orig in zip(parts, lines)]
    except Exception:
        pass
    return None


def translate_srt_file(src_srt_path: str, dst_srt_path: str, target_lang: str = "tr", progress_cb=None) -> tuple:
    """
    Kaynak .srt/.vtt dosyasındaki tüm altyazı satırlarını zaman damgalarını %100 koruyarak
    hedef dile çevirir ve dst_srt_path yoluna UTF-8 .srt olarak kaydeder.
    Dönüş: (ok: bool, cue_count: int, err: str)
    """
    cues = parse_srt_cues(src_srt_path)
    if not cues:
        return False, 0, "Kaynak altyazı boş veya okunamadı."

    translated_cues = []
    batch_size = 24
    total = len(cues)
    for start in range(0, total, batch_size):
        chunk = cues[start:start + batch_size]
        texts = [c[2] for c in chunk]
        tr_texts = _translate_batch_google(texts, target_lang=target_lang)
        if tr_texts is None:
            # Tekli yedek denemesi
            tr_texts = []
            for t in texts:
                one = _translate_batch_google([t], target_lang=target_lang)
                tr_texts.append(one[0] if one else t)
        for (s_ms, e_ms, _orig), tr_t in zip(chunk, tr_texts):
            translated_cues.append((s_ms, e_ms, tr_t))
        if progress_cb:
            progress_cb(min(100, int(((start + len(chunk)) / float(total)) * 100)))

    out_p = Path(dst_srt_path)
    write_srt_cues(translated_cues, out_p)
    return True, len(translated_cues), ""


def _lang_matches(code: str, target_lang: str) -> bool:
    c = (code or "").strip().lower()
    t = (target_lang or "tr").strip().lower()
    return c == t or c in _LANG_ISO3_MAP.get(t, {t})


def prepare_subtitle_for_video(video_path: str, target_lang: str = "tr", progress_cb=None) -> dict:
    """
    3 Kademeli Akıllı Altyazı Hazırlayıcı:
      1) Klasörde / Subs/ içinde hedef dilde altyazı varsa hemen döner.
      2) MKV/MP4 içine gömülü hedef dilde altyazı varsa ffmpeg ile <video>.<dil>.srt çıkarır.
      3) Başka dilde harici veya gömülü altyazı varsa otomatik çevirip <video>.<dil>.srt kaydeder.
    """
    vp = Path(video_path)
    if not vp.is_file():
        return {"ok": False, "error": f"Video bulunamadı: {video_path}"}

    tlang = (target_lang or "tr").strip().lower()
    out_srt = vp.with_name(f"{vp.stem}.{tlang}.srt")

    # 1) Harici altyazılarda hedef dil var mı?
    ext_subs = find_external_subtitles(str(vp))
    for s in ext_subs:
        if _lang_matches(s.get("lang", ""), tlang):
            return {
                "ok": True,
                "status": "found_local",
                "subtitle_path": s["path"],
                "lang": tlang,
                "message": f"Mevcut {tlang.upper()} altyazı bulundu: {s['filename']}",
            }

    # 2) Gömülü (MKV/MP4) altyazılarda hedef dil var mı?
    pm = probe_media_metadata(str(vp), is_video=True)
    emb_subs = [e for e in (pm.get("embedded_subs") or []) if e.get("text_based")]
    for e in emb_subs:
        if _lang_matches(e.get("lang", ""), tlang):
            if extract_embedded_subtitle(str(vp), e["sub_index"], out_srt):
                return {
                    "ok": True,
                    "status": "extracted_embedded",
                    "subtitle_path": str(out_srt),
                    "lang": tlang,
                    "message": f"Gömülü {tlang.upper()} altyazı çıkarıldı: {out_srt.name}",
                }

    # 3a) Başka dilde harici altyazı varsa (İngilizce öncelikli) çevir ve kaydet!
    if ext_subs:
        ext_subs.sort(key=lambda s: (s.get("lang") != "en", s.get("filename", "")))
        src = ext_subs[0]
        ok, cnt, err = translate_srt_file(src["path"], str(out_srt), target_lang=tlang, progress_cb=progress_cb)
        if ok:
            return {
                "ok": True,
                "status": "translated_external",
                "subtitle_path": str(out_srt),
                "source_path": src["path"],
                "lang": tlang,
                "cue_count": cnt,
                "message": f"'{src['filename']}' dosyası {tlang.upper()} diline çevrildi ({cnt} satır) → {out_srt.name}",
            }
        return {"ok": False, "error": f"Altyazı çevirisi başarısız: {err}"}

    # 3b) Başka dilde gömülü altyazı varsa çıkar, çevir ve kaydet!
    if emb_subs:
        emb_subs.sort(key=lambda e: (not _lang_matches(e.get("lang", ""), "en"), e["sub_index"]))
        src_emb = emb_subs[0]
        tmp_src = vp.with_name(f"{vp.stem}.{src_emb.get('lang') or 'src'}.extracted.srt")
        if extract_embedded_subtitle(str(vp), src_emb["sub_index"], tmp_src):
            ok, cnt, err = translate_srt_file(str(tmp_src), str(out_srt), target_lang=tlang, progress_cb=progress_cb)
            if ok:
                return {
                    "ok": True,
                    "status": "translated_embedded",
                    "subtitle_path": str(out_srt),
                    "source_path": str(tmp_src),
                    "lang": tlang,
                    "cue_count": cnt,
                    "message": f"Gömülü ({src_emb.get('lang', '?').upper()}) altyazı çıkarılıp {tlang.upper()} diline çevrildi ({cnt} satır) → {out_srt.name}",
                }

    return {
        "ok": False,
        "status": "not_found",
        "subtitle_path": "",
        "lang": tlang,
        "error": f"Klasörde veya video içinde çevrilebilir altyazı bulunamadı ({vp.name}).",
    }
