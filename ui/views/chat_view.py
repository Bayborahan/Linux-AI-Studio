import os
import re
import json
import time
import base64
import shutil
import tempfile
import threading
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
from PyQt6.QtCore import Qt, QSize, QTimer, QEvent, pyqtSlot, pyqtSignal, QThread
from core.llama_engine import LlamaEngineManager
from core.config_manager import ConfigManager, DEFAULT_FONT_SIZES
from core.model_config_store import ModelConfigStore
from core.rag_manager import RAGManager
from core.i18n import i18n
from core.studio_orchestrator import (
    StudioOrchestrator,
    STUDIO_AGENT_TOOLS,
    STUDIO_TOOL_NAMES,
    parse_fallback_studio_requests,
)
from core.photo.engine import PhotoEngineManager
from core.music.engine import MusicEngineManager
from core.video.engine import VideoEngineManager
from core.library.indexer import LibraryManager
from core.library.subtitles import prepare_subtitle_for_video
from core.chat_memory import UserMemoryStore
from core.chat_macros import ChatMacroManager
from core.mcp_client import MCPClientManager
from core.data_lab import run_python_data_lab
from core.system_doctor import run_system_doctor
from core.voice_transcriber import (
    LinuxMicRecorder,
    extract_clickable_timestamps,
    transcribe_audio_wav,
    transcribe_media,
)
from core.web_tools import (
    LIBRARY_AND_WEB_AGENT_TOOLS,
    LIBRARY_WEB_TOOL_NAMES,
    fetch_rss_news,
    fetch_webpage,
    fetch_youtube_transcript,
    get_weather_and_rates,
    parse_fallback_lib_web_requests,
    web_deep_research,
    web_download_file,
    web_search,
)
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.chat_media_cards import InlineStudioTaskCard, _InlineImagePreview
from ui.widgets.chat_library_cards import (
    InlineLibraryFontCard,
    InlineLibraryMusicCard,
    InlineLibraryVideoCard,
)
from ui.widgets.chat_superpowers_ui import (
    InlineCouncilCard,
    InlineDataLabCard,
    InlineTimestampJumpBar,
    MacroManagerDialog,
    MemoryManagerDialog,
)
from ui.widgets.artifact_drawer import LiveArtifactDrawer
from ui.widgets.chat_artifacts import (
    InlineTerminalCard,
    InlinePaintCanvas,
    UserTurnWidget,
    AssistantTurnWidget
)
from ui.widgets.web_result_cards import InlineWebGalleryCard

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
    "(4) Görsel, Müzik veya Video üretimi istendiğinde ÖNCE `list_studio_models` ile kurulu yerel modelleri gör, ardından "
    "`generate_image`, `generate_music` veya `generate_video` aracını zengin İngilizce prompt, uygun boyut/süre/stil ve en iyi model seçimiyle çağır "
    "(araç çağrısı yoksa [GEN_PHOTO]{\"prompt\":\"...\"}[/GEN_PHOTO], [GEN_MUSIC]{\"prompt\":\"...\"}[/GEN_MUSIC] veya [GEN_VIDEO]{\"prompt\":\"...\"}[/GEN_VIDEO] yaz). "
    "Üretilen medya hem ilgili Studio'ya hem sohbet içine önizleme kartı olarak düşer ve çok adımlı zincirleyebilirsin (ör. görsel üret → init_image ile videoya çevir). "
    "(5) Kullanıcının indekslenmiş yerel Kütüphanesi (E-Kitap, Müzik, Film, Dizi, Ofis, Resim, Font, Proje, Torrent) için `search_library`, `read_library_item`, `play_library_media`, `prepare_subtitle` ve `library_insights` araçlarına sahipsin: "
    "şarkı çalma / AI DJ listesi, altyazılı film/dizi açma, altyazı çevirme, e-kitap/ofis belgesi özetleme, font önizleme ve çift dosya raporlamasını doğrudan yapabilirsin. "
    "(6) Gelişmiş Çok-Motorlu Canlı İnternet hakimiyetin var: `web_search` (SearXNG + DuckDuckGo + Bing + Wikipedia genel araması VE `category` ile 'forums' [Reddit/HN/StackOverflow/Linux/TR forum], 'images' [Openverse/Wikimedia], 'videos' [YouTube/SearXNG], 'books' [Open Library/Gutenberg/Archive.org/arXiv] ve 'torrents' [Archive.org/AcademicTorrents/FOSS/SearXNG files] aramaları), "
    "`fetch_webpage` (temiz makale okuma — Google News linklerini okurken `title_hint` ve varsa `source_domain` vererek gerçek yayıncı içeriğini otomatik çözebilirsin), `web_deep_research` (çoklu kaynak paralel derin araştırma), "
    "`fetch_rss_news` (Webtekno/Technopat/ShiftDelete/BBC/Phoronix/ArsTechnica/HackerNews/arXiv/Google News/RSS), `fetch_youtube_transcript` (YouTube zaman damgalı döküm), `get_weather_and_rates` (hava, döviz, kripto, GitHub) ve `web_download_file` (güvenli dosya indirme). "
    "(7) Süper güç araçların: `save_user_memory` / `recall_user_memory` (sohbetler arası kalıcı yerel kullanıcı hafızası), "
    "`run_python_data_lab` (izole Python/matplotlib ile gerçek hesaplama + sohbet içi grafik çizimi), "
    "`run_system_doctor` (sıcaklık, RAM, disk, süreç, journalctl tek tıkla Linux sistem teşhisi), "
    "`transcribe_media` (video/podcast/YouTube [MM:SS] zaman damgalı döküm) ve "
    "`open_live_artifact` (yan panelde canlı HTML/JS/SVG mini uygulama / hesaplayıcı / oyun açma)."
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
    ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".toml", ".xml", ".sql",
    ".sh", ".bash", ".zsh", ".ini", ".cfg", ".conf", ".csv", ".tsv", ".log", ".svg",
    ".html", ".css", ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
    ".epub", ".fb2", ".rtf", ".torrent",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class ChatInputEdit(QTextEdit):
    send_requested = pyqtSignal()
    files_pasted = pyqtSignal(list)
    image_pasted = pyqtSignal(object)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source):
        if source is not None:
            if source.hasUrls():
                local_files = [u.toLocalFile() for u in source.urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
                if local_files:
                    self.files_pasted.emit(local_files)
                    return
            if source.hasImage():
                img = source.imageData()
                if img is not None:
                    self.image_pasted.emit(img)
                    return
        super().insertFromMimeData(source)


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
    studio_media_generated = pyqtSignal(str, dict)
    studio_open_result_requested = pyqtSignal(str, dict)
    studio_send_to_video_i2v = pyqtSignal(str)
    studio_job_started = pyqtSignal(str, dict)                  # (category, plan)
    studio_progress_updated = pyqtSignal(str, int, str, str)    # (category, pct, msg, live_preview_path)
    studio_log_received = pyqtSignal(str, str)                  # (category, log_line)
    play_library_music_requested = pyqtSignal(list, int)        # (tracks_list, start_idx)
    seek_library_music_requested = pyqtSignal(int)              # (seconds,)
    chat_font_changed = pyqtSignal(dict)                        # font_sizes dict (Ctrl+/Ctrl-/Ctrl+0)
    _lib_web_tools_done = pyqtSignal(list, list)                # (tool_msgs, media_cards_to_open)
    _voice_done = pyqtSignal(dict)                              # (transcribe_result,)
    _council_step_done = pyqtSignal(object, str, str, bool)     # (card, role_key, text, finished_all)

    def __init__(self, llm_engine: LlamaEngineManager, gateway=None, library_manager=None, memory_store=None, macro_manager=None, mcp_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ChatView")
        self.setAcceptDrops(True)
        self.config = ConfigManager()
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.model_store = ModelConfigStore()
        self.rag_mgr = RAGManager()
        self.library_mgr = library_manager if library_manager is not None else LibraryManager(config=self.config)
        self.memory_store = memory_store if memory_store is not None else UserMemoryStore()
        self.macro_mgr = macro_manager if macro_manager is not None else ChatMacroManager()
        self.mcp_mgr = mcp_manager if mcp_manager is not None else MCPClientManager()
        self._memory_auto_inject = True
        self._mic_recorder = LinuxMicRecorder()
        self._jarvis_reply_speak = False
        self._last_video_card = None
        self.studio_orchestrator = StudioOrchestrator(self.config)
        self._active_studio_jobs = {}   # id(card) -> {"engine": ..., "card": ..., ...}
        self._last_user_img_path = ""
        self._lib_web_tools_done.connect(self._on_lib_web_tools_done, Qt.ConnectionType.QueuedConnection)
        self._voice_done.connect(self._on_voice_transcribed, Qt.ConnectionType.QueuedConnection)
        self._council_step_done.connect(self._on_council_step_done, Qt.ConnectionType.QueuedConnection)

        self.llm_engine.state_changed.connect(self._on_engine_state, Qt.ConnectionType.QueuedConnection)

        self._stream_worker_obj = None
        self._old_workers = []
        self._stop_stream = False
        self._is_generating = False
        self._active_turn = None
        self._active_turn_id = ""
        self._attached_images = []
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

        # Süper Güç Kısa Yolları (Hafıza, /Makrolar, Sistem Doktoru, AI Konsey, Canlı Uygulama Stüdyosu)
        self.memory_btn = QPushButton(f"🧠 {self.memory_store.count()}")
        self.memory_btn.setProperty("class", "mini-btn")
        self.memory_btn.setToolTip(i18n.tr("chat.memory_tip", "Kalıcı Uzun Süreli Hafıza (Modelin senin hakkında bildikleri)"))
        self.memory_btn.clicked.connect(self._open_memory_dialog)

        self.macros_btn = QPushButton("⚡")
        self.macros_btn.setProperty("class", "mini-btn")
        self.macros_btn.setFixedWidth(30)
        self.macros_btn.setToolTip(i18n.tr("chat.macros_tip", "/komut Makro Zincirleri (/film-gecesi, /sabah-brifing, /derin-arastir...)"))
        self.macros_btn.clicked.connect(self._open_macros_dialog)

        self.doctor_btn = QPushButton("🩺")
        self.doctor_btn.setProperty("class", "mini-btn")
        self.doctor_btn.setFixedWidth(30)
        self.doctor_btn.setToolTip(i18n.tr("chat.doctor_tip", "Tek Tıkla Linux Sistem Doktoru (Sıcaklık, RAM, Disk, Hatalar)"))
        self.doctor_btn.clicked.connect(self._run_quick_system_doctor)

        self.council_btn = QPushButton(i18n.tr("chat.council_btn", "⚔️ Konsey"))
        self.council_btn.setProperty("class", "mini-btn")
        self.council_btn.setCheckable(True)
        self.council_btn.setToolTip(i18n.tr("chat.council_tip", "AI Konsey Modu: Aynı soruyu Mimar + Güvenlik Denetçisi + Hakem Sentezi ile çözer"))

        self.artifact_btn = QPushButton("🧩")
        self.artifact_btn.setProperty("class", "mini-btn")
        self.artifact_btn.setFixedWidth(30)
        self.artifact_btn.setToolTip(i18n.tr("chat.artifact_tip", "Yan Panel Canlı Mini-Uygulama / Artifact Stüdyosu"))
        self.artifact_btn.clicked.connect(lambda: self.artifact_drawer.setVisible(not self.artifact_drawer.isVisible()))

        self.mcp_btn = QPushButton("🔌")
        self.mcp_btn.setProperty("class", "mini-btn")
        self.mcp_btn.setFixedWidth(30)
        self.mcp_btn.setToolTip(i18n.pick(
            "Evrensel MCP Sunucuları (Obsidian, GitHub, Home Assistant, Blender, SQLite...)",
            "Universal MCP Servers (Obsidian, GitHub, Home Assistant, Blender, SQLite...)",
        ))
        self.mcp_btn.clicked.connect(self._open_mcp_dialog)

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

        for w in (
            self.history_btn, self.new_chat_btn, self.tpl_label, self.template_combo,
            self.agent_term_btn, self.memory_btn, self.macros_btn, self.doctor_btn,
            self.council_btn, self.artifact_btn, self.mcp_btn, self.loop_badge,
        ):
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
        QShortcut(QKeySequence("Ctrl++"), self).activated.connect(lambda: self._adjust_chat_font(1))
        QShortcut(QKeySequence("Ctrl+="), self).activated.connect(lambda: self._adjust_chat_font(1))
        QShortcut(QKeySequence("Ctrl+-"), self).activated.connect(lambda: self._adjust_chat_font(-1))
        QShortcut(QKeySequence("Ctrl+0"), self).activated.connect(lambda: self._adjust_chat_font(0))

        # Mesaj ve Etkileşimli Kart Akış Alanı
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages_widget = QWidget()
        self.messages_widget.setObjectName("ChatContainer")
        self.messages_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.messages_widget.setMinimumWidth(0)
        self.messages_layout = QVBoxLayout(self.messages_widget)
        self.messages_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.messages_layout.setSpacing(12)
        self.messages_layout.setContentsMargins(8, 8, 8, 8)
        self.scroll_area.setWidget(self.messages_widget)
        self.scroll_area.viewport().installEventFilter(self)
        chat_col.addWidget(self.scroll_area, 1)

        # Ekli Dosya & Görsel Şeridi (yatay kaydırılabilir — dikey kırpılma olmadan net önizleme)
        self.attach_bar = QFrame()
        self.attach_bar.setProperty("class", "settings-group")
        self.attach_bar.setVisible(False)
        self.attach_bar.setFixedHeight(64)
        ab_outer = QHBoxLayout(self.attach_bar)
        ab_outer.setContentsMargins(6, 4, 6, 4)
        ab_outer.setSpacing(6)
        self.attach_scroll = QScrollArea()
        self.attach_scroll.setWidgetResizable(True)
        self.attach_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.attach_scroll.setFixedHeight(52)
        self.attach_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.attach_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.attach_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.attach_inner = QWidget()
        self.attach_inner.setMinimumHeight(42)
        self.attach_inner.setStyleSheet("background: transparent;")
        self.attach_bar_layout = QHBoxLayout(self.attach_inner)
        self.attach_bar_layout.setContentsMargins(2, 2, 2, 2)
        self.attach_bar_layout.setSpacing(6)
        self.attach_bar_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.attach_scroll.setWidget(self.attach_inner)
        ab_outer.addWidget(self.attach_scroll, 1)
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
        self.attach_btn.setToolTip(i18n.pick(
            "Birden fazla görsel, kod veya belge ekle (Ctrl/Shift ile çoklu seçim, sürükle-bırak ve Ctrl+V destekli)",
            "Attach multiple images, code, or documents (multi-select, drag & drop, and Ctrl+V supported)",
        ))
        self.attach_btn.clicked.connect(self._pick_any_file)

        self.screen_btn = QPushButton()
        self.screen_btn.setIcon(load_svg_icon("photo.svg", "#38bdf8", 18))
        self.screen_btn.setIconSize(QSize(18, 18))
        self.screen_btn.setFixedSize(40, 68)
        self.screen_btn.setToolTip(i18n.tr("chat.screen_capture_tip", "Masaüstü Ekran Görüntüsü Yakala → Vision LLM'e Ekle"))
        self.screen_btn.clicked.connect(self._capture_screen_to_chat)

        self.voice_btn = QPushButton("🎙️")
        self.voice_btn.setCheckable(True)
        self.voice_btn.setFixedSize(40, 68)
        self.voice_btn.setToolTip(i18n.tr("chat.voice_jarvis_tip", "Jarvis Sesli Sohbet (Tıkla konuş → Tekrar tıkla yerel Whisper ile gönder + sesli yanıtla)"))
        self.voice_btn.toggled.connect(self._on_voice_btn_toggled)

        self.input_field = ChatInputEdit()
        self.input_field.setObjectName("ChatInput")
        self.input_field.setFixedHeight(68)
        self.input_field.send_requested.connect(self._handle_send)
        self.input_field.files_pasted.connect(self._attach_multiple_paths)
        self.input_field.image_pasted.connect(self._attach_pasted_qimage)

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

        for w in (self.quick_term_btn, self.paint_btn, self.attach_btn, self.screen_btn, self.voice_btn):
            input_row.addWidget(w)
        input_row.addWidget(self.input_field, 1)
        input_row.addWidget(self.send_btn)
        input_row.addWidget(self.stop_btn)
        chat_col.addLayout(input_row)

        outer.addLayout(chat_col, 1)
        self.artifact_drawer = LiveArtifactDrawer(self)
        outer.addWidget(self.artifact_drawer)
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

    # ---- Çoklu Dosya Sürükle-Bırak & Çoklu Seçim ----
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                fp = url.toLocalFile()
                if fp and os.path.isfile(fp):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile() and os.path.isfile(url.toLocalFile())]
            if paths:
                self._attach_multiple_paths(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _pick_any_file(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            i18n.pick("Görsel, Kod veya Belge Seç (Çoklu Seçim)", "Select Images, Code or Documents (Multi-Select)"),
            os.path.expanduser("~"),
            "Desteklenenler (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.py *.c *.cpp *.h *.rs *.go *.js *.ts *.sh *.md *.txt *.json *.yaml *.yml *.csv *.tsv *.log *.svg *.html *.css *.pdf *.docx *.xlsx *.pptx *.odt *.ods *.epub *.torrent);;Görseller (*.png *.jpg *.jpeg *.webp *.bmp *.gif);;Belgeler & Kod (*.pdf *.docx *.xlsx *.pptx *.epub *.txt *.md *.py *.json *.csv);;Tümü (*)",
        )
        if files:
            self._attach_multiple_paths(files)

    def _attach_multiple_paths(self, paths: list):
        for fp in (paths or []):
            if not fp or not os.path.isfile(fp):
                continue
            ext = Path(fp).suffix.lower()
            if ext in IMAGE_EXTS:
                self._attach_image(fp)
            else:
                self._attach_text_file(fp)

    def _attach_pasted_qimage(self, qimg):
        try:
            cap_dir = Path(os.path.expanduser("~/.config/linux_ai_studio/tmp_captures"))
            cap_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            cap_dir = Path(tempfile.gettempdir())
        dst = cap_dir / f"paste_{int(time.time() * 1000)}.png"
        try:
            if hasattr(qimg, "save") and qimg.save(str(dst), "PNG") and dst.is_file():
                self._attach_image(str(dst))
        except Exception:
            pass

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

    @property
    def _attached_image(self):
        return self._attached_images[0] if self._attached_images else None

    @_attached_image.setter
    def _attached_image(self, val):
        if val is None:
            self._attached_images = []
        else:
            self._attached_images = [val]

    def _attach_image(self, fp: str):
        if not os.path.isfile(fp):
            return
        ext = Path(fp).suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext == "jpg" else f"image/{ext or 'png'}"
        norm_p = os.path.abspath(fp)
        try:
            b64 = base64.b64encode(Path(fp).read_bytes()).decode("utf-8")
            self._attached_images = [im for im in self._attached_images if os.path.abspath(im["path"]) != norm_p]
            self._attached_images.append({"path": norm_p, "mime": mime, "b64": b64, "name": Path(fp).name})
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Görsel Hatası", str(e))

    def _remove_attached_image(self, path_str: str):
        norm_p = os.path.abspath(path_str)
        self._attached_images = [im for im in self._attached_images if os.path.abspath(im["path"]) != norm_p]
        self._rebuild_attach_bar()

    def _attach_text_file(self, fp: str):
        if not os.path.isfile(fp):
            return
        p = Path(fp)
        ext = p.suffix.lower()
        norm_p = os.path.abspath(fp)
        try:
            if ext in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"):
                from core.library.parsers import extract_office_text
                info = extract_office_text(fp, max_chars=36000)
                content = str(info.get("text") or "")
            elif ext in (".epub", ".fb2", ".rtf", ".pdf"):
                from core.library.parsers import extract_ebook_text
                info = extract_ebook_text(fp, max_chars=36000)
                content = str(info.get("text") or "")
                if not content and ext == ".pdf":
                    content = subprocess.check_output(["pdftotext", fp, "-"], stderr=subprocess.DEVNULL, text=True, timeout=15)
            elif ext == ".torrent":
                from core.library.parsers import parse_torrent_file
                info = parse_torrent_file(fp)
                content = json.dumps(info, ensure_ascii=False, indent=2)
            else:
                content = p.read_text(encoding="utf-8", errors="ignore")
            content = content[:36000]
            self._attached_files = [f for f in self._attached_files if f.get("path", f["name"]) != norm_p]
            self._attached_files.append({"name": p.name, "path": norm_p, "content": content})
            self._rebuild_attach_bar()
        except Exception as e:
            QMessageBox.warning(self, "Dosya Okuma Hatası", str(e))

    def _clear_all_attachments(self):
        self._attached_images = []
        self._attached_files = []
        self._rebuild_attach_bar()

    def _remove_attached_file(self, key: str):
        self._attached_files = [f for f in self._attached_files if f.get("path", f["name"]) != key and f["name"] != key]
        self._rebuild_attach_bar()

    def _rebuild_attach_bar(self):
        while self.attach_bar_layout.count():
            it = self.attach_bar_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        total_cnt = len(self._attached_images) + len(self._attached_files)
        self.attach_bar.setVisible(total_cnt > 0)
        if total_cnt == 0:
            return
        if total_cnt >= 2:
            clr_all = QPushButton(i18n.pick(f"✖ Tümü ({total_cnt})", f"✖ All ({total_cnt})"))
            clr_all.setProperty("class", "mini-btn")
            clr_all.setToolTip(i18n.pick("Tüm ekli görsel ve dosyaları kaldır", "Clear all attached images and files"))
            clr_all.clicked.connect(self._clear_all_attachments)
            self.attach_bar_layout.addWidget(clr_all)
        for im in self._attached_images:
            im_path = im["path"]
            thumb = QLabel()
            thumb.setFixedSize(36, 36)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setStyleSheet("border: 1px solid #334155; border-radius: 4px; background: #0f172a;")
            pix = QPixmap(im_path)
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.attach_bar_layout.addWidget(thumb)
            chip = QPushButton(f"🖼 {im['name'][:26]} ✖")
            chip.setProperty("class", "mini-btn")
            chip.setFixedHeight(32)
            chip.setToolTip(im_path)
            chip.clicked.connect(lambda _c=False, p=im_path: self._remove_attached_image(p))
            self.attach_bar_layout.addWidget(chip)
        for af in self._attached_files:
            fn = af["name"]
            fk = af.get("path", fn)
            chip = QPushButton(f"📎 {fn[:26]} ({len(af['content']) // 1024 or 1} KB) ✖")
            chip.setProperty("class", "mini-btn")
            chip.setFixedHeight(32)
            chip.setToolTip(fk)
            chip.clicked.connect(lambda _c=False, key=fk: self._remove_attached_file(key))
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
        if hasattr(self, "mcp_btn"):
            self.mcp_btn.setToolTip(i18n.pick(
                "Evrensel MCP Sunucuları — harici JSON-RPC araçlarını (SQLite, Git, Obsidian, GitHub vb.) yerel sohbete bağla",
                "Universal MCP Servers — connect external JSON-RPC tools (SQLite, Git, Obsidian, GitHub, etc.) to local chat",
            ))
        if hasattr(self, "attach_btn"):
            self.attach_btn.setToolTip(i18n.pick(
                "Görsel, Belge, Kod, Video veya Ses/Podcast Ekle (Sürükle-bırak destekli)",
                "Attach Image, Document, Code, Video, or Audio/Podcast (Drag & Drop supported)",
            ))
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
        has_img = bool(self._attached_images)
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

        # Özel /komut makro zinciri kontrolü (/film-gecesi, /sabah-brifing, /sistem-doktoru, /derin-arastir, /youtube, /konsey...)
        macro_hit = self.macro_mgr.expand_input(raw_text) if raw_text.startswith("/") else None
        if macro_hit:
            if macro_hit.get("mode") == "council":
                q_c = macro_hit.get("arg") or macro_hit.get("prompt") or raw_text
                self._run_ai_council(q_c)
                return
            raw_text = macro_hit["prompt"]
        elif self.council_btn.isChecked() and raw_text and not has_img and not has_files:
            self._run_ai_council(raw_text)
            return

        text = raw_text or (
            ("Bu görselleri detaylı analiz edip karşılaştır / açıkla." if len(self._attached_images) > 1 else "Bu görseli detaylı analiz edip açıkla.")
            if has_img else "Ekli dosyaları inceleyip özetle."
        )
        img_paths = [im["path"] for im in self._attached_images]
        img_path = img_paths[0] if img_paths else None
        attached_names = [f["name"] for f in self._attached_files]

        file_prefix = ""
        if self._attached_files:
            blocks = [f"--- [Ek Dosya: {f['name']}] ---\n{f['content']}" for f in self._attached_files]
            file_prefix = "\n\n".join(blocks) + "\n\n"

        if has_img:
            self._last_user_img_path = img_paths[-1]
            full_text = file_prefix + text
            api_content = [{"type": "text", "text": full_text}]
            for im in self._attached_images:
                api_content.append(
                    {"type": "image_url", "image_url": {"url": f"data:{im['mime']};base64,{im['b64']}"}}
                )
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
        self._dispatch_user_message(
            display_text=display_text,
            api_content=api_content,
            img_path=img_path,
            img_paths=img_paths,
            attachments=attached_names,
        )

    def _dispatch_user_message(self, display_text: str, api_content, img_path: str = None, attachments: list = None, img_paths: list = None):
        uid = self._new_msg_id()
        ts = time.strftime("%H:%M")
        resolved_imgs = list(img_paths or ([img_path] if img_path else []))
        msg_obj = {
            "id": uid, "role": "user", "content": api_content,
            "display": display_text,
            "img_path": resolved_imgs[0] if resolved_imgs else "",
            "img_paths": resolved_imgs,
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
        if self._memory_auto_inject:
            mem_blk = self.memory_store.build_system_prompt_block()
            if mem_blk:
                sys_prompt = sys_prompt + mem_blk
        if agent_on and AGENT_SHELL_RULE not in sys_prompt:
            sys_prompt = sys_prompt + "\n\n" + AGENT_SHELL_RULE
        if agent_on:
            sys_prompt += f"\n(Mevcut çalışma dizinin: {self._agent_cwd})"

        # Cortiq dışındaki llama-server modellerinde Stüdyo araçları her zaman açık; Terminal aracı Ajan Terminali açıksa eklenir
        use_native_tools = allow_tools and (not self.llm_engine.current_backend.startswith("cortiq"))
        payload_msgs = self._build_api_messages(sys_prompt, use_native_tools=use_native_tools)
        self._start_llm_request(payload_msgs, placeholder_text="...", allow_tools=use_native_tools, include_terminal=agent_on)

    def _start_llm_request(self, payload_msgs: list, placeholder_text: str = "...", allow_tools: bool = False, include_terminal: bool = False):
        self._stop_stream = False
        self._is_generating = True
        self.send_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.llm_engine.state_changed.emit("active")
        self.llm_engine.update_metrics(client_status=i18n.pick("Sohbet Yanıtı Üretiliyor...", "Generating Chat Response..."), prompt_pct=10, tokens=0)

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

        payload = self._build_chat_payload(payload_msgs, allow_tools=allow_tools, include_terminal=include_terminal)
        w = ChatStreamWorker(url, headers, payload, self.llm_engine, est_ptok, parent=self)
        w.chunk.connect(self._on_stream_chunk, Qt.ConnectionType.QueuedConnection)
        w.finished_stream.connect(self._on_stream_finished, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(lambda ref=w: self._old_workers.remove(ref) if ref in self._old_workers else None)
        self._old_workers.append(w)
        self._stream_worker_obj = w
        w.start()

    @staticmethod
    def _select_relevant_tools(messages: list, include_terminal: bool = False, mcp_tools: list = None) -> list:
        """
        Her basit 'merhaba' mesajında 5.000+ tokenlık 25 JSON araç şeması göndermemek için
        kullanıcı mesajına ve aktif araç döngüsüne göre yalnızca ilgili araç gruplarını seçer.
        """
        selected = []
        if include_terminal:
            selected.extend(AGENT_TERMINAL_TOOLS)
        if mcp_tools:
            selected.extend(mcp_tools)

        # Son mesajlarda aktif bir araç döngüsü (tool/tool_calls) varsa tüm araçları koru
        recent = messages[-6:] if messages else []
        in_tool_loop = any(m.get("role") == "tool" or m.get("tool_calls") for m in recent)
        if in_tool_loop:
            selected.extend(STUDIO_AGENT_TOOLS)
            selected.extend(LIBRARY_AND_WEB_AGENT_TOOLS)
            return selected

        # Son kullanıcı metnini ve görsel varlığını çıkar
        last_user_txt = ""
        has_user_img = False
        for m in reversed(messages or []):
            if m.get("role") == "user":
                c = m.get("content", "")
                if isinstance(c, list):
                    parts = []
                    for blk in c:
                        if isinstance(blk, dict):
                            if blk.get("type") == "text":
                                parts.append(str(blk.get("text") or ""))
                            elif blk.get("type") == "image_url":
                                has_user_img = True
                    last_user_txt = " ".join(parts)
                else:
                    last_user_txt = str(c or "")
                break

        low = last_user_txt.strip().lower()
        if not low and not has_user_img:
            return selected

        studio_kw = (
            "görsel", "resim", "fotoğraf", "çiz", "tasarla", "oluştur", "üret", "stüdyo", "studio",
            "müzik", "şarkı", "bestele", "video", "klip", "animasyon", "model", "flux", "sdxl",
            "image", "photo", "draw", "generate", "create", "music", "song", "edit", "düzenle", "yüklü",
        )
        lib_kw = (
            "kütüphane", "katalog", "kitap", "epub", "pdf", "film", "dizi", "bölüm", "altyazı",
            "çal", "oynat", "dinle", "ofis", "word", "excel", "docx", "xlsx", "torrent", "font",
            "çift dosya", "arşiv", "library", "play", "subtitle", "book", "movie", "series", "müzik", "şarkı",
        )
        web_kw = (
            "internet", "web", "ara", "araştır", "haber", "gündem", "youtube", "youtu.be",
            "http://", "https://", "www.", "hava durumu", "hava", "dolar", "euro", "altın", "bitcoin",
            "kripto", "kur", "fiyat", "borsa", "github", "indir", "güncel", "bugün", "son dakika",
            "weather", "news", "search", "price", "download", "url", "link", "rss",
            "forum", "reddit", "stackoverflow", "searx", "duckduckgo", "bing", "magnet", "torrent",
            "kitap", "book", "makale", "arxiv", "gutenberg", "archive", "kaynak", "detay", "içerik",
            "teknoloji", "webtekno", "technopat", "bbc", "phoronix",
        )
        super_kw = (
            "hatırla", "hafıza", "unutma", "benim hakkımda", "python", "grafik", "hesapla", "analiz",
            "tablo", "csv", "sistem", "sıcaklık", "ram", "vram", "gpu", "cpu", "disk", "doktor",
            "ses", "transkript", "döküm", "uygulama", "oyun", "hesap makinesi", "html", "artifact",
            "memory", "chart", "plot", "doctor", "transcribe", "app", "widget", "hesap", "istatistik",
        )

        lib_names = {"search_library", "read_library_item", "play_library_media", "prepare_subtitle", "library_insights"}
        web_names = {"web_search", "fetch_webpage", "web_deep_research", "fetch_rss_news", "fetch_youtube_transcript", "web_download_file", "get_weather_and_rates"}
        super_names = {"save_user_memory", "recall_user_memory", "run_python_data_lab", "run_system_doctor", "transcribe_media", "open_live_artifact"}

        want_studio = has_user_img or any(k in low for k in studio_kw)
        want_lib = any(k in low for k in lib_kw)
        want_web = any(k in low for k in web_kw)
        want_super = any(k in low for k in super_kw)

        if want_studio:
            selected.extend(STUDIO_AGENT_TOOLS)
        if want_lib or want_web or want_super:
            for t in LIBRARY_AND_WEB_AGENT_TOOLS:
                tn = (t.get("function") or {}).get("name", "")
                if (want_lib and tn in lib_names) or (want_web and tn in web_names) or (want_super and tn in super_names):
                    selected.append(t)
        elif len(low) > 64:
            # Uzun ama belirgin anahtar kelimesiz sorgularda yalnızca hafif çekirdek araçları ekle
            core_names = {"web_search", "search_library", "run_python_data_lab", "save_user_memory"}
            for t in LIBRARY_AND_WEB_AGENT_TOOLS:
                if (t.get("function") or {}).get("name", "") in core_names:
                    selected.append(t)

        return selected

    def _build_chat_payload(self, messages: list, allow_tools: bool = False, include_terminal: bool = False) -> dict:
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
            mcp_tools = self.mcp_mgr.get_openai_tools() if self.mcp_mgr else []
            tools_list = self._select_relevant_tools(messages, include_terminal=include_terminal, mcp_tools=mcp_tools)
            if tools_list:
                payload["tools"] = tools_list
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
    def _parse_tool_args(tc: dict) -> dict:
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or ""
        if isinstance(raw_args, dict):
            return dict(raw_args)
        try:
            parsed = json.loads(str(raw_args).strip())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        return {}

    @staticmethod
    def _extract_cmd_from_tool_call(tc: dict) -> str:
        fn = tc.get("function") or {}
        if (fn.get("name") or "").strip() in STUDIO_TOOL_NAMES:
            return ""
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
        self.llm_engine.set_tool_active(False, "")
        self.llm_engine.state_changed.emit("loaded" if self.llm_engine.is_running() else "idle")
        self.llm_engine.update_metrics(client_status=i18n.tr("logs.llama.client_waiting"))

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

        # 1) Native tool_calls içindeki Terminal, Kütüphane/Web ve Stüdyo araç çağrılarını ayıkla
        native_batch = []
        studio_list_calls = []
        studio_gen_calls = []
        lib_web_calls = []
        tool_to_cat = {"generate_image": "photo", "generate_music": "music", "generate_video": "video"}
        for tc in (tool_calls or []):
            fn_name = ((tc.get("function") or {}).get("name") or "").strip()
            tc_id = tc.get("id") or f"call_{int(time.time() * 1000)}"
            if fn_name == "list_studio_models":
                studio_list_calls.append((tc_id, self._parse_tool_args(tc)))
            elif fn_name in tool_to_cat:
                studio_gen_calls.append((tc_id, fn_name, tool_to_cat[fn_name], self._parse_tool_args(tc), True))
            elif fn_name in LIBRARY_WEB_TOOL_NAMES or (self.mcp_mgr and self.mcp_mgr.is_mcp_tool(fn_name)):
                lib_web_calls.append((tc_id, fn_name, self._parse_tool_args(tc), True))
            else:
                cmd = self._extract_cmd_from_tool_call(tc)
                if cmd:
                    native_batch.append((tc_id, cmd, True))

        has_any_tool = bool(native_batch or studio_list_calls or studio_gen_calls or lib_web_calls)

        if self._active_turn:
            if err:
                self._active_turn.set_answer_text(f"Akış hatası: {err}")
            elif not answer_text and not thinking_text and not has_any_tool:
                self._active_turn.set_answer_text("Model boş yanıt döndürdü. Ayrıntılar için Sunucu Konsolu'nu kontrol edin.")
            else:
                if not answer_text and native_batch:
                    self._active_turn.mark_tool_invoked(native_batch[0][1])
                elif not answer_text and lib_web_calls:
                    first_fn = lib_web_calls[0][1]
                    if first_fn in ("web_search", "fetch_webpage"):
                        self._active_turn.set_answer_text(i18n.pick("🌐 İnternette araştırma yapılıyor...", "🌐 Searching the web..."))
                    elif first_fn.startswith("mcp__"):
                        self._active_turn.set_answer_text(i18n.pick("🔌 Harici MCP aracı çalıştırılıyor...", "🔌 Running external MCP tool..."))
                    else:
                        self._active_turn.set_answer_text(i18n.pick("📚 Yerel kütüphane taranıyor / işleniyor...", "📚 Querying local library..."))
                elif not answer_text and studio_list_calls:
                    self._active_turn.set_answer_text(i18n.tr("chat.studio_scanning_models", "🔎 Kurulu yerel stüdyo modelleri inceleniyor..."))
                elif not answer_text and studio_gen_calls:
                    self._active_turn.set_answer_text(i18n.tr("chat.studio_preparing_plan", "✨ Stüdyo üretim planı hazırlanıyor..."))
                elif not answer_text and thinking_text:
                    self._active_turn.set_answer_text("(Yalnızca düşünce çıktısı üretildi — yukarıdaki Düşünce Kartını açın.)")
                self._active_turn.finalize_markdown_and_stats(
                    stats.get("think_stats_str", ""),
                    stats.get("answer_stats_str", "")
                )

        if not err and (answer_text or thinking_text or has_any_tool):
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

            # Öncelik 0a: Kütüphane & Canlı Web araç çağrıları (arka plan thread'inde UI kilitlemeden çalışır)
            if lib_web_calls:
                self._active_turn = None
                self._run_library_and_web_tools(lib_web_calls)
                return

            # Öncelik 0b: Salt-okunur Stüdyo model listesi sorgusu (anında modele geri döner)
            if studio_list_calls:
                self._active_turn = None
                for tc_id, sargs in studio_list_calls:
                    cat = str(sargs.get("category") or "all")
                    catalog = self.studio_orchestrator.list_installed_models(category=cat)
                    self._messages.append({
                        "id": self._new_msg_id(),
                        "role": "tool",
                        "name": "list_studio_models",
                        "tool_call_id": tc_id,
                        "native_tool": True,
                        "hidden_replay": True,
                        "content": json.dumps(catalog, ensure_ascii=False),
                    })
                self._save_current_session()
                self._loop_turn += 1
                if self._loop_turn <= 8 and not studio_gen_calls and not native_batch:
                    self._trigger_llm_for_current_history(allow_tools=True)
                    return

            # Öncelik 1: Native Stüdyo Üretim Çağrıları (Görsel / Müzik / Video)
            if studio_gen_calls:
                self._active_turn = None
                self._present_studio_generation_requests(studio_gen_calls)
                return

            # Öncelik 2: Native OpenAI Terminal tool_calls
            if native_batch:
                self._active_turn = None
                self._enqueue_agent_tool_batch(native_batch)
                return

            # Öncelik 3a: Fallback Kütüphane & Web araç çağrıları (Gemma-4 / küçük yerel modeller için)
            fb_lib_web = parse_fallback_lib_web_requests(answer_text)
            if fb_lib_web:
                self._active_turn = None
                fb_lw_batch = [
                    (f"fb_lw_{int(time.time() * 1000)}_{i}", it["tool_name"], it["args"], False)
                    for i, it in enumerate(fb_lib_web[:4])
                ]
                self._run_library_and_web_tools(fb_lw_batch)
                return

            # Öncelik 3b: Fallback [GEN_PHOTO] / ```json {"tool_name": ...}``` / <tool_call> yakalama (küçük modeller için)
            fb_studio = parse_fallback_studio_requests(answer_text)
            if fb_studio:
                self._active_turn = None
                fb_lists = [x for x in fb_studio if x["category"] == "list"]
                fb_gens = [x for x in fb_studio if x["category"] != "list"]
                if fb_lists and not fb_gens:
                    for i, item in enumerate(fb_lists[:2]):
                        cat = str((item.get("args") or {}).get("category") or "all")
                        catalog = self.studio_orchestrator.list_installed_models(category=cat)
                        self._messages.append({
                            "id": self._new_msg_id(),
                            "role": "tool",
                            "name": "list_studio_models",
                            "tool_call_id": f"fb_list_{int(time.time() * 1000)}_{i}",
                            "native_tool": False,
                            "hidden_replay": True,
                            "content": json.dumps(catalog, ensure_ascii=False),
                        })
                    self._save_current_session()
                    self._loop_turn += 1
                    if self._loop_turn <= 8:
                        self._trigger_llm_for_current_history(allow_tools=True)
                    return
                if fb_gens:
                    fb_items = [
                        (f"fb_st_{int(time.time() * 1000)}_{i}", item["tool_name"], item["category"], item["args"], False)
                        for i, item in enumerate(fb_gens[:2])
                    ]
                    self._present_studio_generation_requests(fb_items)
                    return

            # Öncelik 4: Fallback [RUN_CMD] / ```bash ... ``` yakalama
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
                # Nihai yanıt süper güç kancaları: [MM:SS] zaman damgası atlama çubuğu, HTML mini-uygulama ve Jarvis sesli okuma
                self._post_process_final_answer(answer_text)

        self._active_turn = None
        self._scroll_to_bottom()

    # =========================================================================
    # SOHBETTEN STÜDYO ORKESTRASYONU (GÖRSEL / MÜZİK / VİDEO)
    # =========================================================================

    def _get_llm_gpu_context(self) -> tuple:
        """Aktif LLM'in bellek kullanımını ve GPU indeksini (loaded, vram_gb, gpu_idx) döndürür."""
        loaded = self.llm_engine.is_running()
        if not loaded:
            return False, 0.0, None
        vram_gb = self.llm_engine.get_process_memory_gb()
        try:
            mp = self.llm_engine.current_model_path
            if mp and os.path.isfile(mp):
                vram_gb = max(vram_gb, os.path.getsize(mp) / (1024 ** 3))
        except Exception:
            pass
        gpu_idx = None
        try:
            llm_hw = (self.config.get("hardware_allocation", {}) or {}).get("llm", {}) or {}
            pk = str(llm_hw.get("primary_gpu", "auto"))
            if pk.startswith("gpu_"):
                gpu_idx = int(pk.split("_", 1)[1])
            elif pk != "cpu":
                gpu_idx = 0
        except Exception:
            gpu_idx = 0
        return True, round(vram_gb, 1), gpu_idx

    def _present_studio_generation_requests(self, req_items: list):
        """
        LLM'in talep ettiği Görsel/Müzik/Video üretimlerini planlar, VRAM denetimi yapar
        ve kullanıcı onay kartı (InlineStudioTaskCard) olarak sohbete ekler.
        """
        llm_loaded, llm_vram_gb, llm_gpu_idx = self._get_llm_gpu_context()
        error_tools = []
        for tc_id, tool_name, cat, args, is_native in req_items[:3]:
            plan = self.studio_orchestrator.plan_generation(
                category=cat,
                args=args,
                llm_loaded=llm_loaded,
                llm_vram_gb=llm_vram_gb,
                llm_gpu_index=llm_gpu_idx,
                fallback_ref_image=self._last_user_img_path,
            )
            if not plan.get("ok"):
                err_msg = plan.get("error") or i18n.pick("Uygun stüdyo modeli bulunamadı.", "No suitable studio model found.")
                if is_native:
                    error_tools.append((tc_id, tool_name, err_msg))
                else:
                    aid = self._new_msg_id()
                    self._add_assistant_widget(
                        {"id": aid, "role": "assistant", "content": f"⚠ {err_msg}", "thinking": "", "stats": {}},
                        render_rich=True,
                    )
                continue

            card = InlineStudioTaskCard(
                plan=plan,
                tool_call_id=tc_id if is_native else "",
                llm_loaded=llm_loaded,
                parent=self.messages_widget,
            )
            card._tool_name = tool_name
            card._is_native_tool = is_native
            card.approved.connect(self._on_studio_card_approved)
            card.rejected.connect(self._on_studio_card_rejected)
            card.cancel_requested.connect(self._on_studio_card_cancel)
            card.open_in_studio_requested.connect(self.studio_open_result_requested.emit)
            card.send_to_video_i2v_requested.connect(self.studio_send_to_video_i2v.emit)

            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()

        if error_tools:
            for tc_id, tool_name, err_msg in error_tools:
                self._messages.append({
                    "id": self._new_msg_id(),
                    "role": "tool",
                    "name": tool_name,
                    "tool_call_id": tc_id,
                    "native_tool": True,
                    "hidden_replay": True,
                    "content": json.dumps({"status": "error", "error": err_msg}, ensure_ascii=False),
                })
            self._save_current_session()
            if self.llm_engine.is_running() and self._loop_turn < 8:
                self._loop_turn += 1
                self._trigger_llm_for_current_history(allow_tools=True)

    def _on_studio_card_rejected(self, card: InlineStudioTaskCard):
        if getattr(card, "_is_native_tool", False) and card.tool_call_id:
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": getattr(card, "_tool_name", "generate_image"),
                "tool_call_id": card.tool_call_id,
                "native_tool": True,
                "hidden_replay": True,
                "content": json.dumps({"status": "cancelled_by_user"}, ensure_ascii=False),
            })
            self._save_current_session()

    def _on_studio_card_cancel(self, card: InlineStudioTaskCard):
        job = self._active_studio_jobs.get(id(card))
        if job and job.get("engine"):
            eng = job["engine"]
            try:
                if hasattr(eng, "stop_generation"):
                    eng.stop_generation()
                elif hasattr(eng, "stop"):
                    eng.stop()
            except Exception:
                pass

    def _on_studio_card_approved(self, card: InlineStudioTaskCard, temp_unload_llm: bool):
        plan = card.plan
        cat = plan.get("category", "photo")
        params = dict(plan.get("params") or {})

        reload_llm_info = None
        if temp_unload_llm and self.llm_engine.is_running() and self.llm_engine.current_model_path:
            mp = self.llm_engine.current_model_path
            reload_llm_info = {
                "model_path": mp,
                "model_cfg": self.model_store.get_model_config(mp),
                "hw_alloc": (self.config.get("hardware_allocation", {}) or {}).get("llm", {}) or {},
            }

        if cat == "photo":
            eng = PhotoEngineManager()
        elif cat == "music":
            eng = MusicEngineManager()
        else:
            eng = VideoEngineManager()

        job = {
            "engine": eng,
            "card": card,
            "category": cat,
            "records": [],
            "reload_llm_info": reload_llm_info,
        }
        self._active_studio_jobs[id(card)] = job

        start_msg = i18n.pick("Stüdyo motoru başlatılıyor...", "Starting studio engine...")
        card.set_stage_status(3, start_msg)
        self.studio_job_started.emit(cat, dict(plan))
        self.studio_progress_updated.emit(cat, 3, start_msg, "")

        eng.generation_progress.connect(
            lambda pct, msg, c=card, ct=cat: (c.set_stage_status(pct, msg), self.studio_progress_updated.emit(ct, pct, msg, "")),
            Qt.ConnectionType.QueuedConnection,
        )
        eng.log_received.connect(
            lambda ln, c=card, ct=cat: (c.append_log(ln), self.studio_log_received.emit(ct, ln)),
            Qt.ConnectionType.QueuedConnection,
        )
        if cat == "photo" and hasattr(eng, "preview_updated"):
            eng.preview_updated.connect(
                lambda pp, c=card, ct=cat: (c.set_live_preview(pp), self.studio_progress_updated.emit(ct, -1, "", pp)),
                Qt.ConnectionType.QueuedConnection,
            )

        def _on_media(rec: dict, c=card, ct=cat, j=job):
            j["records"].append(dict(rec))
            if ct == "photo" and rec.get("path"):
                self._last_user_img_path = rec["path"]
            c.add_result_record(rec)
            self.studio_media_generated.emit(ct, dict(rec))
            self._scroll_to_bottom()

        if cat == "photo":
            eng.image_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)
        elif cat == "music":
            eng.track_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)
        else:
            eng.video_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)

        eng.generation_finished.connect(
            lambda ok, msg, c=card: self._on_studio_job_finished(c, ok, msg),
            Qt.ConnectionType.QueuedConnection,
        )

        def _runner():
            try:
                if reload_llm_info is not None:
                    QTimer.singleShot(0, lambda c=card: c.set_stage_status(2, i18n.tr("chat.studio_unloading_llm", "LLM geçici olarak bellekten çıkarılıyor...")))
                    try:
                        self.llm_engine.stop_server()
                        time.sleep(0.4)
                    except Exception:
                        pass
                if cat == "photo":
                    eng.generate_image(params)
                elif cat == "music":
                    eng.generate_batch(params)
                else:
                    eng.generate_video(params)
            except Exception as exc:
                eng.log_received.emit(f"[HATA] {exc}")
                eng.generation_finished.emit(False, str(exc))

        threading.Thread(target=_runner, daemon=True).start()

    def _on_studio_job_finished(self, card: InlineStudioTaskCard, ok: bool, msg: str):
        job = self._active_studio_jobs.pop(id(card), None)
        card.mark_finished(ok, msg)
        self._scroll_to_bottom()
        if not job:
            return
        cat = job["category"]
        self.studio_progress_updated.emit(cat, 100 if ok else 0, msg, "")
        records = job.get("records") or []
        reload_info = job.get("reload_llm_info")
        is_native = bool(getattr(card, "_is_native_tool", False) and card.tool_call_id)
        tool_name = getattr(card, "_tool_name", f"generate_{cat}")

        if ok and records:
            first_rec = records[0]
            tool_payload = {
                "status": "ok",
                "category": cat,
                "file_path": first_rec.get("path", ""),
                "model": first_rec.get("model_name", ""),
                "summary": card.plan.get("summary", ""),
                "count": len(records),
            }
            if cat == "photo":
                tool_payload["width"] = first_rec.get("width", 0)
                tool_payload["height"] = first_rec.get("height", 0)
            elif cat == "music":
                tool_payload["duration_sec"] = first_rec.get("duration_sec", 0)
            elif cat == "video":
                tool_payload["duration_sec"] = first_rec.get("duration_sec", 0)
                tool_payload["fps"] = first_rec.get("fps", 0)

            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": tool_name,
                "tool_call_id": card.tool_call_id or f"studio_{int(time.time() * 1000)}",
                "native_tool": is_native,
                "studio_media": {
                    "category": cat,
                    "plan": {
                        "category": cat,
                        "summary": card.plan.get("summary", ""),
                        "params": {"prompt": (card.plan.get("params") or {}).get("prompt", "")},
                    },
                    "record": first_rec,
                },
                "content": json.dumps(tool_payload, ensure_ascii=False),
            })
            self._save_current_session()
            self._update_context_bar()
        elif is_native:
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": tool_name,
                "tool_call_id": card.tool_call_id,
                "native_tool": True,
                "hidden_replay": True,
                "content": json.dumps({"status": "error", "error": msg}, ensure_ascii=False),
            })
            self._save_current_session()

        if reload_info is not None:
            def _reload_worker():
                reloaded = self.llm_engine.start_model(
                    reload_info["model_path"],
                    model_cfg=reload_info["model_cfg"],
                    hardware_alloc=reload_info["hw_alloc"],
                )
                if reloaded and is_native and self._loop_turn < 8:
                    QTimer.singleShot(250, self._continue_after_studio_tool)
            threading.Thread(target=_reload_worker, daemon=True).start()
        elif is_native and self.llm_engine.is_running() and self._loop_turn < 8:
            QTimer.singleShot(200, self._continue_after_studio_tool)

    def _continue_after_studio_tool(self):
        if self._is_generating or not self.llm_engine.is_running():
            return
        self._loop_turn += 1
        self._trigger_llm_for_current_history(allow_tools=True)

    # =========================================================================
    # KÜTÜPHANE & CANLI WEB ARAÇLARI (MÜZİK / FİLM-ALTYAZI / KİTAP / OFİS / FONT / WEB)
    # =========================================================================

    def _run_library_and_web_tools(self, calls: list):
        """Kütüphane ve canlı web araçlarını arayüzü kilitlemeden arka planda çalıştırır."""
        self.llm_engine.set_tool_active(True, calls[0][1] if calls else "library")

        def _worker():
            tool_msgs = []
            media_cards = []
            for tc_id, fn_name, args, is_native in calls[:4]:
                args = dict(args or {})
                try:
                    if fn_name == "search_library":
                        q = str(args.get("query") or "")
                        cat = str(args.get("category") or "")
                        lim = max(1, min(30, int(args.get("limit") or 12)))
                        rows = self.library_mgr.search(q, category=cat, limit=lim)
                        slim = [
                            {
                                "category": r["category"], "title": r["title"], "path": r["path"],
                                "author": r.get("author", ""), "album": r.get("album", ""),
                                "series_name": r.get("series_name", ""), "season": r.get("season", 0),
                                "episode": r.get("episode", 0), "year": r.get("year", ""),
                                "size_bytes": r.get("size_bytes", 0), "ext": r.get("ext", ""),
                            }
                            for r in rows
                        ]
                        res = {"ok": True, "count": len(slim), "items": slim}

                    elif fn_name == "read_library_item":
                        fp = str(args.get("file_path") or "")
                        mc = max(2000, min(32000, int(args.get("max_chars") or 18000)))
                        res = self.library_mgr.read_item_content(fp, max_chars=mc)

                    elif fn_name == "play_library_media":
                        fp = str(args.get("file_path") or "")
                        mtype = str(args.get("media_type") or "music").lower()
                        tlang = str(args.get("target_lang") or i18n.current_lang or "tr").lower()
                        auto_sub = bool(args.get("auto_subtitle", True))
                        pl_paths = args.get("playlist_paths") or []
                        if not fp or not os.path.exists(fp):
                            res = {"ok": False, "error": f"Medya dosyası bulunamadı: {fp}"}
                        else:
                            sub_info = {}
                            if mtype in ("movies", "series") and auto_sub:
                                sub_info = prepare_subtitle_for_video(fp, target_lang=tlang)
                            card_payload = {
                                "media_type": mtype,
                                "file_path": fp,
                                "subtitle_path": sub_info.get("subtitle_path", ""),
                                "target_lang": tlang,
                                "auto_subtitle": False,
                                "playlist_paths": [fp] + [str(p) for p in pl_paths if str(p) != fp and os.path.isfile(str(p))],
                            }
                            media_cards.append(card_payload)
                            res = {
                                "ok": True,
                                "opened_in_chat": True,
                                "media_type": mtype,
                                "file_path": fp,
                                "subtitle": sub_info,
                            }

                    elif fn_name == "prepare_subtitle":
                        vp = str(args.get("video_path") or "")
                        tlang = str(args.get("target_lang") or i18n.current_lang or "tr").lower()
                        res = prepare_subtitle_for_video(vp, target_lang=tlang)

                    elif fn_name == "library_insights":
                        act = str(args.get("action") or "counts")
                        if act == "counts":
                            res = {"ok": True, "counts": self.library_mgr.get_counts(), "folders": self.library_mgr.get_folders()}
                        elif act == "duplicates":
                            dups = self.library_mgr.find_duplicates(category=str(args.get("category") or ""), limit_groups=15)
                            res = {"ok": True, "duplicate_groups": dups}
                        elif act == "next_episode":
                            ep = self.library_mgr.get_next_episode(str(args.get("series_name") or ""))
                            res = {"ok": bool(ep), "episode": ep} if ep else {"ok": False, "error": "Dizi bölümü bulunamadı."}
                        else:
                            res = {"ok": False, "error": f"Bilinmeyen action: {act}"}

                    elif fn_name == "web_search":
                        q_ws = str(args.get("query") or "")
                        cat_ws = str(args.get("category") or "web").strip().lower()
                        res = web_search(
                            q_ws,
                            max_results=int(args.get("max_results") or 8),
                            category=cat_ws,
                            engine=str(args.get("engine") or "auto"),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                        )
                        if cat_ws in ("images", "videos", "books", "torrents") and res.get("ok") and res.get("results"):
                            media_cards.append({
                                "media_type": "web_gallery",
                                "category": cat_ws,
                                "query": q_ws,
                                "results": list(res["results"])[:6],
                            })

                    elif fn_name == "fetch_webpage":
                        res = fetch_webpage(
                            str(args.get("url") or ""),
                            max_chars=int(args.get("max_chars") or 12000),
                            title_hint=str(args.get("title_hint") or ""),
                            source_domain=str(args.get("source_domain") or ""),
                        )

                    elif fn_name == "web_deep_research":
                        res = web_deep_research(str(args.get("topic") or ""), max_sources=int(args.get("max_sources") or 4))

                    elif fn_name == "fetch_rss_news":
                        res = fetch_rss_news(
                            str(args.get("topic_or_url") or "yapay zeka"),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                            limit=int(args.get("limit") or 10),
                        )

                    elif fn_name == "fetch_youtube_transcript":
                        res = fetch_youtube_transcript(
                            str(args.get("url") or ""),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                        )

                    elif fn_name == "web_download_file":
                        res = web_download_file(
                            str(args.get("url") or ""),
                            filename=str(args.get("filename") or ""),
                        )

                    elif fn_name == "get_weather_and_rates":
                        res = get_weather_and_rates(str(args.get("kind") or "weather"), str(args.get("query") or ""))

                    elif fn_name == "save_user_memory":
                        res = self.memory_store.add_memory(
                            str(args.get("fact") or ""),
                            category=str(args.get("category") or "notes"),
                            source="llm",
                        )

                    elif fn_name == "recall_user_memory":
                        items = self.memory_store.list_memories(query=str(args.get("query") or ""), limit=40)
                        res = {"ok": True, "count": len(items), "memories": items}

                    elif fn_name == "run_python_data_lab":
                        res = run_python_data_lab(
                            str(args.get("code") or ""),
                            title=str(args.get("title") or "Veri Analizi"),
                        )
                        media_cards.append({"media_type": "datalab", "result": res})

                    elif fn_name == "run_system_doctor":
                        res = run_system_doctor(focus=str(args.get("focus") or "all"))

                    elif fn_name == "transcribe_media":
                        res = transcribe_media(
                            str(args.get("source") or ""),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                        )

                    elif fn_name == "open_live_artifact":
                        art_title = str(args.get("title") or "Mini Uygulama")
                        art_kind = str(args.get("kind") or "html")
                        art_code = str(args.get("code") or "")
                        media_cards.append({"media_type": "artifact", "title": art_title, "kind": art_kind, "code": art_code})
                        res = {"ok": True, "opened_in_drawer": True, "title": art_title, "kind": art_kind, "chars": len(art_code)}

                    elif self.mcp_mgr and self.mcp_mgr.is_mcp_tool(fn_name):
                        res = self.mcp_mgr.call_tool(fn_name, args)

                    else:
                        res = {"ok": False, "error": f"Bilinmeyen araç: {fn_name}"}
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}

                tool_msgs.append({
                    "id": self._new_msg_id(),
                    "role": "tool",
                    "name": fn_name,
                    "tool_call_id": tc_id,
                    "native_tool": is_native,
                    "hidden_replay": True,
                    "content": json.dumps(res, ensure_ascii=False),
                })

            self._lib_web_tools_done.emit(tool_msgs, media_cards)

        threading.Thread(target=_worker, daemon=True).start()

    @pyqtSlot(list, list)
    def _on_lib_web_tools_done(self, tool_msgs: list, media_cards: list):
        self.llm_engine.set_tool_active(False, "")
        self._refresh_memory_badge()
        for mc in (media_cards or []):
            self.open_library_media_card(mc)
        for tm in (tool_msgs or []):
            self._messages.append(tm)
        self._save_current_session()
        self._update_context_bar()
        self._loop_turn += 1
        if self.llm_engine.is_running() and self._loop_turn <= 8 and not self._stop_stream:
            self._trigger_llm_for_current_history(allow_tools=True)

    def open_library_media_card(self, payload: dict):
        """Kütüphaneden veya LLM araç çağrısından gelen medya/font/grafik/artifact'ı doğrudan sohbet içine gömer."""
        if not isinstance(payload, dict):
            return
        mtype = str(payload.get("media_type") or "").lower()

        if mtype == "artifact":
            self.artifact_drawer.load_artifact(
                title=str(payload.get("title") or "Mini Uygulama"),
                code=str(payload.get("code") or ""),
                kind=str(payload.get("kind") or "html"),
                show_panel=True,
            )
            return

        if mtype == "datalab":
            card = InlineDataLabCard(payload.get("result") or {}, parent=self.messages_widget)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()
            return

        if mtype == "web_gallery":
            card = InlineWebGalleryCard(
                category=str(payload.get("category") or "web"),
                query=str(payload.get("query") or ""),
                results=payload.get("results") or [],
                parent=self.messages_widget,
            )
            card.summarize_video_requested.connect(self._on_summarize_web_video)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()
            return

        fp = str(payload.get("file_path") or "")
        if not fp or not os.path.exists(fp):
            return

        card = None
        if mtype == "music":
            pl_paths = payload.get("playlist_paths") or [fp]
            tracks = []
            for p in pl_paths:
                it = self.library_mgr.get_item_by_path(p) or {}
                tracks.append({"path": p, "title": it.get("title") or Path(p).stem, "artist": it.get("author", "")})
            card = InlineLibraryMusicCard(tracks, parent=self.messages_widget)
            card.play_requested.connect(self.play_library_music_requested.emit)
            # Kalıcı mini çalarda hemen çalmaya başla!
            self.play_library_music_requested.emit(tracks, 0)
        elif mtype in ("movies", "series"):
            card = InlineLibraryVideoCard(
                video_path=fp,
                category=mtype,
                subtitle_path=str(payload.get("subtitle_path") or ""),
                target_lang=str(payload.get("target_lang") or i18n.current_lang or "tr"),
                auto_prepare_subtitle=bool(payload.get("auto_subtitle", True)),
                parent=self.messages_widget,
            )
            card.watch_progress_updated.connect(self.library_mgr.save_watch_progress)
            self._last_video_card = card
        elif mtype == "fonts":
            card = InlineLibraryFontCard(fp, parent=self.messages_widget)
        elif mtype == "images":
            card = _InlineImagePreview({"path": fp, "model_name": Path(fp).name}, parent=self.messages_widget)
            card.send_to_video.connect(self.studio_send_to_video_i2v.emit)

        if card is not None:
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()

    def _on_summarize_web_video(self, url: str, title: str):
        if not url:
            return
        prompt = i18n.pick(
            f"Şu YouTube videosunun altyazısını çekip zaman damgalarıyla detaylı özetle: {title} ({url})",
            f"Fetch the transcript of this YouTube video and summarize it with timestamps: {title} ({url})",
        )
        self.ask_about_library_item(prompt, {"url": url, "title": title})

    def _adjust_chat_font(self, delta: int):
        """Sohbet içinde Ctrl+/Ctrl-/Ctrl+0 ile anlık yazı boyutu yakınlaştırma (10..24 px)."""
        fs = dict(self.config.get_font_sizes())
        cur = int(fs.get("chat", DEFAULT_FONT_SIZES["chat"]))
        new_sz = DEFAULT_FONT_SIZES["chat"] if delta == 0 else max(10, min(24, cur + int(delta)))
        if new_sz == cur and delta != 0:
            return
        fs["chat"] = new_sz
        self.config.set("font_sizes", fs)
        self.chat_font_changed.emit(fs)

    def ask_about_library_item(self, prompt_text: str, item: dict):
        """Kütüphane sekmesindeki 'Sohbette Özetle' butonundan gelen istemi doğrudan sohbete iletir."""
        if not prompt_text:
            return
        if self.llm_engine.is_running() and not self._is_generating:
            self._dispatch_user_message(display_text=prompt_text, api_content=prompt_text)
        else:
            self.input_field.setPlainText(prompt_text)
            self.input_field.setFocus()

    # =========================================================================
    # SOHBET SÜPER GÜÇLERİ (HAFIZA, MAKROLAR, SİSTEM DOKTORU, JARVİS SES, KONSEY, ARTİFACT)
    # =========================================================================

    def _refresh_memory_badge(self):
        if hasattr(self, "memory_btn"):
            self.memory_btn.setText(f"🧠 {self.memory_store.count()}")

    def _open_memory_dialog(self):
        dlg = MemoryManagerDialog(self.memory_store, auto_inject=self._memory_auto_inject, parent=self)
        dlg.exec()
        self._memory_auto_inject = dlg.chk_auto.isChecked()
        self._refresh_memory_badge()

    def _open_macros_dialog(self):
        dlg = MacroManagerDialog(self.macro_mgr, parent=self)
        dlg.run_macro_requested.connect(self._apply_macro_command)
        dlg.exec()

    @pyqtSlot(str)
    def _apply_macro_command(self, cmd: str):
        needs_arg = cmd in ("/derin-arastir", "/youtube", "/konsey")
        if needs_arg:
            self.input_field.setPlainText(f"{cmd} ")
            self.input_field.setFocus()
            cur = self.input_field.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            self.input_field.setTextCursor(cur)
        else:
            self.input_field.setPlainText(cmd)
            self._handle_send()

    def _run_quick_system_doctor(self):
        self.input_field.setPlainText("/sistem-doktoru")
        self._handle_send()

    def _on_voice_btn_toggled(self, checked: bool):
        if checked:
            ok, info = self._mic_recorder.start()
            if not ok:
                self.voice_btn.blockSignals(True)
                self.voice_btn.setChecked(False)
                self.voice_btn.blockSignals(False)
                QMessageBox.information(self, "Jarvis Sesli Sohbet", info)
                return
            self.voice_btn.setText("⏹")
            self.voice_btn.setStyleSheet("background: #dc2626; color: white; border-radius: 8px;")
            self.loop_badge.setText(i18n.pick("🎙️ Dinleniyor... Durdurmak için tekrar tıklayın", "🎙️ Listening... Click again to send"))
            self.loop_badge.setVisible(True)
        else:
            self.voice_btn.setText("🎙️")
            self.voice_btn.setStyleSheet("")
            wav = self._mic_recorder.stop()
            if not wav:
                self.loop_badge.setVisible(False)
                return
            self.loop_badge.setText(i18n.pick("🎙️ Yerel Whisper ile çözümleniyor...", "🎙️ Transcribing with local Whisper..."))
            self.loop_badge.setVisible(True)
            tlang = i18n.current_lang or "tr"

            def _tr_worker():
                res = transcribe_audio_wav(wav, lang=tlang)
                self._voice_done.emit(res)

            threading.Thread(target=_tr_worker, daemon=True).start()

    @pyqtSlot(dict)
    def _on_voice_transcribed(self, res: dict):
        self.loop_badge.setVisible(False)
        if not res.get("ok") or not (res.get("text") or "").strip():
            QMessageBox.information(
                self,
                i18n.pick("Jarvis Sesli Sohbet", "Jarvis Voice Chat"),
                res.get("error") or i18n.pick("Konuşma metne dönüştürülemedi.", "Could not transcribe speech."),
            )
            return
        spoken = res["text"].strip()
        self._jarvis_reply_speak = True
        self.input_field.setPlainText(spoken)
        self._handle_send()

    def _post_process_final_answer(self, answer_text: str):
        if not answer_text:
            return
        # 1) Tıklanabilir [MM:SS] zaman damgası atlama çubuğu
        ts_list = extract_clickable_timestamps(answer_text)
        if len(ts_list) >= 2:
            bar = InlineTimestampJumpBar(ts_list, parent=self.messages_widget)
            bar.jump_requested.connect(self._seek_active_media_to)
            h = QHBoxLayout()
            h.addWidget(bar, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)

        # 2) Yanıtta tam etkileşimli HTML mini-uygulama varsa Artifact Stüdyosu'na yükle
        hm = re.search(r"```html\s*\n([\s\S]*?)```", answer_text, flags=re.IGNORECASE)
        if hm:
            html_code = hm.group(1).strip()
            if len(html_code) >= 180 and ("<script" in html_code.lower() or "<!doctype html" in html_code.lower() or "<html" in html_code.lower()):
                self.artifact_drawer.load_artifact(
                    title=i18n.pick("Sohbet Mini Uygulaması", "Chat Mini App"),
                    code=html_code,
                    kind="html",
                    show_panel=False,
                )

        # 3) Jarvis sesli sohbet aktifse yanıtı yerel TTS ile sesli oku!
        if self._jarvis_reply_speak:
            self._jarvis_reply_speak = False
            try:
                from core.local_tts import LocalTTSSpeaker, strip_markdown_for_speech
                clean_s = strip_markdown_for_speech(answer_text)[:1500]
                if clean_s:
                    LocalTTSSpeaker.speak(clean_s, lang=i18n.current_lang or "tr")
            except Exception:
                pass

    @pyqtSlot(int)
    def _seek_active_media_to(self, seconds: int):
        if self._last_video_card is not None:
            try:
                self._last_video_card.seek_to_seconds(seconds)
                return
            except RuntimeError:
                self._last_video_card = None
        self.seek_library_music_requested.emit(int(seconds))

    def _run_ai_council(self, question: str):
        """Aynı soruyu sırayla Mimar + Güvenlik/Risk Denetçisi + Hakem Sentezi olarak çözer (ek VRAM gerektirmez)."""
        q = (question or "").strip()
        if not q:
            return
        uid = self._new_msg_id()
        msg_obj = {"id": uid, "role": "user", "content": q, "display": f"⚔️ [AI Konsey] {q}", "ts": time.strftime("%H:%M")}
        self._messages.append(msg_obj)
        self._add_user_widget(msg_obj)
        self._save_current_session()

        if not self.llm_engine.is_running():
            aid = self._new_msg_id()
            self._add_assistant_widget(
                {"id": aid, "role": "assistant", "content": i18n.pick("AI Konsey için önce bir yerel dil modeli yükleyin.", "Load a local LLM first to run AI Council."), "thinking": "", "stats": {}},
                render_rich=True,
            )
            return

        card = InlineCouncilCard(q, parent=self.messages_widget)
        h = QHBoxLayout()
        h.addWidget(card, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)
        self._scroll_to_bottom()

        self._is_generating = True
        self.send_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self._stop_stream = False

        gw_port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        gw_key = self.gateway.api_key if self.gateway else ""
        url = f"http://127.0.0.1:{gw_port}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {gw_key}"} if gw_key else {}
        model_name = self.llm_engine.current_model_name or "local"

        def _call_role(sys_msg: str, user_msg: str) -> str:
            payload = {
                "model": model_name,
                "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
                "stream": False,
                "temperature": 0.55,
            }
            r = requests.post(url, json=payload, headers=headers, timeout=180)
            r.raise_for_status()
            d = r.json()
            return (((d.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""

        def _council_worker():
            try:
                arch_txt = _call_role(
                    "Sen Kıdemli Sistem Mimarı'sın. Soruya en temiz, ölçeklenebilir, uygulanabilir mimari çözümü ve somut adımları sun (Türkçe, öz ve net).",
                    q,
                )
                self._council_step_done.emit(card, "architect", arch_txt, False)
                if self._stop_stream:
                    self._council_step_done.emit(card, "judge", "Kullanıcı tarafından durduruldu.", True)
                    return

                crit_txt = _call_role(
                    "Sen Güvenlik, Performans ve Risk Denetçisi'sin. Mimarin önerisini acımasızca ama yapıcı şekilde incele; gizli bug, güvenlik açığı, darboğaz ve alternatif yaklaşımları belirt (Türkçe, maddeli).",
                    f"Soru: {q}\n\nMimarın Önerisi:\n{arch_txt}",
                )
                self._council_step_done.emit(card, "critic", crit_txt, False)
                if self._stop_stream:
                    self._council_step_done.emit(card, "judge", "Kullanıcı tarafından durduruldu.", True)
                    return

                judge_txt = _call_role(
                    "Sen Baş Hakem'sin. Mimar ve Güvenlik Denetçisi'nin görüşlerini birleştirerek en sağlam, dengeli, doğrudan uygulanabilir nihai kararı ve eylem planını yaz (Türkçe).",
                    f"Soru: {q}\n\n[Mimar]:\n{arch_txt}\n\n[Güvenlik & Risk Denetçisi]:\n{crit_txt}",
                )
                self._council_step_done.emit(card, "judge", judge_txt, True)
            except Exception as exc:
                self._council_step_done.emit(card, "judge", f"⚠ Konsey hatası: {exc}", True)

        threading.Thread(target=_council_worker, daemon=True).start()

    @pyqtSlot(object, str, str, bool)
    def _on_council_step_done(self, card: InlineCouncilCard, role_key: str, text: str, finished_all: bool):
        status_map = {
            "architect": i18n.pick("🏗️ Mimar tamamladı • 🛡️ Denetçi inceliyor...", "🏗️ Architect done • 🛡️ Critic reviewing..."),
            "critic": i18n.pick("🛡️ Denetçi tamamladı • ⚖️ Hakem sentezliyor...", "🛡️ Critic done • ⚖️ Judge synthesizing..."),
            "judge": i18n.pick("✓ AI Konsey Tamamlandı", "✓ AI Council Completed"),
        }
        card.set_status(status_map.get(role_key, ""))
        card.set_role_text(role_key, text, select_tab=(role_key == "judge"))
        if finished_all:
            self._is_generating = False
            self.stop_btn.setVisible(False)
            self.send_btn.setVisible(True)
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "assistant",
                "content": f"[AI Konsey — Hakem Sentezi]\n\n{text}",
                "thinking": "",
                "stats": {},
            })
            self._save_current_session()
            self._update_context_bar()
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
            img_paths=msg_obj.get("img_paths") or [],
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
        if msg_obj.get("hidden_replay"):
            return
        sm = msg_obj.get("studio_media")
        if isinstance(sm, dict) and isinstance(sm.get("record"), dict):
            card = InlineStudioTaskCard(
                plan=sm.get("plan") or {"category": sm.get("category", "photo")},
                replay_record=sm["record"],
                parent=self.messages_widget,
            )
            card.open_in_studio_requested.connect(self.studio_open_result_requested.emit)
            card.send_to_video_i2v_requested.connect(self.studio_send_to_video_i2v.emit)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            return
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

    def eventFilter(self, obj, event):
        if (
            hasattr(self, "scroll_area")
            and obj is self.scroll_area.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            vp_w = obj.width()
            if vp_w > 0:
                self.messages_widget.setMaximumWidth(vp_w)
        return super().eventFilter(obj, event)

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
                "img_paths": m.get("img_paths", []),
                "attachments": m.get("attachments", []),
                "ts": m.get("ts", ""),
                "thinking": m.get("thinking", ""),
                "stats": m.get("stats", {})
            }
            for extra_k in ("tool_calls", "tool_call_id", "name", "native_tool", "command", "exit_code", "cwd", "studio_media", "hidden_replay"):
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
                w = item.widget()
                if hasattr(w, "stop_all_media"):
                    w.stop_all_media()
                w.deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sw = sub.widget()
                        if hasattr(sw, "stop_all_media"):
                            sw.stop_all_media()
                        sw.deleteLater()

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

    def _refresh_mcp_badge(self):
        cnt = len(self.mcp_mgr.get_openai_tools()) if self.mcp_mgr else 0
        self.mcp_btn.setText(f"🔌 {cnt}" if cnt > 0 else "🔌")
        self.mcp_btn.setFixedWidth(48 if cnt > 0 else 30)

    def _open_mcp_dialog(self):
        from ui.widgets.studio_pro_dialogs import MCPManagerDialog
        dlg = MCPManagerDialog(self.mcp_mgr, parent=self)
        dlg.exec()
        self._refresh_mcp_badge()
