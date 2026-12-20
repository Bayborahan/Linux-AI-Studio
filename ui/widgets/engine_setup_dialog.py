import shutil
import threading
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox,
    QFrame, QScrollArea, QWidget, QProgressBar, QTextEdit, QSizePolicy, QLineEdit
)
from PyQt6.QtCore import Qt, QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.hardware_detector import HardwareDetector
from core.engine_installer import (
    ENGINES_CATALOG,
    build_pkg_install_command,
    get_engines_root,
    is_engine_installed,
    install_engine,
    register_privilege_prompter,
    reset_dependency_prompt_state,
)
from core.ui_translator import translate_log_text


class SystemDepsAuthDialog(QDialog):
    """Eksik derleme paketleri (cmake, g++, glslc, libvulkan-dev, cargo) için sudo / pkexec yetkilendirme penceresi."""

    def __init__(self, packages: list, pkg_mgr: str, has_pkexec: bool = True, parent=None):
        super().__init__(parent)
        self.packages = list(packages or [])
        self.pkg_mgr = pkg_mgr or "apt"
        self.has_pkexec = bool(has_pkexec)
        self.auth_result = {"approved": False, "mode": "sudo", "password": ""}

        self.setWindowTitle(i18n.pick(
            "Eksik Derleme Paketleri — Otomatik Kurulum",
            "Missing Build Packages — Automatic Install",
        ))
        self.setMinimumWidth(500)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        title = QLabel(i18n.pick(
            "🔧 Motor Derlemesi İçin Eksik Sistem Paketleri Tespit Edildi",
            "🔧 Missing System Build Packages Detected",
        ))
        title.setProperty("role", "section-title")
        title.setWordWrap(True)
        root.addWidget(title)

        desc = QLabel(i18n.pick(
            "Seçtiğiniz motorun kaynak koddan derlenebilmesi için aşağıdaki sistem paketleri gerekiyor. "
            "Şifrenizi girip onayladığınızda paketler otomatik kurulacak ve motor kurulumu kesintisiz devam edecektir:",
            "The selected engine needs the following system packages to compile from source. "
            "Once you authenticate below, they will be installed automatically and engine setup will continue:",
        ))
        desc.setProperty("role", "muted")
        desc.setWordWrap(True)
        root.addWidget(desc)

        cmd_preview = "sudo " + " ".join(build_pkg_install_command(self.pkg_mgr, self.packages))
        box = QFrame()
        box.setProperty("class", "settings-group")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(4)
        pkg_lbl = QLabel(f"<b>{i18n.pick('Paketler', 'Packages')} ({self.pkg_mgr}):</b> {', '.join(self.packages)}")
        pkg_lbl.setWordWrap(True)
        cmd_lbl = QLabel(cmd_preview)
        cmd_lbl.setProperty("role", "mono-path")
        cmd_lbl.setWordWrap(True)
        cmd_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bl.addWidget(pkg_lbl)
        bl.addWidget(cmd_lbl)
        root.addWidget(box)

        pw_lbl = QLabel(i18n.pick(
            "Yönetici (sudo) Şifresi (boş bırakırsanız sistem parola penceresi / pkexec açılır):"
            if self.has_pkexec
            else "Yönetici (sudo) Şifresi:",
            "Administrator (sudo) Password (leave empty to use the system Polkit prompt / pkexec):"
            if self.has_pkexec
            else "Administrator (sudo) Password:",
        ))
        pw_lbl.setWordWrap(True)
        root.addWidget(pw_lbl)

        self.pw_edit = QLineEdit()
        self.pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_edit.setPlaceholderText(i18n.pick("sudo şifrenizi girin...", "Enter your sudo password..."))
        self.pw_edit.returnPressed.connect(self._accept_sudo_or_pkexec)
        root.addWidget(self.pw_edit)

        note = QLabel(i18n.pick(
            "🔒 Şifreniz hiçbir dosyaya kaydedilmez veya günlüğe yazılmaz; yalnızca tek seferlik paket kurulumu için kullanılır.",
            "🔒 Your password is never saved to disk or logged; it is used once strictly for package installation.",
        ))
        note.setProperty("role", "model-meta")
        note.setWordWrap(True)
        root.addWidget(note)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch()

        b_cancel = QPushButton(i18n.pick("İptal", "Cancel"))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        if self.has_pkexec:
            b_pk = QPushButton(i18n.pick("🛡 Sistem Penceresi (pkexec)", "🛡 System Prompt (pkexec)"))
            b_pk.clicked.connect(self._accept_pkexec)
            btns.addWidget(b_pk)

        b_ok = QPushButton(i18n.pick("🔐 Kur ve Devam Et", "🔐 Install & Continue"))
        b_ok.setProperty("class", "primary-btn")
        b_ok.clicked.connect(self._accept_sudo_or_pkexec)
        btns.addWidget(b_ok)
        root.addLayout(btns)

    def _accept_pkexec(self):
        self.auth_result = {"approved": True, "mode": "pkexec", "password": ""}
        self.accept()

    def _accept_sudo_or_pkexec(self):
        pw = self.pw_edit.text()
        if pw:
            self.auth_result = {"approved": True, "mode": "sudo", "password": pw}
            self.accept()
        elif self.has_pkexec:
            self._accept_pkexec()
        else:
            self.pw_edit.setFocus()


