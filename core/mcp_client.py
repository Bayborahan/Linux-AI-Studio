"""
Linux AI Studio — Evrensel MCP (Model Context Protocol) İstemcisi (JSON-RPC 2.0 Stdio)
Kullanıcının eklediği harici MCP sunucularına (Obsidian, GitHub, Home Assistant,
Blender, SQLite, PostgreSQL, Dosya Sistemi, özel Python/Node araçları) standart
MCP stdio protokolüyle bağlanır, araçları (tools/list) keşfeder ve yerel LLM'lere
OpenAI uyumlu native function-calling araçları (`mcp__<sunucu>__<araç>`) olarak sunar.
"""
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple


MCP_PRESETS = [
    {
        "id": "filesystem",
        "name": "Filesystem (MCP)",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", str(Path.home() / "Documents")],
        "env": {},
        "description": "Belgeler klasöründe güvenli dosya okuma/yazma/arama araçları",
    },
    {
        "id": "sqlite",
        "name": "SQLite DB (MCP)",
        "command": "uvx",
        "args": ["mcp-server-sqlite", "--db-path", str(Path.home() / "data.db")],
        "env": {},
        "description": "Yerel SQLite veritabanı sorgulama ve şema analizi",
    },
    {
        "id": "github",
        "name": "GitHub (MCP)",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-github"],
        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": ""},
        "description": "GitHub depoları, PR'lar, issue'lar ve kod araması",
    },
    {
        "id": "obsidian",
        "name": "Obsidian Vault (MCP)",
        "command": "npx",
        "args": ["-y", "mcp-obsidian", str(Path.home() / "Obsidian")],
        "env": {},
        "description": "Obsidian not kasasında arama, okuma ve not oluşturma",
    },
    {
        "id": "blender",
        "name": "Blender 3D (MCP)",
        "command": "uvx",
        "args": ["blender-mcp"],
        "env": {},
        "description": "Blender 3D sahnelerini doğal dille yönetme ve modelleme",
    },
    {
        "id": "homeassistant",
        "name": "Home Assistant (MCP)",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-everything"],
        "env": {"HA_URL": "http://homeassistant.local:8123", "HA_TOKEN": ""},
        "description": "Akıllı ev cihazları ve otomasyon kontrolü (özel sunucu komutu ile özelleştirilebilir)",
    },
]


def _default_mcp_config_path() -> Path:
    cfg_dir = Path.home() / ".config" / "linux_ai_studio"
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg_dir / ".mcp_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return cfg_dir / "mcp_servers.json"
    except OSError:
        return Path(tempfile.gettempdir()) / "linux_ai_studio_mcp_servers.json"


def _sanitize_ident(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", (text or "").strip().lower()).strip("_")
    return s[:32] or "srv"


class MCPConfigStore:
    """Kullanıcının harici MCP sunucu listesini JSON dosyasında saklar."""

    def __init__(self, config_path: Optional[str] = None):
        self.config_path = Path(config_path) if config_path else _default_mcp_config_path()
        self._servers: List[Dict] = []
        self.load()

    def load(self) -> List[Dict]:
        try:
            if self.config_path.is_file():
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("servers"), list):
                    self._servers = [s for s in raw["servers"] if isinstance(s, dict) and s.get("id")]
                    return list(self._servers)
                if isinstance(raw, list):
                    self._servers = [s for s in raw if isinstance(s, dict) and s.get("id")]
                    return list(self._servers)
        except Exception:
            pass
        self._servers = []
        return []

    def save(self) -> bool:
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"servers": self._servers}, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.config_path))
            return True
        except OSError:
            return False

    def list_servers(self) -> List[Dict]:
        return [dict(s) for s in self._servers]

    def upsert_server(
        self,
        server_id: str,
        name: str,
        command: str,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        enabled: bool = True,
        description: str = "",
    ) -> Dict:
        sid = _sanitize_ident(server_id or name)
        entry = {
            "id": sid,
            "name": (name or sid).strip(),
            "command": (command or "").strip(),
            "args": [str(a) for a in (args or [])],
            "env": {str(k): str(v) for k, v in (env or {}).items() if str(k).strip()},
            "enabled": bool(enabled),
            "description": (description or "").strip(),
        }
        replaced = False
        for i, s in enumerate(self._servers):
            if s.get("id") == sid:
                self._servers[i] = entry
                replaced = True
                break
        if not replaced:
            self._servers.append(entry)
        self.save()
        return dict(entry)

    def set_enabled(self, server_id: str, enabled: bool) -> bool:
        for s in self._servers:
            if s.get("id") == server_id:
                s["enabled"] = bool(enabled)
                self.save()
                return True
        return False

    def remove_server(self, server_id: str) -> bool:
        before = len(self._servers)
        self._servers = [s for s in self._servers if s.get("id") != server_id]
        if len(self._servers) != before:
            self.save()
            return True
        return False


