import threading
import psutil
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QProgressBar, QInputDialog, QLineEdit, QMessageBox, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
from core.llama_engine import LlamaEngineManager
from core.hardware_detector import HardwareDetector, read_drm_vram_used_gb
from core.config_manager import ConfigManager
from core.i18n import i18n


class LLMStatusCard(QFrame):
    """
    Sol yan menünün altındaki canlı LLM telemetri, kalıcı yükleme/hazır barı ve RAM temizleme kartı.
    Bar her zaman görünürdür: Boşta 'Model Yüklü Değil' -> Yüklenirken '%XX' -> Hazırken yeşil '✓ Model Yüklü'.
    """
    stop_generation_requested = pyqtSignal()
    load_unload_requested = pyqtSignal()
    ram_clean_finished = pyqtSignal(bool, str)

    def __init__(self, llm_engine: LlamaEngineManager, parent=None):
        super().__init__(parent)
        self.setObjectName("LLMStatusCard")
        self.setProperty("class", "llm-status-card")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.llm_engine = llm_engine
        self.config = ConfigManager()
        self._is_loaded = False
        self._is_loading = False
        self._tool_active = False
        self._target_model_name = ""

        self.llm_engine.state_changed.connect(self._on_engine_state, Qt.ConnectionType.QueuedConnection)
        self.llm_engine.loading_progress.connect(self._on_loading_progress, Qt.ConnectionType.QueuedConnection)
        self.llm_engine.metrics_updated.connect(self._on_metrics_updated, Qt.ConnectionType.QueuedConnection)
        self.llm_engine.tool_status_changed.connect(self._on_tool_status, Qt.ConnectionType.QueuedConnection)
        self.ram_clean_finished.connect(self._on_ram_clean_finished, Qt.ConnectionType.QueuedConnection)
        i18n.language_changed.connect(self.retranslate_ui)

        self._init_ui()
        self.retranslate_ui()

        self._mem_timer = QTimer(self)
        self._mem_timer.setInterval(2000)
        self._mem_timer.timeout.connect(self._refresh_memory_label)
        self._mem_timer.start()
        self._refresh_memory_label()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # 1. Başlık + Durdur Butonu
        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self.title_lbl = QLabel()
        self.title_lbl.setProperty("role", "llm-card-title")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()

        self.stop_btn = QPushButton()
        self.stop_btn.setProperty("class", "stop-pill-btn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop_clicked)
        hdr.addWidget(self.stop_btn)
        layout.addLayout(hdr)

        # 2. Bellek / VRAM Satırı
        self.mem_lbl = QLabel()
        self.mem_lbl.setProperty("class", "metric-box")
        self.mem_lbl.setMinimumWidth(0)
        self.mem_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.mem_lbl)

        # 3. Uzak İstemci / Sunucu Durumu
        self.client_lbl = QLabel()
        self.client_lbl.setProperty("role", "llm-mini-muted")
        self.client_lbl.setWordWrap(True)
        self.client_lbl.setMinimumWidth(0)
        self.client_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        layout.addWidget(self.client_lbl)

        # 4. 2x2 Metrik Grid (Hız | Prompt / Token | Ctx)
        grid = QGridLayout()
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(5)

        self.speed_lbl = QLabel(i18n.pick("Hız: 0.0 t/s", "Speed: 0.0 t/s"))
        self.speed_lbl.setProperty("class", "metric-pill-green")
        self.prompt_lbl = QLabel("Prompt: %0")
        self.prompt_lbl.setProperty("class", "metric-pill-blue")
        self.token_lbl = QLabel("Token: 0")
        self.token_lbl.setProperty("class", "metric-pill-purple")
        self.ctx_lbl = QLabel("Ctx: 0 / 0")
        self.ctx_lbl.setProperty("class", "metric-pill-amber")
        for _ml in (self.speed_lbl, self.prompt_lbl, self.token_lbl, self.ctx_lbl):
            _ml.setMinimumWidth(0)
            _ml.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        grid.addWidget(self.speed_lbl, 0, 0)
        grid.addWidget(self.prompt_lbl, 0, 1)
        grid.addWidget(self.token_lbl, 1, 0)
        grid.addWidget(self.ctx_lbl, 1, 1)
        layout.addLayout(grid)

        # 5. Araç / Ajan Çağrısı Satırı
        self.tool_lbl = QLabel()
        self.tool_lbl.setProperty("class", "metric-box")
        self.tool_lbl.setMinimumWidth(0)
        self.tool_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.tool_lbl)

        # 6. Ayırıcı & Aktif Model Durumu
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setProperty("class", "card-sep")
        layout.addWidget(sep)

        self.model_status_lbl = QLabel()
        self.model_status_lbl.setProperty("role", "llm-mini-muted")
        self.model_status_lbl.setWordWrap(True)
        layout.addWidget(self.model_status_lbl)

        # 7. Her Zaman Görünür Model Yükleme & Hazır Durum Barı
        self.load_stage_lbl = QLabel()
        self.load_stage_lbl.setProperty("role", "llm-mini-muted")
        self.load_stage_lbl.setVisible(False)
        layout.addWidget(self.load_stage_lbl)

        self.load_progress_bar = QProgressBar()
        self.load_progress_bar.setProperty("class", "load-bar-idle")
        self.load_progress_bar.setRange(0, 100)
        self.load_progress_bar.setValue(0)
        self.load_progress_bar.setFixedHeight(20)
        self.load_progress_bar.setTextVisible(True)
        self.load_progress_bar.setFormat(i18n.pick("Model Yüklü Değil", "No Model Loaded"))
        layout.addWidget(self.load_progress_bar)

        # 7b. Senkron Modeli Yükle / Boşalt Butonu
        self.load_toggle_btn = QPushButton()
        self.load_toggle_btn.setProperty("class", "load-btn")
        self.load_toggle_btn.setMinimumHeight(32)
        self.load_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.load_toggle_btn.clicked.connect(self.load_unload_requested.emit)
        layout.addWidget(self.load_toggle_btn)

        # 8. RAM'İ TEMİZLE (DROP CACHE) Butonu
        self.ram_btn = QPushButton()
        self.ram_btn.setProperty("class", "ram-btn")
        self.ram_btn.setMinimumHeight(30)
        self.ram_btn.clicked.connect(self._on_ram_clean_clicked)
        layout.addWidget(self.ram_btn)

    def _repolish(self, w):
        w.style().unpolish(w)
        w.style().polish(w)
        w.update()

    def _set_prop_repolish(self, w, prop: str, val: str):
        if w.property(prop) != val:
            w.setProperty(prop, val)
            self._repolish(w)

    def set_target_model(self, model_name: str):
        self._target_model_name = (model_name or "").strip()
        if not self._is_loaded and not self._is_loading:
            self._update_idle_status_label()
            self._refresh_load_button("idle")

    def _update_idle_status_label(self):
        if self._target_model_name:
            short_t = self._target_model_name if len(self._target_model_name) <= 24 else self._target_model_name[:21] + "..."
            self.model_status_lbl.setText(i18n.pick(f"Seçili: {short_t}", f"Selected: {short_t}"))
        else:
            self.model_status_lbl.setText(i18n.tr("llm_card.no_model", "Model Durumu: Bellekte model yok"))

    def _refresh_load_button(self, state: str):
        if not hasattr(self, "load_toggle_btn"):
            return
        if state in ("loaded", "active"):
            self.load_toggle_btn.setText(f"■ {i18n.tr('llm_card.unload', 'MODELİ BOŞALT')}")
            self.load_toggle_btn.setToolTip(i18n.pick("Bellekteki aktif dil modelini boşalt", "Unload active language model from memory"))
            new_cls = "unload-btn"
        elif state == "loading":
            self.load_toggle_btn.setText(i18n.pick("⏳ YÜKLEMEYİ İPTAL ET", "⏳ CANCEL LOADING"))
            self.load_toggle_btn.setToolTip(i18n.pick("Devam eden model yüklemesini iptal et", "Cancel ongoing model load"))
            new_cls = "unload-btn"
        else:
            self.load_toggle_btn.setText(f"▶ {i18n.tr('llm_card.load', 'MODELİ YÜKLE')}")
            if self._target_model_name:
                self.load_toggle_btn.setToolTip(i18n.pick(f"Seçili modeli belleğe yükle: {self._target_model_name}", f"Load selected model into memory: {self._target_model_name}"))
            else:
                self.load_toggle_btn.setToolTip(i18n.pick("Son seçilen dil modelini belleğe yükle", "Load last selected language model into memory"))
            new_cls = "load-btn"
        if self.load_toggle_btn.property("class") != new_cls:
            self.load_toggle_btn.setProperty("class", new_cls)
            self._repolish(self.load_toggle_btn)

    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("llm_card.title", "◆ DİL MODELİ (LLM)"))
        self.stop_btn.setText(i18n.tr("llm_card.stop", "◉ Durdur"))
        self.ram_btn.setText(i18n.tr("llm_card.drop_cache", "⟳ RAM'İ TEMİZLE (DROP CACHE)"))
        self._refresh_tool_label()
        if not self._is_loaded and not self._is_loading:
            self.client_lbl.setText(i18n.tr("llm_card.client_idle", "Uzak İstemci Durumu: İstek Bekleniyor..."))
            self._update_idle_status_label()
            self.load_progress_bar.setFormat(i18n.pick("Model Yüklü Değil", "No Model Loaded"))
        cur_st = "loaded" if self._is_loaded else ("loading" if self._is_loading else "idle")
        self._refresh_load_button(cur_st)

    def _refresh_tool_label(self, detail: str = ""):
        if self._tool_active:
            txt = i18n.tr("llm_card.tool_active", "● Araç / Ajan Çağrısı: Aktif")
            if detail:
                txt = f"{txt} ({detail[:12]})"
            self.tool_lbl.setText(txt)
            self._set_prop_repolish(self.tool_lbl, "class", "metric-box-active")
        else:
            self.tool_lbl.setText(i18n.tr("llm_card.tool_idle", "○ Araç / Ajan Çağrısı: Pasif"))
            self._set_prop_repolish(self.tool_lbl, "class", "metric-box")

    def _get_live_vram_gb(self) -> float:
        try:
            alloc = self.config.get("hardware_allocation", {}).get("llm", {})
            res = HardwareDetector.resolve_allocated_gpu(alloc)
            prim = res.get("primary") or {}
            if prim.get("is_cpu"):
                return 0.0
            if res.get("is_multi_gpu"):
                return round(sum(read_drm_vram_used_gb(g["drm_card"], is_igpu=g["is_igpu"]) for g in res.get("active_gpus", [])), 1)
            drm_c = prim.get("drm_card", -1)
            if drm_c >= 0:
                return round(read_drm_vram_used_gb(drm_c, is_igpu=prim.get("is_igpu")), 1)
        except Exception:
            pass
        return 0.0

    def _refresh_memory_label(self):
        vm = psutil.virtual_memory()
        used_gb = vm.used / (1024 ** 3)
        tot_gb = vm.total / (1024 ** 3)
        live_vram = self._get_live_vram_gb()

        if self._is_loaded:
            if live_vram > 0.1:
                self.mem_lbl.setText(f"● VRAM: {live_vram:.1f} GB • RAM: {used_gb:.0f}/{tot_gb:.0f}G")
            else:
                proc_gb = self.llm_engine.get_process_memory_gb()
                self.mem_lbl.setText(f"● {i18n.pick('Bellek', 'Memory')}: {proc_gb:.1f} GB (RAM {used_gb:.0f}/{tot_gb:.0f}G)")
            new_cls = "metric-box-loaded"
        elif self._is_loading:
            self.mem_lbl.setText(f"◐ {i18n.pick('Yükleniyor', 'Loading')} (VRAM {live_vram:.1f}G)")
            new_cls = "metric-box"
        else:
            self.mem_lbl.setText(f"○ {i18n.pick('Bellek: Boş', 'Memory: Idle')} (RAM {used_gb:.1f}/{tot_gb:.0f}G)")
            new_cls = "metric-box"
        if self.mem_lbl.property("class") != new_cls:
            self.mem_lbl.setProperty("class", new_cls)
            self._repolish(self.mem_lbl)

    def _on_stop_clicked(self):
        self.stop_generation_requested.emit()
        if self._is_loading:
            self.llm_engine.stop_server()

    def _on_ram_clean_clicked(self):
        if self.llm_engine.is_busy_or_loaded():
            return
        pw, ok = QInputDialog.getText(
            self,
            i18n.tr("llm_card.sudo_title", "Yönetici Yetkisi (sudo)"),
            i18n.tr("llm_card.sudo_msg", "Sistem RAM önbelleğini temizlemek (drop_caches) için Linux sudo parolanızı girin:"),
            QLineEdit.EchoMode.Password
        )
        if not ok or not pw:
            return

        self.ram_btn.setEnabled(False)
        self.ram_btn.setText(i18n.tr("llm_card.dropping", "⏳ RAM Temizleniyor..."))

        def worker():
            success, msg = LlamaEngineManager.drop_system_caches(pw)
            self.ram_clean_finished.emit(success, msg)

        threading.Thread(target=worker, daemon=True).start()

    @pyqtSlot(bool, str)
    def _on_ram_clean_finished(self, ok: bool, msg: str):
        self.ram_btn.setEnabled(not self.llm_engine.is_busy_or_loaded())
        self.ram_btn.setText(i18n.tr("llm_card.drop_cache", "⟳ RAM'İ TEMİZLE (DROP CACHE)"))
        self._refresh_memory_label()
        self.llm_engine.server_log.emit(f"[{'✓' if ok else 'HATA'}] {msg}")
        if ok:
            self.model_status_lbl.setText(msg)
        else:
            QMessageBox.warning(self, "RAM Temizleme", msg)

    @pyqtSlot(int, str)
    def _on_loading_progress(self, pct: int, stage: str):
        if pct >= 100:
            self.load_progress_bar.setValue(100)
            self.load_progress_bar.setFormat(i18n.pick("✓ Model Yüklü (%100)", "✓ Model Loaded (100%)"))
            self._set_prop_repolish(self.load_progress_bar, "class", "load-bar-ready")
            self.load_stage_lbl.setVisible(False)
            return
        self.load_progress_bar.setValue(pct)
        self.load_progress_bar.setFormat(i18n.pick(f"Yükleniyor... %{pct}", f"Loading... {pct}%"))
        self._set_prop_repolish(self.load_progress_bar, "class", "load-progress-bar")
        self.load_stage_lbl.setText(stage)
        if not self.load_stage_lbl.isVisible():
            self.load_stage_lbl.setVisible(True)

    @pyqtSlot(str)
    def _on_engine_state(self, state: str):
        m_name = self.llm_engine.current_model_name or ""
        short_name = m_name if len(m_name) <= 24 else m_name[:21] + "..."
        b_tag = f" [{self.llm_engine.current_backend.upper()}]" if self.llm_engine.current_backend else ""

        if state == "idle":
            self._is_loaded = False
            self._is_loading = False
            self.stop_btn.setEnabled(False)
            self.ram_btn.setEnabled(True)
            self.ram_btn.setToolTip("Sistem RAM önbelleğini temizle (sudo)")
            self.load_stage_lbl.setVisible(False)
            self.load_progress_bar.setValue(0)
            self.load_progress_bar.setFormat(i18n.pick("Model Yüklü Değil", "No Model Loaded"))
            self.load_progress_bar.setProperty("class", "load-bar-idle")
            self._update_idle_status_label()
            self.model_status_lbl.setProperty("role", "llm-mini-muted")
        elif state == "loading":
            self._is_loaded = False
            self._is_loading = True
            self.stop_btn.setEnabled(True)
            self.ram_btn.setEnabled(False)
            self.ram_btn.setToolTip("Model yüklenirken veya bellekteyken RAM önbelleği temizlenemez")
            self.load_stage_lbl.setVisible(True)
            self.load_progress_bar.setProperty("class", "load-progress-bar")
            self.model_status_lbl.setText(f"⏳ {i18n.pick('Yükleniyor', 'Loading')}: {short_name}{b_tag}")
            self.model_status_lbl.setProperty("role", "llm-mini-muted")
        elif state == "loaded":
            self._is_loaded = True
            self._is_loading = False
            self.stop_btn.setEnabled(False)
            self.ram_btn.setEnabled(False)
            self.ram_btn.setToolTip("Model bellekte aktif; RAM temizlemek için önce modeli boşaltın")
            self.load_stage_lbl.setVisible(False)
            self.load_progress_bar.setValue(100)
            self.load_progress_bar.setFormat(i18n.pick("✓ Model Yüklü (%100)", "✓ Model Loaded (100%)"))
            self.load_progress_bar.setProperty("class", "load-bar-ready")
            self.model_status_lbl.setText(f"● {i18n.pick('Model Yüklü', 'Loaded')}: {short_name}{b_tag}")
            self.model_status_lbl.setProperty("role", "llm-model-ready")
        elif state == "active":
            self._is_loading = not self._is_loaded
            self.stop_btn.setEnabled(True)
            self.ram_btn.setEnabled(False)
            if self._is_loaded:
                self.load_progress_bar.setValue(100)
                self.load_progress_bar.setFormat(i18n.pick("⚡ Model Yüklü • Üretiyor", "⚡ Loaded • Generating"))
                self.load_progress_bar.setProperty("class", "load-bar-active")
                self.model_status_lbl.setText(f"● {i18n.pick('Model Yüklü', 'Loaded')}: {short_name}{b_tag}")
                self.model_status_lbl.setProperty("role", "llm-model-ready")

        self._refresh_load_button(state)
        self._repolish(self.load_progress_bar)
        self._repolish(self.model_status_lbl)
        self._refresh_memory_label()

    @pyqtSlot(dict)
    def _on_metrics_updated(self, m: dict):
        self.speed_lbl.setText(f"{i18n.pick('Hız', 'Speed')}: {m.get('speed_tps', 0.0):.1f} t/s")
        self.prompt_lbl.setText(f"Prompt: {int(m.get('prompt_pct', 0))}%")
        self.token_lbl.setText(f"Token: {int(m.get('tokens', 0))}")
        self.ctx_lbl.setText(f"Ctx: {int(m.get('ctx_used', 0))} / {int(m.get('ctx_total', 0))}")

        c_status = m.get("client_status", "İstek Bekleniyor...")
        self.client_lbl.setText(f"{i18n.pick('Uzak İstemci Durumu', 'Remote Client')}: {c_status}")

        m_name = m.get("model_name", "")
        b_name = m.get("backend", "")
        if m_name:
            short_name = m_name if len(m_name) <= 24 else m_name[:21] + "..."
            tag = f" [{b_name}]" if b_name else ""
            prefix = "● Model Yüklü: " if self._is_loaded else "⏳ Yükleniyor: "
            self.model_status_lbl.setText(f"{prefix}{short_name}{tag}")
        else:
            self._update_idle_status_label()

    @pyqtSlot(bool, str)
    def _on_tool_status(self, active: bool, detail: str):
        self._tool_active = active
        self._refresh_tool_label(detail)
