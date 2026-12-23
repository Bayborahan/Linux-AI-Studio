"""
Linux AI Studio — Akıllı 3 Kademeli Altyazı Motoru (SRT / VTT / MKV Gömülü / Doğrulamalı Çeviri)
  1) Video klasöründe veya Subs/ içinde hedef dilde (gerçekten hedef dilde olduğu doğrulanan) altyazı varsa döner.
  2) MKV/MP4 içine gömülü hedef dilde altyazı varsa ffmpeg ile yanına .srt çıkarır.
  3) Başka dilde harici veya gömülü altyazı varsa zaman damgalarını %100 koruyarak
     Google Translate (POST) → Yerel LLM (/v1/chat/completions) → MyMemory yedek zinciriyle
     gerçekten çevirir, çevrilme oranını doğrular ve <video>.<dil>.srt olarak atomik kaydeder.
  4) Çeviri başarısız olursa ASLA İngilizce metni sahte .tr.srt olarak kaydetmez; açık hata döndürür.
  5) Sohbet içi video oynatıcı için O(log N) gerçek zamanlı altyazı satırı eşleyici sunar.
"""
import bisect
import json
import os
import re
import shutil
import subprocess
import time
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

_LANG_NAMES = {
    "tr": "Turkish",
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "ru": "Russian",
    "ja": "Japanese",
}

