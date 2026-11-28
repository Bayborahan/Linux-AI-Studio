import os
import re
import html
import json
import time
from pathlib import Path
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.config_manager import ConfigManager

TRANSLATE_LANGUAGES = [
    ("tr", "Türkçe (TR)"),
    ("en", "English (EN)"),
    ("de", "Deutsch (DE)"),
    ("fr", "Français (FR)"),
    ("es", "Español (ES)"),
    ("it", "Italiano (IT)"),
    ("pt", "Português (PT)"),
    ("ru", "Русский (RU)"),
    ("ar", "العربية (AR)"),
    ("ja", "日本語 (JA)"),
    ("ko", "한국어 (KO)"),
    ("zh-CN", "中文 简体 (ZH)"),
    ("nl", "Nederlands (NL)"),
    ("pl", "Polski (PL)"),
]

LANG_NAMES_EN = {
    "tr": "Turkish", "en": "English", "de": "German", "fr": "French",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
    "ar": "Arabic", "ja": "Japanese", "ko": "Korean", "zh-CN": "Simplified Chinese",
    "nl": "Dutch", "pl": "Polish",
}

_EDGE_LANG_MAP = {"zh-CN": "zh-Hans"}
_DISK_CACHE_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/hf_readme_tr_cache.json"))
_README_TRANSLATE_CACHE = {}
_EDGE_TOKEN_CACHE = {"token": "", "exp": 0.0}


