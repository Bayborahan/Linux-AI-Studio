"""Linux AI Studio — Görsel Studio Sol Panel Sekmeleri, Referans & Model Çekmecesi Mixin'i."""
import os
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QComboBox, QSpinBox, QSlider, QFileDialog,
    QFrame, QScrollArea, QMessageBox
)
from PyQt6.QtGui import QPixmap
from PyQt6.QtCore import (
    Qt, QObject, QEvent, QSize, pyqtSignal, pyqtSlot,
    QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
)
from core.model_scanner import ModelScanner
from core.photo.library import resolve_photo_ref_capability
from core.photo.prompt_enhancer import PromptEnhanceThread
from core.photo import (
    PhotoAIPromptWorker,
    STYLE_CATEGORIES,
    ASPECT_RATIOS,
    DEFAULT_FILTERS,
    FILTER_PRESETS,
    get_photo_output_dir,
)
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class _NoWheelFilter(QObject):
    """Dikey kaydırma sırasında fare tekerleğinin kaydırıcı (slider) değerini kazara değiştirmesini engeller."""
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)

class _HorizontalWheelScrollArea(QScrollArea):
    """Üzerinde fare tekerleği çevrildiğinde dış pencereyi değil, yalnızca kendisini YATAY kaydırır."""
    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta:
            sb = self.horizontalScrollBar()
            sb.setValue(sb.value() - int(delta * 0.6))
            event.accept()
            return
        super().wheelEvent(event)

