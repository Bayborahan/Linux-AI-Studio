import os
import re
import json
import time
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QComboBox, QLabel, QScrollArea, QFrame, QInputDialog, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QSizePolicy, QCheckBox, QMessageBox, QProgressBar, QSpinBox
)
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtCore import Qt, QSize, QTimer, pyqtSlot, pyqtSignal
from core.llama_engine import LlamaEngineManager
from core.config_manager import ConfigManager, DEFAULT_FONT_SIZES
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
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
from core.chat_memory import UserMemoryStore
from core.chat_macros import ChatMacroManager
from core.mcp_client import MCPClientManager
from core.voice_transcriber import LinuxMicRecorder
from core.web_tools import (
    LIBRARY_AND_WEB_AGENT_TOOLS,
    LIBRARY_WEB_TOOL_NAMES,
    parse_fallback_lib_web_requests,
)
from core.file_manager_tools import (
    FILE_ALL_TOOL_NAMES,
    FILE_MUTATING_TOOL_NAMES,
)
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.artifact_drawer import LiveArtifactDrawer
from ui.widgets.chat_artifacts import (
    InlineTerminalCard,
    InlinePaintCanvas,
    UserTurnWidget,
    AssistantTurnWidget,
)
from ui.widgets.chat.stream_worker import (
    ChatInputEdit,
    ChatStreamWorker,
    _HistoryRowWidget,
)
from ui.widgets.chat.welcome_widget import ChatWelcomeWidget
from ui.widgets.chat.persona_dialog import PersonaManagerDialog, get_custom_personas
from ui.widgets.chat.attachments_mixin import (
    ATTACHABLE_TEXT_EXTS,
    IMAGE_EXTS,
    ChatAttachmentsAndSearchMixin,
)
from ui.widgets.chat.tools_mixin import ChatToolsAndMediaMixin
from ui.widgets.chat.sessions_and_superpowers_mixin import ChatSessionsAndSuperpowersMixin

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
    "(5) Kullanıcının indekslenmiş yerel Kütüphanesi (E-Kitap, Müzik, Film, Dizi, Ofis, Resim, Font, Proje, Torrent ve Diskler & Dosyalar ['files']) için `search_library`, `read_library_item`, `play_library_media`, `prepare_subtitle` ve `library_insights` araçlarına sahipsin: "
    "şarkı çalma / AI DJ listesi, altyazılı film/dizi açma, altyazı çevirme, e-kitap/ofis belgesi özetleme, font önizleme ve çift dosya raporlamasını doğrudan yapabilirsin. "
    "(6) Gelişmiş Çok-Motorlu Canlı İnternet hakimiyetin var: `web_search` (Google + Brave + DuckDuckGo + SearXNG + Wikipedia paralel konsensüs araması + üst sayfaların otomatik metin özeti ve indirme bağlantıları; `category` ile 'subtitles' [turkcealtyazi/OpenSubtitles/SubDL/Subsource], 'forums' [Reddit/HN/StackOverflow/Linux/TR forum], 'images' [Openverse/Wikimedia], 'videos' [YouTube/SearXNG], 'books' [Open Library/Gutenberg/Archive.org/arXiv] ve 'torrents' [Archive.org/AcademicTorrents/FOSS/SearXNG files] aramaları), "
    "`fetch_webpage` (temiz makale metni VE sayfadaki tıklanabilir/indirilebilir `links` listesi — Google News linklerini okurken `title_hint` ve `source_domain` vererek gerçek yayıncıyı otomatik çöz), `web_deep_research` (çoklu kaynak paralel derin araştırma), "
    "`fetch_rss_news` (Webtekno/Technopat/ShiftDelete/BBC/Phoronix/ArsTechnica/HackerNews/arXiv/Google News/RSS), `wayback_lookup` (Wayback Machine Zaman Makinesi — kapanmış/eski web sayfalarının belirli tarih/yıl aralığındaki arşiv kopyalarını bulma ve okuma), `internet_archive_search` (Internet Archive açık kitap, dergi, yazılım, ISO, medya ve resmi açık .torrent koleksiyonlarında arama), `fetch_youtube_transcript` (YouTube zaman damgalı döküm), `play_youtube_video` (YouTube videosunu sohbet içinde reklamsız ve canlı altyazılı oynatma), `get_weather_and_rates` (hava, döviz, kripto, GitHub) ve `web_download_file` (güvenli dosya/altyazı indirme; `target_video_path` veya `save_dir` ile doğrudan film klasörüne indirip .zip içindeki .srt dosyalarını otomatik çıkarabilir). "
    "(7) Süper güç araçların: `save_user_memory` / `recall_user_memory` (sohbetler arası kalıcı yerel kullanıcı hafızası), "
    "`run_python_data_lab` (izole Python/matplotlib ile gerçek hesaplama + sohbet içi grafik çizimi), "
    "`run_system_doctor` (sıcaklık, RAM, disk, süreç, journalctl tek tıkla Linux sistem teşhisi), "
    "`transcribe_media` (video/podcast/YouTube [MM:SS] zaman damgalı döküm) ve "
    "`open_live_artifact` (yan panelde canlı HTML/JS/SVG mini uygulama / hesaplayıcı / oyun açma). "
    "(8) Güvenli AI Dosya & Disk Yöneticisi yeteneklerin var: salt-okunur `list_directory`, `find_files`, `read_file_text` ve `disk_usage_report` ile tüm bağlı diskleri ve dosyaları doğrudan inceleyebilirsin. "
    "Dosya oluşturma/düzenleme (`edit_or_create_file`), taşıma/yeniden adlandırma (`move_or_rename_files`), silme (`delete_files`, varsayılan Çöp Kutusu) ve klasör açma (`create_directory`) çağrıları diske dokunmadan önce kullanıcıya sohbet içinde onay kartı ve diff önizlemesi gösterir — bu yüzden değişiklik gerektiğinde çekinmeden bu araçları kullan."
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



