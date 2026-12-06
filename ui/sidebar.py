import os
from pathlib import Path
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QSpacerItem, QSizePolicy
from PyQt6.QtGui import QIcon
from PyQt6.QtCore import pyqtSignal, QSize
from core.i18n import i18n
from ui.widgets.llm_status_card import LLMStatusCard

PAGE_CHAT = 0
PAGE_LIBRARY = 1
PAGE_MUSIC = 2
PAGE_PHOTO = 3
PAGE_VIDEO = 4
PAGE_MODELS = 5
PAGE_HF = 6
PAGE_SERVER = 7
PAGE_SETTINGS = 8


class Sidebar(QWidget):
    navigation_changed = pyqtSignal(int)

    def __init__(self, llm_engine=None, parent=None):
        super().__init__(parent)
        self.setObjectName("SidebarWidget")
        self.buttons = []
        self.llm_engine = llm_engine
        self.llm_card = None
        self._active_dl_count = 0
        self.icons_dir = Path(__file__).resolve().parent.parent / "assets" / "icons"
        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()

    def _get_nav_items(self):
        return [
            (i18n.tr("nav.chat", "Sohbet"), PAGE_CHAT, "chat.svg"),
            (i18n.tr("nav.library", "Kütüphane"), PAGE_LIBRARY, "library.svg"),
            (i18n.tr("nav.music", "Müzik Studio"), PAGE_MUSIC, "music.svg"),
            (i18n.tr("nav.photo", "Görsel Studio"), PAGE_PHOTO, "photo.svg"),
            (i18n.tr("nav.video", "Video Studio"), PAGE_VIDEO, "video.svg"),
            (i18n.tr("nav.models", "Modeller"), PAGE_MODELS, "models.svg"),
            (i18n.tr("nav.hf", "Hugging Face"), PAGE_HF, "huggingface.svg"),
            (i18n.tr("nav.server", "Sunucu"), PAGE_SERVER, "server.svg"),
            (i18n.tr("nav.settings", "Ayarlar"), PAGE_SETTINGS, "settings.svg"),
        ]

    def _init_ui(self):
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 10)
        self.main_layout.setSpacing(3)

        title_container = QWidget()
        t_layout = QHBoxLayout(title_container)
        t_layout.setContentsMargins(14, 14, 12, 12)
        t_layout.setSpacing(10)

        logo_path = str(self.icons_dir / "app_logo.svg")
        self.logo_lbl = QLabel()
        if os.path.exists(logo_path):
            self.logo_lbl.setPixmap(QIcon(logo_path).pixmap(QSize(42, 42)))
        t_layout.addWidget(self.logo_lbl)

        text_box = QVBoxLayout()
        text_box.setSpacing(1)
        self.title = QLabel(i18n.tr("app_title", "LINUX AI STUDIO"))
        self.title.setProperty("role", "app-title")

        self.sub_title = QLabel(i18n.tr("app_subtitle", "Yerel Yapay Zeka Çalışma Alanı"))
        self.sub_title.setProperty("role", "app-subtitle")
        text_box.addWidget(self.title)
        text_box.addWidget(self.sub_title)

        t_layout.addLayout(text_box)
        t_layout.addStretch()
        self.main_layout.addWidget(title_container)

        for name, idx, icon_name in self._get_nav_items():
            btn = QPushButton(f"  {name}")
            btn.setProperty("class", "nav-button")
            btn.setCheckable(True)
            icon_file = str(self.icons_dir / icon_name)
            if os.path.exists(icon_file):
                btn.setIcon(QIcon(icon_file))
                btn.setIconSize(QSize(18, 18))
            btn.clicked.connect(lambda checked, i=idx: self._handle_click(i))
            self.main_layout.addWidget(btn)
            self.buttons.append(btn)

        self.main_layout.addSpacerItem(QSpacerItem(20, 16, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding))

        # Sol Alt DİL MODELİ (LLM) Canlı Durum, Yükle/Boşalt ve RAM Temizleme Kartı
        if self.llm_engine is not None:
            card_wrap = QWidget()
            cw = QVBoxLayout(card_wrap)
            cw.setContentsMargins(8, 4, 8, 2)
            self.llm_card = LLMStatusCard(self.llm_engine, self)
            cw.addWidget(self.llm_card)
            self.main_layout.addWidget(card_wrap)

        if self.buttons:
            self.buttons[0].setChecked(True)

    def set_download_count(self, count: int):
        self._active_dl_count = max(0, int(count))
        if len(self.buttons) > PAGE_HF:
            base_lbl = i18n.tr("nav.hf", "Hugging Face")
            suffix = f"   ⬇ {self._active_dl_count}" if self._active_dl_count > 0 else ""
            self.buttons[PAGE_HF].setText(f"  {base_lbl}{suffix}")

    def retranslate_ui(self):
        self.title.setText(i18n.tr("app_title", "LINUX AI STUDIO"))
        self.sub_title.setText(i18n.tr("app_subtitle", "Yerel Yapay Zeka Çalışma Alanı"))
        for idx, (name, _, _) in enumerate(self._get_nav_items()):
            if idx < len(self.buttons):
                suffix = f"   ⬇ {self._active_dl_count}" if (idx == PAGE_HF and self._active_dl_count > 0) else ""
                self.buttons[idx].setText(f"  {name}{suffix}")

    def _handle_click(self, index: int):
        for idx, btn in enumerate(self.buttons):
            btn.setChecked(idx == index)
        self.navigation_changed.emit(index)
