import os
import re
import json
import time
import base64
import shutil
import tempfile
import subprocess
from pathlib import Path
import requests
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTextEdit, QPushButton,
    QComboBox, QLabel, QScrollArea, QFrame, QInputDialog, QLineEdit,
    QApplication, QListWidget, QListWidgetItem, QSizePolicy,
    QFileDialog, QCheckBox, QMessageBox, QProgressBar, QSpinBox
)
from PyQt6.QtGui import QPixmap, QKeySequence, QShortcut
from PyQt6.QtCore import Qt, QSize, pyqtSlot, pyqtSignal, QThread
from core.llama_engine import LlamaEngineManager
from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.rag_manager import RAGManager
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.chat_artifacts import (
    InlineTerminalCard,
    InlinePaintCanvas,
    UserTurnWidget,
    AssistantTurnWidget
)

CHATS_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/chats.json"))

# Native OpenAI Function / Tool Calling şeması (Linux Sistem Yöneticisi & Ajan Terminali)
AGENT_TERMINAL_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_terminal",
            "description": (
                "Yerel Linux sisteminde doğrudan bash komutu çalıştırır ve standart çıktı (stdout/stderr), "
                "çıkış kodu ve güncel çalışma dizinini (cwd) döndürür. Sistem bilgisi, donanım, GPU/RAM, "
                "disk, servisler, dosyalar, ağ veya paketlerle ilgili her soruda kullanıcıdan istemek yerine "
                "bizzat bu aracı çağır."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Çalıştırılacak tek veya bileşik Linux bash komutu (örn: 'lspci | grep -i vga && free -h')."
                    }
                },
                "required": ["command"]
            }
        }
    }
]

WORKSPACE_CAP_HINT = (
    "Etkileşimli çalışma alanı yeteneklerin: "
    "(1) Akış/mimari diyagramı için ```mermaid ... ``` (flowchart/sequenceDiagram) veya vektör/ikon için ```svg ... ``` üret (ikisi de canlı önizlenir). "
    "(2) Hesaplama/grafik için ```python ... ``` (tek tıkla çalışır), web arayüzü için ```html ... ``` (tarayıcıda canlı açılır), "
    "tablo verisi için ```csv ... ``` (sıralanabilir etkileşimli tablo), kod farkı için ```diff ... ``` ve formüller için $$...$$ LaTeX kullanabilirsin. "
    "(3) Kullanıcı Paint kanvasına bir şey çizmeni isterse 680x320 koordinatlarında ```paint\\n[...JSON...]\\n``` bloğu üret "
    "(desteklenen op'lar: bg, rect{x,y,w,h,color,fill,rx}, circle{x,y,r,color,fill}, ellipse{x,y,rx,ry,color,fill}, "
    "line{x1,y1,x2,y2,color,stroke_width}, arrow{x1,y1,x2,y2,color}, path{points:[[x,y],...],color,closed,fill}, text{x,y,text,color,size}). "
    "Kullanıcı kendisi çizmek isterse [OPEN_CANVAS] yaz. "
    "(4) Görsel/Müzik/Video üretimi için [GEN_PHOTO]prompt[/GEN_PHOTO], [GEN_MUSIC]prompt[/GEN_MUSIC] veya [GEN_VIDEO]prompt[/GEN_VIDEO] kartı açabilirsin."
)

AGENT_SHELL_RULE = (
    "SEN DOĞRUDAN BU LINUX MAKİNESİNİN TERMİNAL KULLANICISISIN VE TERMİNALE HAKİMSİN. "
    "Sistem, donanım, dosya, servis, log, ağ veya süreç kontrolü gerektiğinde ASLA kullanıcıya 'şu komutu sen çalıştır' deme ve ASLA tahmin yürütme! "
    "Bunun yerine doğrudan `run_terminal` aracını çağır (eğer araç çağrısı yoksa [RUN_CMD]komut[/RUN_CMD] yaz). "
    "Komut çıktısı sana araç dönüşü olarak gelecek; gerekirse ardışık yeni komutlar çalıştır, bilgiyi toplayınca kullanıcıya temiz ve net nihai raporu sun."
)

SYSTEM_PROMPTS = {
    0: "Sen Linux AI Studio içinde çalışan yardımsever, net ve teknik olarak yetkin bir yapay zeka asistanısın. " + WORKSPACE_CAP_HINT,
    1: "Sen bu bilgisayarda doğrudan yetkili bir Otonom Linux Sistem Yöneticisisin (SysAdmin Agent). " + AGENT_SHELL_RULE + " " + WORKSPACE_CAP_HINT,
    2: "Sen kıdemli bir Yazılım Mühendisisin (Python, C++, Rust, Bash). Temiz, modüler ve üretime hazır kod yaz. " + WORKSPACE_CAP_HINT,
    3: "Soruları mümkün olan en kısa, net ve maddeli şekilde yanıtla. " + WORKSPACE_CAP_HINT
}

