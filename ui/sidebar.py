import os
from pathlib import Path
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QSpacerItem, QSizePolicy
from PyQt6.QtGui import QIcon
from PyQt6.QtCore import pyqtSignal, QSize
from core.i18n import i18n
from ui.widgets.llm_status_card import LLMStatusCard
from ui.widgets.music.icons import load_svg_icon

PAGE_CHAT = 0
PAGE_LIBRARY = 1
PAGE_MUSIC = 2
PAGE_PHOTO = 3
PAGE_VIDEO = 4
PAGE_AGENTS = 5
PAGE_MODELS = 6
PAGE_HF = 7
PAGE_SERVER = 8
PAGE_SETTINGS = 9


class Sidebar(QWidget):
    navigation_changed = pyqtSignal(int)
    compact_toggled = pyqtSignal(bool)

    def __init__(self, llm_engine=None, parent=None):
        super().__init__(parent)
        self.setObjectName("SidebarWidget")
        self.setProperty("compact", "false")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFixedWidth(268)
        self.buttons = []
        self.llm_engine = llm_engine
        self.llm_card = None
        self._llm_card_wrap = None
        self._active_dl_count = 0
        self._compact = False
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
            (i18n.tr("nav.agents", "Ajan Studio"), PAGE_AGENTS, "agents.svg"),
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
        self._title_layout = QHBoxLayout(title_container)
        self._title_layout.setContentsMargins(14, 14, 10, 12)
        self._title_layout.setSpacing(8)

        logo_path = str(self.icons_dir / "app_logo.svg")
        self.logo_lbl = QLabel()
        if os.path.exists(logo_path):
            self.logo_lbl.setPixmap(QIcon(logo_path).pixmap(QSize(38, 38)))
        self._title_layout.addWidget(self.logo_lbl)

        self._title_text_wrap = QWidget()
        text_box = QVBoxLayout(self._title_text_wrap)
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(1)
        self.title = QLabel(i18n.tr("app_title", "LINUX AI STUDIO"))
        self.title.setProperty("role", "app-title")

        self.sub_title = QLabel(i18n.tr("app_subtitle", "Yerel Yapay Zeka Çalışma Alanı"))
        self.sub_title.setProperty("role", "app-subtitle")
        text_box.addWidget(self.title)
        text_box.addWidget(self.sub_title)

        self._title_layout.addWidget(self._title_text_wrap, 1)

        self.collapse_btn = QPushButton()
        self.collapse_btn.setProperty("class", "mini-btn")
        self.collapse_btn.setFixedSize(26, 26)
        self.collapse_btn.setIcon(load_svg_icon("ui_chevron_left.svg", "#cbd5e1", 14))
        self.collapse_btn.setToolTip(i18n.tr("nav.collapse_tip", "Yan menüyü daralt / genişlet"))
        self.collapse_btn.clicked.connect(lambda: self.set_compact(not self._compact))
        self._title_layout.addWidget(self.collapse_btn)

        self.main_layout.addWidget(title_container)

        for name, idx, icon_name in self._get_nav_items():
            btn = QPushButton(f"  {name}")
            btn.setProperty("class", "nav-button")
            btn.setToolTip(name)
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
            self._llm_card_wrap = card_wrap
            self.main_layout.addWidget(card_wrap)

        if self.buttons:
            self.buttons[0].setChecked(True)

    def is_compact(self) -> bool:
        return bool(self._compact)

    def set_compact(self, compact: bool, emit_signal: bool = True):
        compact = bool(compact)
        self._compact = compact
        self.setProperty("compact", "true" if compact else "false")
        self.collapse_btn.setIcon(
            load_svg_icon("ui_chevron_right.svg" if compact else "ui_chevron_left.svg", "#cbd5e1", 14)
        )
        self.logo_lbl.setVisible(not compact)
        self._title_text_wrap.setVisible(not compact)
        if compact:
            self._title_layout.setContentsMargins(8, 10, 8, 8)
            self.setFixedWidth(64)
        else:
            self._title_layout.setContentsMargins(14, 14, 10, 12)
            self.setFixedWidth(268)
        if self._llm_card_wrap is not None:
            self._llm_card_wrap.setVisible(not compact)
        self._refresh_button_labels()
        self.style().unpolish(self)
        self.style().polish(self)
        for btn in self.buttons:
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if emit_signal:
            self.compact_toggled.emit(compact)

    def _refresh_button_labels(self):
        for idx, (name, _, _) in enumerate(self._get_nav_items()):
            if idx >= len(self.buttons):
                continue
            suffix = f"   ⬇ {self._active_dl_count}" if (idx == PAGE_HF and self._active_dl_count > 0) else ""
            btn = self.buttons[idx]
            btn.setToolTip(f"{name}{suffix}")
            btn.setText("" if self._compact else f"  {name}{suffix}")

    def set_download_count(self, count: int):
        self._active_dl_count = max(0, int(count))
        self._refresh_button_labels()

    def retranslate_ui(self):
        self.title.setText(i18n.tr("app_title", "LINUX AI STUDIO"))
        self.sub_title.setText(i18n.tr("app_subtitle", "Yerel Yapay Zeka Çalışma Alanı"))
        self.collapse_btn.setToolTip(i18n.tr("nav.collapse_tip", "Yan menüyü daralt / genişlet"))
        self._refresh_button_labels()

    def _handle_click(self, index: int):
        for idx, btn in enumerate(self.buttons):
            btn.setChecked(idx == index)
        self.navigation_changed.emit(index)
