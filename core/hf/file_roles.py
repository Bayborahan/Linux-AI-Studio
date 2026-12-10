import os
import re
from core.i18n import i18n

QUANT_HINTS_TR = {
    "IQ1_S": "1-bit aşırı sıkıştırma (en küçük, ciddi kalite kaybı)",
    "IQ1_M": "1.7-bit aşırı sıkıştırma (çok küçük)",
    "IQ2_XXS": "2-bit çok küçük (sınırlı VRAM için)",
    "IQ2_XS": "2.3-bit çok küçük",
    "IQ2_S": "2.5-bit küçük",
    "IQ2_M": "2.7-bit küçük",
    "Q2_K": "2-bit hafif sıkıştırma (düşük kalite)",
    "IQ3_XXS": "3-bit kompakt",
    "IQ3_XS": "3.3-bit kompakt",
    "IQ3_S": "3.5-bit kompakt",
    "IQ3_M": "3.7-bit kompakt / dengeli",
    "Q3_K_S": "3-bit küçük",
    "Q3_K_M": "3-bit orta",
    "Q3_K_L": "3-bit geniş",
    "IQ4_XS": "4-bit akıllı sıkıştırma (hızlı & verimli)",
    "IQ4_NL": "4-bit doğrusal olmayan (kaliteli 4-bit)",
    "Q4_0": "4-bit klasik hızlı quant",
    "Q4_K_S": "4-bit hafif & hızlı",
    "Q4_K_M": "4-bit en dengeli hız/kalite oranı (önerilen)",
    "Q4_K": "4-bit dengeli hız/kalite",
    "Q4_K_XL": "4-bit dinamik yüksek kalite (Unsloth UD)",
    "UD-Q4_K_XL": "4-bit dinamik yüksek kalite (Unsloth UD)",
    "Q5_0": "5-bit yüksek kalite",
    "Q5_K_S": "5-bit yüksek kalite / kompakt",
    "Q5_K_M": "5-bit çok iyi kalite, düşük kayıp (önerilen)",
    "Q6_K": "6-bit neredeyse tam kalite, çok düşük kayıp",
    "Q6_K_XL": "6-bit dinamik üst düzey kalite",
    "Q8_0": "8-bit pratikte kayıpsız yüksek kalite",
    "FP8": "8-bit kayan nokta (hızlı, yüksek kalite)",
    "FP16": "16-bit yarı hassasiyet (tam kalite)",
    "F16": "16-bit yarı hassasiyet (tam kalite)",
    "BF16": "16-bit Brain Float (orijinal eğitim hassasiyeti)",
    "F32": "32-bit tam hassasiyet (en büyük boyut)",
    "MXFP4": "4-bit mikro-ölçekli modern format",
    "CMF": "Tek dosya mmap akış formatı (Cortiq Runtime)",
    "MMPROJ": "Görsel/Ses çoklu-ortam projektör adaptörü",
}

