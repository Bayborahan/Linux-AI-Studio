"""
Linux AI Studio — Özel /komut Makro Zincirleri (Slash Command Workflows)
Sohbette tek bir `/komut` ile çok adımlı yerel Kütüphane + Web + Veri Lab + Sistem Doktoru
ve AI Konsey iş akışlarını başlatır. Kullanıcı kendi makrolarını ekleyip düzenleyebilir.
"""
import json
import os
from pathlib import Path
from typing import Optional

MACROS_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/chat_macros.json"))

DEFAULT_CHAT_MACROS = [
    {
        "command": "/film-gecesi",
        "title": "🎬 Film Gecesi Asistanı",
        "description": "Kütüphanendeki filmleri tarar, web puanlarını araştırır ve seçtiğini Türkçe altyazıyla sohbet içinde açar.",
        "prompt": (
            "Kütüphanemdeki 'movies' kategorisini `search_library` ile tara (sorgu: '{arg}' veya genel liste). "
            "En iyi 3-4 film önerisi çıkar, `web_search` ile güncel puanlarını/konularını kısaca ekle ve "
            "izlemek istediğimi seçtiğimde Türkçe altyazısını hazırlayıp sohbet içinde başlatmaya hazır ol."
        ),
        "mode": "chat",
    },
    {
        "command": "/sabah-brifing",
        "title": "☀️ Sabah Brifingi (Hava + Haber + Kur)",
        "description": "Anlık hava durumu, güncel teknoloji/dünya haberleri (RSS) ve döviz kurlarını tek brifingde toplar.",
        "prompt": (
            "Bana kapsamlı ama akıcı bir günlük brifing hazırla:\n"
            "1) `get_weather_and_rates` ile '{arg_or_Istanbul}' hava durumunu ve USD/EUR/TRY döviz kurlarını al.\n"
            "2) `fetch_rss_news` ile 'yapay zeka teknoloji' ve 'hackernews' başlıklarını çek.\n"
            "3) Hepsini maddeli, okunaklı, kaynak linkli bir özet halinde sun."
        ),
        "mode": "chat",
    },
    {
        "command": "/sistem-doktoru",
        "title": "🩺 Linux Sistem Doktoru",
        "description": "Sıcaklıklar, RAM/Disk, yüksek kaynak tüketen süreçler ve son sistem hatalarını analiz eder.",
        "prompt": (
            "`run_system_doctor` aracını çalıştır (focus='{arg_or_all}'). "
            "Sıcaklıklar, bellek/disk kullanımı, başarısız servisler ve son journalctl hatalarını incele; "
            "varsa kök nedenleri ve güvenli çözüm adımlarını net bir sağlık raporu olarak sun."
        ),
        "mode": "chat",
    },
    {
        "command": "/derin-arastir",
        "title": "🔎 Çok Kaynaklı Derin Web Araştırması",
        "description": "Konuyu internette çoklu kaynaklardan paralel okuyup kaynakçalı detaylı rapor hazırlar.",
        "prompt": (
            "'{arg}' konusunda `web_deep_research` aracını kullanarak çoklu web kaynaklarını derinlemesine tara. "
            "Bulguları karşılaştırmalı, başlıklar halinde, somut verilerle ve tıklanabilir kaynak bağlantılarıyla raporla."
        ),
        "mode": "chat",
    },
    {
        "command": "/youtube",
        "title": "▶️ YouTube Zaman Damgalı Özet",
        "description": "Verilen YouTube bağlantısının metin dökümünü çekip [MM:SS] zaman damgalı özet çıkarır.",
        "prompt": (
            "`fetch_youtube_transcript` aracını kullanarak şu YouTube videosunun dökümünü çıkar: {arg}\n"
            "Ardından videonun ana başlıklarını, önemli bulgularını ve `[MM:SS]` zaman damgalı bölüm özetini Türkçe çıkar."
        ),
        "mode": "chat",
    },
    {
        "command": "/proje-brifing",
        "title": "💻 Proje & Kod Brifingi",
        "description": "Kütüphanedeki yazılım projelerini inceler, teknoloji yığını ve öncelikli görev listesi çıkarır.",
        "prompt": (
            "`search_library` ile 'projects' kategorisini tara (filtre: '{arg}'). "
            "Öne çıkan projenin detaylarını `read_library_item` ile oku ve mevcut durum + sonraki teknik adımlar brifingi çıkar."
        ),
        "mode": "chat",
    },
    {
        "command": "/veri-analiz",
        "title": "📊 Python Veri Laboratuvarı",
        "description": "Ekli veya kütüphanedeki CSV/Excel verisini gerçek Python kodu ve grafiklerle analiz eder.",
        "prompt": (
            "Elimdeki veri dosyasını (veya kütüphanedeki '{arg}' ofis/CSV dosyasını) `run_python_data_lab` aracını kullanarak "
            "Python (numpy/matplotlib/csv) ile incele; gerçek istatistikleri hesapla ve en anlamlı görsel grafikleri "
            "`OUTPUT_DIR` içine PNG olarak kaydet."
        ),
        "mode": "chat",
    },
    {
        "command": "/konsey",
        "title": "⚔️ AI Konsey (Mimar + Denetçi + Hakem)",
        "description": "Soruyu 3 uzman bakış açısıyla (Mimar, Güvenlik/Risk Denetçisi ve Hakem Sentezi) değerlendirir.",
        "prompt": "{arg}",
        "mode": "council",
    },
]


