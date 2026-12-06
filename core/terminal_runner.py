import os
import shlex
import signal
import tempfile
import subprocess
from PyQt6.QtCore import QObject, pyqtSignal
from core.logger import get_logger
from core.i18n import i18n

logger = get_logger("terminal_runner")


class TerminalRunner(QObject):
    output_received = pyqtSignal(str)
    command_finished = pyqtSignal(int, str, str)  # (exit_code, full_output, new_cwd)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._process = None
        self._cancelled = False

    def execute_command(self, cmd_str: str, sudo_pass: str = None, cwd: str = None):
        """
        Linux komutunu güvenli biçimde çalıştırır:
        - Başlangıç dizinini (cwd) uygular ve komut sonrası değişen dizini (cd ...) geri döndürür.
        - sudo parolasını shell argümanına değil stdin'e gönderir.
        """
        self._cancelled = False
        collected = []
        work_dir = cwd if (cwd and os.path.isdir(cwd)) else os.path.expanduser("~")
        cmd_clean = cmd_str.strip()
        is_sudo = cmd_clean.startswith("sudo ")
        new_cwd = work_dir

        pwd_tmp = None
        try:
            if is_sudo and sudo_pass is not None:
                actual_cmd = f'sudo -S -p "" {cmd_clean[5:]}'
                bash_script = actual_cmd
            else:
                fd, pwd_tmp = tempfile.mkstemp(prefix="las_pwd_", suffix=".txt")
                os.close(fd)
                bash_script = (
                    f"{cmd_clean}\n"
                    f"__las_rc=$?\n"
                    f"pwd > {shlex.quote(pwd_tmp)} 2>/dev/null || true\n"
                    f"exit $__las_rc\n"
                )

            self._process = subprocess.Popen(
                ["/bin/bash", "-lc", bash_script],
                cwd=work_dir,
                stdin=subprocess.PIPE if (is_sudo and sudo_pass is not None) else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=os.environ.copy(),
                start_new_session=True,
            )

            if is_sudo and sudo_pass is not None and self._process.stdin:
                try:
                    self._process.stdin.write(sudo_pass + "\n")
                    self._process.stdin.flush()
                    self._process.stdin.close()
                except Exception as e:
                    logger.debug("sudo stdin yazma hatası: %s", e)

            if self._process.stdout:
                for line in self._process.stdout:
                    collected.append(line)
                    self.output_received.emit(line)

            ret = self._process.wait()
            if self._cancelled:
                self.output_received.emit(i18n.tr("logs.safety.term_stopped"))
                ret = 130

            if pwd_tmp and os.path.isfile(pwd_tmp):
                try:
                    cand = open(pwd_tmp, "r", encoding="utf-8", errors="ignore").read().strip()
                    if cand and os.path.isdir(cand):
                        new_cwd = cand
                except Exception:
                    pass

            self.command_finished.emit(ret, "".join(collected), new_cwd)
        except Exception as e:
            err = f"Hata: {e}\n"
            self.output_received.emit(err)
            self.command_finished.emit(-1, err, new_cwd)
        finally:
            self._process = None
            if pwd_tmp and os.path.exists(pwd_tmp):
                try:
                    os.remove(pwd_tmp)
                except Exception:
                    pass

    def stop(self):
        self._cancelled = True
        proc = self._process
        if proc and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception as e:
                    logger.debug("Terminal süreci sonlandırılamadı: %s", e)
