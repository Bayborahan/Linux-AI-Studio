"""
Linux AI Studio — Hugging Face Hesap Doğrulama, CLI Önbellek İçe Aktarma & Tarayıcı Yetkilendirme
- /api/whoami-v2 ile canlı token doğrulama (kullanıcı adı, token türü, fine-grained/read durumu)
- Yerel ~/.cache/huggingface/token ve HF_TOKEN otomatik algılama
- Tarayıcıda hızlı Read/Gated token oluşturma URL'si
- İsteğe bağlı PKCE OAuth2 (127.0.0.1 loopback) akışı (özel client_id tanımlandığında)
"""
import base64
import hashlib
import http.server
import os
import secrets
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests
from PyQt6.QtCore import QThread, pyqtSignal

from core.hf.catalog import HF_API, HF_BASE

HF_TOKEN_CREATE_READ_URL = f"{HF_BASE}/settings/tokens/new?tokenType=read"
HF_TOKEN_CREATE_FINE_URL = f"{HF_BASE}/settings/tokens/new?tokenType=fineGrained"
HF_TOKENS_SETTINGS_URL = f"{HF_BASE}/settings/tokens"


def read_local_hf_cli_token() -> tuple:
    """
    Sistemde daha önce huggingface-cli / hf auth login veya HF_TOKEN ile kaydedilmiş
    token varsa (token_str, source_label) döndürür.
    """
    env_tok = (os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN") or "").strip()
    if env_tok:
        return env_tok, "HF_TOKEN (env)"

    cand_paths = []
    hf_home = (os.environ.get("HF_HOME") or "").strip()
    if hf_home:
        cand_paths.append(Path(hf_home) / "token")
    cand_paths.append(Path(os.path.expanduser("~/.cache/huggingface/token")))
    cand_paths.append(Path(os.path.expanduser("~/.huggingface/token")))

    for p in cand_paths:
        try:
            if p.is_file():
                tok = p.read_text(encoding="utf-8", errors="ignore").strip()
                if tok:
                    return tok, str(p)
        except OSError:
            continue
    return "", ""


def verify_hf_token(token: str, timeout: int = 10) -> dict:
    """
    Verilen hf_... token'ını https://huggingface.co/api/whoami-v2 üzerinden doğrular.
    Dönüş:
      {"ok": True, "username": "...", "fullname": "...", "token_role": "...", "fine_grained": bool, "can_gated_read": bool}
      veya {"ok": False, "status_code": int, "error": "..."}
    """
    tok = (token or "").strip()
    if not tok:
        return {"ok": False, "status_code": 0, "error": "Token boş."}
    try:
        r = requests.get(
            f"{HF_API}/whoami-v2",
            headers={"Authorization": f"Bearer {tok}", "User-Agent": "Linux-AI-Studio/1.0"},
            timeout=timeout,
        )
        if r.status_code == 401:
            return {"ok": False, "status_code": 401, "error": "Geçersiz veya iptal edilmiş Hugging Face token'ı (HTTP 401)."}
        if r.status_code != 200:
            return {"ok": False, "status_code": r.status_code, "error": f"HF API hatası (HTTP {r.status_code})."}
        data = r.json() if r.content else {}
        if not isinstance(data, dict):
            return {"ok": False, "status_code": 200, "error": "Beklenmeyen HF API yanıtı."}

        auth = data.get("auth") if isinstance(data.get("auth"), dict) else {}
        at = auth.get("accessToken") if isinstance(auth.get("accessToken"), dict) else {}
        role = str(at.get("role") or auth.get("type") or "read").strip()
        is_fg = role.lower() == "finegrained"
        can_gated = True
        if is_fg:
            fg = at.get("fineGrained") if isinstance(at.get("fineGrained"), dict) else {}
            global_perms = [str(x).lower() for x in (fg.get("global") or [])]
            can_gated = any("gated" in p or "read" in p for p in global_perms) or bool(fg.get("canReadGatedRepos"))

        return {
            "ok": True,
            "status_code": 200,
            "username": str(data.get("name") or "").strip(),
            "fullname": str(data.get("fullname") or "").strip(),
            "token_role": role,
            "fine_grained": is_fg,
            "can_gated_read": can_gated,
        }
    except requests.RequestException as e:
        return {"ok": False, "status_code": 0, "error": str(e)}


class HFTokenVerifyWorker(QThread):
    """Arka planda HF token doğrulama iş parçacığı."""
    verified = pyqtSignal(dict)

    def __init__(self, token: str, parent=None):
        super().__init__(parent)
        self.token = token

    def run(self):
        self.verified.emit(verify_hf_token(self.token))


class HFOAuthPKCEWorker(QThread):
    """
    İsteğe bağlı Hugging Face OAuth2 + PKCE (127.0.0.1 loopback) tarayıcı oturumu.
    Yalnızca kayıtlı bir HF OAuth App client_id sağlandığında çağrılır.
    """
    open_browser_url = pyqtSignal(str)
    auth_finished = pyqtSignal(bool, str, str)  # (ok, access_token, error_msg)

    def __init__(self, client_id: str, timeout_sec: int = 180, parent=None):
        super().__init__(parent)
        self.client_id = (client_id or "").strip()
        self.timeout_sec = max(30, int(timeout_sec))
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        if not self.client_id:
            self.auth_finished.emit(False, "", "OAuth Client ID tanımlı değil.")
            return

        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        state = secrets.token_urlsafe(24)
        box = {"code": "", "state": "", "err": ""}
        done_ev = threading.Event()

        class _CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self_h):
                parsed = urlparse(self_h.path)
                if parsed.path != "/callback":
                    self_h.send_response(404)
                    self_h.end_headers()
                    return
                qs = parse_qs(parsed.query)
                box["code"] = (qs.get("code") or [""])[0]
                box["state"] = (qs.get("state") or [""])[0]
                box["err"] = (qs.get("error_description") or qs.get("error") or [""])[0]
                ok_html = (
                    "<html><body style='font-family:sans-serif;background:#0d1117;color:#e6edf3;padding:36px;text-align:center;'>"
                    "<h2>Linux AI Studio — Hugging Face Yetkilendirmesi Tamamlandi</h2>"
                    "<p>Bu sekmeyi kapatip uygulamaya donebilirsiniz.</p></body></html>"
                )
                self_h.send_response(200)
                self_h.send_header("Content-Type", "text/html; charset=utf-8")
                self_h.end_headers()
                self_h.wfile.write(ok_html.encode("utf-8"))
                done_ev.set()

            def log_message(self_h, fmt, *args):
                pass

        try:
            srv = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
            srv.timeout = 0.5
            port = srv.server_address[1]
            redirect_uri = f"http://127.0.0.1:{port}/callback"
            params = urlencode({
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid profile read-repos",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            })
            self.open_browser_url.emit(f"{HF_BASE}/oauth/authorize?{params}")

            deadline = threading.Event()
            t0 = os.times().elapsed
            while not done_ev.is_set() and not self._cancel:
                srv.handle_request()
                if (os.times().elapsed - t0) >= self.timeout_sec:
                    break
            srv.server_close()

            if self._cancel:
                self.auth_finished.emit(False, "", "Yetkilendirme iptal edildi.")
                return
            if box["err"]:
                self.auth_finished.emit(False, "", box["err"])
                return
            if not box["code"] or box["state"] != state:
                self.auth_finished.emit(False, "", "Tarayıcı yetkilendirmesi zaman aşımına uğradı.")
                return

            r_tok = requests.post(
                f"{HF_BASE}/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": box["code"],
                    "redirect_uri": redirect_uri,
                    "client_id": self.client_id,
                    "code_verifier": verifier,
                },
                timeout=15,
            )
            r_tok.raise_for_status()
            access_token = str((r_tok.json() or {}).get("access_token") or "").strip()
            if not access_token:
                self.auth_finished.emit(False, "", "HF OAuth erişim anahtarı alınamadı.")
                return
            self.auth_finished.emit(True, access_token, "")
        except Exception as e:
            self.auth_finished.emit(False, "", str(e))
