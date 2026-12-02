import unittest
import xml.etree.ElementTree as ET
from core.chat_renderers import (
    render_mermaid_to_svg,
    parse_tabular_data,
    parse_unified_diff,
    pretty_format_latex,
)
from core.local_tts import strip_markdown_for_speech


class TestChatRenderersAndTTS(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