class ChatMacroManager:
    """Yerleşik ve kullanıcı tanımlı `/komut` makrolarını yönetir."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else MACROS_DB_PATH
        self._custom_macros = self._load_custom()

    def _load_custom(self) -> list:
        if self.db_path.is_file():
            try:
                data = json.loads(self.db_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [m for m in data if isinstance(m, dict) and m.get("command")]
            except Exception:
                pass
        return []

    def _save_custom(self):
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.db_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._custom_macros, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.db_path)
        except OSError:
            pass

    def list_macros(self) -> list:
        by_cmd = {m["command"].lower(): dict(m, builtin=True) for m in DEFAULT_CHAT_MACROS}
        for cm in self._custom_macros:
            cmd = self._norm_cmd(cm.get("command", ""))
            if cmd:
                by_cmd[cmd] = {
                    "command": cmd,
                    "title": cm.get("title") or cmd,
                    "description": cm.get("description") or "",
                    "prompt": cm.get("prompt") or "{arg}",
                    "mode": cm.get("mode") or "chat",
                    "builtin": False,
                }
        return list(by_cmd.values())

    @staticmethod
    def _norm_cmd(cmd: str) -> str:
        c = (cmd or "").strip().lower()
        if not c:
            return ""
        if not c.startswith("/"):
            c = "/" + c
        return c.split()[0]

    def save_custom_macro(self, command: str, title: str, prompt: str, description: str = "", mode: str = "chat") -> dict:
        cmd = self._norm_cmd(command)
        if not cmd or len(cmd) < 2:
            return {"ok": False, "error": "Geçerli bir /komut adı girin."}
        rec = {
            "command": cmd,
            "title": (title or cmd).strip(),
            "description": (description or "").strip(),
            "prompt": (prompt or "{arg}").strip(),
            "mode": mode if mode in ("chat", "council") else "chat",
        }
        self._custom_macros = [m for m in self._custom_macros if self._norm_cmd(m.get("command", "")) != cmd]
        self._custom_macros.append(rec)
        self._save_custom()
        return {"ok": True, "macro": rec}

    def delete_custom_macro(self, command: str) -> bool:
        cmd = self._norm_cmd(command)
        before = len(self._custom_macros)
        self._custom_macros = [m for m in self._custom_macros if self._norm_cmd(m.get("command", "")) != cmd]
        if len(self._custom_macros) < before:
            self._save_custom()
            return True
        return False

    def expand_input(self, raw_text: str) -> Optional[dict]:
        """
        Kullanıcı metni kayıtlı bir `/komut` ile başlıyorsa genişletilmiş prompt ve modu döndürür.
        Eşleşmezse None döner.
        """
        s = (raw_text or "").strip()
        if not s.startswith("/"):
            return None
        parts = s.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        for m in self.list_macros():
            if m["command"].lower() == cmd:
                tpl = m["prompt"]
                expanded = (
                    tpl.replace("{arg_or_Istanbul}", arg or "Istanbul")
                    .replace("{arg_or_all}", arg or "all")
                    .replace("{arg}", arg)
                ).strip()
                if not expanded:
                    expanded = s
                return {
                    "command": m["command"],
                    "title": m["title"],
                    "mode": m.get("mode", "chat"),
                    "prompt": expanded,
                    "arg": arg,
                }
        return None
