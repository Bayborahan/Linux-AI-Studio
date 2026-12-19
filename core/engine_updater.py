from PyQt6.QtCore import QObject, pyqtSignal
from core.i18n import i18n
from core.engine_installer import (
    ENGINES_CATALOG,
    MUSIC_ENGINE_IDS,
    VIDEO_ENGINE_IDS,
    ALL_BACKENDS,
    is_engine_installed,
    get_installed_version,
    get_raw_installed_version,
    fetch_latest_remote_version,
    install_engine
)

class EngineUpdater(QObject):
    version_checked = pyqtSignal(dict)
    update_progress = pyqtSignal(str, str)
    update_finished = pyqtSignal(str, bool, str)

    def fetch_all_versions(self):
        results = {}
        non_versions = {
            "",
            "Erişilemedi",
            "Yerel",
            "Unreachable",
            "Local",
            i18n.tr("logs.installer.unreachable"),
            i18n.tr("logs.installer.local"),
        }
        for eng_id, meta in ENGINES_CATALOG.items():
            installed = is_engine_installed(eng_id)
            local_display = get_installed_version(eng_id) if installed else ""
            local_raw = get_raw_installed_version(eng_id) if installed else ""
            remote_ver = fetch_latest_remote_version(meta.get("repo", ""), eng_id=eng_id)
            has_update = (not installed) or (
                remote_ver not in non_versions and local_raw.removesuffix("-native") != remote_ver
            )
            results[eng_id] = {
                "name": meta["name"],
                "desc": meta["desc"],
                "installed": installed,
                "local_ver": local_display,
                "remote_ver": remote_ver,
                "has_update": has_update
            }
        self.version_checked.emit(results)

    def update_single_engine(self, eng_id: str, backends=None):
        ok, msg = install_engine(
            eng_id,
            log_cb=lambda line: self.update_progress.emit(eng_id, line),
            backends=backends or ALL_BACKENDS
        )
        self.update_finished.emit(eng_id, ok, msg)

    def install_core_engines(self):
        for eng_id in ("llama_cpp", "sd_cpp", "cortiq"):
            self.update_single_engine(eng_id)

    def install_video_engines(self):
        for eng_id in VIDEO_ENGINE_IDS:
            self.update_single_engine(eng_id)

    def install_music_engines(self):
        for eng_id in MUSIC_ENGINE_IDS:
            self.update_single_engine(eng_id)
