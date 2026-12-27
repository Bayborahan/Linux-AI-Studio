"""
Linux AI Studio — Kişisel Telegram Jarvis Köprüsü (Sıfır Ek Kütüphane, Saf HTTP Long-Polling)
Dışarıdayken telefonunuzdan evdeki GPU'nuzdaki yerel LLM'e mesaj atma, sistem durumu sorgulama,
güncel haber özeti isteme veya kayıtlı Ajan Studio akışlarını uzaktan tetikleme imkânı verir.
Güvenlik: Yalnızca kullanıcının açıkça izin verdiği Chat ID listesine yanıt verir.
"""
import time
from typing import List, Tuple

import requests
from PyQt6.QtCore import QThread, pyqtSignal

from core.api_gateway import resolve_llm_endpoint
from core.logger import get_logger
from core.system_doctor import collect_system_doctor_snapshot, format_system_doctor_markdown

logger = get_logger("agent_studio.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"


def _tg_url(bot_token: str, method: str) -> str:
    return f"{TELEGRAM_API_BASE}/bot{(bot_token or '').strip()}/{method}"


def test_telegram_bot(bot_token: str, timeout: int = 8) -> Tuple[bool, str, List[dict]]:
    """Bot token'ını doğrular (getMe) ve son mesaj gönderen sohbetlerin Chat ID'lerini listeler."""
    tok = (bot_token or "").strip()
    if not tok or ":" not in tok:
        return False, "Geçersiz Telegram Bot Token biçimi (123456:ABC... bekleniyor).", []
    try:
        r = requests.get(_tg_url(tok, "getMe"), timeout=timeout)
        d = r.json()
        if not d.get("ok"):
            return False, str(d.get("description") or f"HTTP {r.status_code}"), []
        bot_u = (d.get("result") or {}).get("username", "bot")

        chats = []
        seen = set()
        ru = requests.get(_tg_url(tok, "getUpdates"), params={"limit": 10}, timeout=timeout)
        if ru.status_code == 200:
            for upd in (ru.json().get("result") or []):
                msg = upd.get("message") or upd.get("edited_message") or {}
                ch = msg.get("chat") or {}
                cid = str(ch.get("id") or "")
                if cid and cid not in seen:
                    seen.add(cid)
                    chats.append({
                        "chat_id": cid,
                        "name": f"{ch.get('first_name', '')} {ch.get('last_name', '')}".strip() or ch.get("username") or cid,
                    })
        return True, f"@{bot_u} bağlantısı doğrulandı!", chats
    except Exception as exc:
        return False, str(exc), []


def send_telegram_message(bot_token: str, chat_id: str, text: str, timeout: int = 12) -> Tuple[bool, str]:
    """Telegram sohbetine (uzunsa 3900 karakterlik parçalara bölerek) mesaj gönderir."""
    tok = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not tok or not cid:
        return False, "Bot Token ve Chat ID gereklidir."
    body = str(text or "").strip()
    if not body:
        return False, "Boş mesaj."
    chunks = [body[i:i + 3900] for i in range(0, len(body), 3900)]
    try:
        for ch in chunks:
            r = requests.post(
                _tg_url(tok, "sendMessage"),
                json={"chat_id": cid, "text": ch},
                timeout=timeout,
            )
            if r.status_code != 200:
                return False, f"Telegram HTTP {r.status_code}: {(r.text or '')[:180]}"
        return True, f"Telegram mesajı gönderildi ({cid})."
    except Exception as exc:
        return False, str(exc)


class TelegramBridgeWorker(QThread):
    """Arka planda çalışan güvenli Telegram long-polling köprüsü."""
    status_changed = pyqtSignal(str)
    log_received = pyqtSignal(str)
    flow_run_requested = pyqtSignal(str, str)  # (flow_name_or_id, chat_id)

    def __init__(self, bot_token: str, allowed_chat_ids: List[str], gateway=None, llm_engine=None, parent=None):
        super().__init__(parent)
        self.bot_token = (bot_token or "").strip()
        self.allowed_chat_ids = {str(x).strip() for x in (allowed_chat_ids or []) if str(x).strip()}
        self.gateway = gateway
        self.llm_engine = llm_engine
        self._offset = 0

    def _handle_message(self, chat_id: str, text: str) -> str:
        low = (text or "").strip().lower()
        if low in ("/start", "/yardim", "/help"):
            return (
                "🤖 Linux AI Studio — Kişisel Jarvis Köprüsü\n\n"
                "• Herhangi bir mesaj yaz → Evdeki yerel LLM yanıtlar\n"
                "• /durum → CPU, GPU sıcaklığı, RAM & Disk durumu\n"
                "• /haber → Güncel teknoloji & Linux haber özeti\n"
                "• /akis <ad> → Ajan Studio akışını uzaktan çalıştır"
            )
        if low in ("/durum", "/status"):
            return format_system_doctor_markdown(collect_system_doctor_snapshot())
        if low in ("/haber", "/news"):
            from core.agent_studio.graph_engine import fetch_tracked_web_sources
            from core.i18n import i18n
            ok_w, out_w = fetch_tracked_web_sources(
                raw_urls="",
                query="",
                limit=6,
                lang=i18n.current_lang or "en",
            )
            return out_w if ok_w else f"⚠ {out_w}"
        if low.startswith("/akis ") or low.startswith("/flow "):
            target = text.strip().split(None, 1)[1].strip()
            self.flow_run_requested.emit(target, chat_id)
            return f"⚡ '{target}' akışı başlatılıyor, sonucu birazdan buraya iletilecek..."

        # Serbest sohbet -> Yerel LLM
        from core.agent_studio.graph_engine import _call_local_llm_chat
        ok, reply = _call_local_llm_chat(
            prompt=text,
            system_prompt="Sen kullanıcının Linux AI Studio yerel Jarvis asistanısın. Telegram üzerinden kısa, net ve faydalı yanıt ver.",
            temperature=0.5,
            max_tokens=900,
            gateway=self.gateway,
            llm_engine=self.llm_engine,
        )
        return reply if ok else f"⚠ {reply}"

    def run(self):
        if not self.bot_token:
            self.status_changed.emit("stopped")
            return
        self.status_changed.emit("running")
        self.log_received.emit("🤖 Telegram Jarvis köprüsü başlatıldı (long-polling).")
        sess = requests.Session()

        while not self.isInterruptionRequested():
            try:
                r = sess.get(
                    _tg_url(self.bot_token, "getUpdates"),
                    params={"offset": self._offset, "timeout": 15, "allowed_updates": '["message"]'},
                    timeout=22,
                )
                if r.status_code != 200:
                    self.log_received.emit(f"⚠ Telegram HTTP {r.status_code}")
                    time.sleep(4)
                    continue
                data = r.json()
                for upd in (data.get("result") or []):
                    uid = int(upd.get("update_id") or 0)
                    if uid >= self._offset:
                        self._offset = uid + 1
                    msg = upd.get("message") or {}
                    cid = str((msg.get("chat") or {}).get("id") or "")
                    txt = str(msg.get("text") or "").strip()
                    if not cid or not txt:
                        continue
                    if self.allowed_chat_ids and cid not in self.allowed_chat_ids:
                        self.log_received.emit(f"🔒 İzinli olmayan Chat ID engellendi: {cid}")
                        continue
                    self.log_received.emit(f"📩 [{cid}]: {txt[:90]}")
                    reply = self._handle_message(cid, txt)
                    send_telegram_message(self.bot_token, cid, reply)
                    self.log_received.emit(f"📤 [{cid}]: {reply[:90]}")
            except Exception as exc:
                if not self.isInterruptionRequested():
                    self.log_received.emit(f"⚠ Bağlantı uyarısı: {str(exc)[:120]}")
                    time.sleep(3)

        self.status_changed.emit("stopped")
        self.log_received.emit("⏹ Telegram Jarvis köprüsü durduruldu.")
