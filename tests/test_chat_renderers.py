import os
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.chat_renderers import (
    render_mermaid_to_svg,
    parse_tabular_data,
    parse_unified_diff,
    pretty_format_latex,
)
from core.local_tts import LocalTTSSpeaker, strip_markdown_for_speech


class TestChatRenderersAndTTS(unittest.TestCase):
    _qapp = None

    @classmethod
    def _ensure_app(cls):
        from PyQt6.QtWidgets import QApplication
        if cls._qapp is None:
            cls._qapp = QApplication.instance() or QApplication([])
        return cls._qapp
    def test_mermaid_flowchart_to_valid_svg(self):
        code = """
        flowchart TD
            A[Kullanıcı İstemi] --> B{Model Yüklü mü?}
            B -->|Evet| C(Yanıt Üret)
            B -->|Hayır| D([Model Yükle])
        """
        svg = render_mermaid_to_svg(code)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("Kullanıcı İstemi", svg)
        self.assertIn("Model Yüklü mü?", svg)
        # Geçerli XML olduğunu doğrula
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))

    def test_mermaid_sequence_diagram_to_valid_svg(self):
        code = """
        sequenceDiagram
            participant U as User
            participant A as Agent
            U->>A: Check GPU VRAM
            A-->>U: 16 GB Vulkan Ready
        """
        svg = render_mermaid_to_svg(code)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("Check GPU VRAM", svg)
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))

    def test_parse_tabular_csv_and_json(self):
        csv_txt = "Model,Quant,VRAM_GB\nQwen3-8B,Q4_K_M,5.2\nLlama3-8B,Q8_0,8.5\n"
        headers, rows = parse_tabular_data("csv", csv_txt)
        self.assertEqual(headers, ["Model", "Quant", "VRAM_GB"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "Qwen3-8B")

        json_txt = '[{"engine":"ACE-Step","steps":8},{"engine":"YuE 2","steps":32}]'
        jh, jr = parse_tabular_data("json", json_txt)
        self.assertEqual(jh, ["engine", "steps"])
        self.assertEqual(len(jr), 2)

    def test_parse_unified_diff(self):
        diff_txt = (
            "--- a/core/app.py\n"
            "+++ b/core/app.py\n"
            "@@ -10,3 +10,4 @@\n"
            " def hello():\n"
            "-    return 'old'\n"
            "+    return 'new'\n"
            "+    # ok\n"
        )
        parsed = parse_unified_diff(diff_txt)
        self.assertEqual(parsed["added"], 2)
        self.assertEqual(parsed["removed"], 1)
        self.assertIn("core/app.py", parsed["files"])

    def test_pretty_format_latex(self):
        out = pretty_format_latex(r"\frac{\alpha + \beta}{2} = \sqrt{x^2 + y_0} \leq \infty")
        self.assertIn("α", out)
        self.assertIn("β", out)
        self.assertIn("√(", out)
        self.assertIn("≤", out)
        self.assertIn("∞", out)

    def test_strip_markdown_for_speech(self):
        raw = "<think>internal</think>## Merhaba **dünya**!\n```python\nprint(1)\n```\nDetay: [link](https://example.com)"
        clean = strip_markdown_for_speech(raw)
        self.assertNotIn("internal", clean)
        self.assertNotIn("https://", clean)
        self.assertIn("Merhaba", clean)
        self.assertIn("link", clean)

    def test_tts_stop_cancels_process_and_toggle_never_restarts_on_stop(self):
        from ui.widgets.chat.turn_widgets import AssistantTurnWidget

        self._ensure_app()
        fake_proc = MagicMock()
        fake_proc.pid = 999999
        fake_proc.poll.return_value = None
        fake_proc.wait.return_value = 0

        with patch("core.local_tts.detect_local_tts_backend", return_value=("spd-say", "/usr/bin/spd-say")), \
             patch("core.local_tts.subprocess.Popen", return_value=fake_proc) as mock_popen, \
             patch("core.local_tts.shutil.which", return_value="/usr/bin/spd-say"), \
             patch("core.local_tts.subprocess.run") as mock_run:
            turn = AssistantTurnWidget("m1", initial_answer="Kitap özeti testi.", render_rich=True)
            # 1) İlk tık: okuma başlar ve Durdur metni görünür
            turn._toggle_tts()
            self.assertTrue(turn._is_speaking_here)
            self.assertTrue(bool(turn.tts_btn.text().strip()))
            self.assertEqual(mock_popen.call_count, 1)

            # 2) İkinci tık: süreç bitmiş görünse bile ASLA yeniden başlatmaz, kesin durdurur + spd-say -C gönderir
            fake_proc.poll.return_value = 0
            turn._toggle_tts()
            self.assertFalse(turn._is_speaking_here)
            self.assertEqual(turn.tts_btn.text(), "")
            self.assertEqual(mock_popen.call_count, 1)  # Yeniden başlatılmadı!
            self.assertTrue(any("-C" in str(c) for c in mock_run.call_args_list))

    def test_chat_markdown_links_clickable_and_bare_urls_autolinked(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QLabel
        from ui.widgets.chat.turn_widgets import AssistantTurnWidget, _autolink_bare_urls, _open_chat_url

        self._ensure_app()

        # Çıplak URL'ler otomatik Markdown linkine dönüşmeli, mevcut [metin](url) bozulmamalı
        md = _autolink_bare_urls("İndir: [PDF Kitap](https://archive.org/book.pdf) veya https://gutenberg.org/ebooks/1.epub.")
        self.assertIn("[PDF Kitap](https://archive.org/book.pdf)", md)
        self.assertIn("[https://gutenberg.org/ebooks/1.epub](https://gutenberg.org/ebooks/1.epub).", md)

        # AssistantTurnWidget içindeki QLabel'lar LinksAccessibleByMouse açık olmalı
        turn = AssistantTurnWidget("m2", initial_answer="Kitap linki: [İndir](https://archive.org/download/a/a.pdf)", render_rich=True)
        labels = [w for w in turn.answer_frame.findChildren(QLabel) if w.property("role") == "chat-body"]
        self.assertTrue(len(labels) >= 1)
        for lbl in labels:
            flags = lbl.textInteractionFlags()
            self.assertTrue(bool(flags & Qt.TextInteractionFlag.LinksAccessibleByMouse))
            self.assertTrue(bool(flags & Qt.TextInteractionFlag.TextSelectableByMouse))

        # Güvenli protokoller açılır, tehlikeli protokoller (javascript:) engellenir
        with patch("ui.widgets.chat.turn_widgets.QDesktopServices.openUrl", return_value=True) as mock_open:
            self.assertTrue(_open_chat_url("https://archive.org/download/book/book.pdf"))
            self.assertTrue(_open_chat_url("magnet:?xt=urn:btih:abcdef123456"))
            self.assertFalse(_open_chat_url("javascript:alert(1)"))
            self.assertEqual(mock_open.call_count, 2)


if __name__ == "__main__":
    unittest.main()
