<div align="center">

<img src="assets/icons/app_logo.svg" width="88" height="88" alt="Linux AI Studio Logo" />

# Linux AI Studio

**All-in-One Native Local AI Desktop Workspace for Linux**
*Chat & Autonomous Agent • Music Studio • Photo Studio • Video Studio • Model Inspector • Hugging Face Hub • Local API Server*

[![English](https://img.shields.io/badge/Lang-English-2563eb?style=for-the-badge)](README.md)
[![Türkçe](https://img.shields.io/badge/Dil-T%C3%BCrk%C3%A7e-0ea5e9?style=for-the-badge)](README.tr.md)

[![CI & Packaging](https://github.com/Bayborahan/Linux-AI-Studio/actions/workflows/package.yml/badge.svg)](https://github.com/Bayborahan/Linux-AI-Studio/actions/workflows/package.yml)
[![Release](https://img.shields.io/github/v/release/Bayborahan/Linux-AI-Studio?color=22c55e&label=Release)](https://github.com/Bayborahan/Linux-AI-Studio/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](requirements.txt)
[![PyQt6](https://img.shields.io/badge/UI-PyQt6-41cd52.svg)](requirements.txt)
[![Platform: Linux](https://img.shields.io/badge/OS-Linux%20(Vulkan%20%7C%20CUDA%20%7C%20CPU)-8b5cf6.svg)](#supported-engines--backends)

> **100% Local, Private & Zero Python ML Bloat:** The host app requires only **7 lightweight Python packages** (`PyQt6`, `psutil`, `pyyaml`, `requests`, `markdown`, `Pillow`, `numpy`). All heavy inference runs directly on native **C++ / Rust** engines (**Vulkan**, **CUDA**, **CPU**, and **Cortiq `.cmf`**) installed on demand.

</div>

---

## Architecture Overview

```mermaid
flowchart LR
    UI["PyQt6 Desktop Workspace<br/>Chat • Music • Photo • Video • Models • HF • Server"]
    CORE["Lightweight Python Core (7 deps)<br/>Command Safety • Binary Model Inspector • 6x Downloader<br/>Audio QA Gate • SQLite FTS5 RAG • Rotating Logger"]
    GW["Hybrid Local API Gateway<br/>OpenAI /v1/* + Ollama /api/*<br/>HMAC Auth • Local CORS • Size Limits"]
    HW["Linux Hardware Manager<br/>/sys/class/drm VRAM+GTT (APU/iGPU)<br/>Per-Studio Multi-GPU Allocation"]
    ENG["Native C++ / Rust Engines<br/>llama.cpp • stable-diffusion.cpp • ltx.cpp<br/>ACE Music Flash • ACE-Step • YuE 2 • HeartMuLa • LeVo 2 • MiniMax 3 • Cortiq"]

    UI --> CORE
    UI --> GW
    CORE --> HW
    CORE --> ENG
    GW --> ENG
```

---

## At a Glance

| Workspace | Core Highlights |
| :--- | :--- |
| **💬 Chat & Agent Terminal** | Native OpenAI Tool Calling (`run_terminal`) with shell-aware **Command Safety Engine**, collapsible `<think>` cards, live **SVG**, **Mermaid**, **HTML**, **CSV/JSON Table**, **Diff/Patch**, **LaTeX Math**, **Paint Canvas**, runnable **Python + Plot** cards, **Screen-to-Vision Capture**, **Local TTS**, `Ctrl+F` search, and **FTS5 RAG**. |
| **🎵 Music Studio** | 7 local engines (**ACE Music V1 Flash, ACE-Step 1.5, YuE 2, HeartMuLa, LeVo 2, MiniMax 3, Cortiq**), **Dual Seed (`lm_seed` ≠ `seed`)**, **Audio QA Gate**, **Live Lyrics–Duration & Conflict Analyzer**, **-14 LUFS Reference Preprocessing**, **4/6-Stem Live Zero-Drift Mixer**, **Zoomable MIDI Piano Roll**, and **Studio Mastering**. |
| **🎨 Photo Studio** | **Multi-Reference (1–4 images)** face/scene transfer, **Multi-LoRA Stack**, **Outpainting (Uncrop)**, **Inpaint Mask Brush** with 100% outside-mask pixel preservation, **Split Compare**, **ESRGAN / 2x Upscale**, **Model-Aware Prompt Enhancer**, **8 Live Filters**, and **Full PNG Recipe Restore**. |
| **🎬 Video & Hub** | **Wan 2.1/2.2, HunyuanVideo, MiniMax-H3** (`sd.cpp`) & native **ltx.cpp**, binary header **Model Inspector** (`.gguf/.cmf/.safetensors/.onnx`), **Hugging Face Hub** with **6x Sequential-Write Downloader**, and auto-starting **OpenAI + Ollama API Gateway**. |

---

## Feature Deep Dive

### 1. Chat, Autonomous Linux Agent & Interactive Artifacts
* **Rich Offline Preview Cards (Zero Chromium/WebEngine Bloat):**
  * **Mermaid Diagrams (`mermaid`):** Offline pure-Python `flowchart`, `graph`, and `sequenceDiagram` to crisp SVG rendering with live editing & SVG/PNG export.
  * **SVG & AI Paint Canvas:** Live editable `svg` cards and `680×320` AI/manual Paint sketch canvas.
  * **Interactive Data Tables (`csv` / `tsv` / tabular `json`):** Sortable, filterable table cards with 1-click CSV export.
  * **HTML Live Preview (`html`):** Launch generated HTML/CSS/JS widgets directly in your browser.
  * **Code Diff (`diff` / `patch`) & LaTeX Math (`$$...$$`):** Color-coded `+ / -` patch viewer and high-DPI/Unicode math cards.
  * **Runnable Python Cards:** 1-click execution with automatic `matplotlib` plot capture and missing-package installer.
* **Safe Autonomous Linux Agent (`run_terminal`):**
  * Multi-turn bash execution with **Safe Autonomous**, **Full Control**, and **Ask Every Command** modes.
  * Quote- and chain-aware **Command Safety Engine** (`core/command_safety.py`) catches `&&`, `;`, `$(...)`, pipe-to-shell, file redirections, `sudo/doas/pkexec`, and destructive flags while keeping diagnostic commands smooth and avoiding false positives.
* **Desktop Vision, Audio & RAG:**
  * **1-Click Screen Capture → Vision LLM** (Qt + Wayland `grim`/`gnome-screenshot`/`spectacle`/`scrot` fallback).
  * **Local TTS Read-Aloud (`🔊`)** via system `espeak-ng` / `espeak` / `spd-say`.
  * **SQLite FTS5 RAG**, `Ctrl+F` in-chat search, live context bar, chat forking, compaction, and `.md` export.

### 2. Music Studio (DAW-Style Creation, Separation & Mastering)
* **Consistency & Quality Controls:**
  * **Dual Seed Separation (`lm_seed` vs `seed`):** Lock the Composer LM melody/structure while varying only the acoustic DiT synthesis/mix.
  * **Common Audio QA Gate:** Automatically measures RMS, peak, clipping ratio, and duration to catch silent/NaN or blown-out outputs.
  * **Live Lyrics–Duration Fit & Conflict Detector:** Real-time word/section timing suggestions (`Apply N sec`) plus instant alerts for BPM, instrumental+lyrics, or vocal-gender conflicts.
  * **Reference Audio Preprocessing:** Automatic silence trimming and `-14 LUFS` normalization before Cover/Style synthesis.
* **4-Stem & 6-Stem Separation + Zero-Drift Live Mixer:** Phase-coherent separation with PyQt6 `QAudioSink` + NumPy RAM mixer for real-time **Solo (`S`)**, **Mute (`M`)**, per-stem gain (0–150%), stem WAV export, and **Bounce Mix**.
* **Zoomable MIDI Piano Roll & Mastering:** `yue-transcribe` / `SheetSage2` (with spectral fallback), chord lane, `.mid`/`.abc` export, Trim, Fade, 3-Band EQ, Stereo Width, Warm Reverb, and `-14 LUFS` export (WAV/MP3/OGG/FLAC).

### 3. Photo Studio
* **Multi-Reference (1–4 Images) & Face/Scene Transfer:** Role badges (`#1 · Base Scene`, `#2–#4 · Transfer`), automatic `--increase-ref-index`, and binary header DNA compatibility checks.
* **Multi-LoRA Stack:** Combine multiple LoRAs simultaneously with independent weight sliders (auto-staged even across separate folders).
* **Outpainting (Uncrop) & Regional Inpainting:** 1-click border expansion (`16:9 Wide`, `9:16 Tall`, `All Sides +25%`, `Left/Right +40%`) plus feathered Inpaint Mask Brush that preserves 100% of unpainted pixels.
* **Model-Aware Prompt Enhancer & Full PNG Recipe:** Reads your active local API port & key automatically, tailors prompts per architecture (`FLUX`, `Qwen-Image-Edit`, `SDXL`, `Z-Image`), and embeds/restores complete PNG recipes (`prompt`, `negative`, `steps`, `cfg`, `guidance`, `seed`, `sampler`, `scheduler`, `loras`).

### 4. Video Studio, Model Inspector, Hugging Face & Local API
* **Video Studio:** `sd.cpp` Video (**Wan 2.1/2.2, HunyuanVideo, MiniMax-H3**) & native **ltx.cpp** (**LTX-Video / LTX-2**) with T2V/I2V and frame capture to Photo Studio.
* **Deep Binary Model Inspector:** Reads `.gguf`, `.cmf`, `.safetensors`, and `.onnx` headers in pure Python to detect architecture, capabilities (`MoE, MTP, YaRN, Vision, Audio, Thinking, Tools`), live Multi-GPU / AMD APU iGPU+GTT memory usage, and missing companion files.
* **Hugging Face Hub & 6x Sequential Downloader:** 6 parallel HTTP Range segments with 100% sequential disk writes (zero `f.truncate` freeze on NTFS/fuseblk, zero 2× disk overhead, clean pause/resume).
* **Hardened Hybrid Local API Server:** OpenAI (`/v1/chat/completions`, `/v1/models`) + Ollama (`/api/chat`, `/api/generate`, `/api/tags`) compatible gateway with constant-time `hmac.compare_digest` Bearer auth, 32 MB body limit, and local-only CORS protection when LAN is disabled.

---

## Supported Engines & Backends

| Domain / Engine | Backends | Purpose |
| :--- | :--- | :--- |
| **llama.cpp** (`llama-server`) | CPU, Vulkan, CUDA | Local LLM chat, native tool calling, and internal API |
| **stable-diffusion.cpp** (`sd-cli`) | CPU, Vulkan, CUDA | Image & video synthesis, multi-ref (`-r`), multi-LoRA, inpaint/outpaint, upscale |
| **ltx.cpp** (`ltx-generate`) | CPU, Vulkan, CUDA | Native C++ LTX-Video / LTX-2 video generation |
| **Music Engines** (`ACE Music V1 Flash, ACE-Step, YuE 2, HeartMuLa, LeVo 2, MiniMax 3`) | CPU, Vulkan, CUDA | Music generation, cover/reference audio, score/chord/lyric analysis |
| **Cortiq CMF** (`cortiq`) | Vulkan (wgpu), CUDA, CPU | Single-file `.cmf` zero-copy mmap multimodal models |

---

## Installation & Quick Start

### Run from Source
```bash
git clone https://github.com/Bayborahan/Linux-AI-Studio.git
cd Linux-AI-Studio
./run.sh
```

`./run.sh` automatically creates a Python `venv` and installs the 7 packages in `requirements.txt`. On first launch, use the **Engine Setup Wizard** (or **Settings → Engine Management**) to download/build only the engines you need.

### System Packages (`.deb` / `.rpm`) & Desktop Shortcut
* Automated Debian/Ubuntu (`.deb`) and Fedora/openSUSE/RHEL (`.rpm`) builds are published on [GitHub Releases](https://github.com/Bayborahan/Linux-AI-Studio/releases). Packages bundle a **self-contained Python + PyQt6 runtime** directly inside `/opt/linux-ai-studio/runtime`, requiring zero host `python3`/`pip`/`venv` dependencies.
* To add an application launcher icon from a source checkout:
  ```bash
  ./packaging/install_local_shortcut.sh
  ```

---

<details>
<summary><b>Security, Logging & Automated Testing</b></summary>

* **Rotating File Logs:** Diagnostic logs are automatically written to `~/.config/linux_ai_studio/app.log` (5 MB × 3 backups) alongside `last_crash.log` via Python `faulthandler`.
* **Automated Test Suite (`unittest`, zero extra dependencies):**
  ```bash
  QT_QPA_PLATFORM=offscreen ./venv/bin/python -m unittest discover -s tests -v
  ```
  Covers Agent Command Safety, API Gateway Auth/CORS/Limits, GGUF Binary Parsing & Memory Estimation, SQLite FTS5 RAG, Music Prompt Compiler / Audio QA Gate / Conflict Detection, Photo Multi-LoRA / Outpainting / PNG Recipe, Chat Offline Renderers (Mermaid/CSV/Diff/LaTeX/TTS), and i18n Key & Placeholder Parity.

</details>

<details>
<summary><b>Keyboard Shortcuts & Pro Tips</b></summary>

* **Chat:** `Enter` (Send), `Shift+Enter` (New line), `Ctrl+F` (Search inside conversation), Drag & Drop images/PDF/code directly onto the chat area.
* **Music Studio:** `Space` (Play/Pause), `←` / `→` (±5s seek), `M` (Mute), `L` (Loop single track), `Shift + Drag` on waveform (A–B loop / Repaint range).
* **Photo Multi-Reference:** Place the pose/framing anchor in `#1 · Base Scene` and face/outfit/object source in `#2 · Transfer`, then reference `image 1` and `image 2` explicitly in your prompt.
* **Dual GPU / AMD APU Systems:** Assign separate primary and secondary GPUs (or CPU) independently for LLM, Photo, Video, and Music in **Settings → Hardware Allocation**.

</details>

---

## License

Licensed under the [MIT License](LICENSE).
