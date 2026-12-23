"""Sohbet içi ajan terminal kartı ve katlanabilir düşünce (reasoning) kartı."""
import os
import threading

from PyQt6.QtCore import QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from core.command_safety import should_auto_run
from core.terminal_runner import TerminalRunner

DESTRUCTIVE_KEYWORDS = (
    "sudo", "rm ", "mkfs", "dd ", "reboot", "shutdown", "poweroff",
    "kill", "> /dev/", "chmod -R", "chown -R", "mv /", ":(){",
)


class InlineTerminalCard(QFrame):
    command_completed = pyqtSignal(str, int, str, str)
    feed_to_model_requested = pyqtSignal(str, str)
    state_changed = pyqtSignal(str, str)

    def __init__(
        self,
        command: str,
        auto_run: bool = False,
        auto_feed: bool = False,
        is_agent: bool = False,
        cwd: str = "",
        permission_mode: str = "safe",
        step_label: str = "",
        replay_output: str = None,
        replay_exit_code: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self.setProperty("class", "agent-terminal-card" if is_agent else "terminal-card")
        self.command = command.strip()
        self.is_agent = is_agent
        self.cwd = cwd or os.path.expanduser("~")
        self.step_label = step_label
        self.is_sudo = self.command.startswith("sudo ") or " sudo " in f" {self.command} "
        self._auto_feed = auto_feed
        self._full_output = replay_output or ""
        self._is_replay = replay_output is not None
        self.runner = TerminalRunner(self)
        self.runner.output_received.connect(self._on_output, Qt.ConnectionType.QueuedConnection)
        self.runner.command_finished.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        self._is_running = False
        self._collapsed = self._is_replay

        will_auto, self._safety = should_auto_run(
            self.command,
            permission_mode=permission_mode,
            auto_run=(not self._is_replay) and auto_run,
        )
        self.is_sudo = self._safety.is_sudo

        self._init_ui(will_auto, replay_exit_code)
        if will_auto:
            QTimer.singleShot(70, self._start_execution)

    def _short_cwd(self) -> str:
        home = os.path.expanduser("~")
        if self.cwd.startswith(home):
            return "~" + self.cwd[len(home):]
        return self.cwd

    def _init_ui(self, auto_run: bool, replay_exit_code: int = 0):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        prefix = f"🤖 Ajan Terminali{f' ({self.step_label})' if self.step_label else ''}" if self.is_agent else ">_ Linux Terminal"
        title = QLabel(prefix)
        title.setProperty("role", "section-title")
        header.addWidget(title)

        self.cwd_lbl = QLabel(f"[{self._short_cwd()}]")
        self.cwd_lbl.setProperty("role", "model-meta")
        header.addWidget(self.cwd_lbl)

        self.cmd_lbl = QLabel(f"$ {self.command}")
        self.cmd_lbl.setProperty("role", "mono-path")
        self.cmd_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd_lbl.setWordWrap(True)
        header.addWidget(self.cmd_lbl, 1)

        if self.is_sudo:
            sudo_b = QLabel("sudo")
            sudo_b.setProperty("class", "badge")
            header.addWidget(sudo_b)

        if self._is_replay:
            st_txt = "Tamamlandı (0) ✓" if replay_exit_code == 0 else f"Çıkış Kodu: {replay_exit_code}"
        else:
            st_txt = "Otonom Çalışıyor..." if auto_run else "Onay Bekliyor"
        self.status_badge = QLabel(st_txt)
        self.status_badge.setProperty("class", "badge")
        if getattr(self, "_safety", None) and self._safety.reasons and not auto_run and not self._is_replay:
            self.status_badge.setToolTip("Güvenlik Onayı Nedeni:\n• " + "\n• ".join(self._safety.reasons))
        header.addWidget(self.status_badge)
        layout.addLayout(header)

        self.output_box = QTextEdit()
        self.output_box.setObjectName("TerminalBox")
        self.output_box.setReadOnly(True)
        self.output_box.setMinimumHeight(80)
        self.output_box.setMaximumHeight(220)
        if self._is_replay:
            self.output_box.setPlainText(self._full_output)
            self.output_box.setVisible(False)
        else:
            self.output_box.setVisible(auto_run)
        layout.addWidget(self.output_box)

        btn_row = QHBoxLayout()
        self.run_btn = QPushButton("Onayla ve Çalıştır ▶")
        self.run_btn.setProperty("class", "primary-btn")
        self.run_btn.clicked.connect(self._start_execution)
        self.run_btn.setVisible((not auto_run) and (not self._is_replay))

        self.reject_btn = QPushButton("Reddet ✖")
        self.reject_btn.clicked.connect(self._reject)
        self.reject_btn.setVisible((not auto_run) and (not self._is_replay))

        self.stop_btn = QPushButton("Durdur ■")
        self.stop_btn.clicked.connect(self.runner.stop)
        self.stop_btn.setVisible(auto_run)

        self.feed_btn = QPushButton("Çıktıyı Modele Gönder →")
        self.feed_btn.setProperty("class", "primary-btn")
        self.feed_btn.setVisible(False)
        self.feed_btn.clicked.connect(self._emit_feed)

        self.toggle_btn = QPushButton("Çıktıyı Göster" if self._is_replay else "Çıktıyı Gizle")
        self.toggle_btn.setProperty("class", "mini-btn")
        self.toggle_btn.clicked.connect(self._toggle_output)
        self.toggle_btn.setVisible(auto_run or self._is_replay)

        self.copy_btn = QPushButton("Kopyala")
        self.copy_btn.setProperty("class", "mini-btn")
        self.copy_btn.clicked.connect(self._copy_output)
        self.copy_btn.setVisible(auto_run or self._is_replay)

        for w in (self.run_btn, self.reject_btn, self.stop_btn, self.feed_btn):
            btn_row.addWidget(w)
        btn_row.addStretch()
        btn_row.addWidget(self.toggle_btn)
        btn_row.addWidget(self.copy_btn)
        layout.addLayout(btn_row)

    def _start_execution(self):
        if self._is_running:
            return
        sudo_pass = None
        if self.command.startswith("sudo "):
            pw, ok = QInputDialog.getText(
                self,
                "Yönetici Yetkisi (sudo)",
                f"Ajan şu komutu sudo yetkisiyle çalıştırmak istiyor:\n{self.command}\n\nLinux parolanızı girin:",
                QLineEdit.EchoMode.Password,
            )
            if not ok or not pw:
                self._reject()
                return
            sudo_pass = pw

        self._is_running = True
        self.run_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self.toggle_btn.setVisible(True)
        self.copy_btn.setVisible(True)
        self.output_box.setVisible(True)
        self.output_box.clear()
        self.status_badge.setText("Çalışıyor...")
        self.state_changed.emit("active", self.command)

        threading.Thread(target=self.runner.execute_command, args=(self.command, sudo_pass, self.cwd), daemon=True).start()

    def _reject(self):
        self.run_btn.setVisible(False)
        self.reject_btn.setVisible(False)
        self.status_badge.setText("Reddedildi")
        self._full_output = "[Kullanıcı bu komutun çalıştırılmasını reddetti.]"
        if self.is_agent:
            self.command_completed.emit(self.command, -1, self._full_output, self.cwd)

    def _toggle_output(self):
        self._collapsed = not self._collapsed
        self.output_box.setVisible(not self._collapsed)
        self.toggle_btn.setText("Çıktıyı Göster" if self._collapsed else "Çıktıyı Gizle")

    def _copy_output(self):
        QApplication.clipboard().setText(self.output_box.toPlainText() or self.command)
        self.copy_btn.setText("Kopyalandı ✓")

    def _emit_feed(self):
        self.feed_btn.setEnabled(False)
        self.feed_btn.setText("Modele İletildi ✓")
        self.feed_to_model_requested.emit(self.command, self._full_output)

    @pyqtSlot(str)
    def _on_output(self, chunk: str):
        self.output_box.moveCursor(self.output_box.textCursor().MoveOperation.End)
        self.output_box.insertPlainText(chunk)

    @pyqtSlot(int, str, str)
    def _on_finished(self, exit_code: int, full_out: str, new_cwd: str):
        self._is_running = False
        self.cwd = new_cwd or self.cwd
        self.cwd_lbl.setText(f"[{self._short_cwd()}]")
        self._full_output = full_out.strip() or "[Çıktı yok]"
        self.stop_btn.setVisible(False)
        self.status_badge.setText("Tamamlandı (0) ✓" if exit_code == 0 else f"Çıkış Kodu: {exit_code}")
        self.state_changed.emit("done", self.command)
        self.command_completed.emit(self.command, exit_code, self._full_output, self.cwd)

        if not self.is_agent:
            if self._auto_feed:
                self.feed_btn.setVisible(True)
                self.feed_btn.setEnabled(False)
                self.feed_btn.setText("İletildi ✓")
                QTimer.singleShot(300, lambda: self.feed_to_model_requested.emit(self.command, self._full_output))
            else:
                self.feed_btn.setVisible(True)


class ThinkingCard(QFrame):
    def __init__(self, initial_text: str = "", stats_text: str = "", expanded: bool = True, parent=None):
        super().__init__(parent)
        self.setProperty("class", "thinking-card")
        self._text = initial_text
        self._expanded = expanded

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.title_lbl = QLabel("🧠 Düşünce Süreci (Reasoning)")
        self.title_lbl.setProperty("role", "thinking-title")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()

        self.toggle_btn = QPushButton("Gizle ▲" if expanded else "Göster ▼")
        self.toggle_btn.setProperty("class", "mini-btn")
        self.toggle_btn.clicked.connect(self._toggle)
        hdr.addWidget(self.toggle_btn)
        layout.addLayout(hdr)

        self.body_lbl = QLabel(initial_text)
        self.body_lbl.setProperty("role", "thinking-body")
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setVisible(expanded)
        layout.addWidget(self.body_lbl)

        self.stats_lbl = QLabel(stats_text or "Düşünüyor...")
        self.stats_lbl.setProperty("role", "bubble-stats")
        layout.addWidget(self.stats_lbl)

    def _toggle(self):
        self._expanded = not self._expanded
        self.body_lbl.setVisible(self._expanded)
        self.toggle_btn.setText("Gizle ▲" if self._expanded else "Göster ▼")

    def collapse(self):
        if self._expanded:
            self._toggle()

    def append_text(self, chunk: str):
        self._text += chunk
        self.body_lbl.setText(self._text)

    def set_stats(self, text: str):
        self.stats_lbl.setText(text)
