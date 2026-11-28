import os
import json
from pathlib import Path

MODEL_CONFIGS_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/model_configs.json"))

DEFAULT_LLM_PARAMS = {
    # 1) Bellek & Motor
    "ctx_size": 8192,
    "gpu_layers": 99,
    "ram_spillover": True,
    "offload_kv": True,             # False -> -nkvo (KV Cache Sistem RAM'de)
    "vram_headroom_mb": 1024,
    "cpu_moe": False,               # -ot .ffn_.*_exps.=CPU
    "flash_attn": "on",             # on, auto, off
    "cache_type_k": "f16",          # f16, bf16, q8_0, q5_1, q5_0, q4_1, q4_0, iq4_nl
    "cache_type_v": "f16",
    "batch_size": 2048,
    "ubatch_size": 512,
    "threads": 0,                   # -t (0 = Otomatik)
    "threads_batch": 0,             # -tb (0 = Otomatik)
    "cpu_poll": -1,                 # --poll (-1 = Oto: GPU=0, CPU=50)
    "parallel_slots": 1,            # -np
    "use_mmap": True,
    "mlock": False,
    "context_shift": False,         # --context-shift / --no-context-shift (SWA/hibrit modellerde kapalı)
    "cont_batching": True,          # -cb
    "prompt_cache": False,          # --cache-reuse 256 (SWA/loop KV bozulmasını önler)
    # 2) MTP, Draft & Düşünce (Reasoning)
    "enable_mtp": False,            # MTP destekli modellerde otomatik True gelir
    "mtp_draft_max": 3,             # --spec-draft-n-max
    "enable_draft": False,          # Harici draft model (-md)
    "draft_model_path": "",
    "draft_max": 4,
    "reasoning_mode": "auto",       # auto, on, off (chat_template_kwargs.enable_thinking)
    "reasoning_effort": "default",  # default, off, low, medium, high, custom
    "reasoning_budget": 4096,       # custom için token bütçesi
    # 3) Örnekleme (Canlı Değiştirilebilir)
    "sampler_preset": "custom",
    "temperature": 0.7,
    "top_p": 0.95,
    "top_k": 40,
    "min_p": 0.05,
    "repeat_penalty": 1.0,
    "repeat_last_n": 64,
    "presence_penalty": 0.0,
    "frequency_penalty": 0.0,
    "dry_multiplier": 0.0,
    "dry_base": 1.75,
    "xtc_probability": 0.0,
    "xtc_threshold": 0.10,
    "dynatemp_range": 0.0,
    "typical_p": 1.0,
    "mirostat": 0,                  # 0, 1, 2
    "seed": -1,
    "max_tokens": 0,                # 0 = Sınırsız
    # 4) Gelişmiş & İstem
    "rope_scaling": "none",         # none, linear, yarn
    "rope_freq_base": 0.0,
    "rope_freq_scale": 0.0,
    "yarn_ext_factor": -1.0,
    "chat_template": "auto",        # auto, chatml, llama3, deepseek, deepseek3, qwen2, gemma, mistral-v3, command-r
    "mmproj_path": "",
    "system_prompt": "",
    "extra_args": ""
}


