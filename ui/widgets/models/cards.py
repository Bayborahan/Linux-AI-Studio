from pathlib import Path
from core.i18n import i18n
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QProgressBar, QPushButton
from ui.widgets.music.icons import load_svg_icon
from PyQt6.QtCore import Qt, QObject, QEvent


def _format_ctx(ctx: int) -> str:
    if not ctx or ctx <= 0:
        return "—"
    if ctx >= 1024 and ctx % 1024 == 0:
        return f"{ctx // 1024}K ({ctx:,})"
    return f"{ctx:,}"


def _format_chip_spec(fmt: str) -> tuple:
    f = (fmt or "").upper()
    if f == "CMF":
        return ("CMF • Cortiq", "fmt-chip-cmf", "Cortiq CMF all-in-one runtime")
    if f == "GGUF":
        return ("GGUF", "fmt-chip-gguf", "GGML / llama.cpp / sd.cpp GGUF format")
    if f == "SAFETENSORS":
        return ("SafeTensors", "fmt-chip-st", "Hugging Face SafeTensors weights")
    if f == "ONNX":
        return ("ONNX", "fmt-chip-onnx", "ONNX Runtime weights")
    return (f or "MODEL", "fmt-chip-other", "Model weights format")


class _NoWheelFilter(QObject):
    """Kaydırma sırasında fare tekerleğinin spinbox/slider/combobox değerlerini bozmasını engeller."""
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)


class MemoryMeterRow(QWidget):
    def __init__(self, label: str, used_gb: float, total_gb: float, pct: int, kind: str, status_text: str, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)
        name_lbl = QLabel(label)
        name_lbl.setProperty("role", "meter-device-name")
        name_lbl.setWordWrap(True)
        top.addWidget(name_lbl, 1)

        st_lbl = QLabel(status_text)
        st_lbl.setProperty("role", "model-meta")
        top.addWidget(st_lbl)
        v.addLayout(top)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(max(0, min(100, int(pct))))
        bar.setFixedHeight(16)
        bar.setTextVisible(True)
        pct_lbl = int(round((used_gb / total_gb) * 100)) if total_gb > 0 else 0
        bar.setFormat(i18n.pick(f"{used_gb:.2f} / {total_gb:.1f} GB (%{pct_lbl})", f"{used_gb:.2f} / {total_gb:.1f} GB ({pct_lbl}%)"))
        bar.setProperty("class", f"mem-bar-{kind}")
        v.addWidget(bar)



def _make_card_delete_btn(callback, payload: dict) -> QPushButton:
    btn = QPushButton()
    btn.setFixedSize(26, 26)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setIcon(load_svg_icon("music_trash.svg", "#f87171", 14))
    btn.setToolTip(i18n.pick("Modeli / Klasörü Diskten Sil", "Delete Model / Folder from Disk"))
    btn.setStyleSheet(
        "QPushButton { background: rgba(239, 68, 68, 0.10); border: 1px solid rgba(248, 113, 113, 0.28); "
        "border-radius: 6px; padding: 0px; }"
        "QPushButton:hover { background: rgba(239, 68, 68, 0.28); border-color: #f87171; }"
        "QPushButton:pressed { background: rgba(220, 38, 38, 0.45); }"
    )
    btn.clicked.connect(lambda _chk=False, p=payload: callback(p))
    return btn


