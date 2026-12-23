"""
Linux AI Studio — Sohbet İçi Zengin Web Arama Sonuç Kartları
Dikey internet aramaları (Görsel / Video / Kitap / Açık Torrent) için
sohbet penceresi içinde taşmayan, tıklanabilir ve etkileşimli kart bileşeni.
"""
import requests
from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from core.i18n import i18n
from core.web_search_engines import DEFAULT_BROWSER_HEADERS, is_safe_public_url
from core.youtube_player import is_youtube_url
from ui.widgets.music.icons import load_svg_icon


_ACTIVE_THUMB_WORKERS = set()


class _ThumbFetchWorker(QThread):
    """Görsel/video küçük resimlerini ana arayüzü dondurmadan arka planda indirir (SSRF korumalı)."""
    loaded = pyqtSignal(int, bytes)

    def __init__(self, urls: list, parent=None):
        super().__init__(parent)
        self._urls = list(urls or [])

    def run(self):
        for idx, u in enumerate(self._urls):
            if self.isInterruptionRequested():
                return
            if not u or not is_safe_public_url(u)[0]:
                continue
            try:
                r = requests.get(u, headers=DEFAULT_BROWSER_HEADERS, timeout=6)
                if r.status_code == 200 and r.content and len(r.content) <= 2 * 1024 * 1024:
                    self.loaded.emit(idx, r.content)
            except Exception:
                continue


