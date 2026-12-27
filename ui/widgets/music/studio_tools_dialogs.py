"""
Linux AI Studio — Müzik Studio İleri Prodüksiyon Diyalogları:
  1. SeamlessLoopAndMixDialog: Kusursuz Döngü (Seamless Loop) & DJ Crossfade Mixtape Birleştirici
  2. MusicVideoExportDialog  : AI Albüm Kapağı, Meta Veriye Kapak Gömme & 16:9 / 9:16 Visualizer MP4 Klip
"""
import os
import subprocess
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import i18n
from core.music.audio_utils import extract_waveform_and_duration, get_music_output_dir
from core.music.studio_tools import (
    create_seamless_loop_wav,
    embed_cover_art_metadata,
    merge_tracks_crossfade_wav,
    render_music_visualizer_video,
)
from ui.widgets.music.icons import fmt_mmss, load_svg_icon


class _LoopWorker(QThread):
    done = pyqtSignal(bool, str, dict)

    def __init__(self, track: dict, dst_path: str, params: dict, parent=None):
        super().__init__(parent)
        self.track = dict(track)
        self.dst_path = dst_path
        self.params = dict(params)

    def run(self):
        ok, msg = create_seamless_loop_wav(self.track["path"], self.dst_path, **self.params)
        if not ok:
            self.done.emit(False, msg, {})
            return
        peaks, dur = extract_waveform_and_duration(self.dst_path)
        rec = dict(self.track)
        rec["id"] = f"loop_{int(time.time() * 1000)}"
        rec["title"] = f"{self.track.get('title', 'Parça')} (Loop)"
        rec["path"] = os.path.abspath(self.dst_path)
        rec["peaks"] = peaks
        rec["duration_sec"] = dur
        rec["created"] = int(time.time())
        self.done.emit(True, msg, rec)


class _MixtapeWorker(QThread):
    done = pyqtSignal(bool, str, dict)

    def __init__(self, tracks: list, dst_path: str, crossfade_sec: float, title: str, parent=None):
        super().__init__(parent)
        self.tracks = list(tracks)
        self.dst_path = dst_path
        self.crossfade_sec = float(crossfade_sec)
        self.title = title

    def run(self):
        paths = [t["path"] for t in self.tracks if t.get("path")]
        ok, msg = merge_tracks_crossfade_wav(paths, self.dst_path, crossfade_sec=self.crossfade_sec)
        if not ok:
            self.done.emit(False, msg, {})
            return
        peaks, dur = extract_waveform_and_duration(self.dst_path)
        rec = {
            "id": f"mix_{int(time.time() * 1000)}",
            "title": self.title or "DJ Crossfade Mixtape",
            "path": os.path.abspath(self.dst_path),
            "prompt": " + ".join(t.get("title", "") for t in self.tracks)[:260],
            "lyrics": "",
            "model_name": "DJ Crossfade Mix",
            "peaks": peaks,
            "duration_sec": dur,
            "created": int(time.time()),
        }
        self.done.emit(True, msg, rec)


