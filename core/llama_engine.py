import os
import re
import time
import queue
import shlex
import ctypes
import signal
import atexit
import socket
import threading
import subprocess
from pathlib import Path
from core.engine_installer import get_engines_root
import psutil
import requests
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from core.hardware_detector import HardwareDetector, read_drm_vram_used_gb, build_ld_library_path
from core.gguf_metadata import analyze_model_file, estimate_llm_memory
from core.i18n import i18n

ENGINE_PID_FILE = Path(os.path.expanduser("~/.config/linux_ai_studio/active_engine.pid"))


def _set_pdeathsig():
    """Linux PR_SET_PDEATHSIG: Kalıcı spawner thread (yani uygulama) çökerse alt süreç anında ölür, RAM'de yetim kalmaz."""
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(1, 9)
    except Exception:
        pass


def diagnose_llama_error(log_lines: list) -> str:
    """llama-server / cortiq çıkış günlüklerinden anlaşılır ve aksiyon alınabilir hata teşhisi üretir."""
    blob = "\n".join(str(x) for x in (log_lines or []))
    low = blob.lower()
    m_pre = re.search(r"unknown pre-tokenizer type:\s*['\"]?([a-zA-Z0-9_\-\.]+)['\"]?", blob, re.IGNORECASE)
    if m_pre:
        tok = m_pre.group(1)
        return i18n.tr("logs.llama.unknown_pretokenizer", tok=tok)
    m_arch = re.search(r"unknown model architecture:\s*['\"]?([a-zA-Z0-9_\-\.]+)['\"]?", blob, re.IGNORECASE)
    if m_arch:
        arch = m_arch.group(1)
        return i18n.tr("logs.llama.unknown_arch", arch=arch)
    if any(k in low for k in ("missing split", "failed to open", "no such file")) and "of-" in low:
        return i18n.tr("logs.llama.missing_split")
    if any(k in low for k in ("out of memory", "vk_error_out_of_device_memory", "failed to allocate", "cuda_error_out_of_memory")):
        return i18n.tr("logs.llama.oom")
    return ""


class SlotsTelemetryPoller(QThread):
    telemetry_update = pyqtSignal(dict)

    def __init__(self, port: int = 18080, parent=None):
        super().__init__(parent)
        self.port = port
        self._running = True
        self._active = False
        self._was_generating = False
        self._gen_start_time = 0.0

    def set_active(self, active: bool):
        self._active = active
        if not active:
            self._was_generating = False

    def stop(self):
        self._running = False
        self.wait(600)

    def run(self):
        session = requests.Session()
        session.trust_env = False
        while self._running:
            if self._active:
                try:
                    r = session.get(f"http://127.0.0.1:{self.port}/slots", timeout=0.6)
                    if r.status_code == 200:
                        slots = r.json()
                        if isinstance(slots, list) and slots:
                            active_slot = slots[0]
                            for s in slots:
                                if s.get("is_processing") or s.get("state", 0) != 0:
                                    active_slot = s
                                    break
                            self._parse_and_emit(active_slot)
                except Exception:
                    pass
            self.msleep(250)

    def _parse_and_emit(self, s: dict):
        state = s.get("state", 0)
        is_proc = bool(s.get("is_processing", state != 0))
        n_ctx = int(s.get("n_ctx", 0) or 0)

        nt = s.get("next_token", {})
        if isinstance(nt, list) and nt:
            nt = nt[0]
        elif not isinstance(nt, dict):
            nt = {}

        n_decoded = int(nt.get("n_decoded", s.get("n_decoded", 0)) or 0)
        total_prompt = int(s.get("n_prompt_tokens", 0) or 0)
        n_past = int(s.get("n_past", 0) or 0)
        n_prompt_proc = s.get("n_prompt_tokens_processed", None)
        n_prompt_proc = n_past if n_prompt_proc is None else int(n_prompt_proc or 0)

        tokens_list = s.get("tokens", [])
        tokens_len = len(tokens_list) if isinstance(tokens_list, list) else 0
        actual_ctx_used = max(n_past, tokens_len, total_prompt + n_decoded)

        timings = s.get("timings", {}) if isinstance(s.get("timings"), dict) else {}
        pp_speed = float(timings.get("prompt_per_second", 0.0) or 0.0)
        tg_speed = float(timings.get("predicted_per_second", 0.0) or 0.0)

        grammar = str(s.get("grammar", "")) + str((s.get("params") or {}).get("grammar", ""))
        is_tool = bool(grammar.strip())

        info = {
            "is_processing": is_proc,
            "n_ctx": n_ctx,
            "n_past": actual_ctx_used,
            "n_decoded": n_decoded,
            "prompt_pct": 100,
            "pp_speed": pp_speed,
            "tg_speed": tg_speed,
            "is_tool_call": is_tool,
            "phase": "idle"
        }

        if is_proc:
            if not self._was_generating:
                self._was_generating = True
                self._gen_start_time = time.monotonic()
            elapsed = max(0.1, time.monotonic() - self._gen_start_time)

            if n_decoded == 0 and (total_prompt == 0 or n_prompt_proc < total_prompt):
                info["phase"] = "prompt"
                if total_prompt > 0:
                    info["prompt_pct"] = max(1, min(99, int((n_prompt_proc / total_prompt) * 100)))
                else:
                    info["prompt_pct"] = max(5, min(95, int(95 * (1.0 - (0.5 ** (elapsed / 2.5))))))
            else:
                info["phase"] = "eval"
                info["prompt_pct"] = 100
                if n_decoded > 0 and tg_speed <= 0:
                    info["tg_speed"] = round(n_decoded / elapsed, 1)
        else:
            self._was_generating = False

        self.telemetry_update.emit(info)


_HYBRID_KV_MARKERS = (
    "qwen35", "qwen3_5", "qwen3.5", "qwen38", "qwen3_8", "qwen3.8",
    "qwen3next", "deltanet", "mamba", "jamba", "lfm2", "rwkv", "hybrid",
)
_LOW_BIT_V_QUANTS = {"q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"}


