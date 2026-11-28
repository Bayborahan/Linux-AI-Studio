import os
import json
import locale
from pathlib import Path
from PyQt6.QtCore import QObject, pyqtSignal

class I18nManager(QObject):
    language_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_lang = "tr"
        self.translations = {}
        self.load_languages()

    def detect_system_language(self) -> str:
        try:
            for env in ("LC_ALL", "LC_MESSAGES", "LANG"):
                val = os.environ.get(env, "")
                if val.lower().startswith("tr"):
                    return "tr"
            loc = locale.getlocale()[0]
            if loc and loc.lower().startswith("tr"):
                return "tr"
        except Exception:
            pass
        return "en"

    def load_languages(self):
        base_dir = Path(__file__).resolve().parent.parent / "lang"
        for lang_code in ("tr", "en"):
            path = base_dir / f"{lang_code}.json"
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        self.translations[lang_code] = json.load(f)
                except Exception as e:
                    print(f"[!] Dil dosyası okuma hatası ({path}): {e}")

    def set_language(self, lang_code: str):
        resolved = self.detect_system_language() if lang_code == "auto" else lang_code
        if resolved not in self.translations:
            resolved = "en"
        self.current_lang = resolved
        self.language_changed.emit()

    def pick(self, tr_text: str, en_text: str) -> str:
        return en_text if self.current_lang == "en" else tr_text

    def tr(self, keypath: str, default=None):
        keys = keypath.split(".")
        val = self.translations.get(self.current_lang, {})
        for k in keys:
            if isinstance(val, dict) and k in val:
                val = val[k]
            else:
                return default if default is not None else keypath
        return val

class _I18nProxy:
    def __init__(self):
        self._instance = None

    def _get(self):
        if self._instance is None:
            self._instance = I18nManager()
        return self._instance

    def __getattr__(self, name):
        return getattr(self._get(), name)

i18n = _I18nProxy()
