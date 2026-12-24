import hmac
import json
import os
import time
import threading
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests
from PyQt6.QtCore import QObject, pyqtSignal
from core.logger import get_logger
from core.i18n import i18n
from core.mobile_remote import render_mobile_remote_html

logger = get_logger("api_gateway")

_LOCAL_CORS_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEFAULT_MAX_BODY_BYTES = 32 * 1024 * 1024  # 32 MB (multimodal görsel base64 dahil)


def is_allowed_cors_origin(origin: str, expose_lan: bool) -> str:
    """
    CORS politikası:
    - LAN açıkken tüm origin'lere '*' verilir.
    - Yalnızca yerel modda (expose_lan=False) dış web sitelerinin tarayıcı üzerinden
      127.0.0.1 yerel LLM'ye erişmesini engellemek için sadece localhost/127.0.0.1/::1/null kabul edilir.
    """
    if expose_lan:
        return "*"
    orig = (origin or "").strip()
    if not orig:
        return ""
    if orig.lower() == "null":
        return "null"
    try:
        parsed = urlparse(orig)
        host = (parsed.hostname or "").lower()
        if parsed.scheme in ("http", "https") and host in _LOCAL_CORS_HOSTS:
            return orig
    except Exception:
        return ""
    return ""


def verify_bearer_token(auth_header: str, expected_api_key: str) -> bool:
    """Zamanlama saldırısına dayanıklı (hmac.compare_digest) Bearer token doğrulaması."""
    key = (expected_api_key or "").strip()
    if not key:
        return True
    provided = (auth_header or "").strip()
    expected = f"Bearer {key}"
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class APIGatewayServer(QObject):
    """
    Tray-AI hibrit ağ geçidi:
    - OpenAI (/v1/chat/completions, /v1/models) + Ollama (/api/tags, /api/chat, /api/generate, /api/version) destekli.
    - HTTP/1.1 Transfer-Encoding: chunked sıfır-tampon SSE akışı + tool_calls algılama.
    """
    log_received = pyqtSignal(str)
    status_changed = pyqtSignal(bool, str, int)

    def __init__(self, llm_engine, port: int = 8080, expose_lan: bool = False, api_key: str = "", max_body_bytes: int = DEFAULT_MAX_BODY_BYTES, parent=None):
        super().__init__(parent)
        self.llm_engine = llm_engine
        self.port = int(port)
        self.expose_lan = bool(expose_lan)
        self.api_key = (api_key or "").strip()
        self.max_body_bytes = max(1024, int(max_body_bytes))
        self._httpd = None
        self._thread = None
        self._lock = threading.Lock()

    def bind_host(self) -> str:
        return "0.0.0.0" if self.expose_lan else "127.0.0.1"

    def is_running(self) -> bool:
        return self._httpd is not None

    def start(self):
        with self._lock:
            self._stop_locked()
            host = self.bind_host()
            gateway = self

            class GatewayHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format, *args):
                    return

                def _client_ip(self):
                    return self.client_address[0] if self.client_address else "?"

                def _cors(self):
                    allowed = is_allowed_cors_origin(self.headers.get("Origin", ""), gateway.expose_lan)
                    if allowed:
                        self.send_header("Access-Control-Allow-Origin", allowed)
                        if allowed != "*":
                            self.send_header("Vary", "Origin")
                        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")

                def _check_auth(self) -> bool:
                    if verify_bearer_token(self.headers.get("Authorization", ""), gateway.api_key):
                        return True
                    self._send_json(401, {"error": {"message": "Unauthorized: invalid API key"}})
                    gateway.log_received.emit(i18n.tr("logs.server.unauthorized", ip=self._client_ip(), method=self.command, path=self.path))
                    return False

                def _send_json(self, code: int, payload: dict):
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self._cors()
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()

                def _write_chunk(self, data: bytes):
                    if not data:
                        return
                    self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")
                    self.wfile.flush()

                def do_OPTIONS(self):
                    self.send_response(204)
                    self._cors()
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()

                def do_GET(self):
                    path = urlparse(self.path).path.rstrip("/").lower()
                    ip = self._client_ip()

                    if path in ("", "/health"):
                        running = gateway.llm_engine.is_running()
                        self._send_json(200, {"status": "ok", "model_loaded": running, "model": gateway.llm_engine.current_model_name if running else None})
                        state_s = i18n.tr("logs.server.model_state_ready") if running else i18n.tr("logs.server.model_state_none")
                        gateway.log_received.emit(i18n.tr("logs.server.health_ok", ip=ip, state=state_s))
                        return

                    if path in ("/app", "/remote"):
                        running = gateway.llm_engine.is_running()
                        mname = gateway.llm_engine.current_model_name if running else ""
                        html_bytes = render_mobile_remote_html(model_name=mname, requires_key=bool(gateway.api_key)).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(html_bytes)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(html_bytes)
                        self.wfile.flush()
                        return

                    if not self._check_auth():
                        return

                    if path == "/api/remote/library":
                        qs = parse_qs(urlparse(self.path).query)
                        q_str = (qs.get("q") or [""])[0]
                        lib_mgr = getattr(gateway, "library_manager", None)
                        if lib_mgr is None:
                            self._send_json(200, {"ok": True, "items": []})
                            return
                        rows = lib_mgr.search(q_str, limit=25) if q_str.strip() else lib_mgr.list_items(limit=25)
                        is_remote = ip not in ("127.0.0.1", "::1")

                        def _display_path(raw_p: str) -> str:
                            if not raw_p or not is_remote:
                                return raw_p
                            parts = [p for p in str(raw_p).replace("\\", "/").split("/") if p]
                            return "/".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")

                        slim = [
                            {
                                "category": r.get("category", ""),
                                "title": r.get("title") or r.get("name") or os.path.basename(str(r.get("path", ""))),
                                "name": r.get("name") or os.path.basename(str(r.get("path", ""))),
                                "path": _display_path(str(r.get("path", ""))),
                            }
                            for r in (rows or [])
                        ]
                        self._send_json(200, {"ok": True, "count": len(slim), "items": slim})
                        return

                    if path in ("/api/version", "/version"):
                        self._send_json(200, {"version": "0.5.4"})
                        return

                    if path in ("/v1/models", "/models"):
                        data = []
                        if gateway.llm_engine.is_running():
                            mid = gateway.llm_engine.current_model_name
                            data.append({"id": mid, "object": "model", "owned_by": "linux-ai-studio"})
                        self._send_json(200, {"object": "list", "data": data})
                        gateway.log_received.emit(i18n.tr("logs.server.models_list", ip=ip, count=len(data)))
                        return

                    if path in ("/api/tags", "/tags"):
                        models = []
                        if gateway.llm_engine.is_running():
                            mid = gateway.llm_engine.current_model_name
                            models.append({
                                "name": f"{mid}:latest",
                                "model": f"{mid}:latest",
                                "modified_at": datetime.now(timezone.utc).isoformat(),
                                "digest": mid,
                                "details": {"format": "gguf", "family": "llama"}
                            })
                        self._send_json(200, {"models": models})
                        gateway.log_received.emit(i18n.tr("logs.server.tags_list", ip=ip, count=len(models)))
                        return

                    self._proxy_upstream("GET", b"")

                def do_POST(self):
                    if not self._check_auth():
                        return
                    raw_cl = self.headers.get("Content-Length", "0")
                    try:
                        content_len = int(raw_cl or 0)
                        if content_len < 0:
                            raise ValueError("negative Content-Length")
                    except ValueError:
                        self._send_json(400, {"error": {"message": "Invalid Content-Length header"}})
                        return
                    if content_len > gateway.max_body_bytes:
                        self._send_json(413, {"error": {"message": f"Payload too large (max {gateway.max_body_bytes} bytes)"}})
                        gateway.log_received.emit(i18n.tr("logs.server.payload_too_large", ip=self._client_ip(), path=self.path, size=content_len))
                        return
                    body = self.rfile.read(content_len) if content_len > 0 else b""
                    path = urlparse(self.path).path.rstrip("/").lower()

                    if path in ("/api/chat", "/api/generate"):
                        self._handle_ollama_post(path, body)
                        return

                    # Tool çağrısı varsa sol kart göstergesini yak
                    try:
                        pl = json.loads(body.decode("utf-8")) if body else {}
                        if pl.get("tools") or pl.get("functions") or pl.get("tool_choice"):
                            gateway.llm_engine.set_tool_active(True, "API")
                    except Exception:
                        pass

                    self._proxy_upstream("POST", body)

                def _handle_ollama_post(self, path: str, body: bytes):
                    if not gateway.llm_engine.is_running():
                        self._send_json(503, {"error": i18n.tr("logs.server.no_model_err")})
                        return
                    try:
                        pl = json.loads(body.decode("utf-8")) if body else {}
                    except Exception:
                        pl = {}
                    raw_model = pl.get("model", gateway.llm_engine.current_model_name)
                    is_stream = pl.get("stream", True)
                    msgs = [{"role": "user", "content": pl.get("prompt", "")}] if path == "/api/generate" else pl.get("messages", [])
                    oai_pl = {"model": raw_model, "messages": msgs, "stream": is_stream}
                    for opt in ("temperature", "top_p", "top_k"):
                        if opt in (pl.get("options") or {}):
                            oai_pl[opt] = pl["options"][opt]

                    iso_now = datetime.now(timezone.utc).isoformat()
                    upstream_url = f"http://127.0.0.1:{gateway.llm_engine.internal_port}/v1/chat/completions"

                    if is_stream:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self._cors()
                        self.end_headers()
                        try:
                            with requests.Session() as up_sess:
                                up_sess.trust_env = False
                                with up_sess.post(upstream_url, json=oai_pl, stream=True, timeout=600) as r:
                                    for raw in r.iter_lines(chunk_size=1):
                                        if not raw:
                                            continue
                                        ln = raw.decode("utf-8", errors="ignore").strip()
                                        if ln.startswith("data:"):
                                            ds = ln[5:].strip()
                                            if ds == "[DONE]":
                                                break
                                            try:
                                                delta = (json.loads(ds).get("choices") or [{}])[0].get("delta", {}).get("content", "")
                                                if delta:
                                                    obj = {"model": raw_model, "created_at": iso_now, "response": delta, "done": False} if path == "/api/generate" else {"model": raw_model, "created_at": iso_now, "message": {"role": "assistant", "content": delta}, "done": False}
                                                    self._write_chunk((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                                            except Exception as e:
                                                logger.debug("Ollama stream chunk ayrıştırma hatası: %s", e)
                            done_obj = {"model": raw_model, "created_at": iso_now, "response": "", "done": True} if path == "/api/generate" else {"model": raw_model, "created_at": iso_now, "message": {"role": "assistant", "content": ""}, "done": True}
                            self._write_chunk((json.dumps(done_obj, ensure_ascii=False) + "\n").encode("utf-8"))
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            ip = self._client_ip()
                            is_remote = ip not in ("127.0.0.1", "::1")
                            client_label = i18n.tr("logs.server.client_lan", ip=ip) if is_remote else i18n.tr("logs.server.client_local")
                            gateway.log_received.emit(i18n.tr("logs.server.client_closed", client=client_label))
                        except Exception as e:
                            logger.warning("Ollama stream akışı hatası: %s", e)
                    else:
                        try:
                            with requests.Session() as up_sess:
                                up_sess.trust_env = False
                                r = up_sess.post(upstream_url, json=oai_pl, timeout=600)
                                content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                            out = {"model": raw_model, "created_at": iso_now, "response": content, "done": True} if path == "/api/generate" else {"model": raw_model, "created_at": iso_now, "message": {"role": "assistant", "content": content}, "done": True}
                            self._send_json(200, out)
                        except Exception as e:
                            logger.warning("Ollama non-stream hatası: %s", e)
                            self._send_json(500, {"error": str(e)})

                def _proxy_upstream(self, method: str, body: bytes):
                    t0 = time.monotonic()
                    ip = self._client_ip()
                    path = self.path

                    if not gateway.llm_engine.is_running():
                        self._send_json(503, {"error": {"message": i18n.tr("logs.server.no_model_err")}})
                        gateway.log_received.emit(i18n.tr("logs.server.no_model_log", ip=ip, method=method, path=path))
                        return

                    backend_url = f"http://127.0.0.1:{gateway.llm_engine.internal_port}{path}"
                    fwd_headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}

                    is_remote = ip not in ("127.0.0.1", "::1")
                    client_label = i18n.tr("logs.server.client_lan", ip=ip) if is_remote else i18n.tr("logs.server.client_local")
                    gateway.log_received.emit(f"[REQ] {client_label} -> {method} {path}")
                    if is_remote:
                        gateway.llm_engine.update_metrics(client_status=i18n.tr("logs.server.client_processing", ip=ip))
                        gateway.llm_engine.state_changed.emit("active")

                    try:
                        with requests.Session() as up_sess:
                            up_sess.trust_env = False
                            with up_sess.request(method=method, url=backend_url, headers=fwd_headers, data=body, stream=True, timeout=600) as upstream:
                                ctype = upstream.headers.get("Content-Type", "application/json")
                                is_stream = "text/event-stream" in ctype.lower()

                                if is_stream:
                                    self.send_response(upstream.status_code)
                                    self.send_header("Content-Type", ctype)
                                    self.send_header("Cache-Control", "no-cache")
                                    self.send_header("Transfer-Encoding", "chunked")
                                    self.send_header("Connection", "close")
                                    self._cors()
                                    self.end_headers()
                                    no_slots = is_remote and (not getattr(gateway.llm_engine.slots_poller, "_active", False))
                                    tok_est = 0
                                    t_tok0 = None
                                    last_m = 0.0
                                    for chunk in upstream.iter_content(chunk_size=None):
                                        if chunk:
                                            if b"tool_calls" in chunk or b"<tool_call>" in chunk:
                                                gateway.llm_engine.set_tool_active(True, "tool")
                                            if no_slots:
                                                n_ev = chunk.count(b"data:")
                                                if n_ev > 0:
                                                    now_m = time.monotonic()
                                                    if t_tok0 is None:
                                                        t_tok0 = now_m
                                                    tok_est += n_ev
                                                    if (now_m - last_m) >= 0.25:
                                                        last_m = now_m
                                                        tps_r = tok_est / max(now_m - t_tok0, 0.05)
                                                        gateway.llm_engine.update_metrics(
                                                            speed_tps=round(tps_r, 1),
                                                            prompt_pct=100,
                                                            tokens=tok_est,
                                                            ctx_used=tok_est,
                                                            ctx_total=gateway.llm_engine.ctx_size
                                                        )
                                            self._write_chunk(chunk)
                                    self.wfile.write(b"0\r\n\r\n")
                                    self.wfile.flush()
                                else:
                                    content = upstream.content
                                    self.send_response(upstream.status_code)
                                    self.send_header("Content-Type", ctype)
                                    self.send_header("Content-Length", str(len(content)))
                                    self.send_header("Connection", "close")
                                    self._cors()
                                    self.end_headers()
                                    self.wfile.write(content)
                                    self.wfile.flush()
                                    if upstream.status_code >= 400:
                                        gateway.log_received.emit(i18n.tr("logs.server.upstream_err", code=upstream.status_code, detail=content.decode("utf-8", errors="ignore")[:220]))

                                dt = time.monotonic() - t0
                                gateway.log_received.emit(f"[{upstream.status_code}] {client_label} {method} {path} ({dt:.2f}s)")
                    except (BrokenPipeError, ConnectionResetError):
                        gateway.log_received.emit(i18n.tr("logs.server.client_closed", client=client_label))
                    except Exception as e:
                        logger.warning("API proxy hatası (%s %s): %s", method, path, e)
                        gateway.log_received.emit(i18n.tr("logs.server.proxy_err", client=client_label, method=method, path=path, err=e))
                        try:
                            self._send_json(502, {"error": {"message": str(e)}})
                        except Exception as send_err:
                            logger.debug("502 yanıtı gönderilemedi: %s", send_err)
                    finally:
                        if is_remote and gateway.llm_engine.is_running():
                            gateway.llm_engine.update_metrics(client_status=i18n.tr("logs.llama.client_waiting"))
                            gateway.llm_engine.state_changed.emit("loaded")

            try:
                try:
                    self._httpd = _ReusableThreadingHTTPServer((host, self.port), GatewayHandler)
                except OSError:
                    # Hızlı yeniden başlatmada port kısa süre meşgul kalabilir -> 1 kez bekle ve yeniden dene
                    time.sleep(0.3)
                    self._httpd = _ReusableThreadingHTTPServer((host, self.port), GatewayHandler)
                bound_port = self._httpd.server_port
                if self.port == 0:
                    self.port = bound_port
                self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
                self._thread.start()
                lan_ip = self.llm_engine.get_local_ip()
                shown = f"{lan_ip}:{bound_port}" if self.expose_lan else f"127.0.0.1:{bound_port}"
                self.log_received.emit(i18n.tr("logs.server.gateway_active", addr=shown))
                self.status_changed.emit(True, host, bound_port)
            except Exception as e:
                logger.error("API Sunucusu %s:%s başlatılamadı: %s", host, self.port, e)
                self._httpd = None
                self.log_received.emit(i18n.tr("logs.server.gateway_start_err", host=host, port=self.port, err=e))
                self.status_changed.emit(False, host, self.port)

    def _stop_locked(self):
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None

    def stop(self):
        with self._lock:
            self._stop_locked()
            self.status_changed.emit(False, self.bind_host(), self.port)

    def reconfigure(self, port: int = None, expose_lan: bool = None, api_key: str = None):
        if port is not None:
            self.port = int(port)
        if expose_lan is not None:
            self.expose_lan = bool(expose_lan)
        if api_key is not None:
            self.api_key = api_key.strip()
        self.start()


def resolve_llm_endpoint(gateway, llm_engine) -> tuple:
    """
    Aktif LLM isteği için ulaşılabilir (port, api_key) çiftini döndürür.
    API Ağ Geçidi (varsayılan 8080) durdurulmuşsa veya port çakışması nedeniyle başlayamamışsa
    doğrudan yerel llama-server iç portuna (18080) güvenle düşer.
    """
    if gateway is not None:
        running = gateway.is_running() if hasattr(gateway, "is_running") else bool(getattr(gateway, "_httpd", None))
        if running:
            return int(gateway.port), str(getattr(gateway, "api_key", "") or "")
    internal_port = int(getattr(llm_engine, "internal_port", 18080) or 18080)
    return internal_port, ""
