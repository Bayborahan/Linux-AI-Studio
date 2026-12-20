import os
import re
import json
from pathlib import Path
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.music.audio_utils import (
    WAVEFORM_BARS,
    get_music_output_dir,
    extract_waveform_and_duration
)

ENGINE_SPEC_META = {
    "ace_music": {"label": "ACE Music V1 Flash", "max_sec": 600, "min_vram_gb": 8, "default_steps": 30, "dur_presets": [30, 60, 120, 180, 240, 300, 360, 480, 600]},
    "ace_step": {"label": "ACE-Step 1.5", "max_sec": 600, "min_vram_gb": 6, "default_steps": 8, "dur_presets": [30, 60, 120, 180, 240, 300, 360, 480, 600]},
    "yue2": {"label": "YuE 2", "max_sec": 420, "min_vram_gb": 8, "default_steps": 32, "dur_presets": [30, 60, 120, 180, 240, 300, 360, 420]},
    "levo2": {"label": "LeVo 2", "max_sec": 270, "min_vram_gb": 8, "default_steps": 20, "dur_presets": [30, 60, 120, 180, 240, 270]},
    "heartmula": {"label": "HeartMuLa / audio.cpp", "max_sec": 600, "min_vram_gb": 6, "default_steps": 10, "dur_presets": [30, 60, 120, 180, 240, 300, 420, 600]},
    "minimax_music": {"label": "MiniMax Music 3", "max_sec": 360, "min_vram_gb": 8, "default_steps": 30, "dur_presets": [30, 60, 120, 180, 240, 300, 360]},
    "cortiq": {"label": "Cortiq CMF", "max_sec": 300, "min_vram_gb": 6, "default_steps": 16, "dur_presets": [30, 60, 120, 180, 240, 300]},
}

MUSIC_LIBRARY_DB = Path(os.path.expanduser("~/.config/linux_ai_studio/music_library.json"))

_LORA_KEYS = ("lora", "lycoris", "dora", "adapter")
_CODEC_KEYS = (
    "vae", "dcae", "codec", "vocoder", "decoder", "xcodec", "encodec", "mimi", "dac",
    "bigvgan", "hifigan", "heartcodec", "detokenizer", "soundstream", "wavtokenizer",
    "mp3-codec", "neural-codec", "audio_tok", "flow_", "-flow-", "rvq_depth"
)
_ENC_KEYS = (
    "embedding", "embed", "text-encoder", "text_encoder", "qwen3-emb", "qwen_emb",
    "t5", "umt5", "clip", "clap", "muq", "hubert", "wav2vec", "wavlm",
    "roberta", "bert", "whisper", "mmproj", "tokenizer", "bpe", "spiece", "mert", "sheetsage", "transcrib", "condition_encoder"
)
_LM_KEYS = (
    "-lm-", "_lm_", "-lm.", "_lm.", "5hz-lm", "planner", "plan", "cantor",
    "stage1", "stage_1", "stage-1", "s1-", "s1_", "lyrics", "understand", "llm", "language_model"
)


