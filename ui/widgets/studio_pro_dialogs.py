"""
Linux AI Studio — Pro Stüdyo & Evrensel MCP Diyalogları:
  1. SharedPoolDedupDialog  (Ortak Model Havuzu — 0 MB Symlink Tekilleştirme)
  2. RenderQueueDialog      (Toplu Üretim Kuyruğu — Photo / Music / Video)
  3. XYGridDialog           (Görsel X/Y Karşılaştırma Izgarası)
  4. DirectorStudioDialog   (AI Kısa Film Yönetmeni — Tek Fikirden MP4)
  5. LoRADatasetDialog      (Vision LLM LoRA Otomatik Etiketleyici & Veri Seti)
  6. MCPManagerDialog       (Evrensel MCP Sunucu & Araç Yöneticisi)
"""
import json
import os
import shlex
from pathlib import Path
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt, QUrl, QThread, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QVBoxLayout,
)

from core.i18n import i18n
from core.shared_pool_dedup import (
    apply_symlink_deduplication,
    format_bytes_human,
    scan_duplicate_model_files,
)
from core.render_queue import RenderQueueWorker, StudioRenderQueue
from core.photo.xy_grid import SUPPORTED_XY_AXES, XYGridRunner, parse_axis_values
from core.director_pipeline import DirectorPipelineWorker, plan_short_film_scenes
from core.lora_dataset_prep import LoRADatasetWorker
from core.mcp_client import MCPClientManager, MCP_PRESETS


_PRO_DIALOG_QSS = """
QDialog {
    background-color: #0b1220;
    color: #e2e8f0;
}
QLabel { color: #e2e8f0; }
QFrame#ProCard {
    background-color: #111c30;
    border: 1px solid #24324a;
    border-radius: 10px;
}
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QListWidget, QTableWidget {
    background-color: #0f172a;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 5px;
}
QPushButton {
    background-color: #1e293b;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 600;
}
QPushButton:hover { background-color: #2b3a55; }
QPushButton#PrimaryBtn {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
}
QPushButton#PrimaryBtn:hover { background-color: #1d4ed8; }
QPushButton#DangerBtn {
    background-color: #7f1d1d;
    border: 1px solid #dc2626;
    color: #fee2e2;
}
QPushButton#SuccessBtn {
    background-color: #166534;
    border: 1px solid #22c55e;
    color: #dcfce7;
}
"""


# =============================================================================
# 1. ORTAK MODEL HAVUZU (SYMLINK DEDUP) DİYALOĞU
# =============================================================================

class _DedupScanWorker(QThread):
    scan_done = pyqtSignal(dict)

    def __init__(self, roots: List[str], min_mb: int = 50, parent=None):
        super().__init__(parent)
        self.roots = roots
        self.min_mb = min_mb

    def run(self):
        res = scan_duplicate_model_files(self.roots, min_size_bytes=self.min_mb * 1024 * 1024)
        self.scan_done.emit(res)


