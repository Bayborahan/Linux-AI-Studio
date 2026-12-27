"""Sohbet mesaj balonları: UserTurnWidget ve zengin bloklu AssistantTurnWidget."""
import os
import re
import time

from PyQt6.QtCore import QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.chat_renderers import parse_tabular_data, render_mermaid_to_svg
from core.i18n import i18n
from core.local_tts import LocalTTSSpeaker
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.chat.code_and_svg_cards import CodeBlockCard, InlineSvgCard
from ui.widgets.chat.paint_canvas import InlinePaintCanvas, parse_paint_commands, split_unfenced_paint_segments
from ui.widgets.chat.rich_cards import (
    InlineDiffCard,
    InlineMathCard,
    InlineMermaidCard,
    InlineTableCard,
    StudioBridgeCard,
)
from ui.widgets.chat.terminal_card import ThinkingCard


_BARE_URL_RE = re.compile(r"(?<!\()(?<!<)(?<!\[)(https?://[^\s<>)\]]+)", re.IGNORECASE)


def _autolink_bare_urls(md_text: str) -> str:
    """Markdown içinde köşeli parantezsiz yazılmış çıplak http/https URL'lerini tıklanabilir bağlantıya çevirir."""
    if not md_text or "http" not in md_text.lower():
        return md_text or ""

    def _repl(m):
        raw = m.group(1)
        # Cümle sonundaki noktalama işaretlerini link dışına çıkar
        trail = ""
        while raw and raw[-1] in ".,;:!?)":
            trail = raw[-1] + trail
            raw = raw[:-1]
        if not raw:
            return m.group(0)
        return f"[{raw}]({raw}){trail}"

    # Mevcut [etiket](url) bloklarını bozmadan yalnızca dışarıdaki çıplak URL'leri dönüştür
    parts = re.split(r"(\[[^\]]+\]\([^)]+\))", md_text)
    for i in range(0, len(parts), 2):
        parts[i] = _BARE_URL_RE.sub(_repl, parts[i])
    return "".join(parts)


def _open_chat_url(url: str) -> bool:
    """Sohbet içindeki güvenli web / dosya / magnet bağlantılarını sistem tarayıcısında veya uygulamasında açar."""
    u = (url or "").strip()
    if not u:
        return False
    low = u.lower()
    if not low.startswith(("http://", "https://", "mailto:", "magnet:", "file://")):
        return False
    qurl = QUrl(u)
    if QDesktopServices.openUrl(qurl):
        return True
    try:
        import shutil
        import subprocess
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", u], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except Exception:
        pass
    return False


