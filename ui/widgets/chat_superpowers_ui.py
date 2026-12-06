"""
Linux AI Studio — Sohbet Süper Güç Arayüz Bileşenleri:
  - InlineDataLabCard: Python Veri Laboratuvarı grafik + çıktı + kaydet kartı
  - InlineCouncilCard: AI Konsey (Mimar + Güvenlik Denetçisi + Hakem Sentezi) kartı
  - InlineTimestampJumpBar: Tıklanabilir [MM:SS] zaman damgası atlama çubuğu
  - MemoryManagerDialog: Kalıcı Uzun Süreli Kullanıcı Hafızası yönetim penceresi
  - MacroManagerDialog: Özel /komut Makro Zincirleri yönetim ve hızlı çalıştırma penceresi
"""
import os
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QSizePolicy, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from core.chat_macros import ChatMacroManager
from core.chat_memory import MEMORY_CATEGORIES, UserMemoryStore
from core.i18n import i18n


class InlineDataLabCard(QFrame):
    """Sohbet içinde Python Veri Laboratuvarı grafiklerini ve hesaplanan istatistikleri gösterir."""

    def __init__(self, result: dict, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.result = dict(result or {})

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        ok = bool(self.result.get("ok"))
        title = self.result.get("title") or i18n.pick("Python Veri Laboratuvarı", "Python Data Lab")
        elapsed = self.result.get("elapsed_sec", 0)
        t_lbl = QLabel(f"📊 {title}  •  {'✓' if ok else '⚠'} ({elapsed}s)")
        t_lbl.setProperty("role", "section-title")
        t_lbl.setWordWrap(True)
        hdr.addWidget(t_lbl, 1)

        self.code_toggle_btn = QPushButton(i18n.pick("Kodu Göster", "Show Code"))
        self.code_toggle_btn.setProperty("class", "mini-btn")
        self.code_toggle_btn.setCheckable(True)
        self.code_toggle_btn.toggled.connect(self._toggle_code)
        hdr.addWidget(self.code_toggle_btn)

        out_dir = self.result.get("output_dir", "")
        if out_dir and os.path.isdir(out_dir):
            b_dir = QPushButton("📂")
            b_dir.setProperty("class", "mini-btn")
            b_dir.setFixedWidth(30)
            b_dir.setToolTip(i18n.pick("Çıktı Klasörünü Aç", "Open Output Folder"))
            b_dir.clicked.connect(lambda: subprocess.Popen(["xdg-open", out_dir], start_new_session=True))
            hdr.addWidget(b_dir)
        lay.addLayout(hdr)

        # Üretilen grafikler (PNG / SVG)
        for chart_path in (self.result.get("charts") or [])[:4]:
            if not os.path.isfile(chart_path):
                continue
            pix = QPixmap(chart_path)
            if not pix.isNull():
                img_lbl = QLabel()
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                img_lbl.setPixmap(pix.scaledToWidth(min(640, pix.width()), Qt.TransformationMode.SmoothTransformation))
                img_lbl.setStyleSheet("background: #0d1117; border-radius: 8px; padding: 6px;")
                lay.addWidget(img_lbl)

                c_row = QHBoxLayout()
                c_name = QLabel(os.path.basename(chart_path))
                c_name.setProperty("role", "muted")
                b_save = QPushButton(i18n.pick("💾 Grafiği Kaydet", "💾 Save Chart"))
                b_save.setProperty("class", "mini-btn")
                b_save.clicked.connect(lambda _c, p=chart_path: self._save_file_as(p))
                c_row.addWidget(c_name, 1)
                c_row.addWidget(b_save)
                lay.addLayout(c_row)

        stdout = (self.result.get("stdout") or "").strip()
        stderr = (self.result.get("stderr") or self.result.get("error") or "").strip()
        if stdout:
            out_box = QPlainTextEdit(stdout[:3000])
            out_box.setReadOnly(True)
            out_box.setMaximumHeight(140)
            lay.addWidget(out_box)
        if stderr and not ok:
            err_lbl = QLabel(f"⚠ {stderr[:600]}")
            err_lbl.setWordWrap(True)
            err_lbl.setStyleSheet("color: #f87171;")
            lay.addWidget(err_lbl)

        self.code_box = QPlainTextEdit(self.result.get("code") or "")
        self.code_box.setReadOnly(True)
        self.code_box.setMaximumHeight(180)
        self.code_box.setVisible(False)
        lay.addWidget(self.code_box)

    def _toggle_code(self, checked: bool):
        self.code_box.setVisible(checked)
        self.code_toggle_btn.setText(i18n.pick("Kodu Gizle", "Hide Code") if checked else i18n.pick("Kodu Göster", "Show Code"))

    def _save_file_as(self, src_path: str):
        dst, _ = QFileDialog.getSaveFileName(
            self,
            i18n.pick("Grafiği Kaydet", "Save Chart"),
            os.path.join(os.path.expanduser("~"), os.path.basename(src_path)),
        )
        if dst:
            try:
                shutil.copy2(src_path, dst)
            except Exception:
                pass


class InlineCouncilCard(QFrame):
    """Sohbet içinde 3 uzman bakış açılı (Mimar + Denetçi + Hakem Sentezi) AI Konsey kartı."""

    def __init__(self, question: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._texts = {"architect": "", "critic": "", "judge": ""}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        self.title_lbl = QLabel(f"⚔️ {i18n.pick('AI KONSEYİ', 'AI COUNCIL')} — {(question or '')[:72]}")
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        self.status_lbl = QLabel(i18n.pick("⏳ Konsey toplanıyor...", "⏳ Convening council..."))
        self.status_lbl.setProperty("class", "badge-live")
        hdr.addWidget(self.title_lbl, 1)
        hdr.addWidget(self.status_lbl)
        lay.addLayout(hdr)

        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(210)
        self._views = {}
        role_defs = [
            ("judge", i18n.pick("⚖️ Hakem Sentezi", "⚖️ Final Synthesis")),
            ("architect", i18n.pick("🏗️ Mimar", "🏗️ Architect")),
            ("critic", i18n.pick("🛡️ Güvenlik & Risk", "🛡️ Security & Risk")),
        ]
        for key, label in role_defs:
            tb = QTextBrowser()
            tb.setOpenExternalLinks(True)
            tb.setPlaceholderText(i18n.pick("Bekleniyor...", "Waiting..."))
            self._views[key] = tb
            self.tabs.addTab(tb, label)
        lay.addWidget(self.tabs)

        foot = QHBoxLayout()
        foot.addStretch()
        b_copy = QPushButton(i18n.pick("📋 Hakem Sentezini Kopyala", "📋 Copy Synthesis"))
        b_copy.setProperty("class", "mini-btn")
        b_copy.clicked.connect(self._copy_synthesis)
        foot.addWidget(b_copy)
        lay.addLayout(foot)

    def set_status(self, text: str):
        self.status_lbl.setText(text)

    def set_role_text(self, role_key: str, text: str, select_tab: bool = False):
        self._texts[role_key] = text or ""
        tb = self._views.get(role_key)
        if tb is not None:
            tb.setMarkdown(text or "")
            if select_tab:
                idx = self.tabs.indexOf(tb)
                if idx >= 0:
                    self.tabs.setCurrentIndex(idx)

    def get_synthesis(self) -> str:
        return self._texts.get("judge", "")

    def _copy_synthesis(self):
        txt = self._texts.get("judge") or self._texts.get("architect") or ""
        if txt:
            QApplication.clipboard().setText(txt)


class InlineTimestampJumpBar(QFrame):
    """Transkript/video özetindeki [MM:SS] zaman damgalarını tıklanabilir atlama butonlarına çevirir."""
    jump_requested = pyqtSignal(int)

    def __init__(self, timestamps: list, parent=None):
        super().__init__(parent)
        self.setProperty("class", "settings-group")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        hdr = QLabel(i18n.pick("⏱ Zaman Damgaları (Tıkla → Oynatıcıda O Saniyeye Atla)", "⏱ Timestamps (Click → Seek Player)"))
        hdr.setProperty("role", "model-meta")
        lay.addWidget(hdr)

        row = QHBoxLayout()
        row.setSpacing(5)
        for item in (timestamps or [])[:8]:
            ts = item.get("ts", "00:00")
            sec = int(item.get("seconds", 0))
            lbl = item.get("label", "")
            btn = QPushButton(f"▶ {ts}" + (f" • {lbl[:22]}" if lbl else ""))
            btn.setProperty("class", "quick-filter-pill")
            btn.clicked.connect(lambda _c, s=sec: self.jump_requested.emit(s))
            row.addWidget(btn)
        row.addStretch()
        lay.addLayout(row)


class MemoryManagerDialog(QDialog):
    """Kullanıcının kalıcı uzun süreli hafıza kayıtlarını görüntüleyip yönettiği pencere."""

    def __init__(self, memory_store: UserMemoryStore, auto_inject: bool = True, parent=None):
        super().__init__(parent)
        self.store = memory_store
        self.setWindowTitle(i18n.pick("🧠 Kalıcı Kullanıcı Hafızası", "🧠 Persistent User Memory"))
        self.resize(620, 480)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        info = QLabel(i18n.pick(
            "Yerel model sohbetler arasında bu bilgileri hatırlar. Her kayıt yalnızca sizin bilgisayarınızdaki SQLite dosyasında tutulur.",
            "Your local model remembers these facts across chats. All records stay 100% local in SQLite on your machine.",
        ))
        info.setWordWrap(True)
        info.setProperty("role", "muted")
        lay.addWidget(info)

        self.chk_auto = QCheckBox(i18n.pick("Hafızayı tüm sohbetlere otomatik enjekte et", "Auto-inject memory into all chats"))
        self.chk_auto.setChecked(bool(auto_inject))
        lay.addWidget(self.chk_auto)

        add_row = QHBoxLayout()
        self.cat_combo = QComboBox()
        for k, lbl in MEMORY_CATEGORIES:
            self.cat_combo.addItem(lbl, k)
        self.fact_edit = QLineEdit()
        self.fact_edit.setPlaceholderText(i18n.pick("Yeni bilgi ekle (örn: Arch Linux kullanıyorum, Python ve Rust severim)...", "Add a new fact..."))
        b_add = QPushButton(i18n.pick("+ Ekle", "+ Add"))
        b_add.setProperty("class", "primary-btn")
        b_add.clicked.connect(self._add_fact)
        add_row.addWidget(self.cat_combo)
        add_row.addWidget(self.fact_edit, 1)
        add_row.addWidget(b_add)
        lay.addLayout(add_row)

        self.list_w = QListWidget()
        lay.addWidget(self.list_w, 1)

        btns = QHBoxLayout()
        b_del = QPushButton(i18n.pick("🗑 Seçiliyi Sil", "🗑 Delete Selected"))
        b_del.setProperty("class", "mini-btn")
        b_del.clicked.connect(self._delete_selected)
        b_clr = QPushButton(i18n.pick("Tümünü Temizle", "Clear All"))
        b_clr.setProperty("class", "mini-btn")
        b_clr.clicked.connect(self._clear_all)
        b_ok = QPushButton(i18n.pick("Kapat", "Close"))
        b_ok.setProperty("class", "primary-btn")
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_del)
        btns.addWidget(b_clr)
        btns.addStretch()
        btns.addWidget(b_ok)
        lay.addLayout(btns)

        self._reload()

    def _reload(self):
        self.list_w.clear()
        for m in self.store.list_memories(limit=200):
            it = QListWidgetItem(f"[{m['category']}]  {m['fact']}")
            it.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.list_w.addItem(it)

    def _add_fact(self):
        txt = self.fact_edit.text().strip()
        if not txt:
            return
        cat = self.cat_combo.currentData() or "notes"
        self.store.add_memory(txt, category=cat, source="manual")
        self.fact_edit.clear()
        self._reload()

    def _delete_selected(self):
        it = self.list_w.currentItem()
        if it is None:
            return
        mid = it.data(Qt.ItemDataRole.UserRole)
        if mid is not None:
            self.store.delete_memory(int(mid))
            self._reload()

    def _clear_all(self):
        ans = QMessageBox.question(
            self,
            i18n.pick("Hafızayı Temizle", "Clear Memory"),
            i18n.pick("Tüm kalıcı hafıza kayıtları silinsin mi?", "Delete all persistent user memories?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.store.clear_all()
            self._reload()


class MacroManagerDialog(QDialog):
    """Özel /komut makro zincirlerini listeler, tek tıkla çalıştırır ve yeni makro ekler."""
    run_macro_requested = pyqtSignal(str)

    def __init__(self, macro_mgr: ChatMacroManager, parent=None):
        super().__init__(parent)
        self.mgr = macro_mgr
        self.setWindowTitle(i18n.pick("⚡ /komut Makro Zincirleri", "⚡ /command Macro Workflows"))
        self.resize(660, 500)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        hint = QLabel(i18n.pick(
            "Sohbet kutusuna doğrudan `/film-gecesi`, `/sabah-brifing`, `/sistem-doktoru`, `/derin-arastir <konu>`, `/youtube <url>`, `/konsey <soru>` yazabilir veya buradan tek tıkla başlatabilirsiniz.",
            "Type `/film-gecesi`, `/sabah-brifing`, `/sistem-doktoru`, `/derin-arastir <topic>`, `/youtube <url>`, `/konsey <question>` directly in Chat, or launch/create macros below.",
        ))
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        lay.addWidget(hint)

        self.list_w = QListWidget()
        self.list_w.itemDoubleClicked.connect(self._run_selected)
        lay.addWidget(self.list_w, 1)

        # Yeni özel makro formu
        form_box = QFrame()
        form_box.setProperty("class", "settings-group")
        fl = QVBoxLayout(form_box)
        fl.setContentsMargins(8, 8, 8, 8)
        fl.setSpacing(6)
        r1 = QHBoxLayout()
        self.cmd_edit = QLineEdit(); self.cmd_edit.setPlaceholderText("/ozel-komut")
        self.title_edit = QLineEdit(); self.title_edit.setPlaceholderText(i18n.pick("Başlık", "Title"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Sohbet", "chat")
        self.mode_combo.addItem("AI Konsey", "council")
        r1.addWidget(self.cmd_edit, 1)
        r1.addWidget(self.title_edit, 2)
        r1.addWidget(self.mode_combo)
        fl.addLayout(r1)

        self.prompt_edit = QLineEdit()
        self.prompt_edit.setPlaceholderText(i18n.pick("İstem şablonu ({arg} parametresini kullanabilirsiniz)...", "Prompt template (you can use {arg})..."))
        r2 = QHBoxLayout()
        r2.addWidget(self.prompt_edit, 1)
        b_save = QPushButton(i18n.pick("+ Makro Kaydet", "+ Save Macro"))
        b_save.setProperty("class", "primary-btn")
        b_save.clicked.connect(self._save_custom)
        r2.addWidget(b_save)
        fl.addLayout(r2)
        lay.addWidget(form_box)

        btns = QHBoxLayout()
        b_run = QPushButton(i18n.pick("▶ Seçiliyi Çalıştır", "▶ Run Selected"))
        b_run.setProperty("class", "primary-btn")
        b_run.clicked.connect(self._run_selected)
        b_del = QPushButton(i18n.pick("🗑 Özel Makroyu Sil", "🗑 Delete Custom"))
        b_del.setProperty("class", "mini-btn")
        b_del.clicked.connect(self._delete_selected)
        b_close = QPushButton(i18n.pick("Kapat", "Close"))
        b_close.setProperty("class", "mini-btn")
        b_close.clicked.connect(self.accept)
        btns.addWidget(b_run)
        btns.addWidget(b_del)
        btns.addStretch()
        btns.addWidget(b_close)
        lay.addLayout(btns)

        self._reload()

    def _reload(self):
        self.list_w.clear()
        for m in self.mgr.list_macros():
            tag = "" if m.get("builtin") else " ★"
            txt = f"{m['command']}{tag}  —  {m['title']}\n    {m.get('description') or m.get('prompt', '')[:90]}"
            it = QListWidgetItem(txt)
            it.setData(Qt.ItemDataRole.UserRole, m)
            self.list_w.addItem(it)

    def _run_selected(self):
        it = self.list_w.currentItem()
        if it is None:
            return
        m = it.data(Qt.ItemDataRole.UserRole) or {}
        cmd = m.get("command", "")
        if cmd:
            self.run_macro_requested.emit(cmd)
            self.accept()

    def _save_custom(self):
        res = self.mgr.save_custom_macro(
            self.cmd_edit.text(),
            self.title_edit.text(),
            self.prompt_edit.text(),
            mode=self.mode_combo.currentData() or "chat",
        )
        if res.get("ok"):
            self.cmd_edit.clear(); self.title_edit.clear(); self.prompt_edit.clear()
            self._reload()

    def _delete_selected(self):
        it = self.list_w.currentItem()
        if it is None:
            return
        m = it.data(Qt.ItemDataRole.UserRole) or {}
        if not m.get("builtin") and m.get("command"):
            self.mgr.delete_custom_macro(m["command"])
            self._reload()
