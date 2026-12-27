"""
Linux AI Studio — Sohbet İçi Native Reklamsız YouTube Video Oynatıcı Kartı
yt-dlp ile doğrudan akış URL'sini ve canlı TR/EN altyazıları çözüp
QtMultimedia (QVideoWidget + Tam Ekran Sinema Modu + ±10sn + Hız + Ses + CC) ile oynatır.
"""
import os
import shutil
import subprocess

import requests
from PyQt6.QtCore import QEvent, QSize, Qt, QThread, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QDesktopServices, QKeyEvent, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    HAS_WEBENGINE = True
except Exception:
    QWebEngineView = None
    QWebEnginePage = None
    QWebEngineSettings = None
    HAS_WEBENGINE = False

from core.i18n import i18n
from core.library.subtitles import lookup_cue_at, parse_srt_cues
from core.web_search_engines import DEFAULT_BROWSER_HEADERS, is_safe_public_url
from core.youtube_player import (
    build_youtube_embed_url,
    canonical_youtube_url,
    fetch_youtube_oembed_meta,
    install_yt_dlp_binary,
    resolve_youtube_stream,
    youtube_thumbnail_url,
)
from ui.widgets.chat_library_cards import (
    HAS_VIDEO,
    QAudioOutput,
    QMediaPlayer,
    QVideoWidget,
    _FullscreenVideoDialog,
    _PLAYBACK_RATES,
    _fmt_hms,
)
from ui.widgets.music.icons import load_svg_icon


_ACTIVE_YT_WORKERS = set()


class _YouTubeResolveWorker(QThread):
    resolved = pyqtSignal(dict)

    def __init__(self, url: str, target_lang: str = "tr", quality: str = "720p", parent=None):
        super().__init__(parent)
        self._url = url
        self._lang = target_lang
        self._quality = quality

    def run(self):
        res = resolve_youtube_stream(self._url, preferred_lang=self._lang, quality=self._quality)
        if not self.isInterruptionRequested():
            self.resolved.emit(res)


class _YouTubeThumbWorker(QThread):
    loaded = pyqtSignal(bytes)

    def __init__(self, thumb_url: str, parent=None):
        super().__init__(parent)
        self._thumb_url = thumb_url

    def run(self):
        if not self._thumb_url or not is_safe_public_url(self._thumb_url)[0]:
            return
        try:
            r = requests.get(self._thumb_url, headers=DEFAULT_BROWSER_HEADERS, timeout=6)
            if r.status_code == 200 and r.content and len(r.content) <= 2 * 1024 * 1024:
                if not self.isInterruptionRequested():
                    self.loaded.emit(r.content)
        except Exception:
            pass


class _YtDlpInstallWorker(QThread):
    finished_install = pyqtSignal(dict)

    def __init__(self, force_update: bool = False, parent=None):
        super().__init__(parent)
        self._force_update = bool(force_update)

    def run(self):
        res = install_yt_dlp_binary(force_update=self._force_update)
        if not self.isInterruptionRequested():
            self.finished_install.emit(res)


class _YouTubeMetaWorker(QThread):
    loaded = pyqtSignal(dict)

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self._url = url

    def run(self):
        meta = fetch_youtube_oembed_meta(self._url, timeout=5)
        if not self.isInterruptionRequested() and meta:
            self.loaded.emit(meta)


if HAS_WEBENGINE:
    class _YouTubeEmbedPage(QWebEnginePage):
        """Gömülü YouTube oynatıcısından açılan dış linkleri sistem tarayıcısına yönlendirir."""

        def createWindow(self, _wtype):
            tmp = QWebEnginePage(self.profile(), self)

            def _open_ext(url: QUrl, p=tmp):
                if url.isValid() and url.scheme() in ("http", "https"):
                    QDesktopServices.openUrl(url)
                p.deleteLater()

            tmp.urlChanged.connect(_open_ext)
            return tmp


