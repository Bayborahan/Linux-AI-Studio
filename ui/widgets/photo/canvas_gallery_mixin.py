"""Linux AI Studio — Görsel Studio Tuval, Canlı Filtreler, Maske, Geçmiş & Galeri Mixin'i."""
import os
import time
from pathlib import Path
from PIL import Image
from PyQt6.QtWidgets import QPushButton, QFileDialog, QMessageBox
from PyQt6.QtGui import QPixmap, QIcon
from PyQt6.QtCore import Qt, QSize, pyqtSlot
from core.photo import (
    DEFAULT_FILTERS,
    FILTER_PRESETS,
    apply_photo_filters,
    pil_to_qpixmap,
    save_filtered_image,
)
from core.i18n import i18n


class PhotoCanvasGalleryMixin:
    def _cycle_canvas_bg(self):
        self._bg_idx = (self._bg_idx + 1) % len(self._bg_modes)
        self.canvas.set_bg_mode(self._bg_modes[self._bg_idx])

    def _exit_compare_if_needed(self):
        if self._compare_orig:
            self._compare_orig = False
            self.canvas.set_compare_active(False)

    def _on_filter_slider_changed(self, key: str, val: int):
        self._exit_compare_if_needed()
        self._filter_state[key] = val
        self._filter_val_lbls[key].setText(str(val))
        self._filter_timer.start()

    def _apply_filter_preset(self, pdict: dict):
        self._exit_compare_if_needed()
        self._filter_state = dict(pdict)
        for k, sl in self._filter_sliders.items():
            sl.blockSignals(True); sl.setValue(int(pdict.get(k, DEFAULT_FILTERS[k]))); sl.blockSignals(False)
            self._filter_val_lbls[k].setText(str(int(pdict.get(k, DEFAULT_FILTERS[k]))))
        self._apply_filters_to_canvas(reset_view=False)

    def _reset_filters(self):
        self._apply_filter_preset(DEFAULT_FILTERS)

    def _refresh_preset_thumbnails(self):
        if self._orig_pil is None:
            return
        thumb = self._orig_pil.copy()
        thumb.thumbnail((72, 72))
        for pname, pdict in FILTER_PRESETS:
            btn = self._preset_thumb_btns.get(pname)
            if btn:
                fpix = pil_to_qpixmap(apply_photo_filters(thumb, pdict))
                btn.setText("")
                btn.setIcon(QIcon(fpix))

    def _apply_filters_to_canvas(self, reset_view: bool = False):
        if self._orig_pil is None:
            return
        shown = self._orig_pil if self._compare_orig else apply_photo_filters(self._orig_pil, self._filter_state)
        self.canvas.set_pixmap(pil_to_qpixmap(shown), reset_view=reset_view)

    def _on_compare_toggled(self, orig_mode: bool):
        self._compare_orig = orig_mode
        self._apply_filters_to_canvas(reset_view=False)

    def _on_canvas_zoom_changed(self, pct: int):
        if self._orig_pil is not None:
            self.canvas_info_lbl.setText(f"{self._orig_pil.width}×{self._orig_pil.height}  |  %{pct}")
        else:
            self.canvas_info_lbl.setText(f"{i18n.tr('photo.canvas_empty', 'Tuval Boş')}  |  %{pct}")

    def _open_item_on_canvas(self, item: dict):
        fp = item.get("path", "")
        if not fp or not os.path.isfile(fp):
            return
        self._current_item_id = item.get("id", "")
        self._current_image_path = fp
        try:
            with Image.open(fp) as im:
                self._orig_pil = im.convert("RGB")
        except Exception as e:
            self.status_lbl.setText(f"⚠ Görsel açılamadı: {e}")
            return
        self._compare_orig = False
        self._apply_filters_to_canvas(reset_view=True)
        self._read_image_meta(fp)
        if not getattr(self, "_navigating_history", False):
            self._push_history_step(fp)
        if self._last_before_path and os.path.isfile(self._last_before_path) and os.path.abspath(self._last_before_path) != os.path.abspath(fp):
            self.canvas.set_before_pixmap(self._last_before_path)
        elif hasattr(self, "split_view_btn") and self.split_view_btn.isChecked():
            self.split_view_btn.setChecked(False)
        self._refresh_preset_thumbnails()
        self._render_gallery_strip()

    def _pick_import_image(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Görsel İçe Aktar", os.path.expanduser("~/Pictures"), "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if fp:
            self._import_external_image(fp)

    @pyqtSlot(str)
    def _import_external_image(self, fp: str):
        if not os.path.isfile(fp):
            return
        try:
            with Image.open(fp) as im:
                w, h = im.size
        except Exception:
            w, h = 0, 0
        rec = {
            "id": f"imp_{int(time.time() * 1000)}",
            "title": Path(fp).stem,
            "path": os.path.abspath(fp),
            "prompt": "",
            "negative_prompt": "",
            "model_name": "İçe Aktarıldı",
            "width": w, "height": h, "steps": 0, "cfg": 0.0, "seed": -1, "elapsed_sec": 0.0,
            "created": int(time.time()),
        }
        self.library.add_item(rec)
        self._open_item_on_canvas(rec)
        self.status_lbl.setText(f"✓ Görsel tuvale yüklendi ({w}×{h}) — Üstten Magic Edit veya soldan Filtre uygulayabilirsiniz.")

    def _export_current_image(self):
        if not self._current_image_path or not os.path.isfile(self._current_image_path):
            return
        ext = "jpg" if self._out_format in ("jpg", "jpeg") else self._out_format
        default_dst = os.path.expanduser(f"~/Pictures/{Path(self._current_image_path).stem}_edited.{ext}")
        filt = {"png": "PNG (*.png)", "jpg": "JPEG (*.jpg *.jpeg)", "webp": "WEBP (*.webp)"}.get(ext, "PNG (*.png)")
        dst, _ = QFileDialog.getSaveFileName(self, "Görseli Dışa Aktar", default_dst, filt)
        if not dst:
            return
        if not dst.lower().endswith(f".{ext}"):
            dst += f".{ext}"
        ok, msg = save_filtered_image(self._current_image_path, dst, self._filter_state, fmt=ext)
        self.status_lbl.setText(msg)
        if not ok:
            QMessageBox.warning(self, "Kayıt Hatası", msg)

    def _delete_current_image(self):
        if not self._current_item_id:
            self.canvas.clear()
            self._orig_pil = None
            return
        box = QMessageBox(self)
        box.setWindowTitle("Görseli Sil")
        box.setText("Aktif görseli nasıl silmek istiyorsunuz?")
        b_disk = box.addButton("Listeden ve Diskten Sil", QMessageBox.ButtonRole.DestructiveRole)
        b_list = box.addButton("Sadece Galeriden Kaldır", QMessageBox.ButtonRole.AcceptRole)
        b_cancel = box.addButton("İptal", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == b_cancel:
            return
        self.library.remove_item(self._current_item_id, delete_file=(box.clickedButton() == b_disk))
        self._current_item_id = ""
        self._current_image_path = ""
        self._orig_pil = None
        if self.library.items:
            self._open_item_on_canvas(self.library.items[0])
        else:
            self.canvas.clear()
            self._render_gallery_strip()

    def _render_gallery_strip(self):
        while self.gallery_layout.count():
            it = self.gallery_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for item in self.library.items[:40]:
            fp = item.get("path", "")
            if not os.path.isfile(fp):
                continue
            btn = QPushButton()
            is_cur = (item.get("id") == self._current_item_id)
            btn.setProperty("class", "photo-thumb-active" if is_cur else "photo-thumb")
            btn.setFixedSize(76, 76)
            pix = QPixmap(fp)
            if not pix.isNull():
                btn.setIcon(QIcon(pix.scaled(70, 70, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)))
                btn.setIconSize(QSize(70, 70))
            tip = f"{item.get('title', '')}\n{item.get('width', 0)}×{item.get('height', 0)} • {item.get('model_name', '')}"
            if item.get("prompt"):
                tip += f"\n{item['prompt'][:140]}"
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _c, it_d=item: self._open_item_on_canvas(it_d))
            self.gallery_layout.addWidget(btn)

    def _remix_current_image(self):
        cur = next((x for x in self.library.items if x.get("id") == self._current_item_id), None)
        if not cur:
            return
        if cur.get("prompt"):
            self.prompt_text.setPlainText(cur["prompt"])
        if cur.get("negative_prompt"):
            self.neg_edit.setText(cur["negative_prompt"])
        if int(cur.get("width") or 0) >= 256 and int(cur.get("height") or 0) >= 256:
            self.w_spin.setValue(int(cur["width"]))
            self.h_spin.setValue(int(cur["height"]))
        if int(cur.get("seed", -1)) >= 0:
            self.model_drawer.seed_spin.setValue(int(cur["seed"]))
        if int(cur.get("steps") or 0) > 0:
            self.model_drawer.steps_spin.setValue(int(cur["steps"]))
        self.status_lbl.setText(f"♻ '{cur.get('title', 'Görsel')}' ayarları sol panele yüklendi.")

    def _send_current_to_video_i2v(self):
        if self._current_image_path and os.path.isfile(self._current_image_path):
            self.send_to_video_i2v_requested.emit(self._current_image_path)
        else:
            self.status_lbl.setText("⚠ Video Studio'ya göndermek için önce tuvalde bir görsel seçin.")

    def _on_mask_brush_toggled(self, checked: bool):
        self.canvas.set_mask_mode(checked)
        self.mask_sub_bar.setVisible(checked or self.canvas.has_mask())
        if checked:
            if hasattr(self, "split_view_btn") and self.split_view_btn.isChecked():
                self.split_view_btn.setChecked(False)
            self.status_lbl.setText(i18n.pick(
                "🖌 Maske Fırçası aktif: Sol tık = değişecek bölgeyi boya • Sağ tık = sil • Orta tuş = kaydır",
                "🖌 Mask Brush active: Left-click = paint area to edit • Right-click = erase • Middle-drag = pan"
            ))

    def _on_canvas_mask_changed(self, has_m: bool):
        self.mask_sub_bar.setVisible(has_m or self.mask_brush_btn.isChecked())

    def _on_invert_mask(self):
        if hasattr(self, "canvas") and self.canvas.invert_mask():
            self.status_lbl.setText(i18n.pick("⇄ Maske tersine çevrildi (boyanmayan alan seçildi).", "⇄ Mask inverted."))

    def _on_clear_mask(self):
        if hasattr(self, "canvas"):
            self.canvas.clear_mask()
            self.status_lbl.setText(i18n.pick("✕ Maske temizlendi.", "✕ Mask cleared."))

    def _on_toggle_split_view(self, checked: bool):
        if not hasattr(self, "canvas"):
            return
        if checked:
            if self.mask_brush_btn.isChecked():
                self.mask_brush_btn.setChecked(False)
            cur_abs = os.path.abspath(self._current_image_path) if self._current_image_path else ""
            before = self._last_before_path or ""
            if (not before or os.path.abspath(before) == cur_abs) and self._history_idx > 0:
                before = self._history_stack[self._history_idx - 1]
            if before and os.path.isfile(before) and os.path.abspath(before) != cur_abs:
                self.canvas.set_before_pixmap(before)
                self.canvas.set_split_mode(True)
                self.status_lbl.setText(i18n.pick("⚡ Karşılaştırma perdesi açık: Mor çizgiyi fareyle sağa-sola kaydırın.", "⚡ Split compare active: drag the divider."))
            else:
                self.split_view_btn.blockSignals(True)
                self.split_view_btn.setChecked(False)
                self.split_view_btn.blockSignals(False)
                self.status_lbl.setText(i18n.pick("⚠ Karşılaştırma için önce bir düzenleme, varyasyon veya büyütme yapın.", "⚠ Run an edit or upscale first to compare."))
        else:
            self.canvas.set_split_mode(False)

    def _push_history_step(self, path: str):
        if not path or not os.path.isfile(path):
            return
        ap = os.path.abspath(path)
        if self._history_stack and 0 <= self._history_idx < len(self._history_stack) and self._history_stack[self._history_idx] == ap:
            self._sync_history_btns()
            return
        if self._history_idx < len(self._history_stack) - 1:
            self._history_stack = self._history_stack[:self._history_idx + 1]
        self._history_stack.append(ap)
        if len(self._history_stack) > 30:
            self._history_stack = self._history_stack[-30:]
        self._history_idx = len(self._history_stack) - 1
        self._sync_history_btns()

    def _sync_history_btns(self):
        if hasattr(self, "undo_btn"):
            self.undo_btn.setEnabled(self._history_idx > 0)
        if hasattr(self, "redo_btn"):
            self.redo_btn.setEnabled(self._history_idx < len(self._history_stack) - 1)

    def _on_undo_canvas(self):
        if self._history_idx > 0:
            self._history_idx -= 1
            self._display_image_from_path(self._history_stack[self._history_idx])
            self._sync_history_btns()

    def _on_redo_canvas(self):
        if self._history_idx < len(self._history_stack) - 1:
            self._history_idx += 1
            self._display_image_from_path(self._history_stack[self._history_idx])
            self._sync_history_btns()

    def _display_image_from_path(self, path: str):
        if not path or not os.path.isfile(path):
            return
        self._navigating_history = True
        try:
            self._current_image_path = path
            with Image.open(path) as im:
                self._orig_pil = im.convert("RGB")
            self._apply_filters_to_canvas(reset_view=False)
            self._read_image_meta(path)
        except Exception as e:
            self.status_lbl.setText(f"⚠ Görsel açılamadı: {e}")
        finally:
            self._navigating_history = False

    def _read_image_meta(self, path: str):
        self._cached_img_meta = {}
        try:
            with Image.open(path) as im:
                meta = getattr(im, "text", {}) or {}
                if meta.get("prompt", "").strip():
                    self._cached_img_meta = dict(meta)
                    if hasattr(self, "restore_meta_btn"):
                        self.restore_meta_btn.setVisible(True)
                    return
        except Exception:
            pass
        if hasattr(self, "restore_meta_btn"):
            self.restore_meta_btn.setVisible(False)

    def _on_restore_recipe_clicked(self):
        m = self._cached_img_meta
        if not m:
            return
        if "prompt" in m and hasattr(self, "prompt_text"):
            self.prompt_text.setPlainText(m["prompt"])
        if "negative_prompt" in m and hasattr(self, "neg_edit"):
            self.neg_edit.setText(m["negative_prompt"])
        if hasattr(self, "model_drawer"):
            md = self.model_drawer
            try:
                if m.get("steps"):
                    md.steps_spin.setValue(int(float(m["steps"])))
                if m.get("cfg"):
                    md.cfg_spin.setValue(float(m["cfg"]))
                if m.get("guidance"):
                    md.guid_spin.setValue(float(m["guidance"]))
                if m.get("seed"):
                    md.seed_spin.setValue(int(m["seed"]))
                if m.get("sampler") and (i := md.sampler_combo.findData(m["sampler"])) >= 0:
                    md.sampler_combo.setCurrentIndex(i)
                if m.get("scheduler") and (i := md.sched_combo.findData(m["scheduler"])) >= 0:
                    md.sched_combo.setCurrentIndex(i)
                if m.get("strength"):
                    md.strength_spin.setValue(float(m["strength"]))
            except Exception:
                pass
        self.status_lbl.setText(i18n.pick("✓ PNG içindeki tüm tarif (istem, seed, adım, CFG, sampler) geri yüklendi!", "✓ Full PNG recipe restored!"))