ATTACHABLE_TEXT_EXTS = {
    ".txt", ".md", ".py", ".c", ".cpp", ".h", ".hpp", ".rs", ".go",
    ".js", ".ts", ".json", ".yaml", ".yml", ".sh", ".ini", ".cfg", ".csv", ".log", ".svg", ".html", ".css", ".pdf"
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


class ChatInputEdit(QTextEdit):
    send_requested = pyqtSignal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ChatStreamWorker(QThread):
    """
    Qt-güvenli, 55ms tamponlu, native OpenAI tool_calls destekli akış iş parçacığı.
    Model/sunucu `tools` parametresini reddederse (HTTP 400/422/500) otomatik olarak
    tools'suz yedek moda düşer.
    """
    chunk = pyqtSignal(str, str, str)
    finished_stream = pyqtSignal(str, str, list, dict, str)  # (answer, thinking, tool_calls, stats, error)

    def __init__(self, url: str, headers: dict, payload: dict, llm_engine, est_prompt_tok: int, parent=None):
        super().__init__(parent)
        self.url = url
        self.headers = headers
        self.payload = payload
        self.llm_engine = llm_engine
        self.est_prompt_tok = est_prompt_tok
        self._stop = False
        self._resp = None

    def abort(self):
        self._stop = True
        try:
            if self._resp is not None:
                self._resp.close()
        except Exception:
            pass

    @staticmethod
    def _strip_tools_fallback(payload: dict) -> dict:
        """Native tool şemasını reddeden modellerde mesajları güvenli metin biçimine indirger."""
        fb = dict(payload)
        fb.pop("tools", None)
        fb.pop("tool_choice", None)
        new_msgs = []
        for m in fb.get("messages", []):
            role = m.get("role")
            if role == "tool":
                new_msgs.append({
                    "role": "user",
                    "content": f"[OTONOM TERMİNAL ÇIKTISI]\n{m.get('content', '')}\n\n(Bu bir terminal aracı dönüşüdür; inceleyip devam et veya nihai yanıtı ver.)"
                })
            elif role == "assistant" and m.get("tool_calls"):
                tc_lines = []
                for tc in m["tool_calls"]:
                    fn = tc.get("function") or {}
                    tc_lines.append(f"[RUN_CMD]{fn.get('arguments', '')}[/RUN_CMD]")
                txt = (m.get("content") or "") + ("\n" if m.get("content") else "") + "\n".join(tc_lines)
                new_msgs.append({"role": "assistant", "content": txt})
            else:
                new_msgs.append(m)
        fb["messages"] = new_msgs
        return fb

    def run(self):
        ans_parts, think_parts = [], []
        tool_calls_map = {}
        in_think_tag = False
        pending_buf = ""
        ui_think_buf, ui_ans_buf = [], []
        last_ui_flush = 0.0
        last_think_stat, last_ans_stat = "", ""

        t_req = time.monotonic()
        t_first = t_think_start = t_think_end = t_ans_start = t_ans_end = None
        think_toks = ans_toks = 0
        last_card_emit = 0.0
        usage_prompt_tok = usage_comp_tok = 0

        use_stream_metrics = not getattr(self.llm_engine.slots_poller, "_active", False)
        if use_stream_metrics:
            self.llm_engine.update_metrics(
                prompt_pct=15, tokens=0, speed_tps=0.0,
                ctx_used=self.est_prompt_tok, ctx_total=self.llm_engine.ctx_size,
                client_status="Prompt işleniyor..."
            )

        def _flush_ui(now: float, force: bool = False):
            nonlocal last_ui_flush
            if not force and (now - last_ui_flush) < 0.055:
                return
            last_ui_flush = now
            if ui_think_buf:
                self.chunk.emit("think", "".join(ui_think_buf), last_think_stat)
                ui_think_buf.clear()
            if ui_ans_buf:
                self.chunk.emit("answer", "".join(ui_ans_buf), last_ans_stat)
                ui_ans_buf.clear()

        def _push_sidebar_metrics(now: float, force: bool = False):
            nonlocal last_card_emit
            if not use_stream_metrics:
                return
            if not force and (now - last_card_emit) < 0.25:
                return
            last_card_emit = now
            tot = usage_comp_tok if (force and usage_comp_tok > 0) else (think_toks + ans_toks)
            p_tok = usage_prompt_tok if usage_prompt_tok > 0 else self.est_prompt_tok
            gen_dt = max(now - (t_first or t_req), 0.05)
            tps_now = (tot / gen_dt) if tot > 0 else 0.0
            self.llm_engine.update_metrics(
                speed_tps=round(tps_now, 1), prompt_pct=100, tokens=tot,
                ctx_used=p_tok + tot, ctx_total=self.llm_engine.ctx_size,
                client_status="İstek Bekleniyor..." if force else "Yanıt üretiliyor..."
            )

        def _emit_think(txt: str):
            nonlocal t_first, t_think_start, t_think_end, think_toks, last_think_stat
            if not txt:
                return
            now = time.monotonic()
            if t_first is None:
                t_first = now
                self.llm_engine.update_metrics(prompt_pct=100)
            if t_think_start is None:
                t_think_start = now
            t_think_end = now
            think_toks += 1
            think_parts.append(txt)
            ui_think_buf.append(txt)
            dt = max(now - t_think_start, 0.05)
            last_think_stat = f"🧠 {think_toks} token • {dt:.1f} sn • {think_toks / dt:.1f} t/s"
            _push_sidebar_metrics(now, force=(think_toks == 1))
            _flush_ui(now, force=(think_toks == 1))

        def _emit_answer(txt: str):
            nonlocal t_first, t_ans_start, t_ans_end, ans_toks, last_ans_stat
            if not txt:
                return
            now = time.monotonic()
            if t_first is None:
                t_first = now
                self.llm_engine.update_metrics(prompt_pct=100)
            if t_ans_start is None:
                t_ans_start = now
            t_ans_end = now
            ans_toks += 1
            ans_parts.append(txt)
            ui_ans_buf.append(txt)
            dt = max(now - t_ans_start, 0.05)
            last_ans_stat = f"{ans_toks} token • {dt:.1f} sn • {ans_toks / dt:.1f} t/s"
            _push_sidebar_metrics(now, force=(ans_toks == 1))
            _flush_ui(now, force=(ans_toks == 1))

        def _route_content(chunk_str: str):
            nonlocal in_think_tag, pending_buf
            pending_buf += chunk_str
            while pending_buf:
                if not in_think_tag:
                    idx = pending_buf.find("<think>")
                    if idx != -1:
                        if idx > 0:
                            _emit_answer(pending_buf[:idx])
                        pending_buf = pending_buf[idx + 7:]
                        in_think_tag = True
                        continue
                    hold = 0
                    for k in range(1, min(7, len(pending_buf) + 1)):
                        if "<think>".startswith(pending_buf[-k:]):
                            hold = k
                    if hold:
                        if len(pending_buf) > hold:
                            _emit_answer(pending_buf[:-hold])
                            pending_buf = pending_buf[-hold:]
                        break
                    _emit_answer(pending_buf)
                    pending_buf = ""
                else:
                    idx = pending_buf.find("</think>")
                    if idx != -1:
                        if idx > 0:
                            _emit_think(pending_buf[:idx])
                        pending_buf = pending_buf[idx + 8:]
                        in_think_tag = False
                        continue
                    hold = 0
                    for k in range(1, min(8, len(pending_buf) + 1)):
                        if "</think>".startswith(pending_buf[-k:]):
                            hold = k
                    if hold:
                        if len(pending_buf) > hold:
                            _emit_think(pending_buf[:-hold])
                            pending_buf = pending_buf[-hold:]
                        break
                    _emit_think(pending_buf)
                    pending_buf = ""

        def _read_stream(resp):
            nonlocal usage_prompt_tok, usage_comp_tok, t_first
            for raw in resp.iter_lines(chunk_size=1):
                if self._stop:
                    break
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                    u = obj.get("usage")
                    if isinstance(u, dict):
                        if u.get("prompt_tokens"):
                            usage_prompt_tok = int(u["prompt_tokens"])
                        if u.get("completion_tokens"):
                            usage_comp_tok = int(u["completion_tokens"])
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    # 1) Native OpenAI Tool Calls akışını topla
                    tcs = delta.get("tool_calls")
                    if isinstance(tcs, list):
                        if t_first is None:
                            t_first = time.monotonic()
                            self.llm_engine.update_metrics(prompt_pct=100)
                        self.llm_engine.set_tool_active(True, "run_terminal")
                        for tc in tcs:
                            idx = int(tc.get("index", 0))
                            entry = tool_calls_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["arguments"] += str(fn["arguments"])

                    r_tok = delta.get("reasoning_content") or delta.get("reasoning")
                    c_tok = delta.get("content")
                    if r_tok:
                        _emit_think(r_tok)
                    if c_tok:
                        _route_content(c_tok)
                except Exception:
                    pass

        try:
            sess = requests.Session()
            sess.trust_env = False
            req_payload = self.payload

            with sess.post(self.url, headers=self.headers, json=req_payload, stream=True, timeout=600) as resp:
                self._resp = resp
                if resp.status_code in (400, 422, 500) and "tools" in req_payload:
                    # Model/motor OpenAI tools şemasını desteklemiyorsa tools'suz tekrar dene
                    fb_payload = self._strip_tools_fallback(req_payload)
                    with sess.post(self.url, headers=self.headers, json=fb_payload, stream=True, timeout=600) as resp2:
                        self._resp = resp2
                        if resp2.status_code != 200:
                            self.finished_stream.emit("", "", [], {}, f"Sunucu HTTP {resp2.status_code}: {resp2.text[:300]}")
                            return
                        _read_stream(resp2)
                elif resp.status_code != 200:
                    self.finished_stream.emit("", "", [], {}, f"Sunucu HTTP {resp.status_code}: {resp.text[:300]}")
                    return
                else:
                    _read_stream(resp)

            if pending_buf:
                if in_think_tag:
                    _emit_think(pending_buf)
                else:
                    _emit_answer(pending_buf)

            assembled_tcs = []
            for idx in sorted(tool_calls_map.keys()):
                e = tool_calls_map[idx]
                assembled_tcs.append({
                    "id": e["id"] or f"call_{int(time.time() * 1000)}_{idx}",
                    "type": "function",
                    "function": {
                        "name": e["name"].strip() or "run_terminal",
                        "arguments": e["arguments"]
                    }
                })

            t_end = time.monotonic()
            _flush_ui(t_end, force=True)
            total_dt = max(t_end - t_req, 0.05)
            ttft = (t_first - t_req) if t_first else total_dt
            tot_toks = think_toks + ans_toks
            think_dt = max((t_think_end - t_think_start), 0.05) if (t_think_start and t_think_end) else 0.0
            ans_dt = max((t_ans_end - t_ans_start), 0.05) if (t_ans_start and t_ans_end) else total_dt

            think_stats_str = (
                f"🧠 Düşünce: {think_toks} token • {think_dt:.1f} sn • {think_toks / think_dt:.1f} t/s"
                if think_toks > 0 else ""
            )
            ans_tps = (ans_toks / ans_dt) if ans_toks > 0 else 0.0
            answer_stats_str = (
                f"TTFT: {ttft * 1000:.0f} ms  •  {ans_toks} token  •  {ans_dt:.1f} sn  •  {ans_tps:.1f} t/s  •  Toplam: {tot_toks} tok / {total_dt:.1f} sn"
            )
            stats = {
                "think_tokens": think_toks, "answer_tokens": ans_toks,
                "total_sec": round(total_dt, 2),
                "think_stats_str": think_stats_str, "answer_stats_str": answer_stats_str
            }
            _push_sidebar_metrics(t_end, force=True)
            self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), assembled_tcs, stats, "")
        except Exception as e:
            _flush_ui(time.monotonic(), force=True)
            if self._stop:
                self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), [], {}, "")
            else:
                self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), [], {}, str(e))
        finally:
            self._resp = None


class _HistoryRowWidget(QWidget):
    select_clicked = pyqtSignal(str)
    rename_clicked = pyqtSignal(str)
    delete_clicked = pyqtSignal(str)

    def __init__(self, sid: str, title: str, is_current: bool = False, parent=None):
        super().__init__(parent)
        self.sid = sid
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 3, 4, 3)
        row.setSpacing(4)

        self.title_btn = QPushButton(f"{'● ' if is_current else ''}{title}")
        self.title_btn.setProperty("class", "history-title-btn-active" if is_current else "history-title-btn")
        self.title_btn.setToolTip(title)
        self.title_btn.clicked.connect(lambda: self.select_clicked.emit(self.sid))
        row.addWidget(self.title_btn, 1)

        b_ren = QPushButton(); b_ren.setProperty("class", "msg-action-btn"); b_ren.setFixedSize(22, 22); b_ren.setIcon(load_svg_icon("ui_edit.svg", "#94a3b8", 13)); b_ren.setToolTip("Sohbeti yeniden adlandır"); b_ren.clicked.connect(lambda: self.rename_clicked.emit(self.sid))
        b_del = QPushButton(); b_del.setProperty("class", "msg-action-btn"); b_del.setFixedSize(22, 22); b_del.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13)); b_del.setToolTip("Bu sohbeti sil"); b_del.clicked.connect(lambda: self.delete_clicked.emit(self.sid))
        row.addWidget(b_ren)
        row.addWidget(b_del)


