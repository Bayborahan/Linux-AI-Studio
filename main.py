import sys
import os
import threading
import subprocess
import faulthandler
from pathlib import Path

try:
    _crash_log = Path(os.path.expanduser("~/.config/linux_ai_studio/last_crash.log"))
    _crash_log.parent.mkdir(parents=True, exist_ok=True)
    _crash_fh = open(_crash_log, "a", encoding="utf-8")
    faulthandler.enable(file=_crash_fh, all_threads=True)
except Exception:
    faulthandler.enable()

from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QStackedWidget, QSizePolicy
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut
from PyQt6.QtCore import Qt, QTimer, pyqtSlot, QCoreApplication
try:
    # Qt6 WebEngine OpenGL paylaşımını QApplication oluşturulmadan önce başlat
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    import PyQt6.QtWebEngineWidgets  # noqa: F401
except Exception:
    pass

from ui.styles import get_stylesheet
from ui.sidebar import (
    Sidebar,
    PAGE_CHAT,
    PAGE_LIBRARY,
    PAGE_MUSIC,
    PAGE_PHOTO,
    PAGE_VIDEO,
    PAGE_AGENTS,
    PAGE_MODELS,
    PAGE_HF,
    PAGE_SERVER,
    PAGE_SETTINGS,
)
from ui.views.chat_view import ChatView
from ui.views.library_view import LibraryView
from ui.views.music_view import MusicStudioView
from ui.views.photo_view import PhotoStudioView
from ui.views.video_view import VideoStudioView
from ui.views.agent_studio_view import AgentStudioView
from ui.views.models_view import ModelsView
from ui.views.server_view import ServerView
from ui.views.settings_view import SettingsView
from ui.views.hf_view import HuggingFaceView
from ui.widgets.agent_studio.jarvis_overlay import JarvisFloatingBar
from ui.widgets.mini_player_bar import PersistentMiniPlayerBar
from core.library import LibraryManager
from core.logger import setup_logging, get_logger, install_global_excepthook
from core.config_manager import ConfigManager
from core.model_config_store import ModelConfigStore
from core.model_scanner import ModelScanner
from core.llama_engine import LlamaEngineManager
from core.api_gateway import APIGatewayServer
from core.i18n import i18n
from core.ui_translator import UIAutoTranslator
from core.tray_manager import TrayManager
from core.hardware_detector import HardwareDetector
from core.engine_installer import has_any_engine_installed, get_missing_engines_for_task, ENGINES_CATALOG
from ui.widgets.engine_setup_dialog import EngineSetupDialog, ensure_gui_privilege_prompter
from ui.widgets.app_update_dialog import UpdateCheckThread, AppUpdateDialog
from ui.widgets.command_palette import CommandPaletteDialog


def detect_linux_theme(app: QApplication) -> str:
    try:
        scheme = app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Light:
            return "light"
        if scheme == Qt.ColorScheme.Dark:
            return "dark"
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            text=True, stderr=subprocess.DEVNULL, timeout=1
        ).strip().lower()
        if "light" in out or "default" in out:
            gtk = subprocess.check_output(
                ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
                text=True, stderr=subprocess.DEVNULL, timeout=1
            ).strip().lower()
            return "dark" if "dark" in gtk else "light"
        if "dark" in out:
            return "dark"
    except Exception:
        pass
    return "dark"