def _load_disk_cache():
    if _README_TRANSLATE_CACHE or not _DISK_CACHE_PATH.is_file():
        return
    try:
        data = json.loads(_DISK_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _README_TRANSLATE_CACHE.update(data)
    except Exception:
        pass


def _save_disk_cache():
    try:
        _DISK_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Son 45 çeviriyi sakla
        keys = list(_README_TRANSLATE_CACHE.keys())[-45:]
        trimmed = {k: _README_TRANSLATE_CACHE[k] for k in keys}
        tmp = _DISK_CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(trimmed, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _DISK_CACHE_PATH)
    except Exception:
        pass


def _cache_key(repo_id: str, target_lang: str, engine: str) -> str:
    eng_bucket = "llm" if engine == "llm" else "web"
    return f"{repo_id}|{target_lang}|{eng_bucket}"


def get_cached_translation(repo_id: str, target_lang: str, engine: str) -> str:
    _load_disk_cache()
    return _README_TRANSLATE_CACHE.get(_cache_key(repo_id, target_lang, engine), "")


def _split_frontmatter(raw_md: str) -> tuple:
    if raw_md.startswith("---"):
        parts = raw_md.split("---", 2)
        if len(parts) == 3:
            return f"---{parts[1]}---\n", parts[2]
    return "", raw_md


def mask_markdown_for_translation(md_body: str) -> tuple:
    """Kod bloklarını, satır içi kodları, görsel/link URL'lerini ve HTML etiketlerini korur."""
    tokens = []

    def _hold(val: str) -> str:
        idx = len(tokens)
        tokens.append(val)
        return f"[[T{idx}]]"

    text = md_body or ""
    text = re.sub(r"\x60\x60\x60[\s\S]*?\x60\x60\x60", lambda m: _hold(m.group(0)), text)
    text = re.sub(r"\x60[^\x60\n]+\x60", lambda m: _hold(m.group(0)), text)
    text = re.sub(r"!\[[^\]]*\]\([^)\s]+(?:\s+[\"'][^\"']*[\"'])?\)", lambda m: _hold(m.group(0)), text)
    text = re.sub(r"\]\(([^)\s]+(?:\s+[\"'][^\"']*[\"'])?)\)", lambda m: "](" + _hold(m.group(1)) + ")", text)
    text = re.sub(r"<[^>]+>", lambda m: _hold(m.group(0)), text)
    text = re.sub(r"https?://[^\s<>)\]]+", lambda m: _hold(m.group(0)), text)
    return text, tokens


def unmask_markdown(translated_text: str, tokens: list) -> str:
    def _restore(m):
        try:
            idx = int(m.group(1))
            if 0 <= idx < len(tokens):
                return tokens[idx]
        except Exception:
            pass
        return m.group(0)

    out = re.sub(r"\[\s*\[\s*[Tt]\s*(\d+)\s*\]\s*\]", _restore, translated_text or "")
    out = re.sub(r"@\s*@\s*[Tt]\s*(\d+)\s*@\s*@", _restore, out)
    return out


def _chunk_text_by_paragraphs(text: str, max_chars: int = 3800) -> list:
    if len(text) <= max_chars:
        return [text]
    chunks, cur, cur_len = [], [], 0
    for block in text.split("\n\n"):
        b_len = len(block) + 2
        if cur and (cur_len + b_len) > max_chars:
            chunks.append("\n\n".join(cur))
            cur, cur_len = [block], b_len
        elif b_len > max_chars:
            if cur:
                chunks.append("\n\n".join(cur))
                cur, cur_len = [], 0
            sub, sub_len = [], 0
            for ln in block.splitlines():
                if sub and (sub_len + len(ln) + 1) > max_chars:
                    chunks.append("\n".join(sub))
                    sub, sub_len = [ln], len(ln) + 1
                else:
                    sub.append(ln)
                    sub_len += len(ln) + 1
            if sub:
                chunks.append("\n".join(sub))
        else:
            cur.append(block)
            cur_len += b_len
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


# ---- 1. Microsoft Edge Translator (Yüksek Limit • Tek İstek 4.5 KB • Çok Stabil) ----
def _get_edge_token(sess: requests.Session) -> str:
    now = time.monotonic()
    if _EDGE_TOKEN_CACHE["token"] and now < _EDGE_TOKEN_CACHE["exp"]:
        return _EDGE_TOKEN_CACHE["token"]
    r = sess.get(
        "https://edge.microsoft.com/translate/auth",
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Edg/128.0.0.0"},
        timeout=12
    )
    r.raise_for_status()
    tok = r.text.strip()
    if len(tok) < 20:
        raise RuntimeError("Edge auth token geçersiz.")
    _EDGE_TOKEN_CACHE["token"] = tok
    _EDGE_TOKEN_CACHE["exp"] = now + 420.0
    return tok


def _translate_edge_text(text: str, target_lang: str, sess: requests.Session, progress_cb=None) -> str:
    tok = _get_edge_token(sess)
    tl = _EDGE_LANG_MAP.get(target_lang, target_lang)
    chunks = _chunk_text_by_paragraphs(text, max_chars=4400)
    out = []
    for idx, ch in enumerate(chunks, 1):
        if progress_cb:
            progress_cb(f"🌐 Microsoft Edge Web ({idx}/{len(chunks)})...")
        r = sess.post(
            "https://api-edge.cognitive.microsofttranslator.com/translate",
            params={"from": "", "to": tl, "api-version": "3.0", "includeSentenceLength": "false"},
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Edg/128.0.0.0",
            },
            json=[{"Text": ch}],
            timeout=20
        )
        if r.status_code == 401:
            _EDGE_TOKEN_CACHE["token"] = ""
            tok = _get_edge_token(sess)
            r = sess.post(
                "https://api-edge.cognitive.microsofttranslator.com/translate",
                params={"from": "", "to": tl, "api-version": "3.0"},
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=[{"Text": ch}],
                timeout=20
            )
        r.raise_for_status()
        data = r.json()
        tr_txt = data[0]["translations"][0]["text"]
        out.append(tr_txt)
        if idx < len(chunks):
            time.sleep(0.15)
    return "\n\n".join(out)


# ---- 2. Google Translate Mobile HTML (gtx'ten bağımsız kota) ----
def _translate_google_mobile_text(text: str, target_lang: str, sess: requests.Session, progress_cb=None) -> str:
    chunks = _chunk_text_by_paragraphs(text, max_chars=1800)
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/128.0 Mobile Safari/537.36"}
    out = []
    for idx, ch in enumerate(chunks, 1):
        if progress_cb:
            progress_cb(f"🌐 Google Mobile ({idx}/{len(chunks)})...")
        r = sess.get(
            "https://translate.google.com/m",
            params={"sl": "auto", "tl": target_lang, "q": ch},
            headers=headers,
            timeout=16
        )
        r.raise_for_status()
        m = re.search(r'<div class="result-container">([\s\S]*?)</div>', r.text)
        if not m:
            raise RuntimeError("Google Mobile yanıtı çözümlenemedi.")
        out.append(html.unescape(m.group(1)))
        if idx < len(chunks):
            time.sleep(0.35)
    return "\n\n".join(out)