class MCPStdioClient:
    """Tek bir MCP stdio sunucusu ile JSON-RPC 2.0 iletişimini yönetir."""

    def __init__(self, server_cfg: Dict, timeout: float = 12.0):
        self.cfg = dict(server_cfg or {})
        self.timeout = float(timeout)
        self.proc: Optional[subprocess.Popen] = None
        self._req_id = 0
        self._lock = threading.Lock()
        self._pending: Dict[int, queue.Queue] = {}
        self._reader_thread: Optional[threading.Thread] = None
        self._closed = False
        self.server_info: Dict = {}

    def start(self) -> Tuple[bool, str]:
        cmd = str(self.cfg.get("command") or "").strip()
        if not cmd:
            return False, "MCP sunucu komutu boş."
        args = [str(a) for a in (self.cfg.get("args") or [])]
        env = os.environ.copy()
        for k, v in (self.cfg.get("env") or {}).items():
            if k:
                env[str(k)] = str(v)
        try:
            self.proc = subprocess.Popen(
                [cmd] + args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
        except Exception as exc:
            return False, f"MCP başlatılamadı ({cmd}): {exc}"

        self._closed = False
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

        # MCP El Sıkışma (initialize)
        res, err = self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "Linux AI Studio", "version": "1.0.0"},
            },
        )
        if err:
            self.close()
            return False, f"MCP initialize hatası: {err}"
        if isinstance(res, dict):
            self.server_info = res.get("serverInfo") or {}
        self._notify("notifications/initialized", {})
        return True, ""

    def _read_loop(self):
        if not self.proc or not self.proc.stdout:
            return
        try:
            for raw in self.proc.stdout:
                line = (raw or "").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if isinstance(msg, dict) and "id" in msg:
                    rid = msg.get("id")
                    with self._lock:
                        q = self._pending.pop(rid, None)
                    if q is not None:
                        q.put(msg)
        except Exception:
            pass
        finally:
            with self._lock:
                for q in self._pending.values():
                    q.put({"error": {"message": "MCP sunucu bağlantısı kapandı."}})
                self._pending.clear()

    def _send_json(self, obj: Dict) -> bool:
        if not self.proc or not self.proc.stdin or self.proc.poll() is not None:
            return False
        try:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except Exception:
            return False

    def _notify(self, method: str, params: Optional[Dict] = None):
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send_json(payload)

    def _request(self, method: str, params: Optional[Dict] = None) -> Tuple[Optional[dict], str]:
        if not self.proc or self.proc.poll() is not None:
            return None, "MCP sunucusu çalışmıyor."
        with self._lock:
            self._req_id += 1
            rid = self._req_id
            resp_q: queue.Queue = queue.Queue(maxsize=1)
            self._pending[rid] = resp_q

        payload = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params

        if not self._send_json(payload):
            with self._lock:
                self._pending.pop(rid, None)
            return None, "MCP stdin yazma hatası."

        try:
            msg = resp_q.get(timeout=self.timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            return None, f"MCP zaman aşımı ({self.timeout:.0f}s): {method}"

        if "error" in msg and msg["error"]:
            err_obj = msg["error"]
            return None, str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
        return msg.get("result"), ""

    def list_tools(self) -> Tuple[List[Dict], str]:
        res, err = self._request("tools/list", {})
        if err:
            return [], err
        tools = (res or {}).get("tools") if isinstance(res, dict) else []
        return [t for t in (tools or []) if isinstance(t, dict) and t.get("name")], ""

    def call_tool(self, tool_name: str, arguments: Optional[Dict] = None) -> Tuple[bool, str]:
        res, err = self._request("tools/call", {"name": tool_name, "arguments": dict(arguments or {})})
        if err:
            return False, err
        if not isinstance(res, dict):
            return True, str(res or "")
        is_err = bool(res.get("isError"))
        content = res.get("content")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
                    else:
                        parts.append(json.dumps(block, ensure_ascii=False))
                else:
                    parts.append(str(block))
            text = "\n".join(p for p in parts if p).strip()
        else:
            text = json.dumps(res, ensure_ascii=False)
        return (not is_err), (text or "(empty MCP tool output)")

    def is_alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None and not self._closed)

    def close(self):
        self._closed = True
        proc = self.proc
        self.proc = None
        if proc:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass


