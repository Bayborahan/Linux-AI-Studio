"""Linux AI Studio — Medya (Müzik / Görsel / Video) Paket & Eksik Bileşen Çekmecesi Mixin'i."""
import os
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QMessageBox, QSizePolicy
from PyQt6.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from core.i18n import i18n
from core.hardware_detector import HardwareDetector
from core.gguf_metadata import analyze_model_file
from core.hf.smart_helper import resolve_file_redownload_source
from core.media_bundle_analyzer import HFBundleCompanionWorker, get_recommended_companions_for_repo
from core.component_pool import (
    build_slot_status_matrix,
    find_compatible_disk_components,
    find_compatible_models_for_component,
    link_component_to_bundle,
)
from ui.widgets.models.cards import _format_ctx, _format_chip_spec
from ui.widgets.music.icons import load_svg_icon


class FileRedownloadResolverWorker(QThread):
    """Bozuk / 0-bayt / eksik parça dosyalarının orijinal HF kaynağını arka planda bulur."""
    resolved = pyqtSignal(list)  # list of {"item": dict, "res": dict}

    def __init__(self, items: list, guessed_repo: str = "", search_hint: str = "", download_tasks: dict = None, parent=None):
        super().__init__(parent)
        self._items = list(items or [])
        self._guessed_repo = guessed_repo or ""
        self._search_hint = search_hint or ""
        self._download_tasks = dict(download_tasks or {})

    def run(self):
        out = []
        for it in self._items:
            fn = it.get("filename") or os.path.basename(str(it.get("path") or ""))
            res = resolve_file_redownload_source(
                fn,
                guessed_repo=self._guessed_repo,
                search_hint=self._search_hint,
                download_tasks=self._download_tasks,
            )
            out.append({"item": it, "res": res})
        self.resolved.emit(out)


