from pathlib import Path
from PyQt6.QtWidgets import QSystemTrayIcon, QMenu
from PyQt6.QtGui import QIcon, QAction
from PyQt6.QtCore import QObject, pyqtSlot

class TrayManager(QObject):
    def __init__(self, main_window):
        super().__init__()
        self.main_window = main_window
        self.icons_dir = Path(__file__).resolve().parent.parent / "assets" / "icons"
        self.current_state = "idle"

        self.icons = {
            "idle": str(self.icons_dir / "tray_idle.svg"),       # Kırmızı Parıltı
            "loaded": str(self.icons_dir / "tray_loaded.svg"),   # Yeşil Parıltı
            "active": str(self.icons_dir / "tray_active.svg")    # Mor Parıltı
        }

        self.tray_icon = QSystemTrayIcon(self.main_window)
        self._init_tray()
        self.set_state("idle")

    def _init_tray(self):
        menu = QMenu()

        self.status_action = QAction("Durum: Model Yüklü Değil", self.main_window)
        self.status_action.setEnabled(False)
        menu.addAction(self.status_action)
        menu.addSeparator()

        toggle_action = QAction("Pencereyi Göster / Gizle", self.main_window)
        toggle_action.triggered.connect(self._toggle_window)
        menu.addAction(toggle_action)

        menu.addSeparator()

        quit_action = QAction("Uygulamadan Çık", self.main_window)
        quit_action.triggered.connect(self.main_window._force_quit)
        menu.addAction(quit_action)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_activated)
        if self.tray_icon.icon().isNull():
            _fallback_ico = Path(__file__).resolve().parent.parent / "assets" / "icons" / "app_logo.svg"
            if _fallback_ico.is_file():
                self.tray_icon.setIcon(QIcon(str(_fallback_ico)))
        self.tray_icon.show()

    def _on_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window()

    def _toggle_window(self):
        if self.main_window.isVisible():
            self.main_window.hide()
        else:
            self.main_window.showNormal()
            self.main_window.activateWindow()

    @pyqtSlot(str)
    def set_state(self, state: str):
        self.current_state = state
        icon_path = self.icons.get(state, self.icons["idle"])
        self.tray_icon.setIcon(QIcon(icon_path))

        tooltips = {
            "idle": "Linux AI Studio [Model Yüklü Değil 🔴]",
            "loaded": "Linux AI Studio [Model Bellekte Hazır 🟢]",
            "active": "Linux AI Studio [Model Çalışıyor 🟣]"
        }
        status_texts = {
            "idle": "Durum: Model Yüklü Değil (🔴)",
            "loaded": "Durum: Model Hazır (🟢)",
            "active": "Durum: Model Çalışıyor (🟣)"
        }

        self.tray_icon.setToolTip(tooltips.get(state, "Linux AI Studio"))
        self.status_action.setText(status_texts.get(state, "Durum: Beklemede"))