class SeamlessLoopAndMixDialog(QDialog):
    """2 Sekmeli: (1) Kusursuz Döngü & Fade-In/Out, (2) DJ Crossfade Mixtape Parça Birleştirici."""
    track_created = pyqtSignal(dict)

    def __init__(self, active_track: dict = None, all_tracks: list = None, ab_bounds_sec: tuple = None, initial_tab: int = 0, parent=None):
        super().__init__(parent)
        self.active_track = dict(active_track) if active_track else None
        self.all_tracks = list(all_tracks or [])
        self.ab_bounds_sec = ab_bounds_sec
        self._worker = None

        self.setWindowTitle(i18n.tr("music.loop_mix_title", "Kusursuz Döngü (Loop) & DJ Mixtape Stüdyosu"))
        self.resize(560, 460)
        self._init_ui(initial_tab=initial_tab)

    def _init_ui(self, initial_tab: int = 0):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setProperty("class", "drawer-tabs")

        # ---- Sekme 1: Kusursuz Döngü ----
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setSpacing(8)

        dur = max(1.0, float((self.active_track or {}).get("duration_sec") or 30.0))
        t_name = (self.active_track or {}).get("title") or i18n.pick("Seçili parça yok", "No track selected")
        lbl1 = QLabel(f"{i18n.pick('Kaynak Parça:', 'Source Track:')} {t_name} ({fmt_mmss(dur)})")
        lbl1.setProperty("role", "section-title")
        lbl1.setWordWrap(True)
        l1.addWidget(lbl1)

        desc1 = QLabel(i18n.pick(
            "Seçilen aralığın son kısmını başına eşit-güç crossfade ile yedirerek başa sardığında hiç çıtırtı/kesinti yapmayan kusursuz döngü üretir.",
            "Blends the tail into the start with an equal-power crossfade so the track loops seamlessly with zero clicks.",
        ))
        desc1.setProperty("role", "muted")
        desc1.setWordWrap(True)
        l1.addWidget(desc1)

        g1 = QGridLayout()
        init_s = float(self.ab_bounds_sec[0]) if self.ab_bounds_sec else 0.0
        init_e = float(self.ab_bounds_sec[1]) if self.ab_bounds_sec else dur

        self.lp_start = QDoubleSpinBox(); self.lp_start.setRange(0.0, max(0.0, dur - 0.5)); self.lp_start.setDecimals(1); self.lp_start.setSuffix(" s"); self.lp_start.setValue(init_s)
        self.lp_end = QDoubleSpinBox(); self.lp_end.setRange(0.5, max(1.0, dur)); self.lp_end.setDecimals(1); self.lp_end.setSuffix(" s"); self.lp_end.setValue(min(dur, init_e))
        self.lp_cf = QDoubleSpinBox(); self.lp_cf.setRange(0.0, 10.0); self.lp_cf.setSingleStep(0.5); self.lp_cf.setSuffix(" s"); self.lp_cf.setValue(1.5)
        self.lp_fi = QDoubleSpinBox(); self.lp_fi.setRange(0.0, 10.0); self.lp_fi.setSingleStep(0.5); self.lp_fi.setSuffix(" s"); self.lp_fi.setValue(0.0)
        self.lp_fo = QDoubleSpinBox(); self.lp_fo.setRange(0.0, 10.0); self.lp_fo.setSingleStep(0.5); self.lp_fo.setSuffix(" s"); self.lp_fo.setValue(0.0)

        g1.addWidget(QLabel(i18n.pick("Başlangıç:", "Start:")), 0, 0); g1.addWidget(self.lp_start, 0, 1)
        g1.addWidget(QLabel(i18n.pick("Bitiş:", "End:")), 0, 2); g1.addWidget(self.lp_end, 0, 3)
        g1.addWidget(QLabel(i18n.pick("Döngü Crossfade:", "Loop Crossfade:")), 1, 0); g1.addWidget(self.lp_cf, 1, 1)
        g1.addWidget(QLabel("Fade-In:"), 2, 0); g1.addWidget(self.lp_fi, 2, 1)
        g1.addWidget(QLabel("Fade-Out:"), 2, 2); g1.addWidget(self.lp_fo, 2, 3)
        l1.addLayout(g1)
        l1.addStretch()

        self.btn_create_loop = QPushButton(i18n.tr("music.btn_create_loop", "Kusursuz Loop WAV Oluştur"))
        self.btn_create_loop.setProperty("class", "primary-btn")
        self.btn_create_loop.setIcon(load_svg_icon("music_loop.svg", "#ffffff", 14))
        self.btn_create_loop.setEnabled(bool(self.active_track and os.path.isfile(self.active_track.get("path", ""))))
        self.btn_create_loop.clicked.connect(self._run_loop)
        l1.addWidget(self.btn_create_loop)
        self.tabs.addTab(t1, i18n.tr("music.tab_seamless_loop", "Kusursuz Döngü (Loop)"))

        # ---- Sekme 2: DJ Crossfade Mixtape ----
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setSpacing(8)

        lbl2 = QLabel(i18n.pick("Birleştirilecek Parçaları Seçin (En az 2 parça):", "Select Tracks to Merge (At least 2):"))
        lbl2.setProperty("role", "section-title")
        l2.addWidget(lbl2)

        self.mix_list = QListWidget()
        for tr in self.all_tracks:
            if not tr.get("path") or not os.path.isfile(tr["path"]):
                continue
            it = QListWidgetItem(f"{tr.get('title', 'Parça')}  ({fmt_mmss(float(tr.get('duration_sec') or 0))})")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, tr)
            self.mix_list.addItem(it)
        l2.addWidget(self.mix_list, 1)

        m_row = QHBoxLayout()
        m_row.addWidget(QLabel(i18n.pick("Set Adı:", "Mix Title:")))
        self.mix_title_edit = QLineEdit(i18n.pick("DJ Crossfade Set", "DJ Crossfade Set"))
        m_row.addWidget(self.mix_title_edit, 1)
        m_row.addWidget(QLabel("Crossfade:"))
        self.mix_cf_spin = QDoubleSpinBox(); self.mix_cf_spin.setRange(0.5, 12.0); self.mix_cf_spin.setSingleStep(0.5); self.mix_cf_spin.setSuffix(" s"); self.mix_cf_spin.setValue(4.0)
        m_row.addWidget(self.mix_cf_spin)
        l2.addLayout(m_row)

        self.btn_merge_mix = QPushButton(i18n.tr("music.btn_merge_mix", "Crossfade ile Birleştir ve Kütüphaneye Ekle"))
        self.btn_merge_mix.setProperty("class", "primary-btn")
        self.btn_merge_mix.setIcon(load_svg_icon("music_stems.svg", "#ffffff", 14))
        self.btn_merge_mix.clicked.connect(self._run_merge)
        l2.addWidget(self.btn_merge_mix)
        self.tabs.addTab(t2, i18n.tr("music.tab_dj_mix", "DJ Crossfade Mixtape"))

        if initial_tab in (0, 1):
            self.tabs.setCurrentIndex(initial_tab)
        root.addWidget(self.tabs, 1)

        self.status_lbl = QLabel("")
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        foot = QHBoxLayout()
        foot.addStretch()
        b_cls = QPushButton(i18n.pick("Kapat", "Close"))
        b_cls.clicked.connect(self.reject)
        foot.addWidget(b_cls)
        root.addLayout(foot)

    def _run_loop(self):
        if not self.active_track:
            return
        stem = Path(self.active_track["path"]).stem
        dst = str(get_music_output_dir() / f"{stem}_loop_{int(time.time())}.wav")
        params = {
            "start_sec": self.lp_start.value(),
            "end_sec": self.lp_end.value(),
            "crossfade_sec": self.lp_cf.value(),
            "fade_in_sec": self.lp_fi.value(),
            "fade_out_sec": self.lp_fo.value(),
        }
        self.btn_create_loop.setEnabled(False)
        self.status_lbl.setText(i18n.pick("⏳ Kusursuz döngü hesaplanıyor...", "⏳ Rendering seamless loop..."))
        self._worker = _LoopWorker(self.active_track, dst, params, parent=self)
        self._worker.done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    def _run_merge(self):
        picked = []
        for i in range(self.mix_list.count()):
            it = self.mix_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                picked.append(it.data(Qt.ItemDataRole.UserRole))
        if len(picked) < 2:
            QMessageBox.information(self, "DJ Mixtape", i18n.pick("Lütfen en az 2 parça işaretleyin.", "Please check at least 2 tracks."))
            return
        dst = str(get_music_output_dir() / f"dj_mixtape_{int(time.time())}.wav")
        self.btn_merge_mix.setEnabled(False)
        self.status_lbl.setText(i18n.pick("⏳ Parçalar DJ crossfade ile birleştiriliyor...", "⏳ Merging tracks with DJ crossfade..."))
        self._worker = _MixtapeWorker(picked, dst, self.mix_cf_spin.value(), self.mix_title_edit.text().strip(), parent=self)
        self._worker.done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(bool, str, dict)
    def _on_done(self, ok: bool, msg: str, rec: dict):
        self.btn_create_loop.setEnabled(bool(self.active_track))
        self.btn_merge_mix.setEnabled(True)
        if not ok:
            self.status_lbl.setText(f"⚠ {msg}")
            QMessageBox.warning(self, "Müzik Studio", msg)
            return
        self.track_created.emit(rec)
        self.accept()


