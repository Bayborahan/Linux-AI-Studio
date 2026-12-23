<div align="center">

<img src="assets/icons/app_logo.svg" width="88" height="88" alt="Linux AI Studio Logo" />

# Linux AI Studio

**Linux İçin Hepsi Bir Arada Yerel Yapay Zeka Masaüstü Çalışma Alanı**
*Sohbet & Otonom Ajan • Müzik Studio • Görsel Studio • Video Studio • Model Müfettişi • Hugging Face Hub • Yerel API Sunucusu*

[![Türkçe](https://img.shields.io/badge/Dil-T%C3%BCrk%C3%A7e-0ea5e9?style=for-the-badge)](README.tr.md)
[![English](https://img.shields.io/badge/Lang-English-2563eb?style=for-the-badge)](README.md)

[![CI & Paketleme](https://github.com/Bayborahan/Linux-AI-Studio/actions/workflows/package.yml/badge.svg)](https://github.com/Bayborahan/Linux-AI-Studio/actions/workflows/package.yml)
[![Sürüm](https://img.shields.io/github/v/release/Bayborahan/Linux-AI-Studio?color=22c55e&label=S%C3%BCr%C3%BCm)](https://github.com/Bayborahan/Linux-AI-Studio/releases)
[![Lisans: MIT](https://img.shields.io/badge/Lisans-MIT-f59e0b.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](requirements.txt)
[![PyQt6](https://img.shields.io/badge/Aray%C3%BCz-PyQt6-41cd52.svg)](requirements.txt)
[![Platform: Linux](https://img.shields.io/badge/OS-Linux%20(Vulkan%20%7C%20CUDA%20%7C%20CPU)-8b5cf6.svg)](#desteklenen-motorlar-ve-h%C4%B1zland%C4%B1r%C4%B1c%C4%B1lar)

> **%100 Yerel, Gizli ve Sıfır Python ML Şişkinliği:** Ana uygulama yalnızca **7 hafif Python bağımlılığı** (`PyQt6`, `psutil`, `pyyaml`, `requests`, `markdown`, `Pillow`, `numpy`) gerektirir. Tüm ağır çıkarım doğrudan yerel **C++ / Rust** motorlarında (**Vulkan**, **CUDA**, **CPU** ve **Cortiq `.cmf`**) çalışır.

</div>

---

## Mimari Genel Bakış

```mermaid
flowchart LR
    UI["PyQt6 Masaüstü Arayüzü<br/>Sohbet • Müzik • Görsel • Video • Modeller • HF • Sunucu"]
    CORE["Hafif Python Çekirdeği (7 Bağımlılık)<br/>Komut Güvenliği • İkili Model Müfettişi • 6x İndirici<br/>Ses QA Kapısı • SQLite FTS5 RAG • Döngüsel Loglama"]
    GW["Hibrit Yerel API Ağ Geçidi<br/>OpenAI /v1/* + Ollama /api/*<br/>HMAC Doğrulama • Yerel CORS • Gövde Sınırı"]
    HW["Linux Donanım Yöneticisi<br/>/sys/class/drm VRAM+GTT (APU/iGPU)<br/>Kategori Bazlı Çoklu GPU Dağıtımı"]
    ENG["Yerel C++ / Rust Motorları<br/>llama.cpp • stable-diffusion.cpp • ltx.cpp<br/>ACE Music Flash • ACE-Step • YuE 2 • HeartMuLa • LeVo 2 • MiniMax 3 • Cortiq"]

    UI --> CORE
    UI --> GW
    CORE --> HW
    CORE --> ENG
    GW --> ENG
```

---

## Bir Bakışta Özellikler

| Çalışma Alanı | Öne Çıkan Yetenekler |
| :--- | :--- |
| **💬 Sohbet & Ajan Terminali** | Shell farkındalıklı **Komut Güvenlik Motoru** ile Native Tool Calling (`run_terminal`), katlanabilir `<think>` kartları, canlı **SVG**, **Mermaid**, **HTML**, **CSV/JSON Tablo**, **Diff/Patch**, **LaTeX Matematik**, **Paint Kanvası**, çalışan **Python + Grafik** kartları, **Ekran Yakala → Vision**, **Yerel TTS**, `Ctrl+F` arama ve **FTS5 RAG**. |
| **🎵 Müzik Studio** | 7 yerel motor (**ACE Music V1 Flash, ACE-Step 1.5, YuE 2, HeartMuLa, LeVo 2, MiniMax 3, Cortiq**), **Çift Seed (`lm_seed` ≠ `seed`)**, **Ortak Ses QA Kapısı**, **Canlı Söz–Süre & Çelişki Analizörü**, **-14 LUFS Referans Ön-İşleme**, **4/6 Kanallı Canlı Mikser**, **MIDI Piano Roll** ve **Stüdyo Mastering**. |
| **🎨 Görsel Studio** | **Çoklu Referans (1–4 görsel)** yüz/sahne aktarımı, **Çoklu LoRA Yığını**, **Outpainting (Tuval Genişletme)**, maske dışını %100 koruyan **Inpaint Fırçası**, **Karşılaştırma Perdesi**, **ESRGAN / 2x Upscale**, **Modele Özel Prompt Zenginleştirici**, **8 Canlı Filtre** ve **Tam PNG Tarif Geri Yükleme**. |
| **🎬 Video & Model Hub** | **Wan 2.1/2.2, HunyuanVideo, MiniMax-H3** (`sd.cpp`) ve native **ltx.cpp**, ikili başlık okuyan **Model Müfettişi** (`.gguf/.cmf/.safetensors/.onnx`), **6x Sıralı İndiricili Hugging Face Hub** ve otomatik başlayan **OpenAI + Ollama API Sunucusu**. |

---

## Detaylı Özellikler

### 1. Sohbet, Otonom Linux Ajanı & Etkileşimli Önizleme Kartları
* **Zengin Çevrimdışı Önizleme Kartları (Chromium/WebEngine Şişkinliği Yok):**
  * **Mermaid Diyagramları (`mermaid`):** `flowchart`, `graph` ve `sequenceDiagram` kodlarını saf Python ile çevrimdışı SVG'ye çevirir; canlı düzenleme ve SVG/PNG kayıt destekler.
  * **SVG & AI Paint Kanvası:** Canlı düzenlenebilir `svg` kartları ve `680×320` AI/manuel Paint eskiz kanvası.
  * **Etkileşimli Veri Tabloları (`csv` / `tsv` / tablo `json`):** Sıralanabilir, filtrelenebilir tablo görünümü ve tek tıkla CSV dışa aktarma.
  * **HTML Canlı Önizleme (`html`):** Üretilen HTML/CSS/JS arayüzlerini tek tıkla sistem tarayıcısında canlı açma.
  * **Kod Farkı (`diff` / `patch`) & LaTeX Matematik (`$$...$$`):** Renkli `+ / -` yama önizleyicisi (`.patch` kayıt) ve yüksek DPI / Unicode matematik kartları.
  * **Çalışan Python Kartları:** Tek tıkla yürütme, otomatik `matplotlib` grafik yakalama ve eksik paket kurulumu.
* **Güvenli Otonom Linux Ajanı (`run_terminal`):**
  * *Güvenli Otonom*, *Tam Hakimiyet* ve *Her Komutta Sor* profilleriyle çok turlu terminal yürütme.
  * Tırnak ve komut zinciri farkındalıklı **Komut Güvenlik Motoru** (`core/command_safety.py`), `&&`, `;`, `$(...)`, kabuğa borulama, dosya yönlendirme, `sudo/doas/pkexec` ve yıkıcı komutları yakalayıp onay isterken okuma/teşhis komutlarını akıcı biçimde çalıştırır.
* **Masaüstü Vision, Sesli Okuma & Yerel RAG:**
  * **Tek Tıkla Ekran Yakala → Vision LLM** (Qt + Wayland `grim`/`gnome-screenshot`/`spectacle`/`scrot` desteği).
  * **Yerel Sesli Okuma (`🔊`):** Sistemdeki `espeak-ng` / `espeak` / `spd-say` ile çevrimdışı okuma.
  * **SQLite FTS5 RAG**, `Ctrl+F` sohbet içi arama, canlı bağlam doluluk çubuğu, dallandırma (fork), özetleme ve `.md` dışa aktarma.

### 2. Müzik Studio (DAW Tarzı Üretim, Ayrıştırma & Mastering)
* **Doğruluk ve Tutarlılık Katmanı:**
  * **Çift Seed Ayrımı (`lm_seed` ve `seed`):** Beste LLM'inin melodisini/yapısını sabit tutup yalnızca DiT ses dokusunu/miksini yenileyebilme.
  * **Ortak Ses Kalite Kapısı (Audio QA Gate):** Üretilen her parçada RMS, tepe genlik, clipping ve süreyi denetleyerek sessiz/NaN veya patlamış çıktıları anında raporlar.
  * **Canlı Söz–Süre & Çelişki Analizörü:** Kelime/bölüm yoğunluğuna göre tek tıkla hedef süre önerisi (`… sn Uygula`) + BPM, enstrümantal+söz veya vokal cinsiyeti çelişki uyarıları.
  * **Referans Ses Ön-İşleme:** Cover ve Stil referanslarını motora vermeden önce sessiz başlangıçtan arındırıp `-14 LUFS` normalize eder.
* **4 ve 6 Kanallı Ayrıştırma + Sıfır Faz Kaymalı Canlı Mikser:** PyQt6 `QAudioSink` + NumPy RAM mikseri ile anlık **Solo (`S`)**, **Mute (`M`)**, kanal kazancı (%0–150), tekil WAV kaydı ve **Miksi Kaydet (Bounce)**.
* **Zoom Destekli MIDI Piano Roll & Stüdyo Mastering:** `yue-transcribe` / `SheetSage2` (veya spektral yedek), akor şeridi, `.mid`/`.abc` dışa aktarma, Kırpma, Fade, 3-Bant EQ, Stereo Genişlik, Warm Reverb ve `-14 LUFS` kayıt (WAV/MP3/OGG/FLAC).

### 3. Görsel Studio
* **Çoklu Referans (1–4 Görsel) & Yüz/Sahne Aktarımı:** `#1 · Ana Sahne` ve `#2–#4 · Aktarım` etiketleri, otomatik `--increase-ref-index` ve ikili başlık (DNA) uyumluluk kontrolü.
* **Çoklu LoRA Yığını (Multi-LoRA Stack):** Birden fazla LoRA'yı bağımsız ağırlık sürgüleriyle (farklı klasörlerde olsalar bile) birlikte kullanabilme.
* **Outpainting (Tuval Genişletme) & Bölgesel Inpaint:** Tek tıkla yön bazlı genişletme (*Yatay 16:9, Dikey 9:16, Her Yönden +%25, Sağ/Sol +%40*) ve maske dışı pikselleri %100 koruyan yumuşak kenarlı Inpaint fırçası.
* **Modele Özel Prompt Zenginleştirici & Tam PNG Tarif:** Aktif yerel API portunu ve anahtarını otomatik okur, seçili mimariye (`FLUX`, `Qwen-Image-Edit`, `SDXL`, `Z-Image`) göre istemi iyileştirir ve tüm üretim tarifini (`prompt`, `negatif`, `steps`, `cfg`, `guidance`, `seed`, `sampler`, `scheduler`, `loras`) PNG içine gömüp tek tıkla geri yükler.

### 4. Video Studio, Model Müfettişi, Hugging Face & Yerel API
* **Video Studio:** `sd.cpp` Video (**Wan 2.1/2.2, HunyuanVideo, MiniMax-H3**) ve native **ltx.cpp** (**LTX-Video / LTX-2**) ile T2V/I2V üretim ve Görsel Studio'ya kare yakalama.
* **Derin Model Müfettişi:** `.gguf`, `.cmf`, `.safetensors` ve `.onnx` başlıklarını saf Python ile okuyarak mimari, yetenekler (`MoE, MTP, YaRN, Vision, Audio, Thinking, Tools`), canlı Multi-GPU / AMD APU iGPU+GTT bellek hesabı ve eksik yardımcı dosya tespiti.
* **Hugging Face Hub & 6x Sıralı İndirici:** 6 paralel HTTP Range bağlantısı + %100 sıralı disk yazımı (`f.truncate` donması yok, 2x alan tüketimi yok, duraklat/devam et destekli).
* **Güvenliği Sıkılaştırılmış Hibrit API Sunucusu:** OpenAI (`/v1/chat/completions`, `/v1/models`) + Ollama (`/api/chat`, `/api/generate`, `/api/tags`) uyumlu ağ geçidi; zamanlama saldırısına dayanıklı `hmac.compare_digest` Bearer doğrulaması, 32 MB gövde sınırı ve LAN kapalıyken yalnızca yerel CORS koruması.

---

## Desteklenen Motorlar ve Hızlandırıcılar

| Alan / Motor | Hızlandırıcılar | Kullanım |
| :--- | :--- | :--- |
| **llama.cpp** (`llama-server`) | CPU, Vulkan, CUDA | Yerel LLM sohbet, araç/ajan çağrısı ve iç API |
| **stable-diffusion.cpp** (`sd-cli`) | CPU, Vulkan, CUDA | Görsel & video sentezi, çoklu ref (`-r`), çoklu LoRA, inpaint/outpaint, upscale |
| **ltx.cpp** (`ltx-generate`) | CPU, Vulkan, CUDA | LTX-Video / LTX-2 yerel C++ video üretimi |
| **Müzik Motorları** (`ACE Music V1 Flash, ACE-Step, YuE 2, HeartMuLa, LeVo 2, MiniMax 3`) | CPU, Vulkan, CUDA | Müzik üretimi, cover/referans ses, nota/akor/söz analizi |
| **Cortiq CMF** (`cortiq`) | Vulkan (wgpu), CUDA, CPU | Tek dosyalık `.cmf` sıfır-kopya mmap multimodal modeller |

---

## Kurulum ve Çalıştırma

### Kaynak Koddan Hızlı Başlatma
```bash
git clone https://github.com/Bayborahan/Linux-AI-Studio.git
cd Linux-AI-Studio
./run.sh
```

`./run.sh` ilk açılışta `venv` ortamını oluşturur ve `requirements.txt` içindeki 7 bağımlılığı kurar. Çıkarım motorlarını ilk açılıştaki **Motor Kurulum Sihirbazı** veya **Ayarlar → Motor Yönetimi** sekmesinden donanımınıza göre tek tıkla kurabilirsiniz.

### Sistem Paketleri (`.deb` / `.rpm`) ve Masaüstü Kısayolu
* Debian/Ubuntu (`.deb`) ve Fedora/openSUSE/RHEL (`.rpm`) paketleri [GitHub Releases](https://github.com/Bayborahan/Linux-AI-Studio/releases) üzerinden otomatik yayınlanır. Paketler **gömülü taşınabilir Python + PyQt6 çalışma ortamını** içinde barındırır; sistemde `python3` / `pip` / `venv` kurulumu veya ilk açılışta internetten paket indirme gerektirmez.
* Kaynak kurulumda uygulama menüsüne simge ve kısayol eklemek için:
  ```bash
  ./packaging/install_local_shortcut.sh
  ```

---

<details>
<summary><b>Güvenlik, Merkezi Loglama ve Otomatik Testler</b></summary>

* **Döngüsel Günlük Kaydı:** Uygulama olayları ve istisnalar `~/.config/linux_ai_studio/app.log` (5 MB × 3 yedek) ve `last_crash.log` (`faulthandler`) dosyalarına kaydedilir.
* **Otomatik Birim Testleri (`unittest`, ek bağımlılık gerektirmez):**
  ```bash
  QT_QPA_PLATFORM=offscreen ./venv/bin/python -m unittest discover -s tests -v
  ```
  Ajan Komut Güvenliği, API Ağ Geçidi Auth/CORS/Boyut Sınırı, GGUF İkili Başlık & Bellek Tahmini, SQLite FTS5 RAG, Müzik Prompt/QA/Çelişki Denetimi, Görsel Çoklu LoRA/Outpaint/PNG Tarif, Sohbet Çevrimdışı Önizleyicileri (Mermaid/CSV/Diff/LaTeX/TTS) ve i18n tutarlılığını doğrular.

</details>

<details>
<summary><b>Kısayollar ve Kullanım İpuçları</b></summary>

* **Sohbet:** `Enter` (Gönder), `Shift+Enter` (Yeni satır), `Ctrl+F` (Sohbet içinde ara), görsel/PDF/kod dosyalarını doğrudan sohbet alanına sürükleyip bırakabilirsiniz.
* **Müzik Studio:** `Space` (Oynat/Duraklat), `←` / `→` (±5 sn sarma), `M` (Sessize al), `L` (Tek parça döngüsü), dalga formunda `Shift + Sürükle` (A–B döngüsü / Repaint aralığı).
* **Görsel Çoklu Referans:** `#1 · Ana Sahne` yuvasına poz/kadraj fotoğrafını, `#2 · Aktarım` yuvasına aktarılacak yüz/kıyafet/obje fotoğrafını koyun; istemde `image 1` ve `image 2` ifadelerini açıkça kullanın.
* **Çift GPU / AMD APU Sistemler:** **Ayarlar → Donanım Dağıtımı** üzerinden LLM, Görsel, Video ve Müzik için ayrı birincil ve ikincil GPU (veya CPU) atayabilirsiniz.

</details>

---

## Lisans

Bu proje [MIT Lisansı](LICENSE) altında lisanslanmıştır.
