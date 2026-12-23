"""
Linux AI Studio — Kütüphane & Kataloglar Sekmesi
E-Kitaplar, Müzik, Filmler, Diziler, Ofis, Resimler, Fontlar, Projeler, Torrentler, Diskler & Dosyalar
NTFS / Btrfs / EXT4 / exFAT / XFS / NAS bağımsız SQLite FTS5 indeksleyici,
bağlı disk keşfi, isteğe bağlı dosya gezgini ve sohbet onaylı AI dosya yönetimi.
"""
import os
import subprocess

from PyQt6.QtCore import Qt, QSize, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QFontDatabase, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from core.config_manager import ConfigManager
from core.gguf_metadata import format_size_bytes
from core.i18n import i18n
from core.library.indexer import (
    CATEGORY_BY_KEY,
    LIBRARY_CATEGORIES,
    LibraryIndexWorker,
    LibraryManager,
    detect_mount_filesystem,
    list_mounted_disks,
)
from core.library.subtitles import prepare_subtitle_for_video
from ui.widgets.music.icons import load_svg_icon

_CHAT_PROMPTS_BY_CAT = {
    "ebooks": [
        ("Kütüphanemdeki e-kitapları listele", "List my e-books",
         "Kütüphanemdeki e-kitapları listele ve hangi kitabı özetlememi istersin diye sor.",
         "List the e-books in my Library and ask which one I would like summarized."),
        ("Bir e-kitabı özetle", "Summarize an e-book",
         "Kütüphanemdeki e-kitaplardan ilkini oku ve kapsamlı bir özetini çıkar.",
         "Read the first e-book in my Library and produce a comprehensive summary."),
    ],
    "music": [
        ("Sohbette müzik çal / karışık liste aç", "Play shuffled music in Chat",
         "Kütüphanemdeki müziklerden güzel bir karışık çalma listesi seçip hemen çalmaya başla.",
         "Pick a nice shuffled playlist from my Music library and start playing it right away."),
        ("Ruh halime göre AI DJ listesi", "AI DJ mood playlist",
         "Kütüphanemdeki müzikleri incele ve çalışma/odaklanma için 5 şarkılık bir AI DJ listesi oluşturup başlat.",
         "Inspect my Music library and start a 5-track AI DJ focus playlist."),
    ],
    "movies": [
        ("Film öner & Türkçe altyazılı aç", "Recommend & play a movie",
         "Kütüphanemdeki filmleri listele, en iyi 3 tanesini öner; seçtiğimi Türkçe altyazılı olarak sohbet içinde aç.",
         "List my movies, recommend the top 3, and open my choice in Chat with subtitles."),
        ("Eksik Türkçe altyazıları kontrol et", "Check subtitle status",
         "Kütüphanemdeki filmlere bak ve altyazı durumlarını özetle.",
         "Check my movie library and summarize subtitle availability."),
    ],
    "series": [
        ("Kaldığım sıradaki bölümü aç", "Open next unwatched episode",
         "Kütüphanemdeki dizileri kontrol et ve izlenecek sıradaki bölümü Türkçe altyazılı başlatmaya hazırla.",
         "Check my TV series library and prepare the next unwatched episode with subtitles."),
        ("Dizilerimi sezon/bölüm listele", "List series by season/episode",
         "Kütüphanemdeki dizileri sezon ve bölüm sayılarıyla özetle.",
         "Summarize my TV series with season and episode counts."),
    ],
    "office": [
        ("Ofis belgelerimi incele & raporla", "Inspect & report office docs",
         "Kütüphanemdeki ofis belgelerini (Word/Excel/PDF/CSV) listele ve hangisini analiz edip raporlamamı istersin diye sor.",
         "List my Office documents (Word/Excel/PDF/CSV) and ask which one to analyze."),
        ("Veriden Python grafiği çıkar", "Plot Python chart from data",
         "Kütüphanemdeki CSV veya Excel tablolarından birini bulup Python Veri Laboratuvarı ile grafikli özet çıkar.",
         "Find a CSV or Excel file in my Library and plot a chart with Python Data Lab."),
    ],
    "images": [
        ("Kütüphanemdeki resimleri ara", "Inspect my image archive",
         "Kütüphanemdeki indekslenmiş resimler hakkında özet bilgi ver (adet ve çözünürlükler).",
         "Summarize the indexed images in my Library (counts and resolutions)."),
    ],
    "fonts": [
        ("Fontlarımı sohbet içinde önizle", "Preview fonts in Chat",
         "Kütüphanemdeki fontlardan ilk 3 tanesini bul ve sohbet içinde canlı tipografi önizlemesiyle göster.",
         "Find the first 3 fonts in my Library and show live typography previews in Chat."),
    ],
    "projects": [
        ("Projelerime brifing çıkar", "Brief my code projects",
         "Kütüphanemdeki yazılım projelerini Git dalı ve teknoloji yığınıyla birlikte özetle.",
         "Summarize my indexed code projects with Git branches and tech stacks."),
    ],
    "torrents": [
        ("Torrent arşivimi analiz et", "Analyze torrent archive",
         "Kütüphanemdeki .torrent dosyalarını toplam boyut ve dosya içerikleriyle raporla.",
         "Report on my .torrent files with total sizes and file contents."),
    ],
    "files": [
        ("Disklerimde en çok yer kaplayanları bul", "Find largest files on disks",
         "Tüm bağlı disklerimi ve indekslenmiş dosyalarımı analiz et; en çok yer kaplayan klasör ve dosyaları raporla.",
         "Analyze all mounted disks and indexed files, and report the largest folders and files."),
        ("Dosyalarımı AI ile düzenle / temizle", "Organize / clean files with AI",
         "İndekslenmiş disklerimdeki büyük, gereksiz veya düzensiz dosyaları analiz et; düzenleme veya çöp kutusuna taşıma önerilerini onayıma sun.",
         "Analyze large, redundant, or messy files on my indexed disks and propose organization or trash cleanup actions for my approval."),
    ],
}


