<div align="center">
  <img src="assets/icons/app_logo.svg" alt="Linux AI Studio" width="96" height="96" />
  <h1>Linux AI Studio</h1>
  <p><strong>Native Local AI Desktop Workspace for Linux — LLM, Music, Photo, Video &amp; OpenAI/Ollama API Gateway</strong></p>
  <p>
    <a href="README.md"><strong>English</strong></a> ·
    <a href="README.tr.md">Türkçe</a>
  </p>
</div>

---

**Linux AI Studio** is a lightweight, native PyQt6 desktop studio that unifies local C++ and Rust AI inference engines into a single privacy-first Linux application. Designed for multi-GPU, APU/iGPU (UMA/GTT), and CPU setups, it runs models completely offline with full hardware routing and zero cloud lock-in.

## Key Features

### 1. Chat Studio &amp; Autonomous Agent Terminal
* **Local LLM Inference:** Powered by `llama.cpp` (GGUF) and `Cortiq` (CMF) with live token speed (`t/s`), TTFT, prompt processing %, and VRAM/RAM telemetry.
* **Autonomous Linux Agent Terminal:** Native OpenAI tool calling (`run_terminal`) lets the model execute bash commands, read outputs, and iterate with configurable safety modes (*Safe Autonomous*, *Full Control*, or *Ask Every Command*).
* **Interactive Artifacts:** Live SVG preview &amp; export, runnable Python code cards (with matplotlib plot capture), and an interactive AI-driven Paint/Sketch canvas.
* **Local RAG:** Built-in SQLite FTS5 indexing for local folders, codebases, Markdown, and PDFs.

### 2. Music Studio
* **5 Native Music Engines:** `ACE-Step 1.5` (`acestep.cpp`), `YuE 2` (`yue2.cpp`), `MiniMax Music 3` (`minimaxmusic.cpp`), `LeVo 2` (`LeVo2.cpp`), and `HeartMuLa / MuLaCover` (`audio.cpp`), plus `Cortiq CMF`.
* **DAW-Grade Workflow:** Interactive 240-bar waveform player with A-B loop, vocal mode presets, lyrics tag builder, audio-to-prompt/MIDI analyzer, and WAV/MP3/OGG/FLAC export with loudness normalization.

### 3. Photo Studio
* **Multi-Architecture Diffusion:** Runs `FLUX.1`, `FLUX-3 Klein`, `Qwen-Image 2.1`, `Z-Image`, `SD 3.5`, and `SDXL` via `stable-diffusion.cpp` and `Cortiq CMF`.
* **Canvas Editing &amp; Filters:** Zoomable interactive canvas, **Inpaint Mask Brush**, Subtle Retouch / Restoration / Multi-Ref mixing (1–4 images), 2x Upscaling, live step previews, and 8 real-time post-processing filters.

### 4. Video Studio
* **Local Video Synthesis:** Supports `Wan 2.1 / 2.2`, `LTX-2.3`, `HunyuanVideo 1.5`, and `MiniMax-H3` across T2V, I2V, FLF2V (first+last frame), and S2V modes via `sd.cpp Video`, `ltx.cpp`, and `Cortiq`.
* **Integrated Player &amp; Bridge:** Built-in video playback, frame capture to PNG/Photo Studio/I2V, and MP4/WebM/WebP/GIF export.

### 5. Models, Hugging Face Hub &amp; API Server
* **Smart Model Inspector:** Reads GGUF, CMF, SafeTensors, and ONNX binary headers for exact parameter counts, KV-cache cost, MoE/MTP/YaRN/Vision capabilities, missing companion detection, and safe disk deletion.
* **Hugging Face Browser:** Multi-segment 6x parallel downloader with pause/resume, model card viewer with built-in multi-language README translation, and **automatic engine installation** when a newly downloaded model needs an uninstalled engine.
* **Auto-Active Hybrid API Server:** Exposes both **OpenAI** (`/v1/chat/completions`, `/v1/models`) and **Ollama** (`/api/chat`, `/api/generate`, `/api/tags`) endpoints on localhost or LAN, minimizing cleanly to the system tray.

---

## Lightweight Packaging &amp; On-Demand Engines

To keep `.deb` and `.rpm` installers small (~3–5 MB) and compatible with every GPU architecture, compiled C++/Rust binaries in `engines/` are **not bundled** inside the installer packages.

* **First-Run Setup Wizard:** On first launch, a setup wizard detects your GPU/backends (Vulkan, CUDA, CPU) and lets you pick which engines to install.
* **Auto-Install on Model Download:** Whenever you download a model from the built-in Hugging Face Hub whose engine is missing, Linux AI Studio automatically installs the required engine.
* **Manual Management:** Install, update, or check upstream GitHub versions anytime under **Settings → Engine Management**.
* System installs (`/opt/linux-ai-studio`) store user virtual environments and downloaded engines cleanly in `~/.local/share/linux-ai-studio/`.

---

## Installation

### Option 1: Debian / Ubuntu (`.deb`)
Download the latest `.deb` from the Releases page:
```bash
sudo apt install ./linux-ai-studio_*_amd64.deb
linux-ai-studio
```

### Option 2: Fedora / openSUSE / RHEL (`.rpm`)
Download the latest `.rpm` from the Releases page:
```bash
sudo dnf install ./linux-ai-studio-*.x86_64.rpm
linux-ai-studio
```

### Option 3: Run from Source
```bash
git clone https://github.com/<your-username>/linux-ai-studio.git
cd linux-ai-studio
./run.sh
```

To add a desktop launcher shortcut when running from source:
```bash
./packaging/install_local_shortcut.sh
```

### Optional System Packages
* **Audio/Video export &amp; frame capture:** `ffmpeg`
* **PDF attachment &amp; RAG support:** `poppler-utils` (`pdftotext`)
* **Building C++ engines from source (fallback):** `cmake`, `g++`, `glslc`, `libvulkan-dev`

---

## Hardware Support
* **AMD (RDNA2/RDNA3 dGPU &amp; Ryzen APU/iGPU):** Full Vulkan support with automatic UMA/GTT shared memory detection and live `/sys/class/drm` VRAM monitoring.
* **NVIDIA:** Vulkan and CUDA backend selection per studio.
* **Intel &amp; CPU-only:** Vulkan (iGPU/Arc) and optimized CPU fallback with automatic VRAM-to-RAM hybrid spillover.

## License
MIT License
