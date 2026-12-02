import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from core.logger import setup_logging, get_logger
from core.ui_translator import TR_TO_EN_EXACT


def _flatten_json(obj, prefix=""):
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else k
            out.update(_flatten_json(v, full))
    else:
        out[prefix] = obj
    return out


class TestLoggerAndI18n(unittest.TestCase):
    def test_rotating_file_logger_writes_entries(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "test_app.log"
            setup_logging(log_file=log_path)
            log = get_logger("unit_test")
            log.warning("Test log entry 12345")
            for h in log.parent.handlers:
                h.flush()
            self.assertTrue(log_path.is_file())
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("Test log entry 12345", content)

    def test_lang_files_nested_key_and_placeholder_parity(self):
        root = Path(__file__).resolve().parent.parent
        tr_data = json.loads((root / "lang" / "tr.json").read_text(encoding="utf-8"))
        en_data = json.loads((root / "lang" / "en.json").read_text(encoding="utf-8"))

        tr_flat = _flatten_json(tr_data)
        en_flat = _flatten_json(en_data)

        self.assertEqual(set(tr_flat.keys()), set(en_flat.keys()), "tr.json ve en.json anahtarları eşleşmiyor!")
        placeholder_re = re.compile(r"\{[a-zA-Z0-9_]+\}")
        for k in tr_flat:
            if isinstance(tr_flat[k], str) and isinstance(en_flat[k], str):
                self.assertEqual(
                    set(placeholder_re.findall(tr_flat[k])),
                    set(placeholder_re.findall(en_flat[k])),
                    f"Biçim yer tutucu uyumsuzluğu: {k}",
                )
            elif isinstance(tr_flat[k], list):
                self.assertIsInstance(en_flat[k], list)
                self.assertEqual(len(tr_flat[k]), len(en_flat[k]), f"Liste uzunluğu uyumsuzluğu: {k}")

    def test_ui_translator_dictionary_integrity(self):
        self.assertGreater(len(TR_TO_EN_EXACT), 50)
        for tr_k, en_v in TR_TO_EN_EXACT.items():
            self.assertTrue(tr_k.strip(), "Boş TR anahtarı bulundu")
            self.assertTrue(en_v.strip(), f"Boş EN çevirisi bulundu: {tr_k}")


if __name__ == "__main__":
    unittest.main()
