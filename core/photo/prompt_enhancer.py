import re
import requests
from typing import Tuple
from PyQt6.QtCore import QThread, pyqtSignal

TR_EN_KEYWORDS = [
    (r"\b(gözlük|gozluk)\b", "stylish modern eyeglasses with thin black frames and anti-reflective lenses"),
    (r"\b(güneş gözlüğü|gunes gozlugu)\b", "high-end dark sunglasses with subtle natural reflections"),
    (r"\b(yüz|yuz|çehre)\b", "natural facial features, realistic skin texture"),
    (r"\b(kadın|kadin|bayan)\b", "portrait of a woman, natural expression"),
    (r"\b(erkek|adam)\b", "portrait of a man, confident natural expression"),
    (r"\b(saç|sac)\b", "finely detailed realistic hair strands with natural highlights"),
    (r"\b(sakallı|sakalli|sakal)\b", "well-groomed neat beard with natural texture"),
    (r"\b(gülümse|gulumse|gülen)\b", "warm subtle authentic smile"),
    (r"\b(takım elbise|takim elbise)\b", "tailored modern charcoal suit, crisp formal attire"),
    (r"\b(arka plan|arkaplan)\b", "tasteful cinematic background, natural depth of field"),
    (r"\b(gece|karanlık)\b", "atmospheric night scene, moody ambient lighting"),
    (r"\b(gün batımı|gun batimi|altın saat)\b", "golden hour lighting, warm directional sunlight"),
    (r"\b(sinematik|dramatik)\b", "cinematic film still, 35mm photography, dramatic lighting"),
    (r"\b(stüdyo|studyo)\b", "professional studio portrait, softbox lighting, clean backdrop"),
    (r"\b(siyah beyaz)\b", "high-contrast black and white photography"),
    (r"\b(yağmur|yagmur)\b", "rainy atmosphere, glistening wet surfaces"),
    (r"\b(iz|leke|yara|sivilce)\b", "clean smooth natural skin, subtle blemish removal while preserving natural pores"),
]


def expand_prompt_offline(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return "ultra-detailed photorealistic portrait, natural lighting, sharp focus"
    additions = []
    low = raw.lower()
    for pattern, eng_rep in TR_EN_KEYWORDS:
        if re.search(pattern, low):
            additions.append(eng_rep)
    if not any(k in low for k in ("cinematic", "photorealistic", "portrait", "lighting", "photo")):
        additions.append("photorealistic, natural lighting, sharp focus, preserving original identity")
    uniq = list(dict.fromkeys(additions))
    return f"{raw}, {', '.join(uniq)}"


def enhance_prompt(text: str, connect_timeout: float = 0.4, read_timeout: float = 12.0) -> Tuple[bool, str]:
    """Önce çalışan yerel LLM sunucusunu (llama.cpp / Ollama) dener; yoksa anında çevrimdışı kural motorunu kullanır."""
    raw = (text or "").strip()
    if not raw:
        return False, ""

    system_prompt = (
        "You are an expert diffusion prompt engineer for FLUX and Qwen-Image. "
        "Translate any non-English text to natural English and refine it with concise photographic details "
        "while preserving facial identity and realism. Output ONLY the final prompt text."
    )

    for url in ("http://127.0.0.1:8080/v1/chat/completions", "http://127.0.0.1:11434/v1/chat/completions"):
        try:
            r = requests.post(
                url,
                json={
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": raw},
                    ],
                    "temperature": 0.35,
                    "max_tokens": 160,
                },
                timeout=(connect_timeout, read_timeout),
            )
            if r.status_code == 200:
                txt = (r.json()["choices"][0]["message"]["content"] or "").strip().strip('"')
                if txt:
                    return True, txt
        except Exception:
            pass

    return True, expand_prompt_offline(raw)


class PromptEnhanceThread(QThread):
    finished_prompt = pyqtSignal(bool, str)

    def __init__(self, raw_text: str, parent=None):
        super().__init__(parent)
        self.raw_text = raw_text

    def run(self):
        ok, res = enhance_prompt(self.raw_text)
        self.finished_prompt.emit(ok, res)
