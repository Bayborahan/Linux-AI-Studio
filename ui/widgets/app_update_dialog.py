from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QProgressBar, QTextEdit, QFrame
)
from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices

from core.config_manager import ConfigManager
from core.i18n import i18n
from core.app_updater import (
    check_latest_release,
    install_release_update,
    relaunch_application,
    RELEASES_PAGE_URL,
)


class UpdateCheckThread(QThread):
    checked = pyqtSignal(dict)

    def run(self):
        self.checked.emit(check_latest_release())


class UpdateInstallThread(QThread):
    progress = pyqtSignal(int, str)
    log_line = pyqtSignal(str)
    done = pyqtSignal(bool, str)

    def __init__(self, release_info: dict, parent=None):
        super().__init__(parent)
        self.release_info = dict(release_info)
        self._cancel = False

    def request_cancel(self):
        self._cancel = True

    def run(self):
        ok, msg = install_release_update(
            self.release_info,
            progress_cb=lambda pct, txt: self.progress.emit(pct, txt),
            log_cb=lambda ln: self.log_line.emit(ln),
            cancel_check=lambda: self._cancel,
        )
        self.done.emit(ok, msg)


class AppUpdateDialog(QDialog):
    """Yeni sürüm bildirimi, sürüm notları ve tek tıkla kurulum/yeniden başlatma penceresi."""

    def __init__(self, release_info: dict, startup_prompt: bool = False, parent=None):
        super().__init__(parent)
        self.config = ConfigManager()
        self.info = dict(release_info or {})
        self.startup_prompt = bool(startup_prompt)
        self._worker = None
        self._installing = False
        self._installed_ok = False

        self.setWindowTitle(i18n.pick("Linux AI Studio — Uygulama Güncellemesi", "Linux AI Studio — Application Update"))
        self.resize(620, 480)
        self._init_ui()

    def _mode_label(self) -> str:
        m = self.info.get("install_mode", "manual")
        return {
            "deb": i18n.pick(".deb Sistem Paketi", ".deb System Package"),
            "rpm": i18n.pick(".rpm Sistem Paketi", ".rpm System Package"),
            "git": i18n.pick("Kaynak Kod (Git)", "Source (Git)"),
            "manual": i18n.pick("Manuel Kurulum", "Manual Install"),
        }.get(m, m)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        cur_v = self.info.get("current_version", "?")
        new_v = self.info.get("latest_version", "?")
        has_upd = bool(self.info.get("update_available", False))

        title = QLabel(
            i18n.pick(f"Yeni Sürüm Hazır: v{new_v}", f"New Version Available: v{new_v}")
            if has_upd
            else i18n.pick(f"Uygulama Güncel (v{cur_v})", f"Application Is Up to Date (v{cur_v})")
        )
        title.setProperty("role", "page-title")
        root.addWidget(title)

        meta_box = QFrame()
        meta_box.setProperty("class", "settings-group")
        ml = QHBoxLayout(meta_box)
        ml.setContentsMargins(10, 8, 10, 8)
        ml.setSpacing(12)
        ml.addWidget(QLabel(f"{i18n.pick('Mevcut', 'Current')}: v{cur_v}"))
        ml.addWidget(QLabel("→"))
        new_lbl = QLabel(f"{i18n.pick('Yeni', 'Latest')}: v{new_v}")
        new_lbl.setProperty("class", "badge-live" if has_upd else "badge")
        ml.addWidget(new_lbl)
        ml.addStretch()
        mode_lbl = QLabel(self._mode_label())
        mode_lbl.setProperty("role", "muted")
        ml.addWidget(mode_lbl)
        root.addWidget(meta_box)

        notes_lbl = QLabel(i18n.pick("Sürüm Notları:", "Release Notes:"))
        notes_lbl.setProperty("role", "section-title")
        root.addWidget(notes_lbl)

        self.notes_box = QTextEdit()
        self.notes_box.setReadOnly(True)
        notes = self.info.get("release_notes") or i18n.pick(
            "Bu sürüm için açıklama girilmemiş. Ayrıntılar için GitHub Releases sayfasını açabilirsiniz.",
            "No release notes provided. Open GitHub Releases for details."
        )
        self.notes_box.setMarkdown(notes)
        root.addWidget(self.notes_box, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("class", "load-bar-idle")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(20)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        self.log_box = QTextEdit()
        self.log_box.setObjectName("TerminalBox")
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(120)
        self.log_box.setVisible(False)
        root.addWidget(self.log_box)

        foot = QHBoxLayout()
        foot.setSpacing(8)

        self.github_btn = QPushButton(i18n.pick("GitHub'da Aç", "Open on GitHub"))
        self.github_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.info.get("html_url") or RELEASES_PAGE_URL))
        )
        foot.addWidget(self.github_btn)

        if self.startup_prompt and has_upd:
            self.skip_ver_btn = QPushButton(i18n.pick("Bu Sürümü Atla", "Skip This Version"))
            self.skip_ver_btn.clicked.connect(self._on_skip_version)
            foot.addWidget(self.skip_ver_btn)

        foot.addStretch()

        self.close_btn = QPushButton(i18n.pick("Daha Sonra", "Later") if self.startup_prompt else i18n.pick("Kapat", "Close"))
        self.close_btn.clicked.connect(self._on_close_or_cancel)
        foot.addWidget(self.close_btn)

        self.update_btn = QPushButton(i18n.pick("⬇ Şimdi Güncelle", "⬇ Update Now"))
        self.update_btn.setProperty("class", "primary-btn")
        can_auto = has_upd and (self.info.get("install_mode") in ("deb", "rpm", "git"))
        self.update_btn.setVisible(has_upd)
        self.update_btn.setEnabled(can_auto)
        if has_upd and not can_auto:
            self.update_btn.setToolTip(i18n.pick("Bu kurulum türünde paketi GitHub sayfasından indirip kurabilirsiniz.", "Download the package from GitHub Releases for manual installs."))
        self.update_btn.clicked.connect(self._on_primary_action)
        foot.addWidget(self.update_btn)

        root.addLayout(foot)

    def _on_skip_version(self):
        self.config.set("skipped_update_version", self.info.get("latest_version", ""))
        self.accept()

    def _on_primary_action(self):
        if self._installed_ok:
            relaunch_application()
            QApplication.instance().quit()
            return
        if self._installing:
            return

        self._installing = True
        self.update_btn.setEnabled(False)
        self.close_btn.setText(i18n.pick("İptal", "Cancel"))
        self.progress_bar.setVisible(True)
        self.progress_bar.setProperty("class", "load-progress-bar")
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)
        self.progress_bar.setValue(5)
        self.progress_bar.setFormat(i18n.pick("Güncelleme başlatılıyor...", "Starting update..."))
        self.log_box.setVisible(True)
        self.log_box.clear()

        self._worker = UpdateInstallThread(self.info, parent=self)
        self._worker.progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._worker.log_line.connect(self._on_log, Qt.ConnectionType.QueuedConnection)
        self._worker.done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(int, str)
    def _on_progress(self, pct: int, txt: str):
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(txt)

    @pyqtSlot(str)
    def _on_log(self, line: str):
        self.log_box.append(line)
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    @pyqtSlot(bool, str)
    def _on_done(self, ok: bool, msg: str):
        self._installing = False
        self.log_box.append(f"{'[✓]' if ok else '[!]'} {msg}")
        self.close_btn.setText(i18n.pick("Kapat", "Close"))
        self.close_btn.setEnabled(True)
        self.update_btn.setEnabled(True)

        if ok:
            self._installed_ok = True
            self.config.set("skipped_update_version", "")
            self.progress_bar.setValue(100)
            self.progress_bar.setProperty("class", "load-bar-ready")
            self.progress_bar.setFormat(i18n.pick("✓ Güncelleme tamamlandı — yeniden başlatmaya hazır!", "✓ Update complete — ready to restart!"))
            self.update_btn.setText(i18n.pick("↻ Uygulamayı Yeniden Başlat", "↻ Restart Application"))
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setProperty("class", "vram-bar-over")
            self.progress_bar.setFormat(i18n.pick("Güncelleme tamamlanamadı", "Update failed"))
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)

    def _on_close_or_cancel(self):
        if self._installing and self._worker and self._worker.isRunning():
            self._worker.request_cancel()
            self.close_btn.setEnabled(False)
            self.progress_bar.setFormat(i18n.pick("İptal ediliyor...", "Canceling..."))
            return
        self.accept()

    def closeEvent(self, event):
        if self._installing and self._worker and self._worker.isRunning():
            self._worker.request_cancel()
            event.ignore()
            return
        super().closeEvent(event)
