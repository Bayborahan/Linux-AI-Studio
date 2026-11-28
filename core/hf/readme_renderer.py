import re
import html
import concurrent.futures
from io import BytesIO
import yaml
import requests
import markdown
from PIL import Image
from PyQt6.QtGui import QImage
from PyQt6.QtCore import QThread, pyqtSignal
from core.hf.catalog import HF_BASE, get_hf_headers
from core.i18n import i18n

_BADGE_DOMAINS = (
    "img.shields.io", "shields.io", "badgen.net", "badge.fury.io",
    "huggingface.co/datasets/huggingface/badges", "colab.research.google.com/assets",
    "cdn-uploads.huggingface.co/production/uploads/noauth/badge",
    "visitor-badge", "hits.seeyoufarm.com", "komarev.com", "star-history"
)


def _is_badge_url(url: str, alt: str = "") -> bool:
    u = (url or "").lower()
    if any(b in u for b in _BADGE_DOMAINS):
        return True
    if u.endswith(".svg") and any(k in u for k in ("badge", "shield", "status", "license", "arxiv", "paper", "demo", "discord")):
        return True
    return False


def _resolve_hf_url(url: str, repo_id: str) -> str:
    u = (url or "").strip().strip('"').strip("'")
    if not u or u.startswith(("data:", "mailto:", "#")):
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith(("http://", "https://")):
        # huggingface.co/<repo>/blob/main/... -> resolve/main/...
        if "huggingface.co/" in u and "/blob/" in u:
            u = u.replace("/blob/", "/resolve/", 1)
        return u
    clean_rel = u.lstrip("./")
    return f"{HF_BASE}/{repo_id}/resolve/main/{clean_rel}"


def extract_frontmatter(raw_md: str) -> tuple:
    """YAML frontmatter metadata sözlüğünü ve temiz Markdown gövdesini ayırır."""
    meta = {}
    body = raw_md or ""
    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) == 3:
            try:
                parsed = yaml.safe_load(parts[1])
                if isinstance(parsed, dict):
                    meta = parsed
            except Exception:
                pass
            body = parts[2].strip()
    return meta, body


def build_meta_header_html(meta: dict, is_dark: bool = True) -> str:
    if not meta:
        return ""
    pills = []
    lic = meta.get("license")
    if isinstance(lic, list):
        lic = ", ".join(str(x) for x in lic[:2])
    if lic:
        pills.append((i18n.pick("Lisans", "License"), str(lic)))

    bm = meta.get("base_model")
    if isinstance(bm, list) and bm:
        bm = bm[0]
    if bm:
        pills.append((i18n.pick("Taban Model", "Base Model"), str(bm)))

    lib = meta.get("library_name")
    if lib:
        pills.append((i18n.pick("Kütüphane", "Library"), str(lib)))

    lang = meta.get("language")
    if isinstance(lang, list):
        lang = ", ".join(str(x) for x in lang[:5]) + ("…" if len(lang) > 5 else "")
    if lang:
        pills.append((i18n.pick("Dil", "Languages"), str(lang)))

    if not pills:
        return ""

    bg = "#1e222b" if is_dark else "#eef1f6"
    bd = "#333946" if is_dark else "#cfd6e2"
    fg = "#cbd5e1" if is_dark else "#1e293b"
    ac = "#60a5fa" if is_dark else "#2563eb"
    spans = []
    for k, v in pills:
        spans.append(
            f'<span style="background:{bg}; border:1px solid {bd}; border-radius:4px; '
            f'padding:2px 6px; margin-right:6px; font-size:11px; color:{fg};">'
            f'<b style="color:{ac};">{html.escape(k)}:</b> {html.escape(v)}</span>'
        )
    return f'<p style="margin:0 0 10px 0; line-height:1.9;">{" ".join(spans)}</p>'