class ModelCard(QFrame):
    def __init__(self, model_info: dict, on_click_callback, is_active: bool = False, is_selected: bool = False, on_delete_callback=None):
        super().__init__()
        if is_active:
            self.setProperty("class", "model-card-active")
        elif is_selected:
            self.setProperty("class", "model-card-selected")
        else:
            self.setProperty("class", "model-card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.info = model_info
        self.callback = on_click_callback

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        name_lbl = QLabel(self.info["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        top_row.addWidget(name_lbl, 1)

        fmt_t, fmt_cls, fmt_tip = _format_chip_spec(self.info.get("format", ""))
        fmt_lbl = QLabel(fmt_t)
        fmt_lbl.setProperty("class", fmt_cls)
        fmt_lbl.setToolTip(fmt_tip)
        top_row.addWidget(fmt_lbl)

        pub = self.info.get("publisher", "")
        if pub:
            pub_lbl = QLabel(pub)
            pub_lbl.setProperty("class", "badge")
            pub_lbl.setToolTip(f"{i18n.pick('Yayıncı / Klasör', 'Publisher / Folder')}: {pub}")
            top_row.addWidget(pub_lbl)

        self.act_lbl = QLabel(i18n.pick("● Bellekte Aktif", "● Loaded in Memory"))
        self.act_lbl.setProperty("class", "badge-live")
        self.act_lbl.setVisible(bool(is_active))
        top_row.addWidget(self.act_lbl)
        if self.info.get("corrupt"):
            c_lbl = QLabel(i18n.pick("⚠ Bozuk / 0 Byte", "⚠ Corrupt / 0 Byte"))
            c_lbl.setProperty("class", "cap-chip-audio")
            c_lbl.setToolTip(self.info.get("corrupt_reason") or i18n.pick("Model dosyası bozuk veya 0 bayt. Kartı açıp yeniden indirebilirsiniz.", "Model file is corrupt or 0 bytes. Open card to re-download."))
            top_row.addWidget(c_lbl)
        if self.info.get("missing_shards"):
            ms_n = len(self.info.get("missing_shards") or [])
            ms_lbl = QLabel(f"⚠ {ms_n} {i18n.pick('Eksik Parça', 'Missing Shard')}")
            ms_lbl.setProperty("class", "cap-chip-audio")
            ms_lbl.setToolTip("\n".join((self.info.get("missing_shards") or [])[:6]))
            top_row.addWidget(ms_lbl)
        if on_delete_callback is not None:
            self.delete_btn = _make_card_delete_btn(on_delete_callback, self.info)
            top_row.addWidget(self.delete_btn)
        layout.addLayout(top_row)

        ctx_str = _format_ctx(self.info.get("context_window", 0))
        parts = [
            f"Quant: {self.info.get('quant', '—')}",
            f"{i18n.pick('Parametre', 'Params')}: {self.info.get('params', '—')}",
            f"{i18n.pick('Boyut', 'Size')}: {self.info.get('size', '—')}",
            f"{i18n.pick('Tür', 'Type')}: {self.info.get('format', '—')}",
            f"{i18n.pick('Bağlam', 'Context')}: {ctx_str}"
        ]
        if self.info.get("block_count"):
            parts.append(f"{i18n.pick('Katman', 'Layers')}: {self.info['block_count']}")
        if self.info.get("arch"):
            parts.append(f"{i18n.pick('Mimari', 'Arch')}: {self.info['arch']}")

        meta_lbl = QLabel("   •   ".join(parts))
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        layout.addWidget(meta_lbl)

        caps = self.info.get("capabilities", {})
        ev = self.info.get("cap_evidence") or {}
        cap_items = []
        role_txt = i18n.pick(self.info.get("role_tr", ""), self.info.get("role_en", ""))
        if role_txt:
            cap_items.append((role_txt, "badge", i18n.pick("Otomatik algılanan model görevi", "Auto-detected model role")))
        attn_lbl = self.info.get("attention_label", "")
        if attn_lbl and attn_lbl != "Standart":
            cap_items.append((attn_lbl, "cap-chip-tech", i18n.pick("Dikkat (Attention) mimarisi", "Attention architecture")))
        if caps.get("mtp"): cap_items.append(("MTP", "cap-chip-tech", f"Multi-Token Prediction • {ev.get('mtp', 'Aktif')}"))
        if caps.get("yarn"): cap_items.append(("YaRN", "cap-chip-tech", f"YaRN • {ev.get('yarn', i18n.pick('Uzun Bağlam', 'Long Context'))}"))
        if caps.get("moe"):
            act_s = f" ({self.info['active_params_est']})" if self.info.get("active_params_est") else ""
            cap_items.append((caps.get("moe_label") or "MoE", "cap-chip-tech", f"Mixture of Experts{act_s} • {ev.get('moe', 'Aktif')}"))
        if caps.get("vision"): cap_items.append((i18n.pick("👁 Görsel", "👁 Vision"), "cap-chip-vision", f"Vision • {ev.get('vision', 'Aktif')}"))
        if caps.get("audio"): cap_items.append((i18n.pick("🎧 Ses", "🎧 Audio"), "cap-chip-audio", f"Audio • {ev.get('audio', 'Aktif')}"))
        if caps.get("thinking"): cap_items.append((i18n.pick("🧠 Düşünce", "🧠 Thinking"), "cap-chip-think", f"Reasoning • {ev.get('thinking', 'Aktif')}"))
        if caps.get("tools"): cap_items.append((i18n.pick("🔧 Araçlar", "🔧 Tools"), "cap-chip-tool", f"Tool Calling • {ev.get('tools', 'Aktif')}"))

        if cap_items:
            cap_row = QHBoxLayout()
            cap_row.setSpacing(6)
            for label_txt, css_cls, tip in cap_items:
                chip = QLabel(label_txt)
                chip.setProperty("class", css_cls)
                chip.setToolTip(tip)
                cap_row.addWidget(chip)
            cap_row.addStretch()
            layout.addLayout(cap_row)

    def set_visual_state(self, is_active: bool, is_selected: bool):
        new_cls = "model-card-active" if is_active else ("model-card-selected" if is_selected else "model-card")
        if self.act_lbl.isVisible() != bool(is_active):
            self.act_lbl.setVisible(bool(is_active))
        if self.property("class") != new_cls:
            self.setProperty("class", new_cls)
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.callback(self.info)


class MediaBundleCard(QFrame):
    """Müzik, Görsel ve Video modelleri için klasör bazlı tekil paket kartı (belirgin format & hazır/eksik rozetli)."""
    def __init__(self, bundle: dict, on_click_callback, is_selected: bool = False, on_delete_callback=None):
        super().__init__()
        self.setProperty("class", "model-card-selected" if is_selected else "model-card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bundle = bundle
        self.callback = on_click_callback

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        name_lbl = QLabel(bundle["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        top_row.addWidget(name_lbl, 1)

        # Belirgin format rozetleri (CMF / GGUF / SafeTensors / ONNX)
        for fmt in (bundle.get("formats") or [bundle.get("format", "MODEL")]):
            ft, fcls, ftip = _format_chip_spec(fmt)
            fc = QLabel(ft)
            fc.setProperty("class", fcls)
            fc.setToolTip(ftip)
            top_row.addWidget(fc)

        pub = bundle.get("publisher", "")
        if pub:
            pub_lbl = QLabel(pub)
            pub_lbl.setProperty("class", "badge")
            top_row.addWidget(pub_lbl)

        is_comp_pack = bool(bundle.get("is_companion_pack")) or (bundle.get("has_main_model") is False)
        corrupt_cnt = int(bundle.get("corrupt_count") or 0)
        miss_shards = list(bundle.get("missing_shards") or [])
        if is_comp_pack:
            st_lbl = QLabel(i18n.pick("🧩 Tekil Bileşen", "🧩 Companion Pack"))
            st_lbl.setProperty("class", "cap-chip-tech")
            st_lbl.setToolTip(i18n.pick(
                "Bu klasörde ana model dosyası yok — yalnızca Dil Kodlayıcı, VAE veya LoRA içerir. Kartı açıp uyumlu ana modellere tek tıkla bağlayabilirsiniz.",
                "No primary model in this folder — contains standalone Encoder, VAE, or LoRA. Open card to link to compatible models in 1 click.",
            ))
        elif bundle.get("is_ready", True) and corrupt_cnt == 0 and not miss_shards:
            st_lbl = QLabel(i18n.pick("✓ Hazır", "✓ Ready"))
            st_lbl.setProperty("class", "badge-live")
        elif int(bundle.get("missing_count") or 0) > 0:
            st_lbl = QLabel(f"⚠ {bundle.get('missing_count', 0)} {i18n.pick('Eksik', 'Missing')}")
            st_lbl.setProperty("class", "cap-chip-audio")
        elif corrupt_cnt > 0:
            st_lbl = QLabel(f"✖ {corrupt_cnt} {i18n.pick('Bozuk', 'Corrupt')}")
            st_lbl.setProperty("class", "cap-chip-audio")
        else:
            st_lbl = QLabel(f"⚠ {len(miss_shards)} {i18n.pick('Eksik Parça', 'Missing Shards')}")
            st_lbl.setProperty("class", "cap-chip-audio")
        top_row.addWidget(st_lbl)
        if corrupt_cnt > 0 and (is_comp_pack or int(bundle.get("missing_count") or 0) > 0):
            cor_lbl = QLabel(f"✖ {corrupt_cnt} {i18n.pick('Bozuk', 'Corrupt')}")
            cor_lbl.setProperty("class", "cap-chip-audio")
            cor_lbl.setToolTip(i18n.pick(
                "Klasörde 0 bayt veya bütünlüğü bozulmuş dosya(lar) var. Kartı açıp tek tıkla yeniden indirebilirsiniz.",
                "Folder contains 0-byte or corrupted file(s). Open card to re-download in 1 click.",
            ))
            top_row.addWidget(cor_lbl)
        if miss_shards and (int(bundle.get("missing_count") or 0) > 0 or corrupt_cnt > 0):
            sh_lbl = QLabel(f"⚠ {len(miss_shards)} {i18n.pick('Eksik Parça', 'Missing Shards')}")
            sh_lbl.setProperty("class", "cap-chip-audio")
            sh_lbl.setToolTip("\n".join(miss_shards[:6]))
            top_row.addWidget(sh_lbl)
        inc_cnt = int(bundle.get("incompatible_count") or 0)
        if inc_cnt > 0:
            inc_lbl = QLabel(f"✖ {inc_cnt} {i18n.pick('Uyumsuz', 'Incompatible')}")
            inc_lbl.setProperty("class", "cap-chip-audio")
            inc_lbl.setToolTip(i18n.pick("Bu klasörde model mimarisiyle uyumsuz ek dosya(lar) var.", "Incompatible companion file(s) detected in this folder."))
            top_row.addWidget(inc_lbl)
        if on_delete_callback is not None:
            self.delete_btn = _make_card_delete_btn(on_delete_callback, self.bundle)
            top_row.addWidget(self.delete_btn)
        layout.addLayout(top_row)

        if is_comp_pack:
            meta_parts = [
                i18n.pick("⚠ Ana Model Yok (Tekil Bileşen)", "⚠ No Primary Model (Standalone Companion)"),
                f"{bundle.get('companion_pack_label') or bundle.get('family', '—')}",
                f"{bundle.get('file_count', 1)} {i18n.pick('dosya', 'files')} • {bundle.get('size', '—')}",
            ]
        else:
            prim_fn = bundle.get("primary_filename") or Path(bundle.get("path", "")).name
            meta_parts = [
                f"{i18n.pick('Ana Dosya', 'Main File')}: {prim_fn}",
                f"{i18n.pick('Mimari', 'Family')}: {bundle.get('family', '—')}",
                f"{i18n.pick('Motor', 'Engine')}: {bundle.get('engine_hint', '—')}",
                f"{bundle.get('file_count', 1)} {i18n.pick('dosya', 'files')} • {bundle.get('size', '—')}"
            ]
        meta_lbl = QLabel("   •   ".join(meta_parts))
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        layout.addWidget(meta_lbl)

        # Klasör içindeki bileşen rolleri özeti
        roles_seen = []
        quants_seen = []
        for fi in (bundle.get("files") or []):
            if fi.get("is_primary"):
                qv = fi.get("quant")
                if qv and qv not in quants_seen:
                    quants_seen.append(qv)
            rl = fi.get("role_label")
            if rl and rl not in roles_seen:
                roles_seen.append(rl)
        if len(quants_seen) > 1:
            roles_seen = [f"Quant: {', '.join(quants_seen[:4])}"] + roles_seen
        if roles_seen or not bundle.get("is_ready", True):
            crow = QHBoxLayout()
            crow.setSpacing(5)
            for rl in roles_seen[:5]:
                c = QLabel(rl)
                c.setProperty("class", "cap-chip-tech")
                crow.addWidget(c)
            for mc in (bundle.get("missing_components") or [])[:2]:
                mc_c = QLabel(f"{i18n.pick('Eksik', 'Missing')}: {mc['role_label']}")
                mc_c.setProperty("class", "cap-chip-audio")
                crow.addWidget(mc_c)
            crow.addStretch()
            layout.addLayout(crow)

    def set_selected(self, is_selected: bool):
        new_cls = "model-card-selected" if is_selected else "model-card"
        if self.property("class") != new_cls:
            self.setProperty("class", new_cls)
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.callback(self.bundle)