class SharedPoolDedupDialog(QDialog):
    """Aynı VAE / Encoder / Model kopyalarını SHA256 ile bulup 0 MB symlink ile tekilleştirir."""

    def __init__(self, search_roots: List[str], parent=None):
        super().__init__(parent)
        self.search_roots = list(search_roots or [])
        self._scan_result: Dict = {}
        self._worker: Optional[_DedupScanWorker] = None
        self.setWindowTitle(i18n.pick("🔗 Ortak Model Havuzu (Symlink Dedup)", "🔗 Shared Model Pool (Symlink Dedup)"))
        self.resize(740, 500)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(i18n.pick(
            "<b>🔗 Akıllı Ortak Bileşen Havuzu (0 MB Symlink Tekilleştirme)</b><br>"
            "<span style='color:#94a3b8'>Farklı model klasörlerine indirilmiş birebir aynı VAE, Dil Kodlayıcı (Qwen/T5/CLIP) "
            "veya model dosyalarını SHA256 ile tespit eder; tek ana kopya bırakıp diğerlerini 0 MB sembolik bağlantıya çevirir.</span>",
            "<b>🔗 Smart Shared Component Pool (0 MB Symlink Deduplication)</b><br>"
            "<span style='color:#94a3b8'>Detects byte-identical VAE, Text Encoder (Qwen/T5/CLIP), or model files across folders via SHA256 "
            "and replaces duplicates with 0 MB symlinks without breaking any model bundle.</span>",
        ))
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        bar = QHBoxLayout()
        self.btn_scan = QPushButton(i18n.pick("🔍 Kopyaları Tara (SHA256)", "🔍 Scan Duplicates (SHA256)"))
        self.btn_scan.setObjectName("PrimaryBtn")
        self.btn_scan.clicked.connect(self._start_scan)
        self.btn_apply = QPushButton(i18n.pick("⚡ Symlink ile Tekilleştir", "⚡ Deduplicate with Symlinks"))
        self.btn_apply.setObjectName("SuccessBtn")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_dedup)
        self.lbl_summary = QLabel(i18n.pick("Taramaya hazır.", "Ready to scan."))
        self.lbl_summary.setStyleSheet("color: #93c5fd; font-weight: 600;")
        bar.addWidget(self.btn_scan)
        bar.addWidget(self.btn_apply)
        bar.addWidget(self.lbl_summary, 1)
        lay.addLayout(bar)

        self.list_groups = QListWidget()
        lay.addWidget(self.list_groups, 1)

        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

    def _start_scan(self):
        self.btn_scan.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.list_groups.clear()
        self.lbl_summary.setText(i18n.pick("⏳ Büyük model dosyaları taranıyor...", "⏳ Scanning large model files..."))
        self._worker = _DedupScanWorker(self.search_roots, min_mb=50, parent=self)
        self._worker.scan_done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, res: dict):
        self.btn_scan.setEnabled(True)
        self._scan_result = res or {}
        groups = self._scan_result.get("groups") or []
        reclaim = int(self._scan_result.get("reclaimable_bytes") or 0)
        scanned = int(self._scan_result.get("scanned_files") or 0)
        if not groups:
            self.lbl_summary.setText(i18n.pick(
                f"✅ {scanned} dosya tarandı — yinelenen büyük kopya bulunamadı.",
                f"✅ Scanned {scanned} files — no duplicate large files found.",
            ))
            return
        self.lbl_summary.setText(i18n.pick(
            f"💾 {len(groups)} yinelenen grup bulundu • Kurtarılabilir alan: {format_bytes_human(reclaim)}",
            f"💾 Found {len(groups)} duplicate groups • Reclaimable space: {format_bytes_human(reclaim)}",
        ))
        for g in groups:
            txt = (
                f"📦 {g['filename']}  ({format_bytes_human(g['size_bytes'])})  —  "
                f"Tasarruf: {format_bytes_human(g['reclaimable_bytes'])}\n"
                f"   ✓ Ana kopya: {g['canonical']}\n"
                + "\n".join(f"   🔗 Symlink olacak: {d}" for d in g["duplicates"])
            )
            self.list_groups.addItem(QListWidgetItem(txt))
        self.btn_apply.setEnabled(True)

    def _apply_dedup(self):
        groups = self._scan_result.get("groups") or []
        if not groups:
            return
        ans = QMessageBox.question(
            self,
            i18n.pick("Symlink Tekilleştirme Onayı", "Confirm Symlink Deduplication"),
            i18n.pick(
                f"{len(groups)} gruptaki yinelenen dosyalar ana kopyaya sembolik bağlantı (symlink) olarak "
                f"dönüştürülecek ({format_bytes_human(self._scan_result.get('reclaimable_bytes', 0))} disk tasarrufu). Devam edilsin mi?",
                f"Duplicate files in {len(groups)} groups will be replaced with symlinks to the canonical copy "
                f"(saving {format_bytes_human(self._scan_result.get('reclaimable_bytes', 0))}). Proceed?",
            ),
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        res = apply_symlink_deduplication(groups)
        QMessageBox.information(
            self,
            i18n.pick("Tekilleştirme Tamamlandı", "Deduplication Complete"),
            i18n.pick(
                f"✅ {res['linked_count']} dosya symlink'e çevrildi!\n💾 Kurtarılan disk alanı: {format_bytes_human(res['freed_bytes'])}",
                f"✅ Converted {res['linked_count']} files to symlinks!\n💾 Disk space freed: {format_bytes_human(res['freed_bytes'])}",
            ),
        )
        self._start_scan()


# =============================================================================
# 2. STÜDYO TOPLU ÜRETİM KUYRUĞU (BATCH RENDER QUEUE) DİYALOĞU
# =============================================================================

class RenderQueueDialog(QDialog):
    """Görsel / Müzik / Video işlerini sıraya alıp arka planda tek tek üretir."""

    def __init__(
        self,
        queue: Optional[StudioRenderQueue] = None,
        default_kind: str = "photo",
        current_params: Optional[Dict] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.queue = queue or StudioRenderQueue()
        self.default_kind = default_kind
        self.current_params = dict(current_params or {})
        self._worker: Optional[RenderQueueWorker] = None
        self.setWindowTitle(i18n.pick("📋 Stüdyo Toplu Üretim Kuyruğu", "📋 Studio Batch Render Queue"))
        self.resize(820, 560)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()
        self._refresh_table()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        top = QLabel(i18n.pick(
            "<b>📋 Stüdyo Toplu Üretim Kuyruğu (Gece Boyu Sıralı Üretim)</b><br>"
            "<span style='color:#94a3b8'>Her satıra ayrı bir prompt yazıp topluca kuyruğa ekleyebilir veya mevcut stüdyo ayarını ekleyip GPU'yu yormadan sırayla ürettirebilirsiniz.</span>",
            "<b>📋 Studio Batch Render Queue (Sequential Overnight Rendering)</b><br>"
            "<span style='color:#94a3b8'>Add one prompt per line or enqueue your current studio settings to render sequentially without overloading VRAM.</span>",
        ))
        top.setWordWrap(True)
        lay.addWidget(top)

        add_card = QFrame()
        add_card.setObjectName("ProCard")
        al = QVBoxLayout(add_card)
        row1 = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("🎨 Görsel (Photo)", "photo")
        self.kind_combo.addItem("🎵 Müzik (Music)", "music")
        self.kind_combo.addItem("🎬 Video (Video)", "video")
        idx = self.kind_combo.findData(self.default_kind)
        if idx >= 0:
            self.kind_combo.setCurrentIndex(idx)
        row1.addWidget(QLabel(i18n.pick("Stüdyo:", "Studio:")))
        row1.addWidget(self.kind_combo)
        btn_add_cur = QPushButton(i18n.pick("➕ Mevcut Ayarı Ekle", "➕ Add Current Studio Job"))
        btn_add_cur.clicked.connect(self._add_current_job)
        btn_add_cur.setEnabled(bool(self.current_params))
        row1.addWidget(btn_add_cur)
        row1.addStretch(1)
        al.addLayout(row1)

        self.batch_prompts = QPlainTextEdit()
        self.batch_prompts.setMaximumHeight(88)
        self.batch_prompts.setPlaceholderText(i18n.pick(
            "Toplu eklemek için her satıra bir prompt yazın...\nÖrn:\nCyberpunk Istanbul at neon dusk, rain reflections\nSnowy Cappadocia hot air balloons at sunrise",
            "Enter one prompt per line for batch enqueue...",
        ))
        al.addWidget(self.batch_prompts)

        btn_add_lines = QPushButton(i18n.pick("➕ Satırları Kuyruğa Ekle", "➕ Enqueue Lines"))
        btn_add_lines.clicked.connect(self._add_batch_lines)
        al.addWidget(btn_add_lines, alignment=Qt.AlignmentFlag.AlignRight)
        lay.addWidget(add_card)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            i18n.pick("Tür", "Type"),
            i18n.pick("Başlık / Prompt", "Title / Prompt"),
            i18n.pick("Durum", "Status"),
            i18n.pick("İlerleme", "Progress"),
            i18n.pick("Çıktı / Hata", "Output / Error"),
        ])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        lay.addWidget(self.table, 1)

        self.lbl_status = QLabel(i18n.pick("Kuyruk beklemede.", "Queue idle."))
        self.lbl_status.setStyleSheet("color: #93c5fd;")
        lay.addWidget(self.lbl_status)

        ctrl = QHBoxLayout()
        self.btn_start = QPushButton(i18n.pick("▶ Kuyruğu Başlat", "▶ Start Queue"))
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self._start_queue)
        self.btn_pause = QPushButton(i18n.pick("⏸ Duraklat", "⏸ Pause"))
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_stop = QPushButton(i18n.pick("⏹ Durdur", "⏹ Stop"))
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_queue)
        self.btn_remove = QPushButton(i18n.pick("🗑 Seçiliyi Sil", "🗑 Remove Selected"))
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_clear = QPushButton(i18n.pick("🧹 Bitenleri Temizle", "🧹 Clear Finished"))
        self.btn_clear.clicked.connect(self._clear_finished)
        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)

        for b in (self.btn_start, self.btn_pause, self.btn_stop, self.btn_remove, self.btn_clear):
            ctrl.addWidget(b)
        ctrl.addStretch(1)
        ctrl.addWidget(btn_close)
        lay.addLayout(ctrl)

    def _add_current_job(self):
        if not self.current_params:
            return
        k = self.kind_combo.currentData() or self.default_kind
        title = str(self.current_params.get("prompt") or f"{k.upper()} job")[:72]
        self.queue.enqueue(k, title, self.current_params)
        self._refresh_table()

    def _add_batch_lines(self):
        lines = [ln.strip() for ln in self.batch_prompts.toPlainText().splitlines() if ln.strip()]
        if not lines:
            return
        k = self.kind_combo.currentData() or self.default_kind
        self.queue.enqueue_batch_prompts(k, lines, self.current_params)
        self.batch_prompts.clear()
        self._refresh_table()

    def _refresh_table(self):
        jobs = self.queue.list_jobs()
        self.table.setRowCount(len(jobs))
        for r, j in enumerate(jobs):
            it_k = QTableWidgetItem(str(j.get("kind", "")).upper())
            it_k.setData(Qt.ItemDataRole.UserRole, j["id"])
            self.table.setItem(r, 0, it_k)
            self.table.setItem(r, 1, QTableWidgetItem(str(j.get("title", ""))))
            self.table.setItem(r, 2, QTableWidgetItem(str(j.get("status", ""))))
            self.table.setItem(r, 3, QTableWidgetItem(f"{int(j.get('progress', 0))}%"))
            out_txt = os.path.basename(j.get("output_path", "")) if j.get("output_path") else str(j.get("error", ""))[:80]
            self.table.setItem(r, 4, QTableWidgetItem(out_txt))

    def _start_queue(self):
        if self._worker and self._worker.isRunning():
            return
        if not self.queue.next_pending():
            self.lbl_status.setText(i18n.pick("Bekleyen iş yok.", "No pending jobs."))
            return
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_stop.setEnabled(True)
        self._worker = RenderQueueWorker(self.queue, parent=self)
        self._worker.job_started.connect(lambda jid, t: (self.lbl_status.setText(f"▶ {t}"), self._refresh_table()))
        self._worker.job_progress.connect(lambda jid, p, m: (self.lbl_status.setText(f"[{p}%] {m}"), self._refresh_table()))
        self._worker.job_finished.connect(lambda jid, ok, p, m: self._refresh_table())
        self._worker.queue_finished.connect(self._on_queue_done)
        self._worker.start()

    def _toggle_pause(self):
        if not self._worker or not self._worker.isRunning():
            return
        nxt = not self._worker.is_paused()
        self._worker.request_pause(nxt)
        self.btn_pause.setText(i18n.pick("▶ Devam Et", "▶ Resume") if nxt else i18n.pick("⏸ Duraklat", "⏸ Pause"))

    def _stop_queue(self):
        if self._worker and self._worker.isRunning():
            self._worker.request_stop()
            self.lbl_status.setText(i18n.pick("⏹ Kuyruk durduruluyor...", "⏹ Stopping queue..."))

    def _on_queue_done(self, done_cnt: int, fail_cnt: int):
        self.btn_start.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText(i18n.pick("⏸ Duraklat", "⏸ Pause"))
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText(i18n.pick(
            f"✅ Kuyruk tamamlandı • Başarılı: {done_cnt} • Hatalı: {fail_cnt}",
            f"✅ Queue completed • Done: {done_cnt} • Failed: {fail_cnt}",
        ))
        self._refresh_table()

    def _remove_selected(self):
        row = self.table.currentRow()
        if row < 0:
            return
        it = self.table.item(row, 0)
        if it:
            self.queue.remove_job(str(it.data(Qt.ItemDataRole.UserRole) or ""))
            self._refresh_table()

    def _clear_finished(self):
        self.queue.clear_finished()
        self._refresh_table()


