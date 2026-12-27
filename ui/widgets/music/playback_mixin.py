"""Linux AI Studio — Müzik Studio Oynatıcı, Parça Listesi, Stem Mikser & Kısayollar Mixin'i."""
import os
import time
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QFrame, QVBoxLayout, QLabel, QTextEdit, QLineEdit,
    QFileDialog, QMessageBox, QApplication
)
from PyQt6.QtGui import QShortcut, QKeySequence
from PyQt6.QtCore import Qt, QUrl, pyqtSlot
try:
    from PyQt6.QtMultimedia import QMediaPlayer
    HAS_AUDIO_PLAYER = True
except ImportError:
    QMediaPlayer = None
    HAS_AUDIO_PLAYER = False

from core.music_engine import export_audio_format, get_music_output_dir
from core.i18n import i18n
from core.music.audio_utils import extract_waveform_and_duration
from core.music.stem_mixer import LiveStemMixer
from ui.widgets.music.mastering_dialog import MusicMasteringDialog
from ui.widgets.music.studio_tools_dialogs import SeamlessLoopAndMixDialog, MusicVideoExportDialog
from ui.widgets.music_widgets import load_svg_icon, fmt_mmss, MusicTrackCard


class MusicPlaybackMixin:
    def _toggle_fav_filter(self, checked: bool):
        self._filter_favorites = checked
        self._render_track_list()

    def _render_track_list(self):
        while self.tracks_layout.count():
            it = self.tracks_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._track_cards.clear()

        q = self.track_search.text().strip().lower() if hasattr(self, "track_search") else ""
        shown = []
        for t in self.library.tracks:
            if self._filter_favorites and not t.get("favorite"):
                continue
            if q and (q not in t.get("title", "").lower() and q not in t.get("prompt", "").lower() and q not in t.get("engine", "").lower()):
                continue
            shown.append(t)

        if not shown:
            empty = QFrame()
            empty.setProperty("class", "settings-group")
            el = QVBoxLayout(empty)
            el.setContentsMargins(20, 26, 20, 26)
            lbl = QLabel(i18n.tr("music.empty_tracks", "🎵 Henüz üretilmiş bir parça yok."))
            lbl.setProperty("role", "muted")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            el.addWidget(lbl)
            self.tracks_layout.addWidget(empty)
            return

        is_playing = bool((self._using_stem_mixer and self.stem_mixer.is_playing()) or (self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState))
        for t in shown:
            card = MusicTrackCard(t, parent=self.tracks_container)
            card.play_toggled.connect(self._on_card_play_toggled)
            card.seek_requested.connect(self._on_card_seek)
            card.ab_loop_requested.connect(self._on_card_ab_loop)
            card.export_format_requested.connect(self._on_card_export_format)
            card.open_folder_requested.connect(self._on_card_open_folder)
            card.delete_requested.connect(self._on_card_delete)
            card.favorite_toggled.connect(self._on_card_fav_toggled)
            card.remix_requested.connect(self._on_card_remix)
            card.use_as_ref_requested.connect(self._set_ref_audio)
            card.rename_requested.connect(self.library.rename_track)
            card.mastering_requested.connect(self._open_mastering_dialog)
            card.analyze_requested.connect(self._open_audio_analyzer)
            card.loop_mix_requested.connect(self._open_loop_mix_dialog)
            card.video_export_requested.connect(self._open_video_export_dialog)
            card.stem_mix_changed.connect(self._on_card_stem_mix_changed)
            card.stem_bounce_requested.connect(self._on_card_stem_bounce)

            is_cur = (t["id"] == self._current_track_id)
            card.set_playing_state(is_cur and is_playing, is_cur)
            self._track_cards[t["id"]] = card
            self.tracks_layout.addWidget(card)

    def _find_track(self, tid: str) -> dict:
        for t in self.library.tracks:
            if t.get("id") == tid:
                return t
        return {}

    def _play_track_by_id(self, tid: str):
        if not self.player:
            return
        t = self._find_track(tid)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        self._ab_bounds = None
        if hasattr(self, 'stem_mixer'):
            self.stem_mixer.set_ab_bounds_ms(None)
        self.ab_clear_btn.setVisible(False)
        if hasattr(self, "ab_repaint_btn"):
            self.ab_repaint_btn.setVisible(False)
        self._current_track_id = tid
        self.deck_title_lbl.setText(f"🎵 {t.get('title', Path(t['path']).name)}")
        self._stop_stem_mixer_if_active()
        self.player.setSource(QUrl.fromLocalFile(t["path"]))
        self.player.play()
        self._sync_all_card_states()

    @pyqtSlot(str)
    def _on_card_play_toggled(self, tid: str):
        if not self.player:
            return
        if tid == self._current_track_id:
            self._toggle_current_playback()
        else:
            self._play_track_by_id(tid)

    def _toggle_current_playback(self):
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(self._current_track_id):
            if self.stem_mixer.is_playing():
                self.stem_mixer.pause()
            else:
                self.stem_mixer.play()
            self._sync_all_card_states()
            return
        if not self.player:
            return
        if not self._current_track_id and self.library.tracks:
            self._play_track_by_id(self.library.tracks[0]["id"])
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()
        self._sync_all_card_states()

    def _step_track(self, delta: int):
        ids = list(self._track_cards.keys())
        if not ids:
            return
        nxt = (ids.index(self._current_track_id) + delta) % len(ids) if self._current_track_id in ids else 0
        self._play_track_by_id(ids[nxt])

    @pyqtSlot(str, float)
    def _on_card_seek(self, tid: str, ratio: float):
        if self._using_stem_mixer and tid == self._current_track_id and self.stem_mixer.is_loaded_for(tid):
            self.stem_mixer.seek_ratio(ratio)
            self._on_stem_mixer_position(self.stem_mixer.position_ms(), self.stem_mixer.duration_ms())
            return
        if not self.player:
            return
        if tid != self._current_track_id:
            self._play_track_by_id(tid)
        dur = self.player.duration()
        if dur > 0:
            self.player.setPosition(int(ratio * dur))

    @pyqtSlot(str, float, float)
    def _on_card_ab_loop(self, tid: str, a_ratio: float, b_ratio: float):
        if not self.player:
            return
        if tid != self._current_track_id:
            self._play_track_by_id(tid)
        use_mix = bool(self._using_stem_mixer and tid == self._current_track_id and self.stem_mixer.is_loaded_for(tid))
        dur = self.stem_mixer.duration_ms() if use_mix else self.player.duration()
        if dur > 0:
            a_ms, b_ms = int(a_ratio * dur), int(b_ratio * dur)
            self._ab_bounds = (a_ms, b_ms)
            self.ab_clear_btn.setText(f"A-B: {fmt_mmss(a_ms / 1000)}–{fmt_mmss(b_ms / 1000)} ✖")
            self.ab_clear_btn.setVisible(True)
            if hasattr(self, "ab_repaint_btn"):
                self.ab_repaint_btn.setVisible(True)
            if use_mix:
                self.stem_mixer.set_ab_bounds_ms(self._ab_bounds)
                self.stem_mixer.seek_ms(a_ms)
            else:
                self.player.setPosition(a_ms)

    def _clear_ab_loop(self):
        self._ab_bounds = None
        self.ab_clear_btn.setVisible(False)
        if hasattr(self, "ab_repaint_btn"):
            self.ab_repaint_btn.setVisible(False)
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.waveform.clear_ab_loop()

    def _clear_repaint_bounds(self):
        self._repaint_bounds_sec = None
        if hasattr(self, "repaint_info_bar"):
            self.repaint_info_bar.setVisible(False)

    def _use_ab_for_repaint(self):
        if not self._ab_bounds or not self._current_track_id:
            return
        t = self._find_track(self._current_track_id)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        a_s = self._ab_bounds[0] / 1000.0
        b_s = self._ab_bounds[1] / 1000.0
        if b_s <= a_s:
            return
        self._set_ref_audio(t["path"])
        if (idx := self.ref_mode_combo.findData("repaint")) >= 0:
            self.ref_mode_combo.setCurrentIndex(idx)
        self._repaint_bounds_sec = (round(a_s, 2), round(b_s, 2))
        if hasattr(self, "repaint_info_lbl") and hasattr(self, "repaint_info_bar"):
            self.repaint_info_lbl.setText(
                i18n.pick(
                    f"🎨 Repaint Aralığı: {fmt_mmss(a_s)} – {fmt_mmss(b_s)} ({b_s - a_s:.0f} sn)",
                    f"🎨 Repaint Range: {fmt_mmss(a_s)} – {fmt_mmss(b_s)} ({b_s - a_s:.0f}s)"
                )
            )
            self.repaint_info_bar.setVisible(True)
        self.status_lbl.setText(
            i18n.pick(
                f"🎨 Seçili A-B aralığı ({fmt_mmss(a_s)}–{fmt_mmss(b_s)}) Bölüm Yenile (Repaint) olarak ayarlandı.",
                f"🎨 Selected A-B range ({fmt_mmss(a_s)}–{fmt_mmss(b_s)}) set for Repaint."
            )
        )

    def _on_loop_toggled(self, checked: bool):
        self._loop_single = checked
        self.loop_btn.setIcon(load_svg_icon("music_loop.svg", "#3584e4" if checked else "#94a3b8", 15))

    def _on_player_position(self, pos_ms: int):
        dur_ms = self.player.duration() if self.player else 0
        if self._ab_bounds and pos_ms >= self._ab_bounds[1]:
            self.player.setPosition(self._ab_bounds[0])
            return
        self.deck_time_lbl.setText(f"{fmt_mmss(pos_ms / 1000)} / {fmt_mmss(dur_ms / 1000)}")
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.set_playback_progress(pos_ms, dur_ms)
        if not self._using_stem_mixer and hasattr(self, "spectrum_monitor"):
            t = self._find_track(self._current_track_id)
            is_pl = bool(self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
            self.spectrum_monitor.update_from_audio_position((t or {}).get("path", ""), pos_ms, is_pl)

    def _on_player_duration(self, dur_ms: int):
        self.deck_time_lbl.setText(f"00:00 / {fmt_mmss(dur_ms / 1000)}")

    def _on_playback_state_changed(self, _st):
        self._sync_all_card_states()

    def _on_media_status(self, status):
        if HAS_AUDIO_PLAYER and status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._loop_single and self.player:
                self.player.setPosition(0)
                self.player.play()
            elif len(self._track_cards) > 1:
                self._step_track(1)
            else:
                self._sync_all_card_states()

    def _sync_all_card_states(self):
        is_playing = bool((self._using_stem_mixer and self.stem_mixer.is_playing()) or (self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState))
        self.deck_play_btn.setIcon(load_svg_icon("music_pause.svg" if is_playing else "music_play.svg", "#ffffff", 16))
        for tid, card in self._track_cards.items():
            is_cur = (tid == self._current_track_id)
            card.set_playing_state(is_cur and is_playing, is_cur)
        if not is_playing:
            if hasattr(self, "spectrum_monitor"):
                self.spectrum_monitor.reset()
            cur_card = self._track_cards.get(self._current_track_id)
            if cur_card and hasattr(cur_card, "set_stem_channel_levels"):
                cur_card.set_stem_channel_levels({})

    @pyqtSlot(str, str, bool)
    def _on_card_export_format(self, tid: str, target_fmt: str, normalize: bool):
        t = self._find_track(tid)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        safe_name = Path(t["path"]).stem + ("_mastered" if normalize else "")
        default_dst = os.path.expanduser(f"~/Music/{safe_name}.{target_fmt}")
        filt_map = {
            "wav": "WAV Audio (*.wav)",
            "mp3": "MP3 Audio (*.mp3)",
            "ogg": "OGG Vorbis (*.ogg)",
            "flac": "FLAC Lossless (*.flac)",
        }
        dest, _ = QFileDialog.getSaveFileName(self, f"{target_fmt.upper()} Olarak İndir / Kaydet", default_dst, filt_map.get(target_fmt, "*"))
        if not dest:
            return
        if not dest.lower().endswith(f".{target_fmt}"):
            dest += f".{target_fmt}"
        self.status_lbl.setText(f"⏳ {target_fmt.upper()} formatına dönüştürülüyor...")
        ok, msg = export_audio_format(t["path"], dest, target_fmt, normalize=normalize, metadata=t)
        self.status_lbl.setText(f"{'✓' if ok else '⚠'} {msg}")
        if not ok:
            QMessageBox.warning(self, "Dışa Aktarma Hatası", msg)

    @pyqtSlot(str)
    def _on_card_open_folder(self, audio_path: str):
        folder = str(Path(audio_path).parent) if audio_path else str(get_music_output_dir())
        if os.path.isdir(folder):
            subprocess.Popen(["xdg-open", folder])

    @pyqtSlot(str)
    def _on_card_delete(self, tid: str):
        t = self._find_track(tid)
        if not t:
            return
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Parçayı Sil")
        msg_box.setText(f"'{t.get('title', 'Parça')}' kaydını nasıl silmek istiyorsunuz?")
        b_disk = msg_box.addButton("Listeden ve Diskten Sil", QMessageBox.ButtonRole.DestructiveRole)
        b_list = msg_box.addButton("Sadece Listeden Kaldır", QMessageBox.ButtonRole.AcceptRole)
        b_cancel = msg_box.addButton("İptal", QMessageBox.ButtonRole.RejectRole)
        msg_box.exec()
        clicked = msg_box.clickedButton()
        if clicked == b_cancel:
            return
        if tid == self._current_track_id and self.player:
            self.player.stop()
            self._current_track_id = ""
            self.deck_title_lbl.setText("Çalınan Parça: —")
        self.library.remove_track(tid, delete_file=(clicked == b_disk))
        self._render_track_list()

    @pyqtSlot(str)
    def _on_card_fav_toggled(self, tid: str):
        new_fav = self.library.toggle_favorite(tid)
        card = self._track_cards.get(tid)
        if card:
            card.set_favorite(new_fav)
        if self._filter_favorites:
            self._render_track_list()

    @pyqtSlot(dict)
    def _on_card_remix(self, track: dict):
        if track.get("prompt"):
            self.prompt_text.setPlainText(track["prompt"])
        if track.get("lyrics"):
            self.lyrics_text.setPlainText(track["lyrics"])
        if (i := self.vocal_combo.findData(track.get("vocal_mode", "auto"))) >= 0:
            self.vocal_combo.setCurrentIndex(i)
        if "fidelity" in track:
            self.fid_slider.setValue(int(track["fidelity"]))
        if "creativity" in track:
            self.cre_slider.setValue(int(track["creativity"]))
        self.model_panel.apply_saved_config({"steps": int(track.get("steps") or 8)})
        self._apply_creative_controls({
            "seed": int(track.get("seed") if track.get("seed") is not None else -1),
            "bpm": int(track.get("bpm") or 0),
            "musical_key": track.get("musical_key", "Auto"),
        })
        self._save_current_music_cfg()
        self.status_lbl.setText(f"♻ '{track.get('title', 'Parça')}' ayarları sol panele yüklendi.")

    def _setup_shortcuts(self):
        def _bind(key_seq, fn):
            sc = QShortcut(QKeySequence(key_seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
            return sc

        self._sc_play = _bind("Space", self._shortcut_play_pause)
        self._sc_back = _bind("Left", lambda: self._shortcut_seek_delta(-5000))
        self._sc_fwd = _bind("Right", lambda: self._shortcut_seek_delta(5000))
        self._sc_mute = _bind("M", self._shortcut_mute)
        self._sc_loop = _bind("L", self._shortcut_loop)

    def _is_typing_focused(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QTextEdit, QLineEdit))

    def _shortcut_play_pause(self):
        if not self._is_typing_focused():
            self._toggle_current_playback()

    def _shortcut_seek_delta(self, delta_ms: int):
        if self._is_typing_focused() or not self._current_track_id:
            return
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(self._current_track_id):
            dur = self.stem_mixer.duration_ms()
            if dur > 0:
                self.stem_mixer.seek_ms(max(0, min(dur, self.stem_mixer.position_ms() + delta_ms)))
                self._on_stem_mixer_position(self.stem_mixer.position_ms(), dur)
            return
        if not self.player:
            return
        dur = self.player.duration()
        if dur > 0:
            self.player.setPosition(max(0, min(dur, self.player.position() + delta_ms)))

    def _shortcut_mute(self):
        if not self._is_typing_focused():
            self._toggle_mute()

    def _shortcut_loop(self):
        if not self._is_typing_focused():
            self.loop_btn.setChecked(not self.loop_btn.isChecked())

    def _on_playback_speed_changed(self):
        if self.player and hasattr(self, "speed_combo"):
            rate = float(self.speed_combo.currentData() or 1.0)
            self.player.setPlaybackRate(rate)

    def _toggle_mute(self):
        if not self.audio_output:
            return
        self._is_muted = not self._is_muted
        self.audio_output.setMuted(self._is_muted)
        if hasattr(self, 'stem_mixer'):
            self.stem_mixer.set_muted(self._is_muted)
        self.mute_btn.setIcon(load_svg_icon(
            "music_mute.svg" if self._is_muted else "music_volume.svg",
            "#f87171" if self._is_muted else "#cbd5e1",
            15,
        ))

    def _pick_import_audio(self):
        fp, _ = QFileDialog.getOpenFileName(
            self,
            i18n.pick("Ses Dosyası İçe Aktar", "Import Audio File"),
            os.path.expanduser("~/Music"),
            "Audio (*.wav *.mp3 *.flac *.ogg *.m4a)",
        )
        if fp:
            self._import_external_audio(fp)

    def _import_external_audio(self, fp: str):
        if not os.path.isfile(fp):
            return
        peaks, dur = extract_waveform_and_duration(fp)
        rec = {
            "id": f"imp_{int(time.time() * 1000)}",
            "title": Path(fp).stem,
            "path": os.path.abspath(fp),
            "engine": "IMPORT",
            "model_name": i18n.pick("İçe Aktarıldı", "Imported"),
            "prompt": "",
            "lyrics": "",
            "duration_sec": dur,
            "peaks": peaks,
            "seed": -1,
            "bpm": 0,
            "musical_key": "Auto",
            "favorite": False,
            "created": int(time.time()),
        }
        self.library.add_track(rec)
        self._render_track_list()
        self._play_track_by_id(rec["id"])
        self.status_lbl.setText(i18n.pick(f"✓ Ses dosyası kütüphaneye eklendi: {Path(fp).name}", f"✓ Audio imported: {Path(fp).name}"))

    @pyqtSlot(dict)
    def _open_mastering_dialog(self, track: dict):
        if not track or not os.path.isfile(track.get("path", "")):
            return
        ab_sec = None
        if self._ab_bounds and track.get("id") == self._current_track_id:
            ab_sec = (self._ab_bounds[0] / 1000.0, self._ab_bounds[1] / 1000.0)
        dlg = MusicMasteringDialog(track, ab_bounds_sec=ab_sec, parent=self)
        dlg.track_created.connect(self._on_track_generated)
        dlg.exec()

    def _open_loop_mix_dialog(self, tid: str = "", initial_tab: int = 0):
        t = self._find_track(tid) if tid else (self._find_track(self._current_track_id) if self._current_track_id else {})
        if not t and self.library.tracks:
            t = self.library.tracks[0]
        ab_sec = None
        if self._ab_bounds and t and t.get("id") == self._current_track_id:
            ab_sec = (self._ab_bounds[0] / 1000.0, self._ab_bounds[1] / 1000.0)
        dlg = SeamlessLoopAndMixDialog(
            active_track=t if t else None,
            all_tracks=list(self.library.tracks),
            ab_bounds_sec=ab_sec,
            initial_tab=initial_tab,
            parent=self,
        )
        dlg.track_created.connect(self._on_track_generated)
        dlg.exec()

    @pyqtSlot(str)
    def _open_video_export_dialog(self, tid: str):
        t = self._find_track(tid)
        if not t or not os.path.isfile(t.get("path", "")):
            return
        dlg = MusicVideoExportDialog(t, parent=self)
        dlg.generate_ai_cover_requested.connect(self.generate_album_cover_requested.emit)
        dlg.exec()

    @pyqtSlot(dict)
    def _on_stem_mixer_telemetry(self, tel: dict):
        if hasattr(self, "spectrum_monitor"):
            self.spectrum_monitor.update_telemetry(tel)
        card = self._track_cards.get(self._current_track_id)
        if card and hasattr(card, "set_stem_channel_levels"):
            card.set_stem_channel_levels(tel.get("channel_levels") or {})

    def _on_volume_changed(self, v: int):
        vol = v / 100.0
        if self.audio_output:
            self.audio_output.setVolume(vol)
        if hasattr(self, "stem_mixer"):
            self.stem_mixer.set_master_volume(vol)

    def _stop_stem_mixer_if_active(self):
        if getattr(self, "_using_stem_mixer", False) and hasattr(self, "stem_mixer"):
            self.stem_mixer.stop()
            self._using_stem_mixer = False

    @pyqtSlot(str, dict, dict)
    def _on_card_stem_mix_changed(self, tid: str, stems_info: dict, mix_state: dict):
        if not self.stem_mixer.is_available():
            return
        t = self._find_track(tid)
        if not t:
            return
        if self._using_stem_mixer and self.stem_mixer.is_loaded_for(tid):
            self.stem_mixer.update_mix_state(mix_state)
            return

        # Normal QMediaPlayer çalıyorsa mevcut konumdan sıfır kesintiyle LiveStemMixer'a geç!
        resume_ms = 0
        was_playing = False
        if self.player and tid == self._current_track_id:
            resume_ms = max(0, int(self.player.position()))
            was_playing = (self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
            self.player.pause()
        elif self.player:
            self.player.stop()

        if self.stem_mixer.load_stems(tid, stems_info, mix_state):
            self._using_stem_mixer = True
            self._current_track_id = tid
            self.stem_mixer.set_master_volume(self.vol_slider.value() / 100.0)
            self.stem_mixer.set_muted(self._is_muted)
            self.stem_mixer.set_ab_bounds_ms(self._ab_bounds)
            self.deck_title_lbl.setText(f"🎚 {t.get('title', 'Parça')} [Canlı Mikser]")
            self.stem_mixer.play(start_ms=resume_ms)
            if not was_playing and resume_ms > 0:
                pass
            self._sync_all_card_states()

    @pyqtSlot(int, int)
    def _on_stem_mixer_position(self, pos_ms: int, dur_ms: int):
        self.deck_time_lbl.setText(f"{fmt_mmss(pos_ms / 1000)} / {fmt_mmss(dur_ms / 1000)}")
        card = self._track_cards.get(self._current_track_id)
        if card:
            card.set_playback_progress(pos_ms, dur_ms)

    def _on_stem_mixer_ended(self):
        if self._loop_single and self._using_stem_mixer:
            self.stem_mixer.play(start_ms=0)
        else:
            self._sync_all_card_states()

    @pyqtSlot(str, dict, dict)
    def _on_card_stem_bounce(self, tid: str, stems_info: dict, mix_state: dict):
        t = self._find_track(tid)
        if not t:
            return
        tmp_mixer = self.stem_mixer if self.stem_mixer.is_loaded_for(tid) else LiveStemMixer(self)
        if not tmp_mixer.is_loaded_for(tid):
            if not tmp_mixer.load_stems(tid, stems_info, mix_state):
                return
        else:
            tmp_mixer.update_mix_state(mix_state)
        stem_name = Path(t["path"]).stem
        dst = str(get_music_output_dir() / f"{stem_name}_mix_{int(time.time())}.wav")
        if tmp_mixer.bounce_current_mix_wav(dst):
            peaks, dur = extract_waveform_and_duration(dst)
            rec = dict(t)
            rec["id"] = f"mix_{int(time.time() * 1000)}"
            rec["title"] = f"{t.get('title', 'Parça')} (Özel Miks)"
            rec["path"] = os.path.abspath(dst)
            rec["peaks"] = peaks
            rec["duration_sec"] = dur
            rec["created"] = int(time.time())
            self._on_track_generated(rec)
            self.status_lbl.setText(i18n.pick("✓ Özel kanal miksi yeni parça olarak kütüphaneye eklendi!", "✓ Custom stem mix bounced to library!"))