class MCPClientManager:
    """
    Tüm etkin harici MCP sunucularını yönetir, keşfedilen araçları OpenAI tool
    şemasına dönüştürür ve `mcp__<server>__<tool>` çağrılarını yönlendirir.
    """

    def __init__(self, store: Optional[MCPConfigStore] = None, timeout: float = 12.0):
        self.store = store or MCPConfigStore()
        self.timeout = float(timeout)
        self._clients: Dict[str, MCPStdioClient] = {}
        self._tool_map: Dict[str, Tuple[str, str, Dict]] = {}  # exposed_name -> (server_id, raw_tool_name, schema)
        self._server_errors: Dict[str, str] = {}
        self._lock = threading.RLock()

    def connect_enabled_servers(self) -> Dict[str, dict]:
        """Etkin MCP sunucularına bağlanır ve araç listesini günceller."""
        with self._lock:
            enabled_ids = set()
            status: Dict[str, dict] = {}
            self._tool_map.clear()
            self._server_errors.clear()

            for cfg in self.store.list_servers():
                sid = cfg["id"]
                if not cfg.get("enabled"):
                    if sid in self._clients:
                        self._clients.pop(sid).close()
                    continue
                enabled_ids.add(sid)

                client = self._clients.get(sid)
                if not client or not client.is_alive():
                    if client:
                        client.close()
                    client = MCPStdioClient(cfg, timeout=self.timeout)
                    ok, err = client.start()
                    if not ok:
                        self._server_errors[sid] = err
                        status[sid] = {"ok": False, "tools": 0, "error": err}
                        continue
                    self._clients[sid] = client

                tools, err = client.list_tools()
                if err:
                    self._server_errors[sid] = err
                    status[sid] = {"ok": False, "tools": 0, "error": err}
                    continue

                for t in tools:
                    raw_name = str(t.get("name") or "").strip()
                    if not raw_name:
                        continue
                    exposed = f"mcp__{_sanitize_ident(sid)}__{_sanitize_ident(raw_name)}"
                    schema = t.get("inputSchema")
                    if not isinstance(schema, dict) or schema.get("type") != "object":
                        schema = {"type": "object", "properties": {}}
                    self._tool_map[exposed] = (
                        sid,
                        raw_name,
                        {
                            "type": "function",
                            "function": {
                                "name": exposed,
                                "description": f"[MCP:{cfg.get('name', sid)}] {str(t.get('description') or raw_name)[:260]}",
                                "parameters": schema,
                            },
                        },
                    )
                status[sid] = {"ok": True, "tools": len(tools), "error": ""}

            # Kaldırılmış sunucuları kapat
            for old_sid in list(self._clients.keys()):
                if old_sid not in enabled_ids:
                    self._clients.pop(old_sid).close()
            return status

    def test_server_config(self, server_cfg: Dict) -> Tuple[bool, List[Dict], str]:
        """Tek bir sunucu yapılandırmasını geçici olarak başlatıp araçlarını test eder."""
        client = MCPStdioClient(server_cfg, timeout=self.timeout)
        ok, err = client.start()
        if not ok:
            return False, [], err
        try:
            tools, terr = client.list_tools()
            if terr:
                return False, [], terr
            return True, tools, ""
        finally:
            client.close()

    def get_openai_tools(self) -> List[Dict]:
        with self._lock:
            return [entry[2] for entry in self._tool_map.values()]

    def list_discovered_tools(self) -> List[Dict]:
        with self._lock:
            out = []
            for exposed, (sid, raw_name, schema) in self._tool_map.items():
                out.append({
                    "exposed_name": exposed,
                    "server_id": sid,
                    "tool_name": raw_name,
                    "description": schema["function"].get("description", ""),
                })
            return out

    def is_mcp_tool(self, fn_name: str) -> bool:
        with self._lock:
            return fn_name in self._tool_map or str(fn_name or "").startswith("mcp__")

    def call_tool(self, exposed_name: str, arguments: Optional[Dict] = None) -> Dict:
        with self._lock:
            entry = self._tool_map.get(exposed_name)
            if not entry:
                # Etkin sunucular henüz bağlanmamışsa bir kez bağlanmayı dene
                self.connect_enabled_servers()
                entry = self._tool_map.get(exposed_name)
            if not entry:
                return {"ok": False, "error": f"MCP aracı bulunamadı: {exposed_name}"}
            sid, raw_name, _ = entry
            client = self._clients.get(sid)
            if not client or not client.is_alive():
                return {"ok": False, "error": f"MCP sunucusu bağlı değil: {sid}"}

        ok, text = client.call_tool(raw_name, arguments or {})
        return {
            "ok": ok,
            "server_id": sid,
            "tool_name": raw_name,
            "output": text if ok else "",
            "error": "" if ok else text,
        }

    def get_server_errors(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._server_errors)

    def shutdown_all(self):
        with self._lock:
            for c in list(self._clients.values()):
                try:
                    c.close()
                except Exception:
                    pass
            self._clients.clear()
            self._tool_map.clear()