class ChatView(
    ChatAttachmentsAndSearchMixin,
    ChatToolsAndMediaMixin,
    ChatSessionsAndSuperpowersMixin,
    QWidget,
):
    open_models_requested = pyqtSignal()
    load_llm_requested = pyqtSignal(str)                        # model_path
    unload_llm_requested = pyqtSignal()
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
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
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
        self._user_scrolled_up = False
        self._programmatic_scroll = False
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(28)
        self._scroll_timer.timeout.connect(self._apply_scroll_to_bottom)
        self._pending_tool_activity_card = None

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
        self.perm_combo.addItem(i18n.tr("chat.perm_safe", "Güvenli Otonom"), "safe")
        self.perm_combo.addItem(i18n.tr("chat.perm_full", "Tam Hakimiyet (Full)"), "full")
        self.perm_combo.addItem(i18n.tr("chat.perm_manual", "Her Komutta Sor"), "manual")
        self.perm_combo.setToolTip(
            i18n.tr(
                "chat.perm_tip",
                "Güvenli Otonom: Okuma/teşhis komutlarını ajan kendi çalıştırır; sudo ve yıkıcı komutlarda sorar.\n"
                "Tam Hakimiyet: sudo hariç tüm terminal komutlarını ajan kendisi yürütür.\n"
                "Her Komutta Sor: Tüm komutlarda onay ister.",
            )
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

        # Üst Bar (Satır 1: Ana Kontroller + Hızlı Model Seçici)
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
        self.template_combo.setMinimumWidth(155)
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)

        self.persona_edit_btn = QPushButton()
        self.persona_edit_btn.setProperty("class", "mini-btn")
        self.persona_edit_btn.setFixedSize(28, 28)
        self.persona_edit_btn.setIcon(load_svg_icon("music_sparkles.svg", "#f59e0b", 14))
        self.persona_edit_btn.setIconSize(QSize(14, 14))
        self.persona_edit_btn.setToolTip(i18n.tr("chat.persona_tip", "Özel Asistan Kişilikleri Ekle / Düzenle"))
        self.persona_edit_btn.clicked.connect(self._open_persona_dialog)

        # Doğrudan erişilebilir Ajan Terminali anahtarı (Linux Sistem Yöneticisi seçilince otomatik yanar!)
        self.agent_term_btn = QPushButton("Ajan Terminali")
        self.agent_term_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 14))
        self.agent_term_btn.setProperty("class", "agent-toggle-btn")
        self.agent_term_btn.setCheckable(True)
        self.agent_term_btn.setToolTip(
            i18n.tr(
                "chat.agent_terminal_tip",
                "Açıkken model doğrudan run_terminal aracına sahip olur; terminal komutlarını kendi başına çalıştırıp çıktıları okur.",
            )
        )
        self.agent_term_btn.toggled.connect(self._on_agent_btn_toggled)

        # Tıklanabilir Hızlı Model Değiştirici Rozeti
        self.active_model_badge = QPushButton()
        self.active_model_badge.setProperty("class", "badge")
        self.active_model_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.active_model_badge.setToolTip(
            i18n.tr("chat.quick_model_tip", "Hızlı Model Değiştirici — Tıkla ve yerel LLM seç / değiştir / boşalt")
        )
        self.active_model_badge.clicked.connect(self._open_quick_model_menu)

        self.go_models_btn = QPushButton("Modeller →")
        self.go_models_btn.setProperty("class", "mini-btn")
        self.go_models_btn.clicked.connect(self.open_models_requested.emit)

        for w in (
            self.history_btn, self.new_chat_btn, self.tpl_label, self.template_combo,
            self.persona_edit_btn, self.agent_term_btn,
        ):
            top_bar.addWidget(w)
        top_bar.addStretch()
        top_bar.addWidget(self.active_model_badge)
        top_bar.addWidget(self.go_models_btn)
        chat_col.addLayout(top_bar)

        # Üst Bar (Satır 2: Kompakt Süper Güç Araç Şeridi + Bağlam Çubuğu)
        tools_bar = QHBoxLayout()
        tools_bar.setSpacing(5)

        self.memory_btn = QPushButton(str(self.memory_store.count()))
        self.memory_btn.setProperty("class", "mini-btn")
        self.memory_btn.setIcon(load_svg_icon("ui_brain.svg", "#a78bfa", 14))
        self.memory_btn.setIconSize(QSize(14, 14))
        self.memory_btn.setToolTip(i18n.tr("chat.memory_tip", "Kalıcı Uzun Süreli Hafıza (Modelin senin hakkında bildikleri)"))
        self.memory_btn.clicked.connect(self._open_memory_dialog)

        self.macros_btn = QPushButton()
        self.macros_btn.setProperty("class", "mini-btn")
        self.macros_btn.setFixedSize(30, 26)
        self.macros_btn.setIcon(load_svg_icon("ui_bolt.svg", "#fbbf24", 14))
        self.macros_btn.setIconSize(QSize(14, 14))
        self.macros_btn.setToolTip(i18n.tr("chat.macros_tip", "/komut Makro Zincirleri (/film-gecesi, /sabah-brifing, /derin-arastir...)"))
        self.macros_btn.clicked.connect(self._open_macros_dialog)

        self.doctor_btn = QPushButton()
        self.doctor_btn.setProperty("class", "mini-btn")
        self.doctor_btn.setFixedSize(30, 26)
        self.doctor_btn.setIcon(load_svg_icon("ui_stethoscope.svg", "#34d399", 14))
        self.doctor_btn.setIconSize(QSize(14, 14))
        self.doctor_btn.setToolTip(i18n.tr("chat.doctor_tip", "Tek Tıkla Linux Sistem Doktoru (Sıcaklık, RAM, Disk, Hatalar)"))
        self.doctor_btn.clicked.connect(self._run_quick_system_doctor)

        self.council_btn = QPushButton(i18n.tr("chat.council_btn", "Konsey"))
        self.council_btn.setProperty("class", "mini-btn")
        self.council_btn.setIcon(load_svg_icon("ui_swords.svg", "#f472b6", 13))
        self.council_btn.setIconSize(QSize(13, 13))
        self.council_btn.setCheckable(True)
        self.council_btn.setToolTip(i18n.tr("chat.council_tip", "AI Konsey Modu: Aynı soruyu Mimar + Güvenlik Denetçisi + Hakem Sentezi ile çözer"))

        self.artifact_btn = QPushButton()
        self.artifact_btn.setProperty("class", "mini-btn")
        self.artifact_btn.setFixedSize(30, 26)
        self.artifact_btn.setIcon(load_svg_icon("ui_puzzle.svg", "#38bdf8", 14))
        self.artifact_btn.setIconSize(QSize(14, 14))
        self.artifact_btn.setToolTip(i18n.tr("chat.artifact_tip", "Yan Panel Canlı Mini-Uygulama / Artifact Stüdyosu"))
        self.artifact_btn.clicked.connect(lambda: self.artifact_drawer.setVisible(not self.artifact_drawer.isVisible()))

        self.mcp_btn = QPushButton()
        self.mcp_btn.setProperty("class", "mini-btn")
        self.mcp_btn.setFixedSize(30, 26)
        self.mcp_btn.setIcon(load_svg_icon("ui_plug.svg", "#60a5fa", 14))
        self.mcp_btn.setIconSize(QSize(14, 14))
        self.mcp_btn.setToolTip(i18n.tr("chat.mcp_tip", "Evrensel MCP Sunucuları (Obsidian, GitHub, Home Assistant, Blender, SQLite...)"))
        self.mcp_btn.clicked.connect(self._open_mcp_dialog)

        self.loop_badge = QLabel("")
        self.loop_badge.setProperty("class", "badge-live")
        self.loop_badge.setMaximumWidth(230)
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

        for w in (
            self.memory_btn, self.macros_btn, self.doctor_btn,
            self.council_btn, self.artifact_btn, self.mcp_btn, self.loop_badge,
        ):
            tools_bar.addWidget(w)
        tools_bar.addStretch()
        for w in (self.ctx_bar, self.compact_btn, self.search_chat_btn):
            tools_bar.addWidget(w)
        chat_col.addLayout(tools_bar)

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
        b_sprev = QPushButton(); b_sprev.setProperty("class", "mini-btn"); b_sprev.setFixedSize(28, 26); b_sprev.setIcon(load_svg_icon("ui_chevron_up.svg", "#cbd5e1", 13)); b_sprev.clicked.connect(lambda: self._step_chat_search(-1))
        b_snext = QPushButton(); b_snext.setProperty("class", "mini-btn"); b_snext.setFixedSize(28, 26); b_snext.setIcon(load_svg_icon("ui_chevron_down.svg", "#cbd5e1", 13)); b_snext.clicked.connect(lambda: self._step_chat_search(1))
        b_scls = QPushButton(); b_scls.setProperty("class", "mini-btn"); b_scls.setFixedSize(28, 26); b_scls.setIcon(load_svg_icon("ui_close.svg", "#cbd5e1", 13)); b_scls.clicked.connect(self._close_chat_search)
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
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll_area.setMinimumWidth(0)
        self.messages_widget = QWidget()
        self.messages_widget.setObjectName("ChatContainer")
        self.messages_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.messages_widget.setMinimumWidth(0)

        self._messages_outer = QVBoxLayout(self.messages_widget)
        self._messages_outer.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._messages_outer.setSpacing(8)
        self._messages_outer.setContentsMargins(8, 8, 8, 8)

        self.welcome_widget = ChatWelcomeWidget(self.messages_widget)
        self.welcome_widget.prompt_selected.connect(self._on_welcome_prompt)
        self._messages_outer.addWidget(self.welcome_widget)

        self.messages_layout = QVBoxLayout()
        self.messages_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.messages_layout.setSpacing(12)
        self.messages_layout.setContentsMargins(0, 0, 0, 0)
        self._messages_outer.addLayout(self.messages_layout)

        self.scroll_area.setWidget(self.messages_widget)
        self.scroll_area.viewport().installEventFilter(self)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)
        self.scroll_area.verticalScrollBar().rangeChanged.connect(self._on_scroll_range_changed)

        # Akıllı kaydırma için yüzen "En Alta İn" butonu
        self.jump_bottom_btn = QPushButton(i18n.tr("chat.jump_bottom", "En Alta İn"), self.scroll_area.viewport())
        self.jump_bottom_btn.setProperty("class", "jump-bottom-btn")
        self.jump_bottom_btn.setIcon(load_svg_icon("ui_chevron_down.svg", "#ffffff", 14))
        self.jump_bottom_btn.setIconSize(QSize(14, 14))
        self.jump_bottom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_bottom_btn.setVisible(False)
        self.jump_bottom_btn.clicked.connect(self._jump_to_bottom)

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

        # `/` Komut Otomatik Tamamlama Listesi (input hemen üstünde)
        self.slash_popup = QListWidget()
        self.slash_popup.setProperty("class", "slash-popup")
        self.slash_popup.setMaximumHeight(165)
        self.slash_popup.setVisible(False)
        self.slash_popup.itemClicked.connect(self._apply_slash_item)
        chat_col.addWidget(self.slash_popup)

        # Modern Kart Biçimli Otomatik Büyüyen Sohbet Giriş Alanı (Composer)
        self.composer_card = QFrame()
        self.composer_card.setProperty("class", "composer-card")
        comp_lay = QVBoxLayout(self.composer_card)
        comp_lay.setContentsMargins(10, 8, 10, 8)
        comp_lay.setSpacing(6)

        self.input_field = ChatInputEdit()
        self.input_field.setObjectName("ChatInput")
        self.input_field.send_requested.connect(self._handle_send)
        self.input_field.files_pasted.connect(self._attach_multiple_paths)
        self.input_field.image_pasted.connect(self._attach_pasted_qimage)
        self.input_field.textChanged.connect(self._on_input_text_changed)
        self.input_field.slash_nav_key.connect(self._on_slash_nav_key)
        comp_lay.addWidget(self.input_field)

        toolbar_row = QHBoxLayout()
        toolbar_row.setSpacing(5)

        self.attach_btn = QPushButton()
        self.attach_btn.setProperty("class", "mini-btn")
        self.attach_btn.setIcon(load_svg_icon("ui_attach.svg", "#60a5fa", 16))
        self.attach_btn.setIconSize(QSize(16, 16))
        self.attach_btn.setFixedSize(32, 30)
        self.attach_btn.setToolTip(i18n.pick(
            "Birden fazla görsel, kod veya belge ekle (Ctrl/Shift ile çoklu seçim, sürükle-bırak ve Ctrl+V destekli)",
            "Attach multiple images, code, or documents (multi-select, drag & drop, and Ctrl+V supported)",
        ))
        self.attach_btn.clicked.connect(self._pick_any_file)

        self.screen_btn = QPushButton()
        self.screen_btn.setProperty("class", "mini-btn")
        self.screen_btn.setIcon(load_svg_icon("photo.svg", "#38bdf8", 16))
        self.screen_btn.setIconSize(QSize(16, 16))
        self.screen_btn.setFixedSize(32, 30)
        self.screen_btn.setToolTip(i18n.tr("chat.screen_capture_tip", "Masaüstü Ekran Görüntüsü Yakala → Vision LLM'e Ekle"))
        self.screen_btn.clicked.connect(self._capture_screen_to_chat)

        self.paint_btn = QPushButton()
        self.paint_btn.setProperty("class", "mini-btn")
        self.paint_btn.setIcon(load_svg_icon("ui_brush.svg", "#f59e0b", 16))
        self.paint_btn.setIconSize(QSize(16, 16))
        self.paint_btn.setFixedSize(32, 30)
        self.paint_btn.setToolTip("Sohbet içi Paint / Eskiz Kanvası aç")
        self.paint_btn.clicked.connect(self._open_paint_canvas)

        self.quick_term_btn = QPushButton()
        self.quick_term_btn.setProperty("class", "mini-btn")
        self.quick_term_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 16))
        self.quick_term_btn.setIconSize(QSize(16, 16))
        self.quick_term_btn.setFixedSize(32, 30)
        self.quick_term_btn.setToolTip("Sohbet içine manuel Linux Terminal kartı ekle")
        self.quick_term_btn.clicked.connect(self._prompt_manual_terminal)

        self.voice_btn = QPushButton()
        self.voice_btn.setProperty("class", "mini-btn")
        self.voice_btn.setIcon(load_svg_icon("ui_mic.svg", "#f87171", 16))
        self.voice_btn.setIconSize(QSize(16, 16))
        self.voice_btn.setCheckable(True)
        self.voice_btn.setFixedSize(32, 30)
        self.voice_btn.setToolTip(i18n.tr("chat.voice_jarvis_tip", "Jarvis Sesli Sohbet (Tıkla konuş → Tekrar tıkla yerel Whisper ile gönder + sesli yanıtla)"))
        self.voice_btn.toggled.connect(self._on_voice_btn_toggled)

        self.input_tok_lbl = QLabel("")
        self.input_tok_lbl.setProperty("role", "muted")

        self.send_btn = QPushButton()
        self.send_btn.setProperty("class", "primary-btn")
        self.send_btn.setIcon(load_svg_icon("ui_send.svg", "#ffffff", 14))
        self.send_btn.setFixedHeight(32)
        self.send_btn.setMinimumWidth(88)
        self.send_btn.clicked.connect(self._handle_send)

        self.stop_btn = QPushButton("Durdur")
        self.stop_btn.setIcon(load_svg_icon("music_stop.svg", "#f85149", 14))
        self.stop_btn.setFixedHeight(32)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.cancel_stream)

        for w in (self.attach_btn, self.screen_btn, self.paint_btn, self.quick_term_btn, self.voice_btn):
            toolbar_row.addWidget(w)
        toolbar_row.addStretch()
        toolbar_row.addWidget(self.input_tok_lbl)
        toolbar_row.addWidget(self.send_btn)
        toolbar_row.addWidget(self.stop_btn)
        comp_lay.addLayout(toolbar_row)

        chat_col.addWidget(self.composer_card)

        outer.addLayout(chat_col, 1)
        self.artifact_drawer = LiveArtifactDrawer(self)
        outer.addWidget(self.artifact_drawer)
        self.retranslate_ui()
        self._populate_history_list()
        self._refresh_rag_summary()

    def _set_welcome_visible(self, visible: bool):
        if hasattr(self, "welcome_widget"):
            self.welcome_widget.setVisible(bool(visible))

    def _on_welcome_prompt(self, prompt_text: str, auto_send: bool):
        if not prompt_text:
            return
        self.input_field.setPlainText(prompt_text)
        self.input_field.setFocus()
        cur = self.input_field.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        self.input_field.setTextCursor(cur)
        if auto_send:
            self._handle_send()

    def _on_input_text_changed(self):
        raw = self.input_field.toPlainText()
        stripped = raw.strip()
        if stripped:
            est_tok = max(1, len(stripped) // 4)
            self.input_tok_lbl.setText(f"~{est_tok} tok")
        else:
            self.input_tok_lbl.setText("")
        self._update_slash_popup(raw)

    def _update_slash_popup(self, raw_text: str):
        if not raw_text.startswith("/") or "\n" in raw_text or " " in raw_text:
            self.slash_popup.setVisible(False)
            self.input_field.set_slash_active(False)
            return
        q = raw_text.strip().lower()
        macros = self.macro_mgr.list_macros() if self.macro_mgr else []
        hits = [
            m for m in macros
            if q in str(m.get("cmd", "")).lower() or q[1:] in str(m.get("title", "")).lower()
        ]
        self.slash_popup.clear()
        if not hits:
            self.slash_popup.setVisible(False)
            self.input_field.set_slash_active(False)
            return
        for m in hits[:8]:
            cmd = str(m.get("cmd") or "")
            title = str(m.get("title") or "")
            it = QListWidgetItem(f"{cmd}   —   {title}")
            it.setData(Qt.ItemDataRole.UserRole, cmd)
            self.slash_popup.addItem(it)
        self.slash_popup.setCurrentRow(0)
        self.slash_popup.setVisible(True)
        self.input_field.set_slash_active(True)

    @pyqtSlot(int)
    def _on_slash_nav_key(self, key: int):
        if not self.slash_popup.isVisible():
            self.input_field.set_slash_active(False)
            return
        if key == Qt.Key.Key_Escape:
            self.slash_popup.setVisible(False)
            self.input_field.set_slash_active(False)
            return
        cnt = self.slash_popup.count()
        if cnt <= 0:
            return
        row = self.slash_popup.currentRow()
        if key == Qt.Key.Key_Down:
            self.slash_popup.setCurrentRow((row + 1) % cnt)
        elif key == Qt.Key.Key_Up:
            self.slash_popup.setCurrentRow((row - 1) % cnt)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            it = self.slash_popup.currentItem()
            if it is not None:
                self._apply_slash_item(it, send_if_no_arg=(key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)))

    def _apply_slash_item(self, item: QListWidgetItem, send_if_no_arg: bool = False):
        cmd = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        self.slash_popup.setVisible(False)
        self.input_field.set_slash_active(False)
        if not cmd:
            return
        needs_arg = cmd in ("/derin-arastir", "/youtube", "/konsey")
        if needs_arg or not send_if_no_arg:
            self.input_field.setPlainText(f"{cmd} ")
            self.input_field.setFocus()
            cur = self.input_field.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            self.input_field.setTextCursor(cur)
        else:
            self.input_field.setPlainText(cmd)
            self._handle_send()

    def _open_quick_model_menu(self):
        menu = QMenu(self)
        llm_dir = (self.config.get("paths", {}) or {}).get("llm", "")
        found = ModelScanner.scan_directory(llm_dir, category="llm") if llm_dir else []
        active_path = self.llm_engine.current_model_path or ""
        if found:
            for item in found[:16]:
                mp = item.get("path", "")
                name = item.get("name") or os.path.basename(mp)
                sz = item.get("size_str") or ""
                prefix = "● " if (mp and mp == active_path and self.llm_engine.is_running()) else "   "
                label = f"{prefix}{name}" + (f" ({sz})" if sz else "")
                act = menu.addAction(label)
                act.triggered.connect(lambda _chk=False, p=mp: self.load_llm_requested.emit(p))
        else:
            empty_act = menu.addAction(i18n.pick("(Yerel LLM modeli bulunamadı)", "(No local LLM models found)"))
            empty_act.setEnabled(False)

        menu.addSeparator()
        if self.llm_engine.is_running() or self.llm_engine.is_loading():
            unload_act = menu.addAction(
                load_svg_icon("music_stop.svg", "#f85149", 14),
                i18n.tr("chat.quick_model_unload", "Aktif Modeli Bellekten Boşalt"),
            )
            unload_act.triggered.connect(self.unload_llm_requested.emit)
        open_act = menu.addAction(
            load_svg_icon("models.svg", "#60a5fa", 14),
            i18n.tr("chat.quick_model_open_tab", "Modeller Sekmesine Git →"),
        )
        open_act.triggered.connect(self.open_models_requested.emit)
        menu.exec(self.active_model_badge.mapToGlobal(self.active_model_badge.rect().bottomLeft()))

    def _open_persona_dialog(self):
        dlg = PersonaManagerDialog(self.config, parent=self)
        dlg.exec()
        self._reload_template_combo()

    def _reload_template_combo(self):
        prev_data = self.template_combo.currentData() if self.template_combo.count() > 0 else None
        prev_idx = max(self.template_combo.currentIndex(), 0)
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        tpls = i18n.tr("chat.templates", ["Genel Asistan", "Linux Sistem Yöneticisi", "Kıdemli Yazılım Uzmanı", "Kısa ve Net Özet"])
        if isinstance(tpls, list):
            for idx, name in enumerate(tpls):
                self.template_combo.addItem(name, ("builtin", idx))
        for persona in get_custom_personas(self.config):
            self.template_combo.addItem(f"✨ {persona['name']}", ("custom", persona["prompt"]))
        restored = False
        if prev_data is not None:
            for i in range(self.template_combo.count()):
                if self.template_combo.itemData(i) == prev_data:
                    self.template_combo.setCurrentIndex(i)
                    restored = True
                    break
        if not restored and prev_idx < self.template_combo.count():
            self.template_combo.setCurrentIndex(prev_idx)
        self.template_combo.blockSignals(False)

    def _resolve_active_system_prompt(self, model_custom_sys: str = "") -> str:
        data = self.template_combo.currentData()
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "custom":
            return f"{data[1]}\n\n{WORKSPACE_CAP_HINT}"
        tpl_idx = data[1] if (isinstance(data, tuple) and len(data) == 2 and data[0] == "builtin") else self.template_combo.currentIndex()
        return model_custom_sys or SYSTEM_PROMPTS.get(tpl_idx, SYSTEM_PROMPTS[0])


    # ---- Dil & Aktif Model Durumu ----
    def _refresh_llm_models(self):
        self._on_engine_state("loaded" if self.llm_engine.is_running() else "idle")
        self._update_context_bar()

    def retranslate_ui(self):
        self.tpl_label.setText(i18n.tr("chat.template", "Şablon:"))
        self._reload_template_combo()
        if hasattr(self, "welcome_widget"):
            self.welcome_widget.retranslate_ui()
        if hasattr(self, "jump_bottom_btn"):
            self.jump_bottom_btn.setText(i18n.tr("chat.jump_bottom", "En Alta İn"))
        if hasattr(self, "persona_edit_btn"):
            self.persona_edit_btn.setToolTip(i18n.tr("chat.persona_tip", "Özel Asistan Kişilikleri Ekle / Düzenle"))
        if hasattr(self, "active_model_badge"):
            self.active_model_badge.setToolTip(i18n.tr("chat.quick_model_tip", "Hızlı Model Değiştirici — Tıkla ve yerel LLM seç / değiştir / boşalt"))
        if hasattr(self, "history_btn"):
            self.history_btn.setToolTip(i18n.tr("chat.history_btn_tip", "Sohbet Geçmişi, Ajan Yetkisi ve RAG"))
        if hasattr(self, "agent_term_btn"):
            self.agent_term_btn.setToolTip(i18n.tr("chat.agent_terminal_tip", "Açıkken model doğrudan run_terminal aracına sahip olur; terminal komutlarını kendi başına çalıştırıp çıktıları okur."))
        if hasattr(self, "memory_btn"):
            self.memory_btn.setToolTip(i18n.tr("chat.memory_tip", "Kalıcı Uzun Süreli Hafıza (Modelin senin hakkında bildikleri)"))
        if hasattr(self, "macros_btn"):
            self.macros_btn.setToolTip(i18n.tr("chat.macros_tip", "/komut Makro Zincirleri (/film-gecesi, /sabah-brifing, /derin-arastir...)"))
        if hasattr(self, "doctor_btn"):
            self.doctor_btn.setToolTip(i18n.tr("chat.doctor_tip", "Tek Tıkla Linux Sistem Doktoru (Sıcaklık, RAM, Disk, Hatalar)"))
        if hasattr(self, "council_btn"):
            self.council_btn.setText(i18n.tr("chat.council_btn", "Konsey"))
            self.council_btn.setToolTip(i18n.tr("chat.council_tip", "AI Konsey Modu: Aynı soruyu Mimar + Güvenlik Denetçisi + Hakem Sentezi ile çözer"))
        if hasattr(self, "artifact_btn"):
            self.artifact_btn.setToolTip(i18n.tr("chat.artifact_tip", "Yan Panel Canlı Mini-Uygulama / Artifact Stüdyosu"))
        if hasattr(self, "compact_btn"):
            self.compact_btn.setToolTip(i18n.tr("chat.compact_tip", "Önceki mesajları tek paragrafta özetleyip bağlamı hafiflet"))
        if hasattr(self, "search_chat_btn"):
            self.search_chat_btn.setToolTip(i18n.tr("chat.search_btn_tip", "Aktif sohbet içinde ara (Ctrl+F)"))
        if hasattr(self, "paint_btn"):
            self.paint_btn.setToolTip(i18n.tr("chat.paint_tip", "Sohbet içi Paint / Eskiz Kanvası aç"))
        if hasattr(self, "quick_term_btn"):
            self.quick_term_btn.setToolTip(i18n.tr("chat.quick_term_tip", "Sohbet içine manuel Linux Terminal kartı ekle"))
        if hasattr(self, "voice_btn"):
            self.voice_btn.setToolTip(i18n.tr("chat.voice_jarvis_tip", "Jarvis Sesli Sohbet (Tıkla konuş → Tekrar tıkla yerel Whisper ile gönder + sesli yanıtla)"))
        if hasattr(self, "perm_combo") and self.perm_combo.count() >= 3:
            self.perm_combo.setItemText(0, i18n.tr("chat.perm_safe", "Güvenli Otonom"))
            self.perm_combo.setItemText(1, i18n.tr("chat.perm_full", "Tam Hakimiyet (Full)"))
            self.perm_combo.setItemText(2, i18n.tr("chat.perm_manual", "Her Komutta Sor"))
            self.perm_combo.setToolTip(i18n.tr("chat.perm_tip", "Güvenli Otonom / Tam Hakimiyet / Her Komutta Sor"))
        if hasattr(self, "loop_max_spin"):
            self.loop_max_spin.setPrefix(i18n.tr("chat.loop_max_prefix", "Maks: "))
            self.loop_max_spin.setSuffix(i18n.tr("chat.loop_max_suffix", " tur"))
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
        if hasattr(self, "lbl_rag_stat"):
            self._refresh_rag_summary()
        if hasattr(self, "history_list"):
            self._populate_history_list()

    @pyqtSlot(str)
    def _on_engine_state(self, state: str):
        is_loaded = False
        if state in ("loaded", "active") and self.llm_engine.current_model_name:
            b = self.llm_engine.current_backend.upper()
            ctx = self.llm_engine.ctx_size
            ctx_k = f"{ctx // 1024}K" if ctx >= 1024 else str(ctx)
            badge_txt = f"● {self.llm_engine.current_model_name} [{b} • {ctx_k}] ▾"
            self.active_model_badge.setText(badge_txt)
            self.active_model_badge.setProperty("class", "badge-live")
            self.go_models_btn.setVisible(False)
            is_loaded = True
        elif state == "loading":
            badge_txt = i18n.pick("⏳ Model belleğe yükleniyor...", "⏳ Loading model into memory...")
            self.active_model_badge.setText(badge_txt)
            self.active_model_badge.setProperty("class", "badge")
            self.go_models_btn.setVisible(False)
        else:
            badge_txt = i18n.pick("○ Model Seç / Yükle ▾", "○ Select / Load Model ▾")
            self.active_model_badge.setText(badge_txt)
            self.active_model_badge.setProperty("class", "badge")
            self.go_models_btn.setVisible(True)
        self.active_model_badge.style().unpolish(self.active_model_badge)
        self.active_model_badge.style().polish(self.active_model_badge)
        if hasattr(self, "welcome_widget"):
            self.welcome_widget.set_model_status(badge_txt.rstrip(" ▾"), is_loaded=is_loaded)
        self._update_context_bar()

    # ---- Manuel Terminal & Otonom Ajan Terminali Kuyruğu ----
    def _prompt_manual_terminal(self):
        cmd, ok = QInputDialog.getText(
            self,
            i18n.tr("chat.manual_term_title", "Linux Terminal Komutu"),
            i18n.tr("chat.manual_term_prompt", "Sohbet içinde çalıştırılacak komut:"),
        )
        if ok and cmd.strip():
            self._add_manual_terminal_card(cmd.strip(), auto_run=True)

    def _add_manual_terminal_card(self, command: str, auto_run: bool = False):
        self._set_welcome_visible(False)
        card = InlineTerminalCard(command, auto_run=auto_run, auto_feed=False, is_agent=False, cwd=self._agent_cwd, permission_mode="full", parent=self.messages_widget)
        card.state_changed.connect(self._on_terminal_card_state)
        card.feed_to_model_requested.connect(self._manual_feed_terminal_output)
        self.messages_layout.addWidget(card)
        self._scroll_to_bottom(force=True)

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
        self._user_scrolled_up = False
        if hasattr(self, "jump_bottom_btn"):
            self.jump_bottom_btn.setVisible(False)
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
        agent_on = allow_tools and self._is_agent_terminal_enabled()

        sys_prompt = self._resolve_active_system_prompt(custom_sys)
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

        from core.api_gateway import resolve_llm_endpoint
        gw_port, gw_key = resolve_llm_endpoint(self.gateway, self.llm_engine)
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
            "forum", "reddit", "stackoverflow", "searx", "duckduckgo", "google", "brave", "magnet", "torrent",
            "kitap", "book", "makale", "arxiv", "gutenberg", "archive", "archive.org", "wayback", "zaman makinesi",
            "kapanmış", "eski site", "snapshot", "arşiv", "tarihli", "kaynak", "detay", "içerik",
            "teknoloji", "webtekno", "technopat", "bbc", "phoronix", "altyazı", "subtitle", "srt", "çevir",
            "video", "izle", "watch",
        )
        super_kw = (
            "hatırla", "hafıza", "unutma", "benim hakkımda", "python", "grafik", "hesapla", "analiz",
            "tablo", "csv", "sistem", "sıcaklık", "ram", "vram", "gpu", "cpu", "disk", "doktor",
            "ses", "transkript", "döküm", "uygulama", "oyun", "hesap makinesi", "html", "artifact",
            "memory", "chart", "plot", "doctor", "transcribe", "app", "widget", "hesap", "istatistik",
        )
        file_kw = (
            "dosya", "klasör", "dizin", "disk", "sürücü", "alan", "yer kaplayan", "boyut", "sil",
            "çöp", "taşı", "yeniden adlandır", "adını değiştir", "değiştir", "düzenle", "oluştur",
            "yaz", "oku", "listele", "temizle", "indirilenler", "downloads", "/mnt/", "/home/", "~/",
            "file", "folder", "directory", "drive", "storage", "delete", "trash", "remove", "move",
            "rename", "edit", "modify", "write", "read", "list", "cleanup", "organize", "srt", "txt",
        )

        lib_names = {"search_library", "read_library_item", "play_library_media", "prepare_subtitle", "library_insights"}
        web_names = {"web_search", "fetch_webpage", "web_deep_research", "fetch_rss_news", "wayback_lookup", "internet_archive_search", "fetch_youtube_transcript", "play_youtube_video", "web_download_file", "get_weather_and_rates"}
        super_names = {"save_user_memory", "recall_user_memory", "run_python_data_lab", "run_system_doctor", "transcribe_media", "open_live_artifact"}
        file_names = set(FILE_ALL_TOOL_NAMES)

        want_studio = has_user_img or any(k in low for k in studio_kw)
        want_lib = any(k in low for k in lib_kw)
        want_web = any(k in low for k in web_kw)
        want_super = any(k in low for k in super_kw)
        want_file = any(k in low for k in file_kw)

        if want_studio:
            selected.extend(STUDIO_AGENT_TOOLS)
        if want_lib or want_web or want_super or want_file:
            for t in LIBRARY_AND_WEB_AGENT_TOOLS:
                tn = (t.get("function") or {}).get("name", "")
                if (
                    (want_lib and tn in lib_names)
                    or (want_web and tn in web_names)
                    or (want_super and tn in super_names)
                    or (want_file and tn in file_names)
                ):
                    selected.append(t)
        elif len(low) > 64:
            # Uzun ama belirgin anahtar kelimesiz sorgularda yalnızca hafif çekirdek araçları ekle
            core_names = {"web_search", "search_library", "find_files", "list_directory", "run_python_data_lab", "save_user_memory"}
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

        # 1) Native tool_calls içindeki Terminal, Kütüphane/Web, Onaylı Dosya ve Stüdyo araç çağrılarını ayıkla
        native_batch = []
        studio_list_calls = []
        studio_gen_calls = []
        lib_web_calls = []
        file_mut_calls = []
        tool_to_cat = {"generate_image": "photo", "generate_music": "music", "generate_video": "video"}
        for tc in (tool_calls or []):
            fn_name = ((tc.get("function") or {}).get("name") or "").strip()
            tc_id = tc.get("id") or f"call_{int(time.time() * 1000)}"
            if fn_name == "list_studio_models":
                studio_list_calls.append((tc_id, self._parse_tool_args(tc)))
            elif fn_name in tool_to_cat:
                studio_gen_calls.append((tc_id, fn_name, tool_to_cat[fn_name], self._parse_tool_args(tc), True))
            elif fn_name in FILE_MUTATING_TOOL_NAMES:
                file_mut_calls.append((tc_id, fn_name, self._parse_tool_args(tc), True))
            elif fn_name in LIBRARY_WEB_TOOL_NAMES or (self.mcp_mgr and self.mcp_mgr.is_mcp_tool(fn_name)):
                lib_web_calls.append((tc_id, fn_name, self._parse_tool_args(tc), True))
            else:
                cmd = self._extract_cmd_from_tool_call(tc)
                if cmd:
                    native_batch.append((tc_id, cmd, True))

        has_any_tool = bool(native_batch or studio_list_calls or studio_gen_calls or lib_web_calls or file_mut_calls)

        if self._active_turn:
            if err:
                self._active_turn.set_answer_text(f"Akış hatası: {err}")
            elif not answer_text and not thinking_text and not has_any_tool:
                self._active_turn.set_answer_text("Model boş yanıt döndürdü. Ayrıntılar için Sunucu Konsolu'nu kontrol edin.")
            else:
                if not answer_text and native_batch:
                    self._active_turn.mark_tool_invoked(native_batch[0][1])
                elif not answer_text and file_mut_calls and not lib_web_calls:
                    self._active_turn.set_answer_text(
                        i18n.pick("📝 Dosya işlemi için onayınız bekleniyor...", "📝 Awaiting your confirmation for file action...")
                    )
                elif not answer_text and lib_web_calls:
                    first_fn = lib_web_calls[0][1]
                    if first_fn in ("web_search", "fetch_webpage"):
                        self._active_turn.set_answer_text(i18n.pick("🌐 İnternette araştırma yapılıyor...", "🌐 Searching the web..."))
                    elif first_fn in ("list_directory", "find_files", "read_file_text", "disk_usage_report"):
                        self._active_turn.set_answer_text(i18n.pick("💾 Diskler ve dosyalar inceleniyor...", "💾 Inspecting disks and files..."))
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

            # Öncelik 0a: Salt-okunur Kütüphane, Dosya & Canlı Web araç çağrıları
            if lib_web_calls:
                self._active_turn = None
                self._queued_file_mut_calls = list(file_mut_calls)
                self._run_library_and_web_tools(lib_web_calls)
                return

            # Öncelik 0a2: Onay gerektiren dosya değiştirme / taşıma / silme / klasör açma çağrıları
            if file_mut_calls:
                self._active_turn = None
                self._present_file_action_requests(file_mut_calls)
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

            # Öncelik 3a: Fallback Kütüphane, Dosya & Web araç çağrıları (Gemma-4 / küçük yerel modeller için)
            fb_lib_web = parse_fallback_lib_web_requests(answer_text)
            if fb_lib_web:
                self._active_turn = None
                ts_now = int(time.time() * 1000)
                fb_file_mut = [
                    (f"fb_fm_{ts_now}_{i}", it["tool_name"], it["args"], False)
                    for i, it in enumerate(fb_lib_web[:4])
                    if it["tool_name"] in FILE_MUTATING_TOOL_NAMES
                ]
                fb_lw_batch = [
                    (f"fb_lw_{ts_now}_{i}", it["tool_name"], it["args"], False)
                    for i, it in enumerate(fb_lib_web[:4])
                    if it["tool_name"] not in FILE_MUTATING_TOOL_NAMES
                ]
                if fb_lw_batch:
                    self._queued_file_mut_calls = fb_file_mut
                    self._run_library_and_web_tools(fb_lw_batch)
                    return
                if fb_file_mut:
                    self._present_file_action_requests(fb_file_mut)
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

