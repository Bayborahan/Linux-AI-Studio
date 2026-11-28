import os
import time
import threading
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QComboBox, QSplitter, QFrame, QTabWidget,
    QProgressBar, QFileDialog
)
from PyQt6.QtGui import QPixmap
from PyQt6.QtCore import Qt, pyqtSlot
from core.cortiq_engine import CortiqEngineManager
from core.config_manager import ConfigManager

class CortiqStudioView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.config = ConfigManager()
        self.engine_mgr = CortiqEngineManager()
        self.engine_mgr.inference_progress.connect(self._on_progress)
        self.engine_mgr.text_token_received.connect(self._on_text_token)
        self.engine_mgr.media_generated.connect(self._on_media_generated)
        self.engine_mgr.inference_finished.connect(self._on_finished)
        self._init_ui()

    def _init_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Sol Kontrol Paneli
        ctrl_panel = QFrame()
        ctrl_panel.setProperty("class", "settings-group")
        ctrl_panel.setMinimumWidth(380)
        ctrl_panel.setMaximumWidth(460)
        c_layout = QVBoxLayout(ctrl_panel)
        c_layout.setSpacing(10)

        header = QLabel("<b>Cortiq Çoklu Görev (.cmf) Stüdyosu</b>")
        header.setStyleSheet("font-size: 16px; color: #78aeed;")
        c_layout.addWidget(header)

        # Model (.cmf) Seçimi
        c_layout.addWidget(QLabel("Aktif .cmf Model Dosyası:"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_model_selected)
        c_layout.addWidget(self.model_combo)

        # Model Metadata Bilgi Kartı
        self.meta_box = QFrame()
        self.meta_box.setStyleSheet("background-color: #171717; border-radius: 6px; padding: 8px;")
        m_layout = QVBoxLayout(self.meta_box)
        self.meta_type_lbl = QLabel("Model Türü: -")
        self.meta_type_lbl.setStyleSheet("color: #5af78e; font-weight: bold;")
        self.meta_size_lbl = QLabel("Boyut: -")
        self.meta_size_lbl.setStyleSheet("color: #a0a0a0; font-size: 11px;")
        m_layout.addWidget(self.meta_type_lbl)
        m_layout.addWidget(self.meta_size_lbl)
        c_layout.addWidget(self.meta_box)

        # Görev Türü Seçici
        c_layout.addWidget(QLabel("Yürütülecek Görev:"))
        self.task_combo = QComboBox()
        self.task_combo.addItem("Metin / Sohbet & Kodlama (text_chat)", "text_chat")
        self.task_combo.addItem("Görsel Üretimi (image_gen)", "image_gen")
        self.task_combo.addItem("Müzik & Ses Sentezi (music_gen)", "music_gen")
        self.task_combo.addItem("Video Üretimi (video_gen)", "video_gen")
        c_layout.addWidget(self.task_combo)

        # Donanım Backend
        h_hw = QHBoxLayout()
        h_hw.addWidget(QLabel("Hızlandırıcı:"))
        self.backend_combo = QComboBox()
        self.backend_combo.addItem("Vulkan (Evrensel GPU)", "vulkan")
        self.backend_combo.addItem("CPU (AVX-512/AVX2)", "cpu")
        self.backend_combo.addItem("CUDA (NVIDIA)", "cuda")
        h_hw.addWidget(self.backend_combo)
        c_layout.addLayout(h_hw)

        # Prompt Alanı
        c_layout.addWidget(QLabel("Girdi / İstem (Prompt):"))
        self.prompt_text = QTextEdit()
        self.prompt_text.setFixedHeight(100)
        self.prompt_text.setPlaceholderText(".cmf modeline vereceğiniz talimat veya istem...")
        self.prompt_text.setText("Linux için yüksek performanslı lokal yapay zeka mimarisi tasarla.")
        c_layout.addWidget(self.prompt_text)

        # Çalıştır Butonu
        self.run_btn = QPushButton("Cortiq Modelini Çalıştır")
        self.run_btn.setProperty("class", "primary-btn")
        self.run_btn.setFixedHeight(42)
        self.run_btn.clicked.connect(self._start_cortiq_task)
        c_layout.addWidget(self.run_btn)

        # İlerleme Çubuğu ve Durum
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(10)
        self.progress_bar.setTextVisible(False)
        c_layout.addWidget(self.progress_bar)

        self.status_lbl = QLabel("Durum: Hazır")
        self.status_lbl.setStyleSheet("color: #888888; font-size: 11px;")
        c_layout.addWidget(self.status_lbl)

        c_layout.addStretch()
        splitter.addWidget(ctrl_panel)

        # Sağ Çıktı Paneli (Sekmeli Çoklu Ortam Görüntüleyici)
        output_panel = QFrame()
        out_layout = QVBoxLayout(output_panel)
        out_layout.setContentsMargins(12, 12, 12, 12)

        self.out_tabs = QTabWidget()

        # Sekme 1: Metin Yanıtı
        self.text_out = QTextEdit()
        self.text_out.setReadOnly(True)
        self.text_out.setPlaceholderText("Model metin yanıtı burada akacaktır...")
        self.out_tabs.addTab(self.text_out, "Metin / Yanıt")

        # Sekme 2: Üretilen Görsel
        self.image_display = QLabel("Görsel çıktısı bekleniyor...")
        self.image_display.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_display.setStyleSheet("background-color: #111111; border-radius: 8px; color: #666666;")
        self.out_tabs.addTab(self.image_display, "Görsel Çıktı")

        # Sekme 3: Ses & Video
        self.media_out_lbl = QLabel("Medya (Ses / Video) çıktısı bekleniyor...")
        self.media_out_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.media_out_lbl.setStyleSheet("background-color: #111111; border-radius: 8px; color: #666666;")
        self.out_tabs.addTab(self.media_out_lbl, "Ses & Video Çıktı")

        out_layout.addWidget(self.out_tabs)
        splitter.addWidget(output_panel)

        root.addWidget(splitter)
        self._refresh_cmf_models()

    def _refresh_cmf_models(self):
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        self.model_combo.clear()
        found = False
        if os.path.exists(cortiq_dir):
            for f in os.listdir(cortiq_dir):
                if f.endswith(".cmf"):
                    self.model_combo.addItem(f, os.path.join(cortiq_dir, f))
                    found = True

        if not found:
            # Örnek CMF yer tutucu
            sample_cmf = os.path.join(cortiq_dir, "Omni_Multimodal_v1.cmf") if cortiq_dir else "Omni_v1.cmf"
            self.model_combo.addItem("Omni_Multimodal_v1.cmf (Örnek Model)", sample_cmf)

        self._on_model_selected()

    def _on_model_selected(self):
        cmf_path = self.model_combo.currentData()
        if not cmf_path:
            return
        meta = CortiqEngineManager.parse_cmf_metadata(cmf_path)
        self.meta_type_lbl.setText(f"Tür: {meta['type']}")
        self.meta_size_lbl.setText(f"Dosya: {meta['name']} ({meta['size_gb']} GB)")

    def _start_cortiq_task(self):
        cmf_path = self.model_combo.currentData()
        task = self.task_combo.currentData()
        prompt = self.prompt_text.toPlainText().strip()
        backend = self.backend_combo.currentData()

        # Örnek CMF dosyası yoksa otomatik bir boş dosya oluşturup testi sağla
        if cmf_path and not os.path.exists(cmf_path):
            try:
                os.makedirs(os.path.dirname(cmf_path), exist_ok=True)
                with open(cmf_path, "w") as f:
                    f.write('{"cmf_header": {"type": "Omni Multimodal CMF", "quant": "Q4_K"}}')
            except Exception:
                pass

        out_dir = os.path.expanduser("~/Documents/LinuxAIStudio/Outputs")
        os.makedirs(out_dir, exist_ok=True)

        self.text_out.clear()
        self.run_btn.setEnabled(False)
        self.progress_bar.setValue(10)
        self.status_lbl.setText("Cortiq motoru yürütülüyor...")

        if task == "text_chat":
            self.out_tabs.setCurrentIndex(0)
        elif task == "image_gen":
            self.out_tabs.setCurrentIndex(1)
        else:
            self.out_tabs.setCurrentIndex(2)

        threading.Thread(
            target=self.engine_mgr.run_inference,
            args=(cmf_path, task, prompt, out_dir, backend),
            daemon=True
        ).start()

    @pyqtSlot(int, str)
    def _on_progress(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.status_lbl.setText(msg)

    @pyqtSlot(str)
    def _on_text_token(self, token: str):
        self.text_out.moveCursor(self.text_out.textCursor().MoveOperation.End)
        self.text_out.insertPlainText(token)

    @pyqtSlot(str, str)
    def _on_media_generated(self, m_type: str, f_path: str):
        if m_type == "image" and os.path.exists(f_path):
            pix = QPixmap(f_path)
            self.image_display.setPixmap(
                pix.scaled(self.image_display.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
            self.out_tabs.setCurrentIndex(1)
        else:
            self.media_out_lbl.setText(f"Oluşturulan Medya ({m_type.upper()}):\n{f_path}")
            self.out_tabs.setCurrentIndex(2)

    @pyqtSlot(bool, str)
    def _on_finished(self, success: bool, msg: str):
        self.run_btn.setEnabled(True)
        self.progress_bar.setValue(100 if success else 0)
        self.status_lbl.setText(msg)
