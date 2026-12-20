"""
Linux AI Studio — Resmi Kit Kalibreli Müzik Prompt & Örnekleme Derleyicisi
ACE-Step 1.5 (acestep.cpp), YuE 2 (yue2.cpp), MiniMax Music 3 (minimaxmusic.cpp),
LeVo 2, HeartMuLa ve Cortiq (.cmf) için sade, müdahalesiz ve resmi parametrelere sadık derleyici.
"""
import re

ENGINE_CAPABILITIES = {
    "ace_music": {
        "name": "ACE Music V1 Flash",
        "min_sec": 30,
        "max_sec": 600,
        "ideal_steps": 30,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": ("cover", "style"),
        "ref_hint": "✓ ACE Music V1 Flash: Looped Qwen3.5-2B LM + 2B DiT + 48 kHz Decoder (SheetSage2 ile Cover destekler).",
    },
    "ace_step": {
        "name": "ACE-Step 1.5",
        "min_sec": 30,
        "max_sec": 600,
        "ideal_steps": 8,
        "ideal_steps_sft": 50,
        "ideal_steps_sftturbo": 16,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": ("cover", "style", "extend", "repaint"),
        "ref_hint": "✓ ACE-Step 1.5: Cover, Stil Referansı, Extend ve Repaint modlarının tamamını destekler.",
    },
    "yue2": {
        "name": "YuE 2 (3B MoT)",
        "min_sec": 30,
        "max_sec": 420,
        "ideal_steps": 32,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": ("cover", "style"),
        "ref_hint": "✓ YuE 2: SheetSage2 ile Melodi Cover ve RealAudio Tokenizer ile Stil/Ses Referansını destekler.",
    },
    "minimax_music": {
        "name": "MiniMax Music 3",
        "min_sec": 30,
        "max_sec": 360,
        "ideal_steps": 30,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": (),
        "ref_hint": "ℹ MiniMax Music 3 metin + söz odaklı çalışır (harici referans ses kullanmaz).",
    },
    "levo2": {
        "name": "LeVo 2 (SongGeneration v2)",
        "min_sec": 30,
        "max_sec": 270,
        "ideal_steps": 24,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": (),
        "ref_hint": "ℹ LeVo 2 metin + küçük harfli bölüm sözleriyle çalışır (maks 4 dk 30 sn).",
    },
    "heartmula": {
        "name": "HeartMuLa / MuLaCover",
        "min_sec": 30,
        "max_sec": 600,
        "ideal_steps": 1,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": ("cover", "style", "repaint"),
        "ref_hint": "✓ HeartMuLa: Cover, Stil Referansı ve A-B Bölüm Yenileme (Repaint) destekler.",
    },
    "cortiq": {
        "name": "Cortiq Music (.cmf)",
        "min_sec": 10,
        "max_sec": 360,
        "ideal_steps": 8,
        "ideal_fidelity": 50,
        "ideal_creativity": 50,
        "ref_modes": (),
        "ref_hint": "✓ Cortiq (.cmf): Tek dosya sıfır-kopya mmap müzik sentez motoru.",
    },
}

# Yalnızca tüm modellerin eğitim verisinde güçlü karşılığı bulunan evrensel müzik terimleri
CORE_TR_MUSIC_TERMS = {
    "karanlık tekno": "dark techno",
    "karanlık techno": "dark techno",
    "melodik tekno": "melodic techno",
    "asit tekno": "acid techno",
    "tekno": "techno",
    "epik trans": "uplifting trance",
    "trans müzik": "progressive trance",
    "saykodelik": "psytrance",
    "derin house": "deep house",
    "klasik müzik": "classical orchestral",
    "senfonik": "symphonic orchestral",
    "film müziği": "cinematic orchestral score",
    "caz": "jazz",
    "enstrümantal": "instrumental",
    "sözsüz": "instrumental",
    "vokalsiz": "instrumental",
    "kadın vokal": "female vocals",
    "erkek vokal": "male vocals",
    "düet": "male and female duet",
    "koro": "atmospheric choir",
    "piyano": "grand piano",
    "keman": "violin",
    "yaylılar": "orchestral strings",
    "çello": "cello",
    "flüt": "flute",
    "saksafon": "saxophone",
    "klarnet": "clarinet",
    "trompet": "trumpet",
    "arp": "harp",
    "elektro gitar": "electric guitar",
    "akustik gitar": "acoustic guitar",
    "klasik gitar": "classical guitar",
    "bas gitar": "bass guitar",
    "kontrbas": "double bass",
    "davul": "drums",
    "org": "organ",
    "derin bas": "deep sub-bass",
    "yavaş tempolu": "slow downtempo",
    "orta tempolu": "midtempo",
    "yüksek tempolu": "uptempo driving",
    "hüzünlü": "melancholic",
    "duygusal": "emotional",
    "karanlık": "dark moody",
    "mistik": "mystical ethereal",
    "destansı": "epic cinematic",
    "enerjik": "energetic",
    "rahatlatıcı": "relaxing chillout",
    "hipnotik": "hypnotic",
    "uzay": "cosmic ambient",
    "gece": "nocturnal",
}

GENRE_DURATION_PROFILES = {
    "electronic_chillout": ((180, 270), ("chillout", "downtempo", "psybient", "ambient")),
    "trance_techno":       ((180, 300), ("trance", "psytrance", "techno", "house", "edm")),
    "synthwave":           ((160, 240), ("synthwave", "retrowave", "cyberpunk", "darksynth")),
    "classical":           ((180, 300), ("classical", "symphonic", "orchestral", "cinematic", "piano")),
    "jazz_blues":          ((160, 240), ("jazz", "blues", "bossa nova", "neo-soul")),
    "rock_metal":          ((160, 240), ("metal", "rock", "post-rock")),
    "pop_urban":           ((150, 210), ("pop", "hip hop", "hip-hop", "trap", "rap", "lofi", "lo-fi", "funk")),
}


