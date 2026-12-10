"""
Linux AI Studio — Vision LLM Otomatik Etiketleyici & LoRA Veri Seti Hazırlama Stüdyosu
Bir görsel klasöründeki tüm görselleri:
  1. Hedef çözünürlüğe (512 / 768 / 1024) orantılı merkez kırpma + LANCZOS ile optimize eder
  2. Yüklü yerel Vision LLM (Gemma 4 / Qwen-VL / LLaVA) ile her görsel için detaylı
     eğitim açıklaması (.txt) yazar (model kapalıysa temiz görsel/dosya adı yedeği kullanır)
  3. Trigger Word (tetikleyici kelime) öneki ekler ve Kohya_ss / ai-toolkit / SimpleTuner
     ile doğrudan eğitime hazır klasör + dataset_manifest.json üretir!
"""
import base64
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests
from PIL import Image, ImageOps
from PyQt6.QtCore import QThread, pyqtSignal


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _fallback_visual_caption(image_path: str, trigger_word: str = "") -> str:
    """Vision LLM yokken görselin renk tonu, kadrajı ve dosya adından temiz bir başlangıç etiketi üretir."""
    stem = Path(image_path).stem
    words = re.sub(r"[_\-\d]+", " ", stem).strip()
    words = re.sub(r"\s+", " ", words)
    orient = "square framing"
    tone = "balanced lighting"
    try:
        with Image.open(image_path) as im:
            w, h = im.size
            if w > h * 1.15:
                orient = "wide horizontal framing"
            elif h > w * 1.15:
                orient = "vertical portrait framing"
            small = im.convert("RGB").resize((24, 24))
            raw_bytes = small.tobytes()
            n_px = max(1, len(raw_bytes) // 3)
            avg_r = sum(raw_bytes[0::3]) / n_px
            avg_g = sum(raw_bytes[1::3]) / n_px
            avg_b = sum(raw_bytes[2::3]) / n_px
            lum = 0.299 * avg_r + 0.587 * avg_g + 0.114 * avg_b
            if lum < 75:
                tone = "dark moody lighting"
            elif lum > 185:
                tone = "bright high-key lighting"
            elif avg_r > avg_b + 25:
                tone = "warm golden tones"
            elif avg_b > avg_r + 25:
                tone = "cool blue tones"
    except Exception:
        pass

    parts = []
    if trigger_word.strip():
        parts.append(trigger_word.strip())
    if words:
        parts.append(words)
    else:
        parts.append("detailed photograph of subject")
    parts.append(orient)
    parts.append(tone)
    parts.append("high detail, sharp focus")
    return ", ".join(parts)


def caption_image_via_vision_llm(
    image_path: str,
    gateway_url: str,
    api_key: str = "",
    model_name: str = "local-model",
    trigger_word: str = "",
    caption_style: str = "natural",
    timeout: int = 45,
) -> tuple:
    """
    Yerel Vision LLM'e base64 görsel göndererek LoRA eğitim açıklaması üretir.
    Döner: (caption_text: str, source: "vision_llm" | "fallback")
    """
    if not gateway_url:
        return _fallback_visual_caption(image_path, trigger_word), "fallback"

    try:
        with Image.open(image_path) as im:
            rgb = im.convert("RGB")
            rgb.thumbnail((768, 768), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=85)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return _fallback_visual_caption(image_path, trigger_word), "fallback"

    if caption_style == "tags":
        instruction = (
            "Describe this image as a concise, comma-separated list of Danbooru-style visual tags "
            "for LoRA fine-tuning (subject, clothing, pose, expression, background, lighting, camera angle). "
            "Output ONLY the comma-separated tags, no preamble."
        )
    else:
        instruction = (
            "Write a single concise, objective English training caption (1-2 sentences) describing "
            "the subject, pose, clothing, lighting, background, and photographic/artistic style for LoRA training. "
            "Output ONLY the caption text, no quotes or commentary."
        )

    url = gateway_url.rstrip("/") + "/v1/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model_name or "local-model",
        "temperature": 0.3,
        "max_tokens": 220,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instruction},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        ],
    }

    try:
        sess = requests.Session()
        sess.trust_env = False
        resp = sess.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
            text = text.strip('"\'` \n\r')
            if text:
                tw = trigger_word.strip()
                if tw and tw.lower() not in text.lower():
                    text = f"{tw}, {text}"
                return text, "vision_llm"
    except Exception:
        pass

    return _fallback_visual_caption(image_path, trigger_word), "fallback"