# ---- 3. Google Chrome Extension API (clients5.google.com) ----
def _translate_google_chrome_text(text: str, target_lang: str, sess: requests.Session, progress_cb=None) -> str:
    chunks = _chunk_text_by_paragraphs(text, max_chars=2400)
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"}
    out = []
    for idx, ch in enumerate(chunks, 1):
        if progress_cb:
            progress_cb(f"🌐 Google Chrome API ({idx}/{len(chunks)})...")
        r = sess.post(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "auto", "tl": target_lang},
            data={"q": ch},
            headers=headers,
            timeout=16
        )
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list) and data:
            first = data[0]
            tr_txt = str(first[0]) if isinstance(first, list) else str(first)
            out.append(tr_txt)
        else:
            raise RuntimeError("Google Chrome API beklenmeyen biçim döndürdü.")
        if idx < len(chunks):
            time.sleep(0.35)
    return "\n\n".join(out)


# ---- 4. MyMemory Ücretsiz Yedek ----
def _guess_source_lang_simple(text: str) -> str:
    if re.search(r"[\u4e00-\u9fff]", text[:600]):
        return "zh-CN"
    if re.search(r"[\u0400-\u04ff]", text[:600]):
        return "ru"
    if re.search(r"[\u3040-\u30ff]", text[:600]):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text[:600]):
        return "ko"
    return "en"


def _translate_mymemory_text(text: str, target_lang: str, sess: requests.Session, progress_cb=None) -> str:
    src = _guess_source_lang_simple(text)
    if src == target_lang:
        return text
    chunks = _chunk_text_by_paragraphs(text[:8000], max_chars=450)
    out = []
    for idx, ch in enumerate(chunks, 1):
        if progress_cb:
            progress_cb(f"🌐 MyMemory Web ({idx}/{len(chunks)})...")
        r = sess.get(
            "https://api.mymemory.translated.net/get",
            params={"q": ch, "langpair": f"{src}|{target_lang}"},
            timeout=14
        )
        r.raise_for_status()
        data = r.json()
        if int(data.get("responseStatus", 200)) != 200:
            raise RuntimeError(str(data.get("responseDetails") or "MyMemory limit"))
        out.append(str((data.get("responseData") or {}).get("translatedText") or ch))
        if idx < len(chunks):
            time.sleep(0.25)
    return "\n\n".join(out)


# ---- 5. Yerel LLM Çevirmeni ----
def _is_local_llm_ready() -> tuple:
    cfg = ConfigManager()
    gw_port = int(cfg.get("server_port", 8080) or 8080)
    api_key = str(cfg.get("server_api_key", "") or "").strip()
    sess = requests.Session()
    sess.trust_env = False
    try:
        r = sess.get(f"http://127.0.0.1:{gw_port}/health", timeout=0.9)
        if r.status_code == 200 and r.json().get("model_loaded"):
            return True, f"http://127.0.0.1:{gw_port}/v1/chat/completions", api_key
    except Exception:
        pass
    try:
        r2 = sess.get("http://127.0.0.1:18080/health", timeout=0.9)
        if r2.status_code == 200:
            return True, "http://127.0.0.1:18080/v1/chat/completions", ""
    except Exception:
        pass
    return False, "", ""


def _translate_local_llm_text(text: str, target_lang: str, url: str, api_key: str, progress_cb=None) -> str:
    lang_name = LANG_NAMES_EN.get(target_lang, target_lang)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    chunks = _chunk_text_by_paragraphs(text, max_chars=3600)
    sess = requests.Session()
    sess.trust_env = False
    out = []
    for idx, ch in enumerate(chunks, 1):
        if progress_cb:
            progress_cb(f"🤖 Yerel LLM çeviriyor ({idx}/{len(chunks)})...")
        payload = {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You are a technical AI documentation translator. Translate the Markdown text into natural {lang_name}. "
                        "STRICT RULES: Keep all Markdown formatting, tables, and EVERY placeholder like [[T0]] unchanged. "
                        "Do NOT translate model names, quantizations (Q4_K_M, BF16, GGUF, CMF), or CLI flags. "
                        "Output ONLY the translated Markdown."
                    )
                },
                {"role": "user", "content": ch}
            ],
            "temperature": 0.2,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        r = sess.post(url, headers=headers, json=payload, timeout=180)
        r.raise_for_status()
        ans = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        ans = re.sub(r"<think>[\s\S]*?</think>", "", ans).strip()
        if not ans:
            raise RuntimeError("Yerel LLM boş çeviri döndürdü.")
        out.append(ans)
    return "\n\n".join(out)