# =============================================================================
# 3. GÖRSEL X/Y KARŞILAŞTIRMA IZGARASI DİYALOĞU
# =============================================================================

class XYGridDialog(QDialog):
    """Aynı seed ile X × Y parametre kombinasyonlarını üretip tek etiketli PNG'de karşılaştırır."""

    grid_created = pyqtSignal(str)

    def __init__(self, base_params: Dict, parent=None):
        super().__init__(parent)
        self.base_params = dict(base_params or {})
        self._worker: Optional[XYGridRunner] = None
        self._last_png = ""
        self.setWindowTitle(i18n.pick("📐 Görsel X/Y Karşılaştırma Izgarası", "📐 Photo X/Y Comparison Grid"))
        self.resize(740, 560)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(i18n.pick(
            "<b>📐 X/Y Parametre Karşılaştırma Izgarası</b><br>"
            "<span style='color:#94a3b8'>Aynı prompt ve aynı seed ile CFG, Adım (Steps), Sampler veya LoRA ağırlıklarını yan yana karşılaştıran etiketli PNG oluşturur.</span>",
            "<b>📐 X/Y Parameter Comparison Grid</b><br>"
            "<span style='color:#94a3b8'>Generates a labeled comparison PNG across CFG, Steps, Sampler, or LoRA weights using the exact same prompt and seed.</span>",
        ))
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        form = QFormLayout()
        self.x_axis = QComboBox()
        self.y_axis = QComboBox()
        for k, lbl in SUPPORTED_XY_AXES.items():
            if k != "none":
                self.x_axis.addItem(lbl, k)
            self.y_axis.addItem(lbl, k)
        self.x_axis.setCurrentIndex(0)  # cfg_scale
        self.y_axis.setCurrentIndex(self.y_axis.findData("steps"))

        self.x_vals = QLineEdit("1.0, 2.5, 4.0")
        self.y_vals = QLineEdit("8, 16")
        form.addRow(i18n.pick("X Ekseni:", "X Axis:"), self.x_axis)
        form.addRow(i18n.pick("X Değerleri (virgülle):", "X Values (comma-separated):"), self.x_vals)
        form.addRow(i18n.pick("Y Ekseni:", "Y Axis:"), self.y_axis)
        form.addRow(i18n.pick("Y Değerleri (virgülle):", "Y Values (comma-separated):"), self.y_vals)
        lay.addLayout(form)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        lay.addWidget(self.prog)

        self.lbl_info = QLabel(i18n.pick("Hazır.", "Ready."))
        self.lbl_info.setStyleSheet("color: #93c5fd;")
        lay.addWidget(self.lbl_info)

        self.preview_lbl = QLabel(i18n.pick("Karşılaştırma ızgarası burada görünecek.", "Comparison grid preview will appear here."))
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setMinimumHeight(240)
        self.preview_lbl.setStyleSheet("background:#0f172a; border:1px solid #334155; border-radius:8px; color:#64748b;")
        lay.addWidget(self.preview_lbl, 1)

        btns = QHBoxLayout()
        self.btn_run = QPushButton(i18n.pick("🚀 X/Y Izgarasını Üret", "🚀 Generate X/Y Grid"))
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._start_grid)
        self.btn_stop = QPushButton(i18n.pick("⏹ Durdur", "⏹ Stop"))
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(lambda: self._worker.request_stop() if self._worker else None)
        self.btn_open = QPushButton(i18n.pick("🖼 Dosyayı Aç", "🖼 Open PNG"))
        self.btn_open.setEnabled(False)
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self._last_png)) if self._last_png else None)
        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)
        btns.addWidget(self.btn_run)
        btns.addWidget(self.btn_stop)
        btns.addWidget(self.btn_open)
        btns.addStretch(1)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

    def _start_grid(self):
        if not self.base_params.get("model_path"):
            QMessageBox.warning(self, "Model", i18n.pick("Önce Görsel Studio'da geçerli bir model seçin.", "Select a valid model in Photo Studio first."))
            return
        xa = self.x_axis.currentData()
        ya = self.y_axis.currentData()
        xv = parse_axis_values(xa, self.x_vals.text())
        yv = parse_axis_values(ya, self.y_vals.text()) if ya != "none" else [None]

        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_open.setEnabled(False)
        self.prog.setValue(0)
        self._worker = XYGridRunner(self.base_params, xa, xv, ya, yv, parent=self)
        self._worker.cell_progress.connect(self._on_prog)
        self._worker.grid_finished.connect(self._on_done)
        self._worker.start()

    def _on_prog(self, idx: int, total: int, lbl: str):
        pct = int(round((idx / float(max(1, total))) * 100))
        self.prog.setValue(pct)
        self.lbl_info.setText(f"⏳ ({idx}/{total}) {lbl}")

    def _on_done(self, ok: bool, png_path: str, msg: str):
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_info.setText(("✅ " if ok else "⚠ ") + msg)
        if ok and png_path and os.path.isfile(png_path):
            self._last_png = png_path
            self.btn_open.setEnabled(True)
            pm = QPixmap(png_path)
            if not pm.isNull():
                self.preview_lbl.setPixmap(pm.scaled(680, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.grid_created.emit(png_path)


# =============================================================================
# 4. AI KISA FİLM YÖNETMENİ DİYALOĞU
# =============================================================================

class _DirectorPlanWorker(QThread):
    plan_ready = pyqtSignal(dict)

    def __init__(self, idea: str, num_scenes: int, style: str, gateway_url: str, api_key: str, model_name: str, parent=None):
        super().__init__(parent)
        self.idea = idea
        self.num_scenes = num_scenes
        self.style = style
        self.gateway_url = gateway_url
        self.api_key = api_key
        self.model_name = model_name

    def run(self):
        plan = plan_short_film_scenes(
            idea=self.idea,
            num_scenes=self.num_scenes,
            language=i18n.current_lang or "tr",
            gateway_url=self.gateway_url,
            api_key=self.api_key,
            model_name=self.model_name,
            style=self.style,
        )
        self.plan_ready.emit(plan)


class DirectorStudioDialog(QDialog):
    """Tek cümlelik hikaye fikrinden sahne senaryosu -> görsel -> video/Ken Burns -> müzik -> MP4 üretir."""

    def __init__(self, gateway_url: str = "", api_key: str = "", model_name: str = "", parent=None):
        super().__init__(parent)
        self.gateway_url = gateway_url
        self.api_key = api_key
        self.model_name = model_name
        self._plan: Dict = {}
        self._plan_worker: Optional[_DirectorPlanWorker] = None
        self._run_worker: Optional[DirectorPipelineWorker] = None
        self._last_mp4 = ""
        self.setWindowTitle(i18n.pick("🎬 AI Kısa Film Yönetmeni", "🎬 AI Short-Film Director"))
        self.resize(840, 620)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(i18n.pick(
            "<b>🎬 AI Kısa Film Yönetmeni (Tek Fikirden Bitmiş MP4)</b><br>"
            "<span style='color:#94a3b8'>1. Yerel LLM sahne senaryosunu yazar → 2. Görsel Studio ana kareleri çizer → "
            "3. Video Studio I2V (veya ffmpeg Ken Burns) hareketlendirir → 4. Müzik/TTS + altyazı ile final MP4 montajlanır.</span>",
            "<b>🎬 AI Short-Film Director (From 1 Idea to Finished MP4)</b><br>"
            "<span style='color:#94a3b8'>1. Local LLM writes storyboard → 2. Photo Studio renders keyframes → "
            "3. Video I2V (or ffmpeg Ken Burns) animates → 4. Music/TTS + SRT subtitles stitched into final MP4.</span>",
        ))
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        row_idea = QHBoxLayout()
        self.idea_input = QLineEdit()
        self.idea_input.setPlaceholderText(i18n.pick(
            "Film fikrinizi yazın (örn: Yağmurlu siberpunk İstanbul'da kayıp bir robotun gün doğumuna yolculuğu)...",
            "Enter your short-film idea...",
        ))
        self.scenes_spin = QSpinBox()
        self.scenes_spin.setRange(2, 10)
        self.scenes_spin.setValue(4)
        self.scenes_spin.setSuffix(i18n.pick(" sahne", " scenes"))
        self.style_combo = QComboBox()
        for st in ("Cinematic", "Photorealistic", "Cyberpunk", "Anime", "Oil Painting", "Sci-Fi Noir"):
            self.style_combo.addItem(st)
        self.btn_plan = QPushButton(i18n.pick("✨ Senaryo Yaz", "✨ Write Storyboard"))
        self.btn_plan.setObjectName("PrimaryBtn")
        self.btn_plan.clicked.connect(self._generate_plan)

        row_idea.addWidget(self.idea_input, 1)
        row_idea.addWidget(self.scenes_spin)
        row_idea.addWidget(self.style_combo)
        row_idea.addWidget(self.btn_plan)
        lay.addLayout(row_idea)

        self.plan_editor = QPlainTextEdit()
        self.plan_editor.setPlaceholderText(i18n.pick(
            "Senaryo JSON burada oluşturulur — üretimden önce sahne prompt'larını ve anlatıları serbestçe düzenleyebilirsiniz.",
            "Storyboard JSON appears here — freely edit prompts & narrations before rendering.",
        ))
        lay.addWidget(self.plan_editor, 1)

        opts = QHBoxLayout()
        self.chk_i2v = QCheckBox(i18n.pick("🎬 Video I2V kullan (yoksa ffmpeg Ken Burns)", "🎬 Use Video I2V (else ffmpeg Ken Burns)"))
        self.chk_music = QCheckBox(i18n.pick("🎵 Özgün Film Müziği Bestele", "🎵 Compose Original Soundtrack"))
        self.chk_tts = QCheckBox(i18n.pick("🗣️ Yerel TTS Dış Ses (espeak-ng)", "🗣️ Local TTS Voiceover (espeak-ng)"))
        self.chk_tts.setChecked(True)
        opts.addWidget(self.chk_i2v)
        opts.addWidget(self.chk_music)
        opts.addWidget(self.chk_tts)
        opts.addStretch(1)
        lay.addLayout(opts)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        lay.addWidget(self.prog)

        self.lbl_status = QLabel(i18n.pick("Önce bir fikir yazıp 'Senaryo Yaz'a tıklayın.", "Enter an idea and click 'Write Storyboard'."))
        self.lbl_status.setStyleSheet("color: #93c5fd;")
        lay.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        self.btn_render = QPushButton(i18n.pick("🎬 Kısa Filmi Çek & Montajla", "🎬 Render & Assemble Short Film"))
        self.btn_render.setObjectName("SuccessBtn")
        self.btn_render.clicked.connect(self._start_film)
        self.btn_stop = QPushButton(i18n.pick("⏹ Durdur", "⏹ Stop"))
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(lambda: self._run_worker.request_stop() if self._run_worker else None)
        self.btn_play = QPushButton(i18n.pick("▶ Final MP4'ü Aç", "▶ Open Final MP4"))
        self.btn_play.setEnabled(False)
        self.btn_play.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self._last_mp4)) if self._last_mp4 else None)
        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)
        btns.addWidget(self.btn_render)
        btns.addWidget(self.btn_stop)
        btns.addWidget(self.btn_play)
        btns.addStretch(1)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

    def _generate_plan(self):
        idea = self.idea_input.text().strip()
        if not idea:
            QMessageBox.warning(self, "Fikir", i18n.pick("Lütfen bir film fikri yazın.", "Please enter a film idea."))
            return
        self.btn_plan.setEnabled(False)
        self.lbl_status.setText(i18n.pick("⏳ Yerel LLM sahne senaryosunu yazıyor...", "⏳ Local LLM writing storyboard..."))
        self._plan_worker = _DirectorPlanWorker(
            idea=idea,
            num_scenes=self.scenes_spin.value(),
            style=self.style_combo.currentText(),
            gateway_url=self.gateway_url,
            api_key=self.api_key,
            model_name=self.model_name,
            parent=self,
        )
        self._plan_worker.plan_ready.connect(self._on_plan_ready)
        self._plan_worker.start()

    def _on_plan_ready(self, plan: dict):
        self.btn_plan.setEnabled(True)
        self._plan = plan
        self.plan_editor.setPlainText(json.dumps(plan, ensure_ascii=False, indent=2))
        self.lbl_status.setText(i18n.pick(
            f"✅ {len(plan.get('scenes', []))} sahnelik senaryo hazır! İsterseniz düzenleyip filmi başlatın.",
            f"✅ {len(plan.get('scenes', []))} scenes ready! Edit if desired and start rendering.",
        ))

    def _start_film(self):
        txt = self.plan_editor.toPlainText().strip()
        if not txt:
            self._generate_plan()
            return
        try:
            plan = json.loads(txt)
        except Exception as exc:
            QMessageBox.warning(self, "JSON", f"Geçersiz senaryo JSON: {exc}")
            return
        self.btn_render.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_play.setEnabled(False)
        self.prog.setValue(0)
        self._run_worker = DirectorPipelineWorker(
            plan=plan,
            use_video_i2v=self.chk_i2v.isChecked(),
            use_music=self.chk_music.isChecked(),
            use_tts=self.chk_tts.isChecked(),
            language=i18n.current_lang or "tr",
            parent=self,
        )
        self._run_worker.stage_progress.connect(lambda p, m: (self.prog.setValue(p), self.lbl_status.setText(m)))
        self._run_worker.film_finished.connect(self._on_film_done)
        self._run_worker.start()

    def _on_film_done(self, ok: bool, mp4_path: str, srt_path: str, msg: str):
        self.btn_render.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText(("✅ " if ok else "⚠ ") + msg)
        if ok and mp4_path and os.path.isfile(mp4_path):
            self._last_mp4 = mp4_path
            self.btn_play.setEnabled(True)


