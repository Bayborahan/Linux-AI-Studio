import subprocess
import threading
import requests
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QSpinBox, QLineEdit, QCheckBox,
    QFrame, QTextEdit, QApplication
)
from PyQt6.QtGui import QPixmap
from PyQt6.QtCore import Qt, pyqtSlot, pyqtSignal
from core.llama_engine import LlamaEngineManager
from core.api_gateway import APIGatewayServer
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.mobile_remote import generate_qr_svg
from core.ui_translator import translate_log_text
from ui.widgets.music.icons import load_svg_icon


class ServerView(QWidget):
    """
    Otomatik çalışan yerel/LAN OpenAI API Sunucusu kontrol ekranı.
    Model/Bağlam/GPU ayarları Modeller sekmesinde yönetildiği için burada yalnızca
    ağ erişimi (LAN IP, Port, API Anahtarı), test ve canlı Sunucu Konsolu yer alır.
    """
    ping_finished = pyqtSignal(bool, str)

    def __init__(self, llm_engine: LlamaEngineManager, gateway: APIGatewayServer, parent=None):
        super().__init__(parent)
        self.setObjectName("ServerView")
        self.config = ConfigManager()
        self.llm_engine = llm_engine
        self.gateway = gateway

        self._init_ui()
        self.gateway.log_received.connect(self._append_console_log, Qt.ConnectionType.QueuedConnection)
        self.gateway.status_changed.connect(self._on_gateway_status, Qt.ConnectionType.QueuedConnection)
        self.llm_engine.server_log.connect(self._append_console_log, Qt.ConnectionType.QueuedConnection)
        self.llm_engine.state_changed.connect(self._refresh_active_model_badge, Qt.ConnectionType.QueuedConnection)
        self.ping_finished.connect(self._on_ping_finished)
        i18n.language_changed.connect(self.retranslate_ui)
        self._refresh_endpoints()
        self.retranslate_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Üst Başlık + Canlı Sunucu ve Aktif Model Rozetleri
        hdr = QHBoxLayout()
        self.title_lbl = QLabel()
        self.title_lbl.setProperty("role", "page-title")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()

        self.active_model_badge = QLabel("Bellekte Model Yok")
        self.active_model_badge.setProperty("class", "badge")
        hdr.addWidget(self.active_model_badge)

        self.status_badge = QLabel("● Sunucu Aktif")
        self.status_badge.setProperty("class", "badge-live")
        hdr.addWidget(self.status_badge)
        root.addLayout(hdr)

        # Ağ ve Port Yapılandırma Kartı (Sade & Odaklı)
        net_box = QFrame()
        net_box.setProperty("class", "settings-group")
        grid = QGridLayout(net_box)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        # Satır 0: Yerel Ağda Sun + Yerel IP Adresi Rozeti
        self.lan_chk = QCheckBox()
        self.lan_chk.setChecked(bool(self.config.get("server_lan", False)))
        self.lan_chk.stateChanged.connect(self._apply_network_settings)
        grid.addWidget(self.lan_chk, 0, 0, 1, 2)

        self.lan_ip_badge = QLabel()
        self.lan_ip_badge.setProperty("class", "badge")
        grid.addWidget(self.lan_ip_badge, 0, 2, 1, 2, Qt.AlignmentFlag.AlignRight)

        # Satır 1: Port + Opsiyonel API Anahtarı + Uygula
        self.lbl_port = QLabel()
        grid.addWidget(self.lbl_port, 1, 0)

        port_row = QHBoxLayout()
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(int(self.config.get("server_port", 8080)))
        self.apply_port_btn = QPushButton("Portu Uygula")
        self.apply_port_btn.setProperty("class", "primary-btn")
        self.apply_port_btn.clicked.connect(self._apply_network_settings)
        port_row.addWidget(self.port_spin)
        port_row.addWidget(self.apply_port_btn)
        grid.addLayout(port_row, 1, 1)

        self.lbl_apikey = QLabel("API Anahtarı (Opsiyonel):")
        grid.addWidget(self.lbl_apikey, 1, 2)
        key_row = QHBoxLayout()
        self.apikey_edit = QLineEdit()
        self.apikey_edit.setPlaceholderText("Boş = Anahtarsız erişim")
        self.apikey_edit.setText(self.config.get("server_api_key", ""))
        self.apikey_edit.editingFinished.connect(self._apply_network_settings)
        key_row.addWidget(self.apikey_edit)
        grid.addLayout(key_row, 1, 3)

        # Satır 2: Canlı API Bağlantı Adresi + Hızlı Aksiyonlar
        self.lbl_endpoint = QLabel()
        grid.addWidget(self.lbl_endpoint, 2, 0)

        ep_row = QHBoxLayout()
        self.endpoint_lbl = QLabel()
        self.endpoint_lbl.setProperty("role", "mono-path")
        self.endpoint_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ep_row.addWidget(self.endpoint_lbl, 1)

        self.copy_url_btn = QPushButton("URL Kopyala")
        self.copy_url_btn.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 13))
        self.copy_url_btn.clicked.connect(self._copy_endpoint)
        ep_row.addWidget(self.copy_url_btn)

        self.copy_curl_btn = QPushButton("curl Kopyala")
        self.copy_curl_btn.setIcon(load_svg_icon("ui_terminal.svg", "#3fb950", 13))
        self.copy_curl_btn.clicked.connect(self._copy_curl)
        ep_row.addWidget(self.copy_curl_btn)

        self.ping_btn = QPushButton()
        self.ping_btn.clicked.connect(self._ping_server)
        ep_row.addWidget(self.ping_btn)
        grid.addLayout(ep_row, 2, 1, 1, 3)

        root.addWidget(net_box)

        # Mobil / Tablet Web Uzaktan Kumanda & Canlı QR Kod Kartı
        remote_box = QFrame()
        remote_box.setProperty("class", "settings-group")
        rl = QHBoxLayout(remote_box)
        rl.setContentsMargins(12, 10, 12, 10)
        rl.setSpacing(12)

        self.qr_lbl = QLabel()
        self.qr_lbl.setFixedSize(116, 116)
        self.qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setStyleSheet("background:#ffffff; border-radius:8px; padding:4px;")
        rl.addWidget(self.qr_lbl)

        r_info = QVBoxLayout()
        r_info.setSpacing(4)
        self.remote_title = QLabel(i18n.pick("📱 Telefon / Tablet Uzaktan Kumanda (Web UI)", "📱 Phone / Tablet Mobile Web Remote"))
        self.remote_title.setProperty("role", "section-title")
        self.remote_desc = QLabel(
            i18n.pick(
                "Aynı Wi-Fi ağındaki telefon veya tabletinizle QR kodu okutarak yerel GPU sunucunuzla sohbet edebilir ve Kütüphanenizde arama yapabilirsiniz. (Ev ağı erişimi için yukarıdan 'Yerel Ağda Sun' kutusunu işaretleyin.)",
                "Scan the QR code from any phone or tablet on your Wi-Fi to chat with your local GPU and search your Library. (Enable 'Expose on LAN' above for Wi-Fi access.)",
            )
        )
        self.remote_desc.setProperty("role", "model-meta")
        self.remote_desc.setWordWrap(True)

        r_url_row = QHBoxLayout()
        self.remote_url_lbl = QLabel("")
        self.remote_url_lbl.setProperty("role", "mono-path")
        self.remote_url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.open_remote_btn = QPushButton(i18n.pick("🌐 Tarayıcıda Aç", "🌐 Open in Browser"))
        self.open_remote_btn.setProperty("class", "primary-btn")
        self.open_remote_btn.clicked.connect(lambda: subprocess.Popen(["xdg-open", self.remote_url_lbl.text()], start_new_session=True) if self.remote_url_lbl.text() else None)
        r_url_row.addWidget(self.remote_url_lbl, 1)
        r_url_row.addWidget(self.open_remote_btn)

        r_info.addWidget(self.remote_title)
        r_info.addWidget(self.remote_desc)
        r_info.addLayout(r_url_row)
        rl.addLayout(r_info, 1)
        root.addWidget(remote_box)

        # Alt Panel: Canlı Sunucu Konsolu
        console_box = QFrame()
        console_box.setProperty("class", "settings-group")
        cl = QVBoxLayout(console_box)
        cl.setSpacing(8)

        self.console_output = QTextEdit()
        self.console_output.setObjectName("TerminalBox")
        self.console_output.setReadOnly(True)
        self.console_output.setPlaceholderText(
            i18n.pick(
                "Sunucu otomatik olarak çalışır. Gelen tüm yerel/ağ HTTP talepleri, model olayları ve hatalar burada anlık listelenir...",
                "Server starts automatically. All incoming local/LAN HTTP requests, model events, and errors appear here live...",
            )
        )

        c_hdr = QHBoxLayout()
        self.console_title = QLabel()
        self.console_title.setProperty("role", "section-title")
        c_hdr.addWidget(self.console_title)
        c_hdr.addStretch()

        self.autoscroll_chk = QCheckBox("Otomatik Kaydır")
        self.autoscroll_chk.setChecked(True)
        c_hdr.addWidget(self.autoscroll_chk)

        self.copy_log_btn = QPushButton("Log Kopyala")
        self.copy_log_btn.setIcon(load_svg_icon("ui_copy.svg", "#cbd5e1", 13))
        self.copy_log_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.console_output.toPlainText()))
        c_hdr.addWidget(self.copy_log_btn)

        self.clear_log_btn = QPushButton("Temizle")
        self.clear_log_btn.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        self.clear_log_btn.clicked.connect(self.console_output.clear)
        c_hdr.addWidget(self.clear_log_btn)

        cl.addLayout(c_hdr)
        cl.addWidget(self.console_output, 1)
        root.addWidget(console_box, 1)

    def _apply_network_settings(self):
        port = self.port_spin.value()
        lan = self.lan_chk.isChecked()
        key = self.apikey_edit.text().strip()
        self.config.set("server_port", port)
        self.config.set("server_lan", lan)
        self.config.set("server_api_key", key)
        self._refresh_endpoints()
        threading.Thread(target=self.gateway.reconfigure, kwargs={"port": port, "expose_lan": lan, "api_key": key}, daemon=True).start()

    def _refresh_endpoints(self):
        port = self.port_spin.value()
        lan_on = self.lan_chk.isChecked()
        local_ip = LlamaEngineManager.get_local_ip()
        if lan_on:
            self.endpoint_lbl.setText(f"http://{local_ip}:{port}/v1")
            self.lan_ip_badge.setText(i18n.pick(f"Yerel Ağ IP: {local_ip}  •  0.0.0.0:{port}", f"Local LAN IP: {local_ip}  •  0.0.0.0:{port}"))
            remote_url = f"http://{local_ip}:{port}/app"
        else:
            self.endpoint_lbl.setText(f"http://127.0.0.1:{port}/v1")
            self.lan_ip_badge.setText(i18n.pick(f"Yalnızca Bu Bilgisayar (127.0.0.1:{port})", f"Localhost Only (127.0.0.1:{port})"))
            remote_url = f"http://127.0.0.1:{port}/app"
        if hasattr(self, "remote_url_lbl"):
            self.remote_url_lbl.setText(remote_url)
            pix = QPixmap()
            if pix.loadFromData(generate_qr_svg(remote_url, module_px=4, border=2).encode("utf-8")):
                self.qr_lbl.setPixmap(pix.scaled(108, 108, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    @pyqtSlot(bool, str, int)
    def _on_gateway_status(self, running: bool, host: str, port: int):
        if running:
            shown = LlamaEngineManager.get_local_ip() if host == "0.0.0.0" else "127.0.0.1"
            self.status_badge.setText(i18n.pick(f"● Sunucu Aktif ({shown}:{port})", f"● Server Active ({shown}:{port})"))
        else:
            self.status_badge.setText(i18n.pick("○ Sunucu Bağlanamadı", "○ Server Offline"))

    @pyqtSlot(str)
    def _refresh_active_model_badge(self, state: str):
        if state in ("loaded", "active") and self.llm_engine.current_model_name:
            lbl = i18n.pick("● Model Yüklü:", "● Model Loaded:")
            self.active_model_badge.setText(
                f"{lbl} {self.llm_engine.current_model_name} [{self.llm_engine.current_backend.upper()}]"
            )
            self.active_model_badge.setProperty("class", "badge-live")
        elif state == "loading":
            self.active_model_badge.setText(i18n.pick("⏳ Model Yükleniyor...", "⏳ Loading Model..."))
            self.active_model_badge.setProperty("class", "badge")
        else:
            self.active_model_badge.setText(i18n.pick("○ Bellekte Model Yok", "○ No Model Loaded"))
            self.active_model_badge.setProperty("class", "badge")
        self.active_model_badge.style().unpolish(self.active_model_badge)
        self.active_model_badge.style().polish(self.active_model_badge)

    def _ping_server(self):
        port = self.port_spin.value()
        key = self.apikey_edit.text().strip()
        self.ping_btn.setEnabled(False)

        def worker():
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            try:
                s = requests.Session(); s.trust_env = False
                r = s.get(f"http://127.0.0.1:{port}/v1/models", headers=headers, timeout=3)
                if r.status_code == 200:
                    models = [m.get("id", "?") for m in r.json().get("data", [])]
                    info = ", ".join(models) if models else i18n.tr("logs.server.ping_no_model")
                    self.ping_finished.emit(True, f"HTTP 200 OK — {info}")
                else:
                    self.ping_finished.emit(False, f"HTTP {r.status_code}: {r.text[:140]}")
            except Exception as e:
                self.ping_finished.emit(False, i18n.tr("logs.server.ping_fail", err=e))

        threading.Thread(target=worker, daemon=True).start()

    @pyqtSlot(bool, str)
    def _on_ping_finished(self, ok: bool, msg: str):
        self.ping_btn.setEnabled(True)
        err_lbl = i18n.pick("HATA", "ERR")
        self._append_console_log(f"[TEST {'✓' if ok else err_lbl}] {msg}")

    def _copy_endpoint(self):
        QApplication.clipboard().setText(self.endpoint_lbl.text())
        self.copy_url_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))

    def _copy_curl(self):
        url = self.endpoint_lbl.text()
        key = self.apikey_edit.text().strip()
        auth = f' -H "Authorization: Bearer {key}"' if key else ""
        hello = i18n.pick("Merhaba!", "Hello!")
        cmd = (
            f'curl -s {url}/chat/completions -H "Content-Type: application/json"{auth} '
            f'-d \'{{"messages":[{{"role":"user","content":"{hello}"}}]}}\''
        )
        QApplication.clipboard().setText(cmd)
        self.copy_curl_btn.setText(i18n.tr("chat.btn_copied", "Kopyalandı ✓"))

    @pyqtSlot(str)
    def _append_console_log(self, line: str):
        self.console_output.append(translate_log_text(line))
        if self.autoscroll_chk.isChecked():
            sb = self.console_output.verticalScrollBar()
            sb.setValue(sb.maximum())

    def retranslate_ui(self):
        self.title_lbl.setText(i18n.tr("server.title", "Yerel API Sunucusu (Otomatik Aktif — OpenAI Uyumlu)"))
        self.lbl_port.setText(i18n.tr("server.port", "Sunucu Portu:"))
        self.lan_chk.setText(i18n.tr("server.expose_lan", "Yerel Ağda Sun (LAN — 0.0.0.0 üzerinden tüm cihazlara aç)"))
        self.lbl_endpoint.setText(i18n.tr("server.endpoint", "API Bağlantı Adresi:"))
        self.ping_btn.setText(i18n.tr("server.ping_btn", "Bağlantıyı Test Et"))
        self.console_title.setText(i18n.tr("server.console_title", "Sunucu Konsolu"))
        self.apply_port_btn.setText(i18n.tr("server.apply_port", "Portu Uygula"))
        self.lbl_apikey.setText(i18n.tr("server.apikey", "API Anahtarı (Opsiyonel):"))
        self.apikey_edit.setPlaceholderText(i18n.tr("server.apikey_placeholder", "Boş = Anahtarsız erişim"))
        self.copy_url_btn.setText(i18n.tr("server.copy_url", "URL Kopyala"))
        self.copy_curl_btn.setText(i18n.tr("server.copy_curl", "curl Kopyala"))
        self.autoscroll_chk.setText(i18n.tr("server.autoscroll", "Otomatik Kaydır"))
        self.copy_log_btn.setText(i18n.tr("server.copy_log", "Log Kopyala"))
        self.clear_log_btn.setText(i18n.tr("server.clear_log", "Temizle"))
        self.console_output.setPlaceholderText(
            i18n.pick(
                "Sunucu otomatik olarak çalışır. Gelen tüm yerel/ağ HTTP talepleri, model olayları ve hatalar burada anlık listelenir...",
                "Server starts automatically. All incoming local/LAN HTTP requests, model events, and errors appear here live...",
            )
        )
        if hasattr(self, "remote_title"):
            self.remote_title.setText(
                i18n.pick("📱 Telefon / Tablet Uzaktan Kumanda (Web UI)", "📱 Phone / Tablet Mobile Web Remote")
            )
        if hasattr(self, "remote_desc"):
            self.remote_desc.setText(
                i18n.pick(
                    "Aynı Wi-Fi ağındaki telefon veya tabletinizle QR kodu okutarak yerel GPU sunucunuzla sohbet edebilir ve Kütüphanenizde arama yapabilirsiniz. (Ev ağı erişimi için yukarıdan 'Yerel Ağda Sun' kutusunu işaretleyin.)",
                    "Scan the QR code from any phone or tablet on your Wi-Fi to chat with your local GPU and search your Library. (Enable 'Expose on LAN' above for Wi-Fi access.)",
                )
            )
        if hasattr(self, "open_remote_btn"):
            self.open_remote_btn.setText(i18n.pick("🌐 Tarayıcıda Aç", "🌐 Open in Browser"))
        self._refresh_endpoints()
        gw_running = bool(getattr(self.gateway, "_httpd", None))
        gw_host = self.gateway.bind_host() if hasattr(self.gateway, "bind_host") else "127.0.0.1"
        gw_port = getattr(self.gateway, "port", self.port_spin.value())
        if gw_running:
            self._on_gateway_status(True, gw_host, gw_port)
        else:
            self.status_badge.setText(i18n.pick("● Sunucu Aktif", "● Server Active"))
        st_now = "loaded" if self.llm_engine.is_running() else ("loading" if self.llm_engine.is_loading() else "idle")
        self._refresh_active_model_badge(st_now)