def resolve_safe_kv_cache_types(
    backend: str,
    flash_attn: str,
    ctk: str,
    ctv: str,
    meta: dict = None,
    model_path: str = "",
) -> tuple:
    """
    Vulkan RADV + hibrit dikkatli (Qwen3.5 / Qwen3.8 / DeltaNet / SWA) veya
    Flash Attention kapalı durumlarda -ctv q4_0 kaynaklı 'Flash Attention disabled'
    ve '/////////////' tekrar döngüsünü önleyen KV-Cache koruyucusu.
    Döner: (safe_ctk, safe_ctv, warning_reason)
    """
    b = (backend or "").lower()
    fa = (flash_attn or "on").lower()
    k = (ctk or "f16").lower()
    v = (ctv or "f16").lower()
    m = meta or {}
    arch_blob = f"{m.get('arch', '')} {os.path.basename(model_path or '')}".lower()
    is_hybrid = bool(
        int(m.get("linear_attn_layers") or 0) > 0
        or any(tok in arch_blob for tok in _HYBRID_KV_MARKERS)
    )

    if b == "vulkan" and is_hybrid and (k != "f16" or v != "f16"):
        return (
            "f16",
            "f16",
            f"Vulkan + hibrit dikkatli model ({os.path.basename(model_path or '')}) için "
            f"-ctk {k}/-ctv {v} Flash Attention'ı bozup tekrar döngüsüne ('/////') yol açabildiğinden f16 güvenli moduna alındı.",
        )

    if fa == "off" and v != "f16":
        return (
            k,
            "f16",
            f"Flash Attention kapalıyken nicelenmiş V-cache (-ctv {v}) desteklenmediği için -ctv f16 yapıldı.",
        )

    if b == "vulkan" and v in _LOW_BIT_V_QUANTS:
        return (
            k,
            "f16",
            f"Vulkan üzerinde düşük bitli V-cache (-ctv {v}) çıktı bozulmasına yol açabildiği için -ctv f16 yapıldı.",
        )

    return k, v, ""