class _RefDropBox(QFrame):
    """Çoklu referans görsel için tıklanabilir & sürükle-bırak destekli ekleme kutusu (1-4 görsel)."""
    files_selected = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("class", "photo-drop-zone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(8)

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(26, 26)
        self.icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_lbl.setPixmap(load_svg_icon("photo_upload.svg", "#8f98a8", 16).pixmap(20, 20))

        self.text_lbl = QLabel("Referans görsel ekle veya sürükle (1–4 görsel karma)")
        self.text_lbl.setProperty("role", "model-meta")
        self.text_lbl.setWordWrap(True)

        lay.addWidget(self.icon_lbl)
        lay.addWidget(self.text_lbl, 1)

    def set_count(self, cnt: int, max_cnt: int = 4):
        self._last_cnt = (cnt, max_cnt)
        if cnt >= max_cnt:
            self.text_lbl.setText(i18n.tr("photo.ref_drop_full", "Maksimum referans sayısına ulaşıldı ({cnt}/{max})").format(cnt=cnt, max=max_cnt))
        elif cnt > 0:
            self.text_lbl.setText(i18n.tr("photo.ref_drop_more", "+ Başka görsel ekle veya sürükle ({cnt}/{max} • Karma için)").format(cnt=cnt, max=max_cnt))
        else:
            self.text_lbl.setText(i18n.tr("photo.ref_drop_empty", "Referans görsel ekle veya sürükle (1–4 görsel karma)"))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            fps, _ = QFileDialog.getOpenFileNames(
                self, "Referans Görsel(ler) Seç", os.path.expanduser("~/Pictures"),
                "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            )
            if fps:
                self.files_selected.emit(fps)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.toLocalFile().lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            valid = [
                u.toLocalFile() for u in event.mimeData().urls()
                if os.path.isfile(u.toLocalFile()) and u.toLocalFile().lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp"))
            ]
            if valid:
                self.files_selected.emit(valid)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

class PhotoControlsMixin:
    def _build_style_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        top_r = QHBoxLayout()
        self.sel_styles_lbl = QLabel("Seçili stil yok")
        self.sel_styles_lbl.setProperty("role", "model-meta")
        self.style_clr_btn = QPushButton("Temizle"); self.style_clr_btn.setProperty("class", "mini-btn"); self.style_clr_btn.clicked.connect(self._clear_styles)
        top_r.addWidget(self.sel_styles_lbl, 1); top_r.addWidget(self.style_clr_btn)
        vl.addLayout(top_r)

        for cat_name, items in STYLE_CATEGORIES:
            hdr = QLabel(cat_name)
            hdr.setProperty("role", "model-meta")
            vl.addWidget(hdr)

            grid = QGridLayout()
            grid.setHorizontalSpacing(6)
            grid.setVerticalSpacing(6)
            for idx, (sname, _) in enumerate(items):
                btn = QPushButton(sname)
                btn.setProperty("class", "photo-style-chip")
                btn.setCheckable(True)
                btn.toggled.connect(lambda chk, n=sname: self._on_style_toggled(n, chk))
                self._style_btns[sname] = btn
                grid.addWidget(btn, idx // 2, idx % 2)
            vl.addLayout(grid)

        vl.addStretch()
        return w

    def _build_size_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        icons = {"1:1": "□", "3:4": "▯", "4:3": "▭", "9:16": "▮", "16:9": "▬"}
        for idx, (ratio_lbl, _, _) in enumerate(ASPECT_RATIOS):
            btn = QPushButton(f"{icons.get(ratio_lbl, '□')}\n{ratio_lbl}")
            btn.setProperty("class", "photo-ratio-btn")
            btn.setCheckable(True)
            btn.setFixedHeight(54)
            btn.clicked.connect(lambda _c, r_k=ratio_lbl: self._select_aspect_ratio(r_k))
            self._ratio_btns[ratio_lbl] = btn
            grid.addWidget(btn, idx // 3, idx % 3)
        vl.addLayout(grid)

        self.base_res_lbl = QLabel("Temel Çözünürlük (Base Resolution):")
        vl.addWidget(self.base_res_lbl)
        self.res_combo = QComboBox()
        self.res_combo.currentIndexChanged.connect(self._on_res_preset_changed)
        vl.addWidget(self.res_combo)

        cust_row = QHBoxLayout()
        self.custom_res_lbl = QLabel("Özel:")
        cust_row.addWidget(self.custom_res_lbl)
        self.w_spin = QSpinBox(); self.w_spin.setRange(256, 2048); self.w_spin.setSingleStep(64); self.w_spin.setValue(1344)
        self.h_spin = QSpinBox(); self.h_spin.setRange(256, 2048); self.h_spin.setSingleStep(64); self.h_spin.setValue(768)
        cust_row.addWidget(self.w_spin, 1); cust_row.addWidget(QLabel("×")); cust_row.addWidget(self.h_spin, 1)
        vl.addLayout(cust_row)

        vl.addStretch()
        self._select_aspect_ratio("16:9")
        return w

    def _build_filters_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 8, 6, 8)
        vl.setSpacing(8)

        hdr = QHBoxLayout()
        self.filter_presets_lbl = QLabel("FİLTRE PRESETLERİ")
        self.filter_presets_lbl.setProperty("role", "model-meta")
        self.filter_reset_btn = QPushButton("Sıfırla")
        self.filter_reset_btn.setProperty("class", "mini-btn")
        self.filter_reset_btn.setIcon(load_svg_icon("photo_reset.svg", "#cbd5e1", 13))
        self.filter_reset_btn.clicked.connect(self._reset_filters)
        hdr.addWidget(self.filter_presets_lbl, 1); hdr.addWidget(self.filter_reset_btn)
        vl.addLayout(hdr)

        # Yatay tekerlek izoleli hazır filtre önizleme şeridi (yazılar scrollbar üstünde net görünür)
        p_scroll = _HorizontalWheelScrollArea()
        p_scroll.setWidgetResizable(True)
        p_scroll.setFixedHeight(104)
        p_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        p_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        p_inner = QWidget()
        p_row = QHBoxLayout(p_inner)
        p_row.setContentsMargins(2, 2, 2, 8)
        p_row.setSpacing(7)
        for pname, pdict in FILTER_PRESETS:
            box = QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(3)
            tb = QPushButton()
            tb.setProperty("class", "photo-preset-tile")
            tb.setFixedSize(56, 56)
            tb.setIconSize(QSize(50, 50))
            tb.setText(pname[:2])
            tb.setToolTip(f"'{pname}' filtresini uygula")
            tb.clicked.connect(lambda _c, pd=pdict: self._apply_filter_preset(pd))
            self._preset_thumb_btns[pname] = tb
            lb = QLabel(pname)
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setProperty("role", "model-meta")
            lb.setFixedHeight(16)
            box.addWidget(tb, alignment=Qt.AlignmentFlag.AlignCenter)
            box.addWidget(lb)
            wrap = QWidget()
            wrap.setLayout(box)
            p_row.addWidget(wrap)
        p_row.addStretch()
        p_scroll.setWidget(p_inner)
        vl.addWidget(p_scroll)

        # 8 Canlı Filtre Kaydırıcısı (ekran görüntüsüyle birebir aynı 8 ayar)
        slider_specs = [
            ("brightness", "PARLAKLIK (BRIGHTNESS)", 0, 200, 100),
            ("contrast",   "KONTRAST (CONTRAST)",    0, 200, 100),
            ("saturate",   "DOYGUNLUK (SATURATE)",   0, 200, 100),
            ("sepia",      "SEPYA (SEPIA)",          0, 100, 0),
            ("grayscale",  "SİYAH-BEYAZ (GRAYSCALE)",0, 100, 0),
            ("blur",       "BULANIKLIK (BLUR)",      0, 20,  0),
            ("hue_rotate", "RENK TONU (HUE ROTATE)", -180, 180, 0),
            ("sharpen",    "KESKİNLEŞTİR (SHARPEN)", 0, 100, 0),
        ]
        for key, label, mn, mx, dv in slider_specs:
            r_h = QHBoxLayout()
            l_k = QLabel(label); l_k.setProperty("role", "model-meta")
            l_v = QLabel(str(dv)); l_v.setProperty("role", "model-meta")
            r_h.addWidget(l_k, 1); r_h.addWidget(l_v)
            vl.addLayout(r_h)

            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(mn, mx); sl.setValue(dv)
            sl.installEventFilter(self._wheel_filter)
            sl.valueChanged.connect(lambda val, k=key: self._on_filter_slider_changed(k, val))
            vl.addWidget(sl)
            self._filter_sliders[key] = sl
            self._filter_val_lbls[key] = l_v

        vl.addStretch()
        return w

    def _build_file_tab(self) -> QWidget:
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(6, 10, 6, 8)
        vl.setSpacing(10)

        self.out_fmt_lbl = QLabel("Çıktı Formatı:")
        vl.addWidget(self.out_fmt_lbl)
        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(6)
        self._fmt_btns = {}
        for fk, flbl in [("png", "PNG"), ("jpeg", "JPEG"), ("webp", "WEBP")]:
            b = QPushButton(flbl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True)
            b.setChecked(fk == "png")
            b.clicked.connect(lambda _c, k=fk: self._set_out_format(k))
            self._fmt_btns[fk] = b
            fmt_row.addWidget(b, 1)
        vl.addLayout(fmt_row)

        self.fname_mode_lbl = QLabel("Dosya Adlandırma:")
        vl.addWidget(self.fname_mode_lbl)
        nm_row = QHBoxLayout()
        nm_row.setSpacing(6)
        self._name_btns = {}
        for nk, nlbl in [("prompt", "Prompttan"), ("date", "Tarih-Saat")]:
            b = QPushButton(nlbl)
            b.setProperty("class", "photo-seg-btn")
            b.setCheckable(True)
            b.setChecked(nk == "prompt")
            b.clicked.connect(lambda _c, k=nk: self._set_filename_mode(k))
            self._name_btns[nk] = b
            nm_row.addWidget(b, 1)
        vl.addLayout(nm_row)

        out_lbl = QLabel(f"Kayıt Klasörü:\n{get_photo_output_dir()}")
        out_lbl.setProperty("role", "mono-path")
        out_lbl.setWordWrap(True)
        vl.addWidget(out_lbl)
        vl.addStretch()
        return w

    def _on_style_toggled(self, name: str, checked: bool):
        if checked and name not in self._selected_styles:
            self._selected_styles.append(name)
        elif not checked and name in self._selected_styles:
            self._selected_styles.remove(name)
        self.sel_styles_lbl.setText(f"Seçili ({len(self._selected_styles)}): {', '.join(self._selected_styles)}" if self._selected_styles else "Seçili stil yok")

    def _clear_styles(self):
        self._selected_styles.clear()
        for b in self._style_btns.values():
            b.blockSignals(True); b.setChecked(False); b.blockSignals(False)
        self.sel_styles_lbl.setText("Seçili stil yok")

    def _select_aspect_ratio(self, ratio_key: str):
        self._cur_ratio = ratio_key
        for k, btn in self._ratio_btns.items():
            btn.setChecked(k == ratio_key)
        spec = next((x for x in ASPECT_RATIOS if x[0] == ratio_key), ASPECT_RATIOS[0])
        _, res_list, default_wh = spec
        self.res_combo.blockSignals(True)
        self.res_combo.clear()
        def_idx = 0
        for idx, (rw, rh) in enumerate(res_list):
            self.res_combo.addItem(f"{rw}×{rh}", (rw, rh))
            if (rw, rh) == default_wh:
                def_idx = idx
        self.res_combo.setCurrentIndex(def_idx)
        self.res_combo.blockSignals(False)
        self._on_res_preset_changed()

    def _on_res_preset_changed(self):
        d = self.res_combo.currentData()
        if isinstance(d, tuple) and len(d) == 2:
            self.w_spin.setValue(d[0])
            self.h_spin.setValue(d[1])

    def _set_out_format(self, fmt: str):
        self._out_format = fmt
        for k, b in self._fmt_btns.items():
            b.setChecked(k == fmt)

    def _set_filename_mode(self, mode: str):
        self._filename_mode = mode
        for k, b in self._name_btns.items():
            b.setChecked(k == mode)

    def _update_ref_header_label(self):
        n = len(self._ref_images)
        self.lbl_r.setText(i18n.pick(f"REFERANS GÖRSELLER ({n}/4)", f"REFERENCE IMAGES ({n}/4)"))

    def _add_ref_images(self, paths: list):
        added = 0
        for fp in (paths or []):
            if not fp or not os.path.isfile(fp):
                continue
            absp = os.path.abspath(fp)
            if absp in self._ref_images:
                continue
            if len(self._ref_images) >= 4:
                self.status_lbl.setText("⚠ En fazla 4 referans görsel eklenebilir.")
                break
            self._ref_images.append(absp)
            added += 1
        self._rebuild_ref_slots()
        if added > 0:
            self.status_lbl.setText(f"✓ {len(self._ref_images)} referans görsel hazır (Karma / Ref-Image).")

    def _remove_ref_image(self, idx: int):
        if 0 <= idx < len(self._ref_images):
            self._ref_images.pop(idx)
            self._rebuild_ref_slots()
            if not self._ref_images:
                self.status_lbl.setText("Referans görseller temizlendi.")

    def _move_ref_up(self, idx: int):
        if 0 < idx < len(self._ref_images):
            self._ref_images[idx - 1], self._ref_images[idx] = self._ref_images[idx], self._ref_images[idx - 1]
            self._rebuild_ref_slots()

    def _clear_all_ref_images(self):
        self._ref_images.clear()
        self._rebuild_ref_slots()
        self.status_lbl.setText("Referans görseller temizlendi.")

    def _rebuild_ref_slots(self):
        while self.ref_slots_layout.count():
            it = self.ref_slots_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        n = len(self._ref_images)
        self._update_ref_header_label()
        self.ref_drop.set_count(n, 4)
        self.b_clr_refs.setVisible(n > 0)
        self.ref_slots_wrap.setVisible(n > 0)
        self.ref_ctrl_wrap.setVisible(n > 0)
        self._refresh_ref_capability_ui()

        for idx, fp in enumerate(self._ref_images):
            row = QFrame()
            row.setProperty("class", "bundle-file-row")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(6, 4, 6, 4)
            rl.setSpacing(6)

            cap_now = resolve_photo_ref_capability(self.model_drawer.collect_config()) if hasattr(self, "model_drawer") else {}
            max_ok = int(cap_now.get("max_refs", 4))
            is_unused = (idx >= max_ok)
            if is_unused:
                b_txt = i18n.tr("photo.ref_tag_ignored", "#{idx} · Pasif").format(idx=idx + 1)
                b_cls = "cap-chip-audio"
                b_tip = i18n.tr("photo.ref_tip_ignored", "Seçili model bu sıradaki ek referans görseli desteklemiyor (yok sayılır).")
            elif idx == 0:
                b_txt = i18n.tr("photo.ref_tag_base", "#1 · Ana Sahne")
                b_cls = "cap-chip-vision"
                b_tip = i18n.tr("photo.ref_tip_base", "Image 1 (Ana Sahne): Kadraj, poz, gövde ve genel ışık bu fotoğraftan alınır.")
            else:
                b_txt = i18n.tr("photo.ref_tag_transfer", "#{idx} · Aktarım").format(idx=idx + 1)
                b_cls = "cap-chip-think"
                b_tip = i18n.tr("photo.ref_tip_transfer", "Image {idx} (Aktarım Kaynağı): Yüz, kıyafet, obje veya stil bu fotoğraftan aktarılır.").format(idx=idx + 1)
            badge = QLabel(b_txt)
            badge.setProperty("class", b_cls)
            badge.setToolTip(b_tip)
            rl.addWidget(badge)

            th = QLabel()
            th.setFixedSize(34, 34)
            th.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = QPixmap(fp)
            if not pix.isNull():
                th.setPixmap(pix.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            rl.addWidget(th)

            nm = Path(fp).name
            short_nm = nm if len(nm) <= 24 else (nm[:21] + "...")
            nlbl = QLabel(short_nm)
            nlbl.setProperty("role", "model-meta")
            nlbl.setToolTip(f"Image {idx + 1}: {fp}")
            rl.addWidget(nlbl, 1)

            if idx > 0:
                b_up = QPushButton("▲")
                b_up.setProperty("class", "mini-btn")
                b_up.setFixedSize(22, 22)
                b_up.setToolTip(i18n.tr("photo.ref_move_up", "Üste taşı (Sırayı değiştir)"))
                b_up.clicked.connect(lambda _c, i=idx: self._move_ref_up(i))
                rl.addWidget(b_up)

            b_rm = QPushButton("")
            b_rm.setIcon(load_svg_icon("photo_clear_mask.svg", "#f87171", 14))
            b_rm.setProperty("class", "mini-btn")
            b_rm.setFixedSize(22, 22)
            b_rm.setToolTip(i18n.tr("photo.ref_remove", "Bu referansı kaldır"))
            b_rm.clicked.connect(lambda _c, i=idx: self._remove_ref_image(i))
            rl.addWidget(b_rm)

            self.ref_slots_layout.addWidget(row)

    def _use_canvas_as_ref(self):
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            self.status_lbl.setText("⚠ Önce tuvalde bir görsel açık olmalıdır.")
            return
        absp = os.path.abspath(self._current_image_path)
        if absp in self._ref_images:
            self.status_lbl.setText("ℹ Tuvaldeki görsel zaten referans listesinde ekli.")
            return
        self._add_ref_images([absp])
        self.status_lbl.setText(f"✓ Tuvaldeki görsel Referans #{len(self._ref_images)} olarak eklendi.")

    def _set_console_visible(self, visible: bool):
        self.console_frame.setVisible(visible)
        self.log_btn.blockSignals(True); self.log_btn.setChecked(visible); self.log_btn.blockSignals(False)

    def _toggle_model_drawer(self, checked: bool):
        if self._drawer_anim is not None:
            self._drawer_anim.stop()
        target_w = 435 if checked else 0
        if checked:
            self.model_drawer.setVisible(True)
        cur_w = self.model_drawer.width() if self.model_drawer.isVisible() else 0
        a1 = QPropertyAnimation(self.model_drawer, b"minimumWidth"); a1.setDuration(220); a1.setStartValue(cur_w); a1.setEndValue(target_w); a1.setEasingCurve(QEasingCurve.Type.OutCubic)
        a2 = QPropertyAnimation(self.model_drawer, b"maximumWidth"); a2.setDuration(220); a2.setStartValue(cur_w); a2.setEndValue(target_w); a2.setEasingCurve(QEasingCurve.Type.OutCubic)
        grp = QParallelAnimationGroup(self); grp.addAnimation(a1); grp.addAnimation(a2)
        if not checked:
            grp.finished.connect(lambda: self.model_drawer.setVisible(False))
        self._drawer_anim = grp
        grp.start()
        self._update_model_pill(opened=checked)

    def _update_model_pill(self, opened: bool = None):
        is_open = self.model_pill_btn.isChecked() if opened is None else opened
        self.model_pill_btn.setText(self.model_drawer.summary_pill_text() + (" ▶" if is_open else " ◀"))

    def _refresh_models(self):
        photo_dir = self.config.get("paths", {}).get("photo", "")
        bundles = ModelScanner.scan_media_bundles(photo_dir, category="photo")
        cortiq_dir = self.config.get("paths", {}).get("cortiq", "")
        if cortiq_dir and os.path.isdir(cortiq_dir):
            from core.media_bundle_analyzer import classify_cortiq_cmf_category, analyze_media_bundle
            seen = {b["path"] for b in bundles}
            for cm in ModelScanner.scan_directory(cortiq_dir, category="llm"):
                if cm.get("format") == "CMF" and classify_cortiq_cmf_category(cm["path"]) == "photo" and cm["path"] not in seen:
                    bundles.append(analyze_media_bundle(
                        folder_path=str(Path(cm["path"]).parent),
                        files_with_sizes=[(Path(cm["path"]), int(cm.get("size_bytes") or 0))],
                        category="photo", publisher=cm.get("publisher", ""),
                        model_folder=cm.get("model_folder", ""), is_single_root_file=True
                    ))
                    seen.add(cm["path"])
        vid_dir = self.config.get("paths", {}).get("video", "")
        cross_pool = ModelScanner.scan_media_bundles(vid_dir, category="video") if (vid_dir and os.path.isdir(vid_dir)) else []
        last_p = self.model_store.get_last_selected("photo")
        self.model_drawer.set_bundles(bundles, preferred_path=last_p, extra_pool_bundles=cross_pool)
        self._update_model_pill()
        self._refresh_ref_capability_ui()

    def _ask_local_llm_prompt(self):
        if not self.llm_engine or not self.llm_engine.is_running():
            QMessageBox.information(self, "Yerel LLM Gerekli", "AI Yaz özelliğini kullanmak için önce Modeller sekmesinden bir Dil Modeli (LLM) yükleyin.")
            return
        port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        key = self.gateway.api_key if self.gateway else ""
        cfg = self.model_drawer.collect_config()
        self.ai_prompt_btn.setEnabled(False)
        self.status_lbl.setText("✨ Yerel LLM görsel istemi yazıyor...")
        self._ai_worker = PhotoAIPromptWorker(port, key, self.prompt_text.toPlainText().strip(), self._selected_styles, cfg.get("family_label", "FLUX"), parent=self)
        self._ai_worker.result_ready.connect(self._on_ai_prompt_ready, Qt.ConnectionType.QueuedConnection)
        self._ai_worker.start()

    @pyqtSlot(str, str)
    def _on_ai_prompt_ready(self, text: str, err: str):
        self.ai_prompt_btn.setEnabled(True)
        if err:
            self.status_lbl.setText(f"⚠ AI Yaz hatası: {err}")
        elif text:
            self.prompt_text.setPlainText(text)
            self.status_lbl.setText("✓ AI görsel istemi oluşturuldu.")

    def _enhance_input_field(self, field_widget):
        raw = field_widget.text().strip() if hasattr(field_widget, "text") else field_widget.toPlainText().strip()
        if not raw:
            self.status_lbl.setText(i18n.pick("⚠ Önce kutucuğa bir düzenleme komutu yazın.", "⚠ Enter a prompt first."))
            return
        self.magic_enhance_btn.setEnabled(False)
        self.status_lbl.setText(i18n.pick("✨ İstem zenginleştiriliyor ve İngilizceye çevriliyor...", "✨ Enhancing prompt..."))
        cfg = self.model_drawer.collect_config() if hasattr(self, "model_drawer") else {}
        fam = str(cfg.get("preset_key") or cfg.get("family_label") or "flux")
        gw_port = self.gateway.port if getattr(self, "gateway", None) else None
        gw_key = self.gateway.api_key if getattr(self, "gateway", None) else None
        self._enh_thread = PromptEnhanceThread(raw, model_family=fam, port=gw_port, api_key=gw_key, parent=self)
        self._enh_thread.finished_prompt.connect(lambda ok, res: self._on_prompt_enhanced(field_widget, ok, res))
        self._enh_thread.start()

    def _on_prompt_enhanced(self, field_widget, ok: bool, res: str):
        self.magic_enhance_btn.setEnabled(True)
        if ok and res:
            if hasattr(field_widget, "setText"):
                field_widget.setText(res)
            elif hasattr(field_widget, "setPlainText"):
                field_widget.setPlainText(res)
            self.status_lbl.setText(i18n.pick("✓ İstem zenginleştirildi ve İngilizceye çevrildi!", "✓ Prompt enhanced!"))

    def _on_model_drawer_changed(self):
        self._update_model_pill()
        if self._ref_images:
            self._rebuild_ref_slots()
        else:
            self._refresh_ref_capability_ui()

    def _refresh_ref_capability_ui(self):
        if not hasattr(self, "ref_mix_hint") or not hasattr(self, "model_drawer"):
            return
        cfg = self.model_drawer.collect_config()
        cap = resolve_photo_ref_capability(cfg)
        n = len(self._ref_images)
        mode = cap.get("mode", "none")
        max_r = int(cap.get("max_refs", 4))
        ideal_r = int(cap.get("ideal_refs", 4))
        dna_tag = cap.get("dna_tag", "")
        lbl = cap.get("label") or os.path.basename(cfg.get("model_path", "")) or "Model"
        dna_suffix = f" [{dna_tag}]" if dna_tag else ""

        chosen_rm = "auto"
        if hasattr(self, "ref_effect_combo"):
            d = self.ref_effect_combo.currentData()
            if isinstance(d, tuple) and d:
                chosen_rm = d[0]

        is_warn = False
        msg = ""

        if mode == "none":
            self.ref_mix_hint.setVisible(False)
            return
        elif mode == "t2i_only":
            if n > 0:
                is_warn = True
                msg = i18n.pick(
                    f"⚠ {lbl}{dna_suffix} yalnızca Metinden Görsel (T2I) destekler — eklenen {n} referans fotoğraf kullanılamaz. Düzenleme için FLUX-3 Klein veya Qwen-Image-Edit seçin.",
                    f"⚠ {lbl}{dna_suffix} is Text-to-Image only — {n} reference image(s) cannot be used. Switch to FLUX-3 Klein or Qwen-Image-Edit."
                )
            else:
                msg = i18n.pick(
                    f"ℹ {lbl}{dna_suffix}: Yalnızca Metinden Görsel (T2I) — referans düzenleme desteklemez.",
                    f"ℹ {lbl}{dna_suffix}: Text-to-Image only — no reference editing."
                )
        elif mode == "single_img2img":
            if n > 1:
                is_warn = True
                msg = i18n.pick(
                    f"⚠ {lbl}{dna_suffix} yalnızca 1 referans (Img2Img / Maske) destekler — #2–#{n} görseller yok sayılacak! Çoklu görsel / yüz aktarımı için FLUX-3 Klein veya Qwen-Image-Edit seçin.",
                    f"⚠ {lbl}{dna_suffix} supports only 1 reference (Img2Img / Mask) — images #2–#{n} will be ignored! Use FLUX-3 Klein or Qwen-Image-Edit for multi-ref."
                )
            elif n == 1 and chosen_rm == "ref_image":
                is_warn = True
                msg = i18n.pick(
                    f"⚠ {lbl}{dna_suffix} yerel Çoklu Ref (-r) modeli değildir; Img2Img (Hafif / Dengeli) veya Oto seçmeniz önerilir.",
                    f"⚠ {lbl}{dna_suffix} is not a native Ref (-r) model; Auto or Img2Img mode is recommended."
                )
            else:
                msg = i18n.pick(
                    f"ℹ {lbl}{dna_suffix}: Tek görsel Img2Img / Maske Inpaint (1 görsel).",
                    f"ℹ {lbl}{dna_suffix}: Single-image Img2Img / Mask Inpaint (1 image)."
                )
        elif mode == "multi_ref":
            if cap.get("needs_mmproj") and not cap.get("has_mmproj") and n > 0:
                is_warn = True
                msg = i18n.pick(
                    f"⚠ {lbl}{dna_suffix} çoklu referans destekler fakat klasörde mmproj eksik — yüz ve kimlik tutarlılığı düşebilir.",
                    f"⚠ {lbl}{dna_suffix} supports multi-ref, but mmproj is missing — identity preservation may degrade."
                )
            elif n > max_r:
                is_warn = True
                msg = i18n.pick(
                    f"⚠ {lbl}{dna_suffix} en fazla {max_r} referansla sağlıklı çalışır; #{max_r + 1} ve sonrası kaliteyi düşürebilir.",
                    f"⚠ {lbl}{dna_suffix} works best with up to {max_r} references."
                )
            elif n >= 2 and chosen_rm == "init_img":
                is_warn = True
                msg = i18n.pick(
                    "⚠ Img2Img seçili olduğu için yalnızca #1 fotoğraf işlenir. Tüm referansları birleştirmek için 'Oto' veya 'Çoklu Ref (-r)' seçin.",
                    "⚠ Img2Img only uses image #1. Select 'Auto' or 'Multi-Ref (-r)' to combine all references."
                )
            elif n >= 2:
                msg = i18n.pick(
                    f"✓ {lbl}{dna_suffix} Çoklu Referans (-r + --increase-ref-index) hazır ({n}/{max_r}): İsteme 'image 1' / 'image 2' diye atıf yapın.",
                    f"✓ {lbl}{dna_suffix} Multi-Ref (-r + --increase-ref-index) ready ({n}/{max_r}): Reference 'image 1' / 'image 2' in prompt."
                )
            else:
                msg = i18n.pick(
                    f"✓ {lbl}{dna_suffix}: Çoklu referans (-r) destekli (1–{max_r} görsel karma / yüz aktarımı).",
                    f"✓ {lbl}{dna_suffix}: Native multi-reference (-r) supported (1–{max_r} images)."
                )

        if is_warn:
            self.ref_mix_hint.setProperty("role", "")
            self.ref_mix_hint.setProperty("class", "lock-banner")
        else:
            self.ref_mix_hint.setProperty("class", "")
            self.ref_mix_hint.setProperty("role", "model-meta")
        self.ref_mix_hint.style().unpolish(self.ref_mix_hint)
        self.ref_mix_hint.style().polish(self.ref_mix_hint)
        self.ref_mix_hint.setText(msg)
        self.ref_mix_hint.setVisible(bool(msg))