class InlineWebGalleryCard(QFrame):
    """
    Sohbet içi zengin web sonuç kartı:
      - category == 'images'   : 3 sütunlu küçük resim ızgarası + boyut/lisans + aç/kopyala
      - category == 'videos'   : video kartları + doğrudan 'Sohbette İzle' & 'Altyazıdan Özetle' sinyalleri
      - category == 'books'    : yazar/yıl/kaynak + doğrudan okuma/EPUB/PDF/torrent butonları
      - category == 'torrents' : boyut/seeder + doğrudan '.torrent' / 'Magnet Kopyala' butonları
    """
    summarize_video_requested = pyqtSignal(str, str)  # (url, title)
    play_video_requested = pyqtSignal(str, str, str)  # (url, title, thumbnail_url)

    def __init__(self, category: str, query: str, results: list, fetch_thumbs: bool = True, parent=None):
        super().__init__(parent)
        self.setProperty("class", "code-card")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setMinimumWidth(0)
        self.category = (category or "web").strip().lower()
        self.query = (query or "").strip()
        self.results = list(results or [])[:6]
        self._thumb_labels = {}
        self._thumb_worker = None
        self._init_ui(fetch_thumbs=fetch_thumbs)

    def _init_ui(self, fetch_thumbs: bool = True):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(6)

        cat_titles = {
            "images": i18n.pick("🖼 Web Görsel Sonuçları", "🖼 Web Image Results"),
            "videos": i18n.pick("🎬 Web Video Sonuçları", "🎬 Web Video Results"),
            "books": i18n.pick("📚 Açık Kitap & Akademik Kaynaklar", "📚 Open Books & Papers"),
            "torrents": i18n.pick("🧲 Açık Torrent & Dosya Kaynakları", "🧲 Open Torrent & File Sources"),
        }
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        badge = QLabel(cat_titles.get(self.category, i18n.pick("🌐 Web Sonuçları", "🌐 Web Results")))
        badge.setProperty("class", "badge")
        hdr.addWidget(badge)
        q_lbl = QLabel(f"“{self.query[:60]}” • {len(self.results)}")
        q_lbl.setProperty("role", "model-meta")
        q_lbl.setMinimumWidth(0)
        hdr.addWidget(q_lbl, 1)
        root.addLayout(hdr)

        thumb_urls = []
        if self.category == "images":
            grid = QGridLayout()
            grid.setContentsMargins(0, 2, 0, 0)
            grid.setSpacing(8)
            for idx, item in enumerate(self.results):
                cell = QFrame()
                cell.setProperty("class", "settings-group")
                cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                cell.setMinimumWidth(0)
                cl = QVBoxLayout(cell)
                cl.setContentsMargins(6, 6, 6, 6)
                cl.setSpacing(4)

                img_lbl = QLabel(i18n.pick("🖼 Yükleniyor...", "🖼 Loading..."))
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                img_lbl.setFixedHeight(110)
                img_lbl.setStyleSheet("background: rgba(15,23,42,0.45); border-radius: 6px; color: #94a3b8;")
                self._thumb_labels[idx] = img_lbl
                thumb_urls.append(str(item.get("thumbnail_url") or item.get("image_url") or ""))
                cl.addWidget(img_lbl)

                title_txt = str(item.get("title") or "Görsel")[:48]
                t_lbl = QLabel(title_txt)
                t_lbl.setWordWrap(True)
                t_lbl.setProperty("role", "model-meta")
                cl.addWidget(t_lbl)

                meta_parts = [str(item.get("engine") or "")]
                if item.get("width") and item.get("height"):
                    meta_parts.append(f"{item['width']}×{item['height']}")
                if item.get("license"):
                    meta_parts.append(str(item["license"]).upper())
                m_lbl = QLabel(" • ".join(p for p in meta_parts if p))
                m_lbl.setProperty("role", "bubble-stats")
                cl.addWidget(m_lbl)

                btn_row = QHBoxLayout()
                btn_row.setSpacing(4)
                open_u = str(item.get("url") or item.get("image_url") or "")
                b_open = QPushButton(i18n.pick("Aç", "Open"))
                b_open.setProperty("class", "mini-btn")
                b_open.setIcon(load_svg_icon("video_external.svg", "#cbd5e1", 12))
                b_open.clicked.connect(lambda _=False, u=open_u: self._open_url(u))
                btn_row.addWidget(b_open)

                img_u = str(item.get("image_url") or open_u)
                b_cp = QPushButton(i18n.pick("Link", "Copy"))
                b_cp.setProperty("class", "mini-btn")
                b_cp.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 12))
                b_cp.clicked.connect(lambda _=False, u=img_u, b=None: self._copy_text(u))
                btn_row.addWidget(b_cp)
                cl.addLayout(btn_row)

                grid.addWidget(cell, idx // 3, idx % 3)
            for c in range(3):
                grid.setColumnStretch(c, 1)
            root.addLayout(grid)
        else:
            for idx, item in enumerate(self.results):
                row = QFrame()
                row.setProperty("class", "settings-group")
                row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                row.setMinimumWidth(0)
                rl = QHBoxLayout(row)
                rl.setContentsMargins(8, 6, 8, 6)
                rl.setSpacing(8)

                if self.category == "videos":
                    th = QLabel("▶")
                    th.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    th.setFixedSize(96, 56)
                    th.setStyleSheet("background: rgba(15,23,42,0.6); border-radius: 6px; color: #e2e8f0; font-size: 16px;")
                    self._thumb_labels[idx] = th
                    thumb_urls.append(str(item.get("thumbnail_url") or ""))
                    rl.addWidget(th)

                info_l = QVBoxLayout()
                info_l.setSpacing(2)
                title = str(item.get("title") or item.get("url") or "—")
                t_lbl = QLabel(title)
                t_lbl.setWordWrap(True)
                t_lbl.setMinimumWidth(0)
                t_lbl.setStyleSheet("font-weight: 600;")
                info_l.addWidget(t_lbl)

                sub_bits = []
                if item.get("engine"):
                    sub_bits.append(str(item["engine"]))
                if item.get("authors"):
                    sub_bits.append(str(item["authors"]))
                if item.get("year"):
                    sub_bits.append(str(item["year"]))
                if item.get("size"):
                    sub_bits.append(str(item["size"]))
                if item.get("seeders") is not None:
                    sub_bits.append(f"▲ {item['seeders']} seed")
                if item.get("snippet") and not sub_bits:
                    sub_bits.append(str(item["snippet"])[:140])
                elif item.get("snippet"):
                    sub_bits.append(str(item["snippet"])[:110])
                s_lbl = QLabel(" • ".join(sub_bits))
                s_lbl.setWordWrap(True)
                s_lbl.setMinimumWidth(0)
                s_lbl.setProperty("role", "bubble-stats")
                info_l.addWidget(s_lbl)
                rl.addLayout(info_l, 1)

                act_l = QVBoxLayout()
                act_l.setSpacing(4)
                url = str(item.get("url") or "")
                thumb_u = str(item.get("thumbnail_url") or "")
                is_yt = self.category == "videos" and is_youtube_url(url)

                if is_yt:
                    b_play = QPushButton(i18n.tr("chat.yt_watch_inline", "Sohbette İzle"))
                    b_play.setProperty("class", "primary-btn")
                    b_play.setIcon(load_svg_icon("music_play.svg", "#ffffff", 13))
                    b_play.clicked.connect(lambda _=False, u=url, t=title, th=thumb_u: self.play_video_requested.emit(u, t, th))
                    act_l.addWidget(b_play)

                    b_sum = QPushButton(i18n.tr("chat.yt_summarize_transcript", "Altyazıdan Özetle"))
                    b_sum.setProperty("class", "mini-btn")
                    b_sum.setIcon(load_svg_icon("ui_subtitles.svg", "#38bdf8", 12))
                    b_sum.clicked.connect(lambda _=False, u=url, t=title: self.summarize_video_requested.emit(u, t))
                    act_l.addWidget(b_sum)

                if url:
                    b_open = QPushButton(i18n.pick("Aç", "Open"))
                    b_open.setProperty("class", "mini-btn")
                    b_open.setIcon(load_svg_icon("video_external.svg", "#cbd5e1", 12))
                    b_open.clicked.connect(lambda _=False, u=url: self._open_url(u))
                    act_l.addWidget(b_open)

                dl_u = str(item.get("torrent_url") or item.get("download_url") or "")
                if dl_u and dl_u != url:
                    lbl_dl = ".torrent" if dl_u.endswith(".torrent") else i18n.pick("İndir / Oku", "Get / Read")
                    b_dl = QPushButton(lbl_dl)
                    b_dl.setProperty("class", "mini-btn")
                    b_dl.setIcon(load_svg_icon("music_download.svg", "#3fb950", 12))
                    b_dl.clicked.connect(lambda _=False, u=dl_u: self._open_url(u))
                    act_l.addWidget(b_dl)

                mag = str(item.get("magnet") or "")
                if mag.startswith("magnet:"):
                    b_mag = QPushButton(i18n.pick("Magnet Kopyala", "Copy Magnet"))
                    b_mag.setProperty("class", "mini-btn")
                    b_mag.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 12))
                    b_mag.clicked.connect(lambda _=False, m=mag: self._copy_text(m))
                    act_l.addWidget(b_mag)

                rl.addLayout(act_l)
                root.addWidget(row)

        if fetch_thumbs and any(thumb_urls):
            w = _ThumbFetchWorker(thumb_urls)
            self._thumb_worker = w
            _ACTIVE_THUMB_WORKERS.add(w)
            w.loaded.connect(self._on_thumb_loaded)
            w.finished.connect(lambda wk=w: (_ACTIVE_THUMB_WORKERS.discard(wk), wk.deleteLater()))
            self.destroyed.connect(lambda _=None, wk=w: wk.requestInterruption())
            w.start()

    def _on_thumb_loaded(self, idx: int, data: bytes):
        lbl = self._thumb_labels.get(idx)
        if lbl is None:
            return
        pix = QPixmap()
        if pix.loadFromData(data):
            if self.category == "images":
                lbl.setPixmap(pix.scaled(190, 108, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                lbl.setPixmap(pix.scaled(96, 56, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation))

    @staticmethod
    def _open_url(url: str):
        if url and url.startswith(("http://", "https://", "magnet:")):
            QDesktopServices.openUrl(QUrl(url))

    @staticmethod
    def _copy_text(txt: str):
        if txt:
            QApplication.clipboard().setText(txt)

    def stop_all_media(self):
        w = self._thumb_worker
        self._thumb_worker = None
        if w is not None:
            try:
                w.loaded.disconnect(self._on_thumb_loaded)
            except Exception:
                pass
            if w.isRunning():
                w.requestInterruption()

    def closeEvent(self, event):
        self.stop_all_media()
        super().closeEvent(event)
