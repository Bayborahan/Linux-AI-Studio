"""Boş sohbet ekranı için modern karşılama ve hızlı başlangıç öneri kartları."""
import os
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class ChatWelcomeWidget(QFrame):
    """Yeni sohbette boş ekran yerine etkileşimli hızlı başlangıç kartları gösterir."""
    prompt_selected = pyqtSignal(str, bool)  # (prompt_text, auto_send)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "welcome-panel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._cards: list[tuple[QPushButton, str, bool]] = []
        self._init_ui()

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 28, 24, 20)
        outer.setSpacing(14)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Logo & Başlık
        hdr = QVBoxLayout()
        hdr.setSpacing(6)
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_path = Path(__file__).resolve().parents[3] / "assets" / "icons" / "app_logo.svg"
        if logo_path.is_file():
            logo_lbl.setPixmap(QIcon(str(logo_path)).pixmap(QSize(56, 56)))
        hdr.addWidget(logo_lbl)

        self.title_lbl = QLabel("Linux AI Studio")
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setStyleSheet("font-size: 22px; font-weight: 800;")
        hdr.addWidget(self.title_lbl)

        self.subtitle_lbl = QLabel()
        self.subtitle_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_lbl.setProperty("role", "muted")
        self.subtitle_lbl.setWordWrap(True)
        hdr.addWidget(self.subtitle_lbl)

        self.model_pill = QLabel()
        self.model_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.model_pill.setProperty("class", "badge")
        pill_row = QHBoxLayout()
        pill_row.addStretch()
        pill_row.addWidget(self.model_pill)
        pill_row.addStretch()
        hdr.addLayout(pill_row)

        outer.addLayout(hdr)

        # Hızlı Başlangıç Kartları (2 sütun x 3 satır)
        grid_wrap = QWidget()
        grid_wrap.setMaximumWidth(780)
        self.grid = QGridLayout(grid_wrap)
        self.grid.setSpacing(10)
        self.grid.setContentsMargins(0, 6, 0, 6)
        outer.addWidget(grid_wrap, 0, Qt.AlignmentFlag.AlignHCenter)

        self.hint_lbl = QLabel()
        self.hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_lbl.setProperty("role", "muted")
        self.hint_lbl.setWordWrap(True)
        outer.addWidget(self.hint_lbl)

        self.retranslate_ui()

    def _quick_prompts(self) -> list[tuple[str, str, str, str, str, bool]]:
        return [
            (
                "ui_stethoscope.svg",
                "#34d399",
                i18n.tr("chat.welcome_card_doctor_title", "Sistem Doktoru"),
                i18n.tr("chat.welcome_card_doctor_desc", "CPU/GPU sıcaklığı, RAM, disk ve servisleri tara"),
                "/sistem-doktoru",
                True,
            ),
            (
                "video.svg",
                "#60a5fa",
                i18n.tr("chat.welcome_card_library_title", "Kütüphaneden Film / Müzik"),
                i18n.tr("chat.welcome_card_library_desc", "Yerel arşivi ara, Türkçe altyazılı video veya müzik aç"),
                i18n.tr("chat.welcome_card_library_prompt", "Yerel kütüphanemdeki filmleri ve şarkıları özetle."),
                False,
            ),
            (
                "ui_globe.svg",
                "#38bdf8",
                i18n.tr("chat.welcome_card_web_title", "Derin Web Araştırması"),
                i18n.tr("chat.welcome_card_web_desc", "Google + Brave + DDG + SearXNG çoklu kaynak analizi"),
                "/derin-arastir ",
                False,
            ),
            (
                "music_sparkles.svg",
                "#f59e0b",
                i18n.tr("chat.welcome_card_studio_title", "Görsel / Müzik Üret"),
                i18n.tr("chat.welcome_card_studio_desc", "Kurulu yerel modellerle doğrudan sohbetten medya üret"),
                i18n.tr("chat.welcome_card_studio_prompt", "Kurulu stüdyo modellerimi listele ve harika bir görsel öner."),
                False,
            ),
            (
                "ui_chart.svg",
                "#a78bfa",
                i18n.tr("chat.welcome_card_datalab_title", "Python Veri Laboratuvarı"),
                i18n.tr("chat.welcome_card_datalab_desc", "Kod çalıştır, grafik çiz ve sohbet içinde görselleştir"),
                i18n.tr("chat.welcome_card_datalab_prompt", "Python ile örnek bir veri seti oluşturup matplotlib grafiği çiz."),
                False,
            ),
            (
                "ui_swords.svg",
                "#f472b6",
                i18n.tr("chat.welcome_card_council_title", "AI Konsey Modu"),
                i18n.tr("chat.welcome_card_council_desc", "Mimar + Güvenlik Denetçisi + Hakem 3'lü sentez"),
                "/konsey ",
                False,
            ),
        ]

    def retranslate_ui(self):
        self.subtitle_lbl.setText(
            i18n.tr(
                "chat.welcome_subtitle",
                "Tamamen yerel, gizlilik odaklı sohbet, çoklu ortam stüdyosu, kütüphane ve canlı web çalışma alanın.",
            )
        )
        self.hint_lbl.setText(
            i18n.tr(
                "chat.welcome_hints",
                "İpucu:  Ctrl+K Komut Paleti  •  / Hızlı Makrolar  •  Ctrl+F Sohbette Ara  •  Shift+Enter Yeni Satır",
            )
        )
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._cards.clear()

        for idx, (icon_name, icon_color, title, desc, prompt, auto_send) in enumerate(self._quick_prompts()):
            btn = QPushButton(f"  {title}\n  {desc}")
            btn.setProperty("class", "welcome-card-btn")
            btn.setIcon(load_svg_icon(icon_name, icon_color, 20))
            btn.setIconSize(QSize(20, 20))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(62)
            btn.setMinimumWidth(240)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            btn.clicked.connect(lambda _chk=False, p=prompt, a=auto_send: self.prompt_selected.emit(p, a))
            self.grid.addWidget(btn, idx // 2, idx % 2)
            self._cards.append((btn, prompt, auto_send))

    def set_model_status(self, badge_text: str, is_loaded: bool = False):
        self.model_pill.setText(badge_text)
        self.model_pill.setProperty("class", "badge-live" if is_loaded else "badge")
        self.model_pill.style().unpolish(self.model_pill)
        self.model_pill.style().polish(self.model_pill)