class LinuxAIStudio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Linux AI Studio")
        self.resize(1380, 900)
        self.config = ConfigManager()
        self.model_store = ModelConfigStore()
        self.library_mgr = LibraryManager(config=self.config)

        self.icons_dir = Path(__file__).resolve().parent / "assets" / "icons"
        self.logo_path = str(self.icons_dir / "app_logo.svg")
        if os.path.exists(self.logo_path):
            self.setWindowIcon(QIcon(self.logo_path))

        i18n.set_language(self.config.get("language", "auto"))

        # İç LLM çıkarım motoru + uygulama açılır açılmaz otomatik başlayan API Ağ Geçidi
        LlamaEngineManager.cleanup_orphan_processes(18080)
        self.llm_engine = LlamaEngineManager(internal_port=18080, parent=self)
        self.api_gateway = APIGatewayServer(
            llm_engine=self.llm_engine,
            port=int(self.config.get("server_port", 8080)),
            expose_lan=bool(self.config.get("server_lan", False)),
            api_key=str(self.config.get("server_api_key", "")),
            parent=self
        )
        self.api_gateway.library_manager = self.library_mgr

        self._init_ui()
        ensure_gui_privilege_prompter(self)
        self.tray_manager = TrayManager(self)

        # Sistem tepsisi durumu (🔴 idle / 🟢 loaded / 🟣 active) — %100 GUI thread güvenli
        self.llm_engine.state_changed.connect(self._on_llm_state_for_tray, Qt.ConnectionType.QueuedConnection)
        self.tray_manager.set_state("idle")

        # Yükle / Boşalt ve Stüdyo yönlendirmeleri
        self._last_drawer_llm_path = self.model_store.get_selected_llm() or ""
        if self.sidebar.llm_card:
            self.sidebar.llm_card.stop_generation_requested.connect(self.chat_view.cancel_stream)
            self.sidebar.llm_card.load_unload_requested.connect(self._handle_sidebar_load_unload)
            if self._last_drawer_llm_path and os.path.isfile(self._last_drawer_llm_path):
                self.sidebar.llm_card.set_target_model(os.path.basename(self._last_drawer_llm_path))
        self.models_view.selected_llm_changed.connect(self._on_models_llm_selected)
        self.chat_view.open_models_requested.connect(lambda: self.sidebar._handle_click(PAGE_MODELS))
        self.chat_view.load_llm_requested.connect(self._load_specific_llm)
        self.chat_view.unload_llm_requested.connect(self.llm_engine.stop_server)
        self.sidebar.set_compact(bool(self.config.get("sidebar_compact", False)), emit_signal=False)
        self.sidebar.compact_toggled.connect(lambda c: self.config.set("sidebar_compact", bool(c)))
        QShortcut(QKeySequence("Ctrl+K"), self).activated.connect(self._open_command_palette)
        self.jarvis_bar = JarvisFloatingBar(
            llm_engine=self.llm_engine,
            gateway=self.api_gateway,
            voice_controller=self.agent_view.voice_ctrl,
            parent=self,
        )
        QShortcut(QKeySequence("Ctrl+Shift+Space"), self).activated.connect(self._toggle_jarvis_bar)
        self.agent_view.open_jarvis_overlay_requested.connect(self._toggle_jarvis_bar)
        self.agent_view.send_to_music_studio.connect(self._send_director_prompt_to_music)
        self.agent_view.send_to_photo_studio.connect(self._send_director_prompt_to_photo)
        i18n.language_changed.connect(self.agent_view.retranslate_ui)
        self.chat_view.studio_bridge_requested.connect(self._bridge_chat_to_studio)
        self.chat_view.studio_media_generated.connect(self._on_chat_studio_media_generated)
        self.chat_view.studio_open_result_requested.connect(self._on_chat_open_studio_result)
        self.chat_view.studio_send_to_video_i2v.connect(self._send_photo_to_video_i2v)
        self.chat_view.studio_job_started.connect(self._on_chat_studio_job_started)
        self.chat_view.studio_progress_updated.connect(self._on_chat_studio_progress)
        self.chat_view.studio_log_received.connect(self._on_chat_studio_log)
        self.chat_view.play_library_music_requested.connect(self.mini_player_bar.play_tracks)
        self.chat_view.seek_library_music_requested.connect(self.mini_player_bar.seek_to_seconds)
        self.mini_player_bar.track_changed.connect(self.chat_view.sync_active_music_track)
        self.library_view.play_music_requested.connect(self.mini_player_bar.play_tracks)
        self.library_view.open_media_in_chat.connect(self._open_library_media_in_chat)
        self.library_view.ask_chat_with_item.connect(self._ask_chat_with_library_item)
        self.library_view.send_image_to_photo.connect(self._send_video_frame_to_photo)
        self.library_view.send_image_to_video.connect(self._send_photo_to_video_i2v)
        i18n.language_changed.connect(self.library_view.retranslate_ui)
        self.models_view.load_llm_requested.connect(self._load_specific_llm)
        self.models_view.unload_llm_requested.connect(self.llm_engine.stop_server)
        self.models_view.open_studio_requested.connect(self._open_model_in_studio)
        self.settings_view.paths_changed.connect(self._refresh_all_model_lists)
        self.hf_view.download_completed.connect(self._on_hf_download_finished)
        self.hf_view.open_model_requested.connect(self._on_hf_open_downloaded_model)
        self.settings_view.hardware_changed.connect(self.models_view.refresh_hardware_context)
        self.models_view.hardware_changed.connect(lambda: self.settings_view.reload_hardware_allocation("llm"))
        self.settings_view.hardware_changed.connect(self.music_view.sync_hardware_from_config)
        self.settings_view.hardware_changed.connect(self.photo_view.sync_hardware_from_config)
        self.photo_view.hardware_changed.connect(lambda: self.settings_view.reload_hardware_allocation("photo"))
        self.settings_view.hardware_changed.connect(self.video_view.sync_hardware_from_config)
        self.video_view.hardware_changed.connect(lambda: self.settings_view.reload_hardware_allocation("video"))
        self.video_view.frame_to_photo_requested.connect(self._send_video_frame_to_photo)
        self.music_view.hardware_changed.connect(lambda: self.settings_view.reload_hardware_allocation("music"))
        self.models_view.open_hardware_settings_requested.connect(self._jump_to_hardware_settings)
        self.models_view.open_downloads_requested.connect(self._jump_to_hf_downloads)
        self.models_view.models_refreshed.connect(self._refresh_studio_models_only)
        self.music_view.open_downloads_requested.connect(self._jump_to_hf_downloads)
        self.music_view.generate_album_cover_requested.connect(self._open_photo_studio_for_album_cover)
        self.photo_view.open_downloads_requested.connect(self._jump_to_hf_downloads)
        self.video_view.open_downloads_requested.connect(self._jump_to_hf_downloads)
        self.photo_view.send_to_video_i2v_requested.connect(self._send_photo_to_video_i2v)
        self.hf_view.dl_mgr.active_count_changed.connect(self.sidebar.set_download_count)
        self.sidebar.set_download_count(self.hf_view.dl_mgr.active_count())
        self.stacked_widget.currentChanged.connect(self._on_page_changed)

        self.ui_translator = UIAutoTranslator(self, parent=self)
        self._translator_filter_installed = False
        i18n.language_changed.connect(self._sync_ui_translator_filter)
        self._sync_ui_translator_filter()
        if i18n.current_lang != "tr":
            self.ui_translator.retranslate_all()

        self.apply_theme_and_font(
            self.config.get("theme", "auto"),
            self.config.get_font_sizes()
        )

        self._active_auto_engine_ids = set()
        self._engine_wizard_dlg = None
        # Uygulama açıldığı anda yerel API sunucusunu otomatik başlat!
        self.api_gateway.start()
        # Kurulu motor yoksa ilk açılış motor kurulum sihirbazını göster
        QTimer.singleShot(500, self._check_first_run_engines)
        self._app_update_thread = None
        self._app_update_dlg = None
        QTimer.singleShot(3500, self._check_app_updates_on_startup)

    def _sync_ui_translator_filter(self):
        app = QApplication.instance()
        if not app or not hasattr(self, "ui_translator"):
            return
        need_filter = (i18n.current_lang != "tr")
        if need_filter and not self._translator_filter_installed:
            app.installEventFilter(self.ui_translator)
            self._translator_filter_installed = True
        elif (not need_filter) and self._translator_filter_installed:
            app.removeEventFilter(self.ui_translator)
            self._translator_filter_installed = False

    def _init_ui(self):
        central_widget = QWidget()
        central_widget.setObjectName("CentralWidget")
        self.setCentralWidget(central_widget)

        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.sidebar = Sidebar(llm_engine=self.llm_engine)
        main_layout.addWidget(self.sidebar)

        right_container = QWidget()
        right_container.setMinimumWidth(0)
        right_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.stacked_widget = QStackedWidget()
        self.stacked_widget.setMinimumWidth(0)
        self.stacked_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        right_layout.addWidget(self.stacked_widget, 1)

        self.mini_player_bar = PersistentMiniPlayerBar(self)
        right_layout.addWidget(self.mini_player_bar)
        main_layout.addWidget(right_container, 1)

        self.hf_view = HuggingFaceView()
        self.chat_view = ChatView(llm_engine=self.llm_engine, gateway=self.api_gateway, library_manager=self.library_mgr)
        self.library_view = LibraryView(library_manager=self.library_mgr)
        self.music_view = MusicStudioView(llm_engine=self.llm_engine, gateway=self.api_gateway, download_manager=self.hf_view.dl_mgr)
        self.photo_view = PhotoStudioView(llm_engine=self.llm_engine, gateway=self.api_gateway, download_manager=self.hf_view.dl_mgr)
        self.video_view = VideoStudioView(llm_engine=self.llm_engine, gateway=self.api_gateway, download_manager=self.hf_view.dl_mgr)
        self.agent_view = AgentStudioView(
            llm_engine=self.llm_engine,
            gateway=self.api_gateway,
            mini_player_bar=self.mini_player_bar,
        )
        self.models_view = ModelsView(llm_engine=self.llm_engine, download_manager=self.hf_view.dl_mgr)
        self.server_view = ServerView(llm_engine=self.llm_engine, gateway=self.api_gateway)
        self.settings_view = SettingsView(on_appearance_changed=self.apply_theme_and_font)
        self.chat_view.chat_font_changed.connect(self._on_chat_font_zoomed)

        for v in (
            self.chat_view, self.library_view, self.music_view, self.photo_view, self.video_view,
            self.agent_view, self.models_view, self.hf_view, self.server_view, self.settings_view
        ):
            self.stacked_widget.addWidget(v)

        self.sidebar.navigation_changed.connect(self.stacked_widget.setCurrentIndex)

    def _refresh_all_model_lists(self):
        self.models_view._refresh_all_tabs()
        self.models_view.refresh_hardware_context()
        self.chat_view._refresh_llm_models()
        self.music_view._refresh_models()
        self.photo_view._refresh_models()
        self.video_view._refresh_models()

    @pyqtSlot(str)
    def _on_llm_state_for_tray(self, st: str):
        self.tray_manager.set_state("active" if st in ("active", "loading") else st)

    def _jump_to_hf_downloads(self):
        self.sidebar._handle_click(PAGE_HF)
        self.hf_view.main_tabs.setCurrentIndex(self.hf_view.downloads_tab_idx)

    def _open_photo_studio_for_album_cover(self, prompt: str, track: dict):
        self.sidebar._handle_click(PAGE_PHOTO)
        if hasattr(self.photo_view, "prompt_text") and prompt:
            self.photo_view.prompt_text.setPlainText(prompt)
        if hasattr(self.photo_view, "status_lbl"):
            t_name = (track or {}).get("title", "")
            self.photo_view.status_lbl.setText(
                i18n.pick(
                    f"🎨 '{t_name}' albüm kapağı istemi hazır! Görsel üretip Müzik Klibi penceresinden seçebilirsiniz.",
                    f"🎨 Album cover prompt ready for '{t_name}'! Generate it and select it in the Music Video dialog.",
                )
            )

    def _toggle_jarvis_bar(self):
        if hasattr(self, "jarvis_bar"):
            self.jarvis_bar.toggle_overlay()

    def _send_director_prompt_to_music(self, prompt_text: str):
        self.sidebar._handle_click(PAGE_MUSIC)
        if hasattr(self.music_view, "prompt_text") and prompt_text:
            self.music_view.prompt_text.setPlainText(prompt_text)

    def _send_director_prompt_to_photo(self, prompt_text: str):
        self.sidebar._handle_click(PAGE_PHOTO)
        if hasattr(self.photo_view, "prompt_text") and prompt_text:
            self.photo_view.prompt_text.setPlainText(prompt_text)

    def _open_library_media_in_chat(self, payload: dict):
        self.sidebar._handle_click(PAGE_CHAT)
        self.chat_view.open_library_media_card(payload)

    def _ask_chat_with_library_item(self, prompt_text: str, item: dict):
        self.sidebar._handle_click(PAGE_CHAT)
        self.chat_view.ask_about_library_item(prompt_text, item)

    def _check_app_updates_on_startup(self):
        if not self.config.get("auto_check_updates", True):
            return
        self._app_update_thread = UpdateCheckThread(self)
        self._app_update_thread.checked.connect(self._on_startup_app_update_checked, Qt.ConnectionType.QueuedConnection)
        self._app_update_thread.start()

    @pyqtSlot(dict)
    def _on_startup_app_update_checked(self, info: dict):
        if hasattr(self, "settings_view") and hasattr(self.settings_view, "apply_app_update_info"):
            self.settings_view.apply_app_update_info(info)
        if not info.get("ok") or not info.get("update_available"):
            return
        latest = info.get("latest_version", "")
        if latest and self.config.get("skipped_update_version", "") == latest:
            return
        if self.isVisible():
            self._app_update_dlg = AppUpdateDialog(info, startup_prompt=True, parent=self)
            self._app_update_dlg.show()
        elif hasattr(self, "tray_manager") and self.tray_manager.tray_icon:
            self.tray_manager.tray_icon.showMessage(
                "Linux AI Studio",
                i18n.pick(f"Yeni sürüm yayınlandı: v{latest}. Ayarlardan güncelleyebilirsiniz.", f"New version released: v{latest}. Update from Settings."),
                self.tray_manager.tray_icon.MessageIcon.Information,
                5000
            )

    def _check_first_run_engines(self):
        if has_any_engine_installed() or self.config.get("skip_engine_wizard", False):
            return
        self._open_engine_setup_dialog(first_run=True)

    def _open_engine_setup_dialog(self, auto_engines: list = None, reason_text: str = "", first_run: bool = False):
        dlg = EngineSetupDialog(
            auto_install_engines=auto_engines,
            reason_text=reason_text,
            first_run=first_run,
            parent=self
        )
        dlg.engines_installed.connect(self._on_engines_installed)
        if auto_engines:
            eids = set(auto_engines)
            self._active_auto_engine_ids.update(eids)
            dlg.finished.connect(lambda _r, s=eids: self._active_auto_engine_ids.difference_update(s))
        self._engine_wizard_dlg = dlg
        dlg.show()

    def _on_engines_installed(self, _installed_ids: list):
        HardwareDetector.get_gpu_details(force=True)
        self.settings_view._check_versions()
        self._refresh_all_model_lists()

    def _on_hf_open_downloaded_model(self, category: str, model_path: str):
        if category == "llm":
            self.sidebar._handle_click(PAGE_CHAT)
            if model_path and os.path.isfile(model_path):
                self._load_specific_llm(model_path)
            else:
                self.sidebar._handle_click(PAGE_MODELS)
            return
        self._open_model_in_studio(category, model_path)

    def _on_hf_download_finished(self, task: dict):
        self._refresh_all_model_lists()
        self.models_view.reload_open_drawer_if_any()
        if isinstance(task, dict) and task.get("linked"):
            return
        mname = (task or {}).get("display_name") or (task or {}).get("repo_id") or "Model"
        vnote = str((task or {}).get("verified_note") or "").strip()
        if hasattr(self, "tray_manager") and self.tray_manager.tray_icon:
            body = i18n.tr(
                "hf.tray_dl_done",
                "{name} indirildi ve doğrulandı{vnote}. Kullanıma hazır!",
                name=mname,
                vnote=(f" ({vnote})" if vnote else ""),
            )
            self.tray_manager.tray_icon.showMessage(
                "Linux AI Studio",
                body,
                self.tray_manager.tray_icon.MessageIcon.Information,
                4000,
            )
        missing = [eid for eid in get_missing_engines_for_task(task) if eid not in self._active_auto_engine_ids]
        if missing:
            names = ", ".join(ENGINES_CATALOG.get(eid, {}).get("name", eid) for eid in missing)
            reason = i18n.pick(
                f"'{mname}' indirildi. Bu modeli çalıştırmak için gerekli motor ({names}) sistemde kurulu değil — otomatik olarak kuruluyor...",
                f"'{mname}' downloaded. The required inference engine ({names}) is not installed yet — installing automatically..."
            )
            QTimer.singleShot(200, lambda m=missing, r=reason: self._open_engine_setup_dialog(auto_engines=m, reason_text=r))

    def _jump_to_hardware_settings(self):
        self.sidebar._handle_click(PAGE_SETTINGS)
        self.settings_view.open_hardware_tab()

    def _on_page_changed(self, idx: int):
        if idx == PAGE_CHAT:  # Sohbet
            self.chat_view._refresh_llm_models()
        elif idx == PAGE_LIBRARY:  # Kütüphane
            self.library_view.refresh_view()
        elif idx == PAGE_MUSIC:  # Müzik Studio
            self.music_view.sync_hardware_from_config()
        elif idx == PAGE_PHOTO:  # Görsel Studio
            self.photo_view.sync_hardware_from_config()
        elif idx == PAGE_VIDEO:  # Video Studio
            self.video_view.sync_hardware_from_config()
        elif idx == PAGE_MODELS:  # Modeller
            self.models_view.ensure_loaded()
            self.models_view.refresh_hardware_context()
        elif idx == PAGE_HF:  # Hugging Face
            self.hf_view.ensure_loaded()
        elif idx == PAGE_SETTINGS:  # Ayarlar
            self.settings_view.reload_hardware_allocation()
        elif idx == PAGE_SERVER:  # Sunucu
            st = "loaded" if self.llm_engine.is_running() else ("loading" if self.llm_engine.is_loading() else "idle")
            self.server_view._refresh_active_model_badge(st)

    def _default_llm_backend(self) -> str:
        alloc = self.config.get("hardware_allocation", {}).get("llm", {})
        return (alloc.get("engine") or "vulkan").lower().split()[0]

    def _load_specific_llm(self, model_path: str, model_cfg: dict = None, model_meta: dict = None):
        if not model_path or not os.path.isfile(model_path):
            self.api_gateway.log_received.emit("[!] Yüklenecek dil modeli bulunamadı. Lütfen Modeller sekmesinden bir model seçin.")
            return
        cfg = model_cfg if model_cfg is not None else self.model_store.get_model_config(model_path, model_meta)
        self.model_store.set_selected_llm(model_path)
        self._last_drawer_llm_path = model_path
        if self.sidebar.llm_card:
            self.sidebar.llm_card.set_target_model(os.path.basename(model_path))
        hw_alloc = self.config.get("hardware_allocation", {}).get("llm", {})
        threading.Thread(target=self.llm_engine.start_model, args=(model_path, cfg, hw_alloc, model_meta), daemon=True).start()

    def _handle_chat_load_unload(self, chosen_path: str):
        if self.llm_engine.is_running() or (self.llm_engine.process and self.llm_engine.process.poll() is None):
            self.llm_engine.stop_server()
            return
        target = chosen_path or self.model_store.get_selected_llm()
        if not target or not os.path.isfile(target):
            # İlk bulunan LLM modelini dene
            llm_dir = self.config.get("paths", {}).get("llm", "")
            found = ModelScanner.scan_directory(llm_dir, category="llm")
            target = found[0]["path"] if found else ""
        self._load_specific_llm(target)

    def _on_models_llm_selected(self, model_path: str):
        if model_path and os.path.isfile(model_path):
            self._last_drawer_llm_path = model_path
            if self.sidebar.llm_card:
                self.sidebar.llm_card.set_target_model(os.path.basename(model_path))

    def _handle_sidebar_load_unload(self):
        if self.llm_engine.is_busy_or_loaded() or (self.llm_engine.process and self.llm_engine.process.poll() is None):
            self.llm_engine.stop_server()
            return

        self.models_view.flush_pending_saves()

        chosen = ""
        drawer_info = getattr(self.models_view.drawer, "model_info", None) or {}
        if drawer_info.get("category") in ("llm", "cortiq") and os.path.isfile(drawer_info.get("path", "")):
            chosen = drawer_info["path"]
        elif getattr(self, "_last_drawer_llm_path", "") and os.path.isfile(self._last_drawer_llm_path):
            chosen = self._last_drawer_llm_path
        else:
            chosen = self.model_store.get_selected_llm()

        if not chosen or not os.path.isfile(chosen):
            llm_dir = self.config.get("paths", {}).get("llm", "")
            found = ModelScanner.scan_directory(llm_dir, category="llm")
            chosen = found[0]["path"] if found else ""

        if not chosen or not os.path.isfile(chosen):
            self.sidebar._handle_click(PAGE_MODELS)
            return

        model_meta = drawer_info if drawer_info.get("path") == chosen else None
        self._load_specific_llm(chosen, model_meta=model_meta)

    def _refresh_studio_models_only(self):
        self.chat_view._refresh_llm_models()
        self.music_view._refresh_models()
        self.photo_view._refresh_models()
        self.video_view._refresh_models()

    def _send_photo_to_video_i2v(self, img_path: str):
        self.sidebar._handle_click(PAGE_VIDEO)
        if hasattr(self.video_view, "set_i2v_from_photo"):
            self.video_view.set_i2v_from_photo(img_path)

    def _send_video_frame_to_photo(self, frame_png: str):
        self.sidebar._handle_click(PAGE_PHOTO)
        if hasattr(self.photo_view, "_import_external_image"):
            self.photo_view._import_external_image(frame_png)

    def _bridge_chat_to_studio(self, category: str, prompt_text: str):
        idx_map = {"music": PAGE_MUSIC, "photo": PAGE_PHOTO, "video": PAGE_VIDEO}
        target_idx = idx_map.get(category)
        if target_idx is None:
            return
        self.sidebar._handle_click(target_idx)
        if category == "photo" and hasattr(self.photo_view, "prompt_text"):
            self.photo_view.prompt_text.setPlainText(prompt_text)
        elif category == "music" and hasattr(self.music_view, "prompt_text"):
            self.music_view.prompt_text.setPlainText(prompt_text)
        elif category == "video" and hasattr(self.video_view, "prompt_text"):
            self.video_view.prompt_text.setPlainText(prompt_text)

    def _on_chat_studio_job_started(self, category: str, plan: dict):
        """Sohbetten onaylanıp başlayan üretimin model ve istem bilgisini ilgili Studio sekmesine yansıtır."""
        view = {"photo": self.photo_view, "music": self.music_view, "video": self.video_view}.get(category)
        if view is None or not isinstance(plan, dict):
            return
        params = plan.get("params") or {}
        try:
            mp = params.get("model_path", "")
            if mp and hasattr(view, "select_model_by_path"):
                view.select_model_by_path(mp)
            if params.get("prompt") and hasattr(view, "prompt_text"):
                view.prompt_text.setPlainText(params["prompt"])
            if params.get("negative_prompt") and hasattr(view, "neg_edit"):
                view.neg_edit.setText(params["negative_prompt"])
            if category == "photo":
                if params.get("width") and hasattr(view, "w_spin"):
                    view.w_spin.setValue(int(params["width"]))
                if params.get("height") and hasattr(view, "h_spin"):
                    view.h_spin.setValue(int(params["height"]))
            elif category == "music" and params.get("lyrics") and hasattr(view, "lyrics_text"):
                view.lyrics_text.setPlainText(params["lyrics"])
            if hasattr(view, "console_box"):
                view.console_box.append(f"[Chat] {plan.get('summary', '')}")
        except Exception:
            pass

    def _on_chat_studio_log(self, category: str, line: str):
        view = {"photo": self.photo_view, "music": self.music_view, "video": self.video_view}.get(category)
        if view is None or not line:
            return
        try:
            if hasattr(view, "_on_log"):
                view._on_log(line)
            elif hasattr(view, "console_box"):
                view.console_box.append(line)
        except Exception:
            pass

    def _on_chat_studio_progress(self, category: str, pct: int, msg: str, preview_path: str):
        """Sohbetten tetiklenen üretimin canlı ilerlemesini ilgili Studio sekmesine de yansıtır."""
        view = {"photo": self.photo_view, "music": self.music_view, "video": self.video_view}.get(category)
        if view is None:
            return
        try:
            if pct >= 0 and hasattr(view, "progress_bar"):
                view.progress_bar.setValue(max(0, min(100, pct)))
                view.progress_bar.setFormat(f"[Chat] %{max(0, min(100, pct))} • {msg}")
            if msg and hasattr(view, "status_lbl"):
                view.status_lbl.setText(f"[Chat] {msg}")
            if preview_path and category == "photo" and hasattr(view, "_on_live_preview"):
                view._on_live_preview(preview_path)
        except Exception:
            pass

    def _on_chat_studio_media_generated(self, category: str, rec: dict):
        """Sohbet orkestratörünün ürettiği görsel/müzik/videoyu ilgili Studio kütüphanesine anında ekler."""
        if not isinstance(rec, dict):
            return
        try:
            if category == "photo" and hasattr(self.photo_view, "library"):
                self.photo_view.library.add_item(rec)
                if hasattr(self.photo_view, "_open_item_on_canvas"):
                    self.photo_view._open_item_on_canvas(rec)
            elif category == "music" and hasattr(self.music_view, "library"):
                self.music_view.library.add_track(rec)
                if hasattr(self.music_view, "_render_track_list"):
                    self.music_view._render_track_list()
            elif category == "video" and hasattr(self.video_view, "library"):
                self.video_view.library.add_item(rec)
                if hasattr(self.video_view, "_open_item_on_canvas"):
                    self.video_view._open_item_on_canvas(rec, autoplay=False)
        except Exception:
            pass

    def _on_chat_open_studio_result(self, category: str, payload: dict):
        """Sohbet kartındaki 'Stüdyoda Aç' veya 'Stüdyoda Düzenle' aksiyonunu ilgili sekmeye bağlar."""
        idx_map = {"music": PAGE_MUSIC, "photo": PAGE_PHOTO, "video": PAGE_VIDEO}
        target_idx = idx_map.get(category)
        if target_idx is None:
            return
        self.sidebar._handle_click(target_idx)
        if not isinstance(payload, dict):
            return
        # 1) Plan düzenleme modu (henüz üretilmemişse modeli ve promptu stüdyoya aktar)
        if isinstance(payload.get("plan"), dict):
            params = payload["plan"].get("params") or {}
            mp = params.get("model_path", "")
            if category == "photo":
                if mp and hasattr(self.photo_view, "select_model_by_path"):
                    self.photo_view.select_model_by_path(mp)
                if params.get("prompt") and hasattr(self.photo_view, "prompt_text"):
                    self.photo_view.prompt_text.setPlainText(params["prompt"])
                if params.get("negative_prompt") and hasattr(self.photo_view, "neg_edit"):
                    self.photo_view.neg_edit.setText(params["negative_prompt"])
            elif category == "music":
                if mp and hasattr(self.music_view, "select_model_by_path"):
                    self.music_view.select_model_by_path(mp)
                if params.get("prompt") and hasattr(self.music_view, "prompt_text"):
                    self.music_view.prompt_text.setPlainText(params["prompt"])
                if params.get("lyrics") and hasattr(self.music_view, "lyrics_text"):
                    self.music_view.lyrics_text.setPlainText(params["lyrics"])
            elif category == "video":
                if mp and hasattr(self.video_view, "select_model_by_path"):
                    self.video_view.select_model_by_path(mp)
                if params.get("prompt") and hasattr(self.video_view, "prompt_text"):
                    self.video_view.prompt_text.setPlainText(params["prompt"])
                if params.get("negative_prompt") and hasattr(self.video_view, "neg_edit"):
                    self.video_view.neg_edit.setText(params["negative_prompt"])
            return

        # 2) Tamamlanmış medya kaydını ilgili stüdyoda aç
        if category == "photo" and hasattr(self.photo_view, "_open_item_on_canvas"):
            self.photo_view._open_item_on_canvas(payload)
        elif category == "music" and payload.get("id") and hasattr(self.music_view, "_play_track_by_id"):
            self.music_view._play_track_by_id(payload["id"])
        elif category == "video" and hasattr(self.video_view, "_open_item_on_canvas"):
            self.video_view._open_item_on_canvas(payload, autoplay=False)

    def _open_model_in_studio(self, category: str, model_path: str):
        idx_map = {"music": PAGE_MUSIC, "photo": PAGE_PHOTO, "video": PAGE_VIDEO}
        target_idx = idx_map.get(category)
        if target_idx is None:
            return
        self.sidebar._handle_click(target_idx)
        # İlgili stüdyoda modeli otomatik seç
        if category == "music" and hasattr(self.music_view, "select_model_by_path"):
            self.music_view.select_model_by_path(model_path)
        elif category == "video" and hasattr(self.video_view, "select_model_by_path"):
            self.video_view.select_model_by_path(model_path)
        elif category == "photo" and hasattr(self.photo_view, "select_model_by_path"):
            self.photo_view.select_model_by_path(model_path)

    def _toggle_dark_light_theme(self):
        cur = str(self.config.get("theme", "auto")).lower()
        if cur == "auto":
            app = QApplication.instance()
            resolved = detect_linux_theme(app) if app else "dark"
            nxt = "light" if resolved == "dark" else "dark"
        else:
            nxt = "light" if cur == "dark" else "dark"
        self.config.set("theme", nxt)
        self.apply_theme_and_font(nxt, self.config.get_font_sizes())

    def _build_command_palette_actions(self) -> list[dict]:
        cat_nav = i18n.pick("Sekme", "Tab")
        cat_act = i18n.pick("Aksiyon", "Action")
        cat_mdl = i18n.pick("LLM Model", "LLM Model")
        actions = [
            {
                "id": f"nav_{idx}",
                "category": cat_nav,
                "title": name,
                "subtitle": i18n.pick("Sekmesine geç", "Switch to tab"),
                "keywords": f"tab sekme git {name}",
                "callback": lambda i=idx: self.sidebar._handle_click(i),
            }
            for name, idx, _ in self.sidebar._get_nav_items()
        ]
        actions.extend([
            {
                "id": "act_jarvis",
                "category": cat_act,
                "title": i18n.pick("Jarvis Yüzen Komut Çubuğu (Ctrl+Shift+Space)", "Jarvis Floating Command Bar (Ctrl+Shift+Space)"),
                "subtitle": i18n.pick("Sesli asistan, ekran analizi ve hızlı soru", "Voice assistant, screen vision & quick ask"),
                "keywords": "jarvis voice ses ekran screen spotlight overlay ajan agent",
                "callback": self._toggle_jarvis_bar,
            },
            {
                "id": "act_new_chat",
                "category": cat_act,
                "title": i18n.pick("Yeni Sohbet Başlat", "Start New Chat"),
                "subtitle": i18n.pick("Temiz sohbet oturumu aç", "Open a clean chat session"),
                "keywords": "yeni sohbet new chat clear",
                "callback": lambda: (self.sidebar._handle_click(PAGE_CHAT), self.chat_view._new_chat()),
            },
            {
                "id": "act_doctor",
                "category": cat_act,
                "title": i18n.pick("Sistem Doktorunu Çalıştır", "Run System Doctor"),
                "subtitle": i18n.pick("Sıcaklık, RAM, disk ve servis teşhisi", "Scan temps, RAM, disk & services"),
                "keywords": "doktor doctor sistem system ram cpu gpu",
                "callback": lambda: (self.sidebar._handle_click(PAGE_CHAT), self.chat_view._run_quick_system_doctor()),
            },
            {
                "id": "act_personas",
                "category": cat_act,
                "title": i18n.pick("Özel Asistan Kişilikleri", "Custom Assistant Personas"),
                "subtitle": i18n.pick("Özel sistem promptlarını ekle / düzenle", "Manage custom system prompts"),
                "keywords": "persona kisilik prompt sablon template",
                "callback": lambda: (self.sidebar._handle_click(PAGE_CHAT), self.chat_view._open_persona_dialog()),
            },
            {
                "id": "act_sidebar",
                "category": cat_act,
                "title": i18n.pick("Yan Menüyü Daralt / Genişlet", "Toggle Compact Sidebar"),
                "subtitle": i18n.pick("Sadece ikonlu kompakt görünüm", "Icon-only compact sidebar mode"),
                "keywords": "sidebar menu daralt genislet compact",
                "callback": lambda: self.sidebar.set_compact(not self.sidebar.is_compact()),
            },
            {
                "id": "act_theme",
                "category": cat_act,
                "title": i18n.pick("Koyu / Açık Tema Değiştir", "Toggle Dark / Light Theme"),
                "subtitle": i18n.pick("Uygulama temasını anında değiştir", "Switch application theme immediately"),
                "keywords": "tema theme dark light koyu acik",
                "callback": self._toggle_dark_light_theme,
            },
        ])
        if self.llm_engine.is_running() or self.llm_engine.is_loading():
            actions.append({
                "id": "mdl_unload",
                "category": cat_mdl,
                "title": i18n.pick("Aktif LLM Modelini Bellekten Boşalt", "Unload Active LLM Model"),
                "subtitle": self.llm_engine.current_model_name or "",
                "keywords": "unload bosalt durdur stop vram ram",
                "callback": self.llm_engine.stop_server,
            })
        llm_dir = (self.config.get("paths", {}) or {}).get("llm", "")
        found = ModelScanner.scan_directory(llm_dir, category="llm") if llm_dir else []
        for item in found[:12]:
            mp = item.get("path", "")
            mname = item.get("name") or os.path.basename(mp)
            sz = item.get("size_str") or ""
            actions.append({
                "id": f"mdl_{mp}",
                "category": cat_mdl,
                "title": i18n.pick(f"Yükle: {mname}", f"Load: {mname}"),
                "subtitle": sz,
                "keywords": f"load yukle model llm {mname}",
                "callback": lambda p=mp: (self.sidebar._handle_click(PAGE_CHAT), self._load_specific_llm(p)),
            })
        return actions

    def _open_command_palette(self):
        dlg = CommandPaletteDialog(self._build_command_palette_actions(), parent=self)
        dlg.exec()

    def _shutdown_services(self):
        def _safe(fn):
            try:
                fn()
            except Exception as exc:
                get_logger("main").debug("Kapanış temizliği uyarısı: %s", exc)

        _safe(self.models_view.flush_pending_saves)
        if hasattr(self, "chat_view"):
            _safe(self.chat_view.cancel_stream)
            if getattr(self.chat_view, "mcp_mgr", None):
                _safe(self.chat_view.mcp_mgr.shutdown_all)
        for view_name in ("music_view", "photo_view", "video_view"):
            view = getattr(self, view_name, None)
            eng = getattr(view, "engine_mgr", None) if view is not None else None
            if eng is not None and hasattr(eng, "stop_generation"):
                _safe(eng.stop_generation)
        if hasattr(self, "mini_player_bar"):
            _safe(self.mini_player_bar.stop_and_hide)
        from core.local_tts import LocalTTSSpeaker
        _safe(LocalTTSSpeaker.stop)
        if hasattr(self, "agent_view"):
            _safe(self.agent_view.shutdown)
        if hasattr(self, "hf_view"):
            _safe(self.hf_view.shutdown)
        _safe(self.api_gateway.stop)
        _safe(self.llm_engine.stop_server)
        _safe(self.llm_engine.shutdown_poller)
        if hasattr(self, "tray_manager") and getattr(self.tray_manager, "tray_icon", None):
            _safe(self.tray_manager.tray_icon.hide)

    def closeEvent(self, event):
        self.models_view.flush_pending_saves()
        if self.config.get("minimize_to_tray", True):
            event.ignore()
            self.hide()
            self.tray_manager.tray_icon.showMessage(
                "Linux AI Studio",
                i18n.pick(
                    "Uygulama ve yerel API sunucusu sistem tepsisinde çalışmaya devam ediyor.",
                    "Application and local API server continue running in the system tray.",
                ),
                self.tray_manager.tray_icon.MessageIcon.Information,
                2000
            )
        else:
            self._shutdown_services()
            event.accept()
            app = QApplication.instance()
            if app:
                app.quit()

    def _force_quit(self):
        self._shutdown_services()
        app = QApplication.instance()
        if app:
            app.quit()

    def _on_chat_font_zoomed(self, font_sizes: dict):
        self.apply_theme_and_font(self.config.get("theme", "auto"), font_sizes)
        if hasattr(self, "settings_view") and isinstance(font_sizes, dict) and "chat" in font_sizes:
            self.settings_view.sync_chat_font_slider(int(font_sizes["chat"]))

    def apply_theme_and_font(self, theme: str, font_sizes):
        app = QApplication.instance()
        if not app:
            return
        resolved = detect_linux_theme(app) if theme == "auto" else theme
        chat_ff = str(self.config.get("chat_font_family", "") or "")
        app.setStyleSheet(get_stylesheet(theme=resolved, font_sizes=font_sizes, chat_font_family=chat_ff))
        for w in app.allWidgets():
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()


def main():
    setup_logging()
    install_global_excepthook()
    get_logger("main").info("Linux AI Studio başlatılıyor")
    app = QApplication(sys.argv)
    app.setApplicationName("Linux AI Studio")
    app.setDesktopFileName("linux-ai-studio")
    app.setQuitOnLastWindowClosed(False)

    logo = Path(__file__).resolve().parent / "assets" / "icons" / "app_logo.svg"
    if logo.is_file():
        app.setWindowIcon(QIcon(str(logo)))

    window = LinuxAIStudio()
    app.aboutToQuit.connect(window.models_view.flush_pending_saves)
    start_min = (
        any(a in ("--minimized", "--tray", "-m") for a in sys.argv[1:])
        or bool(window.config.get("start_in_tray", False))
    )
    if start_min:
        QTimer.singleShot(
            500,
            lambda: window.tray_manager.tray_icon.showMessage(
                "Linux AI Studio",
                i18n.pick(
                    "Linux AI Studio sistem tepsisinde başlatıldı.",
                    "Linux AI Studio started in the system tray."
                ),
                window.tray_manager.tray_icon.MessageIcon.Information,
                2500
            )
        )
    else:
        window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
