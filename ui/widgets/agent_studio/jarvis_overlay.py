"""
Linux AI Studio — Yüzen Jarvis Mini Komut Çubuğu (Ctrl+Shift+Space)
Uygulama tepsideyken bile tüm pencerelerin üstünde açılıp sesli komut (Jarvis),
ekran görüntüsü analizi (Vision) veya hızlı yerel LLM sorusu çalıştırır.
"""
import base64
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from core.agent_studio.graph_engine import _call_local_llm_chat
from core.agent_studio.jarvis_voice import JarvisVoiceController, capture_screen_to_png
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class _JarvisAskWorker(QThread):
    finished_reply = pyqtSignal(bool, str)

    def __init__(self, prompt: str, image_path: str = "", gateway=None, llm_engine=None, parent=None):
        super().__init__(parent)
        self._prompt = prompt
        self._img = image_path
        self._gw = gateway
        self._llm = llm_engine

    def run(self):
        b64 = ""
        if self._img and Path(self._img).is_file():
            try:
                b64 = base64.b64encode(Path(self._img).read_bytes()).decode("ascii")
            except Exception:
                b64 = ""
        ok, reply = _call_local_llm_chat(
            prompt=self._prompt,
            system_prompt="Sen kullanıcının masaüstü Jarvis asistanısın. Kısa, net, doğrudan ve eyleme dönük yanıt ver.",
            temperature=0.45,
            max_tokens=700,
            image_b64=b64,
            gateway=self._gw,
            llm_engine=self._llm,
        )
        self.finished_reply.emit(ok, reply)


