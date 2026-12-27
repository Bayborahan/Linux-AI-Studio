from core.i18n import i18n
from pathlib import Path
from PyQt6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QMenu, QInputDialog, QApplication
)
from PyQt6.QtCore import Qt, QSize, pyqtSignal
from ui.widgets.music.icons import load_svg_icon, fmt_mmss, ElidedLabel
from ui.widgets.music.waveform import InteractiveWaveformWidget
from ui.widgets.music.stem_panel import TrackStemMidiDrawer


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
    mastering_requested = pyqtSignal(dict)
    analyze_requested = pyqtSignal(str)
    loop_mix_requested = pyqtSignal(str)
    video_export_requested = pyqtSignal(str)
    stem_mix_changed = pyqtSignal(str, dict, dict)
    stem_bounce_requested = pyqtSignal(str, dict, dict)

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

        self.stems_btn = self._make_icon_btn("music_stems.svg", "#38bdf8", "Enstrüman Kanalları (Stems) & MIDI Piano Roll Panelini Aç/Kapat")
        self.stems_btn.setCheckable(True)
        self.stems_btn.toggled.connect(self._toggle_stems_drawer)

        self.master_btn = self._make_icon_btn("music_mastering.svg", "#c084fc", "Stüdyo Mastering, 3-Bant EQ, Pitch & Kırpma")
        self.master_btn.clicked.connect(lambda: self.mastering_requested.emit(dict(self.track)))

        self.loop_btn = self._make_icon_btn("music_loop.svg", "#22c55e", "Kusursuz Döngü (Loop) & DJ Crossfade Mixtape")
        self.loop_btn.clicked.connect(lambda: self.loop_mix_requested.emit(self.track_id))

        self.clip_btn = self._make_icon_btn("video.svg", "#f472b6", "Albüm Kapağı & Müzik Klibi (Visualizer MP4)")
        self.clip_btn.clicked.connect(lambda: self.video_export_requested.emit(self.track_id))

        self.analyze_btn = self._make_icon_btn("ui_music_note.svg", "#38bdf8", "Bu Parçadan Nota (ABC/MIDI), Söz & Stil Çıkar")
        self.analyze_btn.clicked.connect(lambda: self.analyze_requested.emit(self.track["path"]))

        self.dl_btn = self._make_icon_btn("music_download.svg", "#3fb950", "Dışa Aktar / İndir (WAV, MP3, OGG, FLAC)")
        self.dl_btn.setFixedWidth(38)
        self.dl_btn.setText("▾")
        dl_menu = QMenu(self.dl_btn)
        self._dl_actions = []
        for fmt_key, norm_flag, tr_lbl, en_lbl in [
            ("wav", False, "WAV — Kayıpsız Stüdyo Kalitesi (.wav)", "WAV — Lossless Studio Quality (.wav)"),
            ("mp3", False, "MP3 — Yüksek Kalite 320 kbps (.mp3)", "MP3 — High Quality 320 kbps (.mp3)"),
            ("mp3", True, "✨ MP3 Mastered — Dengeli Ses -14 LUFS (.mp3)", "✨ MP3 Mastered — Normalized -14 LUFS (.mp3)"),
            ("ogg", False, "OGG — Vorbis Akış Kalitesi (.ogg)", "OGG — Vorbis Streaming Quality (.ogg)"),
            ("flac", False, "FLAC — Kayıpsız Sıkıştırılmış (.flac)", "FLAC — Lossless Compressed (.flac)"),
        ]:
            act = dl_menu.addAction(i18n.pick(tr_lbl, en_lbl))
            act.triggered.connect(lambda _c, f=fmt_key, n=norm_flag: self.export_format_requested.emit(self.track_id, f, n))
            self._dl_actions.append((act, tr_lbl, en_lbl))
        self.dl_btn.setMenu(dl_menu)

        self.folder_btn = self._make_icon_btn("music_folder.svg", "#60a5fa", "Klasörü Aç")
        self.folder_btn.clicked.connect(lambda: self.open_folder_requested.emit(self.track["path"]))

        self.del_btn = self._make_icon_btn("music_trash.svg", "#f85149", "Sil")
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.track_id))

        for b in (self.fav_btn, self.stems_btn, self.info_btn, self.master_btn, self.loop_btn, self.clip_btn, self.analyze_btn, self.remix_btn, self.ref_btn, self.dl_btn, self.folder_btn, self.del_btn):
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
        self.detail_hdr_lbl = QLabel(i18n.tr("music.card_detail_hdr", "Prompt & Parça Bilgisi:"))
        dh.addWidget(self.detail_hdr_lbl)
        dh.addStretch()
        self.cp_prompt_btn = QPushButton(i18n.tr("music.card_copy_prompt", "Promptu Kopyala"))
        self.cp_prompt_btn.setProperty("class", "mini-btn")
        self.cp_prompt_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.track.get("prompt") or ""))
        dh.addWidget(self.cp_prompt_btn)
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

        self.stem_drawer = TrackStemMidiDrawer(self.track, parent=self)
        self.stem_drawer.setVisible(False)
        self.stem_drawer.mix_state_changed.connect(self.stem_mix_changed.emit)
        self.stem_drawer.seek_requested.connect(self.seek_requested.emit)
        self.stem_drawer.use_as_ref_requested.connect(self.use_as_ref_requested.emit)
        self.stem_drawer.bounce_mix_requested.connect(self.stem_bounce_requested.emit)
        root.addWidget(self.stem_drawer)
        self.retranslate_ui()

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

    def _toggle_stems_drawer(self, checked: bool):
        if checked:
            self.stem_drawer.ensure_loaded_or_ready()
        self.stem_drawer.setVisible(checked)
        self.stems_btn.setIcon(load_svg_icon("music_stems.svg", "#c084fc" if checked else "#38bdf8", 14))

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
        if hasattr(self, "stem_drawer") and self.stem_drawer.isVisible():
            self.stem_drawer.set_progress(ratio)
        self.cur_time_lbl.setText(fmt_mmss(pos_ms / 1000.0))
        if dur_s > 0:
            self.tot_time_lbl.setText(fmt_mmss(dur_s))

    def set_favorite(self, is_fav: bool):
        self.track["favorite"] = is_fav
        self.fav_btn.setIcon(load_svg_icon("music_star_filled.svg" if is_fav else "music_star.svg", "#f59e0b" if is_fav else "#94a3b8", 14))

    def set_stem_channel_levels(self, levels: dict):
        if hasattr(self, "stem_drawer") and self.stem_drawer.isVisible():
            self.stem_drawer.set_channel_levels(levels)

    def retranslate_ui(self):
        self.play_btn.setToolTip(i18n.tr("music.card_play_tip", "Oynat / Duraklat"))
        self.fav_btn.setToolTip(i18n.tr("music.card_fav_tip", "Favori"))
        self.stems_btn.setToolTip(i18n.tr("music.card_stems_tip", "Enstrüman Kanalları & MIDI"))
        self.info_btn.setToolTip(i18n.tr("music.card_info_tip", "Detaylar"))
        self.master_btn.setToolTip(i18n.tr("music.card_master_tip", "Stüdyo Mastering"))
        if hasattr(self, "loop_btn"):
            self.loop_btn.setToolTip(i18n.tr("music.card_loop_tip", "Kusursuz Döngü (Loop) & DJ Mixtape"))
        if hasattr(self, "clip_btn"):
            self.clip_btn.setToolTip(i18n.tr("music.card_clip_tip", "Albüm Kapağı & Müzik Klibi (MP4)"))
        self.analyze_btn.setToolTip(i18n.tr("music.card_analyze_tip", "Nota & Stil Analizi"))
        self.remix_btn.setToolTip(i18n.tr("music.card_remix_tip", "Remix"))
        self.ref_btn.setToolTip(i18n.tr("music.card_ref_tip", "Referans Sesi Yap"))
        self.dl_btn.setToolTip(i18n.tr("music.card_dl_tip", "Dışa Aktar"))
        self.folder_btn.setToolTip(i18n.tr("music.card_folder_tip", "Klasörü Aç"))
        self.del_btn.setToolTip(i18n.tr("music.card_del_tip", "Sil"))
        for act, tr_l, en_l in getattr(self, "_dl_actions", []):
            act.setText(i18n.pick(tr_l, en_l))
        if hasattr(self, "detail_hdr_lbl"):
            self.detail_hdr_lbl.setText(i18n.tr("music.card_detail_hdr", "Prompt & Parça Bilgisi:"))
        if hasattr(self, "cp_prompt_btn"):
            self.cp_prompt_btn.setText(i18n.tr("music.card_copy_prompt", "Promptu Kopyala"))
        if hasattr(self, "stem_drawer"):
            self.stem_drawer.retranslate_ui()
