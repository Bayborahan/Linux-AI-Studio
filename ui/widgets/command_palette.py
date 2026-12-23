"""Genel Komut Paleti (Ctrl+K) — Sekmeler, yerel LLM yükleme/boşaltma, tema ve hızlı aksiyonlar."""
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout,
)

from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class CommandPaletteDialog(QDialog):
    """VS Code / Spotlight tarzı anlık filtrelenebilir klavye komut paleti (Ctrl+K)."""

    def __init__(self, actions: list[dict], parent=None):
        super().__init__(parent)
        self._all_actions = list(actions or [])
        self._filtered: list[dict] = []
        self._selected_action = None
        self.setWindowTitle(i18n.tr("chat.cmd_palette_title", "Komut Paleti (Ctrl+K)"))
        self.setProperty("class", "command-palette")
        self.resize(560, 420)
        self._init_ui()
        self._apply_filter("")

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        ico_lbl = QLabel()
        ico_lbl.setPixmap(load_svg_icon("ui_command.svg", "#60a5fa", 16).pixmap(QSize(16, 16)))
        hdr.addWidget(ico_lbl)
        title = QLabel(i18n.tr("chat.cmd_palette_hdr", "Hızlı Komut Paleti"))
        title.setProperty("role", "section-title")
        hint = QLabel(i18n.tr("chat.cmd_palette_hint", "↑/↓ Seç  •  Enter Çalıştır  •  Esc Kapat"))
        hint.setProperty("role", "muted")
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(hint)
        lay.addLayout(hdr)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            i18n.tr(
                "chat.cmd_palette_placeholder",
                "Sekme, model, tema veya aksiyon ara (örn: sohbet, doktor, tema, yükle)...",
            )
        )
        self.search_input.textChanged.connect(self._apply_filter)
        self.search_input.installEventFilter(self)
        lay.addWidget(self.search_input)

        self.results_list = QListWidget()
        self.results_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results_list.itemActivated.connect(self._run_item)
        self.results_list.itemClicked.connect(self._run_item)
        lay.addWidget(self.results_list, 1)

        self.count_lbl = QLabel("")
        self.count_lbl.setProperty("role", "muted")
        lay.addWidget(self.count_lbl)

        self.search_input.setFocus()

    def _apply_filter(self, text: str):
        tokens = [t for t in (text or "").strip().lower().split() if t]
        self._filtered = []
        for act in self._all_actions:
            hay = " ".join(
                str(act.get(k) or "") for k in ("title", "subtitle", "category", "keywords")
            ).lower()
            if all(tok in hay for tok in tokens):
                self._filtered.append(act)

        self.results_list.clear()
        for act in self._filtered:
            cat = str(act.get("category") or "")
            title = str(act.get("title") or "")
            sub = str(act.get("subtitle") or "")
            label = f"[{cat}]  {title}" + (f"  —  {sub}" if sub else "")
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, act)
            self.results_list.addItem(it)

        if self.results_list.count() > 0:
            self.results_list.setCurrentRow(0)
        self.count_lbl.setText(
            i18n.pick(f"{len(self._filtered)} komut", f"{len(self._filtered)} commands")
        )

    def _run_item(self, item: QListWidgetItem):
        if item is None:
            return
        act = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(act, dict):
            self._selected_action = act
            self.accept()
            cb = act.get("callback")
            if callable(cb):
                cb()

    def eventFilter(self, obj, event):
        if obj is self.search_input and isinstance(event, QKeyEvent) and event.type() == event.Type.KeyPress:
            key = event.key()
            cnt = self.results_list.count()
            if key == Qt.Key.Key_Down and cnt > 0:
                self.results_list.setCurrentRow((self.results_list.currentRow() + 1) % cnt)
                return True
            if key == Qt.Key.Key_Up and cnt > 0:
                self.results_list.setCurrentRow((self.results_list.currentRow() - 1) % cnt)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and cnt > 0:
                self._run_item(self.results_list.currentItem())
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, event)
