import os
import subprocess
from pathlib import Path
from core.engine_installer import get_engines_root
from PyQt6.QtCore import QObject, pyqtSignal
from core.i18n import i18n

class CortiqEngineManager(QObject):
    inference_progress = pyqtSignal(int, str)
    text_token_received = pyqtSignal(str)
    media_generated = pyqtSignal(str, str)
    inference_finished = pyqtSignal(bool, str)

    def __init__(self):
        super().__init__()
        self.process = None

    @classmethod
    def get_cortiq_binary(cls) -> Path:
        return get_engines_root() / "Cortiq" / "cortiq"

    @classmethod
    def is_installed(cls) -> bool:
        b = cls.get_cortiq_binary()
        return b.is_file() and os.access(b, os.X_OK)

    def run_inference(self, cmf_path: str, task: str, prompt: str, output_dir: str, backend: str = "vulkan"):
        bin_path = self.get_cortiq_binary()
        if not self.is_installed():
            self.inference_finished.emit(False, i18n.tr("logs.safety.cortiq_missing"))
            return

        os.makedirs(output_dir, exist_ok=True)
        out_img = os.path.join(output_dir, "cortiq_out.png")

        if task == "image_gen":
            cmd = [str(bin_path), "imagine", cmf_path, "--prompt", prompt, "--out", out_img]
        elif task == "video_gen":
            out_vid = os.path.join(output_dir, "cortiq_out.mp4")
            cmd = [str(bin_path), "animate", cmf_path, "--prompt", prompt, "--out", out_vid]
        else:
            cmd = [str(bin_path), "run", cmf_path, "--prompt", prompt]

        self.inference_progress.emit(15, i18n.tr("logs.safety.cortiq_running"))
        try:
            self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in self.process.stdout:
                self.text_token_received.emit(line)
            self.process.wait()
            if self.process.returncode == 0:
                if task == "image_gen" and os.path.exists(out_img):
                    self.media_generated.emit("image", out_img)
                self.inference_finished.emit(True, i18n.tr("logs.safety.cortiq_done"))
            else:
                self.inference_finished.emit(False, i18n.tr("logs.safety.cortiq_failed"))
        except Exception as e:
            self.inference_finished.emit(False, str(e))