class _GuiPrivilegeBridge(QObject):
    """Arka plan motor kurulum iş parçacığından ana GUI thread'inde yetkilendirme penceresi açar."""
    request_auth = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parent_widget = parent
        self.request_auth.connect(self._on_request_auth, Qt.ConnectionType.QueuedConnection)

    @pyqtSlot(object)
    def _on_request_auth(self, payload: dict):
        try:
            parent_w = self._parent_widget
            if parent_w is None:
                app = QApplication.instance()
                parent_w = app.activeWindow() if app else None
            dlg = SystemDepsAuthDialog(
                packages=payload.get("packages") or [],
                pkg_mgr=payload.get("pkg_mgr") or "apt",
                has_pkexec=bool(payload.get("has_pkexec")),
                parent=parent_w,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                payload["result"] = dict(dlg.auth_result)
            else:
                payload["result"] = {"approved": False, "mode": "sudo", "password": ""}
        except Exception:
            payload["result"] = {"approved": False, "mode": "sudo", "password": ""}
        finally:
            payload["event"].set()

    def prompt(self, packages: list, pkg_mgr: str, has_pkexec: bool) -> dict:
        app = QApplication.instance()
        if app is None:
            return {"approved": False, "mode": "sudo", "password": ""}
        payload = {
            "packages": list(packages or []),
            "pkg_mgr": pkg_mgr,
            "has_pkexec": bool(has_pkexec),
            "event": threading.Event(),
            "result": {"approved": False, "mode": "sudo", "password": ""},
        }
        if QThread.currentThread() == app.thread():
            self._on_request_auth(payload)
            return payload["result"]
        self.request_auth.emit(payload)
        payload["event"].wait(timeout=300.0)
        return payload["result"]


_GUI_PRIV_BRIDGE = None


def ensure_gui_privilege_prompter(parent=None):
    """Ana Qt thread'inde tekil yetkilendirme köprüsünü kurup engine_installer'a kaydeder."""
    global _GUI_PRIV_BRIDGE
    app = QApplication.instance()
    if app is None:
        return None
    if _GUI_PRIV_BRIDGE is None:
        _GUI_PRIV_BRIDGE = _GuiPrivilegeBridge(parent=parent)
        register_privilege_prompter(_GUI_PRIV_BRIDGE.prompt)
    elif parent is not None and _GUI_PRIV_BRIDGE._parent_widget is None:
        _GUI_PRIV_BRIDGE._parent_widget = parent
    return _GUI_PRIV_BRIDGE


ENGINE_GROUPS = [
    ("core", "Temel Motorlar (Önerilen)", "Core Engines (Recommended)", ["llama_cpp", "sd_cpp", "cortiq"]),
    ("video", "Video Motorları", "Video Engines", ["video_sd", "video_ltx"]),
    ("music", "Müzik & Ses Motorları", "Music & Audio Engines", ["ace_music", "ace_step", "yue2", "minimax_music", "levo2", "heartmula", "whisper_cpp"]),
]


class _EngineInstallWorker(QThread):
    engine_started = pyqtSignal(str, int, int)
    log_line = pyqtSignal(str)
    engine_done = pyqtSignal(str, bool, str)
    all_done = pyqtSignal(list, list)

    def __init__(self, engine_ids: list, backends: tuple, parent=None):
        super().__init__(parent)
        self.engine_ids = list(engine_ids)
        self.backends = tuple(backends) if backends else ("vulkan", "cpu")
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        ok_ids, fail_ids = [], []
        total = len(self.engine_ids)
        for idx, eng_id in enumerate(self.engine_ids, 1):
            if self._cancel:
                self.log_line.emit(i18n.tr("logs.installer.ui_stopped_by_user"))
                break
            self.engine_started.emit(eng_id, idx, total)
            ok, msg = install_engine(
                eng_id,
                log_cb=lambda ln, eid=eng_id: self.log_line.emit(f"[{eid}] {ln}"),
                backends=self.backends,
            )
            if ok:
                ok_ids.append(eng_id)
            else:
                fail_ids.append(eng_id)
            self.engine_done.emit(eng_id, ok, msg)
        self.all_done.emit(ok_ids, fail_ids)


class EngineSetupDialog(QDialog):
    """
    Hafif .deb/.rpm kurulumu sonrası kullanıcıyı karşılayan veya yeni bir model indirildiğinde
    eksik motoru otomatik kuran etkileşimli Motor Kurulum Sihirbazı.
    """
    engines_installed = pyqtSignal(list)

    def __init__(
        self,
        auto_install_engines: list = None,
        reason_text: str = "",
        first_run: bool = False,
        parent=None
    ):
        super().__init__(parent)
        self.config = ConfigManager()
        self._auto_engines = list(dict.fromkeys(auto_install_engines or []))
        self._reason_text = reason_text.strip()
        self._first_run = bool(first_run)
        self._worker = None
        self._checkboxes = {}
        self._status_badges = {}
        self._installing = False

        self.setWindowTitle(
            i18n.pick("Otomatik Motor Kurulumu", "Automatic Engine Installation")
            if self._auto_engines
            else i18n.pick("Linux AI Studio — Motor Kurulum Sihirbazı", "Linux AI Studio — Engine Setup Wizard")
        )
        self.resize(720, 620)
        ensure_gui_privilege_prompter(self)
        self._init_ui()

        if self._auto_engines:
            QTimer.singleShot(250, self._start_installation)

    def _detect_recommended_backends(self) -> set:
        hw = HardwareDetector.get_system_summary()
        bks = {b.lower() for b in (hw.get("backends_available") or [])}
        rec = {"cpu"}
        if "vulkan" in bks:
            rec.add("vulkan")
        if "cuda" in bks or shutil.which("nvidia-smi"):
            rec.add("cuda")
        return rec

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        title = QLabel(
            i18n.pick("Eksik Yapay Zeka Motoru Kuruluyor", "Installing Required AI Engine")
            if self._auto_engines
            else i18n.pick("Hoş Geldiniz! Kullanacağınız Yapay Zeka Motorlarını Seçin", "Welcome! Select the AI Engines You Want to Install")
        )
        title.setProperty("role", "page-title")
        title.setWordWrap(True)
        root.addWidget(title)

        default_sub = i18n.pick(
            "Kurulum paketini küçük ve hızlı tutmak için çıkarım motorları (llama.cpp, sd.cpp, müzik/video motorları) "
            "pakete dahil edilmez. Aşağıdan ihtiyacınız olan motorları işaretleyip tek tıkla kurabilir, "
            "diğerlerini daha sonra Ayarlar → Motor Yönetimi'nden ekleyebilirsiniz.",
            "To keep the installer package lightweight, native inference engines (llama.cpp, sd.cpp, music/video engines) "
            "are installed on demand. Select the engines you need below, or add more later in Settings → Engine Management."
        )
        sub = QLabel(self._reason_text or default_sub)
        sub.setProperty("role", "muted")
        sub.setWordWrap(True)
        root.addWidget(sub)

        dest_lbl = QLabel(f"{i18n.pick('Motor Kurulum Dizini', 'Engines Directory')}: {get_engines_root()}")
        dest_lbl.setProperty("role", "mono-path")
        dest_lbl.setWordWrap(True)
        root.addWidget(dest_lbl)

        bk_box = QFrame()
        bk_box.setProperty("class", "settings-group")
        bk_row = QHBoxLayout(bk_box)
        bk_row.setContentsMargins(10, 8, 10, 8)
        bk_row.setSpacing(12)
        bk_lbl = QLabel(i18n.pick("Hedef Hızlandırıcılar:", "Target Backends:"))
        bk_lbl.setProperty("role", "section-title")
        bk_row.addWidget(bk_lbl)

        rec_bks = self._detect_recommended_backends()
        self._bk_checks = {}
        for bk_id, bk_name in [("vulkan", "Vulkan (AMD / Intel / NVIDIA)"), ("cuda", "CUDA (NVIDIA)"), ("cpu", "CPU (Evrensel)")]:
            cb = QCheckBox(bk_name)
            cb.setChecked(bk_id in rec_bks)
            self._bk_checks[bk_id] = cb
            bk_row.addWidget(cb)
        bk_row.addStretch()
        root.addWidget(bk_box)

        if not self._auto_engines:
            sel_bar = QHBoxLayout()
            sel_bar.setSpacing(6)
            b_rec = QPushButton(i18n.pick("Önerilenler (LLM + Görsel)", "Recommended (LLM + Photo)"))
            b_rec.setProperty("class", "mini-btn")
            b_rec.clicked.connect(lambda: self._apply_selection({"llama_cpp", "sd_cpp"}))
            b_all = QPushButton(i18n.pick("Eksiklerin Tümünü Seç", "Select All Missing"))
            b_all.setProperty("class", "mini-btn")
            b_all.clicked.connect(lambda: self._apply_selection(set(ENGINES_CATALOG.keys())))
            b_none = QPushButton(i18n.pick("Seçimi Temizle", "Clear Selection"))
            b_none.setProperty("class", "mini-btn")
            b_none.clicked.connect(lambda: self._apply_selection(set()))
            sel_bar.addWidget(b_rec)
            sel_bar.addWidget(b_all)
            sel_bar.addWidget(b_none)
            sel_bar.addStretch()
            root.addLayout(sel_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.setSpacing(8)

        default_checked = set(self._auto_engines) if self._auto_engines else {"llama_cpp", "sd_cpp"}

        for _gid, g_tr, g_en, eng_ids in ENGINE_GROUPS:
            visible_ids = [eid for eid in eng_ids if eid in self._auto_engines] if self._auto_engines else eng_ids
            if not visible_ids:
                continue

            g_lbl = QLabel(i18n.pick(g_tr, g_en))
            g_lbl.setProperty("role", "section-title")
            il.addWidget(g_lbl)

            for eid in visible_ids:
                meta = ENGINES_CATALOG.get(eid)
                if not meta:
                    continue
                installed = is_engine_installed(eid)
                row_frame = QFrame()
                row_frame.setProperty("class", "bundle-file-row")
                rl = QVBoxLayout(row_frame)
                rl.setContentsMargins(10, 7, 10, 7)
                rl.setSpacing(3)

                top_r = QHBoxLayout()
                chk = QCheckBox(meta["name"])
                chk.setChecked((eid in default_checked) and (not installed))
                self._checkboxes[eid] = chk
                top_r.addWidget(chk, 1)

                badge = QLabel(i18n.pick("✓ Kurulu", "✓ Installed") if installed else i18n.pick("Yüklü Değil", "Not Installed"))
                badge.setProperty("class", "badge-live" if installed else "badge")
                self._status_badges[eid] = badge
                top_r.addWidget(badge)
                rl.addLayout(top_r)

                dlbl = QLabel(meta["desc"])
                dlbl.setProperty("role", "model-meta")
                dlbl.setWordWrap(True)
                rl.addWidget(dlbl)
                il.addWidget(row_frame)

        il.addStretch()
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("class", "load-bar-idle")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(20)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat(i18n.pick("Kuruluma hazır", "Ready to install"))
        root.addWidget(self.progress_bar)

        self.log_box = QTextEdit()
        self.log_box.setObjectName("TerminalBox")
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(130)
        self.log_box.setVisible(bool(self._auto_engines))
        root.addWidget(self.log_box)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.dont_show_chk = QCheckBox(i18n.pick("Açılışta bir daha gösterme", "Don't show again on startup"))
        self.dont_show_chk.setVisible(self._first_run)
        foot.addWidget(self.dont_show_chk)
        foot.addStretch()

        self.skip_btn = QPushButton(i18n.pick("Şimdilik Geç", "Skip for Now") if self._first_run else i18n.pick("Kapat", "Close"))
        self.skip_btn.clicked.connect(self._on_close_or_cancel)
        foot.addWidget(self.skip_btn)

        self.install_btn = QPushButton(i18n.pick("⬇ Seçili Motorları Kur", "⬇ Install Selected Engines"))
        self.install_btn.setProperty("class", "primary-btn")
        self.install_btn.clicked.connect(self._start_installation)
        foot.addWidget(self.install_btn)
        root.addLayout(foot)

    def _apply_selection(self, target_ids: set):
        for eid, chk in self._checkboxes.items():
            chk.setChecked((eid in target_ids) and (not is_engine_installed(eid)))

    def _selected_backends(self) -> tuple:
        bks = tuple(k for k, cb in self._bk_checks.items() if cb.isChecked())
        return bks or ("cpu",)

    def _set_badge(self, eid: str, text: str, css_cls: str):
        b = self._status_badges.get(eid)
        if b is None:
            return
        b.setText(text)
        b.setProperty("class", css_cls)
        b.style().unpolish(b)
        b.style().polish(b)

    def _start_installation(self):
        if self._installing:
            return
        chosen = [eid for eid, chk in self._checkboxes.items() if chk.isChecked()]
        if not chosen:
            self.progress_bar.setFormat(i18n.pick("Lütfen en az bir motor seçin", "Please select at least one engine"))
            return

        self._installing = True
        reset_dependency_prompt_state()
        ensure_gui_privilege_prompter(self)
        self.log_box.setVisible(True)
        self.log_box.clear()
        self.install_btn.setEnabled(False)
        self.skip_btn.setText(i18n.pick("Durdur", "Stop"))
        for chk in self._checkboxes.values():
            chk.setEnabled(False)
        for cb in self._bk_checks.values():
            cb.setEnabled(False)

        bks = self._selected_backends()
        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat(i18n.pick(f"Kurulum başlatılıyor ({len(chosen)} motor)...", f"Starting installation ({len(chosen)} engines)..."))

        self._worker = _EngineInstallWorker(chosen, bks, parent=self)
        self._worker.engine_started.connect(self._on_engine_started, Qt.ConnectionType.QueuedConnection)
        self._worker.log_line.connect(self._on_log_line, Qt.ConnectionType.QueuedConnection)
        self._worker.engine_done.connect(self._on_engine_done, Qt.ConnectionType.QueuedConnection)
        self._worker.all_done.connect(self._on_all_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(str, int, int)
    def _on_engine_started(self, eng_id: str, idx: int, total: int):
        pct = max(8, int(((idx - 1) / max(1, total)) * 92))
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(i18n.pick(f"Kuruluyor ({idx}/{total}): {eng_id}", f"Installing ({idx}/{total}): {eng_id}"))
        self._set_badge(eng_id, i18n.pick("⏳ Kuruluyor...", "⏳ Installing..."), "cap-chip-vision")
        self.log_box.append(f"\n=== [{idx}/{total}] {ENGINES_CATALOG.get(eng_id, {}).get('name', eng_id)} ===")

    @pyqtSlot(str)
    def _on_log_line(self, line: str):
        self.log_box.append(translate_log_text(line))
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    @pyqtSlot(str, bool, str)
    def _on_engine_done(self, eng_id: str, ok: bool, msg: str):
        self.log_box.append(f"{'[✓]' if ok else '[!]'} {msg}")
        if ok:
            self._set_badge(eng_id, i18n.pick("✓ Kuruldu", "✓ Installed"), "badge-live")
        else:
            self._set_badge(eng_id, i18n.pick("✖ Hata", "✖ Failed"), "cap-chip-audio")

    @pyqtSlot(list, list)
    def _on_all_done(self, ok_ids: list, fail_ids: list):
        self._installing = False
        for chk in self._checkboxes.values():
            chk.setEnabled(True)
        for cb in self._bk_checks.values():
            cb.setEnabled(True)
        for eid in ok_ids:
            if eid in self._checkboxes:
                self._checkboxes[eid].setChecked(False)

        self.install_btn.setEnabled(True)
        self.skip_btn.setText(i18n.pick("Kapat", "Close"))

        if ok_ids and not fail_ids:
            self.progress_bar.setValue(100)
            self.progress_bar.setProperty("class", "load-bar-ready")
            self.progress_bar.setFormat(i18n.pick(f"✓ {len(ok_ids)} motor başarıyla kuruldu!", f"✓ {len(ok_ids)} engine(s) installed!"))
        elif ok_ids:
            self.progress_bar.setValue(100)
            self.progress_bar.setProperty("class", "vram-bar-warn")
            self.progress_bar.setFormat(i18n.pick(f"{len(ok_ids)} kuruldu, {len(fail_ids)} hata", f"{len(ok_ids)} installed, {len(fail_ids)} failed"))
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setProperty("class", "vram-bar-over")
            self.progress_bar.setFormat(i18n.pick("Kurulum tamamlanamadı (logları kontrol edin)", "Installation failed (check logs)"))
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)

        if ok_ids:
            self.engines_installed.emit(ok_ids)

    def _on_close_or_cancel(self):
        if self._installing and self._worker and self._worker.isRunning():
            self._worker.request_cancel()
            self.skip_btn.setEnabled(False)
            self.progress_bar.setFormat(i18n.pick("Mevcut adım bitince durdurulacak...", "Stopping after current step..."))
            return
        if self._first_run and self.dont_show_chk.isChecked():
            self.config.set("skip_engine_wizard", True)
        self.accept()

    def closeEvent(self, event):
        if self._installing and self._worker and self._worker.isRunning():
            self._worker.request_cancel()
            event.ignore()
            return
        if self._first_run and self.dont_show_chk.isChecked():
            self.config.set("skip_engine_wizard", True)
        super().closeEvent(event)