class _WebFullscreenDialog(QDialog):
    """QWebEngineView YouTube oynatıcısını kesintisiz tam ekrana taşıyan diyalog."""
    exited = pyqtSignal()

    def __init__(self, web_view, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet("background: #000000;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(web_view)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_F):
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.exited.emit()
        super().closeEvent(event)


class InlineYouTubeVideoCard(QFrame):
    """
    YouTube videolarını doğrudan kendi resmi gömülü HTML5 oynatıcısı (QtWebEngine)
    veya yedek QtMultimedia akışıyla sohbet içinde oynatan etkileşimli kart.
    """
    summarize_requested = pyqtSignal(str, str)  # (url, title)

    def __init__(
        self,
        url: str,
        title: str = "",
        thumbnail_url: str = "",
        target_lang: str = "tr",
        quality: str = "720p",
        auto_resolve: bool = True,
        autoplay: bool = True,
        use_webengine: bool = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setProperty("class", "studio-bridge-card")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.url = canonical_youtube_url(url)
        self.title = str(title or "").strip() or self.url
        self.video_path = self.title  # _FullscreenVideoDialog başlık uyumluluğu
        self.thumbnail_url = str(thumbnail_url or "").strip() or youtube_thumbnail_url(self.url)
        self.target_lang = (target_lang or i18n.current_lang or "tr").lower()
        self._quality = str(quality or "720p")
        self._autoplay = bool(autoplay)
        if use_webengine is None:
            self._use_webengine = bool(HAS_WEBENGINE and os.environ.get("QT_QPA_PLATFORM") != "offscreen")
        else:
            self._use_webengine = bool(use_webengine and HAS_WEBENGINE)

        self._stream_url = ""
        self._embed_url = ""
        self._subtitle_path = ""
        self._cues = []
        self._cc_enabled = True
        self._cc_font_size = 14
        self._sub_offset_ms = 0
        self._volume_pct = 85
        self._muted = False
        self._playback_rate = 1.0
        self._duration_ms = 0
        self._seeking = False
        self._player = None
        self._audio_out = None
        self._fs_dialog = None
        self._web_fs_dialog = None
        self.web_view = None
        self._web_host_layout = None
        self._resolve_worker = None
        self._thumb_worker = None
        self._meta_worker = None
        self._install_worker = None

        self._init_ui()
        if auto_resolve:
            if self._use_webengine:
                self._start_webengine_embed()
                self._start_meta_fetch()
            else:
                self._start_thumb_fetch()
                self.start_resolve()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        # ---- Üst Başlık ----
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        yt_badge = QLabel("YouTube")
        yt_badge.setStyleSheet(
            "background: #dc2626; color: #ffffff; border-radius: 5px; "
            "padding: 2px 7px; font-size: 11px; font-weight: 700;"
        )
        hdr.addWidget(yt_badge)

        self.title_lbl = QLabel(self.title)
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setMinimumWidth(0)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        hdr.addWidget(self.title_lbl, 1)

        self.sub_badge = QLabel("CC: —")
        self.sub_badge.setProperty("class", "badge")
        hdr.addWidget(self.sub_badge)

        self.quality_combo = QComboBox()
        for q in ("360p", "480p", "720p"):
            self.quality_combo.addItem(q, q)
        idx_q = self.quality_combo.findData(self._quality)
        self.quality_combo.setCurrentIndex(idx_q if idx_q >= 0 else 2)
        self.quality_combo.setFixedWidth(72)
        self.quality_combo.setToolTip(i18n.tr("chat.yt_quality_tip", "Video kalitesi (değiştirince akış yenilenir)"))
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        hdr.addWidget(self.quality_combo)

        self.fullscreen_btn = QPushButton(i18n.tr("chat.video_fullscreen", "Tam Ekran"))
        self.fullscreen_btn.setProperty("class", "mini-btn")
        self.fullscreen_btn.setIcon(load_svg_icon("ui_fullscreen.svg", "#cbd5e1", 13))
        self.fullscreen_btn.setToolTip(i18n.tr("chat.video_fullscreen_tip", "Tam ekran sinema modu (F veya çift tık)"))
        self.fullscreen_btn.clicked.connect(self.toggle_fullscreen)
        hdr.addWidget(self.fullscreen_btn)
        lay.addLayout(hdr)

        # ---- Resmi Gömülü YouTube HTML5 Oynatıcı (QtWebEngine) ----
        self._web_host = QWidget(self)
        self._web_host_layout = QVBoxLayout(self._web_host)
        self._web_host_layout.setContentsMargins(0, 0, 0, 0)
        self._web_host_layout.setSpacing(0)
        if self._use_webengine and HAS_WEBENGINE:
            self.web_view = QWebEngineView(self._web_host)
            page = _YouTubeEmbedPage(self.web_view)
            page.setBackgroundColor(QColor("#000000"))
            self.web_view.setPage(page)
            st = self.web_view.settings()
            st.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
            st.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
            st.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
            st.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, True)
            st.setAttribute(QWebEngineSettings.WebAttribute.FocusOnNavigationEnabled, False)
            page.fullScreenRequested.connect(self._on_web_fullscreen_requested)
            self.web_view.setMinimumHeight(340)
            self.web_view.setMaximumHeight(440)
            self.web_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self._web_host_layout.addWidget(self.web_view)
            self._web_host.setVisible(True)
        else:
            self._web_host.setVisible(False)
        lay.addWidget(self._web_host)

        # ---- Yükleme / Önizleme Afişi ----
        self.poster_lbl = QLabel(i18n.tr("chat.yt_loading_stream", "YouTube video akışı hazırlanıyor..."))
        self.poster_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.poster_lbl.setMinimumHeight(210)
        self.poster_lbl.setMaximumHeight(320)
        self.poster_lbl.setStyleSheet(
            "background: #0b1120; color: #cbd5e1; border-radius: 8px; font-size: 13px;"
        )
        self.poster_lbl.setVisible(not self._use_webengine)
        lay.addWidget(self.poster_lbl)

        # ---- Gömülü QtMultimedia Video Alanı (Yalnızca WebEngine yoksa) ----
        self.video_widget = None
        if HAS_VIDEO and not self._use_webengine:
            self.video_widget = QVideoWidget(self)
            self.video_widget.setMinimumHeight(240)
            self.video_widget.setMaximumHeight(380)
            self.video_widget.installEventFilter(self)
            self.video_widget.setVisible(False)
            lay.addWidget(self.video_widget)

            self._player = QMediaPlayer(self)
            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(self._volume_pct / 100.0)
            self._player.setAudioOutput(self._audio_out)
            self._player.setVideoOutput(self.video_widget)
            self._player.positionChanged.connect(self._on_pos)
            self._player.durationChanged.connect(self._on_dur)
            self._player.playbackStateChanged.connect(self._on_state)
            self._player.mediaStatusChanged.connect(self._on_media_status)
            self._player.errorOccurred.connect(self._on_media_error)

        # ---- Canlı Altyazı Bandı ----
        self.cc_lbl = QLabel("")
        self.cc_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cc_lbl.setWordWrap(True)
        self.cc_lbl.setMinimumHeight(38)
        self._apply_cc_style()
        self.cc_lbl.setVisible(False)
        lay.addWidget(self.cc_lbl)

        # ---- Durum & Eksik yt-dlp Tek-Tık Kurulum Bandı ----
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_lbl = QLabel(i18n.tr("chat.yt_resolving", "Akış ve altyazılar çözülüyor..."))
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        status_row.addWidget(self.status_lbl, 1)

        self.install_ytdlp_btn = QPushButton(i18n.tr("chat.yt_install_ytdlp", "yt-dlp Kur (~3 MB)"))
        self.install_ytdlp_btn.setProperty("class", "primary-btn")
        self.install_ytdlp_btn.setIcon(load_svg_icon("music_download.svg", "#ffffff", 13))
        self.install_ytdlp_btn.setVisible(False)
        self.install_ytdlp_btn.clicked.connect(self._install_ytdlp_and_retry)
        status_row.addWidget(self.install_ytdlp_btn)

        self.retry_btn = QPushButton(i18n.tr("chat.yt_retry", "Tekrar Dene"))
        self.retry_btn.setProperty("class", "mini-btn")
        self.retry_btn.setIcon(load_svg_icon("ui_refresh.svg", "#cbd5e1", 12))
        self.retry_btn.setVisible(False)
        self.retry_btn.clicked.connect(self.start_resolve)
        status_row.addWidget(self.retry_btn)
        lay.addLayout(status_row)

        # ---- Kontrol Satırı 1: -10s / Oynat / +10s / Seek / Zaman ----
        ctrl = QHBoxLayout()
        ctrl.setSpacing(5)
        self.skip_back_btn = QPushButton()
        self.skip_back_btn.setProperty("class", "mini-btn")
        self.skip_back_btn.setFixedSize(30, 28)
        self.skip_back_btn.setIcon(load_svg_icon("ui_rewind.svg", "#cbd5e1", 13))
        self.skip_back_btn.setToolTip(i18n.tr("chat.video_rewind_tip", "10 saniye geri sar (←)"))
        self.skip_back_btn.clicked.connect(lambda: self.skip_seconds(-10))
        ctrl.addWidget(self.skip_back_btn)

        self.play_btn = QPushButton()
        self.play_btn.setProperty("class", "primary-btn")
        self.play_btn.setFixedSize(34, 28)
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 14))
        self.play_btn.setToolTip(i18n.tr("chat.video_play_tip", "Oynat / Duraklat (Space)"))
        self.play_btn.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.play_btn)

        self.skip_fwd_btn = QPushButton()
        self.skip_fwd_btn.setProperty("class", "mini-btn")
        self.skip_fwd_btn.setFixedSize(30, 28)
        self.skip_fwd_btn.setIcon(load_svg_icon("ui_forward.svg", "#cbd5e1", 13))
        self.skip_fwd_btn.setToolTip(i18n.tr("chat.video_forward_tip", "10 saniye ileri sar (→)"))
        self.skip_fwd_btn.clicked.connect(lambda: self.skip_seconds(10))
        ctrl.addWidget(self.skip_fwd_btn)

        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek_slider.sliderReleased.connect(self._on_seek)
        ctrl.addWidget(self.seek_slider, 1)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setProperty("role", "model-meta")
        ctrl.addWidget(self.time_lbl)
        lay.addLayout(ctrl)

        # ---- Kontrol Satırı 2: Ses + Hız + CC + Özetle + MPV/Tarayıcı ----
        row2 = QHBoxLayout()
        row2.setSpacing(5)

        self.mute_btn = QPushButton()
        self.mute_btn.setProperty("class", "mini-btn")
        self.mute_btn.setFixedSize(28, 26)
        self.mute_btn.setIcon(load_svg_icon("music_volume.svg", "#cbd5e1", 13))
        self.mute_btn.setToolTip(i18n.tr("chat.video_mute_tip", "Sesi Kapat / Aç (M)"))
        self.mute_btn.clicked.connect(self.toggle_mute)
        row2.addWidget(self.mute_btn)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(self._volume_pct)
        self.vol_slider.setFixedWidth(74)
        self.vol_slider.valueChanged.connect(self.set_volume_percent)
        row2.addWidget(self.vol_slider)

        self.speed_combo = QComboBox()
        for r in _PLAYBACK_RATES:
            self.speed_combo.addItem(f"{r:g}×", r)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.setFixedWidth(58)
        self.speed_combo.currentIndexChanged.connect(
            lambda idx: self.set_playback_rate(self.speed_combo.itemData(idx) or 1.0)
        )
        row2.addWidget(self.speed_combo)

        self.cc_toggle_btn = QPushButton("CC")
        self.cc_toggle_btn.setProperty("class", "mini-btn")
        self.cc_toggle_btn.setCheckable(True)
        self.cc_toggle_btn.setChecked(True)
        self.cc_toggle_btn.setIcon(load_svg_icon("ui_subtitles.svg", "#38bdf8", 12))
        self.cc_toggle_btn.toggled.connect(self._on_cc_toggled)
        row2.addWidget(self.cc_toggle_btn)

        self.sync_lbl = QLabel("0.0s")
        self.sync_lbl.setProperty("role", "muted")
        self.sync_lbl.setVisible(False)
        row2.addWidget(self.sync_lbl)

        self.summarize_btn = QPushButton(i18n.tr("chat.yt_summarize", "Özetle"))
        self.summarize_btn.setProperty("class", "mini-btn")
        self.summarize_btn.setIcon(load_svg_icon("ui_subtitles.svg", "#fbbf24", 12))
        self.summarize_btn.clicked.connect(lambda: self.summarize_requested.emit(self.url, self.title))
        row2.addWidget(self.summarize_btn)

        row2.addStretch()

        self.mpv_btn = QPushButton("MPV")
        self.mpv_btn.setProperty("class", "mini-btn")
        self.mpv_btn.setIcon(load_svg_icon("music_play.svg", "#cbd5e1", 11))
        self.mpv_btn.setVisible(bool(shutil.which("mpv")))
        self.mpv_btn.clicked.connect(self._open_in_mpv)
        row2.addWidget(self.mpv_btn)

        self.browser_btn = QPushButton(i18n.tr("chat.yt_open_browser", "YouTube"))
        self.browser_btn.setProperty("class", "mini-btn")
        self.browser_btn.setIcon(load_svg_icon("video_external.svg", "#cbd5e1", 12))
        self.browser_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.url)))
        row2.addWidget(self.browser_btn)
        lay.addLayout(row2)

        # WebEngine resmi YouTube oynatıcısı kendi kontrollerini içerdiği için mükerrer çubukları gizle
        if self._use_webengine:
            self.sub_badge.setVisible(False)
            self.quality_combo.setVisible(False)
            for w_hide in (
                self.skip_back_btn,
                self.play_btn,
                self.skip_fwd_btn,
                self.seek_slider,
                self.time_lbl,
                self.mute_btn,
                self.vol_slider,
                self.speed_combo,
                self.cc_toggle_btn,
            ):
                w_hide.setVisible(False)
            self.status_lbl.setText(
                i18n.pick("✓ Resmi YouTube oynatıcısı (sohbet içi)", "✓ Official YouTube player (embedded)")
            )

        self.destroyed.connect(self._cleanup_workers)

    # ---- Resmi YouTube Gömülü Oynatıcı (QtWebEngine) Yardımcıları ----
    def _start_webengine_embed(self):
        if not self.web_view:
            return
        self._embed_url = build_youtube_embed_url(self.url, lang=self.target_lang, autoplay=self._autoplay)
        if self._embed_url:
            self.web_view.setUrl(QUrl(self._embed_url))

    def _start_meta_fetch(self):
        w = _YouTubeMetaWorker(self.url)
        self._meta_worker = w
        _ACTIVE_YT_WORKERS.add(w)
        w.loaded.connect(self._on_meta_loaded)
        w.finished.connect(lambda wk=w: (_ACTIVE_YT_WORKERS.discard(wk), wk.deleteLater()))
        w.start()

    @pyqtSlot(dict)
    def _on_meta_loaded(self, meta: dict):
        if not isinstance(meta, dict):
            return
        t = str(meta.get("title") or "").strip()
        ch = str(meta.get("channel") or "").strip()
        if t:
            self.title = t
            self.video_path = t
            self.title_lbl.setText(f"{t}  •  {ch}" if ch else t)

    def _on_web_fullscreen_requested(self, request):
        try:
            request.accept()
            if request.toggleOn():
                self._enter_web_fullscreen()
            else:
                self._exit_web_fullscreen()
        except Exception:
            pass

    def _enter_web_fullscreen(self):
        if not self.web_view or self._web_fs_dialog is not None:
            return
        self._web_host_layout.removeWidget(self.web_view)
        self.web_view.setMinimumHeight(0)
        self.web_view.setMaximumHeight(16777215)
        dlg = _WebFullscreenDialog(self.web_view, parent=self.window())
        self._web_fs_dialog = dlg
        dlg.exited.connect(self._exit_web_fullscreen)
        dlg.showFullScreen()

    def _exit_web_fullscreen(self):
        dlg = self._web_fs_dialog
        if dlg is None:
            return
        self._web_fs_dialog = None
        if self.web_view is not None and self._web_host_layout is not None:
            self.web_view.setMinimumHeight(340)
            self.web_view.setMaximumHeight(440)
            self._web_host_layout.addWidget(self.web_view)
        try:
            if dlg.isVisible():
                dlg.close()
        except RuntimeError:
            pass

    # ---- Arka Plan Akış & Küçük Resim Çözümleme ----
    def _start_thumb_fetch(self):
        if not self.thumbnail_url:
            return
        w = _YouTubeThumbWorker(self.thumbnail_url)
        self._thumb_worker = w
        _ACTIVE_YT_WORKERS.add(w)
        w.loaded.connect(self._on_thumb_loaded)
        w.finished.connect(lambda wk=w: (_ACTIVE_YT_WORKERS.discard(wk), wk.deleteLater()))
        w.start()

    @pyqtSlot(bytes)
    def _on_thumb_loaded(self, data: bytes):
        pix = QPixmap()
        if pix.loadFromData(data):
            self.poster_lbl.setPixmap(
                pix.scaled(520, 280, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )

    def start_resolve(self):
        self.install_ytdlp_btn.setVisible(False)
        self.retry_btn.setVisible(False)
        self.status_lbl.setText(i18n.tr("chat.yt_resolving", "Akış ve altyazılar çözülüyor..."))
        w = _YouTubeResolveWorker(self.url, target_lang=self.target_lang, quality=self._quality)
        self._resolve_worker = w
        _ACTIVE_YT_WORKERS.add(w)
        w.resolved.connect(self._on_resolved)
        w.finished.connect(lambda wk=w: (_ACTIVE_YT_WORKERS.discard(wk), wk.deleteLater()))
        w.start()

    @pyqtSlot(dict)
    def _on_resolved(self, res: dict):
        if not isinstance(res, dict) or not res.get("ok"):
            err = (res or {}).get("error") or i18n.pick("YouTube akışı alınamadı.", "Could not resolve YouTube stream.")
            self.status_lbl.setText(f"⚠ {err}")
            if (res or {}).get("missing_ytdlp") or (res or {}).get("stale_ytdlp"):
                self.install_ytdlp_btn.setText(
                    i18n.pick("yt-dlp Güncelle (~3 MB)", "Update yt-dlp (~3 MB)")
                    if (res or {}).get("stale_ytdlp")
                    else i18n.tr("chat.yt_install_ytdlp", "yt-dlp Kur (~3 MB)")
                )
                self.install_ytdlp_btn.setVisible(True)
            else:
                self.retry_btn.setVisible(True)
            return

        if res.get("title"):
            self.title = str(res["title"])
            self.video_path = self.title
            ch = str(res.get("channel") or "").strip()
            self.title_lbl.setText(f"{self.title}  •  {ch}" if ch else self.title)

        self._stream_url = str(res.get("playback_url") or res.get("stream_url") or "")
        sub_p = str(res.get("subtitle_path") or "")
        if sub_p and os.path.isfile(sub_p):
            self._subtitle_path = sub_p
            self._cues = parse_srt_cues(sub_p)
            sl = str(res.get("subtitle_lang") or self.target_lang).upper()
            self.sub_badge.setText(f"CC: {sl}")
            self.cc_lbl.setVisible(self._cc_enabled and bool(self._cues))
        else:
            self.sub_badge.setText("CC: —")

        h_px = int(res.get("height") or 0)
        q_info = f"{h_px}p • " if h_px else ""
        self.status_lbl.setText(
            i18n.pick(
                f"✓ Reklamsız akış hazır ({q_info}sohbet içi oynatıcı)",
                f"✓ Ad-free stream ready ({q_info}inline player)",
            )
        )

        if HAS_VIDEO and self._player and self.video_widget and self._stream_url:
            self._player.setSource(QUrl(self._stream_url))
            if self._autoplay:
                self._player.play()
        else:
            self.status_lbl.setText(
                i18n.pick("QtMultimedia çıkışı yok — tarayıcıda veya MPV'de açabilirsiniz.", "QtMultimedia unavailable — open in browser or MPV.")
            )

    def _on_media_status(self, status):
        if not HAS_VIDEO or self.video_widget is None:
            return
        ready_states = (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
        )
        if status in ready_states:
            self.poster_lbl.setVisible(False)
            self.video_widget.setVisible(True)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.video_widget.setVisible(False)
            self.poster_lbl.setVisible(True)

    def _install_ytdlp_and_retry(self):
        self.install_ytdlp_btn.setEnabled(False)
        self.status_lbl.setText(i18n.tr("chat.yt_installing_ytdlp", "yt-dlp indiriliyor (~3 MB)..."))
        w = _YtDlpInstallWorker(force_update=True)
        self._install_worker = w
        _ACTIVE_YT_WORKERS.add(w)
        w.finished_install.connect(self._on_ytdlp_installed)
        w.finished.connect(lambda wk=w: (_ACTIVE_YT_WORKERS.discard(wk), wk.deleteLater()))
        w.start()

    @pyqtSlot(dict)
    def _on_ytdlp_installed(self, res: dict):
        self.install_ytdlp_btn.setEnabled(True)
        if res.get("ok"):
            self.install_ytdlp_btn.setVisible(False)
            self.start_resolve()
        else:
            self.status_lbl.setText(f"⚠ yt-dlp: {res.get('error', '?')}")

    def _on_quality_changed(self, idx: int):
        new_q = str(self.quality_combo.itemData(idx) or "720p")
        if new_q == self._quality:
            return
        self._quality = new_q
        if self._stream_url:
            self.stop_media()
            self.start_resolve()

    def _on_media_error(self, _err, err_str: str):
        if self.video_widget is not None:
            self.video_widget.setVisible(False)
        self.poster_lbl.setVisible(True)
        msg = err_str or i18n.pick("Video akışı oynatılamadı.", "Failed to play video stream.")
        self.status_lbl.setText(f"⚠ {msg}")
        self.retry_btn.setVisible(True)

    # ---- Oynatma, Altyazı ve Tam Ekran Kontrolleri ----
    def _apply_cc_style(self):
        self.cc_lbl.setStyleSheet(
            f"background: rgba(5, 8, 16, 0.85); color: #fef08a; font-size: {self._cc_font_size}px; "
            f"font-weight: 700; padding: 6px 10px; border-radius: 6px;"
        )

    def _toggle_play(self):
        if not self._player:
            QDesktopServices.openUrl(QUrl(self.url))
            return
        if not self._stream_url:
            self.start_resolve()
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def skip_seconds(self, delta_sec: int):
        if not self._player:
            return
        cur = self._player.position()
        target = max(0, cur + int(delta_sec * 1000))
        if self._duration_ms > 0:
            target = min(self._duration_ms, target)
        self._player.setPosition(target)

    def set_volume_percent(self, val: int):
        v = max(0, min(100, int(val)))
        self._volume_pct = v
        if self._audio_out:
            self._audio_out.setVolume(0.0 if self._muted else (v / 100.0))
        self.vol_slider.blockSignals(True)
        self.vol_slider.setValue(v)
        self.vol_slider.blockSignals(False)
        if self._fs_dialog is not None:
            self._fs_dialog.vol_slider.blockSignals(True)
            self._fs_dialog.vol_slider.setValue(v)
            self._fs_dialog.vol_slider.blockSignals(False)

    def toggle_mute(self):
        self._muted = not self._muted
        if self._audio_out:
            self._audio_out.setVolume(0.0 if self._muted else (self._volume_pct / 100.0))
        ico = load_svg_icon("music_mute.svg" if self._muted else "music_volume.svg", "#cbd5e1", 13)
        self.mute_btn.setIcon(ico)
        if self._fs_dialog is not None:
            self._fs_dialog.btn_mute.setIcon(
                load_svg_icon("music_mute.svg" if self._muted else "music_volume.svg", "#f8fafc", 14)
            )

    def set_playback_rate(self, rate: float):
        r = float(rate or 1.0)
        self._playback_rate = r
        if self._player:
            self._player.setPlaybackRate(r)

    def adjust_subtitle_offset(self, delta_ms: int):
        self._sub_offset_ms += int(delta_ms)
        txt = f"{self._sub_offset_ms / 1000.0:+.1f}s"
        self.sync_lbl.setText(txt)
        if self._fs_dialog is not None:
            self._fs_dialog.sync_lbl.setText(txt)

    def adjust_cc_font_size(self, delta_px: int):
        self._cc_font_size = max(11, min(28, self._cc_font_size + int(delta_px)))
        self._apply_cc_style()
        if self._fs_dialog is not None:
            self._fs_dialog.apply_cc_font_size(self._cc_font_size + 6)

    def _on_cc_toggled(self, checked: bool):
        self._cc_enabled = bool(checked)
        self.cc_lbl.setVisible(self._cc_enabled and bool(self._cues))
        if self._fs_dialog is not None:
            self._fs_dialog.fs_cc_lbl.setVisible(self._cc_enabled and bool(self._cues))

    def _on_seek(self):
        self._seeking = False
        if self._player and self._duration_ms > 0:
            self._player.setPosition(int((self.seek_slider.value() / 1000.0) * self._duration_ms))

    def _on_dur(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))
        self._update_time_lbl(self._player.position() if self._player else 0)

    def _on_pos(self, pos_ms: int):
        self._update_time_lbl(pos_ms)
        if not self._seeking and self._duration_ms > 0:
            val = int((pos_ms / self._duration_ms) * 1000)
            self.seek_slider.setValue(val)
            if self._fs_dialog is not None and not self._fs_dialog._seeking:
                self._fs_dialog.seek_slider.setValue(val)
        if self._cc_enabled and self._cues:
            txt = lookup_cue_at(self._cues, max(0, pos_ms + self._sub_offset_ms))
            self.cc_lbl.setText(txt)
            if self._fs_dialog is not None:
                self._fs_dialog.fs_cc_lbl.setText(txt)

    def _update_time_lbl(self, pos_ms: int):
        t = f"{_fmt_hms(pos_ms)} / {_fmt_hms(self._duration_ms)}"
        self.time_lbl.setText(t)
        if self._fs_dialog is not None:
            self._fs_dialog.time_lbl.setText(t)

    def _on_state(self, st):
        playing = st == QMediaPlayer.PlaybackState.PlayingState
        ico = load_svg_icon("music_pause.svg" if playing else "music_play.svg", "#ffffff", 14)
        self.play_btn.setIcon(ico)
        if self._fs_dialog is not None:
            self._fs_dialog.btn_play.setIcon(
                load_svg_icon("music_pause.svg" if playing else "music_play.svg", "#f8fafc", 14)
            )

    def toggle_fullscreen(self):
        if self._use_webengine and self.web_view is not None:
            if self._web_fs_dialog is not None:
                self._exit_web_fullscreen()
            else:
                self._enter_web_fullscreen()
            return
        if self._fs_dialog is not None:
            self._fs_dialog.close()
            return
        if not HAS_VIDEO or not self._player or not self._stream_url:
            return
        dlg = _FullscreenVideoDialog(self, parent=self.window())
        self._fs_dialog = dlg
        self._player.setVideoOutput(dlg.fs_video_widget)
        dlg.exited.connect(self._on_fullscreen_exited)
        dlg.showFullScreen()

    def _on_fullscreen_exited(self):
        self._fs_dialog = None
        if self._player and self.video_widget:
            self._player.setVideoOutput(self.video_widget)

    def eventFilter(self, obj, event):
        if obj is self.video_widget and event.type() == QEvent.Type.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        k = event.key()
        if k == Qt.Key.Key_Space:
            self._toggle_play()
            return
        if k == Qt.Key.Key_F:
            self.toggle_fullscreen()
            return
        if k == Qt.Key.Key_Left:
            self.skip_seconds(-10)
            return
        if k == Qt.Key.Key_Right:
            self.skip_seconds(10)
            return
        super().keyPressEvent(event)

    def _open_in_mpv(self):
        mpv = shutil.which("mpv")
        if mpv:
            self.stop_media()
            subprocess.Popen([mpv, self.url], start_new_session=True)

    def stop_media(self):
        if self._web_fs_dialog is not None:
            self._exit_web_fullscreen()
        if self.web_view is not None:
            try:
                self.web_view.setUrl(QUrl("about:blank"))
            except Exception:
                pass
        if self._fs_dialog is not None:
            self._fs_dialog.close()
        if self._player:
            try:
                self._player.stop()
            except Exception:
                pass

    def _cleanup_workers(self):
        for w in (self._resolve_worker, self._thumb_worker, self._meta_worker, self._install_worker):
            if w is not None:
                try:
                    w.requestInterruption()
                except Exception:
                    pass