QUANT_HINTS_EN = {
    "IQ1_S": "1-bit extreme compression (smallest, high quality loss)",
    "IQ1_M": "1.7-bit extreme compression (very small)",
    "IQ2_XXS": "2-bit very small (for tight VRAM)",
    "IQ2_XS": "2.3-bit very small",
    "IQ2_S": "2.5-bit small",
    "IQ2_M": "2.7-bit small",
    "Q2_K": "2-bit lightweight quantization (lower quality)",
    "IQ3_XXS": "3-bit compact",
    "IQ3_XS": "3.3-bit compact",
    "IQ3_S": "3.5-bit compact",
    "IQ3_M": "3.7-bit compact / balanced",
    "Q3_K_S": "3-bit small",
    "Q3_K_M": "3-bit medium",
    "Q3_K_L": "3-bit large",
    "IQ4_XS": "4-bit smart quantization (fast & efficient)",
    "IQ4_NL": "4-bit non-linear (high-quality 4-bit)",
    "Q4_0": "4-bit classic fast quantization",
    "Q4_K_S": "4-bit light & fast",
    "Q4_K_M": "4-bit best speed/quality balance (recommended)",
    "Q4_K": "4-bit balanced speed/quality",
    "Q4_K_XL": "4-bit dynamic high quality (Unsloth UD)",
    "UD-Q4_K_XL": "4-bit dynamic high quality (Unsloth UD)",
    "Q5_0": "5-bit high quality",
    "Q5_K_S": "5-bit high quality / compact",
    "Q5_K_M": "5-bit great quality, minimal loss (recommended)",
    "Q6_K": "6-bit near-lossless quality",
    "Q6_K_XL": "6-bit dynamic top-tier quality",
    "Q8_0": "8-bit virtually lossless high quality",
    "FP8": "8-bit floating point (fast, high quality)",
    "FP16": "16-bit half precision (full quality)",
    "F16": "16-bit half precision (full quality)",
    "BF16": "16-bit Brain Float (native training precision)",
    "F32": "32-bit full precision (largest file size)",
    "MXFP4": "4-bit micro-scaled modern format",
    "CMF": "Single-file mmap streaming format (Cortiq Runtime)",
    "MMPROJ": "Multimodal vision/audio projector adapter",
}


def get_format_guide_md() -> str:
    return i18n.pick(
        "**Format Rehberi:**  "
        "• **GGUF**: Yerel CPU/Vulkan/CUDA motorlarının (`llama.cpp`, `sd.cpp`, müzik motorları) doğrudan çalıştırdığı sıkıştırılmış ağırlık formatı (Q4_K_M–Q8_0).  "
        "• **SafeTensors**: Orijinal FP16/BF16/FP8 ağırlıklar (özellikle VAE, CLIP, LoRA ve tam modeller için).  "
        "• **CMF (Cortiq)**: Ağırlık + tokenizer + kodlayıcıyı tek dosyada diskten mmap akıtarak çalıştıran format.  "
        "• **ONNX**: Evrensel çıkarım grafiği formatı.\n"
        "**Quant Seçimi:** Düşük VRAM/hız için **Q4_K_M / Q5_K_M**, en yüksek detay için **Q6_K / Q8_0 / BF16** seçin.",
        "**Format Guide:**  "
        "• **GGUF**: Quantized single-file weights run directly by local CPU/Vulkan/CUDA engines (`llama.cpp`, `sd.cpp`, music engines).  "
        "• **SafeTensors**: Native FP16/BF16/FP8 weights (commonly used for VAE, CLIP, LoRA, and full checkpoints).  "
        "• **CMF (Cortiq)**: All-in-one mmap streaming format bundling weights, encoder, and tokenizer.  "
        "• **ONNX**: Cross-platform inference graph format.\n"
        "**Quantization Tip:** Choose **Q4_K_M / Q5_K_M** for speed & low VRAM, or **Q6_K / Q8_0 / BF16** for maximum fidelity."
    )


FORMAT_GUIDE_MD = get_format_guide_md()


