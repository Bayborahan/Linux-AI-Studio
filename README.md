# Linux AI Studio

A native **PyQt6** desktop workspace for Linux uniting all local AI workflows in one place: **Chat & Agent Terminal**, **Music Studio**, **Photo Studio**, **Video Studio**, **Models**, **Hugging Face Hub**, and a **Local API Server**.

> **100% Local & Private:** All language, music, image, and video models run locally on your hardware (**Vulkan**, **CUDA**, **CPU**, and **Cortiq `.cmf`**) with on-demand native C++/Rust engine installation.

---

## Key Features

### 1. Chat, Autonomous Agent Terminal & Local RAG
* **Multi-Engine & Reasoning Cards:** Supports `llama.cpp` (`llama-server`) and **Cortiq (`.cmf`)**, collapsible `<think>` reasoning cards, and live tok/s + TTFT telemetry.
* **Autonomous Linux Agent Terminal (`run_terminal`):** Native OpenAI Tool Calling for multi-turn bash execution with configurable permission modes (*Safe Autonomous*, *Full Access*, *Ask Every Command*) and inline terminal cards.
* **Interactive Workspace Artifacts:** Live **SVG preview & editor**, **AI & manual Paint sketch canvas**, runnable **Python code cards** (with matplotlib plot capture and 1-click missing-package installation), and **Studio Bridges** to Photo, Music, and Video studios.
* **Local RAG & Session Controls:** SQLite FTS5 document/folder search (PDF/code/text), drag-and-drop image & document attachments, chat forking, one-click context compaction, and `.md` export.

### 2. Music Studio (DAW-Style Generation, Separation & Mastering)
* **Multi-Engine Music Support:** **ACE-Step 1.5** (`acestep.cpp`), **YuE 2** (`yue2.cpp`), **HeartMuLa / MuLaCover** (`audio.cpp`), **LeVo 2** (`LeVo2.cpp`), **MiniMax Music 3** (`minimaxmusic.cpp`), and **Cortiq (`.cmf`)**.
* **4-Stem & 6-Stem Separation:** Expandable track drawer with phase-coherent **4-Stem** (*Vocals/Lead, Drums/Rhythm, Bass, Instruments/Synth*) or **6-Stem (Pro)** (*Vocals/Lead, Kick/Low Drums, Snare/Hats, Bass, Piano/Chords, Synth/Guitar/Air*) separation and disk caching.
* **Zero-Drift Live Multi-Stem Mixer:** PyQt6 `QAudioSink` + NumPy RAM mixer for real-time **Solo (`S`)**, **Mute (`M`)**, per-stem gain (0–150%), individual stem WAV export, Reference Audio routing, and **Bounce Mix** to library.
* **Zoomable MIDI & Piano Roll:** Powered by `yue-transcribe` / `SheetSage2` (with spectral polyphonic MIDI fallback), featuring a collision-free chord lane, `1x / 2x / 4x` zoom, and `.mid` / `.abc` export.
* **Studio Mastering, Trimming & Import:** Mastering presets, **Trim**, **Fade-In/Out**, **3-Band EQ**, **Stereo Width**, **Warm Reverb**, **-14 LUFS** loudness normalization, tempo control, WAV/MP3/OGG/FLAC export, and drag-and-drop local audio import.
* **Engine Calibration & Vocal Modes:** Model-aware prompt compilation, duration limits, vocal modes (*Auto, Instrumental, Wordless Vocal / Voice FX, Female, Male, Duet, Choir*), and a pass-through **Raw** mode.

### 3. Photo Studio
* **Multi-Reference (1–4 Images) & Face/Scene Transfer:** Role badges (`#1 · Base Scene`, `#2–#4 · Transfer`), automatic `--increase-ref-index` for `sd-cli`, and binary header DNA + metadata capability warnings per model.
* **Pro Canvas & Editing Tools:** Regional **Inpaint Mask Brush** (*Mask, Feather, Invert, Clear*), **Before / After Split Compare**, subtle/strong variations, **2x / ESRGAN Upscale**, 8 live filters + presets, PNG recipe restore, and direct send to Video Studio I2V.

