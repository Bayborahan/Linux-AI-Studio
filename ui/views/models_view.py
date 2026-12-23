import os
import re
import shutil
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QLabel,
    QScrollArea, QFrame, QPushButton, QLineEdit, QSizePolicy, QMessageBox
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
from core.config_manager import ConfigManager
from core.model_scanner import ModelScanner
from core.model_config_store import ModelConfigStore
from core.media_bundle_analyzer import classify_cortiq_cmf_category
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.models import ModelSettingsDrawer, ModelCard, MediaBundleCard


class ModelsView(QWidget):
    load_llm_requested = pyqtSignal(str, dict, dict)
    unload_llm_requested = pyqtSignal()
    open_studio_requested = pyqtSignal(str, str)
    open_hardware_settings_requested = pyqtSignal()
    open_downloads_requested = pyqtSignal()
    models_refreshed = pyqtSignal()
    hardware_changed = pyqtSignal()
    selected_llm_changed = pyqtSignal(str)

    DRAWER_TARGET_WIDTH = 500

    def __init__(self, llm_engine=None, download_manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ModelsView")
        self.config = ConfigManager()
        self.store = ModelConfigStore()
        self.llm_engine = llm_engine
        self.download_manager = download_manager
        self._search_text = ""
        self._selected_model_path = ""
        self._drawer_open = False
        self._drawer_anim = None
        self._cached_by_cat = {}
        self._cards = []
        self._needs_rescan = True
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(160)
        self._search_timer.timeout.connect(lambda: self._refresh_all_tabs(rescan=False))

        if self.llm_engine is not None:
            self.llm_engine.state_changed.connect(self._on_engine_state_changed, Qt.ConnectionType.QueuedConnection)
        i18n.language_changed.connect(self.retranslate_ui)
        self._init_ui()

    @pyqtSlot(str)
    def _on_engine_state_changed(self, st: str):
        if st in ("loaded", "idle"):
            self._sync_card_visual_states()
            if self._drawer_open:
                self.drawer._sync_engine_lock_state(st)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top_bar = QHBoxLayout()
        self.title_lbl = QLabel()
        self.title_lbl.setProperty("role", "page-title")
        top_bar.addWidget(self.title_lbl)
        top_bar.addStretch()

        self.search_edit = QLineEdit()
        self.search_edit.setFixedWidth(240)
        self.search_edit.setPlaceholderText("Model, yayıncı veya quant ara...")
        self.search_edit.textChanged.connect(self._on_search_changed)
        top_bar.addWidget(self.search_edit)

        self.dedup_btn = QPushButton(i18n.pick("Ortak Havuz (Dedup)", "Shared Pool (Dedup)"))
        self.dedup_btn.setProperty("class", "mini-btn")
        self.dedup_btn.setIcon(load_svg_icon("ui_link.svg", "#60a5fa", 13))
        self.dedup_btn.setToolTip(i18n.pick(
            "Yinelenen VAE/Dil/Model dosyalarını SHA256 ile bulup 0 MB symlink ile tekilleştirerek GB'larca disk alanı kazan",
            "Find duplicate VAE/Encoder/Model files via SHA256 and replace with 0 MB symlinks to save GBs of disk space",
        ))
        self.dedup_btn.clicked.connect(self._open_shared_pool_dedup)
        top_bar.addWidget(self.dedup_btn)

        self.open_dir_btn = QPushButton("Klasörü Aç")
        self.open_dir_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 14))
        self.open_dir_btn.clicked.connect(self._open_current_folder)
        top_bar.addWidget(self.open_dir_btn)

        self.refresh_btn = QPushButton()
        self.refresh_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 14))
        self.refresh_btn.clicked.connect(self._hard_refresh_all)
        top_bar.addWidget(self.refresh_btn)
        root.addLayout(top_bar)

        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setProperty("class", "browser-tabs")
        body_row.addWidget(self.tabs, 1)

        self.drawer = ModelSettingsDrawer(llm_engine=self.llm_engine, download_manager=self.download_manager, parent=self)
        self.drawer.open_downloads_requested.connect(self.open_downloads_requested.emit)
        self.drawer.hardware_alloc_changed.connect(lambda _d: self.hardware_changed.emit())
        self.drawer.setMinimumWidth(0)
        self.drawer.setMaximumWidth(0)
        self.drawer.setVisible(False)
        self.drawer.close_requested.connect(self.close_drawer)
        self.drawer.delete_model_requested.connect(self._request_delete_model)
        self.drawer.bundle_files_changed.connect(self._hard_refresh_all)
        self.drawer.load_llm_requested.connect(self.load_llm_requested.emit)
        self.drawer.unload_llm_requested.connect(self.unload_llm_requested.emit)
        self.drawer.open_studio_requested.connect(self.open_studio_requested.emit)
        self.drawer.open_hardware_settings_requested.connect(self.open_hardware_settings_requested.emit)
        body_row.addWidget(self.drawer)

        root.addLayout(body_row, 1)

        self._tab_categories = ["llm", "music", "photo", "video"]
        self.retranslate_ui()

    def _animate_drawer(self, target_width: int, hide_on_end: bool = False):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        if target_width > 0:
            self.drawer.setVisible(True)

        cur_w = self.drawer.width() if self.drawer.isVisible() else 0
        anim_min = QPropertyAnimation(self.drawer, b"minimumWidth")
        anim_min.setDuration(220)
        anim_min.setStartValue(cur_w)
        anim_min.setEndValue(target_width)
        anim_min.setEasingCurve(QEasingCurve.Type.OutCubic)

        anim_max = QPropertyAnimation(self.drawer, b"maximumWidth")
        anim_max.setDuration(220)
        anim_max.setStartValue(cur_w)
        anim_max.setEndValue(target_width)
        anim_max.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp = QParallelAnimationGroup(self)
        grp.addAnimation(anim_min)
        grp.addAnimation(anim_max)
        if hide_on_end:
            grp.finished.connect(lambda: self.drawer.setVisible(False))
        self._drawer_anim = grp
        grp.start()

    def open_drawer_for_model(self, model_info: dict):
        self._selected_model_path = model_info["path"]
        if model_info.get("category") in ("llm", "cortiq"):
            self.selected_llm_changed.emit(model_info["path"])
        self.drawer.load_model(model_info)
        if not self._drawer_open:
            self._drawer_open = True
            self._animate_drawer(self.DRAWER_TARGET_WIDTH, hide_on_end=False)
        self._sync_card_visual_states()

    def flush_pending_saves(self):
        if hasattr(self, "drawer") and self.drawer:
            self.drawer.flush_autosave()

    def close_drawer(self):
        self.flush_pending_saves()
        if self._drawer_open:
            self._drawer_open = False
            self._selected_model_path = ""
            self._animate_drawer(0, hide_on_end=True)
            self._sync_card_visual_states()

    def refresh_hardware_context(self):
        if self._drawer_open:
            self.drawer.refresh_hardware_estimate()

    def _sync_card_visual_states(self):
        active_llm_path = self.llm_engine.current_model_path if (self.llm_engine and self.llm_engine.is_running()) else ""
        for cat_id, path, card in self._cards:
            try:
                is_sel = bool(self._selected_model_path) and path == self._selected_model_path
                if isinstance(card, MediaBundleCard):
                    card.set_selected(is_sel)
                elif isinstance(card, ModelCard):
                    is_act = (cat_id == "llm" and bool(active_llm_path) and path == active_llm_path)
                    card.set_visual_state(is_act, is_sel)
            except RuntimeError:
                pass

    def ensure_loaded(self):
        if self._needs_rescan or not self._cached_by_cat:
            self._refresh_all_tabs(rescan=True)
        else:
            self._sync_card_visual_states()

    def _on_search_changed(self, text: str):
        self._search_text = text.strip().lower()
        self._search_timer.start()

    def _open_current_folder(self):
        idx = max(self.tabs.currentIndex(), 0)
        cat = self._tab_categories[idx] if idx < len(self._tab_categories) else "llm"
        folder = self.config.get("paths", {}).get(cat, "")
        if folder and os.path.isdir(folder):
            subprocess.Popen(["xdg-open", folder])

    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("models.title", "İndirilmiş Modeller"))
        self.refresh_btn.setText(i18n.tr("models.refresh", "Listeyi Yenile"))
        self.open_dir_btn.setText(i18n.tr("models.open_folder", "Klasörü Aç"))
        self.search_edit.setPlaceholderText(i18n.tr("models.search_placeholder", "Model, yayıncı veya quant ara..."))
        if hasattr(self, "dedup_btn"):
            self.dedup_btn.setText(i18n.pick("Ortak Havuz (Dedup)", "Shared Pool (Dedup)"))
            self.dedup_btn.setToolTip(i18n.pick(
                "Aynı T5/Qwen/CLIP/VAE dosyalarının yinelenen kopyalarını tarayıp symlink ile tekilleştirerek onlarca GB disk alanı kurtar",
                "Scan duplicate T5/Qwen/CLIP/VAE files across folders and deduplicate via symlinks to reclaim tens of GB of disk space",
            ))
        self._refresh_all_tabs(rescan=not bool(self._cached_by_cat))

    def _hard_refresh_all(self):
        """Diskten önbelleksiz taze tarama: tüm sekmeler + açık çekmece + tüm stüdyolar."""
        ModelScanner.invalidate_cache()
        self._refresh_all_tabs()
        self.reload_open_drawer_if_any()
        self.models_refreshed.emit()

    def reload_open_drawer_if_any(self):
        """Yenileme veya indirme sonrası açık model/paket çekmecesini diskten taze tarayarak günceller."""
        if not self._drawer_open or not self._selected_model_path:
            return
        cat = (self.drawer.model_info or {}).get("category", "")
        dpath = self.config.get("paths", {}).get(cat, "")
        if cat in ("music", "photo", "video"):
            old_fp = (self.drawer.model_info or {}).get("folder_path", "")
            found_b = None
            for b in ModelScanner.scan_media_bundles(dpath, category=cat):
                if b["path"] == self._selected_model_path or (old_fp and b.get("folder_path") == old_fp):
                    found_b = b
                    break
            if found_b is not None:
                self._selected_model_path = found_b["path"]
                self.drawer.load_model(found_b)
            else:
                self.close_drawer()
        elif cat == "llm":
            for m in ModelScanner.scan_directory(dpath, category="llm"):
                if m["path"] == self._selected_model_path:
                    self.drawer.load_model(m)
                    break

    def _refresh_all_tabs(self, rescan: bool = True):
        cur = max(self.tabs.currentIndex(), 0)
        self.tabs.clear()
        self._cards = []
        paths = self.config.get("paths", {})
        active_llm_path = self.llm_engine.current_model_path if (self.llm_engine and self.llm_engine.is_running()) else ""

        llm_dir = paths.get("llm", "")
        cortiq_dir = paths.get("cortiq", "")
        categories = [
            ("llm", i18n.tr("models.tab_llm", "Dil Modelleri (LLM)"), llm_dir),
            ("music", i18n.tr("models.tab_music", "Müzik Modelleri"), paths.get("music", "")),
            ("photo", i18n.tr("models.tab_photo", "Görsel Modelleri"), paths.get("photo", "")),
            ("video", i18n.tr("models.tab_video", "Video Modelleri"), paths.get("video", ""))
        ]

        if rescan or not self._cached_by_cat:
            cortiq_by_cat = {"llm": [], "music": [], "photo": [], "video": []}
            if cortiq_dir and os.path.isdir(cortiq_dir):
                for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                    if cm.get("format") == "CMF":
                        tcat = classify_cortiq_cmf_category(cm["path"])
                        cm["category"] = tcat
                        cortiq_by_cat[tcat].append(cm)

            fresh_cache = {}
            for cat_id, _title, dir_path in categories:
                if cat_id == "llm":
                    models_raw = ModelScanner.scan_directory(dir_path, category="llm")
                    seen_p = {m["path"] for m in models_raw}
                    for cm in cortiq_by_cat["llm"]:
                        if cm["path"] not in seen_p:
                            models_raw.append(cm)
                            seen_p.add(cm["path"])
                else:
                    models_raw = ModelScanner.scan_media_bundles(dir_path, category=cat_id)
                    seen_p = {m["path"] for m in models_raw}
                    from core.media_bundle_analyzer import analyze_media_bundle
                    for cm in cortiq_by_cat[cat_id]:
                        if cm["path"] not in seen_p:
                            b = analyze_media_bundle(
                                folder_path=str(Path(cm["path"]).parent),
                                files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                                category=cat_id,
                                publisher=cm.get("publisher", ""),
                                model_folder=cm.get("model_folder", ""),
                                is_single_root_file=True
                            )
                            models_raw.append(b)
                            seen_p.add(cm["path"])
                fresh_cache[cat_id] = models_raw
            self._cached_by_cat = fresh_cache
            self._needs_rescan = False
            if hasattr(self.drawer, "set_all_media_bundles"):
                self.drawer.set_all_media_bundles(
                    list(fresh_cache.get("photo", []))
                    + list(fresh_cache.get("video", []))
                    + list(fresh_cache.get("music", []))
                )

        for cat_id, title, dir_path in categories:
            models = list(self._cached_by_cat.get(cat_id, []))

            if self._search_text:
                models = [
                    m for m in models
                    if self._search_text in m["name"].lower()
                    or self._search_text in str(m.get("quant", "")).lower()
                    or self._search_text in str(m.get("format", "")).lower()
                    or self._search_text in " ".join(m.get("formats") or []).lower()
                    or self._search_text in str(m.get("family", "")).lower()
                    or self._search_text in (m.get("publisher") or "").lower()
                    or self._search_text in (m.get("model_folder") or "").lower()
                ]
            tab_label = f"{title} ({len(models)})"
            self.tabs.addTab(self._create_category_tab(cat_id, dir_path, models, active_llm_path), tab_label)

        if cur < self.tabs.count():
            self.tabs.setCurrentIndex(cur)

    def _create_category_tab(self, cat_id: str, dir_path: str, models: list, active_llm_path: str) -> QWidget:
        container = QWidget()
        v_layout = QVBoxLayout(container)
        v_layout.setContentsMargins(10, 10, 10, 10)
        v_layout.setSpacing(8)
        v_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        dir_bar = QLabel(i18n.pick(f"Taranan Dizin: {dir_path or 'Tanımlanmamış'}  ({len(models)} model)", f"Scanned Directory: {dir_path or 'Not configured'}  ({len(models)} models)"))
        dir_bar.setProperty("role", "model-meta")
        dir_bar.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dir_bar.setWordWrap(True)
        v_layout.addWidget(dir_bar)

        if not models:
            info_box = QFrame()
            info_box.setProperty("class", "settings-group")
            ib = QVBoxLayout(info_box)
            msg = QLabel(f"{i18n.tr('models.empty_msg', 'Bu kategoride henüz model dosyası bulunamadı.')}\n{i18n.pick('Dizin', 'Directory')}: {dir_path}")
            msg.setProperty("role", "muted")
            msg.setWordWrap(True)
            ib.addWidget(msg)
            v_layout.addWidget(info_box)
        else:
            for m_info in models:
                is_sel = bool(self._selected_model_path) and m_info["path"] == self._selected_model_path
                if m_info.get("is_bundle"):
                    card = MediaBundleCard(m_info, self.open_drawer_for_model, is_selected=is_sel, on_delete_callback=self._request_delete_model)
                else:
                    is_active = (cat_id == "llm" and bool(active_llm_path) and m_info["path"] == active_llm_path)
                    card = ModelCard(m_info, self.open_drawer_for_model, is_active=is_active, is_selected=is_sel, on_delete_callback=self._request_delete_model)
                self._cards.append((cat_id, m_info["path"], card))
                v_layout.addWidget(card)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        scroll.setWidget(container)
        return scroll

    def _protected_root_dirs(self) -> set:
        """Asla silinmemesi gereken yapılandırılmış kök model klasörleri ve sistem üst dizinleri."""
        roots = set()
        paths_cfg = self.config.get("paths", {}) or {}
        for v in paths_cfg.values():
            if v and isinstance(v, str):
                try:
                    rp = Path(v).resolve()
                    roots.add(rp)
                    if rp.parent != rp:
                        roots.add(rp.parent)
                except Exception:
                    pass
        for sys_p in (Path("/"), Path.home(), Path("/mnt"), Path("/media"), Path("/tmp")):
            try:
                roots.add(sys_p.resolve())
            except Exception:
                pass
        return roots

    def _is_safe_deletable_dir(self, folder: Path) -> bool:
        """Klasörün yapılandırılmış kök dizinlerden birinin ALTINDA ve korumalı dizin dışı olduğunu doğrular."""
        try:
            rf = folder.resolve()
        except Exception:
            return False
        if not rf.is_dir():
            return False
        protected = self._protected_root_dirs()
        if rf in protected:
            return False
        # Yapılandırılmış en az bir model kök dizininin alt klasörü olmalı
        paths_cfg = self.config.get("paths", {}) or {}
        under_known_root = False
        for k in ("llm", "cortiq", "music", "photo", "video"):
            v = paths_cfg.get(k, "")
            if not v:
                continue
            try:
                rk = Path(v).resolve()
                if rf != rk and rk in rf.parents:
                    under_known_root = True
                    break
            except Exception:
                continue
        return under_known_root

    @staticmethod
    def _calc_path_stats(p: Path) -> tuple:
        """(toplam_dosya_sayısı, toplam_bayt) döner."""
        if p.is_file():
            try:
                return (1, p.stat().st_size)
            except OSError:
                return (1, 0)
        cnt, total = 0, 0
        if p.is_dir():
            for root, _dirs, files in os.walk(p):
                for fn in files:
                    cnt += 1
                    try:
                        total += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
        return (cnt, total)

    @staticmethod
    def _fmt_bytes(n: int) -> str:
        if n >= 1024 ** 3:
            return f"{n / (1024 ** 3):.2f} GB"
        if n >= 1024 ** 2:
            return f"{n / (1024 ** 2):.1f} MB"
        return f"{max(1, n // 1024)} KB"

    @staticmethod
    def _collect_split_siblings(file_path: Path) -> list:
        """Bir GGUF/CMF/SafeTensors parçalı (split) modelinin tüm -00001-of-0000N parçalarını toplar."""
        m = re.search(r"-(\d{4,5})-of-(\d{4,5})(\.[^.]+)$", file_path.name, re.IGNORECASE)
        if not m or not file_path.parent.is_dir():
            return [file_path]
        prefix = file_path.name[:m.start()]
        ext = m.group(3).lower()
        pat = re.compile(r"^(.*)-(\d{4,5})-of-(\d{4,5})" + re.escape(ext) + r"$", re.IGNORECASE)
        siblings = []
        for f in sorted(file_path.parent.iterdir()):
            if not f.is_file():
                continue
            m2 = pat.match(f.name)
            if m2 and m2.group(1) == prefix:
                siblings.append(f)
        return siblings or [file_path]

    @staticmethod
    def _find_other_models_in_dir(folder: Path, exclude_files: list) -> list:
        """
        Verilen klasörde (ve alt klasörlerinde) seçili model/quant dışında başka ağırlık dosyaları
        (.gguf, .cmf, .safetensors, .onnx vb.) olup olmadığını denetler.
        Diğer quantların yanlışlıkla klasörle birlikte silinmesini engeller.
        """
        if not folder or not folder.is_dir():
            return []
        excl = set()
        for ef in (exclude_files or []):
            try:
                excl.add(Path(ef).resolve())
            except Exception:
                excl.add(Path(ef))
        weight_exts = (".gguf", ".cmf", ".safetensors", ".onnx", ".pt", ".pth", ".bin")
        others = []
        for root, _dirs, files in os.walk(folder):
            for fn in files:
                low = fn.lower()
                if "mmproj" in low:
                    continue
                if not low.endswith(weight_exts):
                    continue
                fp = Path(root) / fn
                try:
                    rp = fp.resolve()
                except Exception:
                    rp = fp
                if rp not in excl:
                    others.append(fp)
        return others

    def _cleanup_empty_parents(self, start_dir: Path):
        """Model klasörü silindikten sonra boş kalan yayıncı alt klasörünü (kök dizine dokunmadan) temizler."""
        cur = start_dir
        for _ in range(3):
            if not self._is_safe_deletable_dir(cur):
                break
            try:
                if any(cur.iterdir()):
                    break
                cur.rmdir()
                cur = cur.parent
            except OSError:
                break

    def _request_delete_model(self, model_info: dict):
        if not model_info:
            return
        model_path_str = model_info.get("path", "")
        if not model_path_str:
            return
        file_path = Path(model_path_str)
        is_bundle = bool(model_info.get("is_bundle"))
        is_single_root = bool(model_info.get("is_single_root_file"))

        folder_cand = Path(model_info.get("folder_path") or file_path.parent)
        # Klasör ve tekil dosya (split dahil) boyut hesapları
        split_files = self._collect_split_siblings(file_path) if file_path.is_file() else []
        other_models = self._find_other_models_in_dir(folder_cand, split_files) if (not is_bundle) else []
        # Aynı klasörde başka quantlar/modeller varsa klasörü topluca silmeyi KESİNLİKLE engelle!
        can_delete_folder = (
            (not is_single_root)
            and (not other_models)
            and self._is_safe_deletable_dir(folder_cand)
        )
        file_bytes = sum((f.stat().st_size if f.exists() else 0) for f in split_files)
        dir_count, dir_bytes = self._calc_path_stats(folder_cand) if can_delete_folder else (0, 0)

        # Aktif LLM bellekte yüklüyse kontrol et
        active_llm_path = self.llm_engine.current_model_path if (self.llm_engine and self.llm_engine.is_running()) else ""
        active_affected = False
        if active_llm_path:
            try:
                ap = Path(active_llm_path).resolve()
                if file_path.exists() and ap == file_path.resolve():
                    active_affected = True
                elif can_delete_folder and folder_cand.resolve() in ap.parents:
                    active_affected = True
            except Exception:
                pass

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(i18n.pick("Modeli Diskten Sil", "Delete Model from Disk"))

        model_name = model_info.get("name") or file_path.name
        warn_active = ""
        if active_affected:
            warn_active = i18n.pick(
                "\n⚠ Bu model şu an bellekte aktif — silme öncesi otomatik olarak bellekten çıkarılacak.",
                "\n⚠ This model is currently loaded in memory — it will be unloaded automatically first."
            )

        btn_del_folder = None
        btn_del_file = None

        if can_delete_folder:
            same_only = (len(split_files) > 0 and dir_count <= len(split_files))
            msg_tr = (
                f"<b>{model_name}</b> kalıcı olarak diskten silinecek (Çöp Kutusu'na gitmez).<br><br>"
                f"<b>Klasör:</b> <code>{folder_cand}</code><br>"
                f"<b>İçerik:</b> {dir_count} dosya • {self._fmt_bytes(dir_bytes)}"
            )
            msg_en = (
                f"<b>{model_name}</b> will be permanently deleted from disk (bypasses Trash).<br><br>"
                f"<b>Folder:</b> <code>{folder_cand}</code><br>"
                f"<b>Contents:</b> {dir_count} file(s) • {self._fmt_bytes(dir_bytes)}"
            )
            if not is_bundle and not same_only and file_path.is_file():
                msg_tr += (
                    f"<br><br>Bu klasörde başka dosyalar/quantlar da var.<br>"
                    f"<b>Sadece seçili dosya:</b> <code>{file_path.name}</code> ({self._fmt_bytes(file_bytes)})"
                )
                msg_en += (
                    f"<br><br>This folder contains additional files/quants.<br>"
                    f"<b>Selected file only:</b> <code>{file_path.name}</code> ({self._fmt_bytes(file_bytes)})"
                )
            if warn_active:
                msg_tr += f"<br><span style='color:#f59e0b;'>{warn_active}</span>"
                msg_en += f"<br><span style='color:#f59e0b;'>{warn_active}</span>"

            box.setTextFormat(Qt.TextFormat.RichText)
            box.setText(i18n.pick(msg_tr, msg_en))

            btn_del_folder = box.addButton(
                i18n.pick(f"Klasörle Birlikte Sil ({self._fmt_bytes(dir_bytes)})", f"Delete Entire Folder ({self._fmt_bytes(dir_bytes)})"),
                QMessageBox.ButtonRole.DestructiveRole
            )
            if (not is_bundle) and (not same_only) and file_path.is_file():
                btn_del_file = box.addButton(
                    i18n.pick(f"Sadece Bu Dosyayı Sil ({self._fmt_bytes(file_bytes)})", f"Delete Only This File ({self._fmt_bytes(file_bytes)})"),
                    QMessageBox.ButtonRole.ActionRole
                )
            btn_cancel = box.addButton(i18n.pick("İptal", "Cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)
        else:
            # Kök dizinde veya başka quantlarla paylaşılan klasörde -> yalnızca seçili quantı sil, diğerlerini koru!
            shared_note_tr = (
                f"<span style='color:#38bdf8;'>(Bu klasörde {len(other_models)} başka quant/model dosyası var — yalnızca bu quant silinir, diğerleri korunur.)</span>"
                if other_models
                else "<span style='color:#94a3b8;'>(Ana model klasörü korunur.)</span>"
            )
            shared_note_en = (
                f"<span style='color:#38bdf8;'>(This folder contains {len(other_models)} other quant/model file(s) — only this quant will be deleted; siblings are preserved.)</span>"
                if other_models
                else "<span style='color:#94a3b8;'>(Root model directory is protected.)</span>"
            )
            msg_tr = (
                f"<b>{model_name}</b> kalıcı olarak diskten silinecek (Çöp Kutusu'na gitmez).<br><br>"
                f"<b>Dosya:</b> <code>{file_path}</code><br>"
                f"<b>Boyut:</b> {self._fmt_bytes(file_bytes)} ({len(split_files) or 1} dosya)<br>"
                f"{shared_note_tr}"
            )
            msg_en = (
                f"<b>{model_name}</b> will be permanently deleted from disk (bypasses Trash).<br><br>"
                f"<b>File:</b> <code>{file_path}</code><br>"
                f"<b>Size:</b> {self._fmt_bytes(file_bytes)} ({len(split_files) or 1} file(s))<br>"
                f"{shared_note_en}"
            )
            if warn_active:
                msg_tr += f"<br><span style='color:#f59e0b;'>{warn_active}</span>"
                msg_en += f"<br><span style='color:#f59e0b;'>{warn_active}</span>"
            box.setTextFormat(Qt.TextFormat.RichText)
            box.setText(i18n.pick(msg_tr, msg_en))

            btn_del_file = box.addButton(
                i18n.pick(f"Dosyayı Sil ({self._fmt_bytes(file_bytes)})", f"Delete File ({self._fmt_bytes(file_bytes)})"),
                QMessageBox.ButtonRole.DestructiveRole
            )
            btn_cancel = box.addButton(i18n.pick("İptal", "Cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)

        box.exec()
        clicked = box.clickedButton()
        if clicked is None or clicked == btn_cancel:
            return

        delete_folder_mode = (btn_del_folder is not None and clicked == btn_del_folder)

        if active_affected:
            try:
                self.unload_llm_requested.emit()
            except Exception:
                pass

        try:
            if delete_folder_mode:
                if not self._is_safe_deletable_dir(folder_cand):
                    raise PermissionError(i18n.pick("Korumalı kök dizin silinemez.", "Cannot delete protected root directory."))
                parent_after = folder_cand.parent
                shutil.rmtree(folder_cand)
                self._cleanup_empty_parents(parent_after)
                self.store.remove_model_entries(str(folder_cand), is_dir=True)
                deleted_target = str(folder_cand)
            else:
                targets = split_files or [file_path]
                for f in targets:
                    if f.is_file() or f.is_symlink():
                        f.unlink()
                    self.store.remove_model_entries(str(f), is_dir=False)
                self._cleanup_empty_parents(file_path.parent)
                deleted_target = str(file_path)
        except Exception as exc:
            QMessageBox.critical(
                self,
                i18n.pick("Silme Hatası", "Deletion Failed"),
                i18n.pick(f"Silme işlemi tamamlanamadı:\n{exc}", f"Could not delete from disk:\n{exc}")
            )
            return

        # Açık çekmece silinen modele aitse kapat
        if self._drawer_open and self._selected_model_path:
            try:
                sel_p = os.path.normpath(self._selected_model_path)
                del_p = os.path.normpath(deleted_target)
                if sel_p == del_p or (delete_folder_mode and sel_p.startswith(del_p + os.sep)):
                    self.close_drawer()
            except Exception:
                self.close_drawer()

        self._hard_refresh_all()

    def _open_shared_pool_dedup(self):
        from ui.widgets.studio_pro_dialogs import SharedPoolDedupDialog
        mpaths = self.config.get("model_paths", {}) or {}
        roots = [p for p in mpaths.values() if isinstance(p, str) and p.strip()]
        dlg = SharedPoolDedupDialog(roots, parent=self)
        dlg.exec()
        self._hard_refresh_all()
