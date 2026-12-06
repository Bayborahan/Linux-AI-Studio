import os
import subprocess
from PyQt6.QtWidgets import QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QProgressBar
from PyQt6.QtCore import Qt, pyqtSignal
from core.gguf_metadata import format_size_bytes
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon
from core.hf.catalog import resolve_download_target_dir
from core.hf.file_roles import describe_hf_file


def _fmt_num(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


class HFModelCard(QFrame):
    """Hugging Face keşif listesi model kartı."""
    def __init__(self, item: dict, on_click, is_selected: bool = False, parent=None):
        super().__init__(parent)
        self.setProperty("class", "model-card-selected" if is_selected else "model-card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.item = item
        self.on_click = on_click

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        name_lbl = QLabel(item["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        top.addWidget(name_lbl, 1)

        if item.get("gated"):
            g_lbl = QLabel(i18n.pick("🔒 Token Gerekli", "🔒 Token Required"))
            g_lbl.setProperty("class", "cap-chip-audio")
            top.addWidget(g_lbl)

        if item.get("author"):
            pub_lbl = QLabel(item["author"])
            pub_lbl.setProperty("class", "badge")
            top.addWidget(pub_lbl)
        layout.addLayout(top)

        meta_parts = [
            f"⬇ {_fmt_num(item.get('downloads', 0))}",
            f"❤ {_fmt_num(item.get('likes', 0))}",
        ]
        if item.get("last_modified"):
            meta_parts.append(f"{i18n.pick('Güncelleme', 'Updated')}: {item['last_modified']}")
        if item.get("pipeline_tag"):
            meta_parts.append(item["pipeline_tag"])

        meta_lbl = QLabel("   •   ".join(meta_parts))
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        layout.addWidget(meta_lbl)

        fmts = item.get("formats") or {}
        chips = []
        if fmts.get("gguf"): chips.append(("GGUF", "cap-chip-tech"))
        if fmts.get("cmf"): chips.append(("CMF (Cortiq)", "cap-chip-think"))
        if fmts.get("onnx"): chips.append(("ONNX", "cap-chip-vision"))
        if fmts.get("safetensors"): chips.append(("SafeTensors", "cap-chip-tool"))
        if fmts.get("addon"): chips.append(("LoRA / VAE", "cap-chip-audio"))

        if chips:
            crow = QHBoxLayout()
            crow.setSpacing(6)
            for txt, cls in chips:
                c = QLabel(txt)
                c.setProperty("class", cls)
                crow.addWidget(c)
            crow.addStretch()
            layout.addLayout(crow)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.on_click(self.item)


class HFFileRow(QFrame):
    """Sağ çekmecedeki tekil quant / dosya satırı + donanım sığma rozeti + 4x İndir butonu."""
    download_clicked = pyqtSignal(dict)

    def __init__(self, f_info: dict, category: str, repo_id: str, hw_budget: tuple, is_ideal: bool = False, parent=None):
        super().__init__(parent)
        self.setProperty("class", "hf-file-row")
        self.f_info = f_info

        vram_gb, ram_gb = hw_budget
        size_gb = (f_info.get("size_bytes") or 0) / (1024 ** 3)

        # Zaten yerel diskte indirilmiş mi? (salt-okunur kontrol — klasör OLUŞTURMA!)
        t_dir = resolve_download_target_dir(
            category, repo_id, f_info.get("format", ""), quant_subdir=f_info.get("subdir") or "", create=False
        )
        parts = f_info.get("parts") or []
        already_local = t_dir.is_dir() and bool(parts) and all((t_dir / os.path.basename(p["rpath"])).is_file() for p in parts)

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(8)

        role_info = describe_hf_file(
            f_info["display_name"],
            rpath=f_info.get("rpath", ""),
            category=category,
            quant=f_info.get("quant", ""),
            fmt=f_info.get("format", ""),
        )

        left = QVBoxLayout()
        left.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setSpacing(5)

        q_chip = QLabel(f_info.get("quant") or f_info.get("format") or "MODEL")
        q_chip.setProperty("class", "cap-chip-tech")
        if role_info.get("quant_hint"):
            q_chip.setToolTip(role_info["quant_hint"])
        title_row.addWidget(q_chip)

        role_chip = QLabel(role_info["role_label"])
        role_chip.setProperty("class", role_info["role_cls"])
        title_row.addWidget(role_chip)

        name_lbl = QLabel(f_info["display_name"])
        name_lbl.setProperty("role", "meter-device-name")
        name_lbl.setWordWrap(True)
        title_row.addWidget(name_lbl, 1)
        left.addLayout(title_row)

        desc_parts = [role_info["role_desc"]]
        if role_info.get("quant_hint"):
            desc_parts.append(f"Quant: {role_info['quant_hint']}")
        desc_lbl = QLabel(" • ".join(desc_parts))
        desc_lbl.setProperty("role", "model-meta")
        desc_lbl.setWordWrap(True)
        left.addWidget(desc_lbl)

        info_parts = [f_info.get("size_str", "—"), f_info.get("format", "")]
        if f_info.get("parts_count", 1) > 1:
            info_parts.append(f"{f_info['parts_count']} {i18n.pick('parça', 'parts')}")

        # Donanım sığma tahmini
        if size_gb > 0:
            if vram_gb > 0 and size_gb <= vram_gb * 0.85:
                fit_txt, fit_cls = i18n.pick("✓ GPU'ya Sığar", "✓ Fits on GPU"), "cap-chip-tool"
            elif f_info.get("format") == "CMF" and size_gb <= ram_gb * 1.35:
                fit_txt, fit_cls = "⚡ CMF mmap", "cap-chip-think"
            elif size_gb <= (vram_gb + ram_gb) * 0.85:
                fit_txt, fit_cls = i18n.pick("⚡ Hibrit GPU+RAM", "⚡ Hybrid GPU+RAM"), "cap-chip-vision"
            else:
                fit_txt, fit_cls = i18n.pick("⚠ Büyük", "⚠ Large"), "cap-chip-audio"
        else:
            fit_txt, fit_cls = "", ""

        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        m_lbl = QLabel(" • ".join(x for x in info_parts if x))
        m_lbl.setProperty("role", "model-meta")
        sub_row.addWidget(m_lbl)
        if fit_txt:
            fc = QLabel(fit_txt)
            fc.setProperty("class", fit_cls)
            sub_row.addWidget(fc)
        if is_ideal:
            ideal_chip = QLabel(i18n.tr("hf.ideal_quant_badge", "⭐ Sistemin İçin İdeal"))
            ideal_chip.setProperty("class", "cap-chip-think")
            sub_row.addWidget(ideal_chip)
        sub_row.addStretch()
        left.addLayout(sub_row)
        row.addLayout(left, 1)

        self.dl_btn = QPushButton(i18n.pick("İndirildi ✓", "Downloaded ✓") if already_local else i18n.pick("İndir (6x)", "Download (6x)"))
        if not already_local:
            self.dl_btn.setIcon(load_svg_icon("music_download.svg", "#ffffff", 13))
        self.dl_btn.setProperty("class", "mini-btn" if already_local else "primary-btn")
        self.dl_btn.setFixedHeight(32)
        self.dl_btn.setEnabled(not already_local)
        self.dl_btn.clicked.connect(self._on_clicked)
        row.addWidget(self.dl_btn)

    def _on_clicked(self):
        self.dl_btn.setEnabled(False)
        self.dl_btn.setText(i18n.pick("⏳ Kuyruğa Eklendi", "⏳ Queued"))
        self.download_clicked.emit(self.f_info)


class HFDownloadCard(QFrame):
    """İndirmeler sekmesindeki canlı 6x indirme kartı."""
    pause_clicked = pyqtSignal(str)
    resume_clicked = pyqtSignal(str)
    cancel_clicked = pyqtSignal(str)
    remove_clicked = pyqtSignal(str)
    open_model_clicked = pyqtSignal(str, str)  # (category, primary_file_path)

    def __init__(self, task: dict, parent=None):
        super().__init__(parent)
        self.setProperty("class", "model-card")
        self.task_id = task["task_id"]
        self.task_category = task.get("category", "llm")
        self.target_dir = task.get("target_dir", "")
        self._task_parts = list(task.get("parts") or [])
        self._last_status = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_lbl = QLabel(task["display_name"])
        self.name_lbl.setProperty("role", "model-name")
        self.name_lbl.setWordWrap(True)
        top.addWidget(self.name_lbl, 1)

        cat_b = QLabel(f"{task.get('category', '').upper()} • {task.get('format', '')}")
        cat_b.setProperty("class", "badge")
        top.addWidget(cat_b)

        self.status_badge = QLabel("")
        self.status_badge.setProperty("class", "badge")
        top.addWidget(self.status_badge)
        layout.addLayout(top)

        self.repo_lbl = QLabel(f"{task.get('repo_id', '')}  →  {self.target_dir}")
        self.repo_lbl.setProperty("role", "model-meta")
        self.repo_lbl.setWordWrap(True)
        layout.addWidget(self.repo_lbl)

        self.bar = QProgressBar()
        self.bar.setProperty("class", "load-progress-bar")
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(20)
        self.bar.setTextVisible(True)
        layout.addWidget(self.bar)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.detail_lbl = QLabel("")
        self.detail_lbl.setProperty("role", "model-meta")
        btns.addWidget(self.detail_lbl, 1)

        self.pause_btn = QPushButton(i18n.pick("Duraklat", "Pause"))
        self.pause_btn.setIcon(load_svg_icon("music_pause.svg", "#cbd5e1", 12))
        self.pause_btn.setProperty("class", "mini-btn")
        self.pause_btn.clicked.connect(lambda: self.pause_clicked.emit(self.task_id))

        self.resume_btn = QPushButton(i18n.pick("Devam Et", "Resume"))
        self.resume_btn.setIcon(load_svg_icon("music_play.svg", "#ffffff", 12))
        self.resume_btn.setProperty("class", "primary-btn")
        self.resume_btn.clicked.connect(lambda: self.resume_clicked.emit(self.task_id))

        self.cancel_btn = QPushButton(i18n.pick("İptal", "Cancel"))
        self.cancel_btn.setIcon(load_svg_icon("ui_close.svg", "#f85149", 12))
        self.cancel_btn.setProperty("class", "mini-btn")
        self.cancel_btn.clicked.connect(lambda: self.cancel_clicked.emit(self.task_id))

        open_lbl = i18n.tr("hf.dl_open_llm", "▶ Modeli Yükle") if self.task_category == "llm" else i18n.tr("hf.dl_open_studio", "🚀 Stüdyoda Aç")
        self.open_btn = QPushButton(open_lbl)
        self.open_btn.setProperty("class", "primary-btn")
        self.open_btn.clicked.connect(self._on_open_model)

        self.folder_btn = QPushButton(i18n.pick("Klasör", "Folder"))
        self.folder_btn.setIcon(load_svg_icon("music_folder.svg", "#60a5fa", 12))
        self.folder_btn.setProperty("class", "mini-btn")
        self.folder_btn.clicked.connect(self._open_folder)

        self.remove_btn = QPushButton(i18n.pick("Kaldır", "Remove"))
        self.remove_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 12))
        self.remove_btn.setProperty("class", "mini-btn")
        self.remove_btn.clicked.connect(lambda: self.remove_clicked.emit(self.task_id))

        for w in (self.pause_btn, self.resume_btn, self.cancel_btn, self.open_btn, self.folder_btn, self.remove_btn):
            btns.addWidget(w)
        layout.addLayout(btns)

        self.update_state(task)

    def _resolve_primary_downloaded_path(self) -> str:
        if not self.target_dir:
            return ""
        for p in self._task_parts:
            fn = os.path.basename(p.get("rpath") or "")
            if fn:
                cand = os.path.join(self.target_dir, fn)
                if os.path.isfile(cand):
                    return cand
        return self.target_dir

    def _on_open_model(self):
        fp = self._resolve_primary_downloaded_path()
        if fp:
            self.open_model_clicked.emit(self.task_category, fp)

    def _open_folder(self):
        if self.target_dir and os.path.isdir(self.target_dir):
            subprocess.Popen(["xdg-open", self.target_dir])

    def update_state(self, t: dict):
        st = t.get("status", "queued")
        pct = int(t.get("pct") or 0)
        dl_b = int(t.get("downloaded_bytes") or 0)
        tot_b = int(t.get("total_bytes") or 0)
        spd = float(t.get("speed_mbps") or 0.0)
        eta = t.get("eta") or ""
        conn = t.get("connections") or "4x"
        pnote = t.get("part_note") or ""

        self.bar.setValue(pct)
        dl_s = format_size_bytes(dl_b) if dl_b > 0 else "0 MB"
        tot_s = format_size_bytes(tot_b) if tot_b > 0 else "—"

        if st == "downloading":
            self.status_badge.setText(f"⬇ {i18n.pick('İndiriliyor', 'Downloading')} ({conn})")
            self.status_badge.setProperty("class", "badge-live")
            self.bar.setProperty("class", "load-progress-bar")
            self.bar.setFormat(f"%{pct}  •  {dl_s} / {tot_s}  •  {spd:.1f} MB/s")
            self.detail_lbl.setText(f"{i18n.pick('Kalan', 'ETA')}: {eta}" + (f"  •  {pnote}" if pnote else ""))
        elif st == "queued":
            self.status_badge.setText(i18n.pick("⏳ Kuyrukta", "⏳ Queued"))
            self.status_badge.setProperty("class", "badge")
            self.bar.setProperty("class", "load-bar-idle")
            self.bar.setFormat(f"{i18n.pick('Kuyrukta bekliyor', 'Waiting in queue')} ({tot_s})")
            self.detail_lbl.setText(i18n.pick("Sıra bekleniyor (en fazla 2 eşzamanlı 4x indirme)", "Waiting in queue (up to 2 concurrent 4x downloads)"))
        elif st == "paused":
            self.status_badge.setText(i18n.pick("⏸ Duraklatıldı", "⏸ Paused"))
            self.status_badge.setProperty("class", "badge")
            self.bar.setProperty("class", "load-bar-idle")
            self.bar.setFormat(f"{i18n.pick('Duraklatıldı', 'Paused')} ({pct}% • {dl_s} / {tot_s})")
            self.detail_lbl.setText(i18n.pick("Kaldığı yerden devam ettirebilirsiniz", "You can resume from where it left off"))
        elif st == "verifying":
            self.status_badge.setText(i18n.tr("hf.dl_verifying_badge", "🛡 Doğrulanıyor"))
            self.status_badge.setProperty("class", "cap-chip-think")
            self.bar.setProperty("class", "load-progress-bar")
            self.bar.setFormat(i18n.tr("hf.dl_verifying_bar", "🛡 Bütünlük kontrol ediliyor (SHA256 / Başlık)..."))
            self.detail_lbl.setText(i18n.tr("hf.dl_verifying_detail", "Dosya başlığı ve SHA256 doğrulaması yapılıyor..."))
        elif st == "completed":
            vnote = str(t.get("verified_note") or "").strip()
            self.status_badge.setText(f"✓ {vnote}" if vnote else i18n.pick("✓ Tamamlandı", "✓ Completed"))
            self.status_badge.setProperty("class", "badge-live")
            self.bar.setProperty("class", "load-bar-ready")
            self.bar.setFormat(f"✓ {i18n.pick('Tamamlandı', 'Completed')} ({tot_s})")
            done_msg = i18n.pick("Model kütüphaneye eklendi", "Model added to your local library")
            self.detail_lbl.setText(f"{done_msg} • 🛡 {vnote}" if vnote else done_msg)
        elif st == "error":
            self.status_badge.setText(i18n.pick("⚠ Hata", "⚠ Error"))
            self.status_badge.setProperty("class", "cap-chip-audio")
            self.bar.setProperty("class", "vram-bar-over")
            self.bar.setFormat(i18n.pick("İndirme Hatası", "Download Error"))
            self.detail_lbl.setText(str(t.get("error") or "Bağlantı hatası"))
        else:
            self.status_badge.setText(i18n.pick("✖ İptal", "✖ Cancelled"))
            self.status_badge.setProperty("class", "badge")
            self.bar.setProperty("class", "load-bar-idle")
            self.bar.setFormat(i18n.pick("İptal edildi", "Cancelled"))
            self.detail_lbl.setText(i18n.pick("Geçici .part dosyaları temizlendi", "Temporary .part files cleaned up"))

        if st != self._last_status:
            self.pause_btn.setVisible(st in ("downloading", "queued"))
            self.resume_btn.setVisible(st in ("paused", "error"))
            self.cancel_btn.setVisible(st in ("downloading", "queued", "paused"))
            self.open_btn.setVisible(st == "completed")
            self.folder_btn.setVisible(st == "completed")
            self.remove_btn.setVisible(st in ("completed", "cancelled", "error", "paused"))
            for w in (self.status_badge, self.bar):
                w.style().unpolish(w)
                w.style().polish(w)
            self._last_status = st

