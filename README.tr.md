<div align="center">
  <img src="assets/icons/app_logo.svg" alt="Linux AI Studio" width="96" height="96" />
  <h1>Linux AI Studio</h1>
  <p><strong>Linux İçin Yerel Yapay Zeka Çalışma Alanı — LLM, Müzik, Görsel, Video ve OpenAI/Ollama API Sunucusu</strong></p>
  <p>
    <a href="README.md">English</a> ·
    <a href="README.tr.md"><strong>Türkçe</strong></a>
  </p>
</div>

---

**Linux AI Studio**, yerel C++ ve Rust yapay zeka çıkarım motorlarını tek bir hızlı PyQt6 masaüstü uygulamasında birleştiren, tamamen çevrimdışı çalışabilen Linux yapay zeka stüdyosudur. Çoklu GPU, paylaşımlı bellekli APU/iGPU (UMA/GTT) ve CPU sistemleri için donanım dağıtımı ve canlı VRAM/RAM telemetrisi sunar.

## Öne Çıkan Özellikler

* **Sohbet &amp; Otonom Ajan Terminali:** `llama.cpp` (GGUF) ve `Cortiq` (CMF) ile canlı hız/bağlam göstergesi, native `run_terminal` araç çağrısı, güvenli/tam yetki modları, yerel SQLite FTS5 RAG, canlı SVG önizleme, çalıştırılabilir Python kod kartları ve AI Paint kanvası.
* **Müzik Studio:** `ACE-Step 1.5`, `YuE 2`, `MiniMax Music 3`, `LeVo 2`, `HeartMuLa / MuLaCover` ve `Cortiq CMF` desteği; 240 çubuklu etkileşimli dalga formu, A-B döngüsü, sesten stil/söz/MIDI analizi ve WAV/MP3/OGG/FLAC dışa aktarım.
* **Görsel Studio:** `FLUX.1`, `FLUX-3 Klein`, `Qwen-Image 2.1`, `Z-Image`, `SD 3.5` ve `SDXL` desteği; bölgesel **Inpaint Maske Fırçası**, Restorasyon / Hafif Rötuş / Çoklu Referans Karma (1–4 görsel), 2x Upscale, canlı adım önizlemesi ve 8 gerçek zamanlı filtre.
* **Video Studio:** `Wan 2.1 / 2.2`, `LTX-2.3`, `HunyuanVideo 1.5` ve `MiniMax-H3` ile T2V, I2V, FLF2V ve S2V üretimi; dahili video oynatıcı, kare yakalama ve MP4/WebM/WebP/GIF dışa aktarım.
* **Modeller &amp; Hugging Face Hub:** GGUF/CMF/SafeTensors/ONNX ikili başlık analizi, eksik ek dosya (VAE/Encoder) tespiti, klasörlü güvenli diskten silme, 6x çoklu bağlantılı duraklat/devam et indirici ve çok dilli README çevirisi.
* **Hibrit API Sunucusu:** Uygulama açılır açılmaz OpenAI (`/v1/*`) ve Ollama (`/api/*`) uyumlu yerel/LAN API ağ geçidini başlatır ve sistem tepsisinde çalışır.

## Hafif Paketleme &amp; İsteğe Bağlı Motor Kurulumu

`.deb` ve `.rpm` paketlerini küçük (~3–5 MB) tutmak için `engines/` altındaki derlenmiş motor ikilileri pakete dahil edilmez:
1. **İlk Açılış Kurulum Sihirbazı:** İlk açılışta donanımınızı (Vulkan/CUDA/CPU) algılar ve kullanmak istediğiniz motorları tek tıkla kurmanızı sağlar.
2. **Model İndirince Otomatik Kurulum:** Hugging Face sekmesinden bir model indirdiğinizde ilgili motor sistemde eksikse otomatik olarak kurulur.
3. **Motor Yönetimi:** **Ayarlar → Motor Yönetimi** sekmesinden tüm motorların GitHub sürümlerini denetleyip kurabilir veya güncelleyebilirsiniz.

## Kurulum

### Debian / Ubuntu (`.deb`)
```bash
sudo apt install ./linux-ai-studio_*_amd64.deb
linux-ai-studio
```

### Fedora / openSUSE / RHEL (`.rpm`)
```bash
sudo dnf install ./linux-ai-studio-*.x86_64.rpm
linux-ai-studio
```

### Kaynak Koddan Çalıştırma
```bash
git clone https://github.com/<kullanici-adin>/linux-ai-studio.git
cd linux-ai-studio
./run.sh
```

Masaüstü menü kısayolu eklemek için:
```bash
./packaging/install_local_shortcut.sh
```
