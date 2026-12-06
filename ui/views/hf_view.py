from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QLabel,
    QScrollArea, QFrame, QPushButton, QLineEdit, QComboBox, QInputDialog, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
from core.config_manager import ConfigManager
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon
from core.hf import (
    HF_CATEGORY_TABS, HF_SUBTABS, HF_QUICK_FILTERS, HF_SORT_OPTIONS,
    HFSearchWorker, HFDownloadManager
)
from core.hf.smart_helper import parse_hf_direct_repo
from ui.widgets.hf import HFModelCard, HFModelDetailDrawer, HFDownloadCard, HFAuthDialog


class HuggingFaceView(QWidget):
    """
    Tarayıcı benzeri çift kademeli Hugging Face Model Keşif + Sağ Kayar Quant/README Çekmecesi + 6x İndirme Yöneticisi.
    Üst sekmeler: Dil Modelleri (LLM) | Görsel Modeller | Müzik Modeller | Video Modeller | İndirmeler (N)
    """
    download_completed = pyqtSignal(dict)
    open_model_requested = pyqtSignal(str, str)  # (category, model_file_path)
    DRAWER_WIDTH = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HuggingFaceView")
        self.config = ConfigManager()
        self.dl_mgr = HFDownloadManager(self)
        self.dl_mgr.task_added.connect(self._on_dl_added)
        self.dl_mgr.task_updated.connect(self._on_dl_updated)
        self.dl_mgr.task_removed.connect(self._on_dl_removed)
        self.dl_mgr.download_completed.connect(self.download_completed.emit)
        self.dl_mgr.active_count_changed.connect(self._update_downloads_tab_badge)

        self._subtab_widgets = {}     # cat -> QTabWidget
        self._list_layouts = {}       # (cat, sub) -> (QVBoxLayout, QLabel status)
        self._cache = {}              # (cat, sub, q, sort) -> list[dict]
        self._active_workers = {}     # (cat, sub) -> HFSearchWorker
        self._req_counter = 0
        self._latest_req = {}         # (cat, sub) -> req_key
        self._selected_repo_id = ""
        self._drawer_open = False
        self._drawer_anim = None
        self._dl_cards = {}           # task_id -> HFDownloadCard
        self._initial_loaded = False
        self._quick_filter_btns = {}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(450)
        self._search_timer.timeout.connect(lambda: self._trigger_current_search(force=False))

        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()
        self.retranslate_ui()
        self._populate_saved_downloads()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # ---- Üst Arama, Sıralama ve HF Token Çubuğu ----
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self.title_lbl = QLabel("Hugging Face Model Keşfi")
        self.title_lbl.setProperty("role", "page-title")
        top_bar.addWidget(self.title_lbl)
        top_bar.addStretch()

        self.search_edit = QLineEdit()
        self.search_edit.setFixedWidth(260)
        self.search_edit.setPlaceholderText("Aktif sekmede model ara (Enter)...")
        self.search_edit.returnPressed.connect(lambda: (self._search_timer.stop(), self._trigger_current_search(force=True)))
        self.search_edit.textChanged.connect(self._on_search_text_changed)
        top_bar.addWidget(self.search_edit)

        self.search_btn = QPushButton("Ara")
        self.search_btn.setIcon(load_svg_icon("ui_search.svg", "#ffffff", 14))
        self.search_btn.setProperty("class", "primary-btn")
        self.search_btn.clicked.connect(lambda: self._trigger_current_search(force=True))
        top_bar.addWidget(self.search_btn)

        self.sort_combo = QComboBox()
        for key, label in HF_SORT_OPTIONS:
            self.sort_combo.addItem(label, key)
        self.sort_combo.currentIndexChanged.connect(lambda: self._trigger_current_search(force=False))
        top_bar.addWidget(self.sort_combo)

        self.token_btn = QPushButton()
        self.token_btn.setIcon(load_svg_icon("ui_key.svg", "#f59e0b", 14))
        self._refresh_token_btn_label()
        self.token_btn.clicked.connect(self._edit_hf_token)
        top_bar.addWidget(self.token_btn)

        self.refresh_btn = QPushButton("Yenile")
        self.refresh_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 14))
        self.refresh_btn.clicked.connect(lambda: self._trigger_current_search(force=True))
        top_bar.addWidget(self.refresh_btn)
        root.addLayout(top_bar)

        # ---- Ana Gövde: Sol Tarayıcı Sekmeleri + Sağ Kayar Detay/Quant Çekmecesi ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)

        self.main_tabs = QTabWidget()
        self.main_tabs.setProperty("class", "browser-tabs")

        for cat_id, cat_title in HF_CATEGORY_TABS:
            self.main_tabs.addTab(self._build_category_page(cat_id), cat_title)

        # 5. Üst Sekme: İndirmeler (4x Çoklu İndirme Yöneticisi)
        self.downloads_tab_idx = self.main_tabs.addTab(self._build_downloads_page(), "İndirmeler (0)")
        self.main_tabs.currentChanged.connect(self._on_main_tab_changed)
        body.addWidget(self.main_tabs, 1)

        # Sağdan kayarak açılan Model Kartı + Quant & Dosya Çekmecesi
        self.drawer = HFModelDetailDrawer(parent=self)
        self.drawer.setMinimumWidth(0)
        self.drawer.setMaximumWidth(0)
        self.drawer.setVisible(False)
        self.drawer.close_requested.connect(self.close_drawer)
        self.drawer.download_requested.connect(self._on_download_requested)
        self.drawer.companion_download_requested.connect(self._on_companion_download_requested)
        self.drawer.companion_linked_locally.connect(self._on_companion_linked_locally)
        self.drawer.token_settings_requested.connect(self._edit_hf_token)
        body.addWidget(self.drawer)

        root.addLayout(body, 1)

    def _build_category_page(self, cat_id: str) -> QWidget:
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(8, 8, 8, 8)
        vl.setSpacing(8)

        # Hızlı filtre çipleri (Kategoriye özel — sıfır sızıntı)
        pill_row = QHBoxLayout()
        pill_row.setSpacing(5)
        for kw in HF_QUICK_FILTERS.get(cat_id, []):
            btn = QPushButton(kw)
            btn.setProperty("class", "quick-filter-pill")
            btn.clicked.connect(lambda _c, k=kw: self._apply_quick_filter(k))
            if kw == "Tümü":
                self._quick_filter_btns[cat_id] = btn
            pill_row.addWidget(btn)
        pill_row.addStretch()
        vl.addLayout(pill_row)

        # Kategori içi tarayıcı benzeri alt format sekmeleri
        sub_tabs = QTabWidget()
        sub_tabs.setProperty("class", "sub-browser-tabs")
        for sub_id, sub_title in HF_SUBTABS[cat_id]:
            sub_tabs.addTab(self._build_subtab_list(cat_id, sub_id), sub_title)
        sub_tabs.currentChanged.connect(lambda _i, c=cat_id: self._on_subtab_changed(c))
        self._subtab_widgets[cat_id] = sub_tabs
        vl.addWidget(sub_tabs, 1)
        return page

    def _build_subtab_list(self, cat_id: str, sub_id: str) -> QWidget:
        container = QWidget()
        container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        vl = QVBoxLayout(container)
        vl.setContentsMargins(8, 8, 8, 8)
        vl.setSpacing(8)
        vl.setAlignment(Qt.AlignmentFlag.AlignTop)

        status_lbl = QLabel("Modeller yükleniyor...")
        status_lbl.setProperty("role", "model-meta")
        vl.addWidget(status_lbl)

        cards_layout = QVBoxLayout()
        cards_layout.setSpacing(6)
        cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        vl.addLayout(cards_layout)

        self._list_layouts[(cat_id, sub_id)] = (cards_layout, status_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)
        return scroll

    def _build_downloads_page(self) -> QWidget:
        page = QWidget()
        vl = QVBoxLayout(page)
        vl.setContentsMargins(10, 10, 10, 10)
        vl.setSpacing(8)

        bar = QHBoxLayout()
        self.dl_summary_lbl = QLabel("Aktif 4x indirme yok")
        self.dl_summary_lbl.setProperty("role", "section-title")
        bar.addWidget(self.dl_summary_lbl, 1)

        self.clear_done_btn = QPushButton("Tamamlananları Temizle")
        self.clear_done_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.clear_done_btn.clicked.connect(self.dl_mgr.clear_finished)
        bar.addWidget(self.clear_done_btn)
        vl.addLayout(bar)

        container = QWidget()
        container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.dl_list_layout = QVBoxLayout(container)
        self.dl_list_layout.setContentsMargins(0, 0, 0, 0)
        self.dl_list_layout.setSpacing(8)
        self.dl_list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.dl_empty_lbl = QLabel(
            "Henüz indirme kuyruğunda model yok.\n"
            "Üst sekmelerden bir model seçip sağda açılan listeden istediğiniz quant dosyasını '⬇ İndir (4x)' ile başlatabilirsiniz."
        )
        self.dl_empty_lbl.setProperty("role", "muted")
        self.dl_empty_lbl.setWordWrap(True)
        self.dl_list_layout.addWidget(self.dl_empty_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)
        vl.addWidget(scroll, 1)
        return page

    # ---- Sayfa Açılışı & Sekme Geçişleri ----
    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("hf.title", "Hugging Face Model Keşfi"))
        self.search_edit.setPlaceholderText(i18n.tr("hf.search_placeholder", "Aktif sekmede model ara (Enter)..."))
        self.search_btn.setText(i18n.tr("hf.search_btn", "Ara"))
        self.refresh_btn.setText(i18n.tr("hf.refresh", "Yenile"))
        self._refresh_token_btn_label()
        self.clear_done_btn.setText(i18n.tr("hf.clear_done", "Tamamlananları Temizle"))
        self.dl_empty_lbl.setText(i18n.tr("hf.dl_empty", self.dl_empty_lbl.text()))
        tab_keys = ["hf.tab_llm", "hf.tab_photo", "hf.tab_music", "hf.tab_video"]
        for i, k in enumerate(tab_keys):
            if i < self.main_tabs.count():
                self.main_tabs.setTabText(i, i18n.tr(k, HF_CATEGORY_TABS[i][1]))
        sort_keys = [("trendingScore", "hf.sort_trending"), ("downloads", "hf.sort_downloads"), ("likes", "hf.sort_likes"), ("lastModified", "hf.sort_newest")]
        self.sort_combo.blockSignals(True)
        for i, (_, sk) in enumerate(sort_keys):
            if i < self.sort_combo.count():
                self.sort_combo.setItemText(i, i18n.tr(sk, self.sort_combo.itemText(i)))
        self.sort_combo.blockSignals(False)
        self._update_downloads_tab_badge(self.dl_mgr.active_count())
        sub_en = {
            "gguf": "GGUF Main Models", "onnx_st": "ONNX & SafeTensors",
            "cortiq": "Cortiq (.cmf)", "lora_vae": "LoRA & VAE / Add-ons"
        }
        for cid, stw in self._subtab_widgets.items():
            for si, (sid, str_tr) in enumerate(HF_SUBTABS[cid]):
                lbl_s = ("GGUF" if (cid == "llm" and sid == "gguf") else ("SafeTensors / ONNX" if (cid == "llm" and sid == "onnx_st") else sub_en.get(sid, str_tr)))
                stw.setTabText(si, i18n.pick(str_tr, lbl_s))
        for cid, btn in self._quick_filter_btns.items():
            btn.setText(i18n.pick("Tümü", "All"))
        if hasattr(self, "drawer") and hasattr(self.drawer, "retranslate_ui"):
            self.drawer.retranslate_ui()
        # Görünür listedeki kartları da yeni dile çevir
        c_now, s_now = self._active_cat_and_sub()
        if c_now and s_now:
            ck = (c_now, s_now, self.search_edit.text().strip().lower(), self.sort_combo.currentData() or "trendingScore")
            if ck in self._cache:
                self._render_search_results(c_now, s_now, self._cache[ck], "")

    def ensure_loaded(self):
        if not self._initial_loaded:
            self._initial_loaded = True
            self._trigger_current_search(force=False)

    def _active_cat_and_sub(self) -> tuple:
        m_idx = self.main_tabs.currentIndex()
        if m_idx < 0 or m_idx >= len(HF_CATEGORY_TABS):
            return "", ""
        cat_id = HF_CATEGORY_TABS[m_idx][0]
        sub_tabs = self._subtab_widgets.get(cat_id)
        s_idx = sub_tabs.currentIndex() if sub_tabs else 0
        sub_id = HF_SUBTABS[cat_id][s_idx][0] if 0 <= s_idx < len(HF_SUBTABS[cat_id]) else HF_SUBTABS[cat_id][0][0]
        return cat_id, sub_id

    def _on_main_tab_changed(self, idx: int):
        if idx == self.downloads_tab_idx:
            self.close_drawer()
            return
        self._trigger_current_search(force=False)

    def _on_subtab_changed(self, cat_id: str):
        cur_cat, _ = self._active_cat_and_sub()
        if cur_cat == cat_id:
            self._trigger_current_search(force=False)

    def _on_search_text_changed(self, _txt: str):
        if self.main_tabs.currentIndex() == self.downloads_tab_idx:
            return
        self._search_timer.start()

    def _apply_quick_filter(self, kw: str):
        self._search_timer.stop()
        self.search_edit.blockSignals(True)
        self.search_edit.setText("" if kw in ("Tümü", "All") else kw)
        self.search_edit.blockSignals(False)
        self._trigger_current_search(force=False)

    def _trigger_current_search(self, force: bool = False):
        cat_id, sub_id = self._active_cat_and_sub()
        if not cat_id or not sub_id:
            return
        q = self.search_edit.text().strip()

        # Doğrudan HF URL'si (https://huggingface.co/owner/repo) veya 'owner/repo' yapıştırıldıysa direkt çekmeceyi aç!
        direct_repo = parse_hf_direct_repo(q)
        if direct_repo and force:
            author, name = direct_repo.split("/", 1)
            direct_item = {
                "id": direct_repo,
                "author": author,
                "name": name,
                "category": cat_id,
                "subtab": sub_id,
                "pipeline_tag": "",
                "downloads": 0,
                "likes": 0,
                "last_modified": "",
                "gated": False,
                "tags": [],
                "formats": {},
            }
            self.open_drawer_for_repo(direct_item)
            return

        sort_by = self.sort_combo.currentData() or "trendingScore"
        cache_key = (cat_id, sub_id, q.lower(), sort_by)

        if not force and cache_key in self._cache:
            self._render_search_results(cat_id, sub_id, self._cache[cache_key], "")
            return

        cards_layout, status_lbl = self._list_layouts[(cat_id, sub_id)]
        status_lbl.setText(i18n.pick(f"⏳ Hugging Face taranıyor ({cat_id.upper()} / {sub_id})...", f"⏳ Searching Hugging Face ({cat_id.upper()} / {sub_id})..."))
        self._clear_layout(cards_layout)

        self._req_counter += 1
        req_key = f"r_{self._req_counter}"
        self._latest_req[(cat_id, sub_id)] = req_key

        w = HFSearchWorker(cat_id, sub_id, q, sort_by, req_key, parent=self)
        w.results_ready.connect(self._on_search_ready, Qt.ConnectionType.QueuedConnection)
        self._active_workers[(cat_id, sub_id)] = w
        w.start()

    @pyqtSlot(str, str, str, list, str)
    def _on_search_ready(self, cat_id: str, sub_id: str, req_key: str, items: list, err: str):
        if self._latest_req.get((cat_id, sub_id)) != req_key:
            return
        q = self.search_edit.text().strip().lower()
        sort_by = self.sort_combo.currentData() or "trendingScore"
        if not err:
            self._cache[(cat_id, sub_id, q, sort_by)] = items
        self._render_search_results(cat_id, sub_id, items, err)

    def _render_search_results(self, cat_id: str, sub_id: str, items: list, err: str):
        cards_layout, status_lbl = self._list_layouts[(cat_id, sub_id)]
        self._clear_layout(cards_layout)

        if err:
            status_lbl.setText(f"⚠ Arama hatası: {err}")
            return
        if not items:
            status_lbl.setText(i18n.pick("Bu kategori ve format sekmesinde eşleşen model bulunamadı.", "No matching models found in this category and format tab."))
            return

        sub_name = dict(HF_SUBTABS[cat_id]).get(sub_id, sub_id)
        status_lbl.setText(i18n.pick(f"{len(items)} model listelendi ({sub_name}) — Quant ve dosyaları görmek için bir karta tıklayın.", f"{len(items)} models listed ({sub_name}) — Click any card to view quants & files."))
        for it in items:
            card = HFModelCard(it, self.open_drawer_for_repo, is_selected=(it["id"] == self._selected_repo_id))
            cards_layout.addWidget(card)

    # ---- Sağ Kayar Detay / Quant Çekmecesi Animasyonu ----
    def _animate_drawer(self, target_width: int, hide_on_end: bool = False):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        if target_width > 0:
            self.drawer.setVisible(True)
        cur_w = self.drawer.width() if self.drawer.isVisible() else 0

        a1 = QPropertyAnimation(self.drawer, b"minimumWidth")
        a1.setDuration(220); a1.setStartValue(cur_w); a1.setEndValue(target_width); a1.setEasingCurve(QEasingCurve.Type.OutCubic)
        a2 = QPropertyAnimation(self.drawer, b"maximumWidth")
        a2.setDuration(220); a2.setStartValue(cur_w); a2.setEndValue(target_width); a2.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp = QParallelAnimationGroup(self)
        grp.addAnimation(a1); grp.addAnimation(a2)
        if hide_on_end:
            grp.finished.connect(lambda: self.drawer.setVisible(False))
        self._drawer_anim = grp
        grp.start()

    def open_drawer_for_repo(self, item: dict):
        self._selected_repo_id = item["id"]
        self.drawer.load_repo(item)
        if not self._drawer_open:
            self._drawer_open = True
            self._animate_drawer(self.DRAWER_WIDTH, hide_on_end=False)

    def close_drawer(self):
        if self._drawer_open:
            self._drawer_open = False
            self._selected_repo_id = ""
            self._animate_drawer(0, hide_on_end=True)

    # ---- HF Token & Hesap ----
    def _refresh_token_btn_label(self):
        has_tok = bool((self.config.get("hf_token", "") or "").strip())
        uname = str(self.config.get("hf_username", "") or "").strip()
        if has_tok and uname:
            self.token_btn.setText(f"@{uname} ✓")
        elif has_tok:
            self.token_btn.setText(i18n.tr("hf.token_set", "HF Token ✓"))
        else:
            self.token_btn.setText(i18n.tr("hf.token_btn", "HF Token"))

    def _edit_hf_token(self):
        dlg = HFAuthDialog(self.config, parent=self)
        if dlg.exec():
            self._refresh_token_btn_label()
            # Açık çekmece varsa yeni token'la kapılı model erişimini yeniden kontrol et
            if self._drawer_open and self.drawer._current_item:
                self.drawer.load_repo(self.drawer._current_item)

    # ---- İndirme Yönetimi ----
    def _on_download_requested(self, repo_id: str, category: str, file_info: dict, mmproj_info):
        self.dl_mgr.enqueue_download(repo_id, category, file_info)
        if isinstance(mmproj_info, dict):
            mm_pkg = {
                "display_name": mmproj_info["filename"],
                "subdir": file_info.get("subdir") or "",
                "format": "GGUF",
                "quant": "MMPROJ",
                "size_bytes": mmproj_info.get("size_bytes", 0),
                "parts": mmproj_info.get("parts") or [],
                "parts_count": 1,
            }
            self.dl_mgr.enqueue_download(repo_id, category, mm_pkg)

    def _on_companion_download_requested(self, src_repo_id: str, category: str, file_info: dict, bundle_target_dir: str):
        self.dl_mgr.enqueue_download(src_repo_id, category, file_info, custom_target_dir=bundle_target_dir)

    def _on_companion_linked_locally(self, linked_path: str):
        cat = (self.drawer._current_item or {}).get("category", "photo")
        self.download_completed.emit({"category": cat, "linked": True, "path": linked_path})

    def _populate_saved_downloads(self):
        for tid, t in sorted(self.dl_mgr.tasks.items(), key=lambda kv: kv[1].get("created", 0), reverse=True):
            self._on_dl_added(t)
        self._update_downloads_tab_badge(self.dl_mgr.active_count())

    @pyqtSlot(dict)
    def _on_dl_added(self, task: dict):
        tid = task["task_id"]
        if tid in self._dl_cards:
            return
        self.dl_empty_lbl.setVisible(False)
        card = HFDownloadCard(task, parent=self)
        card.pause_clicked.connect(self.dl_mgr.pause_task)
        card.resume_clicked.connect(self.dl_mgr.resume_task)
        card.cancel_clicked.connect(self.dl_mgr.cancel_task)
        card.remove_clicked.connect(self.dl_mgr.remove_task)
        card.open_model_clicked.connect(self.open_model_requested.emit)
        self._dl_cards[tid] = card
        self.dl_list_layout.insertWidget(0, card)
        self._update_dl_summary()

    @pyqtSlot(str, dict)
    def _on_dl_updated(self, tid: str, task: dict):
        card = self._dl_cards.get(tid)
        if card:
            card.update_state(task)
        self._update_dl_summary()

    @pyqtSlot(str)
    def _on_dl_removed(self, tid: str):
        card = self._dl_cards.pop(tid, None)
        if card:
            card.deleteLater()
        self.dl_empty_lbl.setVisible(len(self._dl_cards) == 0)
        self._update_dl_summary()

    @pyqtSlot(int)
    def _update_downloads_tab_badge(self, active_cnt: int):
        total = len(self._dl_cards)
        if active_cnt > 0:
            self.main_tabs.setTabText(self.downloads_tab_idx, f"⬇ {i18n.tr('hf.tab_downloads', 'İndirmeler')} ({active_cnt})")
        else:
            self.main_tabs.setTabText(self.downloads_tab_idx, f"{i18n.tr('hf.tab_downloads', 'İndirmeler')} ({total})")
        self._update_dl_summary()

    def _update_dl_summary(self):
        act = self.dl_mgr.active_count()
        spd = self.dl_mgr.total_speed_mbps()
        if act > 0:
            self.dl_summary_lbl.setText(i18n.pick(f"⬇ {act} aktif indirme  •  Toplam hız: {spd:.1f} MB/s (4x Çoklu Bağlantı)", f"⬇ {act} active downloads  •  Total speed: {spd:.1f} MB/s (4x Multi-Segment)"))
        else:
            self.dl_summary_lbl.setText(i18n.pick(f"Aktif indirme yok  •  Kayıtlı görev: {len(self._dl_cards)}", f"No active downloads  •  Saved tasks: {len(self._dl_cards)}"))

    def shutdown(self):
        self.dl_mgr.shutdown()

    @staticmethod
    def _clear_layout(layout):
        while layout.count():
            it = layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