def prepare_lora_dataset(
    src_dir: str,
    dst_dir: str,
    target_size: int = 1024,
    trigger_word: str = "",
    caption_style: str = "natural",
    gateway_url: str = "",
    api_key: str = "",
    model_name: str = "local-model",
    use_vision_llm: bool = True,
    caption_fn: Optional[Callable[[str, str], str]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Dict:
    """
    Kaynak klasördeki tüm görselleri LoRA eğitim veri setine dönüştürür:
      - dst_dir/0001.png + dst_dir/0001.txt ...
      - dst_dir/dataset_manifest.json
    """
    src = Path(src_dir)
    dst = Path(dst_dir)
    if not src.is_dir():
        return {"ok": False, "error": f"Kaynak klasör bulunamadı: {src_dir}"}

    images = sorted(
        p for p in src.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not images:
        return {"ok": False, "error": "Klasörde desteklenen görsel (.png/.jpg/.webp) bulunamadı."}

    size = max(256, min(2048, int(target_size or 1024)))
    dst.mkdir(parents=True, exist_ok=True)

    records: List[Dict] = []
    vision_hits = 0
    fallback_hits = 0

    for idx, img_path in enumerate(images, start=1):
        if progress_cb:
            progress_cb(idx - 1, len(images), img_path.name)

        out_img = dst / f"{idx:04d}.png"
        out_txt = dst / f"{idx:04d}.txt"

        try:
            with Image.open(img_path) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                fitted = ImageOps.fit(rgb, (size, size), method=Image.Resampling.LANCZOS)
                fitted.save(out_img, format="PNG")
        except Exception:
            continue

        if caption_fn is not None:
            cap = str(caption_fn(str(out_img), trigger_word) or "").strip()
            if trigger_word.strip() and trigger_word.strip().lower() not in cap.lower():
                cap = f"{trigger_word.strip()}, {cap}" if cap else trigger_word.strip()
            source = "custom"
            vision_hits += 1
        elif use_vision_llm and gateway_url:
            cap, source = caption_image_via_vision_llm(
                str(out_img),
                gateway_url=gateway_url,
                api_key=api_key,
                model_name=model_name,
                trigger_word=trigger_word,
                caption_style=caption_style,
            )
            if source == "vision_llm":
                vision_hits += 1
            else:
                fallback_hits += 1
        else:
            cap = _fallback_visual_caption(str(img_path), trigger_word)
            source = "fallback"
            fallback_hits += 1

        out_txt.write_text(cap + "\n", encoding="utf-8")
        records.append({
            "index": idx,
            "source_file": img_path.name,
            "image": out_img.name,
            "caption_file": out_txt.name,
            "caption": cap,
            "caption_source": source,
            "resolution": f"{size}x{size}",
        })

    if progress_cb:
        progress_cb(len(images), len(images), "Done")

    manifest = {
        "created_at": int(time.time()),
        "source_dir": str(src.resolve()),
        "output_dir": str(dst.resolve()),
        "target_size": size,
        "trigger_word": trigger_word.strip(),
        "caption_style": caption_style,
        "total_images": len(records),
        "vision_llm_captioned": vision_hits,
        "fallback_captioned": fallback_hits,
        "items": records,
    }
    manifest_path = dst / "dataset_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "output_dir": str(dst.resolve()),
        "manifest_path": str(manifest_path.resolve()),
        "count": len(records),
        "vision_llm_captioned": vision_hits,
        "fallback_captioned": fallback_hits,
        "items": records,
    }


class LoRADatasetWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_dataset = pyqtSignal(dict)

    def __init__(
        self,
        src_dir: str,
        dst_dir: str,
        target_size: int = 1024,
        trigger_word: str = "",
        caption_style: str = "natural",
        gateway_url: str = "",
        api_key: str = "",
        model_name: str = "local-model",
        use_vision_llm: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.src_dir = src_dir
        self.dst_dir = dst_dir
        self.target_size = target_size
        self.trigger_word = trigger_word
        self.caption_style = caption_style
        self.gateway_url = gateway_url
        self.api_key = api_key
        self.model_name = model_name
        self.use_vision_llm = use_vision_llm

    def run(self):
        res = prepare_lora_dataset(
            src_dir=self.src_dir,
            dst_dir=self.dst_dir,
            target_size=self.target_size,
            trigger_word=self.trigger_word,
            caption_style=self.caption_style,
            gateway_url=self.gateway_url,
            api_key=self.api_key,
            model_name=self.model_name,
            use_vision_llm=self.use_vision_llm,
            progress_cb=lambda cur, tot, name: self.progress.emit(cur, tot, name),
        )
        self.finished_dataset.emit(res)
