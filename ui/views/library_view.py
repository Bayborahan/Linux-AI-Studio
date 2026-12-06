"""
Linux AI Studio — Kütüphane & Kataloglar Sekmesi
E-Kitaplar, Müzik, Filmler, Diziler, Ofis, Resimler, Fontlar, Projeler, Torrentler
NTFS / Btrfs / EXT4 / exFAT / XFS / NAS bağımsız SQLite FTS5 indeksleyici + tek tıkla Sohbet/Oynatıcı aksiyonları.
"""
import os
import subprocess
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QFontDatabase, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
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
)
from core.library.subtitles import prepare_subtitle_for_video
from ui.widgets.music.icons import load_svg_icon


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
    9 Kategorili Kütüphane & Kataloglar Görünümü.
    Sohbet, Kalıcı Mini Müzik Çalar ve Stüdyo sekmeleriyle tam entegredir.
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

        # ---- Üst Başlık & Arama & İndeksleme Barı ----
        top = QHBoxLayout()
        top.setSpacing(8)

        self.title_lbl = QLabel(i18n.tr("library.title", "📚 Kütüphane & Kataloglar"))
        self.title_lbl.setProperty("role", "page-title")
        top.addWidget(self.title_lbl)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(i18n.tr("library.search_ph", "Kütüphanede anında ara (kitap, şarkı, film, dizi, belge, font, proje)..."))
        self.search_edit.textChanged.connect(lambda _t: self._render_items())
        top.addWidget(self.search_edit, 1)

        self.dup_btn = QPushButton(i18n.tr("library.btn_dups", "🧹 Çift Dosyalar"))
        self.dup_btn.setProperty("class", "mini-btn")
        self.dup_btn.clicked.connect(self._scan_duplicates)
        top.addWidget(self.dup_btn)

        self.reindex_all_btn = QPushButton(i18n.tr("library.btn_reindex_all", "↻ Tümünü İndeksle"))
        self.reindex_all_btn.setProperty("class", "primary-btn")
        self.reindex_all_btn.setIcon(load_svg_icon("ui_refresh.svg", "#ffffff", 13))
        self.reindex_all_btn.clicked.connect(lambda: self._start_indexing(category=""))
        top.addWidget(self.reindex_all_btn)
        root.addLayout(top)

        # ---- 9 Kategori Seçici Şeridi ----
        cat_row = QHBoxLayout()
        cat_row.setSpacing(5)
        for c in LIBRARY_CATEGORIES:
            b = QPushButton(f"{c['icon']} {i18n.pick(c['tr'], c['en'])} (0)")
            b.setProperty("class", "quick-filter-pill")
            b.setCheckable(True)
            b.setChecked(c["key"] == self._active_cat)
            b.clicked.connect(lambda _ch, k=c["key"]: self._select_category(k))
            self._cat_btns[c["key"]] = b
            cat_row.addWidget(b)
        cat_row.addStretch()
        root.addLayout(cat_row)

        # ---- Seçili Kategorinin Bağlı Klasörleri (NTFS / Btrfs / EXT4...) ----
        self.folders_box = QFrame()
        self.folders_box.setProperty("class", "settings-group")
        fb = QVBoxLayout(self.folders_box)
        fb.setContentsMargins(10, 8, 10, 8)
        fb.setSpacing(6)

        f_hdr = QHBoxLayout()
        self.folders_lbl = QLabel("")
        self.folders_lbl.setProperty("role", "section-title")
        f_hdr.addWidget(self.folders_lbl, 1)

        self.add_folder_btn = QPushButton(i18n.tr("library.btn_add_folder", "+ Klasör Ekle"))
        self.add_folder_btn.setProperty("class", "primary-btn")
        self.add_folder_btn.clicked.connect(self._add_folder_dialog)
        f_hdr.addWidget(self.add_folder_btn)

        self.scan_cat_btn = QPushButton(i18n.tr("library.btn_scan_cat", "↻ Kategoriyi Tara"))
        self.scan_cat_btn.setProperty("class", "mini-btn")
        self.scan_cat_btn.clicked.connect(lambda: self._start_indexing(category=self._active_cat))
        f_hdr.addWidget(self.scan_cat_btn)
        fb.addLayout(f_hdr)

        self.folders_list_layout = QHBoxLayout()
        self.folders_list_layout.setSpacing(6)
        fb.addLayout(self.folders_list_layout)

        self.index_prog = QProgressBar()
        self.index_prog.setRange(0, 0)
        self.index_prog.setFixedHeight(16)
        self.index_prog.setVisible(False)
        fb.addWidget(self.index_prog)

        self.status_lbl = QLabel("")
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        fb.addWidget(self.status_lbl)
        root.addWidget(self.folders_box)

        # ---- İndekslenmiş Öğeler Listesi ----
        self.items_scroll = QScrollArea()
        self.items_scroll.setWidgetResizable(True)
        self.items_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items_container = QWidget()
        self.items_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.items_layout = QVBoxLayout(self.items_container)
        self.items_layout.setContentsMargins(2, 2, 6, 2)
        self.items_layout.setSpacing(6)
        self.items_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.items_scroll.setWidget(self.items_container)
        root.addWidget(self.items_scroll, 1)

    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("library.title", "📚 Kütüphane & Kataloglar"))
        self.search_edit.setPlaceholderText(i18n.tr("library.search_ph", "Kütüphanede anında ara (kitap, şarkı, film, dizi, belge, font, proje)..."))
        self.dup_btn.setText(i18n.tr("library.btn_dups", "🧹 Çift Dosyalar"))
        self.reindex_all_btn.setText(i18n.tr("library.btn_reindex_all", "↻ Tümünü İndeksle"))
        self.add_folder_btn.setText(i18n.tr("library.btn_add_folder", "+ Klasör Ekle"))
        self.scan_cat_btn.setText(i18n.tr("library.btn_scan_cat", "↻ Kategoriyi Tara"))
        self.refresh_view()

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
        self._render_folders()
        self._render_items()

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
            self.folders_list_layout.addWidget(hint, 1)
            return

        for fpath in folders:
            chip = QFrame()
            chip.setProperty("class", "bundle-file-row")
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(8, 4, 6, 4)
            cl.setSpacing(6)
            fs_tag = detect_mount_filesystem(fpath)
            lbl = QLabel(f"📁 {fpath}  [{fs_tag}]")
            lbl.setProperty("role", "model-meta")
            cl.addWidget(lbl)
            rm = QPushButton("✖")
            rm.setProperty("class", "mini-btn")
            rm.setFixedSize(22, 22)
            rm.clicked.connect(lambda _c, p=fpath: self._remove_folder(p))
            cl.addWidget(rm)
            self.folders_list_layout.addWidget(chip)
        self.folders_list_layout.addStretch()

    def _add_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(self, i18n.tr("library.pick_folder", "Kütüphane Klasörü Seç"), os.path.expanduser("~"))
        if folder and self.mgr.add_folder(self._active_cat, folder):
            self._render_folders()
            self._start_indexing(category=self._active_cat)

    def _remove_folder(self, folder_path: str):
        if self.mgr.remove_folder(self._active_cat, folder_path):
            self.refresh_view()

    def _start_indexing(self, category: str = ""):
        if self._idx_worker and self._idx_worker.isRunning():
            return
        self.index_prog.setVisible(True)
        self.reindex_all_btn.setEnabled(False)
        self.scan_cat_btn.setEnabled(False)
        self.status_lbl.setText(i18n.tr("library.indexing", "⏳ Klasörler taranıyor ve SQLite FTS5 indeksi güncelleniyor..."))
        self._idx_worker = LibraryIndexWorker(self.mgr, category=category, parent=self)
        self._idx_worker.progress.connect(self._on_index_progress, Qt.ConnectionType.QueuedConnection)
        self._idx_worker.finished_index.connect(self._on_index_finished, Qt.ConnectionType.QueuedConnection)
        self._idx_worker.start()

    @pyqtSlot(str, int, str)
    def _on_index_progress(self, cat: str, cnt: int, cur_p: str):
        self.status_lbl.setText(f"⏳ [{cat.upper()}] {cnt} öğe tarandı • {os.path.basename(cur_p)}")

    @pyqtSlot(dict)
    def _on_index_finished(self, summary: dict):
        self.index_prog.setVisible(False)
        self.reindex_all_btn.setEnabled(True)
        self.scan_cat_btn.setEnabled(True)
        tot_add = sum(v.get("added", 0) for v in summary.values())
        tot_upd = sum(v.get("updated", 0) for v in summary.values())
        tot_rem = sum(v.get("removed", 0) for v in summary.values())
        self.status_lbl.setText(
            i18n.tr("library.index_done", "✓ İndeksleme tamamlandı: +{add} yeni, {upd} güncellendi, -{rem} kaldırıldı.", add=tot_add, upd=tot_upd, rem=tot_rem)
        )
        self.refresh_view()

    def _render_items(self):
        while self.items_layout.count():
            it = self.items_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        q = self.search_edit.text().strip()
        items = self.mgr.list_items(category=self._active_cat, query=q, limit=100)
        if not items:
            emp = QLabel(
                i18n.tr("library.no_results", "Aramanızla eşleşen öğe bulunamadı.")
                if q
                else i18n.tr("library.empty_cat", "Bu kategoride indekslenmiş öğe yok. Yukarıdan klasör ekleyip 'Kategoriyi Tara' butonuna basın.")
            )
            emp.setProperty("role", "muted")
            emp.setWordWrap(True)
            self.items_layout.addWidget(emp)
            return

        for idx, item in enumerate(items):
            self.items_layout.addWidget(self._build_item_card(item, items, idx))

    def _build_item_card(self, item: dict, all_items: list, idx: int) -> QFrame:
        card = QFrame()
        card.setProperty("class", "model-card")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        cat = item.get("category", "")
        fp = item.get("path", "")
        meta = item.get("meta") or {}

        # Resim küçük önizlemesi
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

        # Font canlı tipografi önizlemesi!
        if cat == "fonts" and os.path.isfile(fp):
            if fp not in self._loaded_font_ids:
                fid = QFontDatabase.addApplicationFont(fp)
                fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
                self._loaded_font_ids[fp] = fams[0] if fams else ""
            fam = self._loaded_font_ids.get(fp, "")
            sample = QLabel("Pijamalı hasta yağız şoföre çabucak güvendi • 0123456789")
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
            info_parts.append(f"{meta['file_count']} dosya")

        ml = QLabel(" • ".join(p for p in info_parts if p))
        ml.setProperty("role", "model-meta")
        ml.setWordWrap(True)
        left.addWidget(ml)

        pl = QLabel(fp)
        pl.setProperty("role", "muted")
        pl.setWordWrap(True)
        left.addWidget(pl)
        lay.addLayout(left, 1)

        # Kategoriye özel hızlı aksiyon butonları
        btns = QHBoxLayout()
        btns.setSpacing(5)

        if cat == "music":
            b_play = QPushButton("▶ Çal")
            b_play.setProperty("class", "primary-btn")
            b_play.clicked.connect(lambda _c, lst=all_items, i=idx: self.play_music_requested.emit(lst, i))
            btns.addWidget(b_play)
        elif cat in ("movies", "series"):
            b_watch = QPushButton("▶ Sohbette İzle")
            b_watch.setProperty("class", "primary-btn")
            b_watch.clicked.connect(lambda _c, it=item: self.open_media_in_chat.emit({"media_type": it["category"], "file_path": it["path"], "auto_subtitle": True, "target_lang": i18n.current_lang}))
            b_sub = QPushButton("💬 Altyazı Hazırla")
            b_sub.setProperty("class", "mini-btn")
            b_sub.clicked.connect(lambda _c, p=fp: self._prepare_sub_from_view(p))
            b_ext = QPushButton("MPV/VLC ↗")
            b_ext.setProperty("class", "mini-btn")
            b_ext.clicked.connect(lambda _c, p=fp: subprocess.Popen(["xdg-open", p], start_new_session=True))
            for wb in (b_watch, b_sub, b_ext):
                btns.addWidget(wb)
        elif cat in ("ebooks", "office", "projects", "torrents"):
            b_ask = QPushButton("💬 Sohbette Özetle")
            b_ask.setProperty("class", "primary-btn")
            b_ask.clicked.connect(lambda _c, it=item: self.ask_chat_with_item.emit(
                f"Kütüphanemdeki '{it['title']}' ({it['path']}) öğesini oku, kapsamlı şekilde özetle ve önemli noktaları raporla.",
                it,
            ))
            btns.addWidget(b_ask)
        elif cat == "images":
            b_ed = QPushButton("🎨 Düzenle")
            b_ed.setProperty("class", "mini-btn")
            b_ed.clicked.connect(lambda _c, p=fp: self.send_image_to_photo.emit(p))
            b_vid = QPushButton("🎬 Video I2V")
            b_vid.setProperty("class", "mini-btn")
            b_vid.clicked.connect(lambda _c, p=fp: self.send_image_to_video.emit(p))
            btns.addWidget(b_ed)
            btns.addWidget(b_vid)
        elif cat == "fonts":
            b_fp = QPushButton("💬 Sohbette Önizle")
            b_fp.setProperty("class", "mini-btn")
            b_fp.clicked.connect(lambda _c, it=item: self.open_media_in_chat.emit({"media_type": "fonts", "file_path": it["path"]}))
            btns.addWidget(b_fp)

        b_open = QPushButton("📂")
        b_open.setProperty("class", "mini-btn")
        b_open.setFixedWidth(30)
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