def inspect_music_bundle(bundle: dict) -> dict:
    """
    Müzik model klasöründeki dosyaları kesin rollerine ayırır:
    main_files (Ana Quantlar), lm_files (Beste LLM Quantları), codec_files (VAE/Codec),
    encoder_files (Text Encoder), lora_files (LoRA/Adapter).
    """
    files = list(bundle.get("files") or [])
    fam_id = str(bundle.get("family_id") or "").lower()

    if bundle.get("format") == "CMF" or fam_id == "cortiq_cmf":
        eng_key = "cortiq"
    elif fam_id in ("ace_music", "ace_step", "yue2", "levo2", "heartmula", "minimax_music"):
        eng_key = fam_id
    else:
        low_name = (bundle.get("name", "") + " " + bundle.get("path", "")).lower()
        if any(k in low_name for k in ("ace-music", "acemusic", "ace_music", "v1-flash", "v1_flash")):
            eng_key = "ace_music"
        elif "ace" in low_name:
            eng_key = "ace_step"
        elif "yue" in low_name:
            eng_key = "yue2"
        elif "levo" in low_name:
            eng_key = "levo2"
        elif "minimax" in low_name:
            eng_key = "minimax_music"
        else:
            eng_key = "heartmula"

    main_files, lm_files, codec_files, encoder_files, lora_files = [], [], [], [], []

    for fi in files:
        rk = fi.get("role_key", "")
        low = fi.get("filename", "").lower()
        parent_low = Path(fi.get("path", "")).parent.name.lower()
        if rk == "config" or low.endswith((".json", ".txt", ".model", ".tiktoken")):
            continue

        if rk == "lora" or any(k in low for k in _LORA_KEYS) or parent_low in ("lora", "loras", "adapters"):
            lora_files.append(fi)
        elif any(k in low for k in _ENC_KEYS) or rk in ("t5", "clip_l", "clip_g", "vlm_encoder", "clip_vision") or parent_low.startswith(("text_encoder", "clip", "t5")):
            encoder_files.append(fi)
        elif rk in ("audio_codec", "vae") or any(k in low for k in _CODEC_KEYS) or parent_low in ("vae", "codec", "vocoder", "audio_vae"):
            codec_files.append(fi)
        elif rk == "music_lm" or any(k in low for k in _LM_KEYS) or re.search(r"(?:^|[-_])lm(?:[-_.]|$)", low):
            lm_files.append(fi)
        else:
            main_files.append(fi)

    # ASLA Audio Codec / Text Encoder / LoRA dosyasını sahte ana müzik modeli yapma!
    for lst in (main_files, lm_files, codec_files, encoder_files, lora_files):
        lst.sort(key=lambda x: (0 if x.get("compatible", True) else 1, int(x.get("size_bytes") or 0), x.get("filename", "").lower()))

    has_main = bool(main_files or (lm_files and eng_key in ("yue2", "heartmula", "levo2")))
    spec = ENGINE_SPEC_META.get(eng_key, ENGINE_SPEC_META["ace_step"])
    missing = bundle.get("missing_components") or []
    def _codec_priority_key(f: dict):
        fn = str(f.get("filename") or "").lower()
        score = 0 if f.get("compatible", True) else 100
        if "v2" in fn: score -= 30
        if "vae-rs" in fn or "vae_rs" in fn: score -= 20
        if "bf16" in fn or "f32" in fn: score -= 10
        if "q8" in fn: score -= 4
        return (score, fn)

    codec_files.sort(key=_codec_priority_key)

    return {
        "engine_key": eng_key,
        "engine_label": spec["label"],
        "bundle_name": bundle.get("name", "Model"),
        "folder_path": bundle.get("folder_path", ""),
        "has_main_model": has_main,
        "is_companion_pack": bool(bundle.get("is_companion_pack", not has_main)),
        "companion_pack_label": bundle.get("companion_pack_label", ""),
        "main_files": main_files,
        "lm_files": lm_files,
        "codec_files": codec_files,
        "encoder_files": encoder_files,
        "lora_files": lora_files,
        "max_sec": spec["max_sec"],
        "dur_presets": list(spec.get("dur_presets") or [30, 60, 120, 180, 240]),
        "min_vram_gb": spec["min_vram_gb"],
        "default_steps": spec["default_steps"],
        "is_ready": has_main and len(missing) == 0,
        "missing_count": len(missing) + (0 if has_main else 1),
        "bundle_raw": bundle,
    }