def render_hf_readme_html(raw_md: str, repo_id: str, loaded_keys: set = None, is_dark: bool = True) -> tuple:
    """
    Hugging Face README.md dosyasını QTextBrowser'da boşluksuz, okunaklı ve görselli HTML'e dönüştürür.
    Dönüş: (html_str, image_tasks_list[(res_key, resolved_url), ...])
    """
    loaded_keys = set(loaded_keys or ())
    meta, body = extract_frontmatter(raw_md)

    if not body.strip():
        empty_msg = i18n.pick(
            "Bu depo için README.md model kartı bulunamadı.",
            "No README.md model card found for this repository."
        )
        return f"<p style='color:#8f98a8;'>{empty_msg}</p>", []

    # 1) HTML yorumlarını ve görünmez/desteklenmeyen etiket sarmalayıcılarını temizle
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    body = re.sub(r"</?(?:picture|source|figure|figcaption|section|article|header|footer|center)[^>]*>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"<style\b[^>]*>.*?</style>", "", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<script\b[^>]*>.*?</script>", "", body, flags=re.DOTALL | re.IGNORECASE)

    # <details><summary>Başlık</summary>...</details> -> temiz görünür başlık
    body = re.sub(
        r"<details[^>]*>\s*<summary[^>]*>(.*?)</summary>",
        lambda m: f"\n\n### {re.sub(r'<[^>]+>', '', m.group(1)).strip()}\n\n",
        body,
        flags=re.DOTALL | re.IGNORECASE
    )
    body = re.sub(r"</details>", "\n", body, flags=re.IGNORECASE)

    # <video> etiketlerini tıklanabilir bağlantıya dönüştür (boş kutu bırakmasın)
    def _repl_video(m):
        src_m = re.search(r'src=["\']([^"\']+)["\']', m.group(0), flags=re.IGNORECASE)
        if src_m:
            u = _resolve_hf_url(src_m.group(1), repo_id)
            return f"\n[🎬 {i18n.pick('Demo Videosunu Tarayıcıda Aç', 'Open Demo Video in Browser')}]({u})\n" if u else ""
        return ""
    body = re.sub(r"<video\b[^>]*>.*?</video>", _repl_video, body, flags=re.DOTALL | re.IGNORECASE)

    # 2) Görselleri yakala: badge'leri temiz metin rozetine, gerçek görselleri yerel resource anahtarına çevir
    image_tasks = []
    url_to_key = {}

    def _register_image(raw_url: str, alt: str = "") -> str:
        resolved = _resolve_hf_url(raw_url, repo_id)
        if not resolved:
            return ""
        if _is_badge_url(resolved, alt):
            clean_alt = (alt or "").strip()
            if clean_alt and len(clean_alt) <= 32:
                return f"`{clean_alt}` "
            return ""
        # SVG dışındaki gerçek içerik görsellerini sıraya al (en fazla 8 adet)
        if resolved.lower().split("?")[0].endswith(".svg"):
            return f"`{alt.strip()}` " if (alt and len(alt.strip()) <= 32) else ""

        if resolved not in url_to_key:
            if len(image_tasks) >= 8:
                return ""
            rk = f"hfimg://img_{len(image_tasks)}"
            url_to_key[resolved] = rk
            image_tasks.append((rk, resolved))
        rk = url_to_key[resolved]
        if rk in loaded_keys:
            return f'\n\n<div style="margin:6px 0;"><img src="{rk}" /></div>\n\n'
        # Görsel henüz yüklenmediyse veya başarısızsa dev boş kutu BIRAKMA!
        return ""

    # Markdown bağlantılı badge: [![alt](img)](link)
    def _repl_md_linked_img(m):
        alt, img_u, link_u = m.group(1), m.group(2), m.group(3)
        resolved = _resolve_hf_url(img_u, repo_id)
        if _is_badge_url(resolved, alt):
            lbl = (alt or "").strip() or "Link"
            return f"[{lbl}]({link_u}) "
        img_tag = _register_image(img_u, alt)
        return img_tag if img_tag else f"[🖼 {alt or 'Image'}]({link_u}) "

    body = re.sub(r"\[\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)\s*\]\(([^)\s]+)\)", _repl_md_linked_img, body)

    # Normal Markdown görsel: ![alt](img)
    body = re.sub(
        r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)",
        lambda m: _register_image(m.group(2), m.group(1)),
        body
    )

    # HTML <img ...> etiketleri
    def _repl_html_img(m):
        tag = m.group(0)
        src_m = re.search(r'src=["\']([^"\']+)["\']', tag, flags=re.IGNORECASE)
        alt_m = re.search(r'alt=["\']([^"\']*)["\']', tag, flags=re.IGNORECASE)
        if not src_m:
            return ""
        return _register_image(src_m.group(1), alt_m.group(1) if alt_m else "")

    body = re.sub(r"<img\b[^>]*>", _repl_html_img, body, flags=re.IGNORECASE)

    # Boş div/p/span/a etiketlerini ve aşırı boş satırları sıkıştır
    body = re.sub(r"</?div[^>]*>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"(?:<br\s*/?>\s*){2,}", "<br/>", body, flags=re.IGNORECASE)
    body = re.sub(r"\n{3,}", "\n\n", body)

    # 3) Markdown -> Temiz HTML
    try:
        html_body = markdown.markdown(body, extensions=["tables", "fenced_code", "sane_lists"])
    except Exception:
        html_body = f"<pre>{html.escape(body)}</pre>"

    # Boş kalan <p></p> / <p>&nbsp;</p> bloklarını tamamen temizle (dev boşlukları yok eder!)
    html_body = re.sub(r"<p>\s*(?:&nbsp;|<br\s*/?>|\s)*</p>", "", html_body, flags=re.IGNORECASE)
    html_body = re.sub(r"(?:<br\s*/?>\s*){2,}", "<br/>", html_body, flags=re.IGNORECASE)

    fg = "#dce2ec" if is_dark else "#1e293b"
    muted = "#94a3b8" if is_dark else "#475569"
    ac = "#58a6ff" if is_dark else "#2563eb"
    code_bg = "#13161d" if is_dark else "#eef1f6"
    tbl_bd = "#333946" if is_dark else "#cbd5e1"
    th_bg = "#20242e" if is_dark else "#e2e8f0"

    meta_html = build_meta_header_html(meta, is_dark=is_dark)
    full_html = f"""
    <html><head><style>
      body {{ color: {fg}; font-size: 12px; line-height: 1.45; margin: 2px; }}
      h1 {{ font-size: 16px; color: {ac}; margin: 10px 0 5px 0; }}
      h2 {{ font-size: 14px; color: {ac}; margin: 9px 0 4px 0; }}
      h3, h4 {{ font-size: 13px; color: {fg}; margin: 7px 0 3px 0; }}
      p {{ margin: 4px 0 6px 0; }}
      ul, ol {{ margin: 4px 0 6px 16px; padding: 0; }}
      li {{ margin: 2px 0; }}
      a {{ color: {ac}; text-decoration: none; }}
      code {{ background-color: {code_bg}; padding: 1px 4px; border-radius: 3px; font-family: monospace; font-size: 11px; }}
      pre {{ background-color: {code_bg}; padding: 8px; border-radius: 6px; border: 1px solid {tbl_bd}; font-family: monospace; font-size: 11px; margin: 6px 0; white-space: pre-wrap; }}
      table {{ border-collapse: collapse; margin: 6px 0; width: 100%; font-size: 11px; }}
      th {{ background-color: {th_bg}; border: 1px solid {tbl_bd}; padding: 4px 6px; text-align: left; font-weight: 700; }}
      td {{ border: 1px solid {tbl_bd}; padding: 4px 6px; }}
      blockquote {{ border-left: 3px solid {ac}; margin: 6px 0; padding: 2px 8px; color: {muted}; }}
      hr {{ border: none; border-top: 1px solid {tbl_bd}; margin: 8px 0; }}
    </style></head><body>{meta_html}{html_body}</body></html>
    """
    return full_html, image_tasks


class HFReadmeImageLoader(QThread):
    """README içindeki gerçek örnek görselleri paralel indirip QImage olarak döndürür."""
    images_ready = pyqtSignal(str, dict)  # (repo_id, {res_key: QImage})

    def __init__(self, repo_id: str, image_tasks: list, max_width: int = 430, parent=None):
        super().__init__(parent)
        self.repo_id = repo_id
        self.image_tasks = list(image_tasks or [])[:8]
        self.max_width = max_width

    def run(self):
        if not self.image_tasks:
            return
        headers = get_hf_headers()
        loaded = {}

        def _fetch_one(item):
            rk, url = item
            try:
                r = requests.get(url, headers=headers, timeout=9, stream=True)
                if r.status_code != 200:
                    return None
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "svg" in ctype or "html" in ctype:
                    return None
                raw = b""
                for ch in r.iter_content(chunk_size=65536):
                    raw += ch
                    if len(raw) > 5 * 1024 * 1024:
                        return None
                if len(raw) < 256:
                    return None
                with Image.open(BytesIO(raw)) as im:
                    # Çok küçük ikon / takip piksellerini atla
                    if im.width < 48 or im.height < 32:
                        return None
                    im_rgba = im.convert("RGBA")
                    if im_rgba.width > self.max_width:
                        nh = max(24, int(round(im_rgba.height * (self.max_width / float(im_rgba.width)))))
                        im_rgba = im_rgba.resize((self.max_width, nh), Image.Resampling.LANCZOS)
                    if im_rgba.height > 360:
                        nw = max(32, int(round(im_rgba.width * (360.0 / float(im_rgba.height)))))
                        im_rgba = im_rgba.resize((nw, 360), Image.Resampling.LANCZOS)
                    buf = im_rgba.tobytes("raw", "RGBA")
                    qimg = QImage(buf, im_rgba.width, im_rgba.height, im_rgba.width * 4, QImage.Format.Format_RGBA8888).copy()
                    return rk, qimg
            except Exception:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for res in pool.map(_fetch_one, self.image_tasks):
                if res:
                    loaded[res[0]] = res[1]

        if loaded:
            self.images_ready.emit(self.repo_id, loaded)
