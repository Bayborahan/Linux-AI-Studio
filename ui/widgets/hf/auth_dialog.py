"""
Linux AI Studio — Hugging Face Hesap & Tarayıcı Destekli Yetkilendirme Penceresi
- Varsayılan tarayıcıda tek tıkla Read Token oluşturma sayfasını açar
- Panodan hf_... anahtarını tek tıkla alır ve /api/whoami-v2 ile canlı doğrular
- Yerel ~/.cache/huggingface/token veya HF_TOKEN oturumunu otomatik içe aktarır
- Fine-grained token'larda gated repo izin uyarısı ve isteğe bağlı OAuth2 PKCE desteği sunar
"""
from PyQt6.QtCore import Qt, QUrl, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)

from core.config_manager import ConfigManager
from core.hf.auth import (
    HF_TOKEN_CREATE_READ_URL,
    HF_TOKENS_SETTINGS_URL,
    HFOAuthPKCEWorker,
    HFTokenVerifyWorker,
    read_local_hf_cli_token,
)
from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class HFAuthDialog(QDialog):
    def __init__(self, config: ConfigManager = None, parent=None):
        super().__init__(parent)
        self.config = config or ConfigManager()
        self.setWindowTitle(i18n.tr("hf.auth_title", "Hugging Face Hesabı & Erişim Anahtarı"))
        self.setMinimumWidth(540)
        self._verify_worker = None
        self._oauth_worker = None
        self.saved_token = str(self.config.get("hf_token", "") or "").strip()
        self.verified_username = str(self.config.get("hf_username", "") or "").strip()
        self._init_ui()
        if self.saved_token:
            self._run_verify(self.saved_token)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel(i18n.tr("hf.auth_header", "🔑 Hugging Face Hesap Yetkilendirmesi"))
        hdr.setProperty("role", "section-title")
        root.addWidget(hdr)

        desc = QLabel(i18n.tr(
            "hf.auth_desc",
            "Kapılı (Gated) modelleri (FLUX.1-dev, FLUX-3, Gemma, Llama vb.) indirmek için tarayıcınızda açık olan "
            "Hugging Face hesabınızdan bir 'Read' erişim anahtarı (hf_...) oluşturup bağlayın. "
            "Ayrıca kapılı modellerin HF sayfasında 1 kez 'Agree and access repository' onayını vermiş olmanız gerekir."
        ))
        desc.setWordWrap(True)
        desc.setProperty("role", "model-meta")
        root.addWidget(desc)

        # Hızlı Tarayıcı & Yerel İçe Aktarma Şeridi
        quick_box = QFrame()
        quick_box.setProperty("class", "settings-group")
        qb = QVBoxLayout(quick_box)
        qb.setContentsMargins(10, 8, 10, 8)
        qb.setSpacing(6)

        q_row = QHBoxLayout()
        q_row.setSpacing(6)

        self.browser_btn = QPushButton(i18n.tr("hf.auth_open_browser", "🌐 Tarayıcıda HF Token Oluştur"))
        self.browser_btn.setProperty("class", "primary-btn")
        self.browser_btn.setToolTip(HF_TOKEN_CREATE_READ_URL)
        self.browser_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(HF_TOKEN_CREATE_READ_URL)))
        q_row.addWidget(self.browser_btn)

        self.paste_btn = QPushButton(i18n.tr("hf.auth_paste_verify", "📋 Panodan Yapıştır & Doğrula"))
        self.paste_btn.setProperty("class", "mini-btn")
        self.paste_btn.clicked.connect(self._paste_and_verify)
        q_row.addWidget(self.paste_btn)

        self.cli_btn = QPushButton(i18n.tr("hf.auth_import_cli", "📂 HF CLI'den Al"))
        self.cli_btn.setProperty("class", "mini-btn")
        self.cli_btn.clicked.connect(self._import_from_cli)
        q_row.addWidget(self.cli_btn)
        qb.addLayout(q_row)

        oauth_cid = str(self.config.get("hf_oauth_client_id", "") or "").strip()
        if oauth_cid:
            self.oauth_btn = QPushButton(i18n.tr("hf.auth_oauth_btn", "🔐 Tarayıcıyla OAuth Girişi Yap"))
            self.oauth_btn.setProperty("class", "mini-btn")
            self.oauth_btn.clicked.connect(lambda: self._start_oauth(oauth_cid))
            qb.addWidget(self.oauth_btn)

        tip_lbl = QLabel(i18n.tr(
            "hf.auth_tip",
            "💡 İpucu: 'Read' türü token önerilir. 'Fine-grained' token seçerseniz 'Read access to contents of all public gated repos you can access' iznini mutlaka açın."
        ))
        tip_lbl.setWordWrap(True)
        tip_lbl.setProperty("role", "muted")
        qb.addWidget(tip_lbl)
        root.addWidget(quick_box)

        # Token Giriş Satırı
        inp_row = QHBoxLayout()
        inp_row.setSpacing(6)
        self.token_edit = QLineEdit(self.saved_token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("hf_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
        inp_row.addWidget(self.token_edit, 1)

        self.show_btn = QPushButton(i18n.tr("hf.auth_show", "Göster"))
        self.show_btn.setProperty("class", "mini-btn")
        self.show_btn.setCheckable(True)
        self.show_btn.toggled.connect(self._toggle_echo)
        inp_row.addWidget(self.show_btn)

        self.verify_btn = QPushButton(i18n.tr("hf.auth_verify_btn", "✓ Doğrula"))
        self.verify_btn.setProperty("class", "mini-btn")
        self.verify_btn.clicked.connect(lambda: self._run_verify(self.token_edit.text().strip()))
        inp_row.addWidget(self.verify_btn)
        root.addLayout(inp_row)

        # Canlı Doğrulama Durum Kutusu
        self.status_lbl = QLabel(
            i18n.tr("hf.auth_status_checking", "⏳ Mevcut token doğrulanıyor...")
            if self.saved_token
            else i18n.tr("hf.auth_status_empty", "Henüz Hugging Face token'ı kayıtlı değil.")
        )
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setProperty("role", "model-meta")
        root.addWidget(self.status_lbl)

        # Alt Butonlar
        foot = QHBoxLayout()
        foot.setSpacing(6)

        self.manage_btn = QPushButton(i18n.tr("hf.auth_manage_web", "Token Sayfası ↗"))
        self.manage_btn.setProperty("class", "mini-btn")
        self.manage_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(HF_TOKENS_SETTINGS_URL)))
        foot.addWidget(self.manage_btn)

        self.clear_btn = QPushButton(i18n.tr("hf.auth_clear", "Temizle"))
        self.clear_btn.setProperty("class", "mini-btn")
        self.clear_btn.clicked.connect(self._clear_token)
        foot.addWidget(self.clear_btn)

        foot.addStretch()

        cancel_btn = QPushButton(i18n.pick("İptal", "Cancel"))
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        self.save_btn = QPushButton(i18n.tr("hf.auth_save", "Kaydet"))
        self.save_btn.setProperty("class", "primary-btn")
        self.save_btn.setIcon(load_svg_icon("ui_key.svg", "#ffffff", 13))
        self.save_btn.clicked.connect(self._save_and_close)
        foot.addWidget(self.save_btn)
        root.addLayout(foot)

    def _toggle_echo(self, checked: bool):
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
        self.show_btn.setText(i18n.tr("hf.auth_hide", "Gizle") if checked else i18n.tr("hf.auth_show", "Göster"))

    def _paste_and_verify(self):
        cb = QApplication.clipboard()
        txt = (cb.text() if cb else "").strip()
        if not txt:
            self.status_lbl.setText(i18n.tr("hf.auth_clip_empty", "⚠ Pano boş — tarayıcıda oluşturduğunuz hf_... anahtarını kopyalayın."))
            return
        self.token_edit.setText(txt)
        self._run_verify(txt)

    def _import_from_cli(self):
        tok, src = read_local_hf_cli_token()
        if not tok:
            self.status_lbl.setText(i18n.tr(
                "hf.auth_cli_missing",
                "⚠ Yerel HF CLI önbelleğinde (~/.cache/huggingface/token) veya HF_TOKEN ortam değişkeninde token bulunamadı."
            ))
            return
        self.token_edit.setText(tok)
        self.status_lbl.setText(i18n.tr("hf.auth_cli_found", "✓ {src} konumundan alındı, doğrulanıyor...", src=src))
        self._run_verify(tok)

    def _start_oauth(self, client_id: str):
        self.status_lbl.setText(i18n.tr("hf.auth_oauth_waiting", "⏳ Tarayıcıda Hugging Face yetkilendirmesi bekleniyor..."))
        self._oauth_worker = HFOAuthPKCEWorker(client_id, parent=self)
        self._oauth_worker.open_browser_url.connect(lambda u: QDesktopServices.openUrl(QUrl(u)))
        self._oauth_worker.auth_finished.connect(self._on_oauth_finished)
        self._oauth_worker.start()

    @pyqtSlot(bool, str, str)
    def _on_oauth_finished(self, ok: bool, tok: str, err: str):
        if ok and tok:
            self.token_edit.setText(tok)
            self._run_verify(tok)
        else:
            self.status_lbl.setText(f"⚠ {err}")

    def _run_verify(self, tok: str):
        if not tok:
            self.status_lbl.setText(i18n.tr("hf.auth_status_empty", "Henüz Hugging Face token'ı kayıtlı değil."))
            return
        self.verify_btn.setEnabled(False)
        self.status_lbl.setText(i18n.tr("hf.auth_status_checking", "⏳ Token Hugging Face API ile doğrulanıyor..."))
        self._verify_worker = HFTokenVerifyWorker(tok, parent=self)
        self._verify_worker.verified.connect(self._on_verified)
        self._verify_worker.start()

    @pyqtSlot(dict)
    def _on_verified(self, res: dict):
        self.verify_btn.setEnabled(True)
        if res.get("ok"):
            uname = res.get("username") or "HF User"
            role = res.get("token_role") or "read"
            self.verified_username = uname
            if res.get("fine_grained") and not res.get("can_gated_read"):
                self.status_lbl.setStyleSheet("color: #f59e0b; font-weight: 600;")
                self.status_lbl.setText(i18n.tr(
                    "hf.auth_verified_no_gated",
                    "⚠ Bağlı hesap: @{user} ({role}) — Ancak Fine-grained token'da 'public gated repos' okuma izni eksik görünüyor! Kapılı modeller için 'Read' türü token önerilir.",
                    user=uname, role=role
                ))
            else:
                self.status_lbl.setStyleSheet("color: #3fb950; font-weight: 600;")
                self.status_lbl.setText(i18n.tr(
                    "hf.auth_verified_ok",
                    "✓ Doğrulandı: @{user} ({role}) — Kapılı (Gated) model indirmelerine hazır.",
                    user=uname, role=role
                ))
        else:
            self.verified_username = ""
            self.status_lbl.setStyleSheet("color: #f85149; font-weight: 600;")
            self.status_lbl.setText(f"✖ {res.get('error', 'Doğrulama başarısız')}")

    def _clear_token(self):
        self.token_edit.clear()
        self.verified_username = ""
        self.config.set("hf_token", "")
        self.config.set("hf_username", "")
        self.status_lbl.setStyleSheet("")
        self.status_lbl.setText(i18n.tr("hf.auth_cleared", "Token temizlendi."))

    def _save_and_close(self):
        tok = self.token_edit.text().strip()
        self.saved_token = tok
        self.config.set("hf_token", tok)
        self.config.set("hf_username", self.verified_username if tok else "")
        self.accept()
