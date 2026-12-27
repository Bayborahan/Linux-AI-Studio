import os
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QComboBox, QScrollArea, QWidget, QSizePolicy
)
from PyQt6.QtCore import Qt, pyqtSignal
from core.model_scanner import ModelScanner
from core.i18n import i18n


def check_bundle_missing_components(folder_path: str, category: str) -> dict:
    """Seçili model klasörünü diskten taze tarayıp eksik zorunlu bileşenleri döndürür."""
    if not folder_path or not os.path.isdir(folder_path):
        return {}
    parent_dir = str(Path(folder_path).parent)
    target_abs = os.path.abspath(folder_path)
    for b in ModelScanner.scan_media_bundles(parent_dir, category=category):
        if os.path.abspath(b.get("folder_path") or "") == target_abs:
            return b
    # Kök dizin doğrudan taranıyorsa
    for b in ModelScanner.scan_media_bundles(folder_path, category=category):
        if os.path.abspath(b.get("folder_path") or "") == target_abs:
            return b
    return {}


class MissingComponentsDialog(QDialog):
    """
    Üretim öncesi eksik model dosyalarını tespit edip kullanıcıya tek tıkla 4x İndirme Kuyruğuna
    ekleme veya isterse yine de devam etme seçeneği sunan ortak stüdyo penceresi.
    """
    open_downloads_requested = pyqtSignal()

    def __init__(self, bundle: dict, category: str, download_manager, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.pick("⚠ Eksik Model Bileşenleri Tespit Edildi", "⚠ Missing Required Model Components"))
        self.resize(620, 420)
        self.bundle = bundle
        self.category = category
        self.dl_mgr = download_manager
        self._combos = []  # [(mc_dict, QComboBox)]
        self.proceed_anyway = False
        self.queued_downloads = 0
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        missing = self.bundle.get("missing_components") or []
        corrupt = self.bundle.get("corrupt_files") or []
        miss_shards = self.bundle.get("missing_shards") or []
        hdr_parts = []
        if missing:
            hdr_parts.append(i18n.pick(f"{len(missing)} zorunlu bileşen eksik", f"{len(missing)} required component(s) missing"))
        if corrupt:
            hdr_parts.append(i18n.pick(f"{len(corrupt)} bozuk/0-bayt dosya var", f"{len(corrupt)} corrupt/0-byte file(s)"))
        if miss_shards:
            hdr_parts.append(i18n.pick(f"{len(miss_shards)} eksik parça var", f"{len(miss_shards)} missing shard(s)"))
        hdr_txt = ", ".join(hdr_parts) or i18n.pick("eksik veya bozuk dosya tespit edildi", "missing or corrupt file detected")
        hdr = QLabel(f"⚠ '{self.bundle.get('name', 'Model')}' — {hdr_txt}")
        hdr.setProperty("role", "section-title")
        hdr.setWordWrap(True)
        root.addWidget(hdr)

        sub = QLabel(
            i18n.pick(
                "Bu modelin sorunsuz çalışması için aşağıdaki yardımcı dosyaların model klasöründe bulunması gerekir. "
                "İstediğiniz varyasyonu seçip doğrudan bu paketin klasörüne 4x hızla indirebilirsiniz:",
                "The companion files below are required for this model to run properly. "
                "Select your preferred variation to download directly into this model folder (4x):"
            )
        )
        sub.setProperty("role", "model-meta")
        sub.setWordWrap(True)
        root.addWidget(sub)

        folder_p = self.bundle.get("folder_path") or str(Path(self.bundle.get("path", "")).parent)
        flbl = QLabel(f"Hedef Klasör: {folder_p}")
        flbl.setProperty("role", "mono-path")
        flbl.setWordWrap(True)
        root.addWidget(flbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.setSpacing(8)

        if corrupt or miss_shards:
            cor_box = QFrame()
            cor_box.setProperty("class", "missing-warn-card")
            cbl = QVBoxLayout(cor_box)
            cbl.setContentsMargins(10, 8, 10, 8)
            cbl.setSpacing(4)
            ct_hdr = QLabel(i18n.pick(
                f"✖ Bütünlüğü Bozuk / 0-Bayt Dosyalar ({len(corrupt) + len(miss_shards)}) — Modeller sekmesinden tek tıkla yeniden indirebilirsiniz:",
                f"✖ Corrupt / 0-Byte Files ({len(corrupt) + len(miss_shards)}) — Re-download in 1 click from the Models tab:",
            ))
            ct_hdr.setProperty("role", "section-title")
            ct_hdr.setWordWrap(True)
            cbl.addWidget(ct_hdr)
            for cf in corrupt:
                clbl = QLabel(f"• <b>{cf.get('filename', '')}</b> — {cf.get('corrupt_reason', '')}")
                clbl.setProperty("role", "model-meta")
                clbl.setWordWrap(True)
                cbl.addWidget(clbl)
            for sh in miss_shards:
                slbl = QLabel(f"• <b>{sh}</b> — {i18n.pick('Eksik bölünmüş parça', 'Missing split shard')}")
                slbl.setProperty("role", "model-meta")
                slbl.setWordWrap(True)
                cbl.addWidget(slbl)
            il.addWidget(cor_box)

        incompat = self.bundle.get("incompatible_files") or []
        if incompat:
            inc_box = QFrame()
            inc_box.setProperty("class", "missing-warn-card")
            ibl = QVBoxLayout(inc_box)
            ibl.setContentsMargins(10, 8, 10, 8)
            ibl.setSpacing(4)
            it_hdr = QLabel(i18n.pick(
                f"⚠ Klasörde Mimariyle Uyumsuz {len(incompat)} Dosya Tespit Edildi (Kullanılmayacak):",
                f"⚠ {len(incompat)} Incompatible File(s) Detected in Folder (Will Be Skipped):"
            ))
            it_hdr.setProperty("role", "section-title")
            ibl.addWidget(it_hdr)
            for inf in incompat:
                ilbl = QLabel(f"• <b>{inf.get('filename', '')}</b> — {inf.get('compat_reason', '')}")
                ilbl.setProperty("role", "model-meta")
                ilbl.setWordWrap(True)
                ibl.addWidget(ilbl)
            il.addWidget(inc_box)

        for mc in missing:
            card = QFrame()
            card.setProperty("class", "bundle-file-row")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(4)

            t = QLabel(f"✖ {mc['role_label']}")
            t.setProperty("role", "meter-device-name")
            cl.addWidget(t)

            d = QLabel(mc.get("desc_en", ""))
            d.setProperty("role", "model-meta")
            d.setWordWrap(True)
            cl.addWidget(d)

            vars_list = mc.get("variations") or []
            if vars_list:
                cb = QComboBox()
                for v in vars_list:
                    cb.addItem(f"[{v.get('quant') or v.get('format')}] {v['label']} ({v.get('size', '—')})", v)
                cl.addWidget(cb)
                self._combos.append((mc, cb))
            else:
                no_v = QLabel("ℹ Bu bileşen için Modeller -> 'HF'de Varyasyon Tara' butonunu kullanabilirsiniz.")
                no_v.setProperty("role", "model-meta")
                no_v.setWordWrap(True)
                cl.addWidget(no_v)
            il.addWidget(card)

        il.addStretch()
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        b_cancel = QPushButton(i18n.pick("İptal", "Cancel"))
        b_cancel.clicked.connect(self.reject)

        b_force = QPushButton(i18n.pick("Yine de Üretmeyi Dene", "Try Generating Anyway"))
        b_force.clicked.connect(self._on_force)

        self.b_dl = QPushButton(i18n.pick(f"⬇ Eksikleri İndir ({len(self._combos)} dosya • 4x)", f"⬇ Download Missing ({len(self._combos)} files • 4x)"))
        self.b_dl.setProperty("class", "primary-btn")
        self.b_dl.setEnabled(bool(self._combos) and self.dl_mgr is not None)
        self.b_dl.clicked.connect(self._on_download_all)

        foot.addWidget(b_cancel)
        foot.addStretch()
        foot.addWidget(b_force)
        foot.addWidget(self.b_dl)
        root.addLayout(foot)

    def _on_force(self):
        self.proceed_anyway = True
        self.accept()

    def _on_download_all(self):
        if not self.dl_mgr:
            return
        base_folder = Path(self.bundle.get("folder_path") or Path(self.bundle.get("path", "")).parent)
        count = 0
        for mc, cb in self._combos:
            var = cb.currentData()
            if not isinstance(var, dict):
                continue
            # Photo/Video klasör düzenine uygun alt klasöre indir (vae/ veya encoders/ varsa oraya)
            target_dir = base_folder
            mk = mc.get("key", "")
            if "vae" in mk and (base_folder / "vae").is_dir():
                target_dir = base_folder / "vae"
            elif any(x in mk for x in ("clip", "t5", "qwen", "umt5", "hunyuan_llm")) and (base_folder / "encoders").is_dir():
                target_dir = base_folder / "encoders"

            fname = os.path.basename(var["rpath"])
            f_info = {
                "display_name": fname,
                "format": var.get("format", "SafeTensors"),
                "quant": var.get("quant", ""),
                "size_bytes": int(var.get("size_bytes") or 0),
                "parts": [{"rpath": var["rpath"], "size": int(var.get("size_bytes") or 0)}],
                "parts_count": 1,
            }
            self.dl_mgr.enqueue_download(var["repo_id"], self.category, f_info, custom_target_dir=str(target_dir))
            count += 1

        self.queued_downloads = count
        self.open_downloads_requested.emit()
        self.accept()
