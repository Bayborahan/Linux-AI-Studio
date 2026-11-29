import os
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFileDialog, QCheckBox, QTextEdit, QTabWidget, QFrame,
    QMessageBox, QApplication
)
from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from core.i18n import i18n
from core.music.analyzer import MusicAudioAnalyzerWorker, abc_to_midi


class MusicAudioAnalyzerDialog(QDialog):
    """
    Herhangi bir ses dosyasından yerel C++ motorlarla:
      - ABC Nota & Akorlar (yue-transcribe / SheetSage2) + .abc / .mid dışa aktarma
      - Stil / Prompt, Şarkı Sözleri (Vokal), BPM ve Müzikal Ton (ace-understand)
    çıkarıp tek tıkla Müzik Studio'ya aktaran diyalog.
    """
    apply_to_studio_requested = pyqtSignal(dict)

    def __init__(self, initial_audio: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.pick("🎼 Sesten Nota, Söz ve Stil Analizi", "🎼 Audio to Score, Lyrics & Style Analysis"))
        self.resize(740, 580)
        self._audio_path = initial_audio
        self._worker = None
        self._last_res = {}
        self._init_ui()
        if initial_audio and os.path.isfile(initial_audio):
            self._set_audio(initial_audio)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.file_lbl = QLabel(i18n.pick("Henüz ses dosyası seçilmedi.", "No audio file selected yet."))
        self.file_lbl.setProperty("role", "mono-path")
        self.file_lbl.setWordWrap(True)
        pick_btn = QPushButton(i18n.pick("📂 Ses Dosyası Seç...", "📂 Select Audio File..."))
        pick_btn.clicked.connect(self._pick_audio)
        top.addWidget(self.file_lbl, 1)
        top.addWidget(pick_btn)
        root.addLayout(top)

        opts = QHBoxLayout()
        self.chk_understand = QCheckBox(i18n.pick("🎧 Stil, Sözler (Vokal), BPM & Ton (ace-understand)", "🎧 Style, Lyrics, BPM & Key (ace-understand)"))
        self.chk_understand.setChecked(True)
        self.chk_transcribe = QCheckBox(i18n.pick("🎼 Melodi & Akor Notası ABC/MIDI (yue-transcribe)", "🎼 Melody & Chords ABC/MIDI (yue-transcribe)"))
        self.chk_transcribe.setChecked(True)
        opts.addWidget(self.chk_understand)
        opts.addWidget(self.chk_transcribe)
        opts.addStretch()
        root.addLayout(opts)

        act_row = QHBoxLayout()
        self.run_btn = QPushButton(i18n.pick("▶ Analizi Başlat", "▶ Start Analysis"))
        self.run_btn.setProperty("class", "primary-btn")
        self.run_btn.clicked.connect(self._start_analysis)
        self.status_lbl = QLabel(i18n.pick("Hazır", "Ready"))
        self.status_lbl.setProperty("role", "model-meta")
        act_row.addWidget(self.run_btn)
        act_row.addWidget(self.status_lbl, 1)
        root.addLayout(act_row)

        self.tabs = QTabWidget()

        # Sekme 1: Stil, BPM, Ton & Şarkı Sözleri
        t1 = QFrame()
        l1 = QVBoxLayout(t1)
        self.meta_lbl = QLabel("BPM: —  •  Ton: —  •  Dil: —")
        self.meta_lbl.setProperty("role", "section-title")
        l1.addWidget(self.meta_lbl)
        l1.addWidget(QLabel("Algılanan Stil / Prompt:"))
        self.caption_edit = QTextEdit()
        self.caption_edit.setFixedHeight(90)
        l1.addWidget(self.caption_edit)
        l1.addWidget(QLabel("Çıkarılan Vokal / Şarkı Sözleri:"))
        self.lyrics_edit = QTextEdit()
        l1.addWidget(self.lyrics_edit, 1)
        self.tabs.addTab(t1, i18n.pick("🎧 Stil && Vokal Sözleri", "🎧 Style && Lyrics"))

        # Sekme 2: ABC Nota & Akorlar + MIDI Dışa Aktarma
        t2 = QFrame()
        l2 = QVBoxLayout(t2)
        n_bar = QHBoxLayout()
        n_bar.addWidget(QLabel("ABC Nota & Akor Çıktısı (SheetSage2):"))
        n_bar.addStretch()
        b_cp = QPushButton("Kopyala"); b_cp.setProperty("class", "mini-btn"); b_cp.clicked.connect(lambda: QApplication.clipboard().setText(self.abc_edit.toPlainText()))
        b_abc = QPushButton("⬇ .abc Kaydet"); b_abc.setProperty("class", "mini-btn"); b_abc.clicked.connect(self._save_abc)
        b_mid = QPushButton("🎹 .mid (MIDI) Dışa Aktar"); b_mid.setProperty("class", "primary-btn"); b_mid.clicked.connect(self._export_midi)
        for wb in (b_cp, b_abc, b_mid):
            n_bar.addWidget(wb)
        l2.addLayout(n_bar)

        self.abc_edit = QTextEdit()
        self.abc_edit.setObjectName("TerminalBox")
        l2.addWidget(self.abc_edit, 1)
        self.tabs.addTab(t2, i18n.pick("🎼 Nota && Akor (ABC / MIDI)", "🎼 Score && Chords (ABC / MIDI)"))

        root.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        self.notes_lbl = QLabel("")
        self.notes_lbl.setProperty("role", "model-meta")
        self.notes_lbl.setWordWrap(True)
        foot.addWidget(self.notes_lbl, 1)

        self.apply_btn = QPushButton(i18n.pick("✨ Müzik Studio'ya Aktar", "✨ Apply to Music Studio"))
        self.apply_btn.setProperty("class", "primary-btn")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply_to_studio)
        close_btn = QPushButton(i18n.pick("Kapat", "Close"))
        close_btn.clicked.connect(self.close)
        foot.addWidget(self.apply_btn)
        foot.addWidget(close_btn)
        root.addLayout(foot)

    def _pick_audio(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Analiz Edilecek Ses Dosyası", os.path.expanduser("~/Music"), "Audio (*.wav *.mp3 *.ogg *.flac)")
        if fp:
            self._set_audio(fp)

    def _set_audio(self, fp: str):
        self._audio_path = fp
        self.file_lbl.setText(fp)

    def _start_analysis(self):
        if not self._audio_path or not os.path.isfile(self._audio_path):
            self._pick_audio()
            if not self._audio_path:
                return
        if not (self.chk_understand.isChecked() or self.chk_transcribe.isChecked()):
            return
        self.run_btn.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self.status_lbl.setText("⏳ Analiz başlatılıyor...")
        self._worker = MusicAudioAnalyzerWorker(
            self._audio_path,
            do_understand=self.chk_understand.isChecked(),
            do_transcribe=self.chk_transcribe.isChecked(),
            parent=self
        )
        self._worker.progress.connect(self.status_lbl.setText, Qt.ConnectionType.QueuedConnection)
        self._worker.finished_analysis.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        self._worker.start()

    @pyqtSlot(dict, str)
    def _on_finished(self, res: dict, err: str):
        self.run_btn.setEnabled(True)
        self._last_res = res
        if err:
            self.status_lbl.setText(f"⚠ Hata: {err}")
            return
        self.caption_edit.setPlainText(res.get("caption", ""))
        self.lyrics_edit.setPlainText(res.get("lyrics", ""))
        self.abc_edit.setPlainText(res.get("abc_score", ""))
        bpm = res.get("bpm") or "—"
        ks = res.get("keyscale") or "—"
        lg = res.get("vocal_language") or "—"
        self.meta_lbl.setText(f"BPM: {bpm}  •  Ton: {ks}  •  Dil: {lg}")
        self.notes_lbl.setText(" | ".join(res.get("notes") or []))
        self.status_lbl.setText("✓ Analiz tamamlandı.")
        self.apply_btn.setEnabled(bool(res.get("caption") or res.get("lyrics") or res.get("bpm")))
        if res.get("abc_score") and not res.get("caption"):
            self.tabs.setCurrentIndex(1)

    def _save_abc(self):
        txt = self.abc_edit.toPlainText().strip()
        if not txt:
            return
        stem = Path(self._audio_path).stem if self._audio_path else "score"
        fp, _ = QFileDialog.getSaveFileName(self, "ABC Nota Kaydet", os.path.expanduser(f"~/Music/{stem}.abc"), "ABC Notation (*.abc)")
        if fp:
            Path(fp).write_text(txt + "\n", encoding="utf-8")

    def _export_midi(self):
        txt = self.abc_edit.toPlainText().strip()
        if not txt:
            return
        stem = Path(self._audio_path).stem if self._audio_path else "melody"
        fp, _ = QFileDialog.getSaveFileName(self, "MIDI Dosyası Kaydet", os.path.expanduser(f"~/Music/{stem}.mid"), "MIDI (*.mid)")
        if not fp:
            return
        if not fp.lower().endswith(".mid"):
            fp += ".mid"
        ok, msg = abc_to_midi(txt, fp)
        self.status_lbl.setText(msg)
        if not ok:
            QMessageBox.warning(self, "MIDI Dönüşüm", msg)

    def _apply_to_studio(self):
        payload = {
            "audio_path": self._audio_path,
            "caption": self.caption_edit.toPlainText().strip(),
            "lyrics": self.lyrics_edit.toPlainText().strip(),
            "bpm": int(self._last_res.get("bpm") or 0),
            "keyscale": self._last_res.get("keyscale", ""),
        }
        self.apply_to_studio_requested.emit(payload)
        self.accept()
