"""Sohbet içi Onaylı Dosya İşlem Kartı (Düzenle, Oluştur, Taşı, Yeniden Adlandır, Çöp Kutusu / Sil)."""
from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
)

from core.i18n import i18n
from ui.widgets.chat.syntax_highlighter import CodeSyntaxHighlighter
from ui.widgets.music.icons import load_svg_icon


class InlineFileActionCard(QFrame):
    """
    AI'ın önerdiği dosya değiştirme / taşıma / silme / klasör oluşturma işlemleri için
    kullanıcıdan açık onay alan etkileşimli sohbet kartı.
    """

    approved = pyqtSignal(object, bool, str)  # (card, create_backup, delete_mode)
    rejected = pyqtSignal(object)  # (card,)

    def __init__(self, plan: dict, tool_call_id: str = "", parent=None):
        super().__init__(parent)
        self.plan = dict(plan or {})
        self.tool_call_id = tool_call_id or ""
        self._tool_name = str(self.plan.get("action") or "")
        self._is_native_tool = bool(tool_call_id)
        self._resolved = False

        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        action = self._tool_name
        is_permanent = action == "delete_files" and self.plan.get("delete_mode") == "permanent"
        self.setProperty("class", "file-action-card-danger" if is_permanent else "file-action-card")

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # ---- Üst Başlık & Risk Rozeti ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)

        icon_name, icon_color = self._icon_for_action(action, is_permanent)
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(20, 20)
        self.icon_lbl.setPixmap(load_svg_icon(icon_name, icon_color, 18).pixmap(18, 18))
        hdr.addWidget(self.icon_lbl)

        title_txt = i18n.pick(
            self.plan.get("title_tr") or "Dosya İşlemi Onayı",
            self.plan.get("title_en") or "File Action Approval",
        )
        self.title_lbl = QLabel(title_txt)
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        hdr.addWidget(self.title_lbl, 1)

        self.risk_badge = QLabel("")
        hdr.addWidget(self.risk_badge)
        root.addLayout(hdr)

        # Gerekçe
        reason = str(self.plan.get("reason") or "").strip()
        if reason:
            r_lbl = QLabel(reason)
            r_lbl.setProperty("role", "model-meta")
            r_lbl.setWordWrap(True)
            root.addWidget(r_lbl)

        # ---- İşleme Göre Önizleme İçeriği ----
        if action == "edit_or_create_file":
            fp = self.plan.get("file_path", "")
            path_lbl = QLabel(fp)
            path_lbl.setProperty("role", "model-meta")
            path_lbl.setWordWrap(True)
            path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(path_lbl)

            diff_txt = str(self.plan.get("diff_preview") or "")
            if diff_txt:
                self.diff_view = QTextEdit()
                self.diff_view.setReadOnly(True)
                self.diff_view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
                self.diff_view.setPlainText(diff_txt)
                self.diff_view.setMinimumHeight(80)
                self.diff_view.setMaximumHeight(220)
                self.diff_view.setStyleSheet(
                    "font-family: 'JetBrains Mono', 'Fira Code', monospace; font-size: 11px; "
                    "border-radius: 6px; padding: 6px;"
                )
                self._diff_hl = CodeSyntaxHighlighter(self.diff_view.document(), "diff")
                root.addWidget(self.diff_view)

        elif action == "move_or_rename_files":
            ops = self.plan.get("operations") or []
            lines = []
            for op in ops[:15]:
                tag = i18n.pick(" [ÜZERİNE YAZAR]", " [OVERWRITES]") if op.get("overwrites") else ""
                lines.append(f"• {op['source']}\n   → {op['destination']}{tag}")
            if len(ops) > 15:
                lines.append(i18n.pick(f"... (+{len(ops) - 15} öğe daha)", f"... (+{len(ops) - 15} more items)"))
            ops_lbl = QLabel("\n".join(lines))
            ops_lbl.setProperty("role", "model-meta")
            ops_lbl.setWordWrap(True)
            ops_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(ops_lbl)

        elif action == "delete_files":
            targets = self.plan.get("targets") or []
            lines = []
            for t in targets[:15]:
                kind_s = i18n.pick("[Klasör]", "[Folder]") if t.get("is_dir") else f"[{t.get('size_human', '0 B')}]"
                lines.append(f"• {t['path']}  {kind_s}")
            if len(targets) > 15:
                lines.append(i18n.pick(f"... (+{len(targets) - 15} öğe daha)", f"... (+{len(targets) - 15} more items)"))
            t_lbl = QLabel("\n".join(lines))
            t_lbl.setProperty("role", "model-meta")
            t_lbl.setWordWrap(True)
            t_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(t_lbl)

        elif action == "create_directory":
            p_lbl = QLabel(str(self.plan.get("target_path") or ""))
            p_lbl.setProperty("role", "model-meta")
            p_lbl.setWordWrap(True)
            p_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(p_lbl)

        # ---- Güvenlik Seçenekleri ----
        self.chk_backup = None
        self.chk_permanent = None
        if action == "edit_or_create_file" and self.plan.get("exists"):
            self.chk_backup = QCheckBox(
                i18n.tr("chat.file_backup_chk", "Değiştirmeden önce .bak yedeği oluştur (önerilen)")
            )
            self.chk_backup.setChecked(bool(self.plan.get("backup_default", True)))
            root.addWidget(self.chk_backup)

        if action == "delete_files":
            self.chk_permanent = QCheckBox(
                i18n.tr("chat.file_perm_delete_chk", "Çöp Kutusu yerine KALICI olarak sil (geri alınamaz!)")
            )
            self.chk_permanent.setChecked(is_permanent)
            self.chk_permanent.toggled.connect(self._on_delete_mode_toggled)
            root.addWidget(self.chk_permanent)

        # ---- Alt Onay / Reddet Buton Çubuğu ----
        foot = QHBoxLayout()
        foot.setSpacing(8)

        self.status_lbl = QLabel(
            i18n.tr("chat.file_awaiting_approval", "Kullanıcı onayı bekleniyor — diske henüz dokunulmadı.")
        )
        self.status_lbl.setProperty("role", "muted")
        self.status_lbl.setWordWrap(True)
        foot.addWidget(self.status_lbl, 1)

        self.reject_btn = QPushButton(i18n.tr("chat.file_btn_reject", "Reddet"))
        self.reject_btn.setProperty("class", "mini-btn")
        self.reject_btn.setIcon(load_svg_icon("ui_close.svg", "#f85149", 13))
        self.reject_btn.setIconSize(QSize(13, 13))
        self.reject_btn.clicked.connect(self._on_reject)
        foot.addWidget(self.reject_btn)

        self.approve_btn = QPushButton(i18n.tr("chat.file_btn_approve", "Onayla ve Uygula"))
        self.approve_btn.setIcon(load_svg_icon("ui_check.svg", "#ffffff", 13))
        self.approve_btn.setIconSize(QSize(13, 13))
        self.approve_btn.clicked.connect(self._on_approve)
        foot.addWidget(self.approve_btn)

        root.addLayout(foot)
        self._refresh_risk_style(is_permanent)

    @staticmethod
    def _icon_for_action(action: str, is_permanent: bool) -> tuple:
        if action == "delete_files":
            return "music_trash.svg", ("#f85149" if is_permanent else "#f59e0b")
        if action == "move_or_rename_files":
            return "music_folder.svg", "#60a5fa"
        if action == "create_directory":
            return "ui_plus.svg", "#3fb950"
        return "ui_edit.svg", "#fbbf24"

    def _refresh_risk_style(self, is_permanent: bool):
        action = self._tool_name
        if action == "delete_files":
            if is_permanent:
                self.setProperty("class", "file-action-card-danger")
                self.risk_badge.setText(i18n.tr("chat.file_badge_perm", "Kalıcı Silme"))
                self.risk_badge.setProperty("class", "badge-warn")
                self.approve_btn.setProperty("class", "danger-btn")
                self.approve_btn.setText(i18n.tr("chat.file_btn_perm_delete", "Kalıcı Silmeyi Onayla"))
            else:
                self.setProperty("class", "file-action-card")
                self.risk_badge.setText(i18n.tr("chat.file_badge_trash", "Çöp Kutusu"))
                self.risk_badge.setProperty("class", "badge-warn")
                self.approve_btn.setProperty("class", "primary-btn")
                self.approve_btn.setText(i18n.tr("chat.file_btn_trash", "Çöp Kutusuna Taşı"))
        else:
            self.setProperty("class", "file-action-card")
            self.risk_badge.setText(i18n.tr("chat.file_badge_confirm", "Onay Gerekli"))
            self.risk_badge.setProperty("class", "badge")
            self.approve_btn.setProperty("class", "primary-btn")
            self.approve_btn.setText(i18n.tr("chat.file_btn_approve", "Onayla ve Uygula"))

        icon_name, icon_color = self._icon_for_action(action, is_permanent)
        self.icon_lbl.setPixmap(load_svg_icon(icon_name, icon_color, 18).pixmap(18, 18))

        for w in (self, self.risk_badge, self.approve_btn):
            w.style().unpolish(w)
            w.style().polish(w)

    def _on_delete_mode_toggled(self, checked: bool):
        self._refresh_risk_style(checked)

    def _on_approve(self):
        if self._resolved:
            return
        self._resolved = True
        self.approve_btn.setEnabled(False)
        self.reject_btn.setEnabled(False)
        if self.chk_backup is not None:
            self.chk_backup.setEnabled(False)
        if self.chk_permanent is not None:
            self.chk_permanent.setEnabled(False)
        self.status_lbl.setText(i18n.tr("chat.file_applying", "Uygulanıyor..."))
        create_backup = bool(self.chk_backup.isChecked()) if self.chk_backup is not None else False
        del_mode = (
            ("permanent" if self.chk_permanent.isChecked() else "trash")
            if self.chk_permanent is not None
            else str(self.plan.get("delete_mode") or "trash")
        )
        self.approved.emit(self, create_backup, del_mode)

    def _on_reject(self):
        if self._resolved:
            return
        self._resolved = True
        self.mark_rejected()
        self.rejected.emit(self)

    def mark_finished(self, ok: bool, msg: str):
        self._resolved = True
        self.approve_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        if self.chk_backup is not None:
            self.chk_backup.setEnabled(False)
        if self.chk_permanent is not None:
            self.chk_permanent.setEnabled(False)
        if ok:
            self.risk_badge.setText(i18n.tr("chat.file_badge_done", "Uygulandı"))
            self.risk_badge.setProperty("class", "badge-live")
            self.status_lbl.setText(f"✓ {msg}")
        else:
            self.risk_badge.setText(i18n.tr("chat.file_badge_err", "Hata"))
            self.risk_badge.setProperty("class", "badge-warn")
            self.status_lbl.setText(f"⚠ {msg}")
        self.risk_badge.style().unpolish(self.risk_badge)
        self.risk_badge.style().polish(self.risk_badge)

    def mark_rejected(self):
        self._resolved = True
        self.approve_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        if self.chk_backup is not None:
            self.chk_backup.setEnabled(False)
        if self.chk_permanent is not None:
            self.chk_permanent.setEnabled(False)
        self.risk_badge.setText(i18n.tr("chat.file_badge_rejected", "Reddedildi"))
        self.risk_badge.setProperty("class", "badge")
        self.risk_badge.style().unpolish(self.risk_badge)
        self.risk_badge.style().polish(self.risk_badge)
        self.status_lbl.setText(i18n.tr("chat.file_rejected_msg", "İşlem kullanıcı tarafından iptal edildi."))