def translate_offline_music_terms(raw_text: str) -> str:
    """İngilizce istemlere dokunmaz; yalnızca Türkçe müzik terimleri varsa sade evrensel İngilizceye çevirir."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return ""
    has_tr_char = any(c in "çğıöşüÇĞİÖŞÜ" for c in cleaned)
    low = cleaned.lower()
    has_tr_word = any(re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", low) for k in CORE_TR_MUSIC_TERMS)
    if not (has_tr_char or has_tr_word):
        return cleaned

    out = cleaned
    for tr_k, en_v in sorted(CORE_TR_MUSIC_TERMS.items(), key=lambda x: len(x[0]), reverse=True):
        out = re.sub(r"(?<!\w)" + re.escape(tr_k) + r"(?!\w)", en_v, out, flags=re.IGNORECASE)
    return re.sub(r"\s*,\s*,+", ", ", out).strip(" ,")


def strip_mastering_jargon(text: str) -> str:
    """Müzikal tariflere dokunmadan yalnızca dosya/kodek teknik etiketlerini (kbps, kHz, LUFS) temizler."""
    clean = re.sub(
        r"\b(320\s*kbps|256\s*kbps|192\s*kbps|48\s*khz|44\.1\s*khz|-?\d+\s*lufs|lufs)\b",
        "",
        text or "",
        flags=re.IGNORECASE,
    )
    parts = [p.strip(" .;-") for p in clean.split(",") if p.strip(" .;-")]
    return ", ".join(parts)


def detect_vocal_language(lyrics_text: str) -> str:
    """Bölüm etiketlerini ([Verse], [Chorus]) ayıklayarak vokal dilini algılar."""
    raw = (lyrics_text or "").strip()
    if not raw or raw.lower() == "[instrumental]":
        return "unknown"
    clean = re.sub(r"\[[^\]]+\]", " ", raw)
    clean = re.sub(r"\([^)]+\)", " ", clean).strip()
    if not clean:
        return "en"

    if re.search(r"[\u3040-\u30ff]", clean):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", clean):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", clean):
        return "zh"
    if re.search(r"[\u0600-\u06ff]", clean):
        return "ar"
    if re.search(r"[\u0400-\u04ff]", clean):
        return "ru"
    if any(c in "çğıöşüÇĞİÖŞÜ" for c in clean):
        return "tr"

    words = re.findall(r"[a-zA-Zñáéíóúüäöüßàèìòùâêîôû]+", clean.lower())
    if not words:
        return "en"

    lang_markers = {
        "tr": {"bir", "ve", "bu", "ile", "ben", "sen", "biz", "yok", "var", "gece", "ask", "kalbim", "dunya", "ruzgar", "gozlerin", "hayat", "zaman", "sonra", "kadar", "gibi", "icin", "ama", "sanki", "sessiz"},
        "es": {"el", "la", "los", "las", "que", "con", "por", "para", "una", "como", "corazon", "noche", "amor", "alma", "siempre", "vida"},
        "fr": {"le", "la", "les", "des", "une", "dans", "pour", "avec", "sur", "pas", "mon", "ton", "nuit", "coeur", "toujours", "amour"},
        "de": {"der", "die", "das", "und", "ich", "nicht", "mit", "auf", "ein", "eine", "nacht", "herz", "licht", "welt", "durch"},
        "it": {"che", "non", "per", "una", "con", "nel", "della", "notte", "cuore", "amore", "sempre", "vita", "cielo"},
        "en": {"the", "and", "you", "that", "with", "for", "through", "into", "night", "light", "heart", "dream", "shadow", "feel", "wind", "fire", "away", "from"},
    }
    scores = {code: sum(1 for w in words if w in markers) for code, markers in lang_markers.items()}
    best_lang, best_score = max(scores.items(), key=lambda x: x[1])
    return best_lang if best_score >= 2 else "en"


def classify_vocal_intent(prompt: str, lyrics: str = "", vocal_mode: str = "auto") -> str:
    """Kullanıcı niyetini sınıflandırır: instrumental | vocal_fx | female | male | duet | choir | vocals"""
    vm = (vocal_mode or "auto").strip().lower()
    if vm in ("instrumental", "pure_inst"):
        return "instrumental"
    if vm in ("vocal_fx", "ethereal"):
        return "vocal_fx"
    if vm in ("female", "female_vocal"):
        return "female"
    if vm in ("male", "male_vocal"):
        return "male"
    if vm in ("duet", "duet_vocal"):
        return "duet"
    if vm == "choir":
        return "choir"

    lyr_clean = (lyrics or "").strip()
    has_spoken_lyrics = bool(
        lyr_clean
        and lyr_clean.lower() != "[instrumental]"
        and any(ln.strip() and not re.match(r"^\[[^\]]+\]$", ln.strip()) for ln in lyr_clean.splitlines())
    )
    p_low = (prompt or "").lower()

    if not has_spoken_lyrics and re.search(r"\b(instrumental|sözsüz|enstrümantal|vokalsiz)\b", p_low):
        return "instrumental"
    if has_spoken_lyrics:
        if re.search(r"\b(duet|düet)\b", p_low):
            return "duet"
        if re.search(r"\b(female|woman|soprano|kadın)\b", p_low):
            return "female"
        if re.search(r"\b(male|man|baritone|tenor|erkek)\b", p_low):
            return "male"
        return "vocals"

    if re.search(r"\b(choir|koro)\b", p_low):
        return "choir"
    if re.search(r"\b(female|woman|soprano|kadın)\b", p_low):
        return "female"
    if re.search(r"\b(male|man|baritone|tenor|erkek)\b", p_low):
        return "male"
    if re.search(r"\b(singing|singer|vocals?|vocalist|rap|ballad)\b", p_low):
        return "vocals"
    return "instrumental"


def _apply_gentle_vocal_tag(prompt: str, intent: str) -> str:
    """Mevcut metni bozmadan, yalnızca eksikse tek bir temiz pozitif vokal/enstrümantal etiketi ekler."""
    p = (prompt or "").strip()
    if not p:
        return p
    low = p.lower()
    if intent == "instrumental":
        if "instrumental" not in low:
            p = f"{p}, instrumental"
    elif intent == "female":
        if not re.search(r"\b(female|woman|soprano)\b", low):
            p = f"{p}, female vocals"
    elif intent == "male":
        if not re.search(r"\b(male|man|baritone|tenor)\b", low):
            p = f"{p}, male vocals"
    elif intent == "duet":
        if "duet" not in low:
            p = f"{p}, male and female duet"
    elif intent == "choir":
        if "choir" not in low:
            p = f"{p}, atmospheric choir"
    elif intent == "vocal_fx":
        if not any(k in low for k in ("vocal", "voice", "whisper", "chant", "choir")):
            p = f"{p}, ethereal wordless vocal textures"
    return re.sub(r"\s*,\s*,+", ", ", p).strip(" ,")


def sanitize_structured_lyrics(
    lyrics: str, lowercase: bool = False, strip_parenthetical: bool = False, preserve_directives: bool = False
) -> str:
    """Bölüm etiketlerini ([Intro], [Chorus - explosive drop]...) korur; gereksiz kırpma yapmaz."""
    raw = (lyrics or "").strip()
    if not raw or raw.lower() == "[instrumental]":
        return "[instrumental]" if lowercase else "[Instrumental]"

    section_keywords = [
        ("intro", "Intro"), ("pre-chorus", "Pre-Chorus"), ("prechorus", "Pre-Chorus"),
        ("chorus", "Chorus"), ("hook", "Chorus"), ("refrain", "Chorus"),
        ("verse", "Verse"), ("bridge", "Bridge"), ("solo", "Solo"),
        ("build-up", "Build-up"), ("buildup", "Build-up"), ("build", "Build-up"),
        ("drop", "Drop"), ("breakdown", "Breakdown"), ("break", "Breakdown"),
        ("instrumental", "Instrumental"), ("interlude", "Instrumental"), ("inst", "Instrumental"),
        ("outro", "Outro"), ("ending", "Outro"),
    ]
    raw_norm = re.sub(r"\]\s*(?=\[)", "]\n", raw)
    parsed = []
    for ln in raw_norm.splitlines():
        s = ln.strip()
        if not s:
            continue
        m_tag = re.match(r"^\[([^\]]+)\]$", s)
        if m_tag:
            inner_raw = m_tag.group(1).strip()
            if preserve_directives and inner_raw:
                parsed.append(("tag", f"[{inner_raw.lower()}]" if lowercase else f"[{inner_raw}]"))
                continue
            inner_low = inner_raw.lower()
            head_tok = re.sub(r"\s*\d+$", "", re.split(r"(?:[:–—]|\s+-\s+)", inner_low)[0].strip()).strip()
            matched_lbl = next(
                (can for kw, can in section_keywords if head_tok == kw or head_tok.startswith(kw + " ") or head_tok.endswith(" " + kw)),
                None,
            )
            if matched_lbl:
                parsed.append(("tag", f"[{matched_lbl.lower()}]" if lowercase else f"[{matched_lbl}]"))
            elif 1 <= len(inner_raw) <= 28:
                parsed.append(("tag", f"[{inner_low}]" if lowercase else f"[{inner_raw}]"))
            continue
        line_txt = re.sub(r"\([^)]*\)", "", s).strip() if strip_parenthetical else s
        if line_txt:
            parsed.append(("line", line_txt))

    if not any(k == "line" for k, _ in parsed):
        # Kullanıcının yazdığı bölüm etiketlerini ([Intro], [Build-up], [Drop]...) koru!
        tags_only = [val for kind, val in parsed if kind == "tag"]
        if tags_only:
            return "\n\n".join(tags_only)
        return "[instrumental]" if lowercase else "[Instrumental]"

    out_lines = []
    for kind, val in parsed:
        if kind == "tag" and out_lines:
            out_lines.append("")
        out_lines.append(val)
    return "\n".join(out_lines).strip()


def _has_spoken_lyric_lines(lyrics: str) -> bool:
    txt = (lyrics or "").strip()
    if not txt or txt.lower() == "[instrumental]":
        return False
    stripped = re.sub(r"\[[^\]]+\]", "", txt)
    return any(ln.strip() for ln in stripped.splitlines())


def _build_vocal_fallback_lyrics(intent: str, engine_key: str, lowercase: bool = False) -> str:
    """Kullanıcı vokal modu seçip söz kutusunu boş bıraktığında çelişkili [Instrumental] yerine temiz vokal şablonu üretir."""
    if engine_key == "levo2":
        if intent == "choir":
            return "[intro-medium]\n\n[chorus]\nAaah, oooh, ah\nOh, aaah, oooh\n\n[inst-medium]\n\n[chorus]\nAaah, oooh, ah\n\n[outro-medium]"
        if intent == "vocal_fx":
            return "[intro-medium]\n\n[chorus]\nOoh, ah, ooh\nMmm, ah, ooh\n\n[inst-medium]\n\n[outro-medium]"
        return "[intro-medium]\n\n[verse]\nOoh, ah, la la ah\nMmm, oh, ah\n\n[chorus]\nOh, ah, ooh, yeah\nAh, ooh, la la\n\n[outro-medium]"

    def _tg(name: str) -> str:
        return f"[{name.lower()}]" if lowercase else f"[{name}]"

    if intent == "choir":
        return f"{_tg('Intro')}\n\n{_tg('Chorus')}\nAaah, oooh, ah\nOh, aaah, oooh\n\n{_tg('Bridge')}\nAaah, oooh\n\n{_tg('Outro')}"
    if intent == "vocal_fx":
        return f"{_tg('Intro')}\n\n{_tg('Chorus')}\nOoh, ah, ooh\nMmm, ah, ooh\n\n{_tg('Bridge')}\nAh, ooh\n\n{_tg('Outro')}"
    return f"{_tg('Intro')}\n\n{_tg('Verse')}\nOoh, ah, la la ah\nMmm, oh, ah\n\n{_tg('Chorus')}\nOh, ah, ooh\nLa la, ah, ooh\n\n{_tg('Outro')}"


def _inject_drawer_bpm_key(prompt: str, bpm: int, musical_key: str) -> str:
    """Sağ panelden açıkça seçilen BPM ve Müzikal Tonu (promptta zaten yoksa) tek seferde ekler."""
    out = (prompt or "").strip()
    low = out.lower()
    if bpm and int(bpm) > 0 and not re.search(r"\b\d{2,3}\s*bpm\b", low):
        out = f"{out}, {int(bpm)} BPM" if out else f"{int(bpm)} BPM"
        low = out.lower()
    mk = (musical_key or "").strip()
    if mk and mk.lower() != "auto" and mk.lower() not in low:
        out = f"{out}, {mk}" if out else mk
    return out


def _format_yue2_tags(prompt: str, is_inst: bool) -> str:
    """YuE 2 için tam promptu kesmeden ve kelime silmeden temizler (yalnızca tekrarları ayıklar)."""
    clean = strip_mastering_jargon(prompt)
    parts = []
    seen = set()
    for seg in re.split(r"[,;/]+", clean):
        s = seg.strip(" .;-")
        if not s:
            continue
        k = s.lower()
        if k not in seen:
            seen.add(k)
            parts.append(s)
    if is_inst and "instrumental" not in seen:
        parts.append("instrumental")
    return ", ".join(parts)


def _extract_clean_music_tags(prompt: str, max_tags: int = 18, keep_bpm: bool = True) -> list:
    """Virgüllü etiketleri olduğu gibi korur; yalnızca düz uzun cümlelerde bağlaçlardan böler."""
    clean = strip_mastering_jargon(prompt or "")
    if not keep_bpm:
        clean = re.sub(r"\b\d{2,3}\s*bpm\b", "", clean, flags=re.IGNORECASE)
    if "," in clean:
        chunks = re.split(r"[,;/|]+", clean)
    else:
        chunks = re.split(r"[,;/|]+|\s+(?:with|featuring|feat\.|over\s+a|in\s+a)\s+", clean, flags=re.IGNORECASE)
    tags = []
    seen = set()
    for ch in chunks:
        s = ch.strip(" .;-–—")
        if not s:
            continue
        k = re.sub(r"\s+", " ", s.lower())
        if k and len(k) >= 2 and k not in seen:
            seen.add(k)
            tags.append(k)
        if len(tags) >= max_tags:
            break
    return tags


def _infer_tempo_bpm_hint(prompt_low: str) -> int:
    if any(k in prompt_low for k in ("trance", "uplifting", "psytrance", "drum and bass", "dnb")):
        return 136
    if any(k in prompt_low for k in ("techno", "house", "edm", "electro", "dance")):
        return 126
    if any(k in prompt_low for k in ("fast", "high-tempo", "energetic", "upbeat", "driving")):
        return 128
    if any(k in prompt_low for k in ("lounge", "slow", "ballad", "smoky", "ambient", "downtempo", "lo-fi", "lofi", "chill")):
        return 82
    if any(k in prompt_low for k in ("jazz", "swing", "blues", "classical", "waltz")):
        return 96
    return 0


def _format_levo2_prompt_and_lyrics(prompt: str, lyrics: str, is_inst: bool, bpm: int, duration_sec: int) -> tuple:
    raw_low = (prompt or "").lower()
    m_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", raw_low)
    eff_bpm = int(bpm or 0) or (int(m_bpm.group(1)) if m_bpm else _infer_tempo_bpm_hint(raw_low))

    tags = _extract_clean_music_tags(prompt, max_tags=14, keep_bpm=False)
    if is_inst and "instrumental" not in " ".join(tags):
        tags.insert(0, "instrumental")
    p_clean = ", ".join(tags) if tags else (prompt or "").strip()
    if eff_bpm > 0 and "the bpm is" not in p_clean.lower():
        p_clean = f"{p_clean}, the bpm is {eff_bpm}" if p_clean else f"the bpm is {eff_bpm}"

    if is_inst:
        user_tags = re.findall(r"\[[^\]]+\]", lyrics or "")
        if len(user_tags) >= 3:
            mid_cnt = max(1, min(9, len(user_tags) - 2))
            return p_clean, "\n\n".join(["[intro-medium]"] + (["[inst-medium]"] * mid_cnt) + ["[outro-medium]"])
        target_d = min(270, max(60, int(duration_sec or 180)))
        n_mid = max(3, min(9, int(round((target_d - 42) / 24.0))))
        return p_clean, "\n\n".join(["[intro-medium]"] + (["[inst-medium]"] * n_mid) + ["[outro-medium]"])

    tag_map = {
        "intro": "[intro-medium]", "verse": "[verse]", "pre-chorus": "[verse]",
        "chorus": "[chorus]", "bridge": "[bridge]", "solo": "[inst-medium]",
        "instrumental": "[inst-medium]", "inst": "[inst-medium]", "outro": "[outro-medium]",
    }
    out_lines = []
    has_intro = has_outro = has_v = False
    for ln in (lyrics or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m_tag = re.match(r"^\[([^\]]+)\]$", s)
        if m_tag:
            rt = re.sub(r"[\s\-_]*\d+$", "", m_tag.group(1).strip().lower()).replace("-medium", "").replace("-short", "").replace("-long", "").strip()
            mp = tag_map.get(rt)
            if mp:
                has_intro = has_intro or mp == "[intro-medium]"
                has_outro = has_outro or mp == "[outro-medium]"
                has_v = has_v or mp in ("[verse]", "[chorus]", "[bridge]")
                out_lines.append(mp)
            continue
        cl = re.sub(r"\([^)]*\)", "", s).strip()
        if cl:
            if not has_v:
                out_lines.append("[verse]")
                has_v = True
            out_lines.append(cl)
    if not has_intro:
        out_lines = ["[intro-medium]", ""] + out_lines
    if not has_outro:
        out_lines.extend(["", "[outro-medium]"])
    return p_clean, "\n".join(out_lines).strip()


def _format_heartmula_tags(prompt: str, is_inst: bool) -> str:
    tags = _extract_clean_music_tags(prompt, max_tags=18, keep_bpm=True)
    tags = [re.sub(r"\b(\d{2,3})\s+bpm\b", r"\1bpm", t) for t in tags]
    if is_inst and "instrumental" not in " ".join(tags):
        tags.append("instrumental")
    return ",".join(tags[:20])


def resolve_autonomous_duration(prompt: str, lyrics: str, requested_dur: int, creativity_pct: int, engine_key: str) -> int:
    """Elle süre seçildiyse sınır içinde korur; Otonom (0) ise tür/söz yoğunluğuna göre 2.5–4.5 dk hesaplar."""
    cap = ENGINE_CAPABILITIES.get(engine_key, ENGINE_CAPABILITIES["ace_step"])
    min_d, max_d = int(cap["min_sec"]), int(cap["max_sec"])

    if requested_dur and int(requested_dur) > 0:
        return max(min_d, min(max_d, int(requested_dur)))

    # Prompt içinde kullanıcı açıkça "5 dk" / "300 sec" yazmadıysa ve motor otonom süreyi destekliyorsa 0 (modelin kararı) bırak
    p_low_chk = (prompt or "").lower()
    has_explicit_dur = bool(re.search(r"\b\d{1,3}\s*(?:dakika|dk|minute|minutes|min|saniye|sn|second|seconds|sec)\b", p_low_chk))
    if not has_explicit_dur and engine_key in ("ace_music", "ace_step", "yue2", "minimax_music"):
        return 0

    p_low = (prompt or "").lower()
    m_min = re.search(r"\b(\d{1,2})\s*(?:dakika|dk|minute|minutes|min)\b", p_low)
    if m_min:
        return max(min_d, min(max_d, int(m_min.group(1)) * 60))
    m_sec = re.search(r"\b(\d{2,3})\s*(?:saniye|sn|second|seconds|sec)\b", p_low)
    if m_sec:
        return max(min_d, min(max_d, int(m_sec.group(1))))

    g_range = (180, 270)
    best_len = 0
    for _, (dr, aliases) in GENRE_DURATION_PROFILES.items():
        for al in aliases:
            if len(al) > best_len and re.search(r"(?<!\w)" + re.escape(al) + r"(?!\w)", p_low):
                best_len = len(al)
                g_range = dr

    c_ratio = max(0.0, min(1.0, float(creativity_pct) / 100.0))
    calc = int(g_range[0] + (g_range[1] - g_range[0]) * c_ratio)

    clean_lyr = (lyrics or "").strip()
    if clean_lyr and clean_lyr.lower() != "[instrumental]":
        spoken = [ln.strip() for ln in clean_lyr.splitlines() if ln.strip() and not re.match(r"^\[[^\]]+\]$", ln.strip())]
        if spoken:
            n_words = sum(len(ln.split()) for ln in spoken)
            est = int(45 + max(len(spoken) * 7.0, (n_words / 58.0) * 60.0))
            calc = min(calc, max(120, est)) if len(spoken) < 8 else max(calc, min(max_d, est))

    calc = int(round(calc / 10.0) * 10)
    return max(min_d, min(max_d, calc))


def _compute_sampling_numbers(engine_key: str, fidelity: int, creativity: int, model_name: str = "") -> dict:
    """
    Her motorun resmi GitHub çalışma kitindeki kesin örnekleme profilleri (50/50 = resmi varsayılan):
      - ACE-Step 1.5: lm_top_k=0, lm_top_p=0.90, lm_temp=0.85, lm_cfg=2.0, shift=3.0
        * Turbo: DiT CFG 1.0 (8 adım)
        * SFTTurbo50: DiT CFG 1.5 (16 adım)
        * SFT / XL-SFT / Base: DiT CFG 7.0 (50 adım)
      - YuE 2: CFG 1.5, ABC_T 0.65, Sem_T 0.80, RepPen 1.02 / 1.05
      - MiniMax Music 3: LM_CFG 2.0, DiT_CFG 2.0, Temp 0.85, TopP 0.92, TopK 50
    """
    a = max(0.0, min(1.0, float(fidelity) / 100.0))
    c = max(0.0, min(1.0, float(creativity) / 100.0))
    low_m = (model_name or "").lower()

    if engine_key == "ace_step":
        is_sftturbo = "sftturbo" in low_m
        is_pure_turbo = ("turbo" in low_m) and (not is_sftturbo)
        if is_pure_turbo:
            cfg_dit = 1.0
        elif is_sftturbo:
            cfg_dit = round(1.0 + 1.0 * a, 2)       # %50 -> 1.50
        else:
            cfg_dit = round(3.0 + 6.0 * a, 2)       # %50 -> 6.00 (Resmi ACE-Step 1.5 SFT/Base bandı)
        return {
            "cfg_lm": round(1.50 + 1.00 * a, 2),    # %50 -> 2.00 (Resmi HF ACE-Step LM CFG)
            "cfg_dit": cfg_dit,
            "shift": 3.0,                           # Tüm ACE-Step 1.5 varyantlarında resmi 3.0
            "temperature": round(0.65 + 0.40 * c, 2),  # %50 -> 0.85 (Resmi HF ACE-Step LM Temp)
            "top_p": round(0.86 + 0.08 * c, 2),     # %50 -> 0.90
            "top_k": 0,                             # Resmi: 0 (64k 5Hz ses sözlüğünü kesmez!)
            "cover_strength": round(0.55 + 0.30 * a, 2),
        }

    if engine_key == "yue2":
        return {
            "cfg_lm": round(1.15 + 0.70 * a, 2),    # %50 -> 1.50
            "cfg_dit": round(1.15 + 0.70 * a, 2),   # %50 -> 1.50
            "temperature": round(0.72 + 0.16 * c, 2),  # %50 -> 0.80
            "abc_temp": round(0.58 + 0.14 * c, 2),  # %50 -> 0.65
            "top_p": 0.95,
            "top_k": 50,
            "cover_strength": round(0.55 + 0.30 * a, 2),
        }

    if engine_key == "ace_music":
        return {
            "cfg_lm": round(1.20 + 0.60 * a, 2),      # %50 -> 1.50 (Resmi acemusic.cpp guidance)
            "cfg_dit": round(3.50 + 2.00 * a, 2),     # %50 -> 4.50 (Resmi acemusic.cpp cfg)
            "temperature": round(0.75 + 0.20 * c, 2),  # %50 -> 0.85
            "top_p": 0.92,
            "top_k": 50,
            "cover_strength": round(0.55 + 0.30 * a, 2),
        }

    if engine_key == "minimax_music":
        return {
            "cfg_lm": round(1.50 + 1.00 * a, 2),    # %50 -> 2.00
            "cfg_dit": round(1.50 + 1.00 * a, 2),   # %50 -> 2.00
            "temperature": round(0.75 + 0.20 * c, 2),  # %50 -> 0.85
            "top_p": 0.92,
            "top_k": 50,
            "cover_strength": round(0.60 + 0.25 * a, 2),
        }

    if engine_key == "levo2":
        return {
            "cfg_lm": round(1.40 + 1.60 * a, 2),
            "cfg_dit": round(1.20 + 1.80 * a, 2),
            "temperature": round(0.68 + 0.24 * c, 2),
            "top_p": 0.92,
            "top_k": 40,
            "cover_strength": 0.70,
        }

    if engine_key == "heartmula":
        return {
            "cfg_lm": round(1.00 + 1.00 * a, 2),    # %50 -> 1.50 (Resmi HeartMuLa HF varsayılanı)
            "cfg_dit": round(1.00 + 1.00 * a, 2),   # %50 -> 1.50
            "temperature": round(0.70 + 0.60 * c, 2),  # %50 -> 1.00 (Resmi HeartMuLa HF varsayılanı)
            "top_p": 0.95,
            "top_k": 50,
            "repetition_penalty": round(1.08 - 0.06 * c, 2),  # %50 -> 1.05
            "cover_strength": round(0.55 + 0.30 * a, 2),
        }

    return {
        "cfg_lm": round(1.50 + 0.60 * a, 2),
        "cfg_dit": round(1.50 + 0.60 * a, 2),
        "temperature": round(0.70 + 0.25 * c, 2),
        "top_p": 0.92,
        "top_k": 40,
        "cover_strength": 0.70,
    }


def compute_calibrated_params(engine_key: str, fidelity: int = 50, creativity: int = 50, model_name: str = "") -> dict:
    """Geriye dönük uyumluluk: Motor için kalibreli CFG / sıcaklık / top-p / top-k değerlerini döndürür."""
    return _compute_sampling_numbers(engine_key, fidelity, creativity, model_name=model_name)


def describe_engine_params(engine_key: str, fidelity: int, creativity: int, model_name: str = "") -> str:
    """Sol panelde seçili motor için o an gönderilecek resmi kalibreli değerlerin canlı özetini döndürür."""
    s = _compute_sampling_numbers(engine_key, fidelity, creativity, model_name=model_name)
    if engine_key == "ace_music":
        return f"ACE Music Flash • CFG {s['cfg_dit']} • Guidance {s['cfg_lm']} • Temp {s['temperature']} • TopK {s['top_k']}"
    if engine_key == "ace_step":
        return f"ACE-Step • DiT_CFG {s['cfg_dit']} • Shift {s['shift']} • LM_CFG {s['cfg_lm']} • Temp {s['temperature']} • TopK 0"
    if engine_key == "yue2":
        return f"YuE 2 • CFG {s['cfg_dit']} • ABC_T {s['abc_temp']} • Sem_T {s['temperature']} • RepPen 1.05"
    if engine_key == "minimax_music":
        return f"MiniMax 3 • LM_CFG {s['cfg_lm']} • DiT_CFG {s['cfg_dit']} • Temp {s['temperature']} • TopK {s['top_k']}"
    if engine_key == "levo2":
        return f"LeVo 2 • CFG {s['cfg_dit']} • Temp {s['temperature']}"
    if engine_key == "heartmula":
        return f"HeartMuLa • CFG {s['cfg_dit']} • Temp {s['temperature']}"
    return f"{engine_key.upper()} • CFG {s['cfg_dit']} • Temp {s['temperature']}"


def compile_prompt_for_engine(engine_key: str, params: dict) -> dict:
    """
    Sade ve motor-doğal derleyici:
    - raw_prompt=True ise kullanıcının prompt ve sözüne hiç dokunmaz.
    - İngilizce promptları bozmaz; yalnızca Türkçe terimler varsa evrensel İngilizceye çevirir.
    - Olumsuzlama ('no vocals', 'no drums', 'no male') enjeksiyonu YAPMAZ.
    """
    ek = (engine_key or "ace_step").strip().lower()
    raw_mode = bool(params.get("raw_prompt", False))
    raw_prompt = (params.get("prompt") or "").strip()
    raw_lyrics = (params.get("lyrics") or "").strip()
    vocal_mode = params.get("vocal_mode", "auto")
    fidelity = int(params.get("fidelity", 50))
    creativity = int(params.get("creativity", 50))
    req_dur = int(params.get("duration") or 0)
    bpm = int(params.get("bpm") or 0)
    musical_key = str(params.get("musical_key") or "Auto").strip()
    model_name = params.get("model_path", "")
    strict_vram = (str(params.get("vram_profile") or "auto") == "low")

    en_prompt = raw_prompt if raw_mode else translate_offline_music_terms(raw_prompt)
    if bpm <= 0:
        m_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", en_prompt.lower())
        if m_bpm:
            vb = int(m_bpm.group(1))
            if 40 <= vb <= 220:
                bpm = vb

    intent = classify_vocal_intent(f"{raw_prompt} {en_prompt}", raw_lyrics, vocal_mode=vocal_mode)
    is_inst = (intent == "instrumental")
    base_prompt = en_prompt if raw_mode else _apply_gentle_vocal_tag(en_prompt, intent)

    eff_dur = resolve_autonomous_duration(base_prompt, raw_lyrics, req_dur, creativity, ek)
    if ek == "yue2" and strict_vram and eff_dur > 180:
        eff_dur = 180

    compiled_prompt = base_prompt
    compiled_lyrics = raw_lyrics
    use_cot_caption = False
    infinite_mode = False

    has_user_spoken = _has_spoken_lyric_lines(raw_lyrics)
    user_struct_tags_only = (not has_user_spoken) and bool(re.search(r"\[[^\]]+\]", raw_lyrics or ""))

    if ek in ("ace_step", "ace_music"):
        if is_inst:
            if user_struct_tags_only:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=False, preserve_directives=True)
            else:
                compiled_lyrics = "[Instrumental]"
        else:
            if has_user_spoken or raw_mode:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=False, preserve_directives=True)
            else:
                compiled_lyrics = _build_vocal_fallback_lyrics(intent, ek, lowercase=False)
        if is_inst and (not raw_mode) and "instrumental" not in compiled_prompt.lower():
            compiled_prompt = f"{compiled_prompt}, instrumental" if compiled_prompt else "instrumental"
        # Kullanıcı arayüzden açıkça CoT seçtiyse ona uy; belirtilmediyse kısa fikirlerde (<=10 kelime) otomatik aç
        if "use_cot" in params and params.get("use_cot") is not None:
            use_cot_caption = (not raw_mode) and bool(params.get("use_cot"))
        else:
            word_cnt = len(compiled_prompt.split())
            use_cot_caption = (not raw_mode) and (0 < word_cnt <= 10)

    elif ek == "yue2":
        p_yue = raw_prompt if raw_mode else _inject_drawer_bpm_key(base_prompt, bpm, musical_key)
        compiled_prompt = p_yue if raw_mode else _format_yue2_tags(p_yue, is_inst)
        if is_inst:
            if user_struct_tags_only:
                compiled_lyrics = sanitize_structured_lyrics(raw_lyrics, lowercase=True)
            else:
                yue_plan_dur = max(90, eff_dur or (180 if strict_vram else 210))
                n_inst = max(3, min(10, int(round(yue_plan_dur / 35.0))))
                tags = ["[intro]"] + ["[bridge]" if (i > 0 and i == n_inst // 2) else "[instrumental]" for i in range(n_inst)] + ["[outro]"]
                compiled_lyrics = "\n\n".join(tags)
        else:
            if has_user_spoken or raw_mode:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=True)
            else:
                compiled_lyrics = _build_vocal_fallback_lyrics(intent, ek, lowercase=True)

    elif ek == "minimax_music":
        compiled_prompt = raw_prompt if raw_mode else _inject_drawer_bpm_key(base_prompt, bpm, musical_key)
        if is_inst:
            if user_struct_tags_only:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=False, preserve_directives=True)
            else:
                mm_plan_dur = max(90, eff_dur or 180)
                n_mid = max(3, min(8, int(round(mm_plan_dur / 45.0))))
                compiled_lyrics = "\n\n".join(["[Intro]"] + (["[Instrumental]"] * n_mid) + ["[Outro]"])
        else:
            if has_user_spoken or raw_mode:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=False, preserve_directives=True)
            else:
                compiled_lyrics = _build_vocal_fallback_lyrics(intent, ek, lowercase=False)

    elif ek == "levo2":
        p_levo_in = raw_prompt if raw_mode else _inject_drawer_bpm_key(base_prompt, 0, musical_key)
        if (not is_inst) and (not has_user_spoken) and (not raw_mode):
            eff_lyr_in = _build_vocal_fallback_lyrics(intent, ek, lowercase=True)
            compiled_prompt, _ = _format_levo2_prompt_and_lyrics(p_levo_in, "", True, bpm, eff_dur or 180)
            compiled_lyrics = eff_lyr_in
        else:
            compiled_prompt, compiled_lyrics = _format_levo2_prompt_and_lyrics(p_levo_in, raw_lyrics, is_inst, bpm, eff_dur or 180)

    elif ek == "heartmula":
        p_hm = raw_prompt if raw_mode else _inject_drawer_bpm_key(base_prompt, bpm, musical_key)
        compiled_prompt = p_hm if raw_mode else _format_heartmula_tags(p_hm, is_inst)
        if is_inst:
            compiled_lyrics = sanitize_structured_lyrics(raw_lyrics, lowercase=False, strip_parenthetical=True) if user_struct_tags_only else "[Instrumental]"
        else:
            if has_user_spoken or raw_mode:
                compiled_lyrics = raw_lyrics if raw_mode else sanitize_structured_lyrics(raw_lyrics, lowercase=False, strip_parenthetical=True)
            else:
                compiled_lyrics = _build_vocal_fallback_lyrics(intent, ek, lowercase=False)
        infinite_mode = (eff_dur > 240)

    elif ek == "cortiq":
        compiled_prompt = raw_prompt if raw_mode else _inject_drawer_bpm_key(base_prompt, bpm, musical_key)
        compiled_lyrics = "" if is_inst else (sanitize_structured_lyrics(raw_lyrics, lowercase=True) if has_user_spoken else _build_vocal_fallback_lyrics(intent, ek, lowercase=True))

    samp = _compute_sampling_numbers(ek, fidelity, creativity, model_name=model_name)
    vocal_lang = "unknown" if is_inst else (detect_vocal_language(compiled_lyrics) or "en")

    yue_ctx_limit = 24576
    yue_dur_eff = max(60, eff_dur or (180 if strict_vram else 240))
    abc_max_tok = 2048 if strict_vram else min(3584, max(2048, int(yue_dur_eff * 10)))
    if strict_vram:
        sem_max_tok = min(12288, max(7000, int(yue_dur_eff * 56)))
        yue_max_seq = min(yue_ctx_limit, max(16384, sem_max_tok + abc_max_tok + 1024))
    else:
        yue_max_seq = min(yue_ctx_limit, max(18432, int(yue_dur_eff * 56) + abc_max_tok + 1536))
        sem_max_tok = max(9000, min(19500, yue_max_seq - abc_max_tok - 1280))

    abc_sampling = {
        "temperature": samp.get("abc_temp", 0.65),
        "top_p": 0.90,
        "top_k": 30,
        "repetition_penalty": 1.02,
        "penalty_window": 64,
        "max_tokens": abc_max_tok,
    }
    semantic_sampling = {
        "temperature": samp["temperature"],
        "top_p": 0.95,
        "top_k": 50,
        "repetition_penalty": 1.05,
        "penalty_window": 64,
        "max_tokens": sem_max_tok,
    }

    neg_prompt = (params.get("negative_prompt") or "").strip()
    timesig_raw = str(params.get("timesignature") or "").strip()
    timesig = "" if timesig_raw.lower() in ("", "auto", "otomatik") else timesig_raw

    return {
        "prompt": compiled_prompt,
        "negative_prompt": neg_prompt,
        "lyrics": compiled_lyrics,
        "duration": eff_dur,
        "bpm": bpm,
        "musical_key": musical_key,
        "timesignature": timesig,
        "repetition_penalty": samp.get("repetition_penalty", 1.05),
        "vocal_intent": intent,
        "is_instrumental": is_inst,
        "vocal_language": vocal_lang,
        "cfg_lm": samp["cfg_lm"],
        "cfg_dit": samp["cfg_dit"],
        "shift": samp.get("shift", 3.0),
        "temperature": samp["temperature"],
        "top_p": samp["top_p"],
        "top_k": samp["top_k"],
        "cover_strength": samp["cover_strength"],
        "abc_sampling": abc_sampling,
        "semantic_sampling": semantic_sampling,
        "yue_max_seq": yue_max_seq,
        "use_cot_caption": use_cot_caption,
        "infinite_mode": infinite_mode,
    }


def analyze_lyrics_duration_fit(
    prompt: str,
    lyrics: str,
    target_dur: int = 0,
    bpm: int = 0,
    vocal_mode: str = "auto",
    engine_key: str = "ace_step",
) -> dict:
    """
    Şarkı sözü yoğunluğu (kelime/satır/bölüm) ile hedef süre arasındaki uyumu hesaplar.
    Müzik modellerinde mırıldanma, söz yutma veya erken kesilme riskini önceden bildirir.
    """
    cap = ENGINE_CAPABILITIES.get(engine_key, ENGINE_CAPABILITIES["ace_step"])
    min_d, max_d = int(cap["min_sec"]), int(cap["max_sec"])

    raw_lyr = (lyrics or "").strip()
    if not raw_lyr or raw_lyr.lower() == "[instrumental]":
        return {
            "word_count": 0,
            "line_count": 0,
            "section_count": 0,
            "recommended_sec": 0,
            "status": "empty",
            "summary_tr": "",
            "summary_en": "",
        }

    tags = re.findall(r"\[([^\]]+)\]", raw_lyr)
    spoken = [
        ln.strip() for ln in raw_lyr.splitlines()
        if ln.strip() and not re.match(r"^\[[^\]]+\]$", ln.strip())
    ]
    word_count = sum(len(re.findall(r"\S+", ln)) for ln in spoken)
    line_count = len(spoken)
    section_count = len(tags)

    if line_count == 0:
        # Yalnızca bölüm etiketleri ([Intro], [Build-up], [Drop]...)
        est_sec = max(min_d, min(max_d, int(round((max(2, section_count) * 28) / 10.0) * 10)))
        status = "ok"
        if target_dur and target_dur > 0:
            if target_dur < est_sec * 0.65:
                status = "tight"
            elif target_dur > est_sec * 1.75:
                status = "loose"
        return {
            "word_count": 0,
            "line_count": 0,
            "section_count": section_count,
            "recommended_sec": est_sec,
            "status": status,
            "summary_tr": f"{section_count} bölüm etiketi • önerilen ~{est_sec} sn",
            "summary_en": f"{section_count} section tags • suggested ~{est_sec}s",
        }

    eff_bpm = int(bpm or 0)
    if eff_bpm <= 0:
        m_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", (prompt or "").lower())
        if m_bpm:
            eff_bpm = int(m_bpm.group(1))
    if eff_bpm <= 0:
        eff_bpm = _infer_tempo_bpm_hint((prompt or "").lower()) or 108

    # Tempoya göre okuma hızı: 108 BPM ≈ 58 kelime/dk
    wpm = max(44.0, min(88.0, 58.0 * ((eff_bpm / 108.0) ** 0.45)))
    inst_breaks = sum(1 for t in tags if any(k in t.lower() for k in ("intro", "outro", "inst", "solo", "drop", "break")))
    raw_est = 22.0 + (inst_breaks * 8.0) + max((word_count / wpm) * 60.0, line_count * 4.2)
    rec_sec = max(min_d, min(max_d, int(round(raw_est / 10.0) * 10)))

    status = "ok"
    note_tr = f"~{word_count} kelime ({line_count} satır) ≈ {rec_sec} sn"
    note_en = f"~{word_count} words ({line_count} lines) ≈ {rec_sec}s"
    if target_dur and int(target_dur) > 0:
        td = int(target_dur)
        if td < rec_sec * 0.72:
            status = "tight"
            note_tr = f"⚠ Sözler {td} sn için sıkışık (~{word_count} kelime ≈ {rec_sec} sn önerilir)"
            note_en = f"⚠ Lyrics tight for {td}s (~{word_count} words ≈ {rec_sec}s suggested)"
        elif td > rec_sec * 1.55:
            status = "loose"
            note_tr = f"ℹ Sözler {td} sn için kısa (~{word_count} kelime ≈ {rec_sec} sn; kalan kısım enstrümantal olabilir)"
            note_en = f"ℹ Lyrics short for {td}s (~{word_count} words ≈ {rec_sec}s; remainder may stay instrumental)"
        else:
            note_tr = f"✓ Söz–süre dengeli (~{word_count} kelime • {td} sn)"
            note_en = f"✓ Lyrics–duration balanced (~{word_count} words • {td}s)"

    return {
        "word_count": word_count,
        "line_count": line_count,
        "section_count": section_count,
        "recommended_sec": rec_sec,
        "status": status,
        "summary_tr": note_tr,
        "summary_en": note_en,
    }


def detect_prompt_conflicts(
    prompt: str,
    lyrics: str = "",
    bpm: int = 0,
    vocal_mode: str = "auto",
    target_dur: int = 0,
    engine_key: str = "ace_step",
) -> list:
    """Prompt, sözler, BPM ve vokal modu arasındaki model-bozucu çelişkileri tespit eder."""
    conflicts = []
    p_low = (prompt or "").lower()
    vm = (vocal_mode or "auto").strip().lower()
    has_spoken = _has_spoken_lyric_lines(lyrics)

    # 1. BPM çelişkisi
    m_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", p_low)
    if m_bpm and bpm and int(bpm) > 0:
        p_bpm = int(m_bpm.group(1))
        if 40 <= p_bpm <= 220 and abs(p_bpm - int(bpm)) >= 8:
            conflicts.append({
                "code": "bpm_mismatch",
                "severity": "warn",
                "tr": f"BPM çelişkisi: Promptta {p_bpm} BPM yazıyor, panelde {int(bpm)} BPM seçili.",
                "en": f"BPM conflict: prompt specifies {p_bpm} BPM while panel is set to {int(bpm)} BPM.",
            })

    # 2. Enstrümantal mod + konuşulan şarkı sözü çelişkisi
    if has_spoken and (vm in ("instrumental", "pure_inst") or (vm == "auto" and re.search(r"\b(instrumental|enstrümantal|sözsüz)\b", p_low))):
        conflicts.append({
            "code": "instrumental_with_lyrics",
            "severity": "warn",
            "tr": "Enstrümantal seçimle birlikte şarkı sözü girilmiş — sözler yok sayılabilir veya karışabilir.",
            "en": "Instrumental mode conflicts with written lyrics — lyrics may be ignored or garbled.",
        })

    # 3. Vokal cinsiyet çelişkisi
    if vm in ("female", "female_vocal") and re.search(r"\b(male vocals?|male singer|baritone|erkek vokal)\b", p_low):
        conflicts.append({
            "code": "vocal_gender_mismatch",
            "severity": "warn",
            "tr": "Vokal modu Kadın seçili ama promptta Erkek vokal geçiyor.",
            "en": "Vocal mode is Female while prompt requests male vocals.",
        })
    elif vm in ("male", "male_vocal") and re.search(r"\b(female vocals?|female singer|soprano|kadın vokal)\b", p_low):
        conflicts.append({
            "code": "vocal_gender_mismatch",
            "severity": "warn",
            "tr": "Vokal modu Erkek seçili ama promptta Kadın vokal geçiyor.",
            "en": "Vocal mode is Male while prompt requests female vocals.",
        })

    # 4. Söz–Süre uyumsuzluğu
    fit = analyze_lyrics_duration_fit(prompt, lyrics, target_dur=target_dur, bpm=bpm, vocal_mode=vocal_mode, engine_key=engine_key)
    if fit["status"] in ("tight", "loose"):
        conflicts.append({
            "code": f"duration_{fit['status']}",
            "severity": "warn" if fit["status"] == "tight" else "info",
            "tr": fit["summary_tr"],
            "en": fit["summary_en"],
        })

    return conflicts

