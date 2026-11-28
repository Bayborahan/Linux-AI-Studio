from pathlib import Path
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QMenu, QInputDialog, QApplication
)
from PyQt6.QtCore import Qt, QSize, pyqtSignal
from ui.widgets.music.icons import load_svg_icon, fmt_mmss, ElidedLabel
from ui.widgets.music.waveform import InteractiveWaveformWidget


class MusicTrackCard(QFrame):
    """Zarif, tek satır başlıklı, ince 240-çubuk dalga formlu ve açılır detay çekmeceli parça kartı."""
    play_toggled = pyqtSignal(str)
    seek_requested = pyqtSignal(str, float)
    ab_loop_requested = pyqtSignal(str, float, float)
    export_format_requested = pyqtSignal(str, str, bool)
    open_folder_requested = pyqtSignal(str)
    delete_requested = pyqtSignal(str)
    favorite_toggled = pyqtSignal(str)
    remix_requested = pyqtSignal(dict)
    use_as_ref_requested = pyqtSignal(str)
    rename_requested = pyqtSignal(str, str)

    def __init__(self, track: dict, parent=None):
        super().__init__(parent)
        self.setProperty("class", "music-track-card")
        self.track = dict(track)
        self.track_id = track["id"]
        self._is_playing = False
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)

        self.play_btn = QPushButton()
        self.play_btn.setProperty("class", "music-play-circle")
        self.play_btn.setFixedSize(34, 34)
        self.play_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 15))
        self.play_btn.setIconSize(QSize(15, 15))
        self.play_btn.setToolTip("Oynat / Duraklat")
        self.play_btn.clicked.connect(lambda: self.play_toggled.emit(self.track_id))
        top.addWidget(self.play_btn)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)

        t_row = QHBoxLayout()
        t_row.setSpacing(6)
        title_str = self.track.get("title") or "İsimsiz Parça"
        self.title_lbl = ElidedLabel(title_str)
        self.title_lbl.setProperty("role", "music-track-title")
        self.title_lbl.setToolTip(f"{title_str}\n(Yeniden adlandırmak için çift tıklayın)")
        self.title_lbl.mouseDoubleClickEvent = self._on_title_dblclick
        t_row.addWidget(self.title_lbl, 1)

        eng_b = QLabel(str(self.track.get("engine") or "AI").upper())
        eng_b.setProperty("class", "cap-chip-tech")
        t_row.addWidget(eng_b)

        if int(self.track.get("bpm") or 0) > 0:
            bpm_b = QLabel(f"{self.track['bpm']} BPM")
            bpm_b.setProperty("class", "cap-chip-vision")
            t_row.addWidget(bpm_b)

        mkey = self.track.get("musical_key") or ""
        if mkey and mkey != "Auto":
            kb = QLabel(mkey)
            kb.setProperty("class", "cap-chip-think")
            t_row.addWidget(kb)

        gen_s = float(self.track.get("gen_elapsed_sec") or 0.0)
        if gen_s > 0.1:
            gb = QLabel(f"⏱ {gen_s:.0f}s")
            gb.setProperty("class", "badge")
            gb.setToolTip(f"Üretim süresi: {gen_s:.1f} saniye")
            t_row.addWidget(gb)

        info_col.addLayout(t_row)

        prompt_prev = (self.track.get("prompt") or Path(self.track.get("path", "")).name).replace("\n", " ")
        seed_s = f"Seed: {self.track['seed']}" if int(self.track.get("seed", -1)) >= 0 else ""
        meta_txt = "  •  ".join(x for x in [self.track.get("model_name", ""), seed_s, prompt_prev] if x)
        self.meta_lbl = ElidedLabel(meta_txt)
        self.meta_lbl.setProperty("role", "model-meta")
        self.meta_lbl.setToolTip(prompt_prev)
        info_col.addWidget(self.meta_lbl)
        top.addLayout(info_col, 1)

        act_row = QHBoxLayout()
        act_row.setSpacing(3)

        self.fav_btn = self._make_icon_btn(
            "music_star_filled.svg" if self.track.get("favorite") else "music_star.svg",
            "#f59e0b" if self.track.get("favorite") else "#94a3b8", "Favori"
        )
        self.fav_btn.clicked.connect(lambda: self.favorite_toggled.emit(self.track_id))

        self.info_btn = self._make_icon_btn("music_info.svg", "#94a3b8", "Prompt & Söz Detaylarını Göster/Gizle")
        self.info_btn.setCheckable(True)
        self.info_btn.toggled.connect(self._toggle_detail_drawer)

        self.remix_btn = self._make_icon_btn("music_remix.svg", "#a371f7", "Ayarları Sol Panele Yükle (Remix)")
        self.remix_btn.clicked.connect(lambda: self.remix_requested.emit(dict(self.track)))

        self.ref_btn = self._make_icon_btn("music_ref.svg", "#38bdf8", "Cover / Extend Referans Sesi Yap")
        self.ref_btn.clicked.connect(lambda: self.use_as_ref_requested.emit(self.track["path"]))

        self.dl_btn = self._make_icon_btn("music_download.svg", "#3fb950", "Dışa Aktar / İndir (WAV, MP3, OGG, FLAC)")
        self.dl_btn.setFixedWidth(38)
        self.dl_btn.setText("▾")
        dl_menu = QMenu(self.dl_btn)
        for fmt_key, norm_flag, fmt_lbl in [
            ("wav", False, "WAV — Kayıpsız Stüdyo Kalitesi (.wav)"),
            ("mp3", False, "MP3 — Yüksek Kalite 320 kbps (.mp3)"),
            ("mp3", True, "✨ MP3 Mastered — Dengeli Ses -14 LUFS (.mp3)"),
            ("ogg", False, "OGG — Vorbis Akış Kalitesi (.ogg)"),
            ("flac", False, "FLAC — Kayıpsız Sıkıştırılmış (.flac)"),
        ]:
            act = dl_menu.addAction(fmt_lbl)
            act.triggered.connect(lambda _c, f=fmt_key, n=norm_flag: self.export_format_requested.emit(self.track_id, f, n))
        self.dl_btn.setMenu(dl_menu)

        self.folder_btn = self._make_icon_btn("music_folder.svg", "#60a5fa", "Klasörü Aç")
        self.folder_btn.clicked.connect(lambda: self.open_folder_requested.emit(self.track["path"]))

        self.del_btn = self._make_icon_btn("music_trash.svg", "#f85149", "Sil")
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.track_id))

        for b in (self.fav_btn, self.info_btn, self.remix_btn, self.ref_btn, self.dl_btn, self.folder_btn, self.del_btn):
            act_row.addWidget(b)
        top.addLayout(act_row)
        root.addLayout(top)

        wf_row = QHBoxLayout()
        wf_row.setSpacing(6)

        self.cur_time_lbl = QLabel("00:00")
        self.cur_time_lbl.setProperty("role", "model-meta")
        self.cur_time_lbl.setFixedWidth(34)

        self.waveform = InteractiveWaveformWidget(
            peaks=self.track.get("peaks"),
            duration_sec=float(self.track.get("duration_sec") or 0.0),
            parent=self
        )
        self.waveform.seek_requested.connect(lambda r: self.seek_requested.emit(self.track_id, r))
        self.waveform.ab_region_selected.connect(lambda a, b: self.ab_loop_requested.emit(self.track_id, a, b))

        self.tot_time_lbl = QLabel(fmt_mmss(float(self.track.get("duration_sec") or 0.0)))
        self.tot_time_lbl.setProperty("role", "model-meta")
        self.tot_time_lbl.setFixedWidth(34)
        self.tot_time_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        wf_row.addWidget(self.cur_time_lbl)
        wf_row.addWidget(self.waveform, 1)
        wf_row.addWidget(self.tot_time_lbl)
        root.addLayout(wf_row)

        self.detail_box = QFrame()
        self.detail_box.setProperty("class", "bundle-file-row")
        self.detail_box.setVisible(False)
        dl = QVBoxLayout(self.detail_box)
        dl.setContentsMargins(8, 6, 8, 6)
        dl.setSpacing(4)

        dh = QHBoxLayout()
        dh.addWidget(QLabel("Prompt & Parça Bilgisi:"))
        dh.addStretch()
        cp_btn = QPushButton("Promptu Kopyala")
        cp_btn.setProperty("class", "mini-btn")
        cp_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.track.get("prompt") or ""))
        dh.addWidget(cp_btn)
        dl.addLayout(dh)

        p_full = QLabel(self.track.get("prompt") or "—")
        p_full.setWordWrap(True)
        p_full.setProperty("role", "model-meta")
        p_full.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dl.addWidget(p_full)

        lyr = (self.track.get("lyrics") or "").strip()
        if lyr:
            l_lbl = QLabel(f"Sözler:\n{lyr}")
            l_lbl.setWordWrap(True)
            l_lbl.setProperty("role", "model-meta")
            l_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            dl.addWidget(l_lbl)

        root.addWidget(self.detail_box)

    def _make_icon_btn(self, icon_name: str, color_hex: str, tip: str) -> QPushButton:
        b = QPushButton()
        b.setProperty("class", "music-icon-btn")
        b.setFixedSize(26, 26)
        b.setIcon(load_svg_icon(icon_name, color_hex, 14))
        b.setIconSize(QSize(14, 14))
        b.setToolTip(tip)
        return b

    def _toggle_detail_drawer(self, checked: bool):
        self.detail_box.setVisible(checked)
        self.info_btn.setIcon(load_svg_icon("music_info.svg", "#38bdf8" if checked else "#94a3b8", 14))

    def _on_title_dblclick(self, _ev):
        new_t, ok = QInputDialog.getText(self, "Parçayı Yeniden Adlandır", "Yeni parça adı:", text=self.title_lbl.fullText())
        if ok and new_t.strip():
            self.title_lbl.setFullText(new_t.strip())
            self.track["title"] = new_t.strip()
            self.rename_requested.emit(self.track_id, new_t.strip())

    def set_playing_state(self, is_playing: bool, is_current: bool):
        self._is_playing = is_playing
        self.play_btn.setIcon(load_svg_icon("music_pause.svg" if is_playing else "music_play.svg", "#ffffff", 15))
        new_cls = "music-track-card-active" if is_current else "music-track-card"
        if self.property("class") != new_cls:
            self.setProperty("class", new_cls)
            self.style().unpolish(self)
            self.style().polish(self)
        if not is_current:
            self.waveform.set_progress(0.0, active=False)
            self.cur_time_lbl.setText("00:00")

    def set_playback_progress(self, pos_ms: int, dur_ms: int):
        dur_s = dur_ms / 1000.0 if dur_ms > 0 else float(self.track.get("duration_sec") or 0.0)
        ratio = (pos_ms / float(dur_ms)) if dur_ms > 0 else 0.0
        self.waveform.set_progress(ratio, active=True)
        self.cur_time_lbl.setText(fmt_mmss(pos_ms / 1000.0))
        if dur_s > 0:
            self.tot_time_lbl.setText(fmt_mmss(dur_s))

    def set_favorite(self, is_fav: bool):
        self.track["favorite"] = is_fav
        self.fav_btn.setIcon(load_svg_icon("music_star_filled.svg" if is_fav else "music_star.svg", "#f59e0b" if is_fav else "#94a3b8", 14))