class _VideoExportWorker(QThread):
    progress = pyqtSignal(int, str)
    done = pyqtSignal(bool, str, str)

    def __init__(self, kwargs: dict, parent=None):
        super().__init__(parent)
        self._kw = dict(kwargs)

    def run(self):
        ok, msg = render_music_visualizer_video(
            progress_cb=lambda p, m: self.progress.emit(p, m),
            **self._kw,
        )
        self.done.emit(ok, msg, self._kw.get("dst_mp4", ""))


class MusicVideoExportDialog(QDialog):
    """Albüm Kapağı (Yerel / Görsel Studio AI) + Ses Meta Verisine Gömme + 16:9 / 9:16 Visualizer MP4 Klip."""
    generate_ai_cover_requested = pyqtSignal(str, dict)  # (prompt, track)

    def __init__(self, track: dict, parent=None):
        super().__init__(parent)
        self.track = dict(track)
        self._cover_path = ""
        self._worker = None
        self.setWindowTitle(i18n.tr("music.video_export_title", "Albüm Kapağı & Müzik Klibi (Visualizer MP4)"))
        self.resize(560, 490)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        t_lbl = QLabel(f"{self.track.get('title', 'Parça')}  ({fmt_mmss(float(self.track.get('duration_sec') or 0))})")
        t_lbl.setProperty("role", "section-title")
        t_lbl.setWordWrap(True)
        root.addWidget(t_lbl)

        # Kapak önizleme & seçim satırı
        cov_box = QFrame()
        cov_box.setProperty("class", "settings-group")
        cl = QHBoxLayout(cov_box)
        cl.setSpacing(10)

        self.cover_preview = QLabel(i18n.pick("Otomatik\nStüdyo Kapağı", "Auto\nStudio Cover"))
        self.cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_preview.setFixedSize(128, 128)
        self.cover_preview.setStyleSheet("background: #0f172a; border: 1px solid #334155; border-radius: 8px; color: #94a3b8;")
        cl.addWidget(self.cover_preview)

        cov_btns = QVBoxLayout()
        cov_btns.setSpacing(6)
        b_pick = QPushButton(i18n.pick("Kapak Görseli Seç (PNG/JPG)", "Choose Cover Image (PNG/JPG)"))
        b_pick.setProperty("class", "mini-btn")
        b_pick.setIcon(load_svg_icon("photo.svg", "#38bdf8", 14))
        b_pick.clicked.connect(self._pick_cover)

        b_ai_cov = QPushButton(i18n.tr("music.btn_ai_cover", "Görsel Studio'da AI Kapak Üret"))
        b_ai_cov.setProperty("class", "mini-btn")
        b_ai_cov.setIcon(load_svg_icon("music_sparkles.svg", "#f59e0b", 14))
        b_ai_cov.clicked.connect(self._request_ai_cover)

        self.b_embed_cov = QPushButton(i18n.tr("music.btn_embed_cover", "Kapağı Ses Dosyasına Göm (ID3/FLAC)"))
        self.b_embed_cov.setProperty("class", "mini-btn")
        self.b_embed_cov.setIcon(load_svg_icon("music_download.svg", "#3fb950", 14))
        self.b_embed_cov.setEnabled(False)
        self.b_embed_cov.clicked.connect(self._embed_cover)

        for b in (b_pick, b_ai_cov, self.b_embed_cov):
            cov_btns.addWidget(b)
        cov_btns.addStretch()
        cl.addLayout(cov_btns, 1)
        root.addWidget(cov_box)

        # Video ayarları
        form = QGridLayout()
        form.setSpacing(8)
        self.title_edit = QLineEdit(str(self.track.get("title") or "Linux AI Studio"))
        self.artist_edit = QLineEdit(f"Linux AI Studio ({self.track.get('model_name', 'AI Music')})")

        self.aspect_combo = QComboBox()
        self.aspect_combo.addItem(i18n.pick("16:9 Yatay — YouTube HD (1280×720)", "16:9 Landscape — YouTube HD (1280×720)"), "16:9")
        self.aspect_combo.addItem(i18n.pick("9:16 Dikey — Shorts / Reels (720×1280)", "9:16 Vertical — Shorts / Reels (720×1280)"), "9:16")

        self.style_combo = QComboBox()
        self.style_combo.addItem(i18n.pick("Canlı Ses Dalgası (Waveform)", "Live Audio Waveform"), "waves")
        self.style_combo.addItem(i18n.pick("Frekans Spektrum Çubukları (FFT Bars)", "Frequency Spectrum Bars"), "bars")

        form.addWidget(QLabel(i18n.pick("Parça Başlığı:", "Track Title:")), 0, 0); form.addWidget(self.title_edit, 0, 1)
        form.addWidget(QLabel(i18n.pick("Sanatçı / Alt Başlık:", "Artist / Subtitle:")), 1, 0); form.addWidget(self.artist_edit, 1, 1)
        form.addWidget(QLabel(i18n.pick("Video Oranı:", "Aspect Ratio:")), 2, 0); form.addWidget(self.aspect_combo, 2, 1)
        form.addWidget(QLabel(i18n.pick("Görselleştirici:", "Visualizer Style:")), 3, 0); form.addWidget(self.style_combo, 3, 1)
        root.addLayout(form)

        self.pbar = QProgressBar()
        self.pbar.setProperty("class", "load-progress-bar")
        self.pbar.setRange(0, 100)
        self.pbar.setVisible(False)
        root.addWidget(self.pbar)

        self.status_lbl = QLabel(i18n.pick("Kapak seçmezseniz parça adına özel karanlık stüdyo kapağı otomatik üretilir.", "If no cover is chosen, a dark studio cover is automatically generated."))
        self.status_lbl.setProperty("role", "model-meta")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        foot = QHBoxLayout()
        foot.addStretch()
        b_cls = QPushButton(i18n.pick("Kapat", "Close"))
        b_cls.clicked.connect(self.reject)
        self.export_btn = QPushButton(i18n.tr("music.btn_render_mp4", "MP4 Klip Oluştur"))
        self.export_btn.setProperty("class", "primary-btn")
        self.export_btn.setIcon(load_svg_icon("video.svg", "#ffffff", 14))
        self.export_btn.clicked.connect(self._start_export)
        foot.addWidget(b_cls)
        foot.addWidget(self.export_btn)
        root.addLayout(foot)

    def _pick_cover(self):
        fp, _ = QFileDialog.getOpenFileName(
            self,
            i18n.pick("Albüm Kapağı Seç", "Select Album Cover"),
            os.path.expanduser("~"),
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if fp and os.path.isfile(fp):
            self._cover_path = fp
            pix = QPixmap(fp)
            if not pix.isNull():
                self.cover_preview.setPixmap(pix.scaled(124, 124, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.b_embed_cov.setEnabled(True)

    def _request_ai_cover(self):
        style_hint = str(self.track.get("prompt") or self.track.get("title") or "electronic music").strip()[:180]
        prompt = f"minimalist cinematic square album cover art for music track '{self.title_edit.text().strip()}', mood: {style_hint}, ultra detailed digital art, atmospheric lighting, no text"
        self.generate_ai_cover_requested.emit(prompt, self.track)
        self.accept()

    def _embed_cover(self):
        if not self._cover_path:
            return
        ok, msg = embed_cover_art_metadata(
            self.track.get("path", ""),
            self._cover_path,
            title=self.title_edit.text().strip(),
            artist=self.artist_edit.text().strip(),
        )
        self.status_lbl.setText(("✓ " if ok else "⚠ ") + msg)
        if ok:
            QMessageBox.information(self, i18n.pick("Albüm Kapağı", "Album Cover"), msg)

    def _start_export(self):
        stem = Path(self.track.get("path", "track")).stem
        dst, _ = QFileDialog.getSaveFileName(
            self,
            i18n.pick("MP4 Müzik Klibini Kaydet", "Save MP4 Music Video"),
            str(get_music_output_dir() / f"{stem}_clip.mp4"),
            "MP4 Video (*.mp4)",
        )
        if not dst:
            return
        if not dst.lower().endswith(".mp4"):
            dst += ".mp4"
        self.export_btn.setEnabled(False)
        self.pbar.setVisible(True)
        self.pbar.setValue(10)
        kw = {
            "audio_path": self.track.get("path", ""),
            "dst_mp4": dst,
            "title": self.title_edit.text().strip(),
            "artist": self.artist_edit.text().strip(),
            "cover_image_path": self._cover_path,
            "aspect": self.aspect_combo.currentData() or "16:9",
            "style": self.style_combo.currentData() or "waves",
        }
        self._worker = _VideoExportWorker(kw, parent=self)
        self._worker.progress.connect(lambda p, m: (self.pbar.setValue(p), self.status_lbl.setText(m)), Qt.ConnectionType.QueuedConnection)
        self._worker.done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(bool, str, str)
    def _on_done(self, ok: bool, msg: str, out_mp4: str):
        self.export_btn.setEnabled(True)
        self.pbar.setVisible(False)
        self.status_lbl.setText(("✓ " if ok else "⚠ ") + msg)
        if ok:
            ans = QMessageBox.question(
                self,
                i18n.pick("Müzik Klibi Hazır!", "Music Video Ready!"),
                f"{msg}\n\n" + i18n.pick("Klasörde açmak ister misiniz?", "Open output folder?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes and out_mp4:
                subprocess.Popen(["xdg-open", os.path.dirname(out_mp4)], start_new_session=True)
        else:
            QMessageBox.warning(self, i18n.pick("Klip Hatası", "Export Error"), msg)