class MusicLibraryStore:
    """Üretilen tüm müzik parçalarını (240-çubuk waveform, prompt, lyrics, seed, BPM, key, süre, favori) saklar."""
    def __init__(self):
        self.path = MUSIC_LIBRARY_DB
        self.tracks = []
        self.load()

    def load(self):
        self.tracks = []
        dirty = False
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for t in data:
                        if isinstance(t, dict) and os.path.isfile(t.get("path", "")):
                            if len(t.get("peaks") or []) < 200:
                                peaks, dur = extract_waveform_and_duration(t["path"], num_bars=WAVEFORM_BARS)
                                t["peaks"] = peaks
                                if dur > 0:
                                    t["duration_sec"] = dur
                                dirty = True
                            self.tracks.append(t)
            except Exception:
                self.tracks = []

        known = {os.path.abspath(t["path"]) for t in self.tracks if t.get("path")}
        out_dir = get_music_output_dir()
        for fp in sorted(out_dir.glob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
            if fp.is_file() and fp.suffix.lower() in (".wav", ".mp3", ".ogg", ".flac"):
                ap = os.path.abspath(str(fp))
                if ap not in known:
                    peaks, dur = extract_waveform_and_duration(ap, num_bars=WAVEFORM_BARS)
                    self.tracks.append({
                        "id": f"trk_{int(fp.stat().st_mtime * 1000)}",
                        "title": fp.stem,
                        "path": ap,
                        "prompt": "",
                        "lyrics": "",
                        "engine": "local",
                        "model_name": fp.stem,
                        "duration_sec": dur,
                        "gen_elapsed_sec": 0.0,
                        "bpm": 0,
                        "musical_key": "Auto",
                        "seed": -1,
                        "steps": 8,
                        "vocal_mode": "auto",
                        "favorite": False,
                        "created": int(fp.stat().st_mtime),
                        "peaks": peaks,
                    })
                    known.add(ap)
                    dirty = True
        self.tracks.sort(key=lambda x: int(x.get("created", 0)), reverse=True)
        if dirty:
            self.save()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.tracks, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    def add_track(self, rec: dict):
        self.tracks.insert(0, rec)
        self.save()

    def toggle_favorite(self, track_id: str) -> bool:
        for t in self.tracks:
            if t.get("id") == track_id:
                t["favorite"] = not bool(t.get("favorite", False))
                self.save()
                return t["favorite"]
        return False

    def rename_track(self, track_id: str, new_title: str):
        for t in self.tracks:
            if t.get("id") == track_id:
                t["title"] = new_title.strip()
                self.save()
                return

    def remove_track(self, track_id: str, delete_file: bool = False):
        target = None
        for i, t in enumerate(self.tracks):
            if t.get("id") == track_id:
                target = self.tracks.pop(i)
                break
        if target and delete_file and target.get("path") and os.path.isfile(target["path"]):
            try:
                os.remove(target["path"])
            except Exception:
                pass
        self.save()


class MusicAIPromptWorker(QThread):
    result_ready = pyqtSignal(str, str, str)

    def __init__(self, port: int, api_key: str, mode: str, seed_text: str, vocal_mode: str, target_engine: str = "ace_step", parent=None):
        super().__init__(parent)
        self.port = port
        self.api_key = api_key
        self.mode = mode
        self.seed_text = seed_text
        self.vocal_mode = vocal_mode
        self.target_engine = target_engine

    def run(self):
        url = "http:" + f"//127.0.0.1:{self.port}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

        if self.mode == "prompt":
            eng_rules = {
                "heartmula": "Output ONLY lowercase comma-separated tags with no spaces after commas (e.g. psytrance,142bpm,rolling sub bass,acid 303,fm synth,hypnotic,instrumental). Max 14 tags, no sentences.",
                "levo2": "Output ONLY concise comma-separated English style tags for genre, mood, instruments, vocal timbre, and tempo ending with 'the bpm is <BPM>'. No prose sentences.",
                "yue2": "Output a rich, natural English production prompt covering genre, BPM, key/mood, specific instruments, rhythm groove, and dynamic arrangement progression.",
                "minimax_music": "Output a cohesive English MiniMax Music 3 style caption in 3 brief parts: (1) Genre, BPM, Key & Mood; (2) Lead Instruments or Vocal Timbre; (3) Section-by-section Arrangement progression from Intro to Outro.",
                "ace_music": "Output a rich English ACE Music V1 Flash caption specifying genre, BPM, key, vocal timbre (or instrumental), core instruments, mood, and mix/production clarity.",
                "ace_step": "Output a vivid, multi-dimensional English music caption covering genre, BPM, key, core instruments, synth/drum timbre, mood, and production texture.",
            }
            rule = eng_rules.get(self.target_engine, eng_rules["ace_step"])
            sys_p = f"You are an expert music producer adapting prompts for the local AI music engine '{self.target_engine}'. {rule} Never include quotes, explanations, or negative words like 'no rap'."
            u_p = f"Source prompt / idea: {self.seed_text or 'atmospheric dark techno and trance with cinematic pads'}. Vocal preference: {self.vocal_mode}."
        else:
            sys_p = (
                "You are a professional songwriter. Write structured song lyrics using section tags "
                "([Intro], [Verse], [Chorus], [Bridge], [Outro]) matching the user's mood and language. "
                "Output ONLY the tagged lyrics without explanations."
            )
            u_p = f"Song mood / style: {self.seed_text or 'night sky over mountains, cosmic journey'}."

        payload = {
            "model": "local",
            "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": u_p}],
            "temperature": 0.8,
            "max_tokens": 700,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            sess = requests.Session()
            sess.trust_env = False
            r = sess.post(url, headers=headers, json=payload, timeout=90)
            if r.status_code != 200:
                self.result_ready.emit(self.mode, "", f"LLM HTTP {r.status_code}")
                return
            data = r.json()
            txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL).strip()
            self.result_ready.emit(self.mode, txt, "")
        except Exception as e:
            self.result_ready.emit(self.mode, "", str(e))