class HFReadmeTranslatorWorker(QThread):
    progress = pyqtSignal(str)
    finished_translation = pyqtSignal(str, str, str, str, str)

    def __init__(self, repo_id: str, raw_md: str, target_lang: str, engine: str = "google", parent=None):
        super().__init__(parent)
        self.repo_id = repo_id
        self.raw_md = raw_md or ""
        self.target_lang = target_lang or "tr"
        self.engine = (engine or "google").lower()

    def run(self):
        _load_disk_cache()
        ckey = _cache_key(self.repo_id, self.target_lang, self.engine)
        if ckey in _README_TRANSLATE_CACHE:
            self.finished_translation.emit(self.repo_id, self.target_lang, "Önbellek", _README_TRANSLATE_CACHE[ckey], "")
            return
        if not self.raw_md.strip():
            self.finished_translation.emit(self.repo_id, self.target_lang, self.engine, "", "Çevrilecek README metni yok.")
            return

        frontmatter, body = _split_frontmatter(self.raw_md)
        limit = 22000
        masked, tokens = mask_markdown_for_translation(body[:limit])
        tail_rest = body[limit:]

        if self.engine == "llm":
            ok_llm, llm_url, api_key = _is_local_llm_ready()
            if not ok_llm:
                self.finished_translation.emit(
                    self.repo_id, self.target_lang, "llm", "",
                    "Bellekte yüklü yerel LLM yok. 'Web (Oto)' seçin veya Modeller sekmesinden bir LLM yükleyin."
                )
                return
            try:
                tr_body = _translate_local_llm_text(masked, self.target_lang, llm_url, api_key, self.progress.emit)
                final_md = frontmatter + unmask_markdown(tr_body, tokens) + (("\n\n" + tail_rest) if tail_rest.strip() else "")
                _README_TRANSLATE_CACHE[ckey] = final_md
                _save_disk_cache()
                self.finished_translation.emit(self.repo_id, self.target_lang, "Yerel LLM", final_md, "")
            except Exception as e:
                self.finished_translation.emit(self.repo_id, self.target_lang, "Yerel LLM", "", str(e))
            return

        # Otomatik Çoklu Web Zinciri: Microsoft Edge -> Google Mobile -> Google Chrome -> MyMemory -> Yüklü Yerel LLM
        sess = requests.Session()
        providers = [
            ("Microsoft Edge", _translate_edge_text),
            ("Google Mobile", _translate_google_mobile_text),
            ("Google Chrome", _translate_google_chrome_text),
            ("MyMemory", _translate_mymemory_text),
        ]
        errors = []
        for pname, fn in providers:
            try:
                tr_body = fn(masked, self.target_lang, sess, self.progress.emit)
                if tr_body and tr_body.strip():
                    final_md = frontmatter + unmask_markdown(tr_body, tokens) + (("\n\n" + tail_rest) if tail_rest.strip() else "")
                    _README_TRANSLATE_CACHE[ckey] = final_md
                    _save_disk_cache()
                    self.finished_translation.emit(self.repo_id, self.target_lang, pname, final_md, "")
                    return
            except Exception as ex:
                errors.append(f"{pname}: {str(ex)[:70]}")

        # Tüm web sağlayıcıları başarısız olursa bellekte yüklü yerel LLM varsa otomatik devreye gir
        ok_llm, llm_url, api_key = _is_local_llm_ready()
        if ok_llm:
            try:
                tr_body = _translate_local_llm_text(masked, self.target_lang, llm_url, api_key, self.progress.emit)
                final_md = frontmatter + unmask_markdown(tr_body, tokens) + (("\n\n" + tail_rest) if tail_rest.strip() else "")
                _README_TRANSLATE_CACHE[ckey] = final_md
                _save_disk_cache()
                self.finished_translation.emit(self.repo_id, self.target_lang, "Yerel LLM (Yedek)", final_md, "")
                return
            except Exception as ex_l:
                errors.append(f"Yerel LLM: {ex_l}")

        self.finished_translation.emit(self.repo_id, self.target_lang, "Web", "", "Çeviri başarısız -> " + " | ".join(errors[:3]))