class ModelConfigStore:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        self.path = MODEL_CONFIGS_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = {
            "selected_llm": "",
            "models": {},
            "media_models": {},
            "last_selected": {}
        }
        self.load()

    def load(self):
        if self.path.is_file():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.data["selected_llm"] = saved.get("selected_llm", "")
                    self.data["models"] = saved.get("models", {}) if isinstance(saved.get("models"), dict) else {}
                    self.data["media_models"] = saved.get("media_models", {}) if isinstance(saved.get("media_models"), dict) else {}
                    self.data["last_selected"] = saved.get("last_selected", {}) if isinstance(saved.get("last_selected"), dict) else {}
            except Exception as e:
                print(f"[!] Model ayarları okunamadı: {e}")

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, self.path)
        except Exception as e:
            print(f"[!] Model ayarları kaydedilemedi: {e}")

    @staticmethod
    def _norm_key(model_path: str) -> str:
        if not model_path:
            return ""
        try:
            return os.path.abspath(model_path)
        except Exception:
            return model_path

    def get_selected_llm(self) -> str:
        return self.data.get("selected_llm", "")

    def set_selected_llm(self, model_path: str):
        self.data["selected_llm"] = self._norm_key(model_path)
        self.save()

    def get_last_selected(self, category: str) -> str:
        return self.data.get("last_selected", {}).get(category, "")

    def set_last_selected(self, category: str, model_path: str):
        self.data.setdefault("last_selected", {})[category] = self._norm_key(model_path)
        self.save()

    @staticmethod
    def build_metadata_defaults(model_meta: dict = None) -> dict:
        cfg = dict(DEFAULT_LLM_PARAMS)
        if model_meta:
            mc = int(model_meta.get("context_window") or 0)
            if mc > 0:
                cfg["ctx_size"] = mc
            bc = int(model_meta.get("block_count") or 0)
            if bc > 0:
                cfg["gpu_layers"] = bc + 1
            if model_meta.get("mmproj_path"):
                cfg["mmproj_path"] = model_meta["mmproj_path"]
            rs = str(model_meta.get("rope_scaling_type") or "").lower()
            if rs in ("linear", "yarn"):
                cfg["rope_scaling"] = rs
            caps = model_meta.get("capabilities") or {}
            if int(model_meta.get("mtp_layers") or 0) > 0:
                cfg["enable_mtp"] = True
            if caps.get("thinking"):
                cfg["reasoning_effort"] = "medium"
            rec = model_meta.get("recommended_sampling") or {}
            if rec:
                if "temp" in rec: cfg["temperature"] = float(rec["temp"])
                if "top_p" in rec: cfg["top_p"] = float(rec["top_p"])
                if "min_p" in rec: cfg["min_p"] = float(rec["min_p"])
                if "top_k" in rec: cfg["top_k"] = int(rec["top_k"])
        return cfg

    def _lookup_saved(self, bucket: dict, model_path: str) -> dict:
        if not model_path or not isinstance(bucket, dict):
            return {}
        norm = self._norm_key(model_path)
        if norm in bucket and isinstance(bucket[norm], dict):
            return bucket[norm]
        if model_path in bucket and isinstance(bucket[model_path], dict):
            return bucket[model_path]
        target_name = os.path.basename(norm)
        if target_name:
            for k, v in bucket.items():
                if os.path.basename(k) == target_name and isinstance(v, dict):
                    return v
        return {}

    def get_model_config(self, model_path: str, model_meta: dict = None) -> dict:
        cfg = self.build_metadata_defaults(model_meta)
        saved = self._lookup_saved(self.data.get("models", {}), model_path)
        if saved:
            clean_saved = {k: v for k, v in saved.items() if k != "backend"}
            cfg.update(clean_saved)
        return cfg

    def save_model_config(self, model_path: str, cfg: dict):
        if not model_path:
            return
        norm = self._norm_key(model_path)
        clean_cfg = {k: v for k, v in cfg.items() if k != "backend"}
        self.data.setdefault("models", {})[norm] = clean_cfg
        self.save()

    def get_media_config(self, category: str, model_path: str, defaults: dict = None) -> dict:
        cfg = dict(defaults or {})
        bucket = self.data.get("media_models", {}).get(category, {})
        saved = self._lookup_saved(bucket, model_path)
        if saved:
            cfg.update(saved)
        return cfg

    def save_media_config(self, category: str, model_path: str, cfg: dict):
        if not model_path:
            return
        norm = self._norm_key(model_path)
        self.data.setdefault("media_models", {}).setdefault(category, {})[norm] = dict(cfg)
        self.save()

    def remove_model_entries(self, target_path: str, is_dir: bool = False):
        """Diskten silinen bir model dosyasına veya klasörüne ait kayıtlı ayar ve son seçim izlerini temizler."""
        if not target_path:
            return
        try:
            norm_t = os.path.normpath(os.path.realpath(target_path))
        except Exception:
            norm_t = os.path.normpath(target_path)

        def _matches(p: str) -> bool:
            if not p or not isinstance(p, str):
                return False
            try:
                np = os.path.normpath(os.path.realpath(p))
            except Exception:
                np = os.path.normpath(p)
            if np == norm_t:
                return True
            if is_dir and np.startswith(norm_t + os.sep):
                return True
            return False

        changed = False
        for k, v in list(self.data.items()):
            if isinstance(v, str) and _matches(v):
                self.data[k] = ""
                changed = True
            elif isinstance(v, dict):
                for sub_k, sub_v in list(v.items()):
                    if _matches(sub_k) or (isinstance(sub_v, str) and _matches(sub_v)):
                        if isinstance(sub_v, str) and _matches(sub_v):
                            v[sub_k] = ""
                        else:
                            v.pop(sub_k, None)
                        changed = True
                    elif isinstance(sub_v, dict):
                        for mk in list(sub_v.keys()):
                            if _matches(mk):
                                sub_v.pop(mk, None)
                                changed = True
        if changed:
            self.save()
