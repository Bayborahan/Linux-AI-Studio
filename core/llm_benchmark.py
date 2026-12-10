"""
Linux AI Studio — Tek Tıkla Yerel LLM Hız Benchmark'ı (TTFT, pp tok/s, tg tok/s, VRAM)
Yüklü dil modeline standart bir test istemi göndererek gerçek Prompt Processing (pp),
Token Generation (tg), ilk token gecikmesi (TTFT) ve VRAM/RAM kullanımını ölçer;
sonuçları model bazında kaydederek Modeller sekmesinde rozet olarak gösterir.
"""
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Dict, Optional

import psutil
import requests
from PyQt6.QtCore import QThread, pyqtSignal

from core.hardware_detector import read_drm_vram_used_gb


_BENCH_PROMPT = (
    "Explain in clear, structured steps how GPU memory bandwidth, quantization (Q4_K_M vs Q8_0), "
    "and KV-cache compression affect local LLM inference speed on Linux workstations."
)


def _default_benchmark_path() -> Path:
    cfg = Path.home() / ".config" / "linux_ai_studio"
    try:
        cfg.mkdir(parents=True, exist_ok=True)
        probe = cfg / ".bench_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return cfg / "llm_benchmarks.json"
    except OSError:
        return Path(tempfile.gettempdir()) / "linux_ai_studio_llm_benchmarks.json"


class BenchmarkStore:
    """Model bazlı hız benchmark sonuçlarını saklar."""

    def __init__(self, store_path: Optional[str] = None):
        self.store_path = Path(store_path) if store_path else _default_benchmark_path()
        self._data: Dict[str, Dict] = {}
        self.load()

    def load(self) -> Dict[str, Dict]:
        try:
            if self.store_path.is_file():
                raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = raw
                    return dict(self._data)
        except Exception:
            pass
        self._data = {}
        return {}

    def save(self) -> bool:
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.store_path))
            return True
        except OSError:
            return False

    @staticmethod
    def _key_for(model_path: str, model_name: str = "") -> str:
        if model_path:
            return os.path.basename(model_path)
        return (model_name or "unknown").strip()

    def put(self, record: Dict) -> None:
        key = self._key_for(record.get("model_path", ""), record.get("model_name", ""))
        self._data[key] = dict(record)
        self.save()

    def get(self, model_path: str = "", model_name: str = "") -> Optional[Dict]:
        key = self._key_for(model_path, model_name)
        return dict(self._data[key]) if key in self._data else None

    def all_records(self) -> Dict[str, Dict]:
        return dict(self._data)


def run_llm_benchmark(
    gateway_url: str,
    api_key: str = "",
    model_name: str = "local-model",
    model_path: str = "",
    backend: str = "",
    max_tokens: int = 96,
    timeout: int = 60,
    store: Optional[BenchmarkStore] = None,
) -> Dict:
    """
    Canlı LLM uç noktasına streaming istek atarak TTFT, pp tok/s ve tg tok/s ölçer.
    """
    url = gateway_url.rstrip("/") + "/v1/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model_name or "local-model",
        "stream": True,
        "temperature": 0.2,
        "max_tokens": max(16, int(max_tokens or 96)),
        "messages": [
            {"role": "system", "content": "You are a concise technical benchmark assistant."},
            {"role": "user", "content": _BENCH_PROMPT},
        ],
    }

    t0 = time.monotonic()
    t_first = None
    chunks_text = []
    chunk_count = 0
    llama_timings = {}
    usage = {}

    try:
        sess = requests.Session()
        sess.trust_env = False
        resp = sess.post(url, headers=headers, json=payload, stream=True, timeout=timeout)
        if resp.status_code != 200:
            return {
                "ok": False,
                "error": f"HTTP {resp.status_code}: {(resp.text or '')[:200]}",
            }

        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            line = raw_line.strip()
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                obj = json.loads(line)
            except Exception:
                continue

            if isinstance(obj.get("timings"), dict):
                llama_timings = obj["timings"]
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]

            choices = obj.get("choices") or []
            if choices:
                delta = choices[0].get("delta") or {}
                tok_txt = delta.get("content") or delta.get("reasoning_content") or ""
                if tok_txt:
                    if t_first is None:
                        t_first = time.monotonic()
                    chunks_text.append(tok_txt)
                    chunk_count += 1
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    t_end = time.monotonic()
    total_s = max(0.001, t_end - t0)
    ttft_s = max(0.001, (t_first - t0) if t_first is not None else total_s)
    gen_s = max(0.001, (t_end - t_first) if t_first is not None else total_s)

    full_text = "".join(chunks_text)
    prompt_tokens = int(
        llama_timings.get("prompt_n")
        or usage.get("prompt_tokens")
        or max(24, len(_BENCH_PROMPT.split()) * 1.35)
    )
    output_tokens = int(
        llama_timings.get("predicted_n")
        or usage.get("completion_tokens")
        or max(chunk_count, int(len(full_text) / 4.0), 1)
    )

    pp_tps = float(llama_timings.get("prompt_per_second") or (prompt_tokens / ttft_s))
    tg_tps = float(llama_timings.get("predicted_per_second") or (output_tokens / gen_s))

    vram_gb = 0.0
    try:
        vram_gb = round(float(read_drm_vram_used_gb() or 0.0), 2)
    except Exception:
        pass
    ram_gb = round(psutil.virtual_memory().used / (1024 ** 3), 2)

    rec = {
        "ok": True,
        "model_name": model_name or os.path.basename(model_path),
        "model_path": model_path,
        "backend": backend or "LOCAL",
        "ttft_ms": int(round(ttft_s * 1000.0)),
        "pp_tps": round(pp_tps, 1),
        "tg_tps": round(tg_tps, 1),
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "total_sec": round(total_s, 2),
        "vram_gb": vram_gb,
        "ram_gb": ram_gb,
        "timestamp": int(time.time()),
    }
    if store is not None:
        store.put(rec)
    return rec


class LLMBenchmarkWorker(QThread):
    finished_benchmark = pyqtSignal(dict)

    def __init__(
        self,
        gateway_url: str,
        api_key: str = "",
        model_name: str = "local-model",
        model_path: str = "",
        backend: str = "",
        store: Optional[BenchmarkStore] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.gateway_url = gateway_url
        self.api_key = api_key
        self.model_name = model_name
        self.model_path = model_path
        self.backend = backend
        self.store = store or BenchmarkStore()

    def run(self):
        res = run_llm_benchmark(
            gateway_url=self.gateway_url,
            api_key=self.api_key,
            model_name=self.model_name,
            model_path=self.model_path,
            backend=self.backend,
            store=self.store,
        )
        self.finished_benchmark.emit(res)