def describe_hf_file(filename: str, rpath: str = "", category: str = "llm", quant: str = "", fmt: str = "") -> dict:
    low = (filename or "").lower()
    dir_low = os.path.dirname(rpath or "").lower()
    hints = QUANT_HINTS_EN if i18n.current_lang == "en" else QUANT_HINTS_TR
    q_up = (quant or "").upper().replace("UD-", "")
    q_hint = hints.get((quant or "").upper()) or hints.get(q_up) or hints.get((fmt or "").upper(), "")

    is_named_dit = any(
        m in low for m in (
            "flux", "qwen-image", "qwen_image", "z-image", "z_image", "sdxl", "sd3",
            "wan2", "wan-2", "wan_2", "ltx", "hunyuan", "cogvideo", "acestep-v15",
            "yue2-3b", "levo2-v2-large", "levo2-v2-medium", "minimax-music3-transformer"
        )
    )

    if "mmproj" in low:
        return {
            "role_group": "encoder",
            "role_label": i18n.pick("👁 Vision Projektör (mmproj)", "👁 Vision Projector (mmproj)"),
            "role_cls": "cap-chip-vision",
            "role_desc": i18n.pick(
                "Dil modeline resim/ekran anlama yeteneği kazandırır (ana GGUF ile birlikte kullanılır).",
                "Enables image/screen understanding for the LLM (paired with the main GGUF)."
            ),
            "quant_hint": q_hint,
        }
    if any(k in low for k in ("lora", "lycoris", "dora", "adapter", "lightx2v", "causvid")) or "lora" in dir_low:
        return {
            "role_group": "lora",
            "role_label": i18n.pick("✨ LoRA / Eklenti (Opsiyonel)", "✨ LoRA / Adapter (Optional)"),
            "role_cls": "cap-chip-audio",
            "role_desc": i18n.pick(
                "Ana modele ek stil, karakter veya hızlandırma kazandırır; tek başına çalışmaz.",
                "Adds custom style, character, or step-acceleration to a base model; requires a main model."
            ),
            "quant_hint": q_hint,
        }
    if any(k in low for k in ("esrgan", "realesrgan", "upscal", "ultrasharp", "swinir")):
        return {
            "role_group": "lora",
            "role_label": i18n.pick("🔍 Upscaler (Büyütücü)", "🔍 Upscaler (Super-Res)"),
            "role_cls": "cap-chip-vision",
            "role_desc": i18n.pick(
                "Üretilen görsellerin çözünürlüğünü yapay zeka ile 2x–4x yükseltir.",
                "Upscales generated images 2x–4x using neural super-resolution."
            ),
            "quant_hint": q_hint,
        }
    if any(k in low for k in ("vae", "dcae")) or re.match(r"^ae([._-]|$)", low) or dir_low.endswith(("/vae", "vae")) or (
        category == "music" and (any(k in low for k in ("vocoder", "codec", "xcodec", "rvq_depth", "flow-")) or dir_low.endswith("codec"))
    ):
        if category == "music":
            r_lbl = i18n.pick("🎚 Ses VAE / Codec (Zorunlu)", "🎚 Audio VAE / Codec (Required)")
            desc = i18n.pick("Ses kodlarını/spektrogramları dinlenebilir WAV/MP3 sese dönüştürür (zorunlu).", "Decodes audio latents/tokens into playable WAV/MP3 audio (required).")
        elif category == "video":
            r_lbl = i18n.pick("🎚 Video 3D VAE (Zorunlu)", "🎚 Video 3D VAE (Required)")
            desc = i18n.pick("Gizli video tensörlerini karelere çözümler (zorunlu).", "Decodes spatio-temporal video latents into video frames (required).")
        else:
            r_lbl = i18n.pick("🎚 Görsel VAE (Zorunlu)", "🎚 Image VAE (Required)")
            desc = i18n.pick("Gizli tensörleri son RGB piksel görseline çözümler (zorunlu).", "Decodes diffusion latents into final RGB image pixels (required).")
        return {
            "role_group": "vae",
            "role_label": r_lbl,
            "role_cls": "cap-chip-tool",
            "role_desc": desc,
            "quant_hint": q_hint,
        }
    if "clip_vision" in low or "clip-vision" in low or "siglip" in low:
        return {
            "role_group": "encoder",
            "role_label": "👁 CLIP Vision (I2V)",
            "role_cls": "cap-chip-vision",
            "role_desc": i18n.pick(
                "Görselden Video (I2V) veya referans görsel koşullandırması için görsel kodlayıcı.",
                "Visual encoder required for Image-to-Video (I2V) or reference-image conditioning."
            ),
            "quant_hint": q_hint,
        }
    if (category in ("photo", "video", "music") and (not is_named_dit) and (
        any(k in low for k in ("t5xxl", "umt5", "t5-v1", "clip_l", "clip-l", "clip_g", "clip-g", "qwen3-vl", "qwen3vl", "qwen3-4b", "qwen3-8b", "qwen2.5-vl", "qwen3-embedding", "embedding", "llava", "llama3", "mistral", "condition_encoder", "mert", "sheetsage", "tokenizer"))
        or "text_encoder" in dir_low
    )):
        if category == "music":
            e_lbl = i18n.pick("🔤 Metin / Ses Kodlayıcı (Zorunlu)", "🔤 Text / Audio Encoder (Required)")
            e_desc = i18n.pick(
                "Yazdığınız istemi (prompt) veya referans sesi modelin anlayacağı vektörlere çevirir.",
                "Converts your prompt or reference audio into conditioning embeddings for the model."
            )
        else:
            e_lbl = i18n.pick("🔤 Dil / Metin Kodlayıcı (Zorunlu)", "🔤 Text / LLM Encoder (Required)")
            e_desc = i18n.pick(
                "Yazdığınız istemi (prompt) difüzyon modelinin anlayacağı anlamsal vektörlere çevirir.",
                "Converts your text prompt into semantic conditioning embeddings for the diffusion model."
            )
        return {
            "role_group": "encoder",
            "role_label": e_lbl,
            "role_cls": "cap-chip-think",
            "role_desc": e_desc,
            "quant_hint": q_hint,
        }
    if category == "music" and any(k in low for k in ("5hz-lm", "language_model", "-lm-", "_lm_", "planner", "cantor")):
        return {
            "role_group": "encoder",
            "role_label": i18n.pick("🧠 Beste / Yapı LLM", "🧠 Composer / Planner LLM"),
            "role_cls": "cap-chip-think",
            "role_desc": i18n.pick(
                "Şarkının bölüm yapısını, temposunu, akorlarını ve söz akışını planlar.",
                "Plans song structure, tempo, chords, and lyric phrasing."
            ),
            "quant_hint": q_hint,
        }
    if low.endswith(".cmf"):
        return {
            "role_group": "main",
            "role_label": i18n.pick("🎯 Tam Paket (All-in-One CMF)", "🎯 All-in-One CMF Bundle"),
            "role_cls": "cap-chip-think",
            "role_desc": i18n.pick(
                "Ana model, kodlayıcı ve tokenizer tek dosyada hazırdır; ek dosya gerekmez.",
                "Main weights, encoder, and tokenizer bundled into a single mmap-ready file."
            ),
            "quant_hint": q_hint,
        }

    main_desc_tr = {
        "llm": "Ana dil modeli ağırlığı — donanımınıza uygun tek bir quant (örn. Q4_K_M veya Q8_0) seçmeniz yeterlidir.",
        "photo": "Ana görsel üretim modeli (DiT/UNet) — tek bir quant seçmeniz yeterlidir (eksik VAE/Encoder varsa otomatik tamamlanır).",
        "music": "Ana müzik sentez modeli — seçtiğiniz quant kalite ve hız dengesini belirler.",
        "video": "Ana video üretim modeli (Video DiT) — donanımınıza uygun tek bir quant seçin.",
    }
    main_desc_en = {
        "llm": "Main language model weights — pick a single quantization matching your hardware (e.g. Q4_K_M or Q8_0).",
        "photo": "Main image diffusion weights (DiT/UNet) — pick one quantization (missing VAE/Encoders can be auto-downloaded).",
        "music": "Main music synthesis weights — your chosen quantization balances speed and audio fidelity.",
        "video": "Main video diffusion weights (Video DiT) — pick one quantization matching your VRAM.",
    }
    return {
        "role_group": "main",
        "role_label": i18n.pick("🎯 Ana Model Ağırlığı", "🎯 Main Model Weights"),
        "role_cls": "cap-chip-tech",
        "role_desc": main_desc_en.get(category, "Main model weights.") if i18n.current_lang == "en" else main_desc_tr.get(category, "Ana model ağırlık dosyası."),
        "quant_hint": q_hint,
    }