class _SubtitlePrepWorker(QThread):
    done = pyqtSignal(str, dict)

    def __init__(self, video_path: str, target_lang: str = "tr", parent=None):
        super().__init__(parent)
        self.video_path = video_path
        self.target_lang = target_lang

    def run(self):
        res = prepare_subtitle_for_video(self.video_path, target_lang=self.target_lang)
        self.done.emit(self.video_path, res)


class _DuplicateScanWorker(QThread):
    done = pyqtSignal(list)

    def __init__(self, mgr: LibraryManager, category: str = "", parent=None):
        super().__init__(parent)
        self.mgr = mgr
        self.category = category

    def run(self):
        self.done.emit(self.mgr.find_duplicates(category=self.category))


class LibraryView(QWidget):
    """
    9 Kategorili Kütüphane & Katalog Yönetim Merkezi.
    Taranan dosyaları sayfaya yığmadan yalnızca klasör/indeks yönetimini ve isteğe bağlı anlık aramayı sunar;
    çalma, izleme, altyazı ve özetleme doğrudan Sohbet penceresinden yürütülür.
    """
    play_music_requested = pyqtSignal(list, int)         # (tracks_list, start_idx)
    ask_chat_with_item = pyqtSignal(str, dict)           # (prompt_text, item_dict)
    open_media_in_chat = pyqtSignal(dict)                # (media_payload_dict)
    send_image_to_photo = pyqtSignal(str)                # (img_path,)
    send_image_to_video = pyqtSignal(str)                # (img_path,)

    def __init__(self, library_manager: LibraryManager = None, parent=None):
        super().__init__(parent)
        self.setObjectName("LibraryView")
        self.config = ConfigManager()
        self.mgr = library_manager or LibraryManager(config=self.config)
        self._active_cat = "ebooks"
        self._browse_mode = False
        self._cat_btns = {}
        self._idx_worker = None
        self._sub_worker = None
        self._dup_worker = None
        self._loaded_font_ids = {}
        self._init_ui()
        self.refresh_view()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # ---- Üst Başlık & İsteğe Bağlı Anlık Arama & İndeksleme Barı ----
        top = QHBoxLayout()
        top.setSpacing(8)

        self.title_lbl = QLabel(i18n.tr("library.title", "📚 Kütüphane & Kataloglar"))
        self.title_lbl.setProperty("role", "page-title")
        top.addWidget(self.title_lbl)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(i18n.tr("library.search_ph", "Kütüphanede anında ara (kitap, şarkı, film, dizi, belge, font, proje)..."))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _t: self._render_lower_area())
        top.addWidget(self.search_edit, 1)

        self.dup_btn = QPushButton(i18n.tr("library.btn_dups", "Çift Dosyalar").lstrip("🧹 "))
        self.dup_btn.setProperty("class", "mini-btn")
        self.dup_btn.setIcon(load_svg_icon("ui_search.svg", "#f59e0b", 13))
        self.dup_btn.clicked.connect(self._scan_duplicates)
        top.addWidget(self.dup_btn)

        self.reindex_all_btn = QPushButton(i18n.tr("library.btn_reindex_all", "Tümünü İndeksle").lstrip("↻ "))
        self.reindex_all_btn.setProperty("class", "primary-btn")
        self.reindex_all_btn.setIcon(load_svg_icon("ui_refresh.svg", "#ffffff", 13))
        self.reindex_all_btn.clicked.connect(lambda: self._start_indexing(category=""))
        top.addWidget(self.reindex_all_btn)
        root.addLayout(top)

        # ---- 10 Kategori Seçici Şeridi (2x5 dengeli ızgara) ----
        cat_grid = QGridLayout()
        cat_grid.setSpacing(5)
        cat_grid.setContentsMargins(0, 0, 0, 0)
        for idx, c in enumerate(LIBRARY_CATEGORIES):
            b = QPushButton(f"{c['icon']} {i18n.pick(c['tr'], c['en'])} (0)")
            b.setProperty("class", "quick-filter-pill")
            b.setCheckable(True)
            b.setChecked(c["key"] == self._active_cat)
            b.clicked.connect(lambda _ch, k=c["key"]: self._select_category(k))
            self._cat_btns[c["key"]] = b
            cat_grid.addWidget(b, idx // 5, idx % 5)
        root.addLayout(cat_grid)

        # ---- Bağlı Diskler Keşif Paneli (Diskler & Dosyalar kategorisinde otomatik görünür) ----
        self.disks_box = QFrame()
        self.disks_box.setProperty("class", "settings-group")
        self.disks_box.setVisible(False)
        db = QVBoxLayout(self.disks_box)
        db.setContentsMargins(12, 10, 12, 10)
        db.setSpacing(6)

        d_hdr = QHBoxLayout()
        d_hdr.setSpacing(8)
        self.disks_title_lbl = QLabel(i18n.tr("library.disks_title", "Bağlı Linux Diskleri & Bölümler"))
        self.disks_title_lbl.setProperty("role", "section-title")
        d_hdr.addWidget(self.disks_title_lbl, 1)

        self.refresh_disks_btn = QPushButton(i18n.tr("library.btn_refresh_disks", "Diskleri Yenile"))
        self.refresh_disks_btn.setProperty("class", "mini-btn")
        self.refresh_disks_btn.setIcon(load_svg_icon("ui_refresh.svg", "#60a5fa", 13))
        self.refresh_disks_btn.clicked.connect(self._render_mounted_disks)
        d_hdr.addWidget(self.refresh_disks_btn)

        self.analyze_disks_btn = QPushButton(i18n.tr("library.btn_analyze_disks", "AI ile Disk Analizi"))
        self.analyze_disks_btn.setProperty("class", "primary-btn")
        self.analyze_disks_btn.setIcon(load_svg_icon("chat.svg", "#ffffff", 13))
        self.analyze_disks_btn.clicked.connect(
            lambda: self.ask_chat_with_item.emit(
                i18n.pick(
                    "Sistemimdeki tüm bağlı disklerin doluluk durumunu incele ve en çok yer kaplayan dosya/klasörleri raporla.",
                    "Inspect usage across all mounted disks on my system and report the largest folders and files.",
                ),
                {"category": "files"},
            )
        )
        d_hdr.addWidget(self.analyze_disks_btn)
        db.addLayout(d_hdr)

        self.disks_list_layout = QVBoxLayout()
        self.disks_list_layout.setSpacing(5)
        db.addLayout(self.disks_list_layout)
        root.addWidget(self.disks_box)

        # ---- Seçili Kategorinin Bağlı Klasörleri & Tarama Kontrol Paneli ----
        self.folders_box = QFrame()
        self.folders_box.setProperty("class", "settings-group")
        fb = QVBoxLayout(self.folders_box)
        fb.setContentsMargins(12, 10, 12, 10)
        fb.setSpacing(8)

        f_hdr = QHBoxLayout()
        f_hdr.setSpacing(6)
        self.folders_lbl = QLabel("")
        self.folders_lbl.setProperty("role", "section-title")
        f_hdr.addWidget(self.folders_lbl, 1)

        self.browse_toggle_btn = QPushButton(i18n.tr("library.btn_browse_files", "Dosyalara Göz At"))
        self.browse_toggle_btn.setProperty("class", "mini-btn")
        self.browse_toggle_btn.setCheckable(True)
        self.browse_toggle_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 13))
        self.browse_toggle_btn.toggled.connect(self._on_browse_toggled)
        f_hdr.addWidget(self.browse_toggle_btn)

        self.sort_combo = QComboBox()
        self.sort_combo.setMinimumWidth(115)
        self.sort_combo.addItem(i18n.tr("library.sort_name", "Ada Göre"), "name")
        self.sort_combo.addItem(i18n.tr("library.sort_size", "En Büyük"), "size_desc")
        self.sort_combo.addItem(i18n.tr("library.sort_recent", "En Yeni"), "mtime_desc")
        self.sort_combo.setVisible(False)
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._render_lower_area())
        f_hdr.addWidget(self.sort_combo)

        self.add_folder_btn = QPushButton(i18n.tr("library.btn_add_folder", "Klasör Ekle").lstrip("+ "))
        self.add_folder_btn.setProperty("class", "primary-btn")
        self.add_folder_btn.setIcon(load_svg_icon("ui_plus.svg", "#ffffff", 13))
        self.add_folder_btn.clicked.connect(self._add_folder_dialog)
        f_hdr.addWidget(self.add_folder_btn)

        self.scan_cat_btn = QPushButton(i18n.tr("library.btn_scan_cat", "Kategoriyi Tara").lstrip("↻ "))
        self.scan_cat_btn.setProperty("class", "mini-btn")
        self.scan_cat_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 13))
        self.scan_cat_btn.clicked.connect(lambda: self._start_indexing(category=self._active_cat))
        f_hdr.addWidget(self.scan_cat_btn)

        self.pause_resume_btn = QPushButton(i18n.tr("library.btn_pause", "Duraklat").lstrip("⏸ "))
        self.pause_resume_btn.setProperty("class", "mini-btn")
        self.pause_resume_btn.setIcon(load_svg_icon("music_pause.svg", "#cbd5e1", 13))
        self.pause_resume_btn.setVisible(False)
        self.pause_resume_btn.clicked.connect(self._toggle_pause_indexing)
        f_hdr.addWidget(self.pause_resume_btn)

        self.stop_scan_btn = QPushButton(i18n.tr("library.btn_stop", "Durdur").lstrip("⏹ "))
        self.stop_scan_btn.setProperty("class", "mini-btn")
        self.stop_scan_btn.setIcon(load_svg_icon("music_stop.svg", "#f85149", 13))
        self.stop_scan_btn.setVisible(False)
        self.stop_scan_btn.clicked.connect(self._stop_indexing)
        f_hdr.addWidget(self.stop_scan_btn)
        fb.addLayout(f_hdr)

        # Bağlı klasör satırları (dikey — uzun yollar asla kırpılmaz, Kaldır butonu her zaman erişilebilir!)
        self.folders_list_layout = QVBoxLayout()
        self.folders_list_layout.setSpacing(6)
        fb.addLayout(self.folders_list_layout)

        self.index_prog = QProgressBar()
        self.index_prog.setRange(0, 0)
        self.index_prog.setFixedHeight(14)
        self.index_prog.setVisible(False)
        fb.addWidget(self.index_prog)

        self.status_lbl = QLabel("")
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        fb.addWidget(self.status_lbl)
        root.addWidget(self.folders_box)

        # ---- Alt Alan: Temiz Katalog Özeti (arama yazılırsa kompakt arama sonuçları) ----
        self.items_scroll = QScrollArea()
        self.items_scroll.setWidgetResizable(True)
        self.items_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items_container = QWidget()
        self.items_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.items_layout = QVBoxLayout(self.items_container)
        self.items_layout.setContentsMargins(2, 2, 6, 2)
        self.items_layout.setSpacing(8)
        self.items_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.items_scroll.setWidget(self.items_container)
        root.addWidget(self.items_scroll, 1)

    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("library.title", "📚 Kütüphane & Kataloglar"))
        self.search_edit.setPlaceholderText(i18n.tr("library.search_ph", "Kütüphanede anında ara (kitap, şarkı, film, dizi, belge, font, proje, dosya)..."))
        self.dup_btn.setText(i18n.tr("library.btn_dups", "Çift Dosyalar").lstrip("🧹 "))
        self.reindex_all_btn.setText(i18n.tr("library.btn_reindex_all", "Tümünü İndeksle").lstrip("↻ "))
        self.disks_title_lbl.setText(i18n.tr("library.disks_title", "Bağlı Linux Diskleri & Bölümler"))
        self.refresh_disks_btn.setText(i18n.tr("library.btn_refresh_disks", "Diskleri Yenile"))
        self.analyze_disks_btn.setText(i18n.tr("library.btn_analyze_disks", "AI ile Disk Analizi"))
        self.browse_toggle_btn.setText(
            i18n.tr("library.btn_hide_files", "Özete Dön")
            if self._browse_mode
            else i18n.tr("library.btn_browse_files", "Dosyalara Göz At")
        )
        self.sort_combo.setItemText(0, i18n.tr("library.sort_name", "Ada Göre"))
        self.sort_combo.setItemText(1, i18n.tr("library.sort_size", "En Büyük"))
        self.sort_combo.setItemText(2, i18n.tr("library.sort_recent", "En Yeni"))
        self.add_folder_btn.setText(i18n.tr("library.btn_add_folder", "Klasör Ekle").lstrip("+ "))
        self.scan_cat_btn.setText(i18n.tr("library.btn_scan_cat", "Kategoriyi Tara").lstrip("↻ "))
        self.stop_scan_btn.setText(i18n.tr("library.btn_stop", "Durdur").lstrip("⏹ "))
        if self._idx_worker and self._idx_worker.isRunning() and self._idx_worker.is_paused():
            self.pause_resume_btn.setText(i18n.tr("library.btn_resume", "Devam Et").lstrip("▶ "))
        else:
            self.pause_resume_btn.setText(i18n.tr("library.btn_pause", "Duraklat").lstrip("⏸ "))
        self.refresh_view()

    def _on_browse_toggled(self, checked: bool):
        self._browse_mode = bool(checked)
        self.sort_combo.setVisible(self._browse_mode)
        self.browse_toggle_btn.setText(
            i18n.tr("library.btn_hide_files", "Özete Dön")
            if self._browse_mode
            else i18n.tr("library.btn_browse_files", "Dosyalara Göz At")
        )
        self._render_lower_area()

    def _select_category(self, key: str):
        self._active_cat = key
        for k, b in self._cat_btns.items():
            b.blockSignals(True)
            b.setChecked(k == key)
            b.blockSignals(False)
        self.refresh_view()

    def refresh_view(self):
        counts = self.mgr.get_counts()
        for c in LIBRARY_CATEGORIES:
            k = c["key"]
            btn = self._cat_btns.get(k)
            if btn:
                btn.setText(f"{c['icon']} {i18n.pick(c['tr'], c['en'])} ({counts.get(k, 0)})")
        show_disks = self._active_cat == "files"
        self.disks_box.setVisible(show_disks)
        if show_disks:
            self._render_mounted_disks()
        self._render_folders()
        self._render_lower_area()

    def _render_mounted_disks(self):
        while self.disks_list_layout.count():
            it = self.disks_list_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        disks = list_mounted_disks()
        if not disks:
            lbl = QLabel(i18n.tr("library.no_disks", "Bağlı harici veya ek disk tespit edilemedi."))
            lbl.setProperty("role", "muted")
            self.disks_list_layout.addWidget(lbl)
            return

        existing_files_folders = {
            os.path.abspath(os.path.expanduser(p))
            for p in (self.mgr.get_folders().get("files") or [])
        }

        for d in disks:
            mp = d.get("mount_point") or d.get("mountpoint") or ""
            if not mp:
                continue
            row = QFrame()
            row.setProperty("class", "disk-row-card")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 6, 8, 6)
            rl.setSpacing(10)

            ico = QLabel()
            ico.setFixedSize(20, 20)
            ico.setPixmap(load_svg_icon("ui_disk.svg", "#38bdf8", 18).pixmap(18, 18))
            rl.addWidget(ico)

            info = QVBoxLayout()
            info.setSpacing(2)
            name_lbl = QLabel(f"{d.get('label', mp)}  ({mp})")
            name_lbl.setProperty("role", "model-name")
            used_s = format_size_bytes(int(d.get("used_bytes", 0)))
            tot_s = format_size_bytes(int(d.get("total_bytes", 0)))
            free_s = format_size_bytes(int(d.get("free_bytes", 0)))
            meta_lbl = QLabel(
                f"[{d.get('fs_type', 'LOCAL')}]  •  {used_s} / {tot_s}  "
                f"({i18n.pick('Boş', 'Free')}: {free_s})"
            )
            meta_lbl.setProperty("role", "model-meta")
            info.addWidget(name_lbl)
            info.addWidget(meta_lbl)
            rl.addLayout(info, 1)

            bar = QProgressBar()
            bar.setRange(0, 100)
            pct = int(round(d.get("pct_used", 0.0)))
            bar.setValue(max(0, min(100, pct)))
            bar.setFormat(f"%{pct}")
            bar.setFixedSize(110, 16)
            bar.setProperty("class", "mem-bar-over" if pct >= 90 else ("mem-bar-warn" if pct >= 75 else "mem-bar-ok"))
            rl.addWidget(bar)

            norm_mp = os.path.abspath(os.path.expanduser(mp))
            already = norm_mp in existing_files_folders
            b_idx = QPushButton(
                i18n.tr("library.disk_added", "İndekslendi")
                if already
                else i18n.tr("library.disk_index_btn", "İndeksle")
            )
            b_idx.setProperty("class", "mini-btn" if already else "primary-btn")
            b_idx.setIcon(load_svg_icon("ui_check.svg" if already else "ui_plus.svg", "#3fb950" if already else "#ffffff", 12))
            b_idx.setEnabled(not already)
            b_idx.clicked.connect(lambda _c, target=mp: self._index_disk_mount(target))
            rl.addWidget(b_idx)

            b_open = QPushButton()
            b_open.setProperty("class", "mini-btn")
            b_open.setFixedWidth(30)
            b_open.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 13))
            b_open.setToolTip(i18n.pick("Klasörü Aç", "Open Folder"))
            b_open.clicked.connect(lambda _c, p=mp: subprocess.Popen(["xdg-open", p], start_new_session=True) if os.path.isdir(p) else None)
            rl.addWidget(b_open)

            self.disks_list_layout.addWidget(row)

    def _index_disk_mount(self, mountpoint: str):
        if not mountpoint or not os.path.isdir(mountpoint):
            return
        if self.mgr.add_folder("files", mountpoint):
            self._render_mounted_disks()
            self._render_folders()
            self._start_indexing(category="files")

    def _render_folders(self):
        while self.folders_list_layout.count():
            it = self.folders_list_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        c = CATEGORY_BY_KEY[self._active_cat]
        cat_name = i18n.pick(c["tr"], c["en"])
        self.folders_lbl.setText(f"{c['icon']} {cat_name} — {i18n.tr('library.folders_hdr', 'Bağlı Klasörler (NTFS / Btrfs / EXT4 / NAS)')}")

        folders = self.mgr.get_folders().get(self._active_cat, [])
        if not folders:
            hint = QLabel(i18n.tr(
                "library.no_folders",
                "Henüz bu kategoriye klasör eklenmedi. '+ Klasör Ekle' ile herhangi bir diskten (NTFS, Btrfs, EXT4...) klasör atayın; Sohbet modeliniz anında erişebilsin!"
            ))
            hint.setProperty("role", "muted")
            hint.setWordWrap(True)
            self.folders_list_layout.addWidget(hint)
            return

        fstats = self.mgr.get_folder_stats(self._active_cat)
        for fpath in folders:
            row = QFrame()
            row.setProperty("class", "bundle-file-row")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 6, 8, 6)
            rl.setSpacing(8)

            fs_tag = detect_mount_filesystem(fpath)
            norm_p = os.path.abspath(os.path.expanduser(fpath))
            st = fstats.get(norm_p) or fstats.get(fpath) or {"count": 0, "size_bytes": 0}
            stat_txt = f"{st['count']} öğe" + (f" • {format_size_bytes(st['size_bytes'])}" if st["size_bytes"] > 0 else "")

            info_col = QVBoxLayout()
            info_col.setSpacing(2)
            p_lbl = QLabel(f"📁 {fpath}")
            p_lbl.setProperty("role", "model-name")
            p_lbl.setWordWrap(True)
            m_lbl = QLabel(f"[{fs_tag}]  •  {stat_txt}")
            m_lbl.setProperty("role", "model-meta")
            info_col.addWidget(p_lbl)
            info_col.addWidget(m_lbl)
            rl.addLayout(info_col, 1)

            b_open = QPushButton()
            b_open.setProperty("class", "mini-btn")
            b_open.setFixedWidth(32)
            b_open.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 14))
            b_open.setToolTip(i18n.pick("Klasörü Aç", "Open Folder"))
            b_open.clicked.connect(lambda _c, p=fpath: subprocess.Popen(["xdg-open", p], start_new_session=True) if os.path.isdir(p) else None)
            rl.addWidget(b_open)

            rm = QPushButton(i18n.tr("library.btn_remove_folder", "Kaldır").lstrip("🗑 "))
            rm.setProperty("class", "mini-btn")
            rm.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
            rm.setMinimumWidth(82)
            rm.clicked.connect(lambda _c, p=fpath: self._remove_folder(p))
            rl.addWidget(rm)
            self.folders_list_layout.addWidget(row)

    def _add_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(self, i18n.tr("library.pick_folder", "Kütüphane Klasörü Seç"), os.path.expanduser("~"))
        if folder and self.mgr.add_folder(self._active_cat, folder):
            self._render_folders()
            self._start_indexing(category=self._active_cat)

    def _stop_indexing_if_running_sync(self):
        """Aktif tarama varsa güvenli şekilde iptal edip kısa sürede durmasını bekler (klasör silme güvenliği için)."""
        if self._idx_worker and self._idx_worker.isRunning():
            self._idx_worker.cancel()
            for _ in range(30):
                if not self._idx_worker.isRunning():
                    break
                QApplication.processEvents()
                self._idx_worker.wait(80)

    def _remove_folder(self, folder_path: str):
        self._stop_indexing_if_running_sync()
        if self.mgr.remove_folder(self._active_cat, folder_path):
            self.status_lbl.setText(
                i18n.tr("library.folder_removed", "✓ Klasör ve indeksi kaldırıldı: {path}", path=folder_path)
            )
            self.refresh_view()

    def _start_indexing(self, category: str = ""):
        if self._idx_worker and self._idx_worker.isRunning():
            if self._idx_worker.is_paused():
                self._idx_worker.resume()
            return
        self.index_prog.setRange(0, 0)
        self.index_prog.setVisible(True)
        self.reindex_all_btn.setEnabled(False)
        self.scan_cat_btn.setEnabled(False)
        self.pause_resume_btn.setText(i18n.tr("library.btn_pause", "⏸ Duraklat"))
        self.pause_resume_btn.setVisible(True)
        self.pause_resume_btn.setEnabled(True)
        self.stop_scan_btn.setVisible(True)
        self.stop_scan_btn.setEnabled(True)
        self.status_lbl.setText(i18n.tr("library.indexing", "⏳ Klasörler taranıyor ve SQLite FTS5 indeksi güncelleniyor..."))

        self._idx_worker = LibraryIndexWorker(self.mgr, category=category, parent=self)
        self._idx_worker.progress.connect(self._on_index_progress, Qt.ConnectionType.QueuedConnection)
        self._idx_worker.paused_changed.connect(self._on_index_paused_changed, Qt.ConnectionType.QueuedConnection)
        self._idx_worker.finished_index.connect(self._on_index_finished, Qt.ConnectionType.QueuedConnection)
        self._idx_worker.start()

    def _toggle_pause_indexing(self):
        if not self._idx_worker or not self._idx_worker.isRunning():
            return
        if self._idx_worker.is_paused():
            self._idx_worker.resume()
        else:
            self._idx_worker.pause()

    @pyqtSlot(bool)
    def _on_index_paused_changed(self, paused: bool):
        if paused:
            self.pause_resume_btn.setText(i18n.tr("library.btn_resume", "▶ Devam Et"))
            self.index_prog.setRange(0, 100)
            self.index_prog.setValue(50)
            self.status_lbl.setText(i18n.tr("library.index_paused", "⏸ Tarama duraklatıldı (şimdiye kadar tarananlar kaydedildi). 'Devam Et' ile kaldığınız yerden sürdürebilirsiniz."))
        else:
            self.pause_resume_btn.setText(i18n.tr("library.btn_pause", "⏸ Duraklat"))
            self.index_prog.setRange(0, 0)
            self.status_lbl.setText(i18n.tr("library.index_resumed", "▶ Tarama kaldığı yerden devam ediyor..."))

    def _stop_indexing(self):
        if self._idx_worker and self._idx_worker.isRunning():
            self.stop_scan_btn.setEnabled(False)
            self.pause_resume_btn.setEnabled(False)
            self.status_lbl.setText(i18n.tr("library.index_stopping", "⏹ Tarama durduruluyor ve mevcut ilerleme kaydediliyor..."))
            self._idx_worker.cancel()

    @pyqtSlot(str, int, str)
    def _on_index_progress(self, cat: str, cnt: int, cur_p: str):
        if self._idx_worker and self._idx_worker.is_paused():
            return
        self.status_lbl.setText(f"⏳ [{cat.upper()}] {cnt} öğe tarandı • {os.path.basename(cur_p)}")

    @pyqtSlot(dict)
    def _on_index_finished(self, summary: dict):
        self.index_prog.setVisible(False)
        self.pause_resume_btn.setVisible(False)
        self.stop_scan_btn.setVisible(False)
        self.reindex_all_btn.setEnabled(True)
        self.scan_cat_btn.setEnabled(True)
        tot_add = sum(v.get("added", 0) for v in summary.values())
        tot_upd = sum(v.get("updated", 0) for v in summary.values())
        tot_rem = sum(v.get("removed", 0) for v in summary.values())
        was_cancelled = any(v.get("cancelled", False) for v in summary.values())
        if was_cancelled:
            self.status_lbl.setText(
                i18n.tr(
                    "library.index_stopped",
                    "⏹ Tarama durduruldu (+{add} yeni öğe kaydedildi). 'Kategoriyi Tara' ile kaldığınız yerden devam edebilirsiniz.",
                    add=tot_add,
                )
            )
        else:
            self.status_lbl.setText(
                i18n.tr("library.index_done", "✓ İndeksleme tamamlandı: +{add} yeni, {upd} güncellendi, -{rem} kaldırıldı.", add=tot_add, upd=tot_upd, rem=tot_rem)
            )
        self.refresh_view()

    # ---- Alt Alan: Varsayılan Temiz Katalog Özeti + Yalnızca Arama Yapılınca Kompakt Sonuçlar ----
    def _render_lower_area(self):
        while self.items_layout.count():
            it = self.items_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        q = self.search_edit.text().strip()
        if not q and not self._browse_mode:
            self._render_catalog_overview()
            return

        sort_by = str(self.sort_combo.currentData() or "name") if hasattr(self, "sort_combo") else "name"
        lim = 25 if q else 50
        items = self.mgr.list_items(category=self._active_cat, query=q, limit=lim, sort_by=sort_by)
        if not items:
            emp = QLabel(
                i18n.tr("library.no_results", "Aramanızla eşleşen öğe bulunamadı.")
                if q
                else i18n.tr("library.no_items_in_cat", "Bu kategoride henüz indekslenmiş dosya yok.")
            )
            emp.setProperty("role", "muted")
            emp.setWordWrap(True)
            self.items_layout.addWidget(emp)
            return

        hdr_txt = (
            i18n.tr("library.search_results_hdr", "🔎 '{q}' araması için {n} sonuç gösteriliyor:", q=q, n=len(items))
            if q
            else i18n.tr("library.browse_hdr", "📂 Bu kategoride {n} dosya listeleniyor:", n=len(items))
        )
        hdr = QLabel(hdr_txt)
        hdr.setProperty("role", "model-meta")
        self.items_layout.addWidget(hdr)

        for idx, item in enumerate(items):
            self.items_layout.addWidget(self._build_item_card(item, items, idx))

    def _render_catalog_overview(self):
        """Taranan dosyaları sayfaya yığmak yerine temiz indeks istatistiği ve Sohbet yönlendirmesi gösterir."""
        c = CATEGORY_BY_KEY[self._active_cat]
        cat_name = i18n.pick(c["tr"], c["en"])
        cat_stats = self.mgr.get_category_stats(self._active_cat)
        total_all = sum(self.mgr.get_counts().values())

        card = QFrame()
        card.setProperty("class", "model-card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        t_lbl = QLabel(f"{c['icon']} {cat_name} — {i18n.tr('library.overview_title', 'İndeks & Sohbet Hazırlık Durumu')}")
        t_lbl.setProperty("role", "section-title")
        lay.addWidget(t_lbl)

        sz_str = format_size_bytes(cat_stats["size_bytes"]) if cat_stats["size_bytes"] > 0 else "0 B"
        stat_lbl = QLabel(
            i18n.tr(
                "library.overview_stats",
                "Bu kategoride {cnt} öğe ({size}) SQLite FTS5 indeksinde hazır • Tüm kütüphane toplamı: {total} öğe.",
                cnt=cat_stats["count"],
                size=sz_str,
                total=total_all,
            )
        )
        stat_lbl.setProperty("role", "model-name")
        stat_lbl.setWordWrap(True)
        lay.addWidget(stat_lbl)

        desc = QLabel(
            i18n.tr(
                "library.overview_desc",
                "Kütüphane ekranı sade kalması için klasör içeriklerini aşağıya listelemez. "
                "Taranan tüm içerikleriniz arka planda SQLite FTS5 indeksindedir — çalma, altyazılı izleme, özetleme ve analiz işlemlerini doğrudan Sohbet penceresinden isteyebilirsiniz. "
                "(Belirli bir dosyayı kontrol etmek için yukarıdaki arama kutusunu kullanabilirsiniz.)"
            )
        )
        desc.setProperty("role", "muted")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        if cat_stats["count"] > 0:
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            for tr_lbl, en_lbl, tr_pr, en_pr in _CHAT_PROMPTS_BY_CAT.get(self._active_cat, []):
                b = QPushButton(i18n.pick(tr_lbl, en_lbl))
                b.setProperty("class", "primary-btn")
                b.setIcon(load_svg_icon("chat.svg", "#ffffff", 13))
                pr_txt = i18n.pick(tr_pr, en_pr)
                b.clicked.connect(lambda _c, pr=pr_txt: self.ask_chat_with_item.emit(pr, {"category": self._active_cat}))
                btn_row.addWidget(b)
            btn_row.addStretch()
            lay.addLayout(btn_row)

        self.items_layout.addWidget(card)

    def _build_item_card(self, item: dict, all_items: list, idx: int) -> QFrame:
        card = QFrame()
        card.setProperty("class", "model-card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        cat = item.get("category", "")
        fp = item.get("path", "")
        meta = item.get("meta") or {}

        if cat == "images" and os.path.isfile(fp) and not fp.lower().endswith(".svg"):
            thumb = QLabel()
            thumb.setFixedSize(64, 48)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = QPixmap(fp)
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(64, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            lay.addWidget(thumb)

        left = QVBoxLayout()
        left.setSpacing(3)

        title = item.get("title") or item.get("name") or ""
        t_lbl = QLabel(title)
        t_lbl.setProperty("role", "model-name")
        t_lbl.setWordWrap(True)
        left.addWidget(t_lbl)

        if cat == "fonts" and os.path.isfile(fp):
            if fp not in self._loaded_font_ids:
                fid = QFontDatabase.addApplicationFont(fp)
                fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
                self._loaded_font_ids[fp] = fams[0] if fams else ""
            fam = self._loaded_font_ids.get(fp, "")
            sample = QLabel(i18n.pick(
                "Pijamalı hasta yağız şoföre çabucak güvendi • 0123456789",
                "The quick brown fox jumps over the lazy dog • 0123456789",
            ))
            if fam:
                sample.setFont(QFont(fam, 13))
            left.addWidget(sample)

        info_parts = [item.get("ext", "")]
        if item.get("size_bytes", 0) > 0:
            info_parts.append(format_size_bytes(item["size_bytes"]))
        if item.get("author"):
            info_parts.append(item["author"])
        if item.get("album"):
            info_parts.append(item["album"])
        if item.get("year"):
            info_parts.append(item["year"])
        if item.get("width", 0) > 0 and item.get("height", 0) > 0:
            info_parts.append(f"{item['width']}×{item['height']}")
        if item.get("duration_sec", 0) > 0:
            sec = int(item["duration_sec"])
            info_parts.append(f"{sec // 60}:{sec % 60:02d}")
        if cat in ("movies", "series"):
            ext_s = meta.get("external_subs") or []
            emb_s = meta.get("embedded_subs") or []
            langs = sorted({s.get("lang", "") for s in ext_s if s.get("lang")} | {s.get("lang", "") for s in emb_s if s.get("lang")})
            if langs:
                info_parts.append("CC: " + ",".join(l.upper() for l in langs[:5]))
        if cat == "torrents" and meta.get("file_count"):
            info_parts.append(i18n.pick(f"{meta['file_count']} dosya", f"{meta['file_count']} files"))

        ml = QLabel(" • ".join(p for p in info_parts if p))
        ml.setProperty("role", "model-meta")
        ml.setWordWrap(True)
        left.addWidget(ml)

        pl = QLabel(fp)
        pl.setProperty("role", "muted")
        pl.setWordWrap(True)
        left.addWidget(pl)
        lay.addLayout(left, 1)

        btns = QHBoxLayout()
        btns.setSpacing(5)

        if cat == "music":
            b_play = QPushButton(i18n.pick("Çal", "Play"))
            b_play.setProperty("class", "primary-btn")
            b_play.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
            b_play.clicked.connect(lambda _c, lst=all_items, i=idx: self.play_music_requested.emit(lst, i))
            btns.addWidget(b_play)
        elif cat in ("movies", "series"):
            b_watch = QPushButton(i18n.pick("Sohbette İzle", "Watch in Chat"))
            b_watch.setProperty("class", "primary-btn")
            b_watch.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
            b_watch.clicked.connect(lambda _c, it=item: self.open_media_in_chat.emit({"media_type": it["category"], "file_path": it["path"], "auto_subtitle": True, "target_lang": i18n.current_lang}))
            b_sub = QPushButton(i18n.pick("Altyazı Hazırla", "Prepare Subtitles"))
            b_sub.setProperty("class", "mini-btn")
            b_sub.setIcon(load_svg_icon("ui_subtitles.svg", "#38bdf8", 13))
            b_sub.clicked.connect(lambda _c, p=fp: self._prepare_sub_from_view(p))
            b_ext = QPushButton("MPV/VLC")
            b_ext.setProperty("class", "mini-btn")
            b_ext.setIcon(load_svg_icon("video_external.svg", "#cbd5e1", 12))
            b_ext.clicked.connect(lambda _c, p=fp: subprocess.Popen(["xdg-open", p], start_new_session=True))
            for wb in (b_watch, b_sub, b_ext):
                btns.addWidget(wb)
        elif cat in ("ebooks", "office", "projects", "torrents"):
            b_ask = QPushButton(i18n.pick("Sohbette Özetle", "Summarize in Chat"))
            b_ask.setProperty("class", "primary-btn")
            b_ask.setIcon(load_svg_icon("chat.svg", "#ffffff", 13))
            b_ask.clicked.connect(lambda _c, it=item: self.ask_chat_with_item.emit(
                i18n.pick(
                    f"Kütüphanemdeki '{it['title']}' ({it['path']}) öğesini oku, kapsamlı şekilde özetle ve önemli noktaları raporla.",
                    f"Read '{it['title']}' ({it['path']}) from my Library, summarize it thoroughly, and highlight the key points.",
                ),
                it,
            ))
            btns.addWidget(b_ask)
        elif cat == "images":
            b_ed = QPushButton(i18n.pick("Düzenle", "Edit"))
            b_ed.setProperty("class", "mini-btn")
            b_ed.setIcon(load_svg_icon("ui_brush.svg", "#f59e0b", 13))
            b_ed.clicked.connect(lambda _c, p=fp: self.send_image_to_photo.emit(p))
            b_vid = QPushButton("Video I2V")
            b_vid.setProperty("class", "mini-btn")
            b_vid.setIcon(load_svg_icon("video.svg", "#60a5fa", 13))
            b_vid.clicked.connect(lambda _c, p=fp: self.send_image_to_video.emit(p))
            btns.addWidget(b_ed)
            btns.addWidget(b_vid)
        elif cat == "fonts":
            b_fp = QPushButton(i18n.pick("Sohbette Önizle", "Preview in Chat"))
            b_fp.setProperty("class", "mini-btn")
            b_fp.setIcon(load_svg_icon("chat.svg", "#cbd5e1", 13))
            b_fp.clicked.connect(lambda _c, it=item: self.open_media_in_chat.emit({"media_type": "fonts", "file_path": it["path"]}))
            btns.addWidget(b_fp)
        elif cat == "files":
            b_ai = QPushButton(i18n.pick("AI ile İncele", "Inspect with AI"))
            b_ai.setProperty("class", "primary-btn")
            b_ai.setIcon(load_svg_icon("chat.svg", "#ffffff", 13))
            b_ai.clicked.connect(lambda _c, it=item: self.ask_chat_with_item.emit(
                i18n.pick(
                    f"'{it['path']}' dosyasını incele, içeriğini veya özelliklerini özetle ve ne yapmak istediğimi sor.",
                    f"Inspect '{it['path']}', summarize its contents or metadata, and ask how I would like to proceed.",
                ),
                it,
            ))
            btns.addWidget(b_ai)

        b_open = QPushButton()
        b_open.setProperty("class", "mini-btn")
        b_open.setFixedWidth(30)
        b_open.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 13))
        b_open.setToolTip(i18n.pick("Klasörde Aç", "Open Folder"))
        b_open.clicked.connect(lambda _c, p=fp: subprocess.Popen(["xdg-open", p if os.path.isdir(p) else os.path.dirname(p)], start_new_session=True))
        btns.addWidget(b_open)
        lay.addLayout(btns)
        return card

    def _prepare_sub_from_view(self, video_path: str):
        self.status_lbl.setText(f"⏳ Altyazı kontrol ediliyor / çevriliyor: {os.path.basename(video_path)}...")
        self._sub_worker = _SubtitlePrepWorker(video_path, target_lang=i18n.current_lang, parent=self)
        self._sub_worker.done.connect(self._on_sub_done, Qt.ConnectionType.QueuedConnection)
        self._sub_worker.start()

    @pyqtSlot(str, dict)
    def _on_sub_done(self, _vpath: str, res: dict):
        if res.get("ok"):
            self.status_lbl.setText(f"✓ {res.get('message', 'Altyazı hazır.')}")
            self._start_indexing(category=self._active_cat)
        else:
            self.status_lbl.setText(f"⚠ {res.get('error', 'Altyazı bulunamadı.')}")

    def _scan_duplicates(self):
        self.status_lbl.setText(i18n.tr("library.dup_scanning", "⏳ Birebir çift dosyalar (SHA256) taranıyor..."))
        self.dup_btn.setEnabled(False)
        self._dup_worker = _DuplicateScanWorker(self.mgr, category=self._active_cat, parent=self)
        self._dup_worker.done.connect(self._on_dups_done, Qt.ConnectionType.QueuedConnection)
        self._dup_worker.start()

    @pyqtSlot(list)
    def _on_dups_done(self, groups: list):
        self.dup_btn.setEnabled(True)
        if not groups:
            self.status_lbl.setText(i18n.tr("library.dup_none", "✓ Bu kategoride birebir çift dosya bulunamadı!"))
            return
        wasted = sum(g.get("wasted_bytes", 0) for g in groups)
        lines = [
            f"• {g['files'][0]['name']} ({format_size_bytes(g['size_bytes'])} × {len(g['files'])})\n  "
            + "\n  ".join(f["path"] for f in g["files"])
            for g in groups[:12]
        ]
        self.status_lbl.setText(
            f"🧹 {len(groups)} çift dosya grubu tespit edildi • Geri kazanılabilir alan: {format_size_bytes(wasted)}"
        )
        QMessageBox.information(
            self,
            i18n.tr("library.dup_dialog_title", "Çift Dosya Raporu (SHA256)"),
            f"{len(groups)} grup ({format_size_bytes(wasted)}):\n\n" + "\n\n".join(lines),
        )