class LlamaEngineManager(QObject):
    """
    Çoklu backend (CPU/Vulkan/ROCm/CUDA + Cortiq CMF) çıkarım motoru yöneticisi.
    - Kalıcı spawner thread üzerinde PR_SET_PDEATHSIG ile süreç başlatır: uygulama çökerse model RAM'de asla yetim kalmaz.
    - Açılışta ve RAM temizlemede yetim süreçleri süpürür.
    - Binary --help denetimiyle MTP, Draft, Reasoning Budget, YaRN, Context Shift, Prompt Cache bayraklarını güvenle geçirir.
    """
    server_ready = pyqtSignal(bool, str)
    server_stopped = pyqtSignal(str)
    server_log = pyqtSignal(str)
    state_changed = pyqtSignal(str)
    loading_progress = pyqtSignal(int, str)
    metrics_updated = pyqtSignal(dict)
    tool_status_changed = pyqtSignal(bool, str)

    _help_cache = {}

    def __init__(self, internal_port: int = 18080, parent=None):
        super().__init__(parent)
        self.internal_port = internal_port
        self.process = None
        self.current_backend = ""
        self.current_model_path = ""
        self.current_model_name = ""
        self.ctx_size = 8192
        self._is_loaded = False
        self._is_loading = False
        self._stopping = False
        self._load_pct = 0
        self._log_ready_event = threading.Event()
        self._log_ready_at = 0.0
        self._metrics = {
            "speed_tps": 0.0,
            "prompt_pct": 0,
            "tokens": 0,
            "ctx_used": 0,
            "ctx_total": 0,
            "client_status": i18n.tr("logs.llama.client_waiting"),
            "model_name": "",
            "backend": "",
            "phase": "idle"
        }

        # Uygulama ömrü boyunca yaşayan kalıcı spawner thread (PR_SET_PDEATHSIG yalnızca uygulama çökünce tetiklenir!)
        self._spawn_queue = queue.Queue()
        self._spawner_thread = threading.Thread(target=self._spawner_loop, daemon=True, name="EngineSpawner")
        self._spawner_thread.start()

        self.slots_poller = SlotsTelemetryPoller(port=self.internal_port, parent=self)
        self.slots_poller.telemetry_update.connect(self._on_slots_telemetry)
        self.slots_poller.start()
        atexit.register(self.stop_server)

    def _spawner_loop(self):
        while True:
            item = self._spawn_queue.get()
            if item is None:
                break
            cmd, env, cwd, res_box, done_ev = item
            try:
                proc = subprocess.Popen(
                    cmd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    cwd=cwd,
                    start_new_session=True,
                    preexec_fn=_set_pdeathsig
                )
                res_box["proc"] = proc
            except Exception as e:
                res_box["err"] = e
            finally:
                done_ev.set()

    def _spawn_managed_process(self, cmd: list, env: dict, cwd: str) -> subprocess.Popen:
        res_box = {}
        done_ev = threading.Event()
        self._spawn_queue.put((cmd, env, cwd, res_box, done_ev))
        done_ev.wait(timeout=15)
        if "err" in res_box:
            raise res_box["err"]
        proc = res_box.get("proc")
        if proc is None:
            raise RuntimeError(i18n.tr("logs.llama.spawner_timeout"))
        try:
            ENGINE_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
            ENGINE_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        except Exception:
            pass
        return proc

    @classmethod
    def cleanup_orphan_processes(cls, internal_port: int = 18080) -> int:
        """Önceki çökmeden kalmış yetim llama-server veya cortiq serve süreçlerini temizleyip RAM'i geri alır."""
        killed = 0
        # 1) Kayıtlı PID dosyasını kontrol et
        if ENGINE_PID_FILE.is_file():
            try:
                old_pid = int(ENGINE_PID_FILE.read_text(encoding="utf-8").strip())
                if old_pid > 1 and psutil.pid_exists(old_pid):
                    p = psutil.Process(old_pid)
                    cname = " ".join(p.cmdline()).lower()
                    if "llama-server" in cname or "cortiq" in cname:
                        try:
                            os.killpg(os.getpgid(old_pid), signal.SIGKILL)
                        except Exception:
                            p.kill()
                        killed += 1
            except Exception:
                pass
            try:
                ENGINE_PID_FILE.unlink()
            except Exception:
                pass

        # 2) İç port (18080) kullanan herhangi bir yetim llama-server / cortiq sürecini bul ve kapat
        port_str = str(internal_port)
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cmdline = " ".join(p.info.get("cmdline") or [])
                low = cmdline.lower()
                if port_str in low and ("llama-server" in low or ("cortiq" in low and "serve" in low)):
                    try:
                        os.killpg(os.getpgid(p.info["pid"]), signal.SIGKILL)
                    except Exception:
                        p.kill()
                    killed += 1
            except Exception:
                pass
        return killed

    def shutdown_poller(self):
        if self.slots_poller:
            self.slots_poller.stop()

    @classmethod
    def get_binaries_root(cls) -> Path:
        return get_engines_root() / "LLM"

    @classmethod
    def get_available_backends(cls) -> list:
        root = cls.get_binaries_root()
        available = []
        for backend in ("vulkan", "cuda", "cpu"):
            srv = root / backend / "llama-server"
            if srv.is_file() and os.access(srv, os.X_OK):
                available.append(backend)
        return available

    @classmethod
    def get_backend_dir(cls, backend: str) -> Path:
        return cls.get_binaries_root() / backend.lower()

    @classmethod
    def get_binary_path(cls, backend: str) -> str:
        return str(cls.get_backend_dir(backend) / "llama-server")

    @classmethod
    def get_cortiq_binary(cls) -> Path:
        return get_engines_root() / "Cortiq" / "cortiq"

    @classmethod
    def _get_binary_help(cls, bin_path: str, extra_args: list, backend_dir: Path = None) -> str:
        key = f"{bin_path}|{' '.join(extra_args)}"
        if key in cls._help_cache:
            return cls._help_cache[key]
        out = ""
        try:
            env = os.environ.copy()
            if backend_dir:
                env["LD_LIBRARY_PATH"] = f"{backend_dir}:{env.get('LD_LIBRARY_PATH', '')}"
            out = subprocess.check_output([bin_path, *extra_args], env=env, stderr=subprocess.STDOUT, text=True, timeout=5)
        except Exception:
            pass
        cls._help_cache[key] = out.lower()
        return cls._help_cache[key]

    @staticmethod
    def get_local_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect(("10.254.254.254", 1))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                return ip
        except Exception:
            pass
        try:
            for iface, addrs in psutil.net_if_addrs().items():
                if iface.startswith(("lo", "docker", "br-", "veth")):
                    continue
                for a in addrs:
                    if a.family == socket.AF_INET and not a.address.startswith("127."):
                        return a.address
        except Exception:
            pass
        return "127.0.0.1"

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None and self._is_loaded

    def is_loading(self) -> bool:
        return self.process is not None and self.process.poll() is None and self._is_loading

    def is_busy_or_loaded(self) -> bool:
        return self.is_running() or self.is_loading()

    def get_process_memory_gb(self) -> float:
        if self.process and self.process.poll() is None:
            try:
                p = psutil.Process(self.process.pid)
                rss = p.memory_info().rss
                for ch in p.children(recursive=True):
                    try:
                        rss += ch.memory_info().rss
                    except Exception:
                        pass
                return round(rss / (1024 ** 3), 2)
            except Exception:
                pass
        return 0.0

    def update_metrics(self, **kwargs):
        self._metrics.update(kwargs)
        self.metrics_updated.emit(dict(self._metrics))

    def set_tool_active(self, active: bool, detail: str = ""):
        self.tool_status_changed.emit(active, detail)

    def _emit_load_progress(self, pct: int, stage: str):
        pct = max(self._load_pct, min(100, int(pct)))
        self._load_pct = pct
        self.loading_progress.emit(pct, stage)

    def _on_slots_telemetry(self, info: dict):
        if not self._is_loaded:
            return
        is_proc = info.get("is_processing", False)
        phase = info.get("phase", "idle")
        n_ctx = info.get("n_ctx") or self.ctx_size
        n_past = info.get("n_past", 0)
        n_dec = info.get("n_decoded", 0)
        tg = info.get("tg_speed", 0.0)
        pp = info.get("pp_speed", 0.0)

        if is_proc:
            if phase == "prompt":
                self.update_metrics(
                    phase="prompt",
                    prompt_pct=info.get("prompt_pct", 0),
                    speed_tps=round(pp, 1) if pp > 0 else self._metrics.get("speed_tps", 0.0),
                    ctx_used=n_past,
                    ctx_total=n_ctx,
                    client_status=i18n.tr("logs.llama.client_prompt", pct=info.get("prompt_pct", 0))
                )
            else:
                self.update_metrics(
                    phase="eval",
                    prompt_pct=100,
                    tokens=n_dec if n_dec > 0 else self._metrics.get("tokens", 0),
                    speed_tps=round(tg, 1) if tg > 0 else self._metrics.get("speed_tps", 0.0),
                    ctx_used=n_past,
                    ctx_total=n_ctx,
                    client_status=i18n.tr("logs.llama.client_eval")
                )
            if info.get("is_tool_call"):
                self.set_tool_active(True, "tool")
        else:
            if self._metrics.get("phase") != "idle":
                self.update_metrics(phase="idle", ctx_used=n_past, ctx_total=n_ctx, client_status=i18n.tr("logs.llama.client_waiting"))

    def _mark_model_ready(self, backend_code: str, target_gb: float, enable_slots: bool = True):
        self._is_loading = False
        self._is_loaded = True
        self._emit_load_progress(100, i18n.tr("logs.llama.ready_badge", gb=f"{target_gb:.2f}"))
        self.slots_poller.set_active(enable_slots)
        msg = i18n.tr("logs.llama.model_ready", backend=backend_code.upper(), model=self.current_model_name)
        self.server_log.emit(f"[✓] {msg}")
        self.update_metrics(
            client_status=i18n.tr("logs.llama.client_waiting"),
            model_name=self.current_model_name,
            ctx_total=self.ctx_size,
            backend=backend_code.upper(),
            phase="idle"
        )
        self.state_changed.emit("loaded")
        self.server_ready.emit(True, msg)

    def _start_cmf_model(self, model_path: str, cfg: dict, hw_profile: dict, meta: dict) -> bool:
        cortiq_bin = self.get_cortiq_binary()
        if not (cortiq_bin.is_file() and os.access(cortiq_bin, os.X_OK)):
            msg = i18n.tr("logs.llama.cortiq_missing")
            self.server_log.emit(f"[!] {msg}")
            self.server_ready.emit(False, msg)
            self.state_changed.emit("idle")
            return False

        self.cleanup_orphan_processes(self.internal_port)
        req_backend = hw_profile["backend"]
        primary = hw_profile["resolved"]["primary"]
        self.ctx_size = int(cfg.get("ctx_size", 32768))
        threads = int(cfg.get("threads", 0))
        extra_args_str = str(cfg.get("extra_args", "") or "").strip()

        self.current_model_path = model_path
        self.current_model_name = Path(model_path).name
        self.current_backend = f"cortiq-{req_backend}"
        self._stopping = False
        self._is_loaded = False
        self._is_loading = True
        self._load_pct = 0
        self._log_ready_event.clear()
        self._log_ready_at = 0.0
        self.slots_poller.set_active(False)

        help_txt = self._get_binary_help(str(cortiq_bin), ["serve", "--help"])
        cmd = [str(cortiq_bin), "serve", model_path]
        if "--host" in help_txt:
            cmd.extend(["--host", "127.0.0.1"])
        elif "--bind" in help_txt:
            cmd.extend(["--bind", f"127.0.0.1:{self.internal_port}"])
        if "--port" in help_txt and "--bind" not in cmd:
            cmd.extend(["--port", str(self.internal_port)])
        elif "-p " in help_txt and "--bind" not in cmd:
            cmd.extend(["-p", str(self.internal_port)])

        if extra_args_str:
            try:
                cmd.extend(shlex.split(extra_args_str))
            except Exception:
                pass

        env = os.environ.copy()
        env["CMF_MAX_SEQ"] = str(self.ctx_size)
        if threads > 0:
            env["CMF_THREADS"] = str(threads)
        if cfg.get("enable_mtp"):
            env["CMF_MTP"] = "1"
        else:
            env["CMF_MTP"] = "0"

        env.update(HardwareDetector.build_cortiq_env(hw_profile, preferred_backend=req_backend))

        target_gb = max(0.3, (int(meta.get("size_bytes") or os.path.getsize(model_path))) / (1024 ** 3))
        all_gpus = HardwareDetector.get_gpu_details()
        vram_start_map = {g["index"]: read_drm_vram_used_gb(g["drm_card"], is_igpu=g["is_igpu"]) for g in all_gpus}

        self.state_changed.emit("loading")
        self._emit_load_progress(8, i18n.tr("logs.llama.cmf_opening", gb=f"{target_gb:.1f}"))
        self.update_metrics(
            speed_tps=0.0, prompt_pct=0, tokens=0, ctx_used=0, ctx_total=self.ctx_size,
            client_status=i18n.tr("logs.llama.client_cmf_mapping"),
            model_name=self.current_model_name, backend=self.current_backend.upper(), phase="loading"
        )
        self.server_log.emit(i18n.tr("logs.llama.cmf_loading", backend=req_backend.upper(), gpu=primary["name"], model=self.current_model_name))
        self.server_log.emit(f"    Env: CMF_GPU={env.get('CMF_GPU')} WGPU_BACKEND={env.get('WGPU_BACKEND', '-')} CMF_GPU_ADAPTER={env.get('CMF_GPU_ADAPTER', '-')} CMF_GPU_VRAM_MB={env.get('CMF_GPU_VRAM_MB', 'auto')} CMF_MAX_SEQ={env.get('CMF_MAX_SEQ')}")
        self.server_log.emit(f"$ {' '.join(cmd)}")

        try:
            self.process = self._spawn_managed_process(cmd, env, str(cortiq_bin.parent))
        except Exception as e:
            self._is_loading = False
            self.server_log.emit(i18n.tr("logs.llama.cmf_spawn_err", err=e))
            self.server_ready.emit(False, str(e))
            self.state_changed.emit("idle")
            return False

        threading.Thread(target=self._read_process_logs, args=(self.process,), daemon=True).start()

        models_url = f"http://127.0.0.1:{self.internal_port}/v1/models"
        health_url = f"http://127.0.0.1:{self.internal_port}/health"
        sess = requests.Session()
        sess.trust_env = False
        glyphs = ("◐", "◓", "◑", "◒")
        tick = 0
        deadline = time.monotonic() + 600.0

        while time.monotonic() < deadline:
            tick += 1
            if self._stopping:
                return False
            if self.process is None or self.process.poll() is not None:
                self._is_loading = False
                code = self.process.returncode if self.process else -1
                msg = i18n.tr("logs.llama.cmf_exited", code=code)
                self.server_log.emit(f"[!] {msg}")
                self.server_ready.emit(False, msg)
                self.state_changed.emit("idle")
                self.update_metrics(client_status=i18n.tr("logs.llama.client_error"), model_name="", ctx_total=0, phase="idle")
                return False

            try:
                ps_proc = psutil.Process(self.process.pid)
                rss_gb = ps_proc.memory_info().rss / (1024 ** 3)
                vram_delta_gb = sum(
                    max(0.0, read_drm_vram_used_gb(g["drm_card"], is_igpu=g["is_igpu"]) - vram_start_map.get(g["index"], 0.0))
                    for g in all_gpus
                )
                used_now = max(rss_gb, vram_delta_gb)
                pct = min(88, max(12, int(12 + min(tick, 75))))
                self._emit_load_progress(pct, i18n.tr("logs.llama.cmf_preparing", glyph=glyphs[tick % 4], gb=f"{used_now:.1f}"))
            except Exception:
                pass

            for check_url in (models_url, health_url):
                try:
                    if sess.get(check_url, timeout=0.8).status_code == 200:
                        self._mark_model_ready(self.current_backend, target_gb, enable_slots=False)
                        return True
                except Exception:
                    pass

            if self._log_ready_event.is_set() and (time.monotonic() - self._log_ready_at) >= 1.0:
                self._mark_model_ready(self.current_backend, target_gb, enable_slots=False)
                return True

            time.sleep(0.3)

        msg = i18n.tr("logs.llama.cmf_timeout")
        self.server_log.emit(f"[!] {msg}")
        self.stop_server()
        self.server_ready.emit(False, msg)
        return False

    def start_model(self, model_path: str, model_cfg: dict = None, hardware_alloc: dict = None, model_meta: dict = None) -> bool:
        if self.process and self.process.poll() is None:
            self.stop_server()

        if model_path and model_path.lower().endswith(".cmf"):
            if not os.path.isfile(model_path):
                msg = i18n.tr("logs.llama.cmf_not_found", path=model_path)
                self.server_log.emit(f"[!] {msg}")
                self.server_ready.emit(False, msg)
                self.state_changed.emit("idle")
                return False
            hw_profile = HardwareDetector.build_runtime_profile("llm", hardware_alloc or {})
            meta = model_meta or analyze_model_file(model_path, category="llm")
            return self._start_cmf_model(model_path, model_cfg or {}, hw_profile, meta)

        available = self.get_available_backends()
        if not available:
            msg = i18n.tr("logs.llama.llama_missing")
            self.server_log.emit(f"[!] {msg}")
            self.server_ready.emit(False, msg)
            self.state_changed.emit("idle")
            return False

        if not model_path or not os.path.isfile(model_path):
            msg = i18n.tr("logs.llama.model_not_found", path=model_path)
            self.server_log.emit(f"[!] {msg}")
            self.server_ready.emit(False, msg)
            self.state_changed.emit("idle")
            return False

        self.cleanup_orphan_processes(self.internal_port)
        cfg = model_cfg or {}
        hw_profile = HardwareDetector.build_runtime_profile("llm", hardware_alloc or {})
        req_backend = hw_profile["backend"]
        primary_gpu = hw_profile["resolved"]["primary_key"]
        b = req_backend if req_backend in available else available[0]
        if req_backend in ("vulkan", "cuda") and b != req_backend:
            self.server_log.emit(i18n.pick(
                f"[!] UYARI: llama.cpp için {req_backend.upper()} ikilisi kurulu değil; mevcut {b.upper()} ikilisine düşüldü! "
                f"Ayarlar → Motor Yönetimi'nden llama.cpp motorunu yeniden kurabilirsiniz.",
                f"[!] WARNING: {req_backend.upper()} llama.cpp binary is not installed; falling back to {b.upper()}! "
                f"Reinstall llama.cpp from Settings → Engine Management for GPU acceleration.",
            ))

        self.ctx_size = int(cfg.get("ctx_size", 8192))
        req_gpu_layers = 0 if (b == "cpu" or primary_gpu == "cpu") else int(cfg.get("gpu_layers", 99))
        parallel_slots = int(cfg.get("parallel_slots", 1))
        batch_size = int(cfg.get("batch_size", 2048))
        ubatch_size = int(cfg.get("ubatch_size", 512))
        threads = int(cfg.get("threads", 0))
        threads_batch = int(cfg.get("threads_batch", 0))
        cpu_poll = int(cfg.get("cpu_poll", -1))
        flash_attn = str(cfg.get("flash_attn", "on")).lower()
        ctk = str(cfg.get("cache_type_k", "f16"))
        ctv = str(cfg.get("cache_type_v", "f16"))
        rope_scaling = str(cfg.get("rope_scaling", "none")).lower()
        rope_freq_base = float(cfg.get("rope_freq_base", 0.0) or 0.0)
        rope_freq_scale = float(cfg.get("rope_freq_scale", 0.0) or 0.0)
        yarn_ext = float(cfg.get("yarn_ext_factor", -1.0) if cfg.get("yarn_ext_factor") is not None else -1.0)
        chat_tpl = str(cfg.get("chat_template", "auto") or "auto").strip()
        mmproj = str(cfg.get("mmproj_path", "") or "").strip()
        extra_args_str = str(cfg.get("extra_args", "") or "").strip()
        ram_spillover = bool(cfg.get("ram_spillover", True))
        offload_kv = bool(cfg.get("offload_kv", True))
        vram_headroom_mb = int(cfg.get("vram_headroom_mb", 1024))
        cpu_moe = bool(cfg.get("cpu_moe", False))

        meta = model_meta or analyze_model_file(model_path, category="llm")
        ctk, ctv, kv_guard_warn = resolve_safe_kv_cache_types(b, flash_attn, ctk, ctv, meta=meta, model_path=model_path)
        if kv_guard_warn:
            self.server_log.emit(f"[!] {kv_guard_warn}")

        req_temp = float(cfg.get("temperature", 0.7))
        if req_temp < 0.40 and (
            (meta.get("capabilities") or {}).get("thinking")
            or any(t in os.path.basename(model_path).lower() for t in ("qwen3", "r1", "qwq", "think", "reason"))
        ):
            self.server_log.emit(
                f"[!] İpucu: Düşünen (Thinking) modellerde düşük sıcaklık (--temp {req_temp:.2f}) tekrar döngüsüne "
                f"('/////') yol açabilir. Modeller → Örnekleme sekmesinden 'Akıl Yürütme' (temp=0.60, top_p=0.95, repeat_penalty=1.00) önerilir."
            )
        hw_for_est = dict(hw_profile["resolved"])
        if not offload_kv:
            hw_for_est["secondary"] = {"mode": "cpu", "name": "Sistem RAM / CPU", "effective_vram_gb": hw_for_est.get("ram_total_gb", 32.0)}

        est = estimate_llm_memory(
            model_info=meta,
            ctx_size=self.ctx_size,
            gpu_layers=req_gpu_layers,
            cache_type_k=ctk,
            cache_type_v=ctv,
            parallel_slots=parallel_slots,
            batch_size=batch_size,
            mmproj_path=mmproj,
            hw_alloc=hw_for_est,
            ram_spillover=ram_spillover,
            vram_headroom_mb=vram_headroom_mb,
            cpu_moe=cpu_moe
        )

        gpu_layers = 0 if (b == "cpu" or primary_gpu == "cpu") else int(est["effective_gpu_layers"])
        # Döngülü (INKLING2_LOOP) veya MTP gibi mimarilerde llama.cpp iç katman sayısı GGUF block_count+1'den fazla olabilir:
        # Tam GPU aktarımı seçiliyse ve RAM taşması yoksa -ngl 999 göndererek tüm katmanları kesinlikle GPU'ya aktar.
        full_offload = (
            gpu_layers > 0
            and not est.get("spillover_active", False)
            and gpu_layers >= int(est.get("total_layers", 0))
        )
        cli_gpu_layers = 999 if full_offload else gpu_layers
        auto_kv_ram = (not offload_kv) or bool(est.get("auto_kv_to_ram", False))

        self.current_model_path = model_path
        self.current_model_name = Path(model_path).name
        self.current_backend = b
        self._stopping = False
        self._is_loaded = False
        self._is_loading = True
        self._load_pct = 0
        self._log_ready_event.clear()
        self._log_ready_at = 0.0
        self.slots_poller.set_active(False)

        backend_dir = self.get_backend_dir(b)
        bin_path = self.get_binary_path(b)
        help_txt = self._get_binary_help(bin_path, ["--help"], backend_dir=backend_dir)
        clean_alias = Path(model_path).stem

        cmd = [
            bin_path,
            "-m", model_path,
            "--alias", clean_alias,
            "-c", str(self.ctx_size),
            "-ngl", str(cli_gpu_layers),
            "-b", str(batch_size),
            "-ub", str(ubatch_size),
            "-np", str(parallel_slots),
            "--host", "127.0.0.1",
            "--port", str(self.internal_port),
            "--slots",
            "--metrics",
            "--jinja",
            "--no-warmup"
        ]
        if threads > 0:
            cmd.extend(["-t", str(threads)])
        if threads_batch > 0 and "-tb" in help_txt:
            cmd.extend(["-tb", str(threads_batch)])
        if "--poll" in help_txt:
            eff_poll = (0 if cli_gpu_layers > 0 else 50) if cpu_poll < 0 else max(0, min(100, cpu_poll))
            cmd.extend(["--poll", str(eff_poll)])
        if flash_attn in ("on", "off", "auto"):
            cmd.extend(["-fa", flash_attn])
        if ctk and ctk != "f16":
            cmd.extend(["-ctk", ctk])
        if ctv and ctv != "f16":
            cmd.extend(["-ctv", ctv])
        if cfg.get("mlock"):
            cmd.append("--mlock")
        if cfg.get("use_mmap") is False:
            cmd.append("--no-mmap")
        if cfg.get("cont_batching", True) and ("-cb" in help_txt or "--cont-batching" in help_txt):
            cmd.append("-cb")
        # SWA, döngülü (loop) veya hibrit dikkatli mimarilerde KV kaydırma (--context-shift / --cache-reuse)
        # RoPE konumlarını ve iç durumu bozup düşünce döngüsüne yol açabilir.
        has_fragile_kv = bool(
            int(meta.get("sliding_window") or 0) > 0
            or int(meta.get("linear_attn_layers") or 0) > 0
            or "loop" in str(meta.get("arch") or "").lower()
        )
        want_ctx_shift = bool(cfg.get("context_shift", False)) and (not has_fragile_kv)
        want_cache_reuse = bool(cfg.get("prompt_cache", False)) and (not has_fragile_kv)
        if want_ctx_shift:
            if "--context-shift" in help_txt:
                cmd.append("--context-shift")
        else:
            if "--no-context-shift" in help_txt:
                cmd.append("--no-context-shift")
        if want_cache_reuse and "--cache-reuse" in help_txt:
            cmd.extend(["--cache-reuse", "256"])

        # RoPE / YaRN
        if rope_scaling in ("linear", "yarn"):
            cmd.extend(["--rope-scaling", rope_scaling])
        if rope_freq_base > 0:
            cmd.extend(["--rope-freq-base", str(rope_freq_base)])
        if rope_freq_scale > 0:
            cmd.extend(["--rope-freq-scale", str(rope_freq_scale)])
        if yarn_ext >= 0.0 and "--yarn-ext-factor" in help_txt:
            cmd.extend(["--yarn-ext-factor", f"{yarn_ext:.2f}"])

        # Örnekleme Varsayılanları (Hem yerel Sohbet hem uzak IDE/API istemcileri için sunucu varsayılanı)
        def _add_opt(flag: str, val_str: str):
            if flag in help_txt and flag not in cmd:
                cmd.extend([flag, val_str])

        if "temperature" in cfg:
            _add_opt("--temp", f"{float(cfg['temperature']):.2f}")
        if "top_p" in cfg:
            _add_opt("--top-p", f"{float(cfg['top_p']):.2f}")
        if "top_k" in cfg:
            _add_opt("--top-k", str(int(cfg["top_k"])))
        if "min_p" in cfg:
            _add_opt("--min-p", f"{float(cfg['min_p']):.2f}")
        if float(cfg.get("repeat_penalty", 1.0)) != 1.0:
            _add_opt("--repeat-penalty", f"{float(cfg['repeat_penalty']):.2f}")
            _add_opt("--repeat-last-n", str(int(cfg.get("repeat_last_n", 64))))
        if float(cfg.get("presence_penalty", 0.0)) != 0.0:
            _add_opt("--presence-penalty", f"{float(cfg['presence_penalty']):.2f}")
        if float(cfg.get("frequency_penalty", 0.0)) != 0.0:
            _add_opt("--frequency-penalty", f"{float(cfg['frequency_penalty']):.2f}")
        if float(cfg.get("dry_multiplier", 0.0) or 0.0) > 0.0:
            _add_opt("--dry-multiplier", f"{float(cfg['dry_multiplier']):.2f}")
            _add_opt("--dry-base", f"{float(cfg.get('dry_base', 1.75)):.2f}")
        if float(cfg.get("xtc_probability", 0.0) or 0.0) > 0.0:
            _add_opt("--xtc-probability", f"{float(cfg['xtc_probability']):.2f}")
            _add_opt("--xtc-threshold", f"{float(cfg.get('xtc_threshold', 0.10)):.2f}")
        if float(cfg.get("dynatemp_range", 0.0) or 0.0) > 0.0:
            _add_opt("--dynatemp-range", f"{float(cfg['dynatemp_range']):.2f}")
        if float(cfg.get("typical_p", 1.0) or 1.0) < 1.0:
            _add_opt("--typical", f"{float(cfg['typical_p']):.2f}")
        if int(cfg.get("mirostat", 0) or 0) > 0:
            _add_opt("--mirostat", str(int(cfg["mirostat"])))
        if int(cfg.get("seed", -1)) >= 0:
            _add_opt("--seed", str(int(cfg["seed"])))

        # Chat Template Override
        if chat_tpl and chat_tpl != "auto" and "--chat-template" in help_txt:
            cmd.extend(["--chat-template", chat_tpl])

        # Multimodal mmproj
        if mmproj and os.path.isfile(mmproj):
            cmd.extend(["--mmproj", mmproj])

        # MoE Experts on CPU RAM
        if cpu_moe and meta.get("capabilities", {}).get("moe"):
            cmd.extend(["-ot", ".ffn_.*_exps.=CPU"])

        # Reasoning Effort / Budget (--reasoning-budget)
        eff = str(cfg.get("reasoning_effort", "default")).lower()
        if eff != "default" and "--reasoning-budget" in help_txt:
            budget_map = {"off": 0, "low": 1024, "medium": 4096, "high": 16384}
            bval = budget_map.get(eff, int(cfg.get("reasoning_budget", 4096)))
            cmd.extend(["--reasoning-budget", str(bval)])

        # MTP (Multi-Token Prediction) veya Harici Draft Model (-md)
        if cfg.get("enable_mtp") and "--spec-type" in help_txt:
            mtp_max = str(max(1, int(cfg.get("mtp_draft_max", 3))))
            cmd.extend(["--spec-type", "draft-mtp"])
            if "--spec-draft-n-max" in help_txt:
                cmd.extend(["--spec-draft-n-max", mtp_max, "--spec-draft-n-min", "0", "--spec-draft-p-min", "0"])
            elif "--draft-max" in help_txt:
                cmd.extend(["--draft-max", mtp_max])
            if "--kv-unified" in help_txt:
                cmd.append("--kv-unified")
        elif cfg.get("enable_draft"):
            dpath = str(cfg.get("draft_model_path", "") or "").strip()
            if dpath and os.path.isfile(dpath):
                dmax = str(max(1, int(cfg.get("draft_max", 4))))
                cmd.extend(["-md", dpath])
                if "--spec-draft-n-max" in help_txt:
                    cmd.extend(["--spec-draft-n-max", dmax])
                elif "--draft-max" in help_txt:
                    cmd.extend(["--draft-max", dmax])

        if hw_profile["extra_args"]:
            cmd.extend(hw_profile["extra_args"])
        if auto_kv_ram and "-nkvo" not in cmd and "--no-kv-offload" not in cmd:
            cmd.append("-nkvo")

        if extra_args_str:
            try:
                cmd.extend(shlex.split(extra_args_str))
            except Exception:
                pass

        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = build_ld_library_path(backend_dir, b, env)
        for ek, ev in hw_profile["env"].items():
            env[ek] = ev

        target_gb = max(
            0.3,
            (int(meta.get("size_bytes") or os.path.getsize(model_path))
             + (os.path.getsize(mmproj) if mmproj and os.path.isfile(mmproj) else 0)) / (1024 ** 3)
        )
        all_gpus = HardwareDetector.get_gpu_details()
        vram_start_map = {g["index"]: read_drm_vram_used_gb(g["drm_card"], is_igpu=g["is_igpu"]) for g in all_gpus}

        self.state_changed.emit("loading")
        self._emit_load_progress(5, i18n.tr("logs.llama.model_reading", gb=f"{target_gb:.2f}"))
        self.update_metrics(
            speed_tps=0.0, prompt_pct=0, tokens=0, ctx_used=0, ctx_total=self.ctx_size,
            client_status=i18n.tr("logs.llama.client_loading"),
            model_name=self.current_model_name, backend=b.upper(), phase="loading"
        )
        if est.get("spillover_active"):
            kv_note = i18n.tr("logs.llama.ram_spillover_kv") if auto_kv_ram else ""
            self.server_log.emit(
                i18n.tr("logs.llama.ram_spillover", gpu_layers=gpu_layers, total_layers=est["total_layers"], kv_note=kv_note)
            )
        self.server_log.emit(i18n.tr("logs.llama.model_loading", backend=b.upper(), gpu=hw_profile["resolved"]["primary"]["name"], model=self.current_model_name))
        self.server_log.emit(f"$ {' '.join(cmd)}")

        try:
            self.process = self._spawn_managed_process(cmd, env, str(backend_dir))
        except Exception as e:
            self._is_loading = False
            self.server_log.emit(i18n.tr("logs.llama.llama_spawn_err", err=e))
            self.server_ready.emit(False, str(e))
            self.state_changed.emit("idle")
            return False

        threading.Thread(target=self._read_process_logs, args=(self.process,), daemon=True).start()

        health_url = f"http://127.0.0.1:{self.internal_port}/health"
        health_sess = requests.Session()
        health_sess.trust_env = False

        glyphs = ("◐", "◓", "◑", "◒")
        last_loaded_gb = 0.0
        last_t = time.monotonic()
        io_start = None
        tick = 0
        deadline = time.monotonic() + 600.0

        while time.monotonic() < deadline:
            tick += 1
            if self._stopping:
                return False
            if self.process is None or self.process.poll() is not None:
                self._is_loading = False
                code = self.process.returncode if self.process else -1
                msg = i18n.tr("logs.llama.load_exited", code=code)
                self.server_log.emit(f"[!] {msg}")
                self.server_ready.emit(False, msg)
                self.state_changed.emit("idle")
                self.update_metrics(client_status=i18n.tr("logs.llama.client_error"), model_name="", ctx_total=0, phase="idle")
                return False

            try:
                ps_proc = psutil.Process(self.process.pid)
                io_gb = 0.0
                try:
                    cur_io = ps_proc.io_counters().read_bytes
                    if io_start is None:
                        io_start = cur_io
                    io_gb = max(0.0, (cur_io - io_start) / (1024 ** 3))
                except Exception:
                    pass

                vram_delta_gb = sum(
                    max(0.0, read_drm_vram_used_gb(g["drm_card"], is_igpu=g["is_igpu"]) - vram_start_map.get(g["index"], 0.0))
                    for g in all_gpus
                )
                rss_gb = ps_proc.memory_info().rss / (1024 ** 3)
                loaded_gb = min(target_gb, max(io_gb, vram_delta_gb, rss_gb))

                now = time.monotonic()
                dt = max(0.1, now - last_t)
                speed_mb = max(0.0, ((loaded_gb - last_loaded_gb) * 1024.0) / dt)
                last_loaded_gb = loaded_gb
                last_t = now

                calc_pct = min(88, max(5, int((loaded_gb / target_gb) * 86.0)))
                if calc_pct >= self._load_pct:
                    spd_txt = f" • {speed_mb:.0f} MB/s" if speed_mb >= 5.0 else ""
                    self._emit_load_progress(calc_pct, f"{glyphs[tick % 4]} {loaded_gb:.2f} / {target_gb:.2f} GB{spd_txt}")
            except Exception:
                pass

            try:
                if health_sess.get(health_url, timeout=1.0).status_code == 200:
                    self._mark_model_ready(b, target_gb, enable_slots=True)
                    return True
            except Exception:
                pass

            if self._log_ready_event.is_set() and (time.monotonic() - self._log_ready_at) >= 0.8:
                self._mark_model_ready(b, target_gb, enable_slots=True)
                return True

            time.sleep(0.25)

        msg = i18n.tr("logs.llama.load_timeout")
        self.server_log.emit(f"[!] {msg}")
        self.stop_server()
        self.server_ready.emit(False, msg)
        return False

    def _read_process_logs(self, proc: subprocess.Popen):
        recent_lines = []
        try:
            if not proc.stdout:
                return
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                recent_lines.append(line)
                if len(recent_lines) > 60:
                    recent_lines.pop(0)
                tag_p = "cortiq" if self.current_backend.startswith("cortiq") else "llama"
                self.server_log.emit(f"[{tag_p}] {line}")
                low = line.lower()
                if self._is_loading:
                    if "initializing, n_slots" in low or "n_ctx_slot" in low or "kv self size" in low:
                        self._emit_load_progress(92, i18n.tr("logs.llama.stage_kv_alloc"))
                    elif "loaded multimodal model" in low or "mmproj" in low:
                        self._emit_load_progress(90, i18n.tr("logs.llama.stage_mmproj"))
                    elif any(k in low for k in ("listening on", "listening at", "server is listening", "starting the main loop", "127.0.0.1:18080")):
                        self._emit_load_progress(98, i18n.tr("logs.llama.stage_api_open"))
                        self._log_ready_at = time.monotonic()
                        self._log_ready_event.set()
                if any(t in low for t in ("tool_calls", "<tool_call>", "function_call")):
                    self.set_tool_active(True, "tool")
        except Exception:
            pass
        finally:
            ret_code = None
            try:
                ret_code = proc.wait(timeout=2)
            except Exception:
                ret_code = proc.poll()

            if proc is self.process and not self._stopping:
                self._is_loaded = False
                self._is_loading = False
                self.slots_poller.set_active(False)
                self.process = None
                sig_info = ""
                if isinstance(ret_code, int) and ret_code < 0:
                    try:
                        sig_info = i18n.tr("logs.llama.signal_suffix", sig=signal.Signals(-ret_code).name)
                    except Exception:
                        pass
                eng_lbl = "cortiq" if self.current_backend.startswith("cortiq") else "llama-server"
                diag = diagnose_llama_error(recent_lines)
                if diag:
                    self.server_log.emit(i18n.tr("logs.llama.diag_prefix", diag=diag))
                self.server_log.emit(i18n.tr("logs.llama.proc_unexpected_exit", engine=eng_lbl, code=ret_code, sig=sig_info))
                self.state_changed.emit("idle")
                self.update_metrics(client_status=i18n.tr("logs.llama.client_idle"), model_name="", speed_tps=0.0, prompt_pct=0, ctx_used=0, ctx_total=0, phase="idle")
                stop_msg = diag or i18n.tr("logs.llama.proc_stopped_code", code=ret_code, sig=sig_info)
                self.server_stopped.emit(stop_msg)

    def stop_server(self):
        self._stopping = True
        self._is_loading = False
        self._log_ready_event.clear()
        self.slots_poller.set_active(False)
        if self.process and self.process.poll() is None:
            self.server_log.emit(i18n.tr("logs.llama.unloading"))
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
                self.process.wait(timeout=3)
            except Exception:
                try:
                    os.killpg(os.getpgid(self.process.pid), signal.SIGKILL)
                except Exception:
                    try:
                        self.process.kill()
                    except Exception:
                        pass
        self.process = None
        if ENGINE_PID_FILE.is_file():
            try:
                ENGINE_PID_FILE.unlink()
            except Exception:
                pass
        self._is_loaded = False
        self._load_pct = 0
        self.current_model_name = ""
        self.current_model_path = ""
        self.state_changed.emit("idle")
        self.update_metrics(
            speed_tps=0.0, prompt_pct=0, tokens=0, ctx_used=0, ctx_total=0,
            client_status=i18n.tr("logs.llama.client_waiting"), model_name="", backend="", phase="idle"
        )
        unloaded_msg = i18n.tr("logs.llama.unloaded")
        self.server_log.emit(f"[-] {unloaded_msg}")
        self.server_stopped.emit(unloaded_msg)

    @classmethod
    def drop_system_caches(cls, sudo_password: str) -> tuple:
        """Önce yetim kalmış motor süreçlerini temizler, ardından Linux RAM önbelleğini (drop_caches) boşaltır."""
        before_used = psutil.virtual_memory().used / (1024 ** 3)
        killed = cls.cleanup_orphan_processes(18080)
        if killed > 0:
            time.sleep(0.4)
        try:
            proc = subprocess.Popen(
                ["sudo", "-S", "-k", "/bin/sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            _, err = proc.communicate(input=sudo_password + "\n", timeout=15)
            if proc.returncode != 0:
                return False, i18n.tr("logs.llama.drop_auth_err", err=err.strip() or i18n.tr("logs.llama.drop_bad_pwd"))
            time.sleep(0.35)
            after_used = psutil.virtual_memory().used / (1024 ** 3)
            freed_gb = max(0.0, before_used - after_used)
            orphan_note = i18n.tr("logs.llama.drop_orphans", count=killed) if killed > 0 else ""
            return True, i18n.tr(
                "logs.llama.drop_ok",
                orphans=orphan_note,
                before=f"{before_used:.1f}",
                after=f"{after_used:.1f}",
                freed=f"{freed_gb:.2f}",
            )
        except Exception as e:
            return False, str(e)
