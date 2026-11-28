import os
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter
from PyQt6.QtGui import QImage, QPixmap

DEFAULT_FILTERS = {
    "brightness": 100,   # 0 .. 200
    "contrast": 100,     # 0 .. 200
    "saturate": 100,     # 0 .. 200
    "sepia": 0,          # 0 .. 100
    "grayscale": 0,      # 0 .. 100
    "blur": 0,           # 0 .. 20
    "hue_rotate": 0,     # -180 .. 180
    "sharpen": 0,        # 0 .. 100
}

FILTER_PRESETS = [
    ("Normal",   dict(DEFAULT_FILTERS)),
    ("Vivid",    {**DEFAULT_FILTERS, "brightness": 106, "contrast": 118, "saturate": 142, "sharpen": 18}),
    ("Noir",     {**DEFAULT_FILTERS, "brightness": 96,  "contrast": 138, "grayscale": 100, "sharpen": 15}),
    ("Warm",     {**DEFAULT_FILTERS, "brightness": 104, "contrast": 108, "saturate": 115, "sepia": 28}),
    ("Cool",     {**DEFAULT_FILTERS, "brightness": 98,  "contrast": 112, "saturate": 95,  "hue_rotate": -16}),
    ("Vintage",  {**DEFAULT_FILTERS, "brightness": 95,  "contrast": 90,  "saturate": 78,  "sepia": 48}),
    ("Dramatic", {**DEFAULT_FILTERS, "brightness": 92,  "contrast": 145, "saturate": 88,  "sharpen": 25}),
]


def is_default_filters(fcfg: dict) -> bool:
    if not fcfg:
        return True
    return all(int(fcfg.get(k, v)) == v for k, v in DEFAULT_FILTERS.items())


def apply_photo_filters(pil_img: Image.Image, fcfg: dict) -> Image.Image:
    """8 canlı görüntü filtresini hızlı biçimde uygular (orijinal PIL görselini bozmaz)."""
    if pil_img is None:
        return None
    img = pil_img.convert("RGB")
    if is_default_filters(fcfg):
        return img

    br = int(fcfg.get("brightness", 100))
    ct = int(fcfg.get("contrast", 100))
    sat = int(fcfg.get("saturate", 100))
    sep = int(fcfg.get("sepia", 0))
    gray = int(fcfg.get("grayscale", 0))
    blur = int(fcfg.get("blur", 0))
    hue = int(fcfg.get("hue_rotate", 0))
    sharp = int(fcfg.get("sharpen", 0))

    if br != 100:
        img = ImageEnhance.Brightness(img).enhance(max(0.05, br / 100.0))
    if ct != 100:
        img = ImageEnhance.Contrast(img).enhance(max(0.05, ct / 100.0))
    if sat != 100:
        img = ImageEnhance.Color(img).enhance(max(0.0, sat / 100.0))

    if hue != 0:
        hsv = np.array(img.convert("HSV"), dtype=np.uint8)
        shift = int(round((hue % 360) * (255.0 / 360.0)))
        hsv[..., 0] = (hsv[..., 0].astype(np.int16) + shift) % 256
        img = Image.fromarray(hsv, mode="HSV").convert("RGB")

    if sep > 0 or gray > 0:
        arr = np.asarray(img, dtype=np.float32)
        if sep > 0:
            t = min(1.0, sep / 100.0)
            r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
            sr = np.clip(0.393 * r + 0.769 * g + 0.189 * b, 0, 255)
            sg = np.clip(0.349 * r + 0.686 * g + 0.168 * b, 0, 255)
            sb = np.clip(0.272 * r + 0.534 * g + 0.131 * b, 0, 255)
            sep_arr = np.stack([sr, sg, sb], axis=-1)
            arr = arr * (1.0 - t) + sep_arr * t
        if gray > 0:
            t = min(1.0, gray / 100.0)
            lum = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2])[..., None]
            arr = arr * (1.0 - t) + lum * t
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")

    if blur > 0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur * 0.6))
    if sharp > 0:
        img = ImageEnhance.Sharpness(img).enhance(1.0 + (sharp / 28.0))

    return img


def pil_to_qpixmap(pil_img: Image.Image) -> QPixmap:
    if pil_img is None:
        return QPixmap()
    rgba = pil_img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())


def save_filtered_image(src_path: str, dst_path: str, fcfg: dict, fmt: str = "png", quality: int = 92) -> tuple:
    try:
        with Image.open(src_path) as im:
            out_im = apply_photo_filters(im, fcfg)
            f = fmt.lower().strip().lstrip(".")
            if f in ("jpg", "jpeg"):
                out_im.convert("RGB").save(dst_path, "JPEG", quality=quality, optimize=True)
            elif f == "webp":
                out_im.convert("RGB").save(dst_path, "WEBP", quality=quality)
            else:
                out_im.save(dst_path, "PNG")
        return True, f"✓ Görsel kaydedildi: {os.path.basename(dst_path)}"
    except Exception as e:
        return False, str(e)
