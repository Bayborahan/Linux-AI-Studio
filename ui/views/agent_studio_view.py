"""
Linux AI Studio — Ajan Studio (Görsel İplikçikli Akış Stüdyosu + Jarvis Ses & Ekran + İkinci Beyin RAG + Telegram & Yönetmen)
"""
import copy
import os
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.agent_studio.graph_engine import (
    AgentFlowStore,
    AutomationScheduler,
    CATEGORY_COLORS,
    FlowExecutionWorker,
    NODE_CATALOG,
    _call_local_llm_chat,
    _parse_source_urls,
    get_saved_tracked_sources,
    save_tracked_sources,
)
from core.agent_studio.jarvis_voice import JarvisVoiceController, capture_screen_to_png
from core.agent_studio.second_brain import SecondBrainManager
from core.agent_studio.telegram_bridge import (
    TelegramBridgeWorker,
    send_telegram_message,
    test_telegram_bot,
)
from core.api_gateway import resolve_llm_endpoint
from core.config_manager import ConfigManager
from core.director_pipeline import plan_short_film_scenes
from core.i18n import i18n
from ui.widgets.agent_studio.node_canvas import AgentFlowCanvasWidget
from ui.widgets.music.icons import load_svg_icon


class _SimpleLLMWorker(QThread):
    done = pyqtSignal(bool, str)

    def __init__(self, prompt: str, image_path: str = "", gateway=None, llm_engine=None, parent=None):
        super().__init__(parent)
        self._prompt = prompt
        self._img = image_path
        self._gw = gateway
        self._llm = llm_engine

    def run(self):
        import base64
        b64 = ""
        if self._img and os.path.isfile(self._img):
            try:
                b64 = base64.b64encode(Path(self._img).read_bytes()).decode("ascii")
            except Exception:
                pass
        ok, rep = _call_local_llm_chat(
            prompt=self._prompt,
            system_prompt="Sen kullanıcının yerel Linux AI Studio Jarvis asistanısın. Net, doğru ve kısa yanıt ver.",
            image_b64=b64,
            gateway=self._gw,
            llm_engine=self._llm,
        )
        self.done.emit(ok, rep)


class _DirectorPlanWorker(QThread):
    done = pyqtSignal(dict)

    def __init__(self, idea: str, scenes: int, style: str, gateway=None, llm_engine=None, parent=None):
        super().__init__(parent)
        self._idea = idea
        self._scenes = scenes
        self._style = style
        self._gw = gateway
        self._llm = llm_engine

    def run(self):
        base_url, api_key = resolve_llm_endpoint(gateway=self._gw, llm_engine=self._llm)
        use_url = base_url if (self._llm and getattr(self._llm, "is_running", lambda: False)()) else ""
        plan = plan_short_film_scenes(
            idea=self._idea,
            num_scenes=self._scenes,
            language=i18n.current_lang or "tr",
            gateway_url=use_url,
            api_key=api_key,
            style=self._style,
        )
        self.done.emit(plan)