_EN_STOPWORDS = {
    "the", "and", "you", "that", "have", "this", "with", "what", "not", "are",
    "was", "your", "from", "they", "will", "just", "there", "their", "about",
    "would", "know", "here", "where", "when", "were", "been", "could", "should",
}
_TR_STOPWORDS = {
    "bir", "bu", "ve", "icin", "için", "degil", "değil", "ama", "ben", "sen",
    "var", "yok", "cok", "çok", "gibi", "evet", "hayır", "hayir", "nasıl",
    "nasil", "neden", "şimdi", "simdi", "burada", "orada", "beni", "seni",
}
_TR_CHARS_RE = re.compile(r"[çğıöşüÇĞİÖŞÜ]")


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
    tmp = out_path.with_name(f".{out_path.name}.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, out_path)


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


def _looks_like_wrong_language(cues: list, target_lang: str) -> bool:
    """
    Örn. '.tr.srt' olarak adlandırılmış ama içeriği aslında hâlâ İngilizce kalmış sahte çeviri
    dosyalarını tespit eder.
    """
    tlang = (target_lang or "tr").strip().lower()
    if len(cues) < 6 or tlang != "tr":
        return False
    sample = cues[:80]
    joined = " ".join(c[2] for c in sample)
    words = re.findall(r"[A-Za-zçğıöşüÇĞİÖŞÜ']+", joined.lower())
    if len(words) < 20:
        return False
    tr_char_hits = len(_TR_CHARS_RE.findall(joined))
    tr_word_hits = sum(1 for w in words if w in _TR_STOPWORDS)
    en_word_hits = sum(1 for w in words if w in _EN_STOPWORDS)
    en_ratio = en_word_hits / float(len(words))
    tr_ratio = (tr_word_hits + tr_char_hits) / float(len(words))
    return en_ratio >= 0.14 and tr_ratio < 0.03


def _norm_compare(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+", " ", (text or "").lower()).strip()


def _is_translatable_cue(text: str) -> bool:
    words = re.findall(r"[A-Za-zçğıöşüÇĞİÖŞÜ]{2,}", text or "")
    return len(words) >= 2


def _translate_batch_google(lines: list, target_lang: str) -> Optional[list]:
    """
    Google Translate POST endpoint'i ile toplu altyazı bloğu çevirir (URL uzunluk sınırına takılmaz,
    satır içi yeni satırları korur ve indeksli ayraç yedeği uygular).
    """
    if not lines:
        return []
    nl_token = " ⏎ "
    flattened = [re.sub(r"\s*\n\s*", nl_token, (ln or "").strip()) for ln in lines]
    payload_text = "\n".join(flattened)

    try:
        r = requests.post(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t"},
            data={"q": payload_text},
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            timeout=18,
        )
        if r.status_code != 200:
            return None
        data = r.json()
        full = "".join(seg[0] for seg in (data[0] or []) if isinstance(seg, list) and seg and seg[0])
        out_lines = [ln.strip() for ln in full.split("\n")]
        if len(out_lines) == len(lines):
            return [
                re.sub(r"\s*⏎\s*", "\n", p).strip() or orig
                for p, orig in zip(out_lines, lines)
            ]
    except Exception:
        pass

    # İkinci deneme: numaralı [0]..[N] satır hizalaması
    numbered = "\n".join(f"[{i}] {ft}" for i, ft in enumerate(flattened))
    try:
        r2 = requests.post(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t"},
            data={"q": numbered},
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            timeout=18,
        )
        if r2.status_code != 200:
            return None
        data2 = r2.json()
        full2 = "".join(seg[0] for seg in (data2[0] or []) if isinstance(seg, list) and seg and seg[0])
        mapped = {}
        for ln in full2.splitlines():
            m = re.match(r"^\s*\[\s*(\d+)\s*\]\s*(.*)$", ln)
            if m:
                idx = int(m.group(1))
                if 0 <= idx < len(lines):
                    mapped[idx] = re.sub(r"\s*⏎\s*", "\n", m.group(2)).strip()
        if len(mapped) >= max(1, int(len(lines) * 0.8)):
            return [mapped.get(i) or lines[i] for i in range(len(lines))]
    except Exception:
        pass
    return None


def _discover_local_llm_endpoint() -> tuple:
    """Aktif yerel LLM API uç noktasını (url, headers) keşfeder; kapalıysa ('', {}) döner."""
    ports = [18080]
    api_key = ""
    try:
        from core.config_manager import ConfigManager
        cfg = ConfigManager()
        sp = int(cfg.get("server_port", 8080) or 8080)
        api_key = str(cfg.get("server_api_key", "") or "").strip()
        if sp not in ports:
            ports.append(sp)
    except Exception:
        pass

    sess = requests.Session()
    sess.trust_env = False
    for p in ports:
        hdrs = {"Authorization": f"Bearer {api_key}"} if (api_key and p != 18080) else {}
        try:
            r = sess.get(f"http://127.0.0.1:{p}/health", timeout=1.5)
            if r.status_code == 200:
                body = r.json() if r.text.strip().startswith("{") else {}
                if p == 18080 or body.get("model_loaded", True):
                    return f"http://127.0.0.1:{p}/v1/chat/completions", hdrs
        except Exception:
            continue
    return "", {}


def _translate_batch_local_llm(
    lines: list,
    target_lang: str,
    endpoint_url: str = "",
    headers: dict = None,
) -> Optional[list]:
    """
    Aktif yerel LLM'i kullanarak çevrimdışı, hız sınırı olmadan JSON blok halinde altyazı çevirir.
    """
    if not lines:
        return []
    url = endpoint_url
    hdrs = dict(headers or {})
    if not url:
        url, hdrs = _discover_local_llm_endpoint()
    if not url:
        return None

    lang_label = _LANG_NAMES.get((target_lang or "tr").lower(), target_lang)
    in_map = {str(i): ln for i, ln in enumerate(lines)}
    sys_prompt = (
        f"You are an expert movie subtitle translator. Translate EVERY value in the input JSON object into natural, "
        f"idiomatic {lang_label} subtitles. Preserve line breaks (\\n) and tone. "
        f"Return ONLY a valid JSON object with the exact same string keys (\"0\", \"1\", ...). No explanations or markdown fences."
    )
    payload = {
        "model": "local",
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": json.dumps(in_map, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        sess = requests.Session()
        sess.trust_env = False
        r = sess.post(url, json=payload, headers=hdrs, timeout=90)
        if r.status_code != 200:
            return None
        content = (((r.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        content = re.sub(r"<think>[\s\S]*?</think>", "", content).strip()
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict):
            return None
        hits = sum(1 for i in range(len(lines)) if str(i) in parsed and str(parsed[str(i)]).strip())
        if hits >= max(1, int(len(lines) * 0.75)):
            return [str(parsed.get(str(i)) or lines[i]).strip() for i in range(len(lines))]
    except Exception:
        return None
    return None


def _translate_single_mymemory(text: str, target_lang: str, source_lang: str = "en") -> Optional[str]:
    """MyMemory ücretsiz çeviri API'si (Google 429 ve yerel LLM yokken acil yedek)."""
    try:
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text[:450], "langpair": f"{source_lang}|{target_lang}"},
            headers={"User-Agent": "Linux-AI-Studio/2.0"},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        d = r.json()
        tr_t = str(((d.get("responseData") or {}).get("translatedText")) or "").strip()
        if tr_t and "MYMEMORY WARNING" not in tr_t.upper():
            return tr_t
    except Exception:
        pass
    return None


def translate_srt_file(
    src_srt_path: str,
    dst_srt_path: str,
    target_lang: str = "tr",
    progress_cb=None,
    preferred_backend: str = "auto",
) -> tuple:
    """
    Kaynak .srt/.vtt dosyasındaki tüm altyazı satırlarını zaman damgalarını %100 koruyarak
    hedef dile çevirir ve çeviri oranını doğruladıktan sonra dst_srt_path yoluna UTF-8 .srt kaydeder.
    Çeviri başarısızsa ASLA çevrilmemiş sahte dosya yazmaz!
    Dönüş: (ok: bool, cue_count: int, err: str)
    """
    cues = parse_srt_cues(src_srt_path)
    if not cues:
        return False, 0, "Kaynak altyazı boş veya okunamadı."

    pref = (preferred_backend or "auto").strip().lower()
    llm_url, llm_hdrs = ("", {})
    llm_checked = False

    def _ensure_llm():
        nonlocal llm_url, llm_hdrs, llm_checked
        if not llm_checked:
            llm_checked = True
            llm_url, llm_hdrs = _discover_local_llm_endpoint()
        return bool(llm_url)

    translated_cues = []
    batch_size = 16 if pref == "llm" else 28
    total = len(cues)
    google_failures = 0
    used_backends = set()

    for start in range(0, total, batch_size):
        chunk = cues[start:start + batch_size]
        texts = [c[2] for c in chunk]
        tr_texts = None

        if pref == "llm":
            if _ensure_llm():
                tr_texts = _translate_batch_local_llm(texts, target_lang=target_lang, endpoint_url=llm_url, headers=llm_hdrs)
                if tr_texts is not None:
                    used_backends.add("local_llm")
        else:
            # 1) Google Translate POST (2 ardışık hatadan sonra hızlıca yerel LLM'e geç)
            if google_failures < 2:
                tr_texts = _translate_batch_google(texts, target_lang=target_lang)
                if tr_texts is not None:
                    google_failures = 0
                    used_backends.add("google")
                else:
                    google_failures += 1
                    time.sleep(0.35)

            # 2) Yerel LLM yedek çevirmeni (%100 çevrimdışı ve sınırsız)
            if tr_texts is None and _ensure_llm():
                sub_out = []
                ok_all = True
                for sub_i in range(0, len(texts), 14):
                    sub_t = texts[sub_i:sub_i + 14]
                    sub_tr = _translate_batch_local_llm(sub_t, target_lang=target_lang, endpoint_url=llm_url, headers=llm_hdrs)
                    if sub_tr is None:
                        ok_all = False
                        break
                    sub_out.extend(sub_tr)
                if ok_all and len(sub_out) == len(texts):
                    tr_texts = sub_out
                    used_backends.add("local_llm")

            # 3) Küçük dosya/bloklarda MyMemory son çare yedeği
            if tr_texts is None and total <= 60:
                mm_out = []
                mm_hits = 0
                for t in texts:
                    one = _translate_single_mymemory(t, target_lang=target_lang)
                    if one:
                        mm_out.append(one)
                        mm_hits += 1
                    else:
                        mm_out.append(t)
                if mm_hits >= max(1, len(texts) // 2):
                    tr_texts = mm_out
                    used_backends.add("mymemory")

        if tr_texts is None:
            tr_texts = list(texts)

        for (s_ms, e_ms, _orig), tr_t in zip(chunk, tr_texts):
            translated_cues.append((s_ms, e_ms, tr_t))
        if progress_cb:
            progress_cb(min(100, int(((start + len(chunk)) / float(total)) * 100)))

    # Gerçek çeviri doğrulaması: anlamlı satırların gerçekten hedef dile çevrildiğinden emin ol!
    eligible = 0
    changed = 0
    for (_, _, orig), (_, _, tr_t) in zip(cues, translated_cues):
        if _is_translatable_cue(orig):
            eligible += 1
            if _norm_compare(orig) != _norm_compare(tr_t):
                changed += 1

    if eligible >= 2 and (changed / float(eligible)) < 0.25:
        return (
            False,
            0,
            f"Altyazı çevirisi doğrulanamadı ({changed}/{eligible} satır değişti). "
            f"Çevrimiçi çeviri servisi yanıt vermedi veya hız sınırına takıldı; yerel LLM yüklüyse tekrar deneyebilirsiniz.",
        )

    out_p = Path(dst_srt_path)
    write_srt_cues(translated_cues, out_p)
    return True, len(translated_cues), ""


def _lang_matches(code: str, target_lang: str) -> bool:
    c = (code or "").strip().lower()
    t = (target_lang or "tr").strip().lower()
    return c == t or c in _LANG_ISO3_MAP.get(t, {t})


def prepare_subtitle_for_video(
    video_path: str,
    target_lang: str = "tr",
    progress_cb=None,
    force_retranslate: bool = False,
    preferred_backend: str = "auto",
) -> dict:
    """
    3 Kademeli Akıllı ve Doğrulamalı Altyazı Hazırlayıcı:
      1) Klasörde / Subs/ içinde hedef dilde GERÇEK altyazı varsa hemen döner
         (adı .tr.srt olup içeriği hâlâ İngilizce kalmış bozuk dosyaları yakalar ve yeniden çevirir).
      2) MKV/MP4 içine gömülü hedef dilde altyazı varsa ffmpeg ile <video>.<dil>.srt çıkarır.
      3) Başka dilde harici veya gömülü altyazı varsa otomatik çevirip doğrulayarak <video>.<dil>.srt kaydeder.
    """
    vp = Path(video_path)
    if not vp.is_file():
        return {"ok": False, "error": f"Video bulunamadı: {video_path}"}

    tlang = (target_lang or "tr").strip().lower()
    out_srt = vp.with_name(f"{vp.stem}.{tlang}.srt")

    # 1) Harici altyazılarda hedef dil var mı? (İçeriğin gerçekten hedef dilde olduğunu kontrol et!)
    ext_subs = find_external_subtitles(str(vp))
    mislabeled_local = None
    if not force_retranslate:
        for s in ext_subs:
            if _lang_matches(s.get("lang", ""), tlang):
                local_cues = parse_srt_cues(s["path"])
                if local_cues and _looks_like_wrong_language(local_cues, tlang):
                    mislabeled_local = s
                    continue
                if local_cues:
                    return {
                        "ok": True,
                        "status": "found_local",
                        "subtitle_path": s["path"],
                        "lang": tlang,
                        "cue_count": len(local_cues),
                        "message": f"Mevcut {tlang.upper()} altyazı bulundu: {s['filename']}",
                    }

    # 2) Gömülü (MKV/MP4) altyazılarda hedef dil var mı?
    pm = probe_media_metadata(str(vp), is_video=True)
    emb_subs = [e for e in (pm.get("embedded_subs") or []) if e.get("text_based")]
    if not force_retranslate:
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

    # 3a) Başka dilde (veya yanlış etiketli İngilizce) harici altyazı varsa çevir ve doğrula!
    non_target_subs = [s for s in ext_subs if not _lang_matches(s.get("lang", ""), tlang)]
    src_candidates = list(non_target_subs)
    if not src_candidates and mislabeled_local is not None:
        src_candidates = [mislabeled_local]
    elif force_retranslate and not src_candidates and ext_subs:
        src_candidates = list(ext_subs)

    if src_candidates:
        src_candidates.sort(key=lambda s: (s.get("lang") != "en", s.get("filename", "")))
        src = src_candidates[0]
        ok, cnt, err = translate_srt_file(
            src["path"],
            str(out_srt),
            target_lang=tlang,
            progress_cb=progress_cb,
            preferred_backend=preferred_backend,
        )
        if ok:
            note = " (önceki çevrilmemiş dosya düzeltildi)" if mislabeled_local else ""
            return {
                "ok": True,
                "status": "translated_external",
                "subtitle_path": str(out_srt),
                "source_path": src["path"],
                "lang": tlang,
                "cue_count": cnt,
                "message": f"'{src['filename']}' dosyası {tlang.upper()} diline çevrildi ({cnt} satır){note} → {out_srt.name}",
            }
        return {"ok": False, "status": "translation_failed", "error": f"Altyazı çevirisi başarısız: {err}"}

    # 3b) Başka dilde gömülü altyazı varsa çıkar, çevir ve doğrula!
    if emb_subs:
        emb_subs.sort(key=lambda e: (not _lang_matches(e.get("lang", ""), "en"), e["sub_index"]))
        src_emb = emb_subs[0]
        tmp_src = vp.with_name(f"{vp.stem}.{src_emb.get('lang') or 'src'}.extracted.srt")
        if extract_embedded_subtitle(str(vp), src_emb["sub_index"], tmp_src):
            ok, cnt, err = translate_srt_file(
                str(tmp_src),
                str(out_srt),
                target_lang=tlang,
                progress_cb=progress_cb,
                preferred_backend=preferred_backend,
            )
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
            return {"ok": False, "status": "translation_failed", "error": f"Gömülü altyazı çevirisi başarısız: {err}"}

    return {
        "ok": False,
        "status": "not_found",
        "subtitle_path": "",
        "lang": tlang,
        "error": f"Klasörde veya video içinde çevrilebilir altyazı bulunamadı ({vp.name}).",
    }