### 4. Video Studio, Model Inspector, Hugging Face & Local API
* **Video Studio:** `stable-diffusion.cpp` Video (**Wan 2.1 / 2.2**, **HunyuanVideo**, **MiniMax-H3**) and native **ltx.cpp** (**LTX-Video / LTX-2**) with T2V/I2V and frame capture to Photo Studio.
* **Deep Model Inspector & Memory Estimator:** Reads binary headers from `.gguf`, `.cmf`, `.safetensors`, and `.onnx` to inspect architecture, capabilities (`MoE, MTP, YaRN, Vision, Audio, Thinking, Tools`), live Multi-GPU / iGPU+GTT / RAM estimates, and missing/incompatible companion files.
* **Hugging Face Hub & 6x Downloader:** Category/format isolated browsing, hardware-fit badges, rich README renderer with multi-language translation, and a 6-segment sequential-write download manager with pause/resume.
* **Hybrid Local API Gateway:** Auto-starting **OpenAI** (`/v1/chat/completions`, `/v1/models`) and **Ollama** (`/api/chat`, `/api/generate`, `/api/tags`) compatible local server with optional LAN exposure and API key auth.

---

## Supported Engines & Backends

| Domain / Engine | Backends | Purpose |
| :--- | :--- | :--- |
| **llama.cpp** (`llama-server`) | CPU, Vulkan, CUDA | Local LLM chat, tool/agent calling, and internal API |
| **stable-diffusion.cpp** (`sd-cli`) | CPU, Vulkan, CUDA | Image & video synthesis, multi-ref (`-r`), inpaint, upscale |
| **ltx.cpp** (`ltx-generate`) | CPU, Vulkan, CUDA | Native C++ LTX-Video / LTX-2 video generation |
| **Music Engines** (`ACE-Step, YuE 2, HeartMuLa, LeVo 2, MiniMax 3`) | CPU, Vulkan, CUDA | Music generation, cover/reference audio, score/chord/lyric analysis |
| **Cortiq CMF** (`cortiq`) | Vulkan (wgpu), CUDA, CPU | Single-file `.cmf` mmap multimodal models |

---

## Installation & Quick Start

### Run from Source
```bash
git clone https://github.com/Bayborahan/Linux-AI-Studio.git
cd Linux-AI-Studio
./run.sh
```

`./run.sh` automatically creates a Python `venv` and installs `requirements.txt` on first launch. Install only the native engines you need via the **Engine Setup Wizard** or **Settings → Engine Management**.

### System Packages (.deb / .rpm) & Desktop Launcher
* Pre-built Debian/Ubuntu (`.deb`) and Fedora/openSUSE/RHEL (`.rpm`) packages are published via [GitHub Releases](https://github.com/Bayborahan/Linux-AI-Studio/releases) (`.github/workflows/package.yml`).
* To install a desktop menu icon for a source checkout:

```bash
./packaging/install_local_shortcut.sh
```

---

## Tips & Shortcuts

* **Multi-Reference Photo Prompts:** Put the pose/body/framing anchor in `#1 · Base Scene` and the face/clothing/style source in `#2 · Transfer`, then reference `image 1` and `image 2` explicitly in your prompt.
* **Music Player Shortcuts:** `Space` (Play / Pause), `←` / `→` (±5s seek), `M` (Mute), `L` (Single-track loop), and `Shift + Drag` on the waveform (A–B loop).
* **Multi-GPU / APU Systems:** Assign separate primary and secondary GPUs (or CPU) independently for LLM, Photo, Video, and Music in **Settings → Hardware Allocation**.

---

## License

Licensed under the [MIT License](LICENSE).