class ChatView(QWidget):
    open_models_requested = pyqtSignal()
    studio_bridge_requested = pyqtSignal(str, str)

    def __init__(self, llm_engine: LlamaEngineManager, gateway=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ChatView")
        self.setAcceptDrops(True)
        self.config = ConfigManager()
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.model_store = ModelConfigStore()
        self.rag_mgr = RAGManager()

        self.llm_engine.state_changed.connect(self._on_engine_state, Qt.ConnectionType.QueuedConnection)

        self._stream_worker_obj = None
        self._old_workers = []
        self._stop_stream = False
        self._is_generating = False
        self._active_turn = None
        self._active_turn_id = ""
        self._attached_image = None
        self._attached_files = []
        self._msg_seq = 0
        self._loop_turn = 0
        self._compact_mode = False
        self._agent_cwd = os.path.expanduser("~")
        self._pending_tool_batch = []   # [(tool_call_id, command, is_native_tool)]
        self._current_tool_item = None
        self._messages = []
        self._sessions = self._load_sessions()
        self._current_session_id = None

        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()
        self._on_engine_state("loaded" if self.llm_engine.is_running() else "idle")
        self._new_chat()

    def _new_msg_id(self) -> str:
        self._msg_seq += 1
        return f"m_{int(time.time() * 1000)}_{self._msg_seq}"

    def _init_ui(self):
        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        # ---- Sol Çekmece (Geçmiş, Ajan Yetki Modu, AI Loop, RAG) ----
        self.history_drawer = QFrame()
        self.history_drawer.setProperty("class", "settings-group")
        self.history_drawer.setFixedWidth(275)
        self.history_drawer.setVisible(False)
        hd = QVBoxLayout(self.history_drawer)
        hd.setContentsMargins(8, 8, 8, 8)
        hd.setSpacing(7)

        hd_top = QHBoxLayout()
        self.hd_title = QLabel("Sohbet Geçmişi")
        self.hd_title.setProperty("role", "section-title")
        hd_top.addWidget(self.hd_title, 1)
        b_close_hd = QPushButton(); b_close_hd.setProperty("class", "music-icon-btn"); b_close_hd.setFixedSize(26, 26); b_close_hd.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 13))
        b_close_hd.clicked.connect(lambda: self.history_drawer.setVisible(False))
        hd_top.addWidget(b_close_hd)
        hd.addLayout(hd_top)

        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("Geçmişte ara...")
        self.history_search.textChanged.connect(self._populate_history_list)
        hd.addWidget(self.history_search)

        self.history_list = QListWidget()
        self.history_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        hd.addWidget(self.history_list, 1)

        self.clear_all_btn = QPushButton("Tüm Geçmişi Temizle")
        self.clear_all_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 14))
        self.clear_all_btn.clicked.connect(self._clear_all_history)
        hd.addWidget(self.clear_all_btn)

        # Otonom Ajan Terminali & Yetki Seviyesi
        self.loop_title = QLabel("Ajan Terminali & AI Loop")
        self.loop_title.setProperty("role", "section-title")
        hd.addWidget(self.loop_title)

        loop_row = QHBoxLayout()
        self.chk_autopilot = QCheckBox("Otonom Ajan")
        self.chk_autopilot.setChecked(False)
        self.chk_autopilot.toggled.connect(self._sync_agent_toggle_from_drawer)
        self.loop_max_spin = QSpinBox()
        self.loop_max_spin.setRange(1, 20)
        self.loop_max_spin.setValue(6)
        self.loop_max_spin.setPrefix("Maks: ")
        self.loop_max_spin.setSuffix(" tur")
        loop_row.addWidget(self.chk_autopilot, 1)
        loop_row.addWidget(self.loop_max_spin)
        hd.addLayout(loop_row)

        perm_row = QHBoxLayout()
        self.lbl_perm = QLabel("Yetki:")
        perm_row.addWidget(self.lbl_perm)
        self.perm_combo = QComboBox()
        self.perm_combo.addItem("Güvenli Otonom", "safe")
        self.perm_combo.addItem("Tam Hakimiyet (Full)", "full")
        self.perm_combo.addItem("Her Komutta Sor", "manual")
        self.perm_combo.setToolTip(
            "Güvenli Otonom: Okuma/teşhis komutlarını ajan kendi çalıştırır; sudo ve yıkıcı komutlarda sorar.\n"
            "Tam Hakimiyet: sudo hariç tüm terminal komutlarını ajan kendisi yürütür.\n"
            "Her Komutta Sor: Tüm komutlarda onay ister."
        )
        perm_row.addWidget(self.perm_combo, 1)
        hd.addLayout(perm_row)

        # Yerel SQLite FTS5 RAG
        self.rag_title = QLabel("Yerel RAG Belgeleri")
        self.rag_title.setProperty("role", "section-title")
        hd.addWidget(self.rag_title)

        self.chk_use_rag = QCheckBox("RAG ile zenginleştir")
        self.chk_use_rag.setChecked(True)
        hd.addWidget(self.chk_use_rag)

        self.lbl_rag_stat = QLabel("0 belge (0 parça)")
        self.lbl_rag_stat.setProperty("role", "muted")
        hd.addWidget(self.lbl_rag_stat)

        rag_btns = QHBoxLayout()
        self.b_rf = QPushButton("Dosya"); self.b_rf.setProperty("class", "mini-btn"); self.b_rf.setIcon(load_svg_icon("ui_plus.svg", "#60a5fa", 12)); self.b_rf.clicked.connect(self._rag_add_files)
        self.b_rd = QPushButton("Klasör"); self.b_rd.setProperty("class", "mini-btn"); self.b_rd.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 12)); self.b_rd.clicked.connect(self._rag_add_folder)
        self.b_rc = QPushButton("Temizle"); self.b_rc.setProperty("class", "mini-btn"); self.b_rc.clicked.connect(self._rag_clear)
        rag_btns.addWidget(self.b_rf); rag_btns.addWidget(self.b_rd); rag_btns.addWidget(self.b_rc)
        hd.addLayout(rag_btns)

        self.export_btn = QPushButton("Sohbeti .md Dışa Aktar")
        self.export_btn.setIcon(load_svg_icon("music_download.svg", "#3fb950", 14))
        self.export_btn.clicked.connect(self._export_markdown)
        hd.addWidget(self.export_btn)

        outer.addWidget(self.history_drawer)

        # ---- Ana Sohbet Kolonu ----
        chat_col = QVBoxLayout()
        chat_col.setSpacing(8)

        # Üst Bar
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        self.history_btn = QPushButton()
        self.history_btn.setFixedSize(34, 30)
        self.history_btn.setIcon(load_svg_icon("ui_menu.svg", "#cbd5e1", 16))
        self.history_btn.setToolTip("Sohbet Geçmişi, Ajan Yetkisi ve RAG")
        self.history_btn.clicked.connect(lambda: self.history_drawer.setVisible(not self.history_drawer.isVisible()))

        self.new_chat_btn = QPushButton("Yeni")
        self.new_chat_btn.setIcon(load_svg_icon("ui_plus.svg", "#60a5fa", 14))
        self.new_chat_btn.clicked.connect(self._new_chat)

        self.tpl_label = QLabel()
        self.template_combo = QComboBox()
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)

        # Doğrudan erişilebilir Ajan Terminali anahtarı (Linux Sistem Yöneticisi seçilince otomatik yanar!)
        self.agent_term_btn = QPushButton("Ajan Terminali")
        self.agent_term_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 14))
        self.agent_term_btn.setProperty("class", "agent-toggle-btn")
        self.agent_term_btn.setCheckable(True)
        self.agent_term_btn.setToolTip(
            "Açıkken model doğrudan run_terminal aracına sahip olur; terminal komutlarını kendi başına çalıştırıp çıktıları okur."
        )
        self.agent_term_btn.toggled.connect(self._on_agent_btn_toggled)

        self.loop_badge = QLabel("")
        self.loop_badge.setProperty("class", "badge-live")
        self.loop_badge.setVisible(False)

        self.ctx_bar = QProgressBar()
        self.ctx_bar.setProperty("class", "ctx-bar")
        self.ctx_bar.setRange(0, 100)
        self.ctx_bar.setValue(0)
        self.ctx_bar.setFixedSize(128, 18)
        self.ctx_bar.setTextVisible(True)
        self.ctx_bar.setFormat("Bağlam: %0")

        self.compact_btn = QPushButton("Özetle")
        self.compact_btn.setIcon(load_svg_icon("ui_scissors.svg", "#cbd5e1", 13))
        self.compact_btn.setProperty("class", "mini-btn")
        self.compact_btn.setToolTip("Önceki mesajları tek paragrafta özetleyip bağlamı hafiflet")
        self.compact_btn.clicked.connect(self._compact_context)

        self.search_chat_btn = QPushButton()
        self.search_chat_btn.setFixedSize(30, 26)
        self.search_chat_btn.setProperty("class", "mini-btn")
        self.search_chat_btn.setIcon(load_svg_icon("ui_search.svg", "#cbd5e1", 13))
        self.search_chat_btn.setToolTip("Aktif sohbet içinde ara (Ctrl+F)")
        self.search_chat_btn.clicked.connect(self._open_chat_search)

        self.active_model_badge = QLabel()
        self.active_model_badge.setProperty("class", "badge")

        self.go_models_btn = QPushButton("Modeller →")
        self.go_models_btn.setProperty("class", "mini-btn")
        self.go_models_btn.clicked.connect(self.open_models_requested.emit)

        for w in (self.history_btn, self.new_chat_btn, self.tpl_label, self.template_combo, self.agent_term_btn, self.loop_badge):
            top_bar.addWidget(w)
        top_bar.addStretch()
        for w in (self.ctx_bar, self.compact_btn, self.search_chat_btn, self.active_model_badge, self.go_models_btn):
            top_bar.addWidget(w)
        chat_col.addLayout(top_bar)

        # Ctrl+F Sohbet İçi Arama Şeridi
        self.chat_search_bar = QFrame()
        self.chat_search_bar.setProperty("class", "settings-group")
        self.chat_search_bar.setVisible(False)
        cs_l = QHBoxLayout(self.chat_search_bar)
        cs_l.setContentsMargins(8, 4, 8, 4)
        cs_l.setSpacing(6)
        self.chat_search_input = QLineEdit()
        self.chat_search_input.setPlaceholderText(i18n.tr("chat.search_placeholder", "Sohbette ara (Ctrl+F)..."))
        self.chat_search_input.textChanged.connect(self._run_chat_search)
        self.chat_search_input.returnPressed.connect(lambda: self._step_chat_search(1))
        self.chat_search_count_lbl = QLabel("0/0")
        self.chat_search_count_lbl.setProperty("role", "model-meta")
        b_sprev = QPushButton("▲"); b_sprev.setProperty("class", "mini-btn"); b_sprev.setFixedWidth(28); b_sprev.clicked.connect(lambda: self._step_chat_search(-1))
        b_snext = QPushButton("▼"); b_snext.setProperty("class", "mini-btn"); b_snext.setFixedWidth(28); b_snext.clicked.connect(lambda: self._step_chat_search(1))
        b_scls = QPushButton("✖"); b_scls.setProperty("class", "mini-btn"); b_scls.setFixedWidth(28); b_scls.clicked.connect(self._close_chat_search)
        cs_l.addWidget(self.chat_search_input, 1)
        cs_l.addWidget(self.chat_search_count_lbl)
        cs_l.addWidget(b_sprev); cs_l.addWidget(b_snext); cs_l.addWidget(b_scls)
        chat_col.addWidget(self.chat_search_bar)
        self._search_matches = []
        self._search_idx = -1
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._open_chat_search)
        QShortcut(QKeySequence("Escape"), self.chat_search_bar).activated.connect(self._close_chat_search)

        # Mesaj ve Etkileşimli Kart Akış Alanı
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages_widget = QWidget()
        self.messages_widget.setObjectName("ChatContainer")
        self.messages_layout = QVBoxLayout(self.messages_widget)
        self.messages_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.messages_layout.setSpacing(12)
        self.messages_layout.setContentsMargins(8, 8, 8, 8)
        self.scroll_area.setWidget(self.messages_widget)
        chat_col.addWidget(self.scroll_area, 1)

        # Ekli Dosya & Görsel Şeridi
        self.attach_bar = QFrame()
        self.attach_bar.setProperty("class", "settings-group")
        self.attach_bar.setVisible(False)
        self.attach_bar_layout = QHBoxLayout(self.attach_bar)
        self.attach_bar_layout.setContentsMargins(8, 4, 8, 4)
        self.attach_bar_layout.setSpacing(6)
        chat_col.addWidget(self.attach_bar)

        # Alt Giriş Barı
        input_row = QHBoxLayout()
        input_row.setSpacing(6)

        self.quick_term_btn = QPushButton()
        self.quick_term_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 18))
        self.quick_term_btn.setIconSize(QSize(18, 18))
        self.quick_term_btn.setFixedSize(40, 68)
        self.quick_term_btn.setToolTip("Sohbet içine manuel Linux Terminal kartı ekle")
        self.quick_term_btn.clicked.connect(self._prompt_manual_terminal)

        self.paint_btn = QPushButton()
        self.paint_btn.setIcon(load_svg_icon("ui_brush.svg", "#f59e0b", 18))
        self.paint_btn.setIconSize(QSize(18, 18))
        self.paint_btn.setFixedSize(40, 68)
        self.paint_btn.setToolTip("Sohbet içi Paint / Eskiz Kanvası aç")
        self.paint_btn.clicked.connect(self._open_paint_canvas)

        self.attach_btn = QPushButton()
        self.attach_btn.setIcon(load_svg_icon("ui_attach.svg", "#60a5fa", 18))
        self.attach_btn.setIconSize(QSize(18, 18))
        self.attach_btn.setFixedSize(40, 68)
        self.attach_btn.setToolTip("Görsel, Kod veya Belge ekle (Sürükle-bırak destekli)")
        self.attach_btn.clicked.connect(self._pick_any_file)

        self.screen_btn = QPushButton()
        self.screen_btn.setIcon(load_svg_icon("photo.svg", "#38bdf8", 18))
        self.screen_btn.setIconSize(QSize(18, 18))
        self.screen_btn.setFixedSize(40, 68)
        self.screen_btn.setToolTip(i18n.tr("chat.screen_capture_tip", "Masaüstü Ekran Görüntüsü Yakala → Vision LLM'e Ekle"))
        self.screen_btn.clicked.connect(self._capture_screen_to_chat)

        self.input_field = ChatInputEdit()
        self.input_field.setObjectName("ChatInput")
        self.input_field.setFixedHeight(68)
        self.input_field.send_requested.connect(self._handle_send)

        self.send_btn = QPushButton()
        self.send_btn.setProperty("class", "primary-btn")
        self.send_btn.setIcon(load_svg_icon("ui_send.svg", "#ffffff", 15))
        self.send_btn.setFixedHeight(68)
        self.send_btn.setMinimumWidth(88)
        self.send_btn.clicked.connect(self._handle_send)

        self.stop_btn = QPushButton("Durdur")
        self.stop_btn.setIcon(load_svg_icon("music_stop.svg", "#f85149", 14))
        self.stop_btn.setFixedHeight(68)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.cancel_stream)

        for w in (self.quick_term_btn, self.paint_btn, self.attach_btn, self.screen_btn):
            input_row.addWidget(w)
        input_row.addWidget(self.input_field, 1)
        input_row.addWidget(self.send_btn)
        input_row.addWidget(self.stop_btn)
        chat_col.addLayout(input_row)

        outer.addLayout(chat_col, 1)
        self.retranslate_ui()
        self._populate_history_list()
        self._refresh_rag_summary()

    # ---- Ajan Terminali & Şablon Senkronizasyonu ----
    def _on_template_changed(self, idx: int):
        # Linux Sistem Yöneticisi (index 1) seçilince Ajan Terminali otomatik aktif olur!
        if idx == 1 and not self.agent_term_btn.isChecked():
            self.agent_term_btn.setChecked(True)

    def _on_agent_btn_toggled(self, checked: bool):
        self.chk_autopilot.blockSignals(True)
        self.chk_autopilot.setChecked(checked)
        self.chk_autopilot.blockSignals(False)
        self.agent_term_btn.setText(i18n.tr("chat.agent_terminal_on", "Ajan Terminali: AÇIK") if checked else i18n.tr("chat.agent_terminal", "Ajan Terminali"))

    def _sync_agent_toggle_from_drawer(self, checked: bool):
        self.agent_term_btn.setChecked(checked)

    def _is_agent_terminal_enabled(self) -> bool:
        return self.agent_term_btn.isChecked() or self.template_combo.currentIndex() == 1

    # ---- Paint Kanvası ----
    def _open_paint_canvas(self):
        canvas = InlinePaintCanvas(parent=self.messages_widget)
        canvas.attach_sketch_requested.connect(self._on_sketch_attached)
        self.messages_layout.addWidget(canvas)
        self._scroll_to_bottom()

    @pyqtSlot(str)
    def _on_sketch_attached(self, png_path: str):
        self._attach_image(png_path)
        self.input_field.setFocus()

    # ---- Çoklu Dosya Sürükle-Bırak ----
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                ext = Path(url.toLocalFile()).suffix.lower()
                if ext in IMAGE_EXTS or ext in ATTACHABLE_TEXT_EXTS:
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            accepted = False
            for url in event.mimeData().urls():
                fp = url.toLocalFile()
                ext = Path(fp).suffix.lower()
                if ext in IMAGE_EXTS:
                    self._attach_image(fp); accepted = True
                elif ext in ATTACHABLE_TEXT_EXTS:
                    self._attach_text_file(fp); accepted = True
            if accepted:
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _pick_any_file(self):
        fp, _ = QFileDialog.getOpenFileName(
            self, "Görsel, Kod veya Belge Seç", os.path.expanduser("~"),
            "Desteklenenler (*.png *.jpg *.jpeg *.webp *.bmp *.py *.c *.cpp *.h *.sh *.md *.txt *.json *.yaml *.csv *.log *.svg *.pdf);;Tümü (*)"
        )
        if not fp:
            return
        if Path(fp).suffix.lower() in IMAGE_EXTS:
            self._attach_image(fp)
        else:
            self._attach_text_file(fp)

    def _capture_screen_to_chat(self):
        """Masaüstü ekran görüntüsünü yakalayıp Vision LLM için sohbete ekler (Qt + Wayland/X11 yedekleri)."""
        try:
            cap_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_captures"))
            cap_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            cap_dir = Path(tempfile.gettempdir())
        dst = cap_dir / f"screen_{int(time.time() * 1000)}.png"

        captured = False
        try:
            scr = QApplication.primaryScreen()
            if scr is not None:
                pix = scr.grabWindow(0)
                if not pix.isNull() and pix.width() > 32 and pix.height() > 32:
                    captured = pix.save(str(dst), "PNG")
        except Exception:
            captured = False

        if not captured:
            for tool_cmd in (
                (["grim", str(dst)] if shutil.which("grim") else None),
                (["gnome-screenshot", "-f", str(dst)] if shutil.which("gnome-screenshot") else None),
                (["spectacle", "-b", "-n", "-o", str(dst)] if shutil.which("spectacle") else None),
                (["scrot", str(dst)] if shutil.which("scrot") else None),
            ):
                if not tool_cmd:
                    continue
                try:
                    rc = subprocess.run(tool_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8).returncode
                    if rc == 0 and dst.is_file() and dst.stat().st_size > 256:
                        captured = True
                        break
                except Exception:
                    continue

        if captured and dst.is_file():
            self._attach_image(str(dst))
            self.input_field.setFocus()
        else:
            QMessageBox.information(
                self,
                i18n.tr("chat.screen_capture_err_title", "Ekran Görüntüsü Alınamadı"),
                i18n.tr("chat.screen_capture_err_msg", "Masaüstü ekran görüntüsü alınamadı (grim / gnome-screenshot / scrot / Qt)."),
            )

    def _open_chat_search(self):
        self.chat_search_bar.setVisible(True)
        self.chat_search_input.setFocus()
        self.chat_search_input.selectAll()
        self._run_chat_search(self.chat_search_input.text())

    def _close_chat_search(self):
        self.chat_search_bar.setVisible(False)
        self.chat_search_input.clear()
        self._search_matches = []
        self._search_idx = -1
        for i in range(self.messages_layout.count()):
            it = self.messages_layout.itemAt(i)
            w = it.widget() if it else None
            if w is not None:
                w.setStyleSheet("")
        self.input_field.setFocus()

    def _run_chat_search(self, query: str):
        q = (query or "").strip().lower()
        self._search_matches = []
        self._search_idx = -1
        for i in range(self.messages_layout.count()):
            it = self.messages_layout.itemAt(i)
            w = it.widget() if it else None
            if w is None and it and it.layout() and it.layout().count() > 0:
                w = it.layout().itemAt(0).widget()
            if w is None:
                continue
            w.setStyleSheet("")
            if not q:
                continue
            txt = (
                getattr(w, "_answer_text", "")
                or getattr(w, "_text", "")
                or getattr(w, "command", "")
            )
            if q in str(txt).lower():
                self._search_matches.append(w)
        if self._search_matches:
            self._search_idx = 0
            self._highlight_search_target()
        else:
            self.chat_search_count_lbl.setText("0/0")

    def _step_chat_search(self, delta: int):
        if not self._search_matches:
            return
        self._search_idx = (self._search_idx + delta) % len(self._search_matches)
        self._highlight_search_target()

    def _highlight_search_target(self):
        if not (0 <= self._search_idx < len(self._search_matches)):
            return
        for idx, w in enumerate(self._search_matches):
            if idx == self._search_idx:
                w.setStyleSheet("border: 2px solid #38bdf8; border-radius: 10px;")
                self.scroll_area.ensureWidgetVisible(w, 20, 60)
            else:
                w.setStyleSheet("border: 1px solid rgba(56,189,248,0.35); border-radius: 10px;")
        self.chat_search_count_lbl.setText(f"{self._search_idx + 1}/{len(self._search_matches)}")

    def _attach_image(self, fp: str):
        if not os.path.isfile(fp):
            return
        ext = Path(fp).suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext == "jpg" else f"image/{ext or 'png'}"
        try:
            b64 = base64.b64encode(Path(fp).read_bytes()).decode("utf-8")
            self._attached_image = {"path": fp, "mime": mime, "b64": b64, "name": Path(fp).name}
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Görsel Hatası", str(e))

    def _attach_text_file(self, fp: str):
        if not os.path.isfile(fp):
            return
        p = Path(fp)
        try:
            if p.suffix.lower() == ".pdf":
                content = subprocess.check_output(["pdftotext", fp, "-"], stderr=subprocess.DEVNULL, text=True, timeout=15)
            else:
                content = p.read_text(encoding="utf-8", errors="ignore")
            content = content[:36000]
            self._attached_files = [f for f in self._attached_files if f["name"] != p.name]
            self._attached_files.append({"name": p.name, "content": content})
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Dosya Okuma Hatası", str(e))

    def _clear_all_attachments(self):
        self._attached_image = None
        self._attached_files = []
        self._rebuild_attach_bar()

    def _remove_attached_file(self, fname: str):
        self._attached_files = [f for f in self._attached_files if f["name"] != fname]
        self._rebuild_attach_bar()

    def _rebuild_attach_bar(self):
        while self.attach_bar_layout.count():
            it = self.attach_bar_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        has_any = bool(self._attached_image or self._attached_files)
        self.attach_bar.setVisible(has_any)
        if not has_any:
            return
        if self._attached_image:
            thumb = QLabel()
            pix = QPixmap(self._attached_image["path"])
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.attach_bar_layout.addWidget(thumb)
            chip = QPushButton(f"🖼 {self._attached_image['name']} ✖")
            chip.setProperty("class", "mini-btn")
            chip.clicked.connect(lambda: (setattr(self, "_attached_image", None), self._rebuild_attach_bar()))
            self.attach_bar_layout.addWidget(chip)
        for af in self._attached_files:
            fn = af["name"]
            chip = QPushButton(f"📎 {fn} ({len(af['content']) // 1024 or 1} KB) ✖")
            chip.setProperty("class", "mini-btn")
            chip.clicked.connect(lambda _c, name=fn: self._remove_attached_file(name))
            self.attach_bar_layout.addWidget(chip)
        self.attach_bar_layout.addStretch()

    # ---- Bağlam Doluluk Barı & Tek Tıkla Özetle ----
    def _update_context_bar(self):
        total_chars = 0
        for m in self._messages:
            c = m.get("content", "")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            total_chars += len(str(c))
        est_tok = total_chars // 4
        max_ctx = max(2048, int(self.llm_engine.ctx_size or 8192))
        pct = min(100, int((est_tok / float(max_ctx)) * 100))
        self.ctx_bar.setValue(pct)
        tok_s = f"{est_tok / 1000:.1f}K" if est_tok >= 1000 else str(est_tok)
        ctx_s = f"{max_ctx // 1024}K" if max_ctx >= 1024 else str(max_ctx)
        self.ctx_bar.setFormat(f"Ctx: {tok_s}/{ctx_s} (%{pct})")

    def _compact_context(self):
        if self._is_generating or not self.llm_engine.is_running():
            QMessageBox.information(self, "Bağlam Özetle", "Özetleme için bellekte aktif bir model olmalı ve üretim devam etmemelidir.")
            return
        if len(self._messages) < 3:
            QMessageBox.information(self, "Bağlam Özetle", "Özetlenecek kadar mesaj henüz birikmedi.")
            return
        transcript = []
        for m in self._messages:
            c = m.get("display") or m.get("content", "")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            role = "Kullanıcı" if m.get("role") == "user" else ("Terminal" if m.get("role") == "tool" else "Asistan")
            transcript.append(f"{role}: {str(c)[:1200]}")
        compact_prompt = (
            "Aşağıdaki sohbet geçmişini sonraki sorularda bağlam olarak kullanılmak üzere "
            "tüm önemli teknik kararları, dosya yollarını ve sonuçları koruyarak kısa maddeler halinde özetle:\n\n"
            + "\n".join(transcript[-24:])
        )
        self._compact_mode = True
        self._start_llm_request(
            payload_msgs=[{"role": "system", "content": "Kısa ve eksiksiz teknik özet çıkar."}, {"role": "user", "content": compact_prompt}],
            placeholder_text="Sohbet geçmişi özetleniyor...",
            allow_tools=False
        )

    # ---- RAG & Dışa Aktar ----
    def _refresh_rag_summary(self):
        rows, chunks = self.rag_mgr.get_summary()
        self.lbl_rag_stat.setText(f"{len(rows)} belge ({chunks} parça)")

    def _rag_add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "RAG Belge/Kod Ekle", os.path.expanduser("~"), "Belgeler (*.pdf *.md *.txt *.py *.c *.cpp *.h *.json *.yaml *.sh *.csv *.log)")
        for f in files:
            self.rag_mgr.add_file(f)
        self._refresh_rag_summary()

    def _rag_add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "RAG Klasörü Seç", os.path.expanduser("~"))
        if d:
            self.rag_mgr.add_directory(d)
            self._refresh_rag_summary()

    def _rag_clear(self):
        self.rag_mgr.clear_all()
        self._refresh_rag_summary()

    def _export_markdown(self):
        if not self._messages:
            return
        fp, _ = QFileDialog.getSaveFileName(self, "Sohbeti Kaydet", os.path.expanduser("~/sohbet.md"), "Markdown (*.md)")
        if not fp:
            return
        lines = [f"# Linux AI Studio Sohbet Günlüğü\n- Tarih: {time.strftime('%Y-%m-%d %H:%M')}\n- Model: {self.llm_engine.current_model_name or '—'}\n\n---\n"]
        for m in self._messages:
            r = m.get("role")
            if r == "tool":
                lines.append(f"### 🤖 Ajan Terminali (`{m.get('command', '')}`)\n```text\n{m.get('content', '')}\n```\n")
                continue
            role = "Kullanıcı" if r == "user" else "Asistan"
            content = m.get("display") or m.get("content", "")
            if isinstance(content, list):
                content = " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
            if m.get("thinking"):
                lines.append(f"### {role} (Düşünce)\n> {m['thinking']}\n")
            lines.append(f"### {role}\n{content}\n")
        Path(fp).write_text("\n".join(lines), encoding="utf-8")

    # ---- Dil & Aktif Model Durumu ----
    def _refresh_llm_models(self):
        self._on_engine_state("loaded" if self.llm_engine.is_running() else "idle")
        self._update_context_bar()

    def retranslate_ui(self):
        self.tpl_label.setText(i18n.tr("chat.template", "Şablon:"))
        cur = max(self.template_combo.currentIndex(), 0)
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        tpls = i18n.tr("chat.templates", ["Genel Asistan", "Linux Sistem Yöneticisi", "Kıdemli Yazılım Uzmanı", "Kısa ve Net Özet"])
        if isinstance(tpls, list):
            self.template_combo.addItems(tpls)
        if cur < self.template_combo.count():
            self.template_combo.setCurrentIndex(cur)
        self.template_combo.blockSignals(False)
        self.input_field.setPlaceholderText(i18n.tr("chat.input_placeholder", "Mesaj yazın..."))
        self.send_btn.setText(i18n.tr("chat.send", "Gönder"))
        self.stop_btn.setText(i18n.tr("chat.stop", "Durdur"))
        self.new_chat_btn.setText(i18n.tr("chat.new_chat", "Yeni"))
        self.agent_term_btn.setText(i18n.tr("chat.agent_terminal_on", "Ajan Terminali: AÇIK") if self.agent_term_btn.isChecked() else i18n.tr("chat.agent_terminal", "Ajan Terminali"))
        self.compact_btn.setText(i18n.tr("chat.compact", "Özetle"))
        self.go_models_btn.setText(i18n.tr("chat.go_models", "Modeller →"))
        self.hd_title.setText(i18n.tr("chat.history_title", "Sohbet Geçmişi"))
        self.history_search.setPlaceholderText(i18n.tr("chat.history_search", "Geçmişte ara..."))
        self.clear_all_btn.setText(i18n.tr("chat.clear_history", "Tüm Geçmişi Temizle"))
        self.loop_title.setText(i18n.tr("chat.loop_title", "Ajan Terminali & AI Loop"))
        self.chk_autopilot.setText(i18n.tr("chat.autopilot", "Otonom Ajan"))
        self.lbl_perm.setText(i18n.tr("chat.permission", "Yetki:"))
        self.rag_title.setText(i18n.tr("chat.rag_title", "Yerel RAG Belgeleri"))
        self.chk_use_rag.setText(i18n.tr("chat.rag_enable", "RAG ile zenginleştir"))
        self.b_rf.setText(i18n.tr("chat.add_file", "Dosya"))
        self.b_rd.setText(i18n.tr("chat.add_folder", "Klasör"))
        self.b_rc.setText(i18n.tr("chat.clear", "Temizle"))
        self.export_btn.setText(i18n.tr("chat.export_md", "Sohbeti .md Dışa Aktar"))
        if hasattr(self, "chat_search_input"):
            self.chat_search_input.setPlaceholderText(i18n.tr("chat.search_placeholder", "Sohbette ara (Ctrl+F)..."))
        if hasattr(self, "screen_btn"):
            self.screen_btn.setToolTip(i18n.tr("chat.screen_capture_tip", "Masaüstü Ekran Görüntüsü Yakala → Vision LLM'e Ekle"))
        st_now = "loaded" if self.llm_engine.is_running() else ("loading" if self.llm_engine.is_loading() else "idle")
        self._on_engine_state(st_now)

    @pyqtSlot(str)
    def _on_engine_state(self, state: str):
        if state in ("loaded", "active") and self.llm_engine.current_model_name:
            b = self.llm_engine.current_backend.upper()
            ctx = self.llm_engine.ctx_size
            ctx_k = f"{ctx // 1024}K" if ctx >= 1024 else str(ctx)
            self.active_model_badge.setText(f"● {self.llm_engine.current_model_name} [{b} • {ctx_k}]")
            self.active_model_badge.setProperty("class", "badge-live")
            self.go_models_btn.setVisible(False)
        elif state == "loading":
            self.active_model_badge.setText(i18n.pick("⏳ Model belleğe yükleniyor...", "⏳ Loading model into memory..."))
            self.active_model_badge.setProperty("class", "badge")
            self.go_models_btn.setVisible(False)
        else:
            self.active_model_badge.setText(i18n.pick("○ Bellekte yüklü model yok", "○ No model loaded in memory"))
            self.active_model_badge.setProperty("class", "badge")
            self.go_models_btn.setVisible(True)
        self.active_model_badge.style().unpolish(self.active_model_badge)
        self.active_model_badge.style().polish(self.active_model_badge)
        self._update_context_bar()

    # ---- Manuel Terminal & Otonom Ajan Terminali Kuyruğu ----
    def _prompt_manual_terminal(self):
        cmd, ok = QInputDialog.getText(self, "Linux Terminal Komutu", "Sohbet içinde çalıştırılacak komut:")
        if ok and cmd.strip():
            self._add_manual_terminal_card(cmd.strip(), auto_run=True)

    def _add_manual_terminal_card(self, command: str, auto_run: bool = False):
        card = InlineTerminalCard(command, auto_run=auto_run, auto_feed=False, is_agent=False, cwd=self._agent_cwd, permission_mode="full", parent=self.messages_widget)
        card.state_changed.connect(self._on_terminal_card_state)
        card.feed_to_model_requested.connect(self._manual_feed_terminal_output)
        self.messages_layout.addWidget(card)
        self._scroll_to_bottom()

    @pyqtSlot(str, str)
    def _manual_feed_terminal_output(self, cmd: str, output: str):
        """Kullanıcı manuel açtığı terminalin çıktısını modele gönderirse ajan aracı çıktısı olarak iletir (kullanıcı balonu açmaz)."""
        if self._is_generating or not self.llm_engine.is_running():
            return
        snippet = output[-3500:] if len(output) > 3500 else output
        self._messages.append({
            "id": self._new_msg_id(),
            "role": "tool",
            "tool_call_id": "",
            "name": "run_terminal",
            "native_tool": False,
            "command": cmd,
            "exit_code": 0,
            "cwd": self._agent_cwd,
            "content": f"$ {cmd}\n{snippet}"
        })
        self._save_current_session()
        self._trigger_llm_for_current_history()

    def _enqueue_agent_tool_batch(self, items: list):
        """items: [(tool_call_id, command, is_native_tool), ...]"""
        if not items:
            return
        self._pending_tool_batch = list(items)
        self._run_next_agent_tool()

    def _run_next_agent_tool(self):
        if self._stop_stream or not self._pending_tool_batch:
            self._current_tool_item = None
            return
        max_loops = self.loop_max_spin.value()
        tc_id, cmd, is_native = self._pending_tool_batch.pop(0)
        self._current_tool_item = (tc_id, cmd, is_native)

        perm_mode = self.perm_combo.currentData() or "safe"
        step_lbl = f"Tur {self._loop_turn + 1}/{max_loops}"
        self.loop_badge.setText(f"🤖 Ajan Çalışıyor • {step_lbl}")
        self.loop_badge.setVisible(True)

        card = InlineTerminalCard(
            command=cmd,
            auto_run=True,
            auto_feed=True,
            is_agent=True,
            cwd=self._agent_cwd,
            permission_mode=perm_mode,
            step_label=step_lbl,
            parent=self.messages_widget
        )
        card.state_changed.connect(self._on_terminal_card_state)
        card.command_completed.connect(self._on_agent_tool_finished)
        h = QHBoxLayout()
        h.addWidget(card, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)
        self._scroll_to_bottom()

    @pyqtSlot(str, int, str, str)
    def _on_agent_tool_finished(self, cmd: str, exit_code: int, output: str, new_cwd: str):
        self._agent_cwd = new_cwd or self._agent_cwd
        if not self._current_tool_item:
            return
        tc_id, _, is_native = self._current_tool_item
        self._current_tool_item = None

        snippet = output[-4000:] if len(output) > 4000 else output
        tool_body = f"Çalışma Dizini (cwd): {self._agent_cwd}\nÇıkış Kodu: {exit_code}\nÇıktı:\n{snippet}"
        self._messages.append({
            "id": self._new_msg_id(),
            "role": "tool",
            "tool_call_id": tc_id,
            "name": "run_terminal",
            "native_tool": is_native,
            "command": cmd,
            "exit_code": exit_code,
            "cwd": self._agent_cwd,
            "content": tool_body
        })
        self._save_current_session()
        self._update_context_bar()

        # Aynı asistan turunda bekleyen başka paralel tool çağrısı varsa sıradakini çalıştır
        if self._pending_tool_batch and not self._stop_stream:
            self._run_next_agent_tool()
            return

        # Tüm araçlar bitti -> Kullanıcı balonu OLMADAN doğrudan ajanın bir sonraki düşünme/yanıt turunu başlat!
        if self._stop_stream or not self.llm_engine.is_running():
            self.loop_badge.setVisible(False)
            return

        self._loop_turn += 1
        max_loops = self.loop_max_spin.value()
        if self._loop_turn > max_loops:
            self.loop_badge.setVisible(False)
            self._trigger_llm_for_current_history(allow_tools=False)
            return

        self.loop_badge.setText(f"🤖 Ajan Analiz Ediyor • Tur {self._loop_turn}/{max_loops}")
        self._trigger_llm_for_current_history(allow_tools=True)

    @pyqtSlot(str, str)
    def _on_terminal_card_state(self, st: str, cmd: str):
        if st == "active":
            self.llm_engine.set_tool_active(True, cmd.split()[0] if cmd else "shell")
            self.llm_engine.state_changed.emit("active")
        else:
            self.llm_engine.set_tool_active(False, "")
            self.llm_engine.state_changed.emit("loaded" if self.llm_engine.is_running() else "idle")

    # ---- Mesaj Gönderme, Düzenleme, Silme, Yeniden Üretme ve Dallandırma ----
    def _handle_send(self):
        if self._is_generating:
            return
        raw_text = self.input_field.toPlainText().strip()
        has_img = self._attached_image is not None
        has_files = bool(self._attached_files)
        if not raw_text and not has_img and not has_files:
            return
        self.input_field.clear()
        self._loop_turn = 0
        self._pending_tool_batch = []
        self._current_tool_item = None
        self.loop_badge.setVisible(False)

        if raw_text.lower().startswith("run:") and not has_img and not has_files:
            cmd = raw_text[4:].strip()
            if cmd:
                self._add_manual_terminal_card(cmd, auto_run=True)
            return

        text = raw_text or ("Bu görseli detaylı analiz edip açıkla." if has_img else "Ekli dosyaları inceleyip özetle.")
        img_path = None
        attached_names = [f["name"] for f in self._attached_files]

        file_prefix = ""
        if self._attached_files:
            blocks = [f"--- [Ek Dosya: {f['name']}] ---\n{f['content']}" for f in self._attached_files]
            file_prefix = "\n\n".join(blocks) + "\n\n"

        if has_img:
            img_path = self._attached_image["path"]
            full_text = file_prefix + text
            api_content = [
                {"type": "text", "text": full_text},
                {"type": "image_url", "image_url": {"url": f"data:{self._attached_image['mime']};base64,{self._attached_image['b64']}"}}
            ]
            display_text = text
        else:
            api_content = file_prefix + text
            display_text = text
            if self.chk_use_rag.isChecked():
                aug, sources = self.rag_mgr.build_augmented_prompt(text, top_k=4)
                if sources:
                    api_content = file_prefix + aug
                    display_text = f"{text}\n\n[RAG: {', '.join(sources)}]"

        self._clear_all_attachments()
        self._dispatch_user_message(display_text=display_text, api_content=api_content, img_path=img_path, attachments=attached_names)

    def _dispatch_user_message(self, display_text: str, api_content, img_path: str = None, attachments: list = None):
        uid = self._new_msg_id()
        ts = time.strftime("%H:%M")
        msg_obj = {
            "id": uid, "role": "user", "content": api_content,
            "display": display_text, "img_path": img_path or "",
            "attachments": list(attachments or []), "ts": ts
        }
        self._messages.append(msg_obj)
        self._add_user_widget(msg_obj)
        self._save_current_session()
        self._update_context_bar()

        if not self.llm_engine.is_running():
            aid = self._new_msg_id()
            info_msg = (
                "Bellekte yüklü bir dil modeli yok. "
                "Sol menüden **Modeller** bölümüne geçip istediğiniz dil modelini yükleyebilirsiniz.\n"
                "(Terminal için `>_`, çizim için `🎨` butonunu model olmadan da kullanabilirsiniz.)"
            )
            self._add_assistant_widget({"id": aid, "role": "assistant", "content": info_msg, "thinking": "", "stats": {}}, render_rich=True)
            return

        self._trigger_llm_for_current_history(allow_tools=True)

    def _build_api_messages(self, sys_prompt: str, use_native_tools: bool) -> list:
        out = [{"role": "system", "content": sys_prompt}]
        for m in self._messages[-30:]:
            role = m.get("role")
            if role == "user":
                out.append({"role": "user", "content": m.get("content", "")})
            elif role == "assistant":
                if use_native_tools and m.get("tool_calls"):
                    out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": m["tool_calls"]})
                else:
                    out.append({"role": "assistant", "content": m.get("content") or ""})
            elif role == "tool":
                if use_native_tools and m.get("native_tool") and m.get("tool_call_id"):
                    out.append({
                        "role": "tool",
                        "tool_call_id": m["tool_call_id"],
                        "name": m.get("name", "run_terminal"),
                        "content": m.get("content", "")
                    })
                else:
                    # Native tool desteklemeyen modelde sistem aracı gözlemi (ekranda asla kullanıcı balonu açmaz!)
                    out.append({
                        "role": "user",
                        "content": (
                            f"[OTONOM TERMİNAL ARACI DÖNÜŞÜ]\n{m.get('content', '')}\n\n"
                            "(Bu terminal aracının kendi dönüşüdür, kullanıcı mesajı değildir. "
                            "Eksik bilgi varsa yeni komut çalıştır; bilgi tamamsa kullanıcıya doğrudan nihai yanıtı ver.)"
                        )
                    })
        return out

    def _trigger_llm_for_current_history(self, allow_tools: bool = True):
        mcfg = self.model_store.get_model_config(self.llm_engine.current_model_path) if self.llm_engine.current_model_path else {}
        custom_sys = str(mcfg.get("system_prompt") or "").strip()
        tpl_idx = self.template_combo.currentIndex()
        agent_on = allow_tools and self._is_agent_terminal_enabled()

        sys_prompt = custom_sys or SYSTEM_PROMPTS.get(tpl_idx, SYSTEM_PROMPTS[0])
        if agent_on and AGENT_SHELL_RULE not in sys_prompt:
            sys_prompt = sys_prompt + "\n\n" + AGENT_SHELL_RULE
        if agent_on:
            sys_prompt += f"\n(Mevcut çalışma dizinin: {self._agent_cwd})"

        # Cortiq veya native tool destekli llama-server için şema
        use_native_tools = agent_on and (not self.llm_engine.current_backend.startswith("cortiq"))
        payload_msgs = self._build_api_messages(sys_prompt, use_native_tools=use_native_tools)
        self._start_llm_request(payload_msgs, placeholder_text="...", allow_tools=use_native_tools)

    def _start_llm_request(self, payload_msgs: list, placeholder_text: str = "...", allow_tools: bool = False):
        self._stop_stream = False
        self._is_generating = True
        self.send_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.llm_engine.state_changed.emit("active")
        self.llm_engine.update_metrics(client_status="Sohbet Yanıtı Üretiliyor...", prompt_pct=10, tokens=0)

        self._active_turn_id = self._new_msg_id()
        self._active_turn = self._add_assistant_widget(
            {"id": self._active_turn_id, "role": "assistant", "content": placeholder_text, "thinking": "", "stats": {}},
            render_rich=False
        )

        gw_port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        gw_key = self.gateway.api_key if self.gateway else ""
        url = f"http://127.0.0.1:{gw_port}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {gw_key}"} if gw_key else {}

        est_ptok = 0
        for mm in payload_msgs:
            mc = mm.get("content", "")
            if isinstance(mc, list):
                mc = " ".join(x.get("text", "") for x in mc if isinstance(x, dict) and x.get("type") == "text")
            est_ptok += max(1, len(str(mc)) // 4)

        payload = self._build_chat_payload(payload_msgs, allow_tools=allow_tools)
        w = ChatStreamWorker(url, headers, payload, self.llm_engine, est_ptok, parent=self)
        w.chunk.connect(self._on_stream_chunk, Qt.ConnectionType.QueuedConnection)
        w.finished_stream.connect(self._on_stream_finished, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(lambda ref=w: self._old_workers.remove(ref) if ref in self._old_workers else None)
        self._old_workers.append(w)
        self._stream_worker_obj = w
        w.start()

    def _build_chat_payload(self, messages: list, allow_tools: bool = False) -> dict:
        mcfg = self.model_store.get_model_config(self.llm_engine.current_model_path) if self.llm_engine.current_model_path else {}
        payload = {
            "model": self.llm_engine.current_model_name or "local",
            "messages": messages,
            "stream": True,
            "temperature": float(mcfg.get("temperature", 0.7)),
            "top_p": float(mcfg.get("top_p", 0.95)),
            "top_k": int(mcfg.get("top_k", 40)),
            "min_p": float(mcfg.get("min_p", 0.05)),
            "repeat_penalty": float(mcfg.get("repeat_penalty", 1.0)),
            "repeat_last_n": int(mcfg.get("repeat_last_n", 64)),
            "presence_penalty": float(mcfg.get("presence_penalty", 0.0)),
            "frequency_penalty": float(mcfg.get("frequency_penalty", 0.0)),
        }
        if allow_tools:
            payload["tools"] = AGENT_TERMINAL_TOOLS
            payload["tool_choice"] = "auto"
        if int(mcfg.get("max_tokens", 0) or 0) > 0:
            payload["max_tokens"] = int(mcfg["max_tokens"])
        if int(mcfg.get("seed", -1)) >= 0:
            payload["seed"] = int(mcfg["seed"])
        if float(mcfg.get("dry_multiplier", 0.0) or 0.0) > 0.0:
            payload["dry_multiplier"] = float(mcfg["dry_multiplier"])
            payload["dry_base"] = float(mcfg.get("dry_base", 1.75))
        if float(mcfg.get("xtc_probability", 0.0) or 0.0) > 0.0:
            payload["xtc_probability"] = float(mcfg["xtc_probability"])
            payload["xtc_threshold"] = float(mcfg.get("xtc_threshold", 0.10))
        if float(mcfg.get("dynatemp_range", 0.0) or 0.0) > 0.0:
            payload["dynatemp_range"] = float(mcfg["dynatemp_range"])
        if float(mcfg.get("typical_p", 1.0) or 1.0) < 1.0:
            payload["typical_p"] = float(mcfg["typical_p"])
        if int(mcfg.get("mirostat", 0) or 0) > 0:
            payload["mirostat"] = int(mcfg["mirostat"])
        rmode = str(mcfg.get("reasoning_mode", "auto")).lower()
        if rmode == "off":
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        elif rmode == "on":
            payload["chat_template_kwargs"] = {"enable_thinking": True}
        return payload

    def cancel_stream(self):
        self._stop_stream = True
        self._loop_turn = 0
        self._pending_tool_batch = []
        self._current_tool_item = None
        self.loop_badge.setVisible(False)
        if self._stream_worker_obj is not None:
            self._stream_worker_obj.abort()

    @pyqtSlot(str, str, str)
    def _on_stream_chunk(self, kind: str, tok: str, live_stats: str):
        if not self._active_turn:
            return
        if kind == "think":
            self._active_turn.append_thinking(tok, live_stats)
        else:
            self._active_turn.append_answer(tok, live_stats)
        self._scroll_to_bottom()

    @staticmethod
    def _extract_cmd_from_tool_call(tc: dict) -> str:
        fn = tc.get("function") or {}
        raw_args = str(fn.get("arguments") or "").strip()
        if not raw_args:
            return ""
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return str(parsed.get("command") or parsed.get("cmd") or parsed.get("script") or "").strip()
            if isinstance(parsed, str):
                return parsed.strip()
        except Exception:
            m = re.search(r'"(?:command|cmd)"\s*:\s*"([^"]+)"', raw_args)
            if m:
                return m.group(1).replace("\\n", "\n").strip()
        return ""

    @pyqtSlot(str, str, list, dict, str)
    def _on_stream_finished(self, answer_text: str, thinking_text: str, tool_calls: list, stats: dict, err: str):
        self._is_generating = False
        self.stop_btn.setVisible(False)
        self.send_btn.setVisible(True)
        self.llm_engine.state_changed.emit("loaded" if self.llm_engine.is_running() else "idle")
        self.llm_engine.update_metrics(client_status="İstek Bekleniyor...")

        was_compact = self._compact_mode
        self._compact_mode = False

        if was_compact:
            if not err and answer_text:
                self._messages = [{
                    "id": self._new_msg_id(), "role": "assistant",
                    "content": f"[Önceki Sohbet Özeti]\n{answer_text}",
                    "thinking": "", "stats": stats
                }]
                self._rebuild_all_message_widgets()
                self._save_current_session()
                self._update_context_bar()
            elif self._active_turn:
                self._active_turn.set_answer_text(f"Özetleme hatası: {err}")
            self._active_turn = None
            return

        # 1) Native tool_calls içindeki komutları ayıkla
        native_batch = []
        for tc in (tool_calls or []):
            cmd = self._extract_cmd_from_tool_call(tc)
            if cmd:
                native_batch.append((tc.get("id") or f"call_{int(time.time() * 1000)}", cmd, True))

        if self._active_turn:
            if err:
                self._active_turn.set_answer_text(f"Akış hatası: {err}")
            elif not answer_text and not thinking_text and not native_batch:
                self._active_turn.set_answer_text("Model boş yanıt döndürdü. Ayrıntılar için Sunucu Konsolu'nu kontrol edin.")
            else:
                if not answer_text and native_batch:
                    self._active_turn.mark_tool_invoked(native_batch[0][1])
                elif not answer_text and thinking_text:
                    self._active_turn.set_answer_text("(Yalnızca düşünce çıktısı üretildi — yukarıdaki Düşünce Kartını açın.)")
                self._active_turn.finalize_markdown_and_stats(
                    stats.get("think_stats_str", ""),
                    stats.get("answer_stats_str", "")
                )

        if not err and (answer_text or thinking_text or native_batch):
            msg_rec = {
                "id": self._active_turn_id or self._new_msg_id(),
                "role": "assistant",
                "content": answer_text,
                "thinking": thinking_text,
                "stats": stats
            }
            if tool_calls:
                msg_rec["tool_calls"] = tool_calls
            self._messages.append(msg_rec)
            self._save_current_session()
            self._update_context_bar()

            if "[OPEN_CANVAS]" in answer_text:
                self._open_paint_canvas()

            if self._stop_stream:
                self._active_turn = None
                self.loop_badge.setVisible(False)
                return

            # Öncelik 1: Native OpenAI tool_calls (Model bizzat run_terminal çağırdı!)
            if native_batch:
                self._active_turn = None
                self._enqueue_agent_tool_batch(native_batch)
                return

            # Öncelik 2: Fallback [RUN_CMD] / ```bash ... ``` yakalama
            cmds = []
            for c in re.findall(r"\[RUN_CMD\](.*?)\[/RUN_CMD\]", answer_text, flags=re.DOTALL):
                if c.strip():
                    cmds.append(c.strip())
            for c in re.findall(r"```(?:bash|sh)\s*\n(.*?)```", answer_text, flags=re.DOTALL):
                cl = c.strip()
                if cl and not cl.startswith("#") and cl not in cmds:
                    cmds.append(cl)

            if cmds and self._is_agent_terminal_enabled():
                self._active_turn = None
                fb_batch = [(f"fb_{int(time.time() * 1000)}_{i}", c, False) for i, c in enumerate(cmds[:3])]
                self._enqueue_agent_tool_batch(fb_batch)
                return
            elif cmds:
                for cmd in cmds[:3]:
                    self._add_manual_terminal_card(cmd, auto_run=False)
            else:
                self._loop_turn = 0
                self.loop_badge.setVisible(False)

        self._active_turn = None
        self._scroll_to_bottom()

    # ---- Mesaj Bazlı Aksiyonlar ----
    def _find_msg_index(self, msg_id: str) -> int:
        for i, m in enumerate(self._messages):
            if m.get("id") == msg_id:
                return i
        return -1

    @pyqtSlot(str)
    def _delete_single_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        self._messages.pop(idx)
        self._rebuild_all_message_widgets()
        self._save_current_session()
        self._update_context_bar()

    @pyqtSlot(str)
    def _edit_user_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        cur_txt = str(self._messages[idx].get("display") or self._messages[idx].get("content") or "")
        new_txt, ok = QInputDialog.getMultiLineText(self, "Mesajı Düzenle", "Düzenlenmiş mesaj (bu noktadan sonrası yeniden üretilir):", cur_txt)
        if not ok or not new_txt.strip():
            return
        self._messages = self._messages[:idx]
        self._rebuild_all_message_widgets()
        self._dispatch_user_message(display_text=new_txt.strip(), api_content=new_txt.strip())

    @pyqtSlot(str)
    def _regenerate_assistant_message(self, msg_id: str):
        if self._is_generating or not self.llm_engine.is_running():
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        self._messages = self._messages[:idx]
        self._rebuild_all_message_widgets()
        self._save_current_session()
        self._loop_turn = 0
        self._trigger_llm_for_current_history(allow_tools=True)

    @pyqtSlot(str)
    def _fork_from_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        cloned = [dict(m, id=self._new_msg_id()) for m in self._messages[:idx + 1]]
        new_sid = f"chat_{int(time.time() * 1000)}"
        orig_title = self._sessions.get(self._current_session_id, {}).get("title", "Sohbet")
        self._current_session_id = new_sid
        self._messages = cloned
        self._sessions[new_sid] = {"title": f"⑂ {orig_title[:28]}", "updated": int(time.time()), "messages": []}
        self._save_current_session(preserve_title=True)
        self._rebuild_all_message_widgets()
        self._update_context_bar()

    # ---- Widget Ekleme & Geçmişten Yeniden Çizme ----
    def _add_user_widget(self, msg_obj: dict):
        w = UserTurnWidget(
            msg_id=msg_obj["id"],
            display_text=str(msg_obj.get("display") or msg_obj.get("content") or ""),
            img_path=msg_obj.get("img_path") or None,
            attachments=msg_obj.get("attachments") or [],
            timestamp=msg_obj.get("ts") or "",
            parent=self.messages_widget
        )
        w.delete_requested.connect(self._delete_single_message)
        w.edit_requested.connect(self._edit_user_message)
        w.fork_requested.connect(self._fork_from_message)
        self.messages_layout.addWidget(w)
        self._scroll_to_bottom()

    def _add_assistant_widget(self, msg_obj: dict, render_rich: bool = True) -> AssistantTurnWidget:
        turn = AssistantTurnWidget(
            msg_id=msg_obj["id"],
            initial_answer=str(msg_obj.get("content") or ""),
            initial_thinking=str(msg_obj.get("thinking") or ""),
            stats=msg_obj.get("stats") or {},
            render_rich=render_rich,
            parent=self.messages_widget
        )
        turn.delete_requested.connect(self._delete_single_message)
        turn.regenerate_requested.connect(self._regenerate_assistant_message)
        turn.fork_requested.connect(self._fork_from_message)
        turn.studio_bridge_requested.connect(self.studio_bridge_requested.emit)
        turn.sketch_attached.connect(self._on_sketch_attached)
        h = QHBoxLayout()
        h.addWidget(turn, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)
        self._scroll_to_bottom()
        return turn

    def _add_replay_tool_widget(self, msg_obj: dict):
        card = InlineTerminalCard(
            command=str(msg_obj.get("command") or "terminal"),
            auto_run=False,
            auto_feed=False,
            is_agent=True,
            cwd=str(msg_obj.get("cwd") or self._agent_cwd),
            replay_output=str(msg_obj.get("content") or ""),
            replay_exit_code=int(msg_obj.get("exit_code", 0)),
            parent=self.messages_widget
        )
        h = QHBoxLayout()
        h.addWidget(card, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)

    def _rebuild_all_message_widgets(self):
        self._clear_chat_widgets()
        for m in self._messages:
            if not m.get("id"):
                m["id"] = self._new_msg_id()
            r = m.get("role")
            if r == "user":
                self._add_user_widget(m)
            elif r == "tool":
                self._add_replay_tool_widget(m)
            else:
                turn = self._add_assistant_widget(m, render_rich=True)
                if not m.get("content") and m.get("tool_calls"):
                    cmd = self._extract_cmd_from_tool_call(m["tool_calls"][0])
                    if cmd:
                        turn.mark_tool_invoked(cmd)

    def _scroll_to_bottom(self):
        sb = self.scroll_area.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ---- Sohbet Geçmişi Kayıt, Arama, Silme, Yeniden Adlandırma ----
    def _load_sessions(self) -> dict:
        if CHATS_DB_PATH.is_file():
            try:
                data = json.loads(CHATS_DB_PATH.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                pass
        return {}

    def _write_sessions_disk(self):
        try:
            CHATS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = CHATS_DB_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._sessions, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, CHATS_DB_PATH)
        except Exception:
            pass

    def _save_current_session(self, preserve_title: bool = False):
        if not self._current_session_id:
            return
        if not self._messages:
            if self._current_session_id in self._sessions:
                del self._sessions[self._current_session_id]
                self._write_sessions_disk()
                self._populate_history_list()
            return

        existing_title = self._sessions.get(self._current_session_id, {}).get("title", "")
        if preserve_title and existing_title:
            title = existing_title
        elif existing_title and existing_title.startswith("⑂ "):
            title = existing_title
        else:
            first_c = self._messages[0].get("display") or self._messages[0].get("content", "")
            if isinstance(first_c, list):
                first_c = " ".join(p.get("text", "") for p in first_c if isinstance(p, dict) and p.get("type") == "text")
            title = str(first_c)[:36].replace("\n", " ").strip() or "Sohbet"

        compact_msgs = []
        for m in self._messages:
            c = m.get("content", "")
            if isinstance(c, list):
                c = "[Görsel] " + " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            rec = {
                "id": m.get("id") or self._new_msg_id(),
                "role": m.get("role", "user"),
                "content": c,
                "display": m.get("display", ""),
                "img_path": m.get("img_path", ""),
                "attachments": m.get("attachments", []),
                "ts": m.get("ts", ""),
                "thinking": m.get("thinking", ""),
                "stats": m.get("stats", {})
            }
            for extra_k in ("tool_calls", "tool_call_id", "name", "native_tool", "command", "exit_code", "cwd"):
                if extra_k in m:
                    rec[extra_k] = m[extra_k]
            compact_msgs.append(rec)

        self._sessions[self._current_session_id] = {
            "title": title,
            "updated": int(time.time()),
            "messages": compact_msgs
        }
        self._write_sessions_disk()
        self._populate_history_list()

    def _populate_history_list(self):
        self.history_list.clear()
        q = self.history_search.text().strip().lower() if hasattr(self, "history_search") else ""
        ordered = sorted(self._sessions.items(), key=lambda kv: kv[1].get("updated", 0), reverse=True)
        for sid, sdata in ordered:
            title = sdata.get("title", sid)
            if q and q not in title.lower():
                continue
            item = QListWidgetItem(self.history_list)
            row_w = _HistoryRowWidget(sid, title, is_current=(sid == self._current_session_id), parent=self.history_list)
            row_w.select_clicked.connect(self._open_session_by_id)
            row_w.rename_clicked.connect(self._rename_session_by_id)
            row_w.delete_clicked.connect(self._delete_session_by_id)
            item.setSizeHint(row_w.sizeHint())
            self.history_list.addItem(item)
            self.history_list.setItemWidget(item, row_w)

    @pyqtSlot(str)
    def _open_session_by_id(self, sid: str):
        if self._is_generating:
            return
        sdata = self._sessions.get(sid)
        if not sdata:
            return
        self._current_session_id = sid
        self._messages = [dict(m, id=m.get("id") or self._new_msg_id()) for m in sdata.get("messages", [])]
        self._rebuild_all_message_widgets()
        self._populate_history_list()
        self._update_context_bar()

    @pyqtSlot(str)
    def _rename_session_by_id(self, sid: str):
        sdata = self._sessions.get(sid)
        if not sdata:
            return
        new_t, ok = QInputDialog.getText(self, "Sohbeti Yeniden Adlandır", "Yeni başlık:", text=sdata.get("title", ""))
        if ok and new_t.strip():
            sdata["title"] = new_t.strip()
            self._write_sessions_disk()
            self._populate_history_list()

    @pyqtSlot(str)
    def _delete_session_by_id(self, sid: str):
        if sid not in self._sessions:
            return
        title = self._sessions[sid].get("title", sid)
        ans = QMessageBox.question(
            self, "Sohbeti Sil",
            f"'{title}' sohbetini kalıcı olarak silmek istiyor musunuz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        del self._sessions[sid]
        self._write_sessions_disk()
        if sid == self._current_session_id:
            self._new_chat()
        else:
            self._populate_history_list()

    def _clear_all_history(self):
        if not self._sessions:
            return
        ans = QMessageBox.question(
            self, "Tüm Sohbet Geçmişini Temizle",
            f"Kayıtlı tüm ({len(self._sessions)} adet) sohbet geçmişi kalıcı olarak silinecek. Onaylıyor musunuz?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._sessions.clear()
        self._write_sessions_disk()
        self._new_chat()

    def _clear_chat_widgets(self):
        while self.messages_layout.count():
            item = self.messages_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()

    def _new_chat(self):
        self._clear_chat_widgets()
        self._clear_all_attachments()
        self._messages = []
        self._loop_turn = 0
        self._pending_tool_batch = []
        self._current_tool_item = None
        self._agent_cwd = os.path.expanduser("~")
        self.loop_badge.setVisible(False)
        self._current_session_id = f"chat_{int(time.time() * 1000)}"
        self._populate_history_list()
        self._update_context_bar()
