import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from core.logger import setup_logging, get_logger
from core.i18n import i18n
from core.ui_translator import TR_TO_EN_EXACT, translate_log_text
from core.llama_engine import diagnose_llama_error
from core.command_safety import assess_command_safety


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

    def test_en_lang_values_contain_no_turkish_diacritics(self):
        root = Path(__file__).resolve().parent.parent
        en_data = json.loads((root / "lang" / "en.json").read_text(encoding="utf-8"))
        en_flat = _flatten_json(en_data)
        tr_re = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
        for k, v in en_flat.items():
            if k == "settings.lang_tr":
                continue
            if isinstance(v, str):
                self.assertIsNone(tr_re.search(v), f"en.json içinde Türkçe karakter kaldı: {k} = {v!r}")
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        self.assertIsNone(tr_re.search(item), f"en.json liste öğesinde Türkçe karakter kaldı: {k} = {item!r}")

    def test_bilingual_logs_and_diagnostics(self):
        prev_lang = i18n.current_lang
        try:
            i18n.set_language("tr")
            tr_diag = diagnose_llama_error(["unknown pre-tokenizer type: 'qwen4'"])
            self.assertIn("qwen4", tr_diag)
            self.assertIn("güncelleyin", tr_diag.lower())
            tr_safe = assess_command_safety("rm -rf /tmp/test")
            self.assertTrue(any("sistem" in r.lower() or "değiştiren" in r.lower() for r in tr_safe.reasons))

            i18n.set_language("en")
            en_diag = diagnose_llama_error(["unknown pre-tokenizer type: 'qwen4'"])
            self.assertIn("qwen4", en_diag)
            self.assertIn("update llama.cpp", en_diag.lower())
            self.assertNotRegex(en_diag, r"[çğıöşüÇĞİÖŞÜ]")

            en_safe = assess_command_safety("rm -rf /tmp/test")
            self.assertTrue(any("modifying" in r.lower() or "destructive" in r.lower() for r in en_safe.reasons))
            self.assertNotRegex(" ".join(en_safe.reasons), r"[çğıöşüÇĞİÖŞÜ]")

            tr_line = translate_log_text("[+] Temel motorlar kuruluyor...")
            self.assertIn("Core engines", tr_line)
            self.assertIn("installing...", tr_line)
            # Ham llama/sd-cli satırları bozulmamalı
            raw_llama = "[llama] llama_model_load: error"
            self.assertEqual(translate_log_text(raw_llama), raw_llama)
        finally:
            i18n.set_language(prev_lang)


if __name__ == "__main__":
    unittest.main()