class MediaDrawerMixin:
    @staticmethod
    def _make_compact_redownload_btn(text: str, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        b.setIcon(load_svg_icon("ui_refresh.svg", "#ffffff", 11))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFixedHeight(22)
        b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        b.setStyleSheet(
            "QPushButton { background: #2563eb; color: #ffffff; border: 1px solid #3b82f6; "
            "border-radius: 5px; padding: 1px 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #1d4ed8; }"
            "QPushButton:disabled { background: #334155; color: #94a3b8; border-color: #475569; }"
        )
        if tip:
            b.setToolTip(tip)
        return b

    def set_all_media_bundles(self, bundles: list):
        self._all_media_bundles = list(bundles or [])

    def _get_all_media_bundles(self) -> list:
        return list(getattr(self, "_all_media_bundles", None) or [])

    def _link_disk_component_clicked(self, src_path: str, target_folder: str, btn: QPushButton = None):
        ok, _dst, msg = link_component_to_bundle(src_path, target_folder)
        if ok:
            if btn is not None:
                btn.setText(i18n.pick("✓ Bağlandı", "✓ Linked"))
                btn.setEnabled(False)
            self.bundle_files_changed.emit()
        else:
            QMessageBox.warning(self, i18n.pick("Bağlama Hatası", "Link Error"), msg)

    def _link_component_to_all(self, src_path: str, target_folders: list):
        linked = 0
        for tf in target_folders:
            ok, _, _ = link_component_to_bundle(src_path, tf)
            if ok:
                linked += 1
        if linked > 0:
            QMessageBox.information(
                self,
                i18n.pick("Bileşen Bağlandı", "Component Linked"),
                i18n.pick(
                    f"✅ '{os.path.basename(src_path)}' toplam {linked} uyumlu modele 0 MB symlink ile bağlandı.",
                    f"✅ Linked '{os.path.basename(src_path)}' to {linked} compatible models via 0 MB symlinks.",
                ),
            )
            self.bundle_files_changed.emit()

    def _build_media_panel(self, m: dict):
        cat = m.get("category", "photo")
        alloc = self.config.get("hardware_allocation", {}).get(cat, {})
        hw = HardwareDetector.resolve_allocated_gpu(alloc)
        all_bundles = self._get_all_media_bundles()
        has_main = bool(m.get("has_main_model", True))
        is_comp_pack = bool(m.get("is_companion_pack")) or (not has_main)

        # ---- 1. Üst Paket Özeti & Format Rozetleri ----
        top_box = QFrame()
        top_box.setProperty("class", "settings-group")
        tl = QVBoxLayout(top_box)
        tl.setContentsMargins(10, 8, 10, 8)
        tl.setSpacing(5)

        name_lbl = QLabel(m["name"])
        name_lbl.setProperty("role", "model-name")
        name_lbl.setWordWrap(True)
        tl.addWidget(name_lbl)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(5)
        for fmt in (m.get("formats") or [m.get("format", "MODEL")]):
            lbl_t, cls_t, tip_t = _format_chip_spec(fmt)
            fc = QLabel(lbl_t)
            fc.setProperty("class", cls_t)
            fc.setToolTip(tip_t)
            chip_row.addWidget(fc)

        if m.get("family"):
            fam_c = QLabel(f"{m['family']} ({m.get('engine_hint', '')})")
            fam_c.setProperty("class", "badge")
            chip_row.addWidget(fam_c)

        if is_comp_pack:
            rdy = QLabel(i18n.pick("🧩 Tekil Bileşen Paketi", "🧩 Companion Pack"))
            rdy.setProperty("class", "cap-chip-tech")
        elif m.get("is_ready", True) and not (m.get("corrupt_files") or m.get("missing_shards")):
            rdy = QLabel(i18n.pick("✓ Hazır", "✓ Ready"))
            rdy.setProperty("class", "badge-live")
        elif m.get("corrupt_count", 0) > 0:
            rdy = QLabel(f"✖ {m.get('corrupt_count', 0)} {i18n.pick('Bozuk', 'Corrupt')}")
            rdy.setProperty("class", "cap-chip-audio")
        else:
            rdy = QLabel(f"⚠ {m.get('missing_count', 0) or len(m.get('missing_shards') or [])} {i18n.pick('Eksik', 'Missing')}")
            rdy.setProperty("class", "cap-chip-audio")
        chip_row.addWidget(rdy)
        chip_row.addStretch()
        tl.addLayout(chip_row)

        prim = hw["primary"]
        v_txt = f"{prim['effective_vram_gb']:.1f} GB" if not prim.get("is_cpu") else f"RAM {hw['ram_total_gb']:.1f} GB"
        meta_lbl = QLabel(
            f"{m.get('file_count', 1)} {i18n.pick('dosya', 'files')}  •  {i18n.pick('Toplam', 'Total')}: {m.get('size', '—')}  •  "
            f"{i18n.pick('Donanım', 'Hardware')}: {hw['engine']} ({prim['name']} • {v_txt})"
        )
        meta_lbl.setProperty("role", "model-meta")
        meta_lbl.setWordWrap(True)
        tl.addWidget(meta_lbl)

        folder_p = m.get("folder_path") or str(Path(m["path"]).parent)
        p_lbl = QLabel(folder_p)
        p_lbl.setProperty("role", "mono-path")
        p_lbl.setWordWrap(True)
        p_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tl.addWidget(p_lbl)
        self.body_layout.addWidget(top_box)

        # ---- 2. Kaydırılabilir İçerik: Klasördeki Dosyalar (EN) + Eksik Bileşenler & Varyasyonlar ----
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.setSpacing(8)

        # A0) Tekil Bileşen Paketi ise: Uyumlu Kurulu Ana Modellere 1-Tıkla Bağlama Paneli!
        if is_comp_pack:
            cp_box = QFrame()
            cp_box.setProperty("class", "settings-group")
            cpl = QVBoxLayout(cp_box)
            cpl.setContentsMargins(10, 8, 10, 8)
            cpl.setSpacing(6)

            cp_title = QLabel(i18n.pick(
                "🧩 Tekil Bileşen Paketi — Ana Model Dosyası Yok",
                "🧩 Standalone Companion Pack — No Primary Model File",
            ))
            cp_title.setProperty("role", "section-title")
            cpl.addWidget(cp_title)

            cp_desc = QLabel(i18n.pick(
                "Bu klasör tek başına çalışan bir model değildir; yalnızca ek bileşen (Dil Kodlayıcı, VAE/Codec, Vision mmproj veya LoRA) içerir. "
                "Aşağıda bu dosyaların matematiksel Tensör DNA'sı ile uyumlu kurulu ana modelleriniz otomatik listelenir — tek tıkla 0 MB symlink ile bağlayabilirsiniz:",
                "This folder is not a standalone runnable model; it only contains companion file(s) (Text Encoder, VAE/Codec, mmproj, or LoRA). "
                "Installed main models whose Tensor DNA matches these files are listed below — link them in 1 click via 0 MB symlink:",
            ))
            cp_desc.setProperty("role", "model-meta")
            cp_desc.setWordWrap(True)
            cpl.addWidget(cp_desc)

            any_target_shown = False
            for fi in (m.get("files") or []):
                if fi.get("role_key") == "config":
                    continue
                compat_models = find_compatible_models_for_component(fi, all_bundles, category=cat)
                if not compat_models:
                    continue
                any_target_shown = True
                f_card = QFrame()
                f_card.setProperty("class", "bundle-file-row")
                fcl = QVBoxLayout(f_card)
                fcl.setContentsMargins(8, 6, 8, 6)
                fcl.setSpacing(4)

                f_top = QHBoxLayout()
                f_top.addWidget(QLabel(f"🔗 <b>{fi['filename']}</b>  ({fi.get('role_label', '')})"), 1)
                unlinked_dirs = [cm["folder_path"] for cm in compat_models if not cm["already_linked"]]
                if len(unlinked_dirs) >= 2:
                    all_btn = QPushButton(i18n.pick(f"🔗 Tümüne Bağla ({len(unlinked_dirs)})", f"🔗 Link All ({len(unlinked_dirs)})"))
                    all_btn.setProperty("class", "primary-btn")
                    all_btn.setFixedHeight(24)
                    all_btn.clicked.connect(lambda _c=False, sp=fi["path"], dirs=unlinked_dirs: self._link_component_to_all(sp, dirs))
                    f_top.addWidget(all_btn)
                fcl.addLayout(f_top)

                for cm in compat_models[:10]:
                    mrow = QHBoxLayout()
                    mrow.setSpacing(6)
                    badge_txt = (
                        i18n.pick("✓ Bağlı", "✓ Linked") if cm["already_linked"]
                        else (i18n.pick("⚠ Eksik Slotu Doldurur", "⚠ Fills Missing Slot") if cm["missing_this_role"]
                              else i18n.pick("✓ Uyumlu", "✓ Compatible"))
                    )
                    mlbl = QLabel(f"• {cm['bundle_name']}  ({badge_txt})")
                    mlbl.setProperty("role", "model-meta")
                    mlbl.setWordWrap(True)
                    mrow.addWidget(mlbl, 1)

                    lbtn = QPushButton(i18n.pick("✓ Bağlı", "✓ Linked") if cm["already_linked"] else i18n.pick("🔗 0 MB Bağla", "🔗 Link 0 MB"))
                    lbtn.setProperty("class", "mini-btn" if cm["already_linked"] else "primary-btn")
                    lbtn.setEnabled(not cm["already_linked"])
                    lbtn.setFixedHeight(24)
                    if not cm["already_linked"]:
                        lbtn.clicked.connect(
                            lambda _c=False, sp=fi["path"], tf=cm["folder_path"], b=lbtn: self._link_disk_component_clicked(sp, tf, b)
                        )
                    mrow.addWidget(lbtn)
                    fcl.addLayout(mrow)
                cpl.addWidget(f_card)

            if not any_target_shown:
                no_m = QLabel(i18n.pick(
                    "ℹ Diskinizde bu bileşenle eşleşen kurulu bir ana model henüz bulunamadı. Uyumlu bir ana model indirdiğinizde burada otomatik görünecek.",
                    "ℹ No installed main model matching this component was found yet. Once you download a compatible model, it will appear here automatically.",
                ))
                no_m.setProperty("role", "model-meta")
                no_m.setWordWrap(True)
                cpl.addWidget(no_m)
            il.addWidget(cp_box)

        # A0-b) Çalıştırılabilir Ana Model ise: 4 Durumlu Slot Özet Tablosu (Hazır / Diskte Var / İndir / Uyumsuz)
        if has_main:
            slot_matrix = build_slot_status_matrix(m, all_bundles)
            if slot_matrix:
                sm_box = QFrame()
                sm_box.setProperty("class", "settings-group")
                sml = QVBoxLayout(sm_box)
                sml.setContentsMargins(10, 8, 10, 8)
                sml.setSpacing(4)
                sm_t = QLabel(i18n.pick("🧬 Model Bileşen Sözleşmesi (Slot Durumu)", "🧬 Model Component Contract (Slot Status)"))
                sm_t.setProperty("role", "section-title")
                sml.addWidget(sm_t)

                for sl in slot_matrix:
                    srow = QHBoxLayout()
                    srow.setSpacing(6)
                    st = sl["state"]
                    if st == "ready":
                        icon_s = "🟢"
                        f_names = ", ".join(f["filename"] for f in sl["local_files"][:2])
                        detail_s = f_names + (f" (+{len(sl['local_files']) - 2})" if len(sl["local_files"]) > 2 else "")
                    elif st == "disk_match":
                        icon_s = "🔗"
                        dm0 = sl["disk_matches"][0]
                        detail_s = i18n.pick(
                            f"Diskte başka klasörde var: {dm0['filename']} ({dm0.get('source_bundle', '')})",
                            f"Found on disk: {dm0['filename']} ({dm0.get('source_bundle', '')})",
                        )
                    elif st == "corrupt":
                        icon_s = "❌"
                        cf0 = (sl.get("corrupt_files") or [{}])[0]
                        detail_s = i18n.pick(
                            f"Bozuk / 0 bayt dosya ({cf0.get('filename', '')}) — yeniden indirilmeli",
                            f"Corrupt / 0-byte file ({cf0.get('filename', '')}) — re-download required",
                        )
                    elif st == "incompatible":
                        icon_s = "❌"
                        detail_s = i18n.pick(
                            f"Uyumsuz dosya var ({sl['incompatible_files'][0]['filename']})",
                            f"Incompatible file ({sl['incompatible_files'][0]['filename']})",
                        )
                    else:
                        icon_s = "⬇️"
                        detail_s = i18n.pick("Eksik — aşağıdan HF'den indirebilirsiniz", "Missing — download from HF below")

                    sl_lbl = QLabel(f"{icon_s} <b>{sl['role_label']}:</b>  <span style='color:#94a3b8'>{detail_s}</span>")
                    sl_lbl.setWordWrap(True)
                    srow.addWidget(sl_lbl, 1)

                    if sl.get("disk_matches") and st in ("disk_match", "incompatible"):
                        dm0 = sl["disk_matches"][0]
                        qlink = QPushButton(i18n.pick("🔗 0 MB Bağla", "🔗 Link 0 MB"))
                        qlink.setProperty("class", "primary-btn")
                        qlink.setFixedHeight(24)
                        qlink.setToolTip(f"{dm0['path']} → {folder_p}")
                        qlink.clicked.connect(
                            lambda _c=False, sp=dm0["path"], tf=folder_p, b=qlink: self._link_disk_component_clicked(sp, tf, b)
                        )
                        srow.addWidget(qlink)
                    sml.addLayout(srow)
                il.addWidget(sm_box)

        # A-Corrupt) Bozuk / 0-Bayt Dosyalar ve Eksik Parçalar (Tek Tıkla Yeniden İndirme)
        corrupt_files = list(m.get("corrupt_files") or [])
        missing_shards = list(m.get("missing_shards") or [])
        if corrupt_files or missing_shards:
            cor_box = QFrame()
            cor_box.setProperty("class", "missing-warn-card")
            cbl = QVBoxLayout(cor_box)
            cbl.setContentsMargins(10, 8, 10, 8)
            cbl.setSpacing(6)

            ch_top = QHBoxLayout()
            tot_bad = len(corrupt_files) + len(missing_shards)
            ct_lbl = QLabel(i18n.tr(
                "models.corrupt_banner_title",
                f"⚠ Bütünlüğü Bozuk / Eksik Dosyalar Tespit Edildi ({tot_bad})",
            ).replace("{count}", str(tot_bad)))
            ct_lbl.setProperty("role", "section-title")
            ch_top.addWidget(ct_lbl, 1)

            repair_items = list(corrupt_files) + [
                {"filename": sh, "path": str(Path(folder_p) / sh), "is_missing_shard": True}
                for sh in missing_shards
            ]
            repair_all_btn = self._make_compact_redownload_btn(
                i18n.tr("models.btn_redownload_all_corrupt", "Yeniden İndir (Tümü)"),
                i18n.pick("Tüm bozuk ve eksik dosyaları temizleyip yeniden indir", "Clean and re-download all corrupt/missing files"),
            )
            repair_all_btn.setEnabled(self.download_manager is not None)
            repair_all_btn.clicked.connect(
                lambda _c=False, its=repair_items, b=repair_all_btn, md=m, fdir=folder_p, ccat=cat: self._start_redownload_corrupt_files(its, b, md, fdir, ccat)
            )
            ch_top.addWidget(repair_all_btn)
            cbl.addLayout(ch_top)

            c_sub = QLabel(i18n.pick(
                "Aşağıdaki dosyalar 0 bayt, yarım kesilmiş, kırık bağlantı veya eksik parça durumunda. 'Yeniden İndir' bozuk dosyayı temizleyip orijinal Hugging Face kaynağından 4x hızla doğrudan bu klasöre indirir:",
                "The files below are 0 bytes, truncated, broken symlinks, or missing split shards. 'Re-Download' removes the corrupt file and fetches a fresh copy directly into this folder (4x):",
            ))
            c_sub.setProperty("role", "model-meta")
            c_sub.setWordWrap(True)
            cbl.addWidget(c_sub)

            for cf in corrupt_files:
                cr = QHBoxLayout()
                cr.setSpacing(6)
                clb = QLabel(f"✖ <b>{cf['filename']}</b> — {cf.get('corrupt_reason') or i18n.pick('Bozuk / 0 bayt', 'Corrupt / 0 bytes')}")
                clb.setProperty("role", "model-meta")
                clb.setWordWrap(True)
                cr.addWidget(clb, 1)
                rb = self._make_compact_redownload_btn(i18n.tr("models.btn_redownload_file", "Yeniden İndir"))
                rb.setEnabled(self.download_manager is not None)
                rb.clicked.connect(
                    lambda _c=False, it=cf, b=rb, md=m, fdir=folder_p, ccat=cat: self._start_redownload_corrupt_files([it], b, md, fdir, ccat)
                )
                cr.addWidget(rb)
                cbl.addLayout(cr)

            for sh in missing_shards:
                sr_row = QHBoxLayout()
                sr_row.setSpacing(6)
                slb = QLabel(f"✖ <b>{sh}</b> — {i18n.pick('Eksik bölünmüş model parçası', 'Missing split model shard')}")
                slb.setProperty("role", "model-meta")
                slb.setWordWrap(True)
                sr_row.addWidget(slb, 1)
                sh_item = {"filename": sh, "path": str(Path(folder_p) / sh), "is_missing_shard": True}
                srb = self._make_compact_redownload_btn(i18n.tr("models.btn_redownload_file", "Yeniden İndir"))
                srb.setEnabled(self.download_manager is not None)
                srb.clicked.connect(
                    lambda _c=False, it=sh_item, b=srb, md=m, fdir=folder_p, ccat=cat: self._start_redownload_corrupt_files([it], b, md, fdir, ccat)
                )
                sr_row.addWidget(srb)
                cbl.addLayout(sr_row)

            il.addWidget(cor_box)

        # A) Eksik Bileşenler & Tamamlama Varyasyonları
        missing_list = m.get("missing_components") or []
        if missing_list:
            warn_box = QFrame()
            warn_box.setProperty("class", "missing-warn-card")
            wl = QVBoxLayout(warn_box)
            wl.setContentsMargins(10, 8, 10, 8)
            wl.setSpacing(7)

            wh = QHBoxLayout()
            w_title = QLabel(f"⚠ Missing Required Components ({len(missing_list)})")
            w_title.setProperty("role", "section-title")
            wh.addWidget(w_title, 1)
            wl.addLayout(wh)

            w_sub = QLabel(
                "This model folder is missing companion files required to run properly. "
                "Pick any variation below to download directly into this model folder (4x multi-connection):"
            )
            w_sub.setProperty("role", "model-meta")
            w_sub.setWordWrap(True)
            wl.addWidget(w_sub)

            for mc in missing_list:
                comp_card = QFrame()
                comp_card.setProperty("class", "bundle-file-row")
                cl = QVBoxLayout(comp_card)
                cl.setContentsMargins(8, 6, 8, 6)
                cl.setSpacing(4)

                ch = QHBoxLayout()
                rl = QLabel(f"✖ {mc['role_label']}")
                rl.setProperty("role", "meter-device-name")
                ch.addWidget(rl, 1)
                cl.addLayout(ch)

                dlbl = QLabel(mc.get("desc_en", ""))
                dlbl.setProperty("role", "model-meta")
                dlbl.setWordWrap(True)
                cl.addWidget(dlbl)

                for var in (mc.get("variations") or []):
                    vrow = QHBoxLayout()
                    vrow.setSpacing(6)
                    q_chip = QLabel(var.get("quant") or var.get("format", ""))
                    q_chip.setProperty("class", "cap-chip-tech")
                    vrow.addWidget(q_chip)

                    vlbl = QLabel(f"{var['label']}  ({var.get('size', '—')})")
                    vlbl.setProperty("role", "model-meta")
                    vlbl.setWordWrap(True)
                    vrow.addWidget(vlbl, 1)

                    dl_b = QPushButton(i18n.pick("⬇ İndir (4x)", "⬇ Download (4x)"))
                    dl_b.setProperty("class", "primary-btn")
                    dl_b.setFixedHeight(26)
                    dl_b.clicked.connect(
                        lambda _c, v=var, b=dl_b, fdir=folder_p, ccat=cat: self._trigger_companion_download(v, b, fdir, ccat)
                    )
                    vrow.addWidget(dl_b)
                    cl.addLayout(vrow)

                wl.addWidget(comp_card)

            il.addWidget(warn_box)

        # A2) Ana Dosyanın Derin Teknik Kimliği (CMF / SafeTensors / ONNX / GGUF)
        try:
            prim_meta = analyze_model_file(m["path"], category=cat)
            kv_p = prim_meta.get("inspector_kv") or {}
            tech_parts = [
                f"Quant: {prim_meta.get('quant', '—')}",
                f"{i18n.pick('Parametre', 'Params')}: {prim_meta.get('params', '—')}",
            ]
            if prim_meta.get("block_count"):
                tech_parts.append(f"{i18n.pick('Katman', 'Layers')}: {prim_meta['block_count']}")
            if prim_meta.get("context_window"):
                tech_parts.append(f"{i18n.pick('Bağlam', 'Context')}: {_format_ctx(prim_meta['context_window'])}")
            if prim_meta.get("arch"):
                tech_parts.append(f"{i18n.pick('Mimari', 'Arch')}: {prim_meta['arch'].upper()}")

            tech_box = QFrame()
            tech_box.setProperty("class", "settings-group")
            t_lay = QVBoxLayout(tech_box)
            t_lay.setContentsMargins(10, 8, 10, 8)
            t_lay.setSpacing(4)
            tt = QLabel(i18n.pick("🔬 Ana Dosya Teknik Kimliği", "🔬 Primary File Technical Identity"))
            tt.setProperty("role", "section-title")
            t_lay.addWidget(tt)
            tl_m = QLabel("  •  ".join(tech_parts))
            tl_m.setProperty("role", "model-meta")
            tl_m.setWordWrap(True)
            t_lay.addWidget(tl_m)

            pm_caps = prim_meta.get("capabilities") or {}
            p_chips = []
            if pm_caps.get("moe"): p_chips.append((pm_caps.get("moe_label") or "MoE", "cap-chip-tech"))
            if pm_caps.get("yarn"): p_chips.append(("YaRN", "cap-chip-tech"))
            if pm_caps.get("mtp"): p_chips.append(("MTP", "cap-chip-tech"))
            if pm_caps.get("vision"): p_chips.append((i18n.pick("👁 Görsel", "👁 Vision"), "cap-chip-vision"))
            if pm_caps.get("audio"): p_chips.append((i18n.pick("🎧 Ses", "🎧 Audio"), "cap-chip-audio"))
            if p_chips:
                pc_row = QHBoxLayout(); pc_row.setSpacing(5)
                for ptxt, pcls in p_chips:
                    plb = QLabel(ptxt); plb.setProperty("class", pcls); pc_row.addWidget(plb)
                pc_row.addStretch()
                t_lay.addLayout(pc_row)
            if kv_p:
                sample_kv = "  •  ".join(f"{k.split('.')[-1]}={v}" for k, v in list(kv_p.items())[:5])
                sk_l = QLabel(sample_kv)
                sk_l.setProperty("role", "model-meta")
                sk_l.setWordWrap(True)
                t_lay.addWidget(sk_l)
            il.addWidget(tech_box)
        except Exception:
            pass

        # B) Klasördeki Mevcut Dosyalar (Rol, Uyumluluk & Tek Tıkla Silme)
        files_box = QFrame()
        files_box.setProperty("class", "settings-group")
        fl = QVBoxLayout(files_box)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(6)

        f_hdr_row = QHBoxLayout()
        f_hdr_row.setSpacing(6)
        ftitle = QLabel(
            f"📁 {i18n.pick('Klasördeki Dosyalar', 'Files in Model Folder')} ({len(m.get('files') or [])})"
        )
        ftitle.setProperty("role", "section-title")
        f_hdr_row.addWidget(ftitle, 1)

        incompat_files = [fi for fi in (m.get("files") or []) if fi.get("compatible") is False]
        if incompat_files:
            clean_inc_btn = QPushButton(
                i18n.pick(f"🧹 Uyumsuzları Sil ({len(incompat_files)})", f"🧹 Clean Incompatible ({len(incompat_files)})")
            )
            clean_inc_btn.setProperty("class", "mini-btn")
            clean_inc_btn.setToolTip(
                i18n.pick("Bu modelle uyumsuz işaretlenmiş tüm dosyaları diskten sil", "Delete all incompatible files in this model folder")
            )
            clean_inc_btn.clicked.connect(lambda _c, lst=incompat_files: self._delete_bundle_files(lst))
            f_hdr_row.addWidget(clean_inc_btn)
        fl.addLayout(f_hdr_row)

        for f_item in (m.get("files") or []):
            frow = QFrame()
            frow.setProperty("class", "bundle-file-row")
            fv = QVBoxLayout(frow)
            fv.setContentsMargins(8, 6, 8, 6)
            fv.setSpacing(3)

            fh = QHBoxLayout()
            fh.setSpacing(5)
            fn_lbl = QLabel(f_item["filename"])
            fn_lbl.setProperty("role", "meter-device-name")
            fn_lbl.setWordWrap(True)
            fh.addWidget(fn_lbl, 1)

            fmt_t, fmt_cls, _ = _format_chip_spec(f_item.get("format", ""))
            f_chip = QLabel(fmt_t)
            f_chip.setProperty("class", fmt_cls)
            fh.addWidget(f_chip)

            sz_lbl = QLabel(f_item.get("size_str", ""))
            sz_lbl.setProperty("role", "model-meta")
            fh.addWidget(sz_lbl)
            fv.addLayout(fh)

            role_row = QHBoxLayout()
            role_row.setSpacing(6)
            rc = QLabel(f_item.get("role_label", "Model File"))
            rc.setProperty("class", "cap-chip-vision" if f_item.get("is_primary") else "badge")
            role_row.addWidget(rc)
            if f_item.get("quant") and f_item.get("quant") != f_item.get("format"):
                qc = QLabel(f_item["quant"])
                qc.setProperty("class", "cap-chip-tech")
                role_row.addWidget(qc)
            if f_item.get("corrupt"):
                cor_c = QLabel(i18n.pick("✖ Bozuk / 0 B", "✖ Corrupt / 0 B") if int(f_item.get("size_bytes") or 0) == 0 else i18n.pick("✖ Bozuk Dosya", "✖ Corrupt File"))
                cor_c.setProperty("class", "cap-chip-audio")
                role_row.addWidget(cor_c)
            if f_item.get("compatible") is False:
                ic_c = QLabel(i18n.pick("⚠ Uyumsuz", "⚠ Incompatible"))
                ic_c.setProperty("class", "cap-chip-audio")
                role_row.addWidget(ic_c)
            role_row.addStretch()
            if f_item.get("corrupt") and self.download_manager is not None:
                redl_f_btn = self._make_compact_redownload_btn(
                    i18n.tr("models.btn_redownload_file", "Yeniden İndir"),
                    i18n.pick(f"Bozuk dosyayı temizleyip yeniden indir: {f_item['filename']}", f"Clean and re-download: {f_item['filename']}"),
                )
                redl_f_btn.clicked.connect(
                    lambda _c=False, it=f_item, b=redl_f_btn, md=m, fdir=folder_p, ccat=cat: self._start_redownload_corrupt_files([it], b, md, fdir, ccat)
                )
                role_row.addWidget(redl_f_btn)
            if f_item.get("is_primary") and not f_item.get("corrupt"):
                use_q_btn = QPushButton(i18n.pick("▶ Bu Quant ile Aç", "▶ Open with Quant"))
                use_q_btn.setProperty("class", "mini-btn")
                use_q_btn.setToolTip(i18n.pick(f"Stüdyoda doğrudan bu quant dosyasını seç: {f_item['filename']}", f"Open this quant directly in Studio: {f_item['filename']}"))
                use_q_btn.clicked.connect(
                    lambda _c, c_cat=cat, fp_q=f_item["path"]: self.open_studio_requested.emit(c_cat, fp_q)
                )
                role_row.addWidget(use_q_btn)

            del_f_btn = QPushButton()
            del_f_btn.setFixedSize(24, 22)
            del_f_btn.setIcon(load_svg_icon("music_trash.svg", "#f87171", 12))
            del_f_btn.setProperty("class", "mini-btn")
            del_f_btn.setToolTip(i18n.pick(f"Bu dosyayı diskten sil: {f_item['filename']}", f"Delete this file from disk: {f_item['filename']}"))
            del_f_btn.clicked.connect(lambda _c, fi_del=f_item: self._delete_bundle_files([fi_del]))
            role_row.addWidget(del_f_btn)
            fv.addLayout(role_row)

            if f_item.get("corrupt") and f_item.get("corrupt_reason"):
                cor_r = QLabel(f"✖ {f_item['corrupt_reason']}")
                cor_r.setProperty("class", "lock-banner")
                cor_r.setWordWrap(True)
                fv.addWidget(cor_r)
            if f_item.get("compatible") is False and f_item.get("compat_reason"):
                inc_r = QLabel(f"⚠ {f_item['compat_reason']}")
                inc_r.setProperty("class", "lock-banner")
                inc_r.setWordWrap(True)
                fv.addWidget(inc_r)
            desc_lbl = QLabel(f_item.get("desc_en", ""))
            desc_lbl.setProperty("role", "model-meta")
            desc_lbl.setWordWrap(True)
            fv.addWidget(desc_lbl)
            fl.addWidget(frow)

        il.addWidget(files_box)

        # B2) Dosyalar Tam Olsa Bile: Uyumlu Dil Kodlayıcı / VAE / LoRA Varyasyonları (Farklı Quant & Sansürsüz)
        # Bozuk / 0-bayt dosyalar "Yüklü" sayılmaz ki tek tıkla yeniden indirilebilsin!
        existing_lower = {
            str(fi.get("filename") or "").lower()
            for fi in (m.get("files") or [])
            if not fi.get("corrupt") and ("size_bytes" not in fi or int(fi.get("size_bytes") or 0) > 0)
        }
        rec_info = get_recommended_companions_for_repo(
            m.get("guessed_repo") or m.get("name", ""),
            cat,
            existing_files=[{"display_name": fi.get("filename", "")} for fi in (m.get("files") or [])],
        )
        rec_groups = rec_info.get("groups") or []
        if rec_groups:
            alt_box = QFrame()
            alt_box.setProperty("class", "settings-group")
            al = QVBoxLayout(alt_box)
            al.setContentsMargins(10, 8, 10, 8)
            al.setSpacing(6)

            alt_top = QHBoxLayout()
            tot_vars = sum(len(g.get("variations") or []) for g in rec_groups)
            alt_title = QLabel(
                i18n.pick(
                    f"🔄 Farklı Dil Kodlayıcı / VAE / LoRA Quant'ları ({tot_vars})",
                    f"🔄 Alternate Encoder / VAE / LoRA Quants ({tot_vars})",
                )
            )
            alt_title.setProperty("role", "section-title")
            alt_top.addWidget(alt_title, 1)

            alt_content = QWidget()
            acl = QVBoxLayout(alt_content)
            acl.setContentsMargins(0, 4, 0, 0)
            acl.setSpacing(6)
            # Dosyalar tamsa düzenli kalması için açılır-kapanır; eksik yoksa tek tıkla açılır!
            start_expanded = bool(missing_list)
            alt_content.setVisible(start_expanded)

            toggle_alt_btn = QPushButton(
                i18n.pick("Gizle ▲", "Hide ▲") if start_expanded else i18n.pick("Seçenekleri Göster ▼", "Show Options ▼")
            )
            toggle_alt_btn.setProperty("class", "mini-btn")
            toggle_alt_btn.setCheckable(True)
            toggle_alt_btn.setChecked(start_expanded)

            def _on_toggle_alt(ch, w=alt_content, b=toggle_alt_btn):
                w.setVisible(ch)
                b.setText(i18n.pick("Gizle ▲", "Hide ▲") if ch else i18n.pick("Seçenekleri Göster ▼", "Show Options ▼"))

            toggle_alt_btn.toggled.connect(_on_toggle_alt)
            alt_top.addWidget(toggle_alt_btn)
            al.addLayout(alt_top)

            alt_hint = QLabel(
                i18n.pick(
                    "Dosyalarınız tam olsa bile daha yüksek/hafif quant, sansürsüz (abliterated) dil kodlayıcı veya hızlandırma LoRA'sını doğrudan bu klasöre indirebilirsiniz.",
                    "Even when all required files are present, you can download higher/lighter quants, uncensored (abliterated) encoders, or speed LoRAs directly into this folder.",
                )
            )
            alt_hint.setProperty("role", "model-meta")
            alt_hint.setWordWrap(True)
            al.addWidget(alt_hint)

            for grp in rec_groups:
                g_card = QFrame()
                g_card.setProperty("class", "bundle-file-row")
                gl = QVBoxLayout(g_card)
                gl.setContentsMargins(8, 6, 8, 6)
                gl.setSpacing(4)

                g_lbl = QLabel(f"• {grp['role_label']}")
                g_lbl.setProperty("role", "meter-device-name")
                gl.addWidget(g_lbl)

                for var in (grp.get("variations") or []):
                    vrow = QHBoxLayout()
                    vrow.setSpacing(6)
                    q_chip = QLabel(var.get("quant") or var.get("format", ""))
                    q_chip.setProperty("class", "cap-chip-tech")
                    vrow.addWidget(q_chip)

                    vlbl = QLabel(f"{var['label']}  ({var.get('size', '—')})")
                    vlbl.setProperty("role", "model-meta")
                    vlbl.setWordWrap(True)
                    vrow.addWidget(vlbl, 1)

                    v_fname = os.path.basename(var.get("rpath", "")).lower()
                    if v_fname in existing_lower:
                        done_b = QPushButton(i18n.pick("✓ Yüklü", "✓ Installed"))
                        done_b.setProperty("class", "mini-btn")
                        done_b.setEnabled(False)
                        done_b.setFixedHeight(24)
                        vrow.addWidget(done_b)
                    else:
                        dl_b = QPushButton(i18n.pick("⬇ İndir", "⬇ Download"))
                        dl_b.setProperty("class", "primary-btn")
                        dl_b.setFixedHeight(24)
                        dl_b.clicked.connect(
                            lambda _c, v=var, b=dl_b, fdir=folder_p, ccat=cat: self._trigger_companion_download(v, b, fdir, ccat)
                        )
                        vrow.addWidget(dl_b)
                    gl.addLayout(vrow)
                acl.addWidget(g_card)

            al.addWidget(alt_content)
            il.addWidget(alt_box)

        # C) Canlı Hugging Face Deposu Ek Dosya / Farklı Model Quant Tarayıcı
        hf_box = QFrame()
        hf_box.setProperty("class", "settings-group")
        hl_hf = QVBoxLayout(hf_box)
        hl_hf.setContentsMargins(10, 8, 10, 8)
        hl_hf.setSpacing(6)

        hf_top = QHBoxLayout()
        hf_t = QLabel(i18n.pick("🤗 HF Deposundaki Diğer Model Quant'ları & Ek Dosyalar", "🤗 Other Model Quants & Files on Hugging Face"))
        hf_t.setProperty("role", "section-title")
        hf_top.addWidget(hf_t, 1)

        self.scan_hf_btn = QPushButton(i18n.pick("🔍 Diğer Quant'ları Tara", "🔍 Scan Other Quants"))
        self.scan_hf_btn.setProperty("class", "mini-btn")
        self.scan_hf_btn.clicked.connect(lambda: self._scan_hf_companions(m))
        hf_top.addWidget(self.scan_hf_btn)
        hl_hf.addLayout(hf_top)

        self.hf_comp_status = QLabel(
            i18n.pick(
                "Bu modelin Hugging Face deposundaki diğer ana model quant'larını (Q4/Q5/Q6/Q8/FP8/BF16) ve README'de önerilen dosyaları canlı tarayın.",
                "Live-scan this model's Hugging Face repo for other main-model quants (Q4/Q5/Q6/Q8/FP8/BF16) and README-linked companion files.",
            )
        )
        self.hf_comp_status.setProperty("role", "model-meta")
        self.hf_comp_status.setWordWrap(True)
        hl_hf.addWidget(self.hf_comp_status)

        self.hf_comp_layout = QVBoxLayout()
        self.hf_comp_layout.setSpacing(4)
        hl_hf.addLayout(self.hf_comp_layout)
        il.addWidget(hf_box)
        il.addStretch()

        self.body_layout.addWidget(self._wrap_in_vscroll(inner), 1)

        # ---- 3. Alt Aksiyon Barı ----
        open_dir_btn = QPushButton(i18n.pick("📂 Klasörü Aç", "📂 Open Folder"))
        open_dir_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", folder_p]) if os.path.isdir(folder_p) else None)
        self.footer_layout.addWidget(open_dir_btn)

        self.goto_dl_btn = QPushButton(i18n.pick("⬇ İndirmeler →", "⬇ Downloads →"))
        self.goto_dl_btn.setVisible(False)
        self.goto_dl_btn.clicked.connect(self.open_downloads_requested.emit)
        self.footer_layout.addWidget(self.goto_dl_btn)

        self.footer_layout.addStretch()
        studio_names = {"music": i18n.pick("Müzik Studio", "Music Studio"), "photo": i18n.pick("Görsel Studio", "Photo Studio"), "video": i18n.pick("Video Studio", "Video Studio")}
        s_name = studio_names.get(cat, "Studio")
        open_btn = QPushButton(i18n.pick(f"{s_name}'da Aç →", f"Open in {s_name} →"))
        open_btn.setProperty("class", "primary-btn")
        if is_comp_pack:
            open_btn.setEnabled(False)
            open_btn.setToolTip(i18n.pick(
                "Bu klasörde ana model dosyası yok (tekil bileşen paketi). Yukarıdan uyumlu bir ana modele bağlayın.",
                "No primary model in this folder (standalone companion pack). Link it to a compatible main model above.",
            ))
        else:
            open_btn.clicked.connect(lambda: self.open_studio_requested.emit(cat, m["path"]))
        self.footer_layout.addWidget(open_btn)
        self._loading_ui = False

    def _delete_bundle_files(self, file_items: list, confirm: bool = True) -> int:
        """Model paketindeki tek bir dosyayı veya uyumsuz dosyaları güvenli onay ile diskten siler."""
        valid = [fi for fi in (file_items or []) if fi.get("path") and (os.path.lexists(fi["path"]))]
        if not valid:
            return 0

        if confirm:
            if len(valid) == 1:
                fi = valid[0]
                is_lnk = os.path.islink(fi["path"])
                msg = (
                    i18n.pick(
                        f"Bu sembolik bağlantı kaldırılacak (hedef dosya korunur):\n\n{fi['filename']}\n{fi['path']}",
                        f"This symlink will be removed (original target file stays intact):\n\n{fi['filename']}\n{fi['path']}",
                    )
                    if is_lnk
                    else i18n.pick(
                        f"Bu dosya diskten kalıcı olarak silinecek:\n\n{fi['filename']} ({fi.get('size_str', '')})\n{fi['path']}\n\nOnaylıyor musunuz?",
                        f"This file will be permanently deleted from disk:\n\n{fi['filename']} ({fi.get('size_str', '')})\n{fi['path']}\n\nAre you sure?",
                    )
                )
            else:
                names = "\n".join(f"• {fi['filename']} ({fi.get('size_str', '')})" for fi in valid[:12])
                msg = i18n.pick(
                    f"Toplam {len(valid)} uyumsuz dosya kalıcı olarak silinecek:\n\n{names}\n\nOnaylıyor musunuz?",
                    f"{len(valid)} incompatible files will be permanently deleted:\n\n{names}\n\nAre you sure?",
                )
            ans = QMessageBox.question(
                self,
                i18n.pick("Dosyayı Sil", "Delete File"),
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return 0

        deleted = 0
        errors = []
        for fi in valid:
            fp = fi["path"]
            try:
                if os.path.islink(fp) or os.path.isfile(fp):
                    os.unlink(fp)
                    deleted += 1
            except Exception as e:
                errors.append(f"{fi.get('filename', fp)}: {e}")

        if errors and confirm:
            QMessageBox.warning(
                self,
                i18n.pick("Silme Hatası", "Delete Error"),
                "\n".join(errors),
            )
        if deleted > 0 and hasattr(self, "bundle_files_changed"):
            self.bundle_files_changed.emit()
        return deleted

    def _start_redownload_corrupt_files(self, items: list, btn: QPushButton, model_info: dict, target_folder: str, category: str):
        if self.download_manager is None or not items:
            return
        if btn is not None:
            btn.setEnabled(False)
            btn.setText(i18n.pick("🔍 Kaynak Aranıyor...", "🔍 Locating Source..."))

        tasks = getattr(self.download_manager, "tasks", None) or {}
        guessed = model_info.get("guessed_repo") or ""
        hint = model_info.get("name") or ""
        w = FileRedownloadResolverWorker(
            items=items,
            guessed_repo=guessed,
            search_hint=hint,
            download_tasks=tasks,
            parent=self,
        )
        self._redownload_worker = w
        w.resolved.connect(
            lambda results, b=btn, fdir=target_folder, ccat=category: self._on_redownload_resolved(results, b, fdir, ccat),
            Qt.ConnectionType.QueuedConnection,
        )
        w.start()

    def _on_redownload_resolved(self, results: list, btn: QPushButton, target_folder: str, category: str):
        queued = 0
        not_found = []
        for entry in (results or []):
            it = entry.get("item") or {}
            res = entry.get("res") or {}
            fn = it.get("filename") or os.path.basename(str(it.get("path") or ""))
            if not res.get("found"):
                not_found.append(f"{fn}: {res.get('error', '')}")
                continue

            # Önce bozuk 0-bayt/kesilmiş dosyayı ve artık .part dosyalarını temizle
            fp = str(it.get("path") or "")
            dst_dir = str(Path(fp).parent) if (fp and Path(fp).parent.is_dir()) else target_folder
            for cand in (fp, f"{fp}.part", f"{fp}.part.meta.json"):
                if cand and os.path.lexists(cand):
                    try:
                        os.unlink(cand)
                    except OSError:
                        pass

            f_info = {
                "display_name": fn,
                "format": res.get("format") or it.get("format") or "GGUF",
                "quant": res.get("quant") or it.get("quant") or "",
                "size_bytes": int(res.get("size_bytes") or 0),
                "parts": [{"rpath": res["rpath"], "size": int(res.get("size_bytes") or 0)}],
                "parts_count": 1,
            }
            self.download_manager.enqueue_download(res["repo_id"], category, f_info, custom_target_dir=dst_dir)
            queued += 1

        if btn is not None:
            try:
                if queued > 0:
                    btn.setText(i18n.pick(f"⏳ Kuyruğa Eklendi ({queued})", f"⏳ Queued ({queued})"))
                    btn.setEnabled(False)
                else:
                    btn.setText(i18n.tr("models.btn_redownload_file", "Yeniden İndir"))
                    btn.setEnabled(True)
            except RuntimeError:
                pass

        if queued > 0:
            if hasattr(self, "goto_dl_btn"):
                self.goto_dl_btn.setVisible(True)
            if hasattr(self, "bundle_files_changed"):
                self.bundle_files_changed.emit()

        if not_found:
            QMessageBox.warning(
                self,
                i18n.pick("Otomatik Kaynak Bulunamadı", "Auto Source Not Found"),
                i18n.pick(
                    "Bazı dosyalar Hugging Face'te otomatik eşleştirilemedi. Aşağıdaki 'Diğer Quant'ları Tara' veya Hugging Face sekmesinden manuel indirebilirsiniz:\n\n",
                    "Some files could not be automatically matched on Hugging Face. Use 'Scan Other Quants' below or the Hugging Face tab:\n\n",
                ) + "\n".join(f"• {x}" for x in not_found[:8]),
            )

    def _trigger_companion_download(self, var: dict, btn: QPushButton, target_folder: str, category: str):
        if self.download_manager is None:
            return
        fname = os.path.basename(var["rpath"])
        # Hedef klasörde aynı isimde 0-bayt / bozuk bir dosya varsa önce temizle
        dst_f = Path(target_folder) / fname
        if dst_f.is_symlink() and not dst_f.exists():
            try:
                dst_f.unlink()
            except OSError:
                pass
        elif dst_f.is_file() and dst_f.stat().st_size == 0:
            try:
                dst_f.unlink()
            except OSError:
                pass
        f_info = {
            "display_name": fname,
            "format": var.get("format", "SafeTensors"),
            "quant": var.get("quant", ""),
            "size_bytes": int(var.get("size_bytes") or 0),
            "parts": [{"rpath": var["rpath"], "size": int(var.get("size_bytes") or 0)}],
            "parts_count": 1,
        }
        self.download_manager.enqueue_download(var["repo_id"], category, f_info, custom_target_dir=target_folder)
        btn.setEnabled(False)
        btn.setText(i18n.pick("⏳ Kuyruğa Eklendi", "⏳ Queued"))
        if hasattr(self, "goto_dl_btn"):
            self.goto_dl_btn.setVisible(True)

    def _scan_hf_companions(self, m: dict):
        if not hasattr(self, "hf_comp_status"):
            return
        self.scan_hf_btn.setEnabled(False)
        self.hf_comp_status.setText("⏳ Scanning Hugging Face repository for companion files...")
        while self.hf_comp_layout.count():
            it = self.hf_comp_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        # Bozuk / 0-bayt dosyaları hariç tut ki HF taramasında yeniden indirilebilir çıksınlar!
        existing = {
            f["filename"]
            for f in (m.get("files") or [])
            if not f.get("corrupt") and ("size_bytes" not in f or int(f.get("size_bytes") or 0) > 0)
        }
        folder_p = m.get("folder_path") or str(Path(m["path"]).parent)
        self._companion_worker = HFBundleCompanionWorker(
            folder_path=folder_p,
            guessed_repo=m.get("guessed_repo", ""),
            search_hint=m.get("name", ""),
            existing_names=existing,
            parent=self
        )
        self._companion_worker.companions_ready.connect(self._on_hf_companions_ready, Qt.ConnectionType.QueuedConnection)
        self._companion_worker.start()

    @pyqtSlot(str, list, str)
    def _on_hf_companions_ready(self, folder_path: str, items: list, err: str):
        if not self.model_info or (self.model_info.get("folder_path") or str(Path(self.model_info["path"]).parent)) != folder_path:
            return
        if hasattr(self, "scan_hf_btn"):
            self.scan_hf_btn.setEnabled(True)
        if err:
            self.hf_comp_status.setText(f"⚠ Scan failed: {err}")
            return
        if not items:
            self.hf_comp_status.setText("No additional downloadable files found on Hugging Face for this repo.")
            return

        cat = self.model_info.get("category", "photo")
        self.hf_comp_status.setText(f"Found {len(items)} available files / variations on Hugging Face:")
        for var in items[:15]:
            row_f = QFrame()
            row_f.setProperty("class", "bundle-file-row")
            rh = QHBoxLayout(row_f)
            rh.setContentsMargins(6, 4, 6, 4)
            rh.setSpacing(5)
            qc = QLabel(var.get("quant") or var.get("format", ""))
            qc.setProperty("class", "cap-chip-tech")
            rh.addWidget(qc)
            lb = QLabel(f"{var['label']} ({var.get('size', '—')})")
            lb.setProperty("role", "model-meta")
            lb.setWordWrap(True)
            rh.addWidget(lb, 1)
            dl_b = QPushButton("⬇ 4x")
            dl_b.setProperty("class", "primary-btn")
            dl_b.setFixedHeight(24)
            dl_b.clicked.connect(
                lambda _c, v=var, b=dl_b, fdir=folder_path, ccat=cat: self._trigger_companion_download(v, b, fdir, ccat)
            )
            rh.addWidget(dl_b)
            self.hf_comp_layout.addWidget(row_f)
