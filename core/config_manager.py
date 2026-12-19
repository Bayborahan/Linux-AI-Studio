import os
import json
from pathlib import Path

DEFAULT_CONFIG_PATH = os.path.expanduser("~/.config/linux_ai_studio/config.json")

DEFAULT_FONT_SIZES = {
    "ui": 13,
    "sidebar": 13,
    "chat": 14,
    "models": 13,
    "terminal": 12
}

class ConfigManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            inst = super(ConfigManager, cls).__new__(cls)
            inst._init()
            cls._instance = inst
        return cls._instance

    def _init(self):
        self.config_file = Path(DEFAULT_CONFIG_PATH)
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.default_models_base = self._get_default_documents_path()
        self.data = self._get_defaults()
        self.load()

    def _get_default_documents_path(self) -> str:
        docs = os.path.expanduser("~/Documents")
        if not os.path.exists(docs):
            tr_docs = os.path.expanduser("~/Belgeler")
            if os.path.exists(tr_docs):
                docs = tr_docs
        base = os.path.join(docs, "LinuxAIStudio", "Models")
        for sub in ["LLM", "Photo", "Video", "Music_TTS", "Cortiq"]:
            try:
                os.makedirs(os.path.join(base, sub), exist_ok=True)
            except OSError:
                pass
        return base

    def _get_defaults(self):
        base = self.default_models_base
        return {
            "language": "auto",
            "theme": "auto",
            "font_sizes": dict(DEFAULT_FONT_SIZES),
            "minimize_to_tray": True,
            "autostart": False,
            "start_in_tray": False,
            "auto_check_updates": True,
            "skipped_update_version": "",
            "github_token": "",
            "paths": {
                "llm": os.path.join(base, "LLM"),
                "photo": os.path.join(base, "Photo"),
                "video": os.path.join(base, "Video"),
                "music": os.path.join(base, "Music_TTS"),
                "cortiq": os.path.join(base, "Cortiq")
            },
            "hardware_allocation": {}
        }

    def _deep_merge(self, base: dict, override: dict):
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                self._deep_merge(base[k], v)
            else:
                base[k] = v

    def load(self):
        if self.config_file.exists():
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    if isinstance(saved, dict):
                        # Eski tekil font_size ayarını yeni bölgesel yapıya taşı
                        if "font_size" in saved and "font_sizes" not in saved:
                            old_sz = int(saved["font_size"])
                            saved["font_sizes"] = {
                                "ui": old_sz,
                                "sidebar": old_sz,
                                "chat": old_sz,
                                "models": old_sz,
                                "terminal": max(old_sz - 1, 10)
                            }
                        self._deep_merge(self.data, saved)
            except Exception as e:
                print(f"[!] Yapılandırma yüklenirken hata: {e}")
        else:
            self.save()

    def save(self):
        try:
            with open(self.config_file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[!] Yapılandırma kaydedilirken hata: {e}")

    def get(self, key, default=None):
        return self.data.get(key, default)

    def get_font_sizes(self) -> dict:
        fs = dict(DEFAULT_FONT_SIZES)
        saved = self.data.get("font_sizes", {})
        if isinstance(saved, dict):
            for k in fs:
                if k in saved:
                    fs[k] = int(saved[k])
        return fs

    def set(self, key, value):
        self.data[key] = value
        self.save()


def get_autostart_file() -> Path:
    cfg_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(cfg_home) / "autostart" / "linux-ai-studio.desktop"


def is_autostart_enabled() -> bool:
    """~/.config/autostart/linux-ai-studio.desktop dosyasının gerçekten aktif olup olmadığını denetler."""
    dst = get_autostart_file()
    if not dst.is_file():
        return False
    try:
        txt = dst.read_text(encoding="utf-8", errors="ignore").lower()
        if "hidden=true" in txt or "x-gnome-autostart-enabled=false" in txt:
            return False
        return True
    except Exception:
        return False


def sync_autostart_entry(enabled: bool, minimized: bool = False) -> tuple:
    """XDG standardına uygun ~/.config/autostart/linux-ai-studio.desktop dosyasını oluşturur veya kaldırır."""
    dst = get_autostart_file()
    try:
        if not enabled:
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            return True, "disabled"

        dst.parent.mkdir(parents=True, exist_ok=True)
        root_dir = Path(__file__).resolve().parent.parent
        sys_bin = Path("/usr/bin/linux-ai-studio")

        # .deb / .rpm sistem kurulumunda (/opt/linux-ai-studio) doğrudan /usr/bin/linux-ai-studio kullan
        if str(root_dir).startswith("/opt/") and sys_bin.exists():
            exec_bin = str(sys_bin)
        else:
            run_sh = root_dir / "run.sh"
            exec_bin = f'"{run_sh}"' if " " in str(run_sh) else str(run_sh)

        exec_cmd = f"{exec_bin} --minimized" if minimized else exec_bin

        icon_val = "linux-ai-studio"
        if not Path("/usr/share/icons/hicolor/scalable/apps/linux-ai-studio.svg").is_file():
            svg_local = root_dir / "assets" / "icons" / "app_logo.svg"
            if svg_local.is_file():
                icon_val = str(svg_local)

        lines = [
            "[Desktop Entry]",
            "Version=1.0",
            "Type=Application",
            "Name=Linux AI Studio",
            "GenericName=Local AI Workspace",
            "Comment=Native Local AI Studio for Linux",
            f"Exec={exec_cmd}",
            f"Icon={icon_val}",
            "Terminal=false",
            "Hidden=false",
            "NoDisplay=false",
            "StartupNotify=false",
            "Categories=Development;Science;Utility;",
            "X-GNOME-Autostart-enabled=true",
            "X-MATE-Autostart-enabled=true",
            "X-GNOME-Autostart-Delay=3",
            "X-KDE-autostart-after=panel",
        ]
        dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            dst.chmod(0o644)
        except OSError:
            pass
        return True, str(dst)
    except Exception as e:
        return False, str(e)