class UserTurnWidget(QWidget):
    delete_requested = pyqtSignal(str)
    edit_requested = pyqtSignal(str)
    fork_requested = pyqtSignal(str)

    def __init__(
        self,
        msg_id: str,
        display_text: str,
        img_path: str = None,
        attachments: list = None,
        timestamp: str = "",
        img_paths: list = None,
        parent=None,
    ):
        super().__init__(parent)
        self.msg_id = msg_id

        wl = QVBoxLayout(self)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(3)

        bubble_frame = QFrame()
        bubble_frame.setProperty("class", "user-bubble-frame")
        bf = QVBoxLayout(bubble_frame)
        bf.setContentsMargins(12, 9, 12, 9)
        bf.setSpacing(6)

        all_imgs = []
        for p in (img_paths or []):
            if p and os.path.isfile(p) and p not in all_imgs:
                all_imgs.append(p)
        if img_path and os.path.isfile(img_path) and img_path not in all_imgs:
            all_imgs.insert(0, img_path)

        if len(all_imgs) == 1:
            pix = QPixmap(all_imgs[0])
            if not pix.isNull():
                im_lbl = QLabel()
                im_lbl.setPixmap(pix.scaledToWidth(220, Qt.TransformationMode.SmoothTransformation))
                im_lbl.setToolTip(os.path.basename(all_imgs[0]))
                bf.addWidget(im_lbl)
        elif len(all_imgs) > 1:
            img_grid = QGridLayout()
            img_grid.setContentsMargins(0, 0, 0, 0)
            img_grid.setSpacing(6)
            for idx, ip in enumerate(all_imgs):
                pix = QPixmap(ip)
                if not pix.isNull():
                    im_lbl = QLabel()
                    im_lbl.setPixmap(pix.scaled(140, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    im_lbl.setToolTip(os.path.basename(ip))
                    img_grid.addWidget(im_lbl, idx // 3, idx % 3)
            bf.addLayout(img_grid)

        if attachments:
            att_grid = QGridLayout()
            att_grid.setContentsMargins(0, 0, 0, 0)
            att_grid.setSpacing(4)
            for idx, fn in enumerate(attachments):
                c = QLabel(f"📎 {fn}")
                c.setProperty("class", "file-chip")
                att_grid.addWidget(c, idx // 3, idx % 3)
            bf.addLayout(att_grid)

        txt_lbl = QLabel(display_text)
        txt_lbl.setProperty("role", "user-chat-body")
        txt_lbl.setWordWrap(True)
        txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bf.addWidget(txt_lbl)
        bubble_frame.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

        h = QHBoxLayout()
        h.addStretch()
        h.addWidget(bubble_frame)
        wl.addLayout(h)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 14, 0)
        foot.setSpacing(5)
        foot.addStretch()

        est_tok = max(1, len(display_text) // 4)
        ts = timestamp or time.strftime("%H:%M")
        u_stat = QLabel(f"~{est_tok} token • {ts}")
        u_stat.setProperty("role", "bubble-stats")
        foot.addWidget(u_stat)

        b_edit = QPushButton()
        b_edit.setProperty("class", "msg-action-btn")
        b_edit.setIcon(load_svg_icon("ui_edit.svg", "#94a3b8", 13))
        b_edit.setToolTip(i18n.tr("chat.msg_edit_tip", "Mesajı düzenle ve buradan yeniden gönder"))
        b_edit.clicked.connect(lambda: self.edit_requested.emit(self.msg_id))

        b_fork = QPushButton("⑂")
        b_fork.setProperty("class", "msg-action-btn")
        b_fork.setToolTip(i18n.tr("chat.msg_fork_tip", "Bu mesajdan yeni sohbet dallandır (Fork)"))
        b_fork.clicked.connect(lambda: self.fork_requested.emit(self.msg_id))

        b_del = QPushButton()
        b_del.setProperty("class", "msg-action-btn")
        b_del.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        b_del.setToolTip(i18n.tr("chat.msg_delete_tip", "Bu mesajı sil"))
        b_del.clicked.connect(lambda: self.delete_requested.emit(self.msg_id))

        for b in (b_edit, b_fork, b_del):
            foot.addWidget(b)
        wl.addLayout(foot)


class AssistantTurnWidget(QWidget):
    delete_requested = pyqtSignal(str)
    regenerate_requested = pyqtSignal(str)
    fork_requested = pyqtSignal(str)
    studio_bridge_requested = pyqtSignal(str, str)
    sketch_attached = pyqtSignal(str)
    _tts_done_sig = pyqtSignal()

    def __init__(
        self,
        msg_id: str,
        initial_answer: str = "",
        initial_thinking: str = "",
        stats: dict = None,
        render_rich: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._tts_done_sig.connect(self._on_tts_done)
        self.setMinimumWidth(0)
        self.msg_id = msg_id
        self._answer_text = initial_answer
        self._thinking_text = initial_thinking
        self.thinking_card = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.think_slot = QVBoxLayout()
        self.think_slot.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self.think_slot)

        if initial_thinking:
            self._ensure_thinking_card(expanded=False)
            self.thinking_card.append_text(initial_thinking)
            if (stats or {}).get("think_stats_str"):
                self.thinking_card.set_stats(stats["think_stats_str"])

        self.answer_frame = QFrame()
        self.answer_frame.setProperty("class", "assistant-bubble-frame")
        self.answer_layout = QVBoxLayout(self.answer_frame)
        self.answer_layout.setContentsMargins(13, 10, 13, 10)
        self.answer_layout.setSpacing(8)

        self.stream_label = QLabel(initial_answer or "...")
        self.stream_label.setWordWrap(True)
        self.stream_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.stream_label.setProperty("role", "chat-body")
        self.answer_layout.addWidget(self.stream_label)
        root.addWidget(self.answer_frame)

        foot = QHBoxLayout()
        foot.setContentsMargins(14, 0, 14, 2)
        foot.setSpacing(5)

        self.stats_lbl = QLabel((stats or {}).get("answer_stats_str", ""))
        self.stats_lbl.setProperty("role", "bubble-stats")
        foot.addWidget(self.stats_lbl, 1)

        self.tts_btn = QPushButton()
        self.tts_btn.setProperty("class", "msg-action-btn")
        self.tts_btn.setIcon(load_svg_icon("music_volume.svg", "#94a3b8", 13))
        self.tts_btn.setToolTip(i18n.tr("chat.tts_speak_tip", "Yanıtı yerel TTS ile sesli oku / durdur"))
        self.tts_btn.clicked.connect(self._toggle_tts)
        self._is_speaking_here = False

        self.copy_btn = QPushButton(i18n.tr("chat.btn_copy", "Kopyala"))
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 12))
        self.copy_btn.clicked.connect(self._copy)

        self.regen_btn = QPushButton()
        self.regen_btn.setProperty("class", "msg-action-btn")
        self.regen_btn.setIcon(load_svg_icon("ui_refresh.svg", "#94a3b8", 13))
        self.regen_btn.setToolTip(i18n.tr("chat.msg_regen_tip", "Bu yanıtı yeniden üret"))
        self.regen_btn.clicked.connect(lambda: self.regenerate_requested.emit(self.msg_id))

        self.fork_btn = QPushButton("⑂")
        self.fork_btn.setProperty("class", "msg-action-btn")
        self.fork_btn.setToolTip(i18n.tr("chat.msg_fork_reply_tip", "Bu yanıttan yeni sohbet dallandır (Fork)"))
        self.fork_btn.clicked.connect(lambda: self.fork_requested.emit(self.msg_id))

        self.del_btn = QPushButton()
        self.del_btn.setProperty("class", "msg-action-btn")
        self.del_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.del_btn.setToolTip(i18n.tr("chat.msg_delete_reply_tip", "Bu yanıtı sil"))
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.msg_id))

        for b in (self.tts_btn, self.copy_btn, self.regen_btn, self.fork_btn, self.del_btn):
            foot.addWidget(b)
        root.addLayout(foot)

        if render_rich and initial_answer and initial_answer != "...":
            self._render_rich_blocks(initial_answer)

    def _ensure_thinking_card(self, expanded: bool = True):
        if self.thinking_card is None:
            self.thinking_card = ThinkingCard(expanded=expanded, parent=self)
            self.think_slot.addWidget(self.thinking_card)

    def append_thinking(self, chunk: str, live_stats: str = ""):
        self._thinking_text += chunk
        self._ensure_thinking_card(expanded=True)
        self.thinking_card.append_text(chunk)
        if live_stats:
            self.thinking_card.set_stats(live_stats)

    def append_answer(self, chunk: str, live_stats: str = ""):
        if self._answer_text in ("", "..."):
            self._answer_text = chunk
        else:
            self._answer_text += chunk
        if self.stream_label is not None:
            self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
            self.stream_label.setText(self._answer_text)
        if live_stats:
            self.stats_lbl.setText(live_stats)

    def set_answer_text(self, text: str):
        self._answer_text = text
        if self.stream_label is not None:
            self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
            self.stream_label.setText(text)

    def _clear_answer_layout(self):
        self.stream_label = None
        while self.answer_layout.count():
            it = self.answer_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _add_paint_card(self, raw_json: str, pre_parsed_ops: list = None) -> bool:
        ops = pre_parsed_ops if pre_parsed_ops is not None else parse_paint_commands(raw_json)
        if ops:
            pcard = InlinePaintCanvas(ai_commands=ops, raw_json=raw_json, parent=self.answer_frame)
            pcard.attach_sketch_requested.connect(self.sketch_attached.emit)
            self.answer_layout.addWidget(pcard)
            return True
        return False

    def _make_markdown_label(self, md_text: str) -> QLabel:
        lbl = QLabel(_autolink_bare_urls(md_text))
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.MarkdownText)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        lbl.setOpenExternalLinks(False)
        lbl.linkActivated.connect(_open_chat_url)
        lbl.setProperty("role", "chat-body")
        return lbl

    def _add_prose_or_unfenced_paint(self, prose_chunk: str) -> bool:
        """Düz metin içindeki çitsiz paint bloklarını ve $$...$$ LaTeX matematik ifadelerini ayıklayıp kart olarak ekler."""
        added = False
        math_re = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
        for seg in split_unfenced_paint_segments(prose_chunk):
            if seg[0] == "paint":
                self._add_paint_card(seg[2], pre_parsed_ops=seg[1])
                added = True
            else:
                txt_piece = seg[1]
                if not txt_piece:
                    continue
                m_pos = 0
                for mm in math_re.finditer(txt_piece):
                    before = txt_piece[m_pos:mm.start()].strip()
                    if before:
                        self.answer_layout.addWidget(self._make_markdown_label(before))
                        added = True
                    expr = mm.group(1).strip()
                    if expr:
                        self.answer_layout.addWidget(InlineMathCard(expr, parent=self.answer_frame))
                        added = True
                    m_pos = mm.end()
                rem = txt_piece[m_pos:].strip()
                if rem:
                    self.answer_layout.addWidget(self._make_markdown_label(rem))
                    added = True
        return added

    def _render_rich_blocks(self, text: str):
        """Yanıtı Markdown, Canlı SVG, AI Canlı Paint Kanvası (çitli/çitsiz), Ayrı Kod/Python ve Stüdyo Köprülerine böler."""
        self._clear_answer_layout()

        studio_tags = []
        cleaned = text
        for tag, cat in (("GEN_PHOTO", "photo"), ("GEN_MUSIC", "music"), ("GEN_VIDEO", "video")):
            for m in re.findall(rf"\[{tag}\](.*?)\[/{tag}\]", cleaned, flags=re.DOTALL | re.IGNORECASE):
                if m.strip():
                    studio_tags.append((cat, m.strip()))
            cleaned = re.sub(rf"\[{tag}\].*?\[/{tag}\]", "", cleaned, flags=re.DOTALL | re.IGNORECASE)

        paint_tag_blocks = re.findall(r"\[PAINT_DRAW\](.*?)\[/PAINT_DRAW\]", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"\[PAINT_DRAW\].*?\[/PAINT_DRAW\]", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = cleaned.replace("[OPEN_CANVAS]", "").strip()

        pattern = re.compile(r"```\s*([a-zA-Z0-9_+\-]*)[ \t]*(?:\r?\n|\s+)(.*?)```|(<svg\b[^>]*>.*?</svg>)", re.DOTALL | re.IGNORECASE)
        pos = 0
        added_any = False

        for match in pattern.finditer(cleaned):
            prose = cleaned[pos:match.start()].strip()
            if prose:
                if self._add_prose_or_unfenced_paint(prose):
                    added_any = True

            if match.group(3):
                self.answer_layout.addWidget(InlineSvgCard(match.group(3), parent=self.answer_frame))
                added_any = True
            else:
                lang = (match.group(1) or "").strip().lower()
                code = match.group(2) or ""
                if lang in ("paint", "canvas", "draw", "json", ""):
                    if self._add_paint_card(code):
                        added_any = True
                        pos = match.end()
                        continue
                if lang == "svg" or ("<svg" in code.lower() and "</svg>" in code.lower()):
                    m_svg = re.search(r"<svg\b[^>]*>.*?</svg>", code, flags=re.DOTALL | re.IGNORECASE)
                    self.answer_layout.addWidget(InlineSvgCard(m_svg.group(0) if m_svg else code, parent=self.answer_frame))
                elif lang == "mermaid":
                    m_svg = render_mermaid_to_svg(code)
                    if m_svg:
                        self.answer_layout.addWidget(InlineMermaidCard(code, m_svg, parent=self.answer_frame))
                    else:
                        self.answer_layout.addWidget(CodeBlockCard("mermaid", code, parent=self.answer_frame))
                elif lang in ("diff", "patch"):
                    self.answer_layout.addWidget(InlineDiffCard(code, parent=self.answer_frame))
                elif lang in ("csv", "tsv", "json"):
                    headers, rows = parse_tabular_data(lang, code)
                    if headers and rows:
                        self.answer_layout.addWidget(InlineTableCard(lang, code, headers, rows, parent=self.answer_frame))
                    else:
                        self.answer_layout.addWidget(CodeBlockCard(lang, code, parent=self.answer_frame))
                else:
                    self.answer_layout.addWidget(CodeBlockCard(lang or "text", code, parent=self.answer_frame))
                added_any = True
            pos = match.end()

        tail = cleaned[pos:].strip()
        if tail.startswith("```"):
            m_open = re.match(r"^```\s*([a-zA-Z0-9_+\-]*)\s*(.*)$", tail, flags=re.DOTALL)
            if m_open and m_open.group(1).lower() in ("paint", "canvas", "draw", "json", ""):
                if self._add_paint_card(m_open.group(2)):
                    added_any = True
                    tail = ""

        if tail:
            if self._add_prose_or_unfenced_paint(tail):
                added_any = True

        for pb in paint_tag_blocks:
            if self._add_paint_card(pb):
                added_any = True

        if not added_any:
            self.answer_layout.addWidget(self._make_markdown_label(cleaned or "—"))

        for cat, sprompt in studio_tags:
            scard = StudioBridgeCard(cat, sprompt, parent=self.answer_frame)
            scard.open_studio_requested.connect(self.studio_bridge_requested.emit)
            self.answer_layout.addWidget(scard)

    def mark_tool_invoked(self, cmd_preview: str):
        if not self._answer_text or self._answer_text == "...":
            self._answer_text = ""
            if self.stream_label is not None:
                self.stream_label.setTextFormat(Qt.TextFormat.PlainText)
                self.stream_label.setText(f"🤖 Terminal aracı çağrıldı: $ {cmd_preview[:90]}")

    def finalize_markdown_and_stats(self, think_stats: str, answer_stats: str):
        if self._answer_text and self._answer_text != "...":
            self._render_rich_blocks(self._answer_text)
        if self.thinking_card is not None:
            if think_stats:
                self.thinking_card.set_stats(think_stats)
            self.thinking_card.collapse()
        if answer_stats:
            self.stats_lbl.setText(answer_stats)

    def _toggle_tts(self):
        # Zaten bu balon konuşuyorsa (veya genel TTS açıksa ve bu buton durdur modundaysa) KESİN DURDUR!
        if self._is_speaking_here:
            self._is_speaking_here = False
            LocalTTSSpeaker.stop()
            self.tts_btn.setText("")
            self.tts_btn.setIcon(load_svg_icon("music_volume.svg", "#94a3b8", 13))
            self.tts_btn.setToolTip(i18n.tr("chat.tts_speak_tip", "Yanıtı yerel TTS ile sesli oku / durdur"))
            return
        ok, msg = LocalTTSSpeaker.speak(
            self._answer_text or "",
            lang=i18n.current_lang,
            on_done=self._tts_done_sig.emit,
        )
        if ok:
            self._is_speaking_here = True
            self.tts_btn.setText(" " + i18n.pick("Durdur", "Stop"))
            self.tts_btn.setIcon(load_svg_icon("music_stop.svg", "#f85149", 13))
            self.tts_btn.setToolTip(i18n.pick("Sesli okumayı hemen durdur", "Stop reading aloud immediately"))
        else:
            self.tts_btn.setToolTip(msg)
            self.tts_btn.setIcon(load_svg_icon("music_mute.svg", "#f59e0b", 13))
            QTimer.singleShot(2500, lambda: self.tts_btn.setIcon(load_svg_icon("music_volume.svg", "#94a3b8", 13)))

    def _on_tts_done(self):
        self._is_speaking_here = False
        if hasattr(self, "tts_btn"):
            self.tts_btn.setText("")
            self.tts_btn.setIcon(load_svg_icon("music_volume.svg", "#94a3b8", 13))
            self.tts_btn.setToolTip(i18n.tr("chat.tts_speak_tip", "Yanıtı yerel TTS ile sesli oku / durdur"))

    def _copy(self):
        QApplication.clipboard().setText(self._answer_text or "")
        self.copy_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))
        QTimer.singleShot(1500, lambda: self.copy_btn.setText(i18n.tr("chat.btn_copy", "Kopyala")))