# =============================================================================
# 5. VISION LLM LORA VERİ SETİ & OTOMATİK ETİKETLEYİCİ DİYALOĞU
# =============================================================================

class LoRADatasetDialog(QDialog):
    """Görsel klasörünü kırpıp yeniden boyutlandırır ve Vision LLM ile LoRA .txt etiketleri yazar."""

    def __init__(self, gateway_url: str = "", api_key: str = "", model_name: str = "", parent=None):
        super().__init__(parent)
        self.gateway_url = gateway_url
        self.api_key = api_key
        self.model_name = model_name
        self._worker: Optional[LoRADatasetWorker] = None
        self._out_dir = ""
        self.setWindowTitle(i18n.pick("🎨 LoRA Veri Seti & Vision LLM Otomatik Etiketleyici", "🎨 LoRA Dataset & Vision LLM Auto-Captioner"))
        self.resize(740, 520)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(i18n.pick(
            "<b>🎨 Vision LLM Otomatik Etiketleyici & LoRA Veri Seti Hazırlayıcı</b><br>"
            "<span style='color:#94a3b8'>Ham görselleri seçtiğiniz çözünürlüğe (512/768/1024) kırpar, yüklü yerel Vision LLM ile her görsel için "
            "Kohya_ss / ai-toolkit uyumlu <code>.txt</code> eğitim açıklaması üretir.</span>",
            "<b>🎨 Vision LLM Auto-Captioner & LoRA Dataset Prep</b><br>"
            "<span style='color:#94a3b8'>Crops/resizes raw images to 512/768/1024 and uses your loaded local Vision LLM to write "
            "Kohya_ss / ai-toolkit ready <code>.txt</code> captions.</span>",
        ))
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        form = QFormLayout()
        r_src = QHBoxLayout()
        self.src_edit = QLineEdit()
        btn_src = QPushButton("📂")
        btn_src.setFixedWidth(40)
        btn_src.clicked.connect(self._pick_src)
        r_src.addWidget(self.src_edit, 1)
        r_src.addWidget(btn_src)
        form.addRow(i18n.pick("Kaynak Görsel Klasörü:", "Source Image Folder:"), r_src)

        r_dst = QHBoxLayout()
        self.dst_edit = QLineEdit(str(Path.home() / "Pictures" / "LinuxAIStudio_LoRA_Dataset"))
        btn_dst = QPushButton("📂")
        btn_dst.setFixedWidth(40)
        btn_dst.clicked.connect(self._pick_dst)
        r_dst.addWidget(self.dst_edit, 1)
        r_dst.addWidget(btn_dst)
        form.addRow(i18n.pick("Çıktı Veri Seti Klasörü:", "Output Dataset Folder:"), r_dst)

        self.trigger_edit = QLineEdit()
        self.trigger_edit.setPlaceholderText(i18n.pick("Örn: ohwx_style, my_character (opsiyonel)", "e.g. ohwx_style, my_character (optional)"))
        form.addRow(i18n.pick("Tetikleyici Kelime (Trigger):", "Trigger Word:"), self.trigger_edit)

        self.size_combo = QComboBox()
        for sz in (512, 768, 1024):
            self.size_combo.addItem(f"{sz} × {sz}", sz)
        self.size_combo.setCurrentIndex(2)
        form.addRow(i18n.pick("Hedef Çözünürlük:", "Target Resolution:"), self.size_combo)

        self.style_combo = QComboBox()
        self.style_combo.addItem(i18n.pick("Doğal Dil (FLUX / Qwen / SD3.5)", "Natural Language (FLUX / Qwen / SD3.5)"), "natural")
        self.style_combo.addItem(i18n.pick("Etiket Listesi (SDXL / Pony / Anime)", "Tag List (SDXL / Pony / Anime)"), "tags")
        form.addRow(i18n.pick("Açıklama Stili:", "Caption Style:"), self.style_combo)

        self.chk_vision = QCheckBox(i18n.pick("👁️ Yüklü Yerel Vision LLM ile Otomatik Açıklama Yaz", "👁️ Auto-caption with loaded local Vision LLM"))
        self.chk_vision.setChecked(bool(self.gateway_url))
        form.addRow("", self.chk_vision)
        lay.addLayout(form)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        lay.addWidget(self.prog)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        lay.addWidget(self.log_box, 1)

        btns = QHBoxLayout()
        self.btn_run = QPushButton(i18n.pick("🚀 Veri Setini Hazırla", "🚀 Build LoRA Dataset"))
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._start_prep)
        self.btn_open = QPushButton(i18n.pick("📂 Klasörü Aç", "📂 Open Folder"))
        self.btn_open.setEnabled(False)
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self._out_dir)) if self._out_dir else None)
        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)
        btns.addWidget(self.btn_run)
        btns.addWidget(self.btn_open)
        btns.addStretch(1)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

    def _pick_src(self):
        d = QFileDialog.getExistingDirectory(self, i18n.pick("Kaynak Görsel Klasörü Seç", "Select Source Image Folder"))
        if d:
            self.src_edit.setText(d)

    def _pick_dst(self):
        d = QFileDialog.getExistingDirectory(self, i18n.pick("Çıktı Klasörü Seç", "Select Output Folder"))
        if d:
            self.dst_edit.setText(d)

    def _start_prep(self):
        src = self.src_edit.text().strip()
        dst = self.dst_edit.text().strip()
        if not src or not os.path.isdir(src):
            QMessageBox.warning(self, "Klasör", i18n.pick("Geçerli bir kaynak görsel klasörü seçin.", "Please select a valid source image folder."))
            return
        self.btn_run.setEnabled(False)
        self.btn_open.setEnabled(False)
        self.log_box.clear()
        self._worker = LoRADatasetWorker(
            src_dir=src,
            dst_dir=dst,
            target_size=int(self.size_combo.currentData() or 1024),
            trigger_word=self.trigger_edit.text().strip(),
            caption_style=str(self.style_combo.currentData() or "natural"),
            gateway_url=self.gateway_url,
            api_key=self.api_key,
            model_name=self.model_name,
            use_vision_llm=self.chk_vision.isChecked(),
            parent=self,
        )
        self._worker.progress.connect(self._on_prog)
        self._worker.finished_dataset.connect(self._on_done)
        self._worker.start()

    def _on_prog(self, cur: int, tot: int, name: str):
        self.prog.setValue(int(round((cur / float(max(1, tot))) * 100)))
        self.log_box.appendPlainText(f"[{cur}/{tot}] {name}")

    def _on_done(self, res: dict):
        self.btn_run.setEnabled(True)
        if not res.get("ok"):
            self.log_box.appendPlainText(f"⚠ {res.get('error', 'Error')}")
            return
        self._out_dir = res.get("output_dir", "")
        self.btn_open.setEnabled(bool(self._out_dir))
        self.log_box.appendPlainText(
            f"\n✅ {res.get('count', 0)} görsel + .txt etiketi hazır!\n"
            f"👁️ Vision LLM: {res.get('vision_llm_captioned', 0)} • Yedek: {res.get('fallback_captioned', 0)}\n"
            f"📂 {self._out_dir}"
        )


