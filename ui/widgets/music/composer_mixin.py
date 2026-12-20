"""Linux AI Studio — Müzik Studio Sol Beste Paneli & Model Çekmecesi Senkron Mixin'i."""
import os
import threading
from pathlib import Path
from PyQt6.QtWidgets import QFileDialog, QMessageBox
from PyQt6.QtCore import (
    Qt, pyqtSlot, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
)
from core.model_scanner import ModelScanner
from core.music_engine import MusicAIPromptWorker
from core.i18n import i18n
from core.music.prompt_adapter import (
    ENGINE_CAPABILITIES,
    describe_engine_params,
    analyze_lyrics_duration_fit,
    detect_prompt_conflicts,
)
from core.music.library import ENGINE_SPEC_META
from ui.widgets.music.analyzer_dialog import MusicAudioAnalyzerDialog


class MusicComposerMixin:
    def _append_style_tag(self, tag: str):
        cur = self.prompt_text.toPlainText().strip()
        if tag.lower() in cur.lower():
            return
        self.prompt_text.setPlainText(f"{cur}, {tag}" if cur else tag)

    def _apply_structure_preset(self, preset_body: str):
        self.lyrics_text.setPlainText(preset_body)
        self.status_lbl.setText(i18n.pick("✓ Hazır bölüm yapısı söz kutusuna yüklendi.", "✓ Section structure preset applied."))

    def _insert_lyrics_tag(self, tag: str):
        cursor = self.lyrics_text.textCursor()
        cur_txt = self.lyrics_text.toPlainText()
        prefix = "\n\n" if (cur_txt and not cur_txt.endswith("\n")) else ("\n" if cur_txt and not cur_txt.endswith("\n\n") else "")
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(f"{prefix}{tag}\n")
        self.lyrics_text.setTextCursor(cursor)
        self.lyrics_text.setFocus()

    def _on_vocal_mode_changed(self):
        vm = self.vocal_combo.currentData() or "auto"
        if vm == "instrumental":
            ph = i18n.pick(
                "Enstrümantal mod seçili — yalnızca bölüm yapısı ([Intro], [Build-up], [Drop], [Outro]) ekleyebilirsiniz.",
                "Instrumental mode — optionally add structure tags ([Intro], [Build-up], [Drop], [Outro])."
            )
        elif vm in ("vocal_fx", "choir"):
            ph = i18n.pick(
                "Sözsüz vokal / koro seçili — boş bırakabilirsiniz (otomatik sözsüz vokal şablonu kullanılır).",
                "Wordless vocal / choir mode — leave blank for automatic vocalize textures."
            )
        elif vm in ("female", "male", "duet"):
            ph = i18n.pick(
                "Vokal modu seçili — şarkı sözü yazın veya 'AI Söz' ile üretin (boş bırakılırsa melodik vokal kullanılır).",
                "Vocal mode active — enter lyrics or click 'AI Lyrics' (blank uses melodic vocalization)."
            )
        else:
            ph = i18n.tr("music.lyrics_placeholder", "Şarkı sözlerini veya bölüm yapısını ([Intro], [Verse], [Chorus]...) buraya yazabilirsiniz...")
        self.lyrics_text.setPlaceholderText(ph)
        self._update_music_consistency_hint()
        self._save_current_music_cfg()

    def _pick_ref_audio(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Referans Ses / Cover Seç", os.path.expanduser("~/Music"), "Audio (*.wav *.mp3 *.ogg *.flac)")
        if fp:
            self._set_ref_audio(fp)

    def _set_ref_audio(self, fp: str):
        self._ref_audio_path = fp
        short = Path(fp).name
        if len(short) > 26:
            short = short[:23] + "..."
        self.ref_btn.setText(f"Referans: {short}")
        self.ref_clear_btn.setVisible(True)

    def _clear_ref_audio(self):
        self._ref_audio_path = ""
        self.ref_btn.setText("Ses Seç (--ref-audio)")
        self.ref_clear_btn.setVisible(False)
        self._clear_repaint_bounds()

    def _refresh_calibrated_params_preview(self):
        if not hasattr(self, "cal_params_lbl") or not hasattr(self, "model_panel"):
            return
        cfg = self.model_panel.collect_config()
        eng = cfg.get("engine_type", "ace_step")
        mname = os.path.basename(cfg.get("model_path", ""))
        self.cal_params_lbl.setText(
            "⚙ " + describe_engine_params(eng, self.fid_slider.value(), self.cre_slider.value(), model_name=mname)
        )

    def _apply_ideal_engine_preset(self):
        cfg = self.model_panel.collect_config()
        eng = cfg.get("engine_type", "ace_step")
        cap = ENGINE_CAPABILITIES.get(eng, ENGINE_CAPABILITIES["ace_step"])
        mpath = str(cfg.get("model_path") or "").lower()
        steps_ideal = (16 if "sftturbo" in mpath else (8 if "turbo" in mpath else 50)) if eng == "ace_step" else int(cap.get("ideal_steps", 20))

        self.fid_slider.setValue(int(cap.get("ideal_fidelity", 50)))
        self.cre_slider.setValue(int(cap.get("ideal_creativity", 50)))
        self.model_panel.steps_spin.setValue(steps_ideal)
        self._refresh_calibrated_params_preview()
        self.status_lbl.setText(f"🎯 {eng.upper()} için en kararlı resmi ayarlar yüklendi ({steps_ideal} adım).")

    def _on_fidelity_changed(self, val: int):
        lbl = i18n.pick("Serbest", "Free") if val < 35 else (i18n.pick("Model İdeali", "Model Ideal") if val < 65 else (i18n.pick("Yüksek Sadakat", "High Fidelity") if val < 88 else i18n.pick("Çok Sıkı", "Strict")))
        self.fid_val_lbl.setText(f"%{val} ({lbl})")
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _on_creativity_changed(self, val: int):
        lbl = i18n.pick("Kararlı / Sade", "Stable / Clean") if val < 35 else (i18n.pick("Model İdeali", "Model Ideal") if val < 68 else i18n.pick("Deneysel / Doğaçlama", "Experimental"))
        self.cre_val_lbl.setText(f"%{val} ({lbl})")
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _ask_local_llm(self, mode: str):
        if not self.llm_engine or not self.llm_engine.is_running():
            QMessageBox.information(
                self, "Yerel LLM Gerekli",
                "AI Stil / Söz yazıcısını kullanmak için önce Modeller sekmesinden bir Dil Modeli (LLM) yükleyin."
            )
            return
        port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        key = self.gateway.api_key if self.gateway else ""
        seed_txt = self.prompt_text.toPlainText().strip()
        self.ai_prompt_btn.setEnabled(False)
        self.ai_lyrics_btn.setEnabled(False)
        self.status_lbl.setText("✨ Yerel LLM müzik istemi / söz yazıyor...")
        eng_now = self.model_panel.collect_config().get("engine_type", "ace_step")
        self._ai_worker = MusicAIPromptWorker(port, key, mode, seed_txt, self.vocal_combo.currentData() or "auto", target_engine=eng_now, parent=self)
        self._ai_worker.result_ready.connect(self._on_ai_prompt_ready, Qt.ConnectionType.QueuedConnection)
        self._ai_worker.start()

    @pyqtSlot(str, str, str)
    def _on_ai_prompt_ready(self, mode: str, text: str, err: str):
        self.ai_prompt_btn.setEnabled(True)
        self.ai_lyrics_btn.setEnabled(True)
        if err:
            self.status_lbl.setText(f"⚠ AI Yazıcı hatası: {err}")
            return
        if mode == "prompt" and text:
            self.prompt_text.setPlainText(text)
            self.status_lbl.setText("✓ AI müzik tarzı istemi oluşturuldu.")
        elif mode == "lyrics" and text:
            self.lyrics_text.setPlainText(text)
            self.status_lbl.setText("✓ AI şarkı sözleri oluşturuldu.")

    def _set_console_visible(self, visible: bool):
        self.console_frame.setVisible(visible)
        self.top_log_btn.blockSignals(True)
        self.top_log_btn.setChecked(visible)
        self.top_log_btn.blockSignals(False)

    def _toggle_model_panel(self, checked: bool):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        target_w = 445 if checked else 0
        if checked:
            self.model_panel.setVisible(True)
        cur_w = self.model_panel.width() if self.model_panel.isVisible() else 0

        a1 = QPropertyAnimation(self.model_panel, b"minimumWidth")
        a1.setDuration(220); a1.setStartValue(cur_w); a1.setEndValue(target_w); a1.setEasingCurve(QEasingCurve.Type.OutCubic)
        a2 = QPropertyAnimation(self.model_panel, b"maximumWidth")
        a2.setDuration(220); a2.setStartValue(cur_w); a2.setEndValue(target_w); a2.setEasingCurve(QEasingCurve.Type.OutCubic)

        grp = QParallelAnimationGroup(self)
        grp.addAnimation(a1); grp.addAnimation(a2)
        if not checked:
            grp.finished.connect(lambda: self.model_panel.setVisible(False))
        self._drawer_anim = grp
        grp.start()
        self._update_model_pill(opened=checked)

    def _update_model_pill(self, opened: bool = None):
        is_open = self.model_dropdown_btn.isChecked() if opened is None else opened
        arrow = " ▶" if is_open else " ◀"
        self.model_dropdown_btn.setText(self.model_panel.summary_pill_text() + arrow)

    def _refresh_models(self):
        music_dir = self.config.get("paths", {}).get("music", "")
        bundles = ModelScanner.scan_media_bundles(music_dir, category="music")
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
            seen = {b["path"] for b in bundles}
            for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                if cm.get("format") == "CMF" and classify_cortiq_cmf_category(cm["path"]) == "music" and cm["path"] not in seen:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(Path(cm["path"]).parent),
                        files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                        category="music",
                        publisher=cm.get("publisher", ""),
                        model_folder=cm.get("model_folder", ""),
                        is_single_root_file=True
                    ))
                    seen.add(cm["path"])

        last_m = self.model_store.get_last_selected("music")
        self.model_panel.set_bundles(bundles, preferred_path=last_m)
        self._sync_creative_controls_for_engine()
        if last_m:
            saved = self.model_store.get_media_config("music", last_m, {})
            if saved:
                self.model_panel.apply_saved_config(saved)
                if "vocal_mode" in saved and (i := self.vocal_combo.findData(saved["vocal_mode"])) >= 0:
                    self.vocal_combo.setCurrentIndex(i)
                if "fidelity" in saved:
                    self.fid_slider.setValue(int(saved["fidelity"]))
                if "creativity" in saved:
                    self.cre_slider.setValue(int(saved["creativity"]))
                if "raw_prompt" in saved:
                    self.raw_prompt_chk.blockSignals(True)
                    self.raw_prompt_chk.setChecked(bool(saved["raw_prompt"]))
                    self.raw_prompt_chk.blockSignals(False)
                if "use_cot" in saved and hasattr(self, "cot_chk"):
                    self.cot_chk.blockSignals(True)
                    self.cot_chk.setChecked(bool(saved["use_cot"]))
                    self.cot_chk.blockSignals(False)
                if "negative_prompt" in saved and hasattr(self, "neg_prompt_edit"):
                    self.neg_prompt_edit.setText(str(saved["negative_prompt"] or ""))
                self._apply_creative_controls(saved)
        self._sync_creative_controls_for_engine()
        self._update_model_pill()

    def _rebuild_duration_options(self, engine_key: str):
        if not hasattr(self, "dur_combo"):
            return
        spec = ENGINE_SPEC_META.get(engine_key, ENGINE_SPEC_META["ace_step"])
        max_sec = int(spec["max_sec"])
        presets = list(spec.get("dur_presets") or [30, 60, 120, 180, 240])
        prev_val = int(self.dur_combo.currentData() or 0) if self.dur_combo.count() else 0

        self.dur_combo.blockSignals(True)
        self.dur_combo.clear()
        max_min_s = f"{max_sec // 60} {i18n.pick('dk', 'm')}" if max_sec % 60 == 0 else f"{max_sec / 60:.1f} {i18n.pick('dk', 'm')}"
        self.dur_combo.addItem(i18n.pick(f"Otonom (≤{max_min_s})", f"Auto (≤{max_min_s})"), 0)
        for sec in presets:
            if sec < 60:
                lbl = i18n.pick(f"{sec} sn (Loop)", f"{sec}s (Loop)")
            elif sec % 60 == 0:
                m = sec // 60
                tag = i18n.pick(" • Maks", " • Max") if sec == max_sec else ""
                lbl = i18n.pick(f"{m} dk ({sec} sn{tag})", f"{m}m ({sec}s{tag})")
            else:
                tag = i18n.pick(" • Maks", " • Max") if sec == max_sec else ""
                lbl = i18n.pick(f"{sec / 60:.1f} dk ({sec} sn{tag})", f"{sec / 60:.1f}m ({sec}s{tag})")
            self.dur_combo.addItem(lbl, sec)
        idx = self.dur_combo.findData(prev_val if prev_val <= max_sec else 0)
        self.dur_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.dur_combo.blockSignals(False)

    def _sync_creative_controls_for_engine(self):
        if not hasattr(self, "dur_combo") or not hasattr(self, "model_panel"):
            return
        eng = self.model_panel.collect_config().get("engine_type", "ace_step")
        raw_on = self.raw_prompt_chk.isChecked()
        self._rebuild_duration_options(eng)

        # BPM: ACE-Step / ACE Music V1 Flash'ta yerel JSON alanı (Ham modda bile çalışır); diğerlerinde prompta eklenir
        bpm_enabled = (eng in ("ace_step", "ace_music")) or (not raw_on)
        self.bpm_spin.setEnabled(bpm_enabled)
        self.bpm_lbl.setEnabled(bpm_enabled)
        if not bpm_enabled:
            self.bpm_spin.setToolTip(i18n.pick(
                "Ham (Raw) mod açıkken prompta otomatik BPM eklenmez.",
                "Automatic BPM injection is disabled while Raw mode is active."
            ))
        elif eng in ("ace_step", "ace_music"):
            self.bpm_spin.setToolTip(i18n.pick("ACE yerel BPM parametresi (0 = Otomatik).", "ACE native BPM parameter (0 = Auto)."))
        else:
            self.bpm_spin.setToolTip(i18n.pick("Hedef tempo — prompta otomatik eklenir (0 = Otomatik).", "Target tempo — added to prompt automatically (0 = Auto)."))

        # Müzikal Ton: LeVo 2 ve HeartMuLa'da desteklenmez; ACE-Step/ACE Music'te yerel JSON; diğerlerinde prompta eklenir
        key_supported = eng not in ("levo2", "heartmula")
        key_enabled = key_supported and ((eng in ("ace_step", "ace_music")) or (not raw_on))
        self.key_combo.setEnabled(key_enabled)
        self.key_lbl.setEnabled(key_enabled)
        if not key_supported:
            self.key_combo.setToolTip(i18n.pick(
                f"{eng.upper()} motoru müzikal ton (key) parametresini desteklemez.",
                f"{eng.upper()} does not support the musical key parameter."
            ))
        elif not key_enabled:
            self.key_combo.setToolTip(i18n.pick(
                "Ham (Raw) mod açıkken prompta otomatik müzikal ton eklenmez.",
                "Automatic musical key injection is disabled while Raw mode is active."
            ))
        elif eng in ("ace_step", "ace_music"):
            self.key_combo.setToolTip(i18n.pick("ACE yerel müzikal ton (keyscale) parametresi.", "ACE native musical key (keyscale) parameter."))
        else:
            self.key_combo.setToolTip(i18n.pick("Hedef müzikal ton — prompta otomatik eklenir.", "Target musical key — added to prompt automatically."))

        # CoT (CaptionRewrite): Yalnızca ACE-Step 1.5'te ve Ham mod kapalıyken aktif
        if hasattr(self, "cot_chk"):
            cot_en = (eng == "ace_step") and (not raw_on)
            self.cot_chk.setEnabled(cot_en)
            if not cot_en:
                self.cot_chk.setToolTip(i18n.pick(
                    "CoT genişletme yalnızca ACE-Step 1.5 motorunda (Ham mod kapalıyken) desteklenir.",
                    "CoT caption expansion is only supported by ACE-Step 1.5 (when Raw mode is off)."
                ))
            else:
                self.cot_chk.setToolTip(i18n.pick(
                    "ACE-Step Beste LLM'inin fikrinizi zenginleştirmesine izin ver (resmi HF Think/CaptionRewrite).",
                    "Allow ACE-Step Composer LM to expand your prompt (official HF Think/CaptionRewrite)."
                ))

        # Negatif İstem: Yalnızca ikilinin gerçekten okuduğu motorlarda aktif
        if hasattr(self, "neg_prompt_edit"):
            neg_en = eng in ("ace_step", "ace_music")
            self.neg_prompt_edit.setEnabled(neg_en)
            if not neg_en:
                self.neg_prompt_edit.setToolTip(i18n.pick(
                    f"{eng.upper()} motoru negatif istem parametresini desteklemez.",
                    f"{eng.upper()} does not support negative prompts."
                ))
            else:
                self.neg_prompt_edit.setToolTip(i18n.pick(
                    "Parçada istemediğiniz enstrüman, vokal veya tarzları virgülle yazın.",
                    "Comma-separated instruments, vocals, or styles to exclude."
                ))

        # Ölçü (Time Signature): ACE-Step 1.5 ve ACE Music V1 Flash'ta yerel JSON alanı
        if hasattr(self.model_panel, "timesig_combo"):
            ts_en = eng in ("ace_step", "ace_music")
            self.model_panel.timesig_combo.setEnabled(ts_en)
            if hasattr(self.model_panel, "timesig_lbl"):
                self.model_panel.timesig_lbl.setEnabled(ts_en)

        # Çift Seed (Beste LM Seed): ACE Music V1 Flash, ACE-Step 1.5, YuE 2 ve MiniMax 3 destekler
        if hasattr(self.model_panel, "lm_seed_spin"):
            lms_en = eng in ("ace_music", "ace_step", "yue2", "minimax_music")
            self.model_panel.lm_seed_spin.setEnabled(lms_en)
            if hasattr(self.model_panel, "lm_seed_lbl"):
                self.model_panel.lm_seed_lbl.setEnabled(lms_en)

        self._update_music_consistency_hint()

    def _update_music_consistency_hint(self):
        """Söz-süre yoğunluğu ve prompt/BPM/vokal çelişkilerini sol panelde canlı gösterir."""
        if not hasattr(self, "lyrics_fit_bar") or not hasattr(self, "model_panel"):
            return
        prompt = self.prompt_text.toPlainText().strip() if hasattr(self, "prompt_text") else ""
        lyrics = self.lyrics_text.toPlainText().strip() if hasattr(self, "lyrics_text") else ""
        dur = int(self.dur_combo.currentData() or 0) if hasattr(self, "dur_combo") else 0
        bpm = int(self.bpm_spin.value()) if (hasattr(self, "bpm_spin") and self.bpm_spin.isEnabled()) else 0
        vmode = self.vocal_combo.currentData() or "auto" if hasattr(self, "vocal_combo") else "auto"
        eng = self.model_panel.collect_config().get("engine_type", "ace_step")

        fit = analyze_lyrics_duration_fit(prompt, lyrics, target_dur=dur, bpm=bpm, vocal_mode=vmode, engine_key=eng)
        conflicts = detect_prompt_conflicts(prompt, lyrics, bpm=bpm, vocal_mode=vmode, target_dur=dur, engine_key=eng)
        self._last_recommended_dur = int(fit.get("recommended_sec") or 0)

        # Yalnızca söz veya çelişki varken göster
        non_dur_conflicts = [c for c in conflicts if not c["code"].startswith("duration_")]
        msgs = []
        if non_dur_conflicts:
            msgs.append("⚠ " + i18n.pick(non_dur_conflicts[0]["tr"], non_dur_conflicts[0]["en"]))
        if fit["status"] != "empty":
            s_txt = i18n.pick(fit["summary_tr"], fit["summary_en"])
            if s_txt:
                msgs.append(s_txt)

        if not msgs:
            self.lyrics_fit_bar.setVisible(False)
            return

        self.lyrics_fit_lbl.setText("  •  ".join(msgs))
        has_warn = any(c["severity"] == "warn" for c in conflicts) or fit["status"] == "tight"
        self.lyrics_fit_lbl.setStyleSheet("color: #f59e0b; font-weight: 600;" if has_warn else "")
        show_apply = (self._last_recommended_dur > 0) and (fit["status"] in ("tight", "loose") or (dur == 0 and fit["word_count"] >= 20))
        self.apply_rec_dur_btn.setVisible(show_apply)
        if show_apply:
            self.apply_rec_dur_btn.setText(i18n.pick(f"{self._last_recommended_dur} sn Uygula", f"Set {self._last_recommended_dur}s"))
        self.lyrics_fit_bar.setVisible(True)

    def _apply_recommended_duration(self):
        rec = int(getattr(self, "_last_recommended_dur", 0) or 0)
        if rec <= 0 or not hasattr(self, "dur_combo"):
            return
        best_idx = -1
        best_diff = 10 ** 9
        for i in range(self.dur_combo.count()):
            val = int(self.dur_combo.itemData(i) or 0)
            if val <= 0:
                continue
            d = abs(val - rec)
            if d < best_diff:
                best_diff = d
                best_idx = i
        if best_idx >= 0:
            self.dur_combo.setCurrentIndex(best_idx)
            chosen = int(self.dur_combo.itemData(best_idx) or 0)
            self.status_lbl.setText(i18n.pick(f"✓ Hedef süre söz yoğunluğuna göre {chosen} sn olarak ayarlandı.", f"✓ Target duration set to {chosen}s."))

    def _apply_creative_controls(self, cfg: dict):
        if not cfg or not hasattr(self, "dur_combo"):
            return
        if "duration" in cfg:
            self.dur_combo.blockSignals(True)
            if (i := self.dur_combo.findData(int(cfg["duration"] or 0))) >= 0:
                self.dur_combo.setCurrentIndex(i)
            self.dur_combo.blockSignals(False)
        if "seed" in cfg:
            self.seed_spin.blockSignals(True)
            self.seed_spin.setValue(int(cfg["seed"] if cfg["seed"] is not None else -1))
            self.seed_spin.blockSignals(False)
        if "bpm" in cfg:
            self.bpm_spin.blockSignals(True)
            self.bpm_spin.setValue(int(cfg["bpm"] or 0))
            self.bpm_spin.blockSignals(False)
        if "musical_key" in cfg:
            self.key_combo.blockSignals(True)
            if (i := self.key_combo.findData(cfg["musical_key"])) >= 0:
                self.key_combo.setCurrentIndex(i)
            self.key_combo.blockSignals(False)

    def _collect_creative_controls(self) -> dict:
        return {
            "duration": int(self.dur_combo.currentData() or 0) if hasattr(self, "dur_combo") else 0,
            "seed": int(self.seed_spin.value()) if hasattr(self, "seed_spin") else -1,
            "bpm": int(self.bpm_spin.value()) if (hasattr(self, "bpm_spin") and self.bpm_spin.isEnabled()) else 0,
            "musical_key": (self.key_combo.currentData() or "Auto") if (hasattr(self, "key_combo") and self.key_combo.isEnabled()) else "Auto",
        }

    def _on_raw_prompt_toggled(self):
        self._sync_creative_controls_for_engine()
        self._save_current_music_cfg()

    def _update_ref_capabilities_ui(self):
        if not hasattr(self, "ref_cap_lbl"):
            return
        eng = self.model_panel.collect_config().get("engine_type", "ace_step")
        cap = ENGINE_CAPABILITIES.get(eng, ENGINE_CAPABILITIES["ace_step"])
        modes = cap.get("ref_modes") or ()
        has_any = len(modes) > 0
        self.ref_btn.setEnabled(has_any)
        self.ref_mode_combo.setEnabled(has_any)
        self.ref_cap_lbl.setText(cap.get("ref_hint", ""))

    def _open_audio_analyzer(self, audio_path: str = ""):
        if not audio_path and self._current_track_id:
            t = self._find_track(self._current_track_id)
            audio_path = t.get("path", "")
        dlg = MusicAudioAnalyzerDialog(initial_audio=audio_path, parent=self)
        dlg.apply_to_studio_requested.connect(self._on_analysis_applied)
        dlg.exec()

    @pyqtSlot(dict)
    def _on_analysis_applied(self, data: dict):
        if data.get("caption"):
            self.prompt_text.setPlainText(data["caption"])
        if data.get("lyrics"):
            self.lyrics_text.setPlainText(data["lyrics"])
        if data.get("audio_path"):
            self._set_ref_audio(data["audio_path"])
        upd = {}
        if int(data.get("bpm") or 0) > 0:
            upd["bpm"] = int(data["bpm"])
        if data.get("keyscale"):
            upd["musical_key"] = data["keyscale"]
        if upd:
            self._apply_creative_controls(upd)
            self._save_current_music_cfg()
        self.status_lbl.setText("✓ Ses analizi (Stil / Söz / BPM / Ton) Müzik Studio'ya aktarıldı.")

    def _on_model_panel_changed(self):
        self._update_model_pill()
        self._sync_creative_controls_for_engine()
        self._update_ref_capabilities_ui()
        self._refresh_calibrated_params_preview()
        self._save_current_music_cfg()

    def _save_current_music_cfg(self):
        cfg = self.model_panel.collect_config()
        mpath = cfg.get("model_path", "")
        if mpath:
            cfg.update(self._collect_creative_controls())
            cfg["vocal_mode"] = self.vocal_combo.currentData() or "auto"
            cfg["fidelity"] = self.fid_slider.value()
            cfg["creativity"] = self.cre_slider.value()
            cfg["raw_prompt"] = self.raw_prompt_chk.isChecked()
            if hasattr(self, "cot_chk"):
                cfg["use_cot"] = self.cot_chk.isChecked()
            if hasattr(self, "neg_prompt_edit"):
                cfg["negative_prompt"] = self.neg_prompt_edit.text().strip()
            self.model_store.set_last_selected("music", mpath)
            clean_cfg = {k: v for k, v in cfg.items() if k not in ("backend", "dit_gpu", "lm_gpu")}
            self.model_store.save_media_config("music", mpath, clean_cfg)

    def _on_preload_clicked(self):
        cfg = self.model_panel.collect_config()
        self.model_panel.preload_btn.setEnabled(False)
        self.model_panel.preload_btn.setText("⏳ Paket belleğe ön-yükleniyor...")
        threading.Thread(target=self.engine_mgr.toggle_preload, args=(cfg,), daemon=True).start()

    @pyqtSlot(bool, str)
    def _on_preload_state(self, ready: bool, msg: str):
        self.model_panel.preload_btn.setEnabled(True)
        self.model_panel.preload_btn.setText("✓ Paket Bellekte Hazır (Tekrar Ön-Yükle)" if ready else "⚡ Paketi Bellekte Hazır Tut (Ön-Yükle)")
        self.status_lbl.setText(msg)
