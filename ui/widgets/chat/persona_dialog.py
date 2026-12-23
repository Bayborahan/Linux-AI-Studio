"""Özel Asistan Kişilikleri (Custom System Prompt Personas) yönetim penceresi."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


def get_custom_personas(config) -> list[dict]:
    """ConfigManager'dan geçerli özel asistan kişiliklerini döndürür."""
    raw = config.get("custom_personas", []) if config is not None else []
    out = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                prompt = str(item.get("prompt") or "").strip()
                if name and prompt:
                    out.append({"name": name, "prompt": prompt})
    return out


def save_custom_personas(config, personas: list[dict]):
    if config is None:
        return
    clean = []
    for p in personas:
        if isinstance(p, dict):
            name = str(p.get("name") or "").strip()
            prompt = str(p.get("prompt") or "").strip()
            if name and prompt:
                clean.append({"name": name, "prompt": prompt})
    config.set("custom_personas", clean)


class PersonaManagerDialog(QDialog):
    """Kullanıcının kendi özel asistan kişiliklerini oluşturup yönetmesini sağlar."""

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self._personas = get_custom_personas(config)
        self._current_idx = -1
        self.setWindowTitle(i18n.pick("Özel Asistan Kişilikleri", "Custom Assistant Personas"))
        self.resize(680, 440)
        self._init_ui()
        self._reload_list()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        info = QLabel(
            i18n.pick(
                "Sohbetteki Şablon menüsünde görünecek kendi sistem prompt / uzmanlık profillerini oluşturabilirsin "
                "(örn: Film Çevirmeni, Rust Uzmanı, Linux Kernel Hata Ayıklayıcı).",
                "Create your own system prompt personas that appear in the Chat Template dropdown "
                "(e.g., Subtitle Translator, Rust Expert, Linux Kernel Debugger).",
            )
        )
        info.setProperty("role", "muted")
        info.setWordWrap(True)
        root.addWidget(info)

        body = QHBoxLayout()
        body.setSpacing(12)

        # Sol liste
        left = QVBoxLayout()
        left.setSpacing(6)
        self.list_widget = QListWidget()
        self.list_widget.setMinimumWidth(200)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        left.addWidget(self.list_widget, 1)

        l_btns = QHBoxLayout()
        self.btn_new = QPushButton(i18n.tr("chat.persona_new", "Yeni"))
        self.btn_new.setProperty("class", "mini-btn")
        self.btn_new.setIcon(load_svg_icon("ui_plus.svg", "#60a5fa", 12))
        self.btn_new.clicked.connect(self._new_persona)
        self.btn_del = QPushButton(i18n.tr("chat.persona_delete", "Sil"))
        self.btn_del.setProperty("class", "mini-btn")
        self.btn_del.setIcon(load_svg_icon("music_trash.svg", "#f85149", 12))
        self.btn_del.clicked.connect(self._delete_persona)
        l_btns.addWidget(self.btn_new)
        l_btns.addWidget(self.btn_del)
        left.addLayout(l_btns)
        body.addLayout(left, 35)

        # Sağ düzenleyici
        right_w = QWidget()
        right = QVBoxLayout(right_w)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)

        right.addWidget(QLabel(i18n.pick("Kişilik Adı:", "Persona Name:")))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(i18n.pick("Örn: Sinema & Altyazı Çevirmeni", "e.g. Cinema & Subtitle Translator"))
        right.addWidget(self.name_edit)

        right.addWidget(QLabel(i18n.pick("Sistem Promptu (Talimatlar):", "System Prompt (Instructions):")))
        self.prompt_edit = QTextEdit()
        self.prompt_edit.setPlaceholderText(
            i18n.pick(
                "Örn: Sen doğal, akıcı ve kültürel deyimleri koruyan profesyonel bir Türkçe film çevirmenisin...",
                "e.g. You are a natural, fluent subtitle translator who preserves idioms and tone...",
            )
        )
        right.addWidget(self.prompt_edit, 1)

        r_btns = QHBoxLayout()
        r_btns.addStretch()
        self.btn_save = QPushButton(i18n.pick("Kaydet", "Save"))
        self.btn_save.setProperty("class", "primary-btn")
        self.btn_save.clicked.connect(self._save_current)
        self.btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        self.btn_close.clicked.connect(self.accept)
        r_btns.addWidget(self.btn_save)
        r_btns.addWidget(self.btn_close)
        right.addLayout(r_btns)

        body.addWidget(right_w, 65)
        root.addLayout(body, 1)

    def _reload_list(self, select_idx: int = -1):
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for p in self._personas:
            self.list_widget.addItem(f"✨ {p['name']}")
        self.list_widget.blockSignals(False)
        if 0 <= select_idx < len(self._personas):
            self.list_widget.setCurrentRow(select_idx)
            self._on_row_changed(select_idx)
        elif self._personas:
            self.list_widget.setCurrentRow(0)
            self._on_row_changed(0)
        else:
            self._current_idx = -1
            self.name_edit.clear()
            self.prompt_edit.clear()

    def _on_row_changed(self, row: int):
        if 0 <= row < len(self._personas):
            self._current_idx = row
            self.name_edit.setText(self._personas[row]["name"])
            self.prompt_edit.setPlainText(self._personas[row]["prompt"])
        else:
            self._current_idx = -1

    def _new_persona(self):
        self._current_idx = -1
        self.list_widget.clearSelection()
        self.name_edit.clear()
        self.prompt_edit.clear()
        self.name_edit.setFocus()

    def _save_current(self):
        name = self.name_edit.text().strip()
        prompt = self.prompt_edit.toPlainText().strip()
        if not name or not prompt:
            QMessageBox.information(
                self,
                i18n.pick("Eksik Bilgi", "Missing Fields"),
                i18n.pick("Lütfen hem kişilik adını hem de sistem promptunu girin.", "Please enter both a persona name and a system prompt."),
            )
            return
        entry = {"name": name, "prompt": prompt}
        if 0 <= self._current_idx < len(self._personas):
            self._personas[self._current_idx] = entry
            sel = self._current_idx
        else:
            self._personas.append(entry)
            sel = len(self._personas) - 1
        save_custom_personas(self.config, self._personas)
        self._reload_list(select_idx=sel)

    def _delete_persona(self):
        if not (0 <= self._current_idx < len(self._personas)):
            return
        self._personas.pop(self._current_idx)
        save_custom_personas(self.config, self._personas)
        self._reload_list()