class JarvisFloatingBar(QDialog):
    """Her pencerenin üstünde açılan kompakt Jarvis Spotlight komut & ekran asistanı."""
    open_agent_studio_requested = pyqtSignal()

    def __init__(self, llm_engine=None, gateway=None, voice_controller: JarvisVoiceController = None, parent=None):
        super().__init__(parent)
        self.llm_engine = llm_engine
        self.gateway = gateway
        self.voice = voice_controller or JarvisVoiceController(parent=self)
        self._attached_screen = ""
        self._ask_worker = None

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(640)
        self._init_ui()
        self.voice.state_changed.connect(self._on_voice_state)
        self.voice.transcript_ready.connect(self._on_voice_transcript)

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: rgba(13, 18, 32, 244); border: 1.5px solid #38bdf8; border-radius: 14px; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        # Üst çubuk
        top = QHBoxLayout()
        top.setSpacing(6)
        badge = QLabel("⚡ JARVIS")
        badge.setStyleSheet(
            "background: #1d4ed8; color: #ffffff; border-radius: 6px; padding: 2px 8px; font-weight: 700; font-size: 11px;"
        )
        top.addWidget(badge)

        self.status_lbl = QLabel(i18n.pick("Hazır — sor, konuş veya ekranı göster (ESC kapatır)", "Ready — ask, speak, or capture screen (ESC to close)"))
        self.status_lbl.setProperty("role", "model-meta")
        top.addWidget(self.status_lbl, 1)

        self.tts_chk = QCheckBox(i18n.pick("Sesli Yanıt", "Speak"))
        self.tts_chk.setChecked(True)
        top.addWidget(self.tts_chk)

        b_close = QPushButton()
        b_close.setFixedSize(24, 24)
        b_close.setProperty("class", "mini-btn")
        b_close.setIcon(load_svg_icon("ui_close.svg", "#94a3b8", 12))
        b_close.clicked.connect(self.hide)
        top.addWidget(b_close)
        lay.addLayout(top)

        # Girdi + Ses + Ekranı Gör satırı
        row = QHBoxLayout()
        row.setSpacing(6)

        self.mic_btn = QPushButton()
        self.mic_btn.setFixedSize(34, 34)
        self.mic_btn.setProperty("class", "mini-btn")
        self.mic_btn.setIcon(load_svg_icon("ui_mic.svg", "#38bdf8", 16))
        self.mic_btn.setToolTip(i18n.pick("Sesli komut ver (Jarvis)", "Voice command (Jarvis)"))
        self.mic_btn.clicked.connect(lambda: self.voice.start_listening(max_seconds=8))
        row.addWidget(self.mic_btn)

        self.vision_btn = QPushButton()
        self.vision_btn.setFixedSize(34, 34)
        self.vision_btn.setProperty("class", "mini-btn")
        self.vision_btn.setIcon(load_svg_icon("photo_eye.svg", "#c084fc", 16))
        self.vision_btn.setToolTip(i18n.pick("Ekranı Yakala & Vision LLM'e Gönder", "Capture Screen for Vision LLM"))
        self.vision_btn.clicked.connect(self._capture_screen)
        row.addWidget(self.vision_btn)

        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(i18n.pick("Jarvis'e bir şey sor veya komut ver (Enter)...", "Ask Jarvis anything or run a command (Enter)..."))
        self.input_edit.setFixedHeight(34)
        self.input_edit.returnPressed.connect(self._submit_prompt)
        row.addWidget(self.input_edit, 1)

        self.send_btn = QPushButton()
        self.send_btn.setFixedSize(36, 34)
        self.send_btn.setProperty("class", "primary-btn")
        self.send_btn.setIcon(load_svg_icon("ui_send.svg", "#ffffff", 15))
        self.send_btn.clicked.connect(self._submit_prompt)
        row.addWidget(self.send_btn)
        lay.addLayout(row)

        self.reply_box = QTextEdit()
        self.reply_box.setReadOnly(True)
        self.reply_box.setFixedHeight(140)
        self.reply_box.setVisible(False)
        lay.addWidget(self.reply_box)

        outer.addWidget(card)

    def show_centered(self):
        scr = self.screen()
        if scr is not None:
            g = scr.availableGeometry()
            self.move(g.center().x() - self.width() // 2, g.top() + int(g.height() * 0.16))
        self.show()
        self.raise_()
        self.activateWindow()
        self.input_edit.setFocus()
        self.input_edit.selectAll()

    def _capture_screen(self):
        was_vis = self.isVisible()
        if was_vis:
            self.hide()
        ok, fp, err = capture_screen_to_png()
        if was_vis:
            self.show_centered()
        if ok:
            self._attached_screen = fp
            self.status_lbl.setText(i18n.pick("👁 Ekran görüntüsü eklendi — sorunuzu yazıp Enter'a basın", "👁 Screen attached — type your question and press Enter"))
            if not self.input_edit.text().strip():
                self.input_edit.setText(i18n.pick("Ekranda ne görüyorsun? Varsa hatayı çöz.", "What is on my screen? Fix any error shown."))
                self.input_edit.selectAll()
        else:
            self.status_lbl.setText(f"⚠ {err}")

    @pyqtSlot(str, str)
    def _on_voice_state(self, st: str, msg: str):
        self.status_lbl.setText(msg)
        self.mic_btn.setIcon(load_svg_icon("ui_mic.svg", "#ef4444" if st == "listening" else "#38bdf8", 16))

    @pyqtSlot(str)
    def _on_voice_transcript(self, text: str):
        self.input_edit.setText(text)
        self._submit_prompt()

    def _submit_prompt(self):
        q = self.input_edit.text().strip()
        if not q:
            return
        self.send_btn.setEnabled(False)
        self.status_lbl.setText(i18n.pick("🧠 Jarvis düşünüyor...", "🧠 Jarvis is thinking..."))
        img_p = self._attached_screen
        self._attached_screen = ""
        self._ask_worker = _JarvisAskWorker(q, image_path=img_p, gateway=self.gateway, llm_engine=self.llm_engine, parent=self)
        self._ask_worker.finished_reply.connect(self._on_reply)
        self._ask_worker.start()

    @pyqtSlot(bool, str)
    def _on_reply(self, ok: bool, reply: str):
        self.send_btn.setEnabled(True)
        self.reply_box.setVisible(True)
        self.reply_box.setPlainText(reply)
        self.adjustSize()
        self.status_lbl.setText(i18n.pick("✓ Yanıt hazır", "✓ Reply ready") if ok else i18n.pick("⚠ Hata", "⚠ Error"))
        if ok and self.tts_chk.isChecked():
            self.voice.speak_reply(reply)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.voice.stop_all()
            self.hide()
            return
        super().keyPressEvent(event)
