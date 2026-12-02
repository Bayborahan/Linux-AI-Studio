import re
import requests
from typing import Tuple
from PyQt6.QtCore import QThread, pyqtSignal
from core.config_manager import ConfigManager
from core.logger import get_logger

logger = get_logger("photo.prompt_enhancer")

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


def build_enhancer_system_prompt(model_family: str = "flux") -> str:
    fam = (model_family or "flux").lower()
    if any(k in fam for k in ("edit", "kontext")):
        return (
            "You are an expert image-editing prompt engineer for Qwen-Image-Edit and FLUX Kontext. "
            "Translate any non-English edit command into a clear, concise English editing instruction "
            "that preserves original facial identity, pose, and lighting unless explicitly asked to change them. "
            "Output ONLY the final prompt text."
        )
    if "sdxl" in fam or "sd15" in fam:
        return (
            "You are an expert SDXL diffusion prompt engineer. "
            "Translate any non-English text to English and format it as crisp, comma-separated photographic "
            "and artistic descriptors with lighting, lens, and composition cues. Output ONLY the final prompt text."
        )
    return (
        "You are an expert diffusion prompt engineer for FLUX, Z-Image, and Qwen-Image. "
        "Translate any non-English text to natural descriptive English and refine it with concise photographic details "
        "(lighting, camera framing, material textures) while preserving realism. Output ONLY the final prompt text."
    )


def expand_prompt_offline(text: str, model_family: str = "flux") -> str:
    raw = (text or "").strip()
    if not raw:
        return "ultra-detailed photorealistic portrait, natural lighting, sharp focus"
    additions = []
    low = raw.lower()
    for pattern, eng_rep in TR_EN_KEYWORDS:
        if re.search(pattern, low):
            additions.append(eng_rep)
    fam = (model_family or "flux").lower()
    if not any(k in low for k in ("cinematic", "photorealistic", "portrait", "lighting", "photo")):
        if any(k in fam for k in ("edit", "kontext")):
            additions.append("preserving original identity, pose, and natural lighting, seamless photorealistic edit")
        elif "sdxl" in fam:
            additions.append("masterpiece, best quality, photorealistic, sharp focus, natural lighting")
        else:
            additions.append("photorealistic, natural lighting, sharp focus, preserving original identity")
    uniq = list(dict.fromkeys(additions))
    return f"{raw}, {', '.join(uniq)}"


def resolve_local_llm_endpoints(port: int = None, api_key: str = None) -> Tuple[list, dict]:
    """ConfigManager'dan aktif yerel API portunu ve anahtarını okuyarak öncelikli uç noktaları döndürür."""
    cfg = None
    if port is None or api_key is None:
        try:
            cfg = ConfigManager()
        except Exception as e:
            logger.debug("ConfigManager okunamadı, varsayılan port kullanılıyor: %s", e)
            cfg = None
    eff_port = int(port) if port else int((cfg.get("server_port", 8080) if cfg else 8080) or 8080)
    eff_key = str(api_key if api_key is not None else (cfg.get("server_api_key", "") if cfg else "")).strip()

    urls = [f"http://127.0.0.1:{eff_port}/v1/chat/completions"]
    for fallback_port in (18080, 8080, 11434):
        cand = f"http://127.0.0.1:{fallback_port}/v1/chat/completions"
        if cand not in urls:
            urls.append(cand)

    headers = {"Content-Type": "application/json"}
    if eff_key:
        headers["Authorization"] = f"Bearer {eff_key}"
    return urls, headers


def enhance_prompt(
    text: str,
    connect_timeout: float = 0.4,
    read_timeout: float = 12.0,
    model_family: str = "flux",
    port: int = None,
    api_key: str = None,
) -> Tuple[bool, str]:
    """Önce aktif yerel API ağ geçidini (yapılandırılmış port + API anahtarı) dener; yoksa anında çevrimdışı kural motorunu kullanır."""
    raw = (text or "").strip()
    if not raw:
        return False, ""

    system_prompt = build_enhancer_system_prompt(model_family)
    urls, headers = resolve_local_llm_endpoints(port=port, api_key=api_key)

    with requests.Session() as sess:
        sess.trust_env = False
        for url in urls:
            try:
                r = sess.post(
                    url,
                    headers=headers,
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
            except Exception as e:
                logger.debug("Prompt zenginleştirme uç noktası atlandı (%s): %s", url, e)

    return True, expand_prompt_offline(raw, model_family=model_family)


class PromptEnhanceThread(QThread):
    finished_prompt = pyqtSignal(bool, str)

    def __init__(self, raw_text: str, model_family: str = "flux", port: int = None, api_key: str = None, parent=None):
        super().__init__(parent)
        self.raw_text = raw_text
        self.model_family = model_family
        self.port = port
        self.api_key = api_key

    def run(self):
        ok, res = enhance_prompt(
            self.raw_text,
            model_family=self.model_family,
            port=self.port,
            api_key=self.api_key,
        )
        self.finished_prompt.emit(ok, res)