# =============================================================================
# 6. EVRENSEL MCP (MODEL CONTEXT PROTOCOL) SUNUCU YÖNETİCİSİ DİYALOĞU
# =============================================================================

class MCPManagerDialog(QDialog):
    """Harici MCP sunucularını ekler, test eder ve yerel LLM sohbetine bağlar."""

    def __init__(self, mcp_mgr: MCPClientManager, parent=None):
        super().__init__(parent)
        self.mcp_mgr = mcp_mgr
        self.setWindowTitle(i18n.pick("🔌 Evrensel MCP Sunucuları (Model Context Protocol)", "🔌 Universal MCP Servers (Model Context Protocol)"))
        self.resize(820, 580)
        self.setStyleSheet(_PRO_DIALOG_QSS)
        self._init_ui()
        self._reload_lists()

    def _init_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        hdr = QLabel(i18n.pick(
            "<b>🔌 Evrensel MCP İstemcisi (JSON-RPC 2.0 Stdio)</b><br>"
            "<span style='color:#94a3b8'>Obsidian, GitHub, Home Assistant, Blender, SQLite veya kendi özel MCP sunucularınızı ekleyin. "
            "Bağlanan tüm araçlar yerel dil modelinin sohbetine otomatik olarak eklenir!</span>",
            "<b>🔌 Universal MCP Client (JSON-RPC 2.0 Stdio)</b><br>"
            "<span style='color:#94a3b8'>Connect Obsidian, GitHub, Home Assistant, Blender, SQLite, or any custom stdio MCP server. "
            "Discovered tools are exposed automatically to your local LLM in Chat!</span>",
        ))
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        # Hazır Şablon Satırı
        prow = QHBoxLayout()
        self.preset_combo = QComboBox()
        for p in MCP_PRESETS:
            self.preset_combo.addItem(f"{p['name']} — {p['description'][:54]}", p["id"])
        btn_preset = QPushButton(i18n.pick("📥 Şablonu Doldur", "📥 Load Preset"))
        btn_preset.clicked.connect(self._load_preset)
        prow.addWidget(QLabel(i18n.pick("Hazır Şablon:", "Preset:")))
        prow.addWidget(self.preset_combo, 1)
        prow.addWidget(btn_preset)
        lay.addLayout(prow)

        # Sunucu Ekle / Düzenle Kartı
        form_card = QFrame()
        form_card.setObjectName("ProCard")
        fl = QFormLayout(form_card)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("Örn: My SQLite / Obsidian")
        self.ed_cmd = QLineEdit()
        self.ed_cmd.setPlaceholderText("npx / uvx / python3 / /usr/local/bin/my-mcp")
        self.ed_args = QLineEdit()
        self.ed_args.setPlaceholderText("-y @modelcontextprotocol/server-filesystem /home/user/Documents")
        self.ed_env = QLineEdit()
        self.ed_env.setPlaceholderText("KEY=VALUE, KEY2=VALUE2 (opsiyonel)")
        fl.addRow(i18n.pick("Sunucu Adı:", "Server Name:"), self.ed_name)
        fl.addRow(i18n.pick("Komut (Binary):", "Command:"), self.ed_cmd)
        fl.addRow(i18n.pick("Argümanlar:", "Arguments:"), self.ed_args)
        fl.addRow(i18n.pick("Ortam Değişkenleri:", "Environment:"), self.ed_env)

        add_btns = QHBoxLayout()
        btn_save = QPushButton(i18n.pick("💾 Sunucuyu Kaydet", "💾 Save Server"))
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save_server)
        btn_test = QPushButton(i18n.pick("🧪 Bağlantıyı Test Et", "🧪 Test Connection"))
        btn_test.clicked.connect(self._test_current_form)
        add_btns.addWidget(btn_save)
        add_btns.addWidget(btn_test)
        add_btns.addStretch(1)
        fl.addRow("", add_btns)
        lay.addWidget(form_card)

        mid = QHBoxLayout()
        left_col = QVBoxLayout()
        left_col.addWidget(QLabel(i18n.pick("<b>Kayıtlı MCP Sunucuları</b>", "<b>Configured MCP Servers</b>")))
        self.server_list = QListWidget()
        left_col.addWidget(self.server_list, 1)
        s_btns = QHBoxLayout()
        btn_toggle = QPushButton(i18n.pick("⏯ Aç / Kapat", "⏯ Toggle"))
        btn_toggle.clicked.connect(self._toggle_selected)
        btn_del = QPushButton(i18n.pick("🗑 Sil", "🗑 Delete"))
        btn_del.setObjectName("DangerBtn")
        btn_del.clicked.connect(self._delete_selected)
        s_btns.addWidget(btn_toggle)
        s_btns.addWidget(btn_del)
        left_col.addLayout(s_btns)

        right_col = QVBoxLayout()
        right_col.addWidget(QLabel(i18n.pick("<b>Keşfedilen Canlı Araçlar (Sohbete Ekli)</b>", "<b>Discovered Live Tools (Active in Chat)</b>")))
        self.tools_list = QListWidget()
        right_col.addWidget(self.tools_list, 1)

        mid.addLayout(left_col, 1)
        mid.addLayout(right_col, 1)
        lay.addLayout(mid, 1)

        self.lbl_status = QLabel(i18n.pick("Hazır.", "Ready."))
        self.lbl_status.setStyleSheet("color: #93c5fd;")
        lay.addWidget(self.lbl_status)

        foot = QHBoxLayout()
        btn_connect = QPushButton(i18n.pick("🔌 Etkin Sunuculara Bağlan & Araçları Yenile", "🔌 Connect Enabled & Refresh Tools"))
        btn_connect.setObjectName("SuccessBtn")
        btn_connect.clicked.connect(self._connect_all)
        btn_close = QPushButton(i18n.pick("Kapat", "Close"))
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_connect)
        foot.addStretch(1)
        foot.addWidget(btn_close)
        lay.addLayout(foot)

    def _load_preset(self):
        pid = self.preset_combo.currentData()
        p = next((x for x in MCP_PRESETS if x["id"] == pid), None)
        if not p:
            return
        self.ed_name.setText(p["name"])
        self.ed_cmd.setText(p["command"])
        self.ed_args.setText(" ".join(shlex.quote(a) for a in p["args"]))
        self.ed_env.setText(", ".join(f"{k}={v}" for k, v in (p.get("env") or {}).items()))

    def _parse_form(self) -> Dict:
        name = self.ed_name.text().strip()
        cmd = self.ed_cmd.text().strip()
        try:
            args = shlex.split(self.ed_args.text().strip()) if self.ed_args.text().strip() else []
        except ValueError:
            args = self.ed_args.text().strip().split()
        env = {}
        for part in self.ed_env.text().split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    env[k.strip()] = v.strip()
        return {"id": name, "name": name, "command": cmd, "args": args, "env": env}

    def _save_server(self):
        d = self._parse_form()
        if not d["name"] or not d["command"]:
            QMessageBox.warning(self, "MCP", i18n.pick("Sunucu adı ve komutu zorunludur.", "Server name and command are required."))
            return
        self.mcp_mgr.store.upsert_server(d["id"], d["name"], d["command"], d["args"], d["env"], enabled=True)
        self._reload_lists()
        self.lbl_status.setText(f"💾 Kaydedildi: {d['name']}")

    def _test_current_form(self):
        d = self._parse_form()
        if not d["command"]:
            return
        self.lbl_status.setText(f"🧪 Test ediliyor: {d['command']}...")
        ok, tools, err = self.mcp_mgr.test_server_config(d)
        if ok:
            names = ", ".join(t.get("name", "") for t in tools[:8])
            self.lbl_status.setText(f"✅ Bağlantı başarılı! {len(tools)} araç bulundu: {names}")
        else:
            self.lbl_status.setText(f"⚠ Bağlantı hatası: {err}")

    def _toggle_selected(self):
        it = self.server_list.currentItem()
        if not it:
            return
        sid = str(it.data(Qt.ItemDataRole.UserRole) or "")
        cur = next((s for s in self.mcp_mgr.store.list_servers() if s["id"] == sid), None)
        if cur:
            self.mcp_mgr.store.set_enabled(sid, not cur.get("enabled", True))
            self._reload_lists()

    def _delete_selected(self):
        it = self.server_list.currentItem()
        if not it:
            return
        sid = str(it.data(Qt.ItemDataRole.UserRole) or "")
        self.mcp_mgr.store.remove_server(sid)
        self._reload_lists()

    def _connect_all(self):
        self.lbl_status.setText(i18n.pick("🔌 Etkin MCP sunucularına bağlanılıyor...", "🔌 Connecting enabled MCP servers..."))
        status = self.mcp_mgr.connect_enabled_servers()
        self._reload_lists()
        ok_cnt = sum(1 for v in status.values() if v.get("ok"))
        tot_tools = len(self.mcp_mgr.get_openai_tools())
        self.lbl_status.setText(i18n.pick(
            f"✅ {ok_cnt}/{len(status)} MCP sunucusu aktif • Sohbette kullanılabilir araç: {tot_tools}",
            f"✅ {ok_cnt}/{len(status)} MCP servers active • Tools exposed to Chat: {tot_tools}",
        ))

    def _reload_lists(self):
        self.server_list.clear()
        errs = self.mcp_mgr.get_server_errors()
        for s in self.mcp_mgr.store.list_servers():
            st = "🟢" if s.get("enabled") else "⚪"
            err_tag = f"  ⚠ {errs[s['id']][:40]}" if s["id"] in errs else ""
            it = QListWidgetItem(f"{st} {s['name']}  ({s['command']} {' '.join(s.get('args', []))[:40]}){err_tag}")
            it.setData(Qt.ItemDataRole.UserRole, s["id"])
            self.server_list.addItem(it)

        self.tools_list.clear()
        for t in self.mcp_mgr.list_discovered_tools():
            self.tools_list.addItem(QListWidgetItem(f"🔧 {t['exposed_name']}\n   {t['description'][:90]}"))