class AgentStudioView(QWidget):
    """Ajan Studio: Görsel Akış Stüdyosu + Jarvis Ses/Ekran + İkinci Beyin + Telegram & Yönetmen."""
    open_jarvis_overlay_requested = pyqtSignal()
    send_to_music_studio = pyqtSignal(str)
    send_to_photo_studio = pyqtSignal(str)

    def __init__(self, llm_engine=None, gateway=None, mini_player_bar=None, parent=None):
        super().__init__(parent)
        self.setObjectName("AgentStudioView")
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.config = ConfigManager()
        self.flow_store = AgentFlowStore()
        self.second_brain = SecondBrainManager()
        self.voice_ctrl = JarvisVoiceController(mini_player_bar=mini_player_bar, parent=self)
        self.scheduler = AutomationScheduler(self.flow_store, parent=self)
        self.scheduler.flow_triggered.connect(self._on_scheduled_flow_triggered)
        self.scheduler.start()

        self._active_flow_id = ""
        self._selected_node_id = ""
        self._inspector_fields = {}
        self._flow_worker = None
        self._jarvis_worker = None
        self._dir_worker = None
        self._tg_worker = None
        self._last_director_plan = None

        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()
        self._load_flows_into_combo()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # ---- Üst Başlık Çubuğu ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.page_title = QLabel(i18n.tr("agents.title", "Ajan Studio — Görsel Akışlar & Jarvis"))
        self.page_title.setProperty("role", "page-title")
        hdr.addWidget(self.page_title, 1)

        self.overlay_btn = QPushButton(i18n.tr("agents.open_jarvis_bar", "Jarvis Çubuğu (Ctrl+Shift+Space)"))
        self.overlay_btn.setProperty("class", "mini-btn")
        self.overlay_btn.setIcon(load_svg_icon("ui_bolt.svg", "#38bdf8", 14))
        self.overlay_btn.clicked.connect(self.open_jarvis_overlay_requested.emit)
        hdr.addWidget(self.overlay_btn)
        root.addLayout(hdr)

        # ---- 4 Alt Sekme ----
        self.tabs = QTabWidget()
        self.tabs.setProperty("class", "browser-tabs")
        self.tabs.addTab(self._build_flow_tab(), load_svg_icon("agents.svg", "#a855f7", 14), i18n.tr("agents.tab_flows", "Akış Stüdyosu").replace("&", "&&"))
        self.tabs.addTab(self._build_jarvis_tab(), load_svg_icon("ui_mic.svg", "#38bdf8", 14), i18n.tr("agents.tab_jarvis", "Jarvis Ses & Ekran").replace("&", "&&"))
        self.tabs.addTab(self._build_second_brain_tab(), load_svg_icon("ui_brain.svg", "#22c55e", 14), i18n.tr("agents.tab_brain", "İkinci Beyin (RAG)").replace("&", "&&"))
        self.tabs.addTab(self._build_telegram_director_tab(), load_svg_icon("ui_send.svg", "#f59e0b", 14), i18n.tr("agents.tab_bridges", "Telegram & Yönetmen").replace("&", "&&"))
        root.addWidget(self.tabs, 1)

    # =====================================================================
    # SEKME 1: GÖRSEL İPLİKÇİKLİ AKIŞ STÜDYOSU
    # =====================================================================
    def _build_flow_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 8, 4, 4)
        lay.setSpacing(8)

        # Üst Araç Çubuğu
        tb = QHBoxLayout()
        tb.setSpacing(6)

        self.flow_combo = QComboBox()
        self.flow_combo.setMinimumWidth(230)
        self.flow_combo.currentIndexChanged.connect(self._on_flow_combo_changed)
        tb.addWidget(self.flow_combo)

        self.new_flow_btn = QPushButton(i18n.tr("agents.btn_new_flow", "Yeni Akış"))
        self.new_flow_btn.setProperty("class", "mini-btn")
        self.new_flow_btn.setIcon(load_svg_icon("ui_plus.svg", "#cbd5e1", 13))
        self.new_flow_btn.clicked.connect(self._create_new_flow)
        tb.addWidget(self.new_flow_btn)

        self.save_flow_btn = QPushButton(i18n.tr("agents.btn_save_flow", "Kaydet"))
        self.save_flow_btn.setProperty("class", "mini-btn")
        self.save_flow_btn.setIcon(load_svg_icon("photo_save.svg", "#38bdf8", 13))
        self.save_flow_btn.clicked.connect(self._save_current_flow)
        tb.addWidget(self.save_flow_btn)

        self.auto_chk = QCheckBox(i18n.tr("agents.chk_auto_bg", "Arka Planda Otomatik"))
        self.auto_chk.setToolTip(i18n.pick("Açıkken zamanlayıcı, klasör izleyici veya sistem eşiği otomatik tetikler.", "When enabled, schedule/folder/health triggers fire automatically."))
        self.auto_chk.toggled.connect(self._on_flow_enabled_toggled)
        tb.addWidget(self.auto_chk)

        tb.addStretch()

        self.sources_btn = QPushButton(i18n.pick("Kaynaklarım (URL)", "My Sources (URLs)"))
        self.sources_btn.setProperty("class", "mini-btn")
        self.sources_btn.setIcon(load_svg_icon("ui_globe.svg", "#38bdf8", 13))
        self.sources_btn.setToolTip(i18n.pick("Takip edilecek web siteleri, RSS/Atom, blog, forum ve GitHub URL'lerini yönetin", "Manage your tracked website, RSS/Atom, blog, forum, and GitHub URLs"))
        self.sources_btn.clicked.connect(lambda: self._open_tracked_sources_dialog())
        tb.addWidget(self.sources_btn)

        b_zout = QPushButton("−")
        b_zout.setProperty("class", "mini-btn")
        b_zout.setFixedSize(26, 26)
        b_zout.setToolTip(i18n.pick("Uzaklaştır (Fare tekerleği aşağı)", "Zoom out (Mouse wheel down)"))
        b_zout.clicked.connect(lambda: self.canvas.zoom_out())
        tb.addWidget(b_zout)

        b_z100 = QPushButton("100%")
        b_z100.setProperty("class", "mini-btn")
        b_z100.setFixedHeight(26)
        b_z100.setToolTip(i18n.pick("Yakınlaştırmayı sıfırla (%100)", "Reset zoom (100%)"))
        b_z100.clicked.connect(lambda: self.canvas.reset_zoom())
        tb.addWidget(b_z100)

        b_zin = QPushButton("+")
        b_zin.setProperty("class", "mini-btn")
        b_zin.setFixedSize(26, 26)
        b_zin.setToolTip(i18n.pick("Yakınlaştır (Fare tekerleği yukarı)", "Zoom in (Mouse wheel up)"))
        b_zin.clicked.connect(lambda: self.canvas.zoom_in())
        tb.addWidget(b_zin)

        self.fit_btn = QPushButton(i18n.pick("Sığdır", "Fit"))
        self.fit_btn.setProperty("class", "mini-btn")
        self.fit_btn.setIcon(load_svg_icon("photo_fit.svg", "#cbd5e1", 13))
        self.fit_btn.clicked.connect(lambda: self.canvas.fit_all())
        tb.addWidget(self.fit_btn)

        self.del_flow_btn = QPushButton()
        self.del_flow_btn.setProperty("class", "mini-btn")
        self.del_flow_btn.setFixedSize(28, 28)
        self.del_flow_btn.setIcon(load_svg_icon("music_trash.svg", "#f87171", 13))
        self.del_flow_btn.setToolTip(i18n.pick("Seçili akışı sil", "Delete selected flow"))
        self.del_flow_btn.clicked.connect(self._delete_current_flow)
        tb.addWidget(self.del_flow_btn)

        self.run_flow_btn = QPushButton(i18n.tr("agents.btn_run_flow", "Akışı Çalıştır"))
        self.run_flow_btn.setProperty("class", "primary-btn")
        self.run_flow_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
        self.run_flow_btn.clicked.connect(lambda: self._run_active_flow())
        tb.addWidget(self.run_flow_btn)
        lay.addLayout(tb)

        # Ana 3-Sütunlu Alan: Düğüm Paleti | İplikçik Tuvali | Düğüm Ayarları & Log
        spl = QSplitter(Qt.Orientation.Horizontal)

        # Sol Palet
        pal_scroll = QScrollArea()
        pal_scroll.setWidgetResizable(True)
        pal_scroll.setFixedWidth(188)
        pal_inner = QWidget()
        pl = QVBoxLayout(pal_inner)
        pl.setContentsMargins(6, 6, 6, 6)
        pl.setSpacing(6)

        cat_titles = [
            ("trigger", i18n.pick("TETİKLEYİCİLER", "TRIGGERS")),
            ("agent", i18n.pick("YAPAY ZEKA AJANLARI", "AI AGENTS")),
            ("tool", i18n.pick("ARAÇLAR", "TOOLS")),
            ("output", i18n.pick("ÇIKTILAR & KÖPRÜLER", "OUTPUTS & BRIDGES")),
        ]
        for cat_k, cat_lbl in cat_titles:
            col_hex = CATEGORY_COLORS[cat_k]
            lh = QLabel(cat_lbl)
            lh.setStyleSheet(f"color: {col_hex}; font-size: 10px; font-weight: 700; letter-spacing: 0.6px; padding-top: 4px;")
            pl.addWidget(lh)
            for ntype, spec in NODE_CATALOG.items():
                if spec["category"] != cat_k:
                    continue
                b = QPushButton(f"+ {i18n.pick(spec['title_tr'], spec['title_en'])}".replace("&", "&&"))
                b.setProperty("class", "mini-btn")
                b.setToolTip(i18n.pick(spec["desc_tr"], spec["desc_en"]))
                b.setStyleSheet(f"QPushButton {{ text-align: left; border-left: 3px solid {col_hex}; padding: 5px 8px; }}")
                b.clicked.connect(lambda _c=False, nt=ntype: self.canvas.add_node(nt))
                pl.addWidget(b)
        pl.addStretch()
        pal_scroll.setWidget(pal_inner)
        spl.addWidget(pal_scroll)

        # Orta İplikçik Tuvali
        center_w = QWidget()
        cl = QVBoxLayout(center_w)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        hint_lbl = QLabel(i18n.pick(
            "İpucu: Tekerlek ile büyüt/küçült • Boş alandan tutup sağa-sola kaydır • Sağ soketten sol sokete sürükleyip iplikçikle bağla • Sağ tık veya Delete ile sil",
            "Tip: Mouse wheel to zoom • Drag empty canvas to pan • Drag right socket to left socket to wire threads • Right-click or Delete to remove",
        ))
        hint_lbl.setProperty("role", "muted")
        hint_lbl.setWordWrap(True)
        cl.addWidget(hint_lbl)

        self.canvas = AgentFlowCanvasWidget(self)
        self.canvas.node_selected.connect(self._on_node_selected)
        cl.addWidget(self.canvas, 1)
        spl.addWidget(center_w)

        # Sağ Müfettiş + Canlı Akış Günlüğü
        insp_wrap = QFrame()
        insp_wrap.setProperty("class", "settings-group")
        insp_wrap.setMinimumWidth(260)
        insp_wrap.setMaximumWidth(350)
        il = QVBoxLayout(insp_wrap)
        il.setContentsMargins(10, 8, 10, 8)
        il.setSpacing(6)

        self.insp_title = QLabel(i18n.pick("Düğüm Ayarları", "Node Inspector"))
        self.insp_title.setProperty("role", "section-title")
        il.addWidget(self.insp_title)

        self.insp_form_host = QWidget()
        self.insp_form = QVBoxLayout(self.insp_form_host)
        self.insp_form.setContentsMargins(0, 0, 0, 0)
        self.insp_form.setSpacing(6)
        self.insp_empty_lbl = QLabel(i18n.pick("Ayarlarını düzenlemek için tuvalden bir düğüm seçin.", "Select a node on the canvas to edit its parameters."))
        self.insp_empty_lbl.setProperty("role", "model-meta")
        self.insp_empty_lbl.setWordWrap(True)
        self.insp_form.addWidget(self.insp_empty_lbl)
        il.addWidget(self.insp_form_host)

        log_t = QLabel(i18n.pick("Canlı Yürütme Çıktısı:", "Live Execution Output:"))
        log_t.setProperty("role", "section-title")
        il.addWidget(log_t)

        self.flow_log = QTextEdit()
        self.flow_log.setReadOnly(True)
        self.flow_log.setPlaceholderText(i18n.pick("Akışı çalıştırdığınızda adım adım çıktılar burada akar...", "Step-by-step node outputs will appear here..."))
        il.addWidget(self.flow_log, 1)

        spl.addWidget(insp_wrap)
        spl.setStretchFactor(0, 0)
        spl.setStretchFactor(1, 1)
        spl.setStretchFactor(2, 0)
        lay.addWidget(spl, 1)
        return w

    def _load_flows_into_combo(self):
        self.flow_combo.blockSignals(True)
        self.flow_combo.clear()
        for fl in self.flow_store.flows:
            nm = i18n.pick(fl.get("name", fl["id"]), fl.get("name_en") or fl.get("name", fl["id"]))
            prefix = "⏰ " if fl.get("enabled") else ""
            self.flow_combo.addItem(prefix + nm, fl["id"])
        self.flow_combo.blockSignals(False)
        if self.flow_store.flows:
            idx = 0
            if self._active_flow_id:
                f_i = self.flow_combo.findData(self._active_flow_id)
                if f_i >= 0:
                    idx = f_i
            self.flow_combo.setCurrentIndex(idx)
            self._select_flow(self.flow_combo.itemData(idx))

    def _on_flow_combo_changed(self, idx: int):
        fid = self.flow_combo.itemData(idx)
        if fid:
            self._select_flow(str(fid))

    def _select_flow(self, flow_id: str):
        fl = self.flow_store.get_flow(flow_id)
        if not fl:
            return
        self._active_flow_id = flow_id
        self._selected_node_id = ""
        self.auto_chk.blockSignals(True)
        self.auto_chk.setChecked(bool(fl.get("enabled")))
        self.auto_chk.blockSignals(False)
        self.canvas.load_flow(fl)
        self._clear_inspector()

    def _create_new_flow(self):
        name, ok = QInputDialog.getText(self, i18n.pick("Yeni Ajan Akışı", "New Agent Flow"), i18n.pick("Akış adı:", "Flow name:"))
        if not ok or not name.strip():
            return
        new_fl = {
            "id": f"flow_{int(time.time() * 1000)}",
            "name": name.strip(),
            "name_en": name.strip(),
            "description": "",
            "enabled": False,
            "nodes": [
                {"id": "n1", "type": "manual_trigger", "x": 60, "y": 140, "config": {"initial_input": ""}},
                {"id": "n2", "type": "llm_prompt", "x": 340, "y": 140, "config": dict(NODE_CATALOG["llm_prompt"]["defaults"])},
                {"id": "n3", "type": "notify_output", "x": 620, "y": 140, "config": {"title": name.strip()}},
            ],
            "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}],
        }
        self.flow_store.upsert_flow(new_fl)
        self._active_flow_id = new_fl["id"]
        self._load_flows_into_combo()

    def _save_current_flow(self):
        fl = self.flow_store.get_flow(self._active_flow_id)
        if not fl:
            return
        self._commit_inspector_to_node()
        nodes, edges = self.canvas.export_graph()
        fl_copy = copy.deepcopy(fl)
        fl_copy["nodes"] = nodes
        fl_copy["edges"] = edges
        fl_copy["enabled"] = self.auto_chk.isChecked()
        self.flow_store.upsert_flow(fl_copy)
        self.flow_log.append(i18n.pick(f"💾 '{fl_copy['name']}' kaydedildi ({len(nodes)} düğüm, {len(edges)} bağlantı).", f"💾 Saved '{fl_copy['name']}' ({len(nodes)} nodes, {len(edges)} edges)."))
        self._load_flows_into_combo()

    def _on_flow_enabled_toggled(self, checked: bool):
        fl = self.flow_store.get_flow(self._active_flow_id)
        if fl:
            fl["enabled"] = bool(checked)
            self.flow_store.upsert_flow(fl)

    def _delete_current_flow(self):
        if len(self.flow_store.flows) <= 1:
            return
        fl = self.flow_store.get_flow(self._active_flow_id)
        if not fl:
            return
        ans = QMessageBox.question(self, i18n.pick("Akışı Sil", "Delete Flow"), i18n.pick(f"'{fl['name']}' akışı silinsin mi?", f"Delete flow '{fl['name']}'?"))
        if ans == QMessageBox.StandardButton.Yes:
            self.flow_store.delete_flow(fl["id"])
            self._active_flow_id = ""
            self._load_flows_into_combo()

    def _clear_inspector(self):
        self._inspector_fields.clear()
        while self.insp_form.count():
            it = self.insp_form.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _commit_inspector_to_node(self):
        if not self._selected_node_id or not self._inspector_fields:
            return
        node_it = self.canvas.get_node_item(self._selected_node_id)
        if node_it is None:
            return
        cfg = dict(node_it.config)
        for k, w in self._inspector_fields.items():
            if isinstance(w, QTextEdit):
                cfg[k] = w.toPlainText()
            elif isinstance(w, QLineEdit):
                cfg[k] = w.text()
            elif isinstance(w, QSpinBox):
                cfg[k] = int(w.value())
            elif isinstance(w, QComboBox):
                cfg[k] = w.currentData()
        self.canvas.update_node_config(self._selected_node_id, cfg)

    @pyqtSlot(str)
    def _on_node_selected(self, node_id: str):
        self._commit_inspector_to_node()
        self._selected_node_id = node_id
        self._clear_inspector()
        node_it = self.canvas.get_node_item(node_id)
        if node_it is None:
            return
        meta = NODE_CATALOG.get(node_it.node_type, {})
        self.insp_title.setText(f"{node_it.display_title()}  ({{{{{node_id}}}}})")

        desc = QLabel(i18n.pick(meta.get("desc_tr", ""), meta.get("desc_en", "")))
        desc.setProperty("role", "model-meta")
        desc.setWordWrap(True)
        self.insp_form.addWidget(desc)

        cfg = dict(meta.get("defaults") or {})
        cfg.update(node_it.config or {})

        for k, val in cfg.items():
            # Eski kaydedilmiş akışlardaki sabit `source` alanını gizle (yerine küresel `urls` + `query` kullan)
            if k == "source" and node_it.node_type == "web_news":
                continue

            nice_labels = {
                "urls": i18n.pick("Takip Edilecek Site / RSS URL'leri (her satıra bir URL):", "Tracked Site / RSS URLs (one URL per line):"),
                "query": i18n.pick("Web Arama Sorgusu (opsiyonel):", "Web Search Query (optional):"),
                "limit": i18n.pick("Maksimum Öğe Sayısı:", "Max Items:"),
                "mode": i18n.pick("Arşiv Modu:", "Archive Mode:"),
                "query_or_url": i18n.pick("Arama Sorgusu veya Eski Site URL'si:", "Search Query or Historical Site URL:"),
                "year_from": i18n.pick("Başlangıç Yılı (örn. 2008):", "Start Year (e.g. 2008):"),
                "year_to": i18n.pick("Bitiş Yılı (örn. 2016):", "End Year (e.g. 2016):"),
            }
            lbl = QLabel(nice_labels.get(k, k.replace("_", " ").title() + ":"))
            lbl.setProperty("role", "model-meta")
            lbl.setWordWrap(True)
            self.insp_form.addWidget(lbl)

            if k == "urls":
                ed = QTextEdit(str(val or ""))
                ed.setFixedHeight(78)
                ed.setPlaceholderText(i18n.pick(
                    "Boş bırakılırsa 'Kaynaklarım' listesindeki siteler kullanılır.\nÖrn:\nhttps://news.ycombinator.com/rss\nhttps://github.com/ggerganov/llama.cpp/releases.atom\nhttps://herhangi-bir-site.com",
                    "Leave blank to use your saved 'My Sources' list.\ne.g.\nhttps://news.ycombinator.com/rss\nhttps://github.com/ggerganov/llama.cpp/releases.atom\nhttps://any-website.com",
                ))
                ed.textChanged.connect(self._commit_inspector_to_node)
                self.insp_form.addWidget(ed)
                self._inspector_fields[k] = ed

                u_bar = QHBoxLayout()
                u_bar.setSpacing(4)
                b_add_u = QPushButton(i18n.pick("+ URL Ekle", "+ Add URL"))
                b_add_u.setProperty("class", "mini-btn")
                b_add_u.clicked.connect(lambda _c=False, target=ed: self._quick_add_url_to_editor(target))
                u_bar.addWidget(b_add_u)

                b_mgr_u = QPushButton(i18n.pick("Kaynaklarım...", "My Sources..."))
                b_mgr_u.setProperty("class", "mini-btn")
                b_mgr_u.clicked.connect(lambda _c=False, target=ed: self._open_tracked_sources_dialog(target_edit=target))
                u_bar.addWidget(b_mgr_u)
                u_wrap = QWidget()
                u_wrap.setLayout(u_bar)
                self.insp_form.addWidget(u_wrap)
            elif k == "mode" and node_it.node_type == "internet_archive":
                cb = QComboBox()
                cb.addItem(i18n.pick("Internet Archive Koleksiyon Ara", "Search Internet Archive Collections"), "archive_search")
                cb.addItem(i18n.pick("Wayback Machine (Eski Site URL)", "Wayback Machine (Historical URL)"), "wayback_url")
                if (i_m := cb.findData(str(val))) >= 0:
                    cb.setCurrentIndex(i_m)
                cb.currentIndexChanged.connect(self._commit_inspector_to_node)
                self.insp_form.addWidget(cb)
                self._inspector_fields[k] = cb
            elif k in ("prompt", "system_prompt", "initial_input", "idea"):
                ed = QTextEdit(str(val or ""))
                ed.setFixedHeight(68 if k == "prompt" else 48)
                ed.textChanged.connect(self._commit_inspector_to_node)
                self.insp_form.addWidget(ed)
                self._inspector_fields[k] = ed
            elif isinstance(val, int) and not isinstance(val, bool):
                sp = QSpinBox()
                sp.setRange(1, 10000)
                sp.setValue(int(val))
                sp.valueChanged.connect(self._commit_inspector_to_node)
                self.insp_form.addWidget(sp)
                self._inspector_fields[k] = sp
            else:
                le = QLineEdit(str(val if val is not None else ""))
                le.textChanged.connect(self._commit_inspector_to_node)
                self.insp_form.addWidget(le)
                self._inspector_fields[k] = le

    def _quick_add_url_to_editor(self, target_edit: QTextEdit):
        url_txt, ok = QInputDialog.getText(
            self,
            i18n.pick("Takip Edilecek Site / Kaynak URL Ekle", "Add Tracked Site / Source URL"),
            i18n.pick(
                "Web sitesi, RSS/Atom, blog, forum, Reddit veya GitHub URL'si girin:",
                "Enter any website, RSS/Atom feed, blog, forum, Reddit, or GitHub URL:",
            ),
        )
        if not ok or not url_txt.strip():
            return
        parsed = _parse_source_urls(url_txt)
        if not parsed:
            return
        cur = _parse_source_urls(target_edit.toPlainText())
        for u in parsed:
            if u not in cur:
                cur.append(u)
        target_edit.setPlainText("\n".join(cur))
        # Kullanıcının global kayıtlı kaynaklarına da ekle
        saved = get_saved_tracked_sources(self.config)
        for u in parsed:
            if u not in saved:
                saved.append(u)
        save_tracked_sources(saved, self.config)

    def _open_tracked_sources_dialog(self, target_edit: QTextEdit = None):
        dlg = QDialog(self)
        dlg.setWindowTitle(i18n.pick("Takip Edilen Web Siteleri & Kaynaklar (Global)", "Tracked Websites & Sources (Global)"))
        dlg.resize(560, 420)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(8)

        info = QLabel(i18n.pick(
            "Haber siteleri, RSS/Atom akışları, bloglar, forumlar, Reddit (https://reddit.com/r/linux/.rss) veya GitHub sürümleri (https://github.com/sahip/repo/releases.atom) dahil takip etmek istediğiniz tüm adresleri ekleyin.\nAjan Studio akışları ve Telegram /haber komutu buradaki kaynakları kullanır.",
            "Add any websites you want to monitor — news sites, RSS/Atom feeds, blogs, forums, subreddits (https://reddit.com/r/linux/.rss), or GitHub releases (https://github.com/owner/repo/releases.atom).\nAgent Studio flows and Telegram /news automatically pull from this list.",
        ))
        info.setProperty("role", "model-meta")
        info.setWordWrap(True)
        lay.addWidget(info)

        add_row = QHBoxLayout()
        url_in = QLineEdit()
        url_in.setPlaceholderText("https://...")
        add_row.addWidget(url_in, 1)

        lst = QListWidget()
        for u in get_saved_tracked_sources(self.config):
            lst.addItem(u)

        def _do_add():
            parsed = _parse_source_urls(url_in.text())
            existing = {lst.item(i).text() for i in range(lst.count())}
            for u in parsed:
                if u not in existing:
                    lst.addItem(u)
                    existing.add(u)
            url_in.clear()

        url_in.returnPressed.connect(_do_add)
        b_add = QPushButton(i18n.pick("+ Ekle", "+ Add"))
        b_add.setProperty("class", "primary-btn")
        b_add.clicked.connect(_do_add)
        add_row.addWidget(b_add)
        lay.addLayout(add_row)
        lay.addWidget(lst, 1)

        act_row = QHBoxLayout()
        b_del = QPushButton(i18n.pick("Seçiliyi Sil", "Remove Selected"))
        b_del.setProperty("class", "mini-btn")
        b_del.setIcon(load_svg_icon("music_trash.svg", "#f87171", 13))
        b_del.clicked.connect(lambda: lst.takeItem(lst.currentRow()) if lst.currentRow() >= 0 else None)
        act_row.addWidget(b_del)
        act_row.addStretch()

        if target_edit is not None:
            b_apply = QPushButton(i18n.pick("Bu Düğüme Uygula", "Apply to This Node"))
            b_apply.setProperty("class", "mini-btn")
            def _apply_to_node():
                all_u = [lst.item(i).text() for i in range(lst.count())]
                save_tracked_sources(all_u, self.config)
                target_edit.setPlainText("\n".join(all_u))
                dlg.accept()
            b_apply.clicked.connect(_apply_to_node)
            act_row.addWidget(b_apply)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        act_row.addWidget(btns)
        lay.addLayout(act_row)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            all_u = [lst.item(i).text() for i in range(lst.count())]
            save_tracked_sources(all_u, self.config)

    def _run_active_flow(self, flow_override: dict = None, trigger_reason: str = "", reply_telegram_cid: str = ""):
        if self._flow_worker and self._flow_worker.isRunning():
            return
        self._commit_inspector_to_node()
        if flow_override is not None:
            flow = copy.deepcopy(flow_override)
        else:
            fl = self.flow_store.get_flow(self._active_flow_id) or {"id": "tmp", "name": "Akış"}
            nodes, edges = self.canvas.export_graph()
            flow = dict(fl, nodes=nodes, edges=edges)

        is_canvas_flow = (flow.get("id") == self._active_flow_id)
        if is_canvas_flow:
            self.canvas.reset_statuses()
        self.run_flow_btn.setEnabled(False)
        self.flow_log.clear()
        self.flow_log.append(f"▶ {flow.get('name', 'Akış')} başlatılıyor..." + (f" ({trigger_reason})" if trigger_reason else ""))

        self._flow_worker = FlowExecutionWorker(
            flow=flow,
            gateway=self.gateway,
            llm_engine=self.llm_engine,
            second_brain=self.second_brain,
            trigger_override=trigger_reason,
            parent=self,
        )
        if is_canvas_flow:
            self._flow_worker.node_started.connect(lambda nid: self.canvas.set_node_status(nid, "running"))
            self._flow_worker.node_finished.connect(self._on_flow_node_done)
        self._flow_worker.flow_finished.connect(
            lambda ok, txt, outs, tg_cid=reply_telegram_cid: self._on_flow_done(ok, txt, outs, tg_cid)
        )
        self._flow_worker.start()

    @pyqtSlot(str, bool, str)
    def _on_flow_node_done(self, nid: str, ok: bool, out: str):
        self.canvas.set_node_status(nid, "done" if ok else "error", out)
        ico = "✓" if ok else "✖"
        self.flow_log.append(f"{ico} [{nid}]: {out[:280]}")

    def _on_flow_done(self, ok: bool, final_txt: str, _outs: dict, tg_cid: str = ""):
        self.run_flow_btn.setEnabled(True)
        self.flow_log.append("\n" + ("✅ Akış tamamlandı!" if ok else f"⚠ Akış durduruldu: {final_txt}"))
        if tg_cid:
            tok = str(self.config.get("telegram_bot_token", "") or "").strip()
            if tok:
                send_telegram_message(tok, tg_cid, final_txt)

    @pyqtSlot(str, str)
    def _on_scheduled_flow_triggered(self, flow_id: str, reason: str):
        fl = self.flow_store.get_flow(flow_id)
        if fl:
            self._run_active_flow(flow_override=fl, trigger_reason=reason)

    # =====================================================================
    # SEKME 2: JARVİS CANLI SES & EKRAN ASİSTANI
    # =====================================================================
    def _build_jarvis_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 6)
        lay.setSpacing(10)

        top = QFrame()
        top.setProperty("class", "settings-group")
        tl = QVBoxLayout(top)
        tl.setSpacing(8)

        rd = self.voice_ctrl.check_readiness()
        st_txt = (
            f"🎙️ Mikrofon: {'✓ ' + rd['mic_tool'] if rd['mic_ok'] else '✖ yok'}   •   "
            f"🧠 Whisper: {'✓ ' + rd['whisper_engine'] if rd['whisper_ok'] else '⚠ kurulu değil'}   •   "
            f"🔊 TTS: {'✓ ' + rd['tts_engine'] if rd['tts_ok'] else '⚠ espeak-ng yok'}"
        )
        self.jarvis_hw_lbl = QLabel(st_txt)
        self.jarvis_hw_lbl.setProperty("role", "model-meta")
        self.jarvis_hw_lbl.setWordWrap(True)
        tl.addWidget(self.jarvis_hw_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.jarvis_listen_btn = QPushButton(i18n.tr("agents.btn_jarvis_listen", "Jarvis'i Dinle (Konuş)"))
        self.jarvis_listen_btn.setProperty("class", "primary-btn")
        self.jarvis_listen_btn.setIcon(load_svg_icon("ui_mic.svg", "#ffffff", 15))
        self.jarvis_listen_btn.clicked.connect(lambda: self.voice_ctrl.start_listening(max_seconds=9))
        btn_row.addWidget(self.jarvis_listen_btn)

        self.jarvis_stop_btn = QPushButton(i18n.pick("Durdur", "Stop"))
        self.jarvis_stop_btn.setProperty("class", "mini-btn")
        self.jarvis_stop_btn.setIcon(load_svg_icon("music_stop.svg", "#f87171", 13))
        self.jarvis_stop_btn.clicked.connect(self.voice_ctrl.stop_all)
        btn_row.addWidget(self.jarvis_stop_btn)

        self.jarvis_vision_btn = QPushButton(i18n.tr("agents.btn_screen_vision", "Ekranı Gör & Analiz Et").replace("&", "&&"))
        self.jarvis_vision_btn.setProperty("class", "mini-btn")
        self.jarvis_vision_btn.setIcon(load_svg_icon("photo_eye.svg", "#c084fc", 14))
        self.jarvis_vision_btn.clicked.connect(self._jarvis_capture_and_ask)
        btn_row.addWidget(self.jarvis_vision_btn)

        self.jarvis_loop_chk = QCheckBox(i18n.pick("Eller Serbest Sürekli Döngü", "Hands-Free Loop"))
        self.jarvis_loop_chk.toggled.connect(lambda c: setattr(self.voice_ctrl, "hands_free_loop", bool(c)))
        btn_row.addWidget(self.jarvis_loop_chk)

        self.jarvis_duck_chk = QCheckBox(i18n.pick("Müziği Otomatik Kıs (Ducking)", "Auto Duck Music"))
        self.jarvis_duck_chk.setChecked(True)
        self.jarvis_duck_chk.toggled.connect(lambda c: setattr(self.voice_ctrl, "audio_ducking", bool(c)))
        btn_row.addWidget(self.jarvis_duck_chk)
        btn_row.addStretch()
        tl.addLayout(btn_row)

        self.jarvis_status_lbl = QLabel(i18n.pick("Durum: Hazır", "Status: Ready"))
        self.jarvis_status_lbl.setProperty("role", "section-title")
        tl.addWidget(self.jarvis_status_lbl)
        lay.addWidget(top)

        self.jarvis_chat_log = QTextEdit()
        self.jarvis_chat_log.setReadOnly(True)
        self.jarvis_chat_log.setPlaceholderText(i18n.pick("Jarvis sesli ve görsel konuşma dökümü burada görünür...", "Jarvis voice and vision transcript appears here..."))
        lay.addWidget(self.jarvis_chat_log, 1)

        inp_row = QHBoxLayout()
        self.jarvis_text_in = QLineEdit()
        self.jarvis_text_in.setPlaceholderText(i18n.pick("Jarvis'e yazılı soru sor (Enter)...", "Type a question for Jarvis (Enter)..."))
        self.jarvis_text_in.returnPressed.connect(self._jarvis_send_text)
        inp_row.addWidget(self.jarvis_text_in, 1)

        b_j_send = QPushButton(i18n.pick("Sor & Sesli Yanıtla", "Ask & Speak").replace("&", "&&"))
        b_j_send.setProperty("class", "primary-btn")
        b_j_send.setIcon(load_svg_icon("ui_send.svg", "#ffffff", 13))
        b_j_send.clicked.connect(self._jarvis_send_text)
        inp_row.addWidget(b_j_send)
        lay.addLayout(inp_row)

        self.voice_ctrl.state_changed.connect(self._on_jarvis_state_changed)
        self.voice_ctrl.transcript_ready.connect(self._on_jarvis_transcript)
        return w

    @pyqtSlot(str, str)
    def _on_jarvis_state_changed(self, _st: str, msg: str):
        self.jarvis_status_lbl.setText(msg)

    @pyqtSlot(str)
    def _on_jarvis_transcript(self, text: str):
        self._ask_jarvis_llm(text)

    def _jarvis_send_text(self):
        q = self.jarvis_text_in.text().strip()
        if q:
            self.jarvis_text_in.clear()
            self._ask_jarvis_llm(q)

    def _jarvis_capture_and_ask(self):
        ok, fp, err = capture_screen_to_png()
        if not ok:
            self.jarvis_status_lbl.setText(f"⚠ {err}")
            return
        q = self.jarvis_text_in.text().strip() or i18n.pick("Ekranda ne görüyorsun? Varsa hata ve çözümü özetle.", "Describe what is on my screen and solve any error.")
        self._ask_jarvis_llm(q, image_path=fp)

    def _ask_jarvis_llm(self, prompt: str, image_path: str = ""):
        self.jarvis_chat_log.append(f"<b>Sen:</b> {prompt}" + (" <i>[Ekran Görüntüsü]</i>" if image_path else ""))
        self.jarvis_status_lbl.setText(i18n.pick("🧠 Jarvis düşünüyor...", "🧠 Jarvis is thinking..."))
        self._jarvis_worker = _SimpleLLMWorker(prompt, image_path=image_path, gateway=self.gateway, llm_engine=self.llm_engine, parent=self)
        self._jarvis_worker.done.connect(self._on_jarvis_llm_reply)
        self._jarvis_worker.start()

    @pyqtSlot(bool, str)
    def _on_jarvis_llm_reply(self, ok: bool, reply: str):
        self.jarvis_chat_log.append(f"<b>Jarvis:</b> {reply}\n")
        if ok:
            self.voice_ctrl.speak_reply(reply)
        else:
            self.jarvis_status_lbl.setText(f"⚠ {reply}")

    # =====================================================================
    # SEKME 3: İKİNCİ BEYİN (CANLI İZLENEN KLASÖRLER & HİBRİT RAG)
    # =====================================================================
    def _build_second_brain_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 6)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        b_add = QPushButton(i18n.tr("agents.btn_add_brain_folder", "Klasör Ekle (Obsidian / Notlar / Kod)"))
        b_add.setProperty("class", "primary-btn")
        b_add.setIcon(load_svg_icon("ui_plus.svg", "#ffffff", 13))
        b_add.clicked.connect(self._add_brain_folder)
        bar.addWidget(b_add)

        b_sync = QPushButton(i18n.pick("Şimdi Senkronize Et", "Sync Now"))
        b_sync.setProperty("class", "mini-btn")
        b_sync.setIcon(load_svg_icon("ui_refresh.svg", "#38bdf8", 13))
        b_sync.clicked.connect(self._sync_brain_folders)
        bar.addWidget(b_sync)

        b_rm = QPushButton(i18n.pick("Seçili Klasörü Kaldır", "Remove Selected"))
        b_rm.setProperty("class", "mini-btn")
        b_rm.setIcon(load_svg_icon("music_trash.svg", "#f87171", 13))
        b_rm.clicked.connect(self._remove_brain_folder)
        bar.addWidget(b_rm)
        bar.addStretch()

        self.brain_stats_lbl = QLabel("")
        self.brain_stats_lbl.setProperty("role", "model-meta")
        bar.addWidget(self.brain_stats_lbl)
        lay.addLayout(bar)

        self.brain_folder_list = QListWidget()
        self.brain_folder_list.setMaximumHeight(130)
        lay.addWidget(self.brain_folder_list)

        s_row = QHBoxLayout()
        self.brain_search_in = QLineEdit()
        self.brain_search_in.setPlaceholderText(i18n.pick("İkinci Beyin'de hibrit arama yap (FTS5 + Türkçe ek uyumlu 3-gram)...", "Hybrid search across your Second Brain notes..."))
        self.brain_search_in.returnPressed.connect(self._search_second_brain)
        s_row.addWidget(self.brain_search_in, 1)

        b_q = QPushButton(i18n.pick("Ara", "Search"))
        b_q.setProperty("class", "mini-btn")
        b_q.setIcon(load_svg_icon("ui_search.svg", "#cbd5e1", 13))
        b_q.clicked.connect(self._search_second_brain)
        s_row.addWidget(b_q)
        lay.addLayout(s_row)

        self.brain_results = QTextEdit()
        self.brain_results.setReadOnly(True)
        lay.addWidget(self.brain_results, 1)

        self._refresh_brain_ui()
        return w

    def _refresh_brain_ui(self):
        self.brain_folder_list.clear()
        for f in self.second_brain.watched_folders:
            self.brain_folder_list.addItem(f)
        rows, tot_ch = self.second_brain.rag.get_summary()
        self.brain_stats_lbl.setText(i18n.pick(f"{len(rows)} belge • {tot_ch} bilgi parçası", f"{len(rows)} docs • {tot_ch} chunks"))

    def _add_brain_folder(self):
        d = QFileDialog.getExistingDirectory(self, i18n.pick("İkinci Beyin Klasörü Seç", "Select Second Brain Folder"), os.path.expanduser("~"))
        if d:
            res = self.second_brain.add_folder(d)
            self._refresh_brain_ui()
            if res.get("ok"):
                self.brain_results.setPlainText(i18n.pick(
                    f"✓ Klasör eklendi ve tarandı: {res['updated_files']} dosya, {res['updated_chunks']} parça indekslendi.",
                    f"✓ Folder added and synced: {res['updated_files']} files, {res['updated_chunks']} chunks indexed.",
                ))

    def _sync_brain_folders(self):
        res = self.second_brain.sync_watched_folders()
        self._refresh_brain_ui()
        self.brain_results.setPlainText(i18n.pick(
            f"✓ Senkronizasyon tamamlandı: {res['updated_files']} yeni/güncel dosya ({res['total_files']} toplam belge).",
            f"✓ Sync finished: {res['updated_files']} updated files ({res['total_files']} total docs).",
        ))

    def _remove_brain_folder(self):
        it = self.brain_folder_list.currentItem()
        if it and self.second_brain.remove_folder(it.text()):
            self._refresh_brain_ui()

    def _search_second_brain(self):
        q = self.brain_search_in.text().strip()
        if not q:
            return
        hits = self.second_brain.hybrid_query(q, top_k=6)
        if not hits:
            self.brain_results.setPlainText(i18n.pick("Eşleşen kayıt bulunamadı.", "No matching records found."))
            return
        out = [f"### [{fn} — Parça #{idx}]\n{txt}\n" for fn, idx, txt in hits]
        self.brain_results.setPlainText("\n".join(out))

    # =====================================================================
    # SEKME 4: TELEGRAM UZAKTAN JARVİS KÖPRÜSÜ & YÖNETMEN HATTI
    # =====================================================================
    def _build_telegram_director_tab(self) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(6, 10, 6, 6)
        row.setSpacing(10)

        # Sol Kart: Telegram Kişisel Köprü
        tg_box = QFrame()
        tg_box.setProperty("class", "settings-group")
        tl = QVBoxLayout(tg_box)
        tl.setSpacing(8)

        tg_t = QLabel(i18n.tr("agents.tg_title", "Telegram Uzaktan Jarvis Köprüsü"))
        tg_t.setProperty("role", "section-title")
        tl.addWidget(tg_t)

        tg_d = QLabel(i18n.pick(
            "BotFather'dan aldığınız kişisel bot token'ı girin. Yalnızca izinli Chat ID'lerinize yanıt verir; dışarıdayken telefonunuzdan evdeki yerel LLM'e bağlanabilirsiniz.",
            "Enter your BotFather token. Responds strictly to your allowed Chat IDs so you can chat with your local GPU from your phone.",
        ))
        tg_d.setProperty("role", "model-meta")
        tg_d.setWordWrap(True)
        tl.addWidget(tg_d)

        fm = QFormLayout()
        self.tg_token_edit = QLineEdit(str(self.config.get("telegram_bot_token", "") or ""))
        self.tg_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.tg_token_edit.setPlaceholderText("123456789:AAH...")
        fm.addRow("Bot Token:", self.tg_token_edit)

        self.tg_chat_edit = QLineEdit(str(self.config.get("telegram_chat_id", "") or ""))
        self.tg_chat_edit.setPlaceholderText(i18n.pick("Örn: 123456789 (virgülle birden fazla)", "e.g. 123456789 (comma-separated)"))
        fm.addRow(i18n.pick("İzinli Chat ID:", "Allowed Chat ID:"), self.tg_chat_edit)
        tl.addLayout(fm)

        tg_btns = QHBoxLayout()
        b_tg_test = QPushButton(i18n.pick("Test Et & ID Bul", "Test & Find ID").replace("&", "&&"))
        b_tg_test.setProperty("class", "mini-btn")
        b_tg_test.setIcon(load_svg_icon("ui_check.svg", "#38bdf8", 13))
        b_tg_test.clicked.connect(self._test_telegram_clicked)
        tg_btns.addWidget(b_tg_test)

        self.tg_start_btn = QPushButton(i18n.tr("agents.btn_tg_start", "Köprüyü Başlat"))
        self.tg_start_btn.setProperty("class", "primary-btn")
        self.tg_start_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
        self.tg_start_btn.clicked.connect(self._toggle_telegram_bridge)
        tg_btns.addWidget(self.tg_start_btn)
        tl.addLayout(tg_btns)

        self.tg_log = QTextEdit()
        self.tg_log.setReadOnly(True)
        self.tg_log.setPlaceholderText(i18n.pick("Telegram mesaj ve komut logları (/durum, /haber, /akis)...", "Telegram bridge logs (/durum, /haber, /akis)..."))
        tl.addWidget(self.tg_log, 1)
        row.addWidget(tg_box, 1)

        # Sağ Kart: Tek Tıkla AI Yönetmen (Senaryo & Müzik/Görsel Köprüsü)
        dir_box = QFrame()
        dir_box.setProperty("class", "settings-group")
        dl = QVBoxLayout(dir_box)
        dl.setSpacing(8)

        dir_t = QLabel(i18n.tr("agents.dir_title", "AI Klip & Kısa Film Yönetmeni"))
        dir_t.setProperty("role", "section-title")
        dl.addWidget(dir_t)

        self.dir_idea_in = QTextEdit()
        self.dir_idea_in.setFixedHeight(74)
        self.dir_idea_in.setPlaceholderText(i18n.pick("Klip veya kısa film fikrinizi yazın (örn: Yağmurlu neon İstanbul'da yalnız bir gezgin)...", "Describe your music video or short film idea..."))
        dl.addWidget(self.dir_idea_in)

        d_opts = QHBoxLayout()
        self.dir_scenes_spin = QSpinBox()
        self.dir_scenes_spin.setRange(2, 8)
        self.dir_scenes_spin.setValue(4)
        self.dir_scenes_spin.setSuffix(i18n.pick(" sahne", " scenes"))
        d_opts.addWidget(self.dir_scenes_spin)

        self.dir_style_combo = QComboBox()
        for st_n in ("Cinematic", "Cyberpunk", "Anime", "Dark Fantasy", "Sci-Fi Space", "Photorealistic"):
            self.dir_style_combo.addItem(st_n, st_n)
        d_opts.addWidget(self.dir_style_combo, 1)

        self.dir_plan_btn = QPushButton(i18n.tr("agents.btn_dir_plan", "Senaryo & Plan Üret").replace("&", "&&"))
        self.dir_plan_btn.setProperty("class", "primary-btn")
        self.dir_plan_btn.setIcon(load_svg_icon("music_sparkles.svg", "#ffffff", 13))
        self.dir_plan_btn.clicked.connect(self._run_director_plan)
        d_opts.addWidget(self.dir_plan_btn)
        dl.addLayout(d_opts)

        self.dir_output = QTextEdit()
        self.dir_output.setReadOnly(True)
        dl.addWidget(self.dir_output, 1)

        d_act = QHBoxLayout()
        self.dir_to_music_btn = QPushButton(i18n.pick("Müzik Studio'ya Aktar", "Send to Music Studio"))
        self.dir_to_music_btn.setProperty("class", "mini-btn")
        self.dir_to_music_btn.setIcon(load_svg_icon("music.svg", "#38bdf8", 13))
        self.dir_to_music_btn.setEnabled(False)
        self.dir_to_music_btn.clicked.connect(self._send_plan_to_music)
        d_act.addWidget(self.dir_to_music_btn)

        self.dir_to_photo_btn = QPushButton(i18n.pick("1. Sahneyi Görsel Studio'ya Aktar", "Send Scene 1 to Photo Studio"))
        self.dir_to_photo_btn.setProperty("class", "mini-btn")
        self.dir_to_photo_btn.setIcon(load_svg_icon("photo.svg", "#c084fc", 13))
        self.dir_to_photo_btn.setEnabled(False)
        self.dir_to_photo_btn.clicked.connect(self._send_plan_to_photo)
        d_act.addWidget(self.dir_to_photo_btn)
        dl.addLayout(d_act)

        row.addWidget(dir_box, 1)
        return w

    def _test_telegram_clicked(self):
        tok = self.tg_token_edit.text().strip()
        self.config.set("telegram_bot_token", tok)
        ok, msg, chats = test_telegram_bot(tok)
        self.tg_log.append(("✓ " if ok else "⚠ ") + msg)
        if chats:
            ids = ", ".join(c["chat_id"] for c in chats)
            self.tg_log.append(f"Bulunan Chat ID'ler: {ids}")
            if not self.tg_chat_edit.text().strip():
                self.tg_chat_edit.setText(chats[0]["chat_id"])
                self.config.set("telegram_chat_id", chats[0]["chat_id"])

    def _toggle_telegram_bridge(self):
        if self._tg_worker and self._tg_worker.isRunning():
            self._tg_worker.requestInterruption()
            self.tg_start_btn.setText(i18n.tr("agents.btn_tg_start", "Köprüyü Başlat"))
            return
        tok = self.tg_token_edit.text().strip()
        cids = [x.strip() for x in self.tg_chat_edit.text().split(",") if x.strip()]
        if not tok:
            QMessageBox.information(self, "Telegram", i18n.pick("Lütfen önce Bot Token girin.", "Please enter a Bot Token first."))
            return
        self.config.set("telegram_bot_token", tok)
        self.config.set("telegram_chat_id", ", ".join(cids))
        self._tg_worker = TelegramBridgeWorker(tok, cids, gateway=self.gateway, llm_engine=self.llm_engine, parent=self)
        self._tg_worker.log_received.connect(self.tg_log.append)
        self._tg_worker.flow_run_requested.connect(self._on_telegram_flow_request)
        self._tg_worker.finished.connect(lambda: self.tg_start_btn.setText(i18n.tr("agents.btn_tg_start", "Köprüyü Başlat")))
        self._tg_worker.start()
        self.tg_start_btn.setText(i18n.pick("Köprüyü Durdur", "Stop Bridge"))

    @pyqtSlot(str, str)
    def _on_telegram_flow_request(self, target_name: str, chat_id: str):
        low = target_name.lower()
        match = next(
            (f for f in self.flow_store.flows if low in f.get("name", "").lower() or low == f.get("id", "").lower()),
            None,
        )
        if not match:
            send_telegram_message(self.tg_token_edit.text().strip(), chat_id, f"⚠ '{target_name}' adında akış bulunamadı.")
            return
        self._run_active_flow(flow_override=match, trigger_reason=f"Telegram ({chat_id})", reply_telegram_cid=chat_id)

    def _run_director_plan(self):
        idea = self.dir_idea_in.toPlainText().strip()
        if not idea:
            return
        self.dir_plan_btn.setEnabled(False)
        self.dir_output.setPlainText(i18n.pick("🎬 Yönetmen sahne planını hazırlıyor...", "🎬 Planning storyboard scenes..."))
        self._dir_worker = _DirectorPlanWorker(
            idea, self.dir_scenes_spin.value(), str(self.dir_style_combo.currentData() or "Cinematic"),
            gateway=self.gateway, llm_engine=self.llm_engine, parent=self,
        )
        self._dir_worker.done.connect(self._on_director_plan_ready)
        self._dir_worker.start()

    @pyqtSlot(dict)
    def _on_director_plan_ready(self, plan: dict):
        self.dir_plan_btn.setEnabled(True)
        self._last_director_plan = plan
        lines = [f"🎬 {plan.get('title', '')}", f"🎵 Müzik: {plan.get('music_prompt', '')}", ""]
        for sc in (plan.get("scenes") or []):
            lines.append(f"Sahne {sc['idx']} ({sc.get('duration_sec', 4)}s)")
            if sc.get("narration"):
                lines.append(f"  Dış Ses: {sc['narration']}")
            lines.append(f"  Görsel : {sc.get('image_prompt', '')}")
            lines.append(f"  Kamera : {sc.get('motion_prompt', '')}")
            lines.append("")
        self.dir_output.setPlainText("\n".join(lines))
        self.dir_to_music_btn.setEnabled(bool(plan.get("music_prompt")))
        self.dir_to_photo_btn.setEnabled(bool(plan.get("scenes")))

    def _send_plan_to_music(self):
        if self._last_director_plan and self._last_director_plan.get("music_prompt"):
            self.send_to_music_studio.emit(self._last_director_plan["music_prompt"])

    def _send_plan_to_photo(self):
        if self._last_director_plan and self._last_director_plan.get("scenes"):
            self.send_to_photo_studio.emit(self._last_director_plan["scenes"][0].get("image_prompt", ""))

    def shutdown(self):
        self.scheduler.stop()
        self.voice_ctrl.stop_all()
        if self._tg_worker and self._tg_worker.isRunning():
            self._tg_worker.requestInterruption()
            self._tg_worker.wait(1500)

    def retranslate_ui(self):
        self.page_title.setText(i18n.tr("agents.title", "Ajan Studio — Görsel Akışlar & Jarvis"))
        self.overlay_btn.setText(i18n.tr("agents.open_jarvis_bar", "Jarvis Çubuğu (Ctrl+Shift+Space)"))
        self.tabs.setTabText(0, i18n.tr("agents.tab_flows", "Akış Stüdyosu").replace("&", "&&"))
        self.tabs.setTabText(1, i18n.tr("agents.tab_jarvis", "Jarvis Ses & Ekran").replace("&", "&&"))
        self.tabs.setTabText(2, i18n.tr("agents.tab_brain", "İkinci Beyin (RAG)").replace("&", "&&"))
        self.tabs.setTabText(3, i18n.tr("agents.tab_bridges", "Telegram & Yönetmen").replace("&", "&&"))
        self.new_flow_btn.setText(i18n.tr("agents.btn_new_flow", "Yeni Akış"))
        self.save_flow_btn.setText(i18n.tr("agents.btn_save_flow", "Kaydet"))
        self.auto_chk.setText(i18n.tr("agents.chk_auto_bg", "Arka Planda Otomatik"))
        self.run_flow_btn.setText(i18n.tr("agents.btn_run_flow", "Akışı Çalıştır"))
        self.jarvis_listen_btn.setText(i18n.tr("agents.btn_jarvis_listen", "Jarvis'i Dinle (Konuş)"))
        self.jarvis_vision_btn.setText(i18n.tr("agents.btn_screen_vision", "Ekranı Gör & Analiz Et").replace("&", "&&"))
