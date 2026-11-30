# Linux AI Studio

Linux için geliştirilmiş, tüm yerel yapay zeka iş akışlarını tek bir **PyQt6** masaüstü uygulamasında birleştiren kapsamlı çalışma alanı: **Sohbet & Ajan Terminali**, **Müzik Studio**, **Görsel Studio**, **Video Studio**, **Modeller**, **Hugging Face Keşfi** ve **Yerel API Sunucusu**.

> **Sıfır Bulut Bağımlılığı:** Tüm dil, müzik, görsel ve video modelleri tamamen yerel donanımınızda (**Vulkan**, **CUDA**, **CPU** ve **Cortiq `.cmf`**) çalışır.

---

## Öne Çıkan Özellikler

### 1. Sohbet, Otonom Ajan Terminali & Yerel RAG
* **Çoklu Motor & Düşünce Kartları:** `llama.cpp` (`llama-server`) ve **Cortiq (`.cmf`)** desteği, katlanabilir `<think>` düşünce (reasoning) kartları, canlı token/saniye ve TTFT telemetrisi.
* **Otonom Linux Ajan Terminali (`run_terminal`):** Native OpenAI Tool Calling ile çok turlu terminal komut yürütme, yetki profilleri (*Güvenli Otonom*, *Tam Hakimiyet*, *Her Komutta Sor*) ve etkileşimli terminal kartları.
* **Etkileşimli Çalışma Masası:** Sohbet içinde canlı **SVG önizleme/düzenleme**, **AI & manuel Paint eskiz kanvası**, tek tıkla çalışan **Python kod kartları** (otomatik grafik yakalama ve eksik paket kurulumu) ve **Stüdyo Köprüleri** (Görsel / Müzik / Video).
* **Yerel RAG & Oturum Yönetimi:** SQLite FTS5 tabanlı belge ve klasör arama (PDF/kod/metin), sürükle-bırak görsel/belge ekleme, sohbet dallandırma (fork), bağlam özetleme ve `.md` dışa aktarma.

### 2. Müzik Studio (DAW Tarzı Üretim, Ayrıştırma & Mastering)
* **Çoklu Yerel Müzik Motorları:** **ACE-Step 1.5** (`acestep.cpp`), **YuE 2** (`yue2.cpp`), **HeartMuLa / MuLaCover** (`audio.cpp`), **LeVo 2** (`LeVo2.cpp`), **MiniMax Music 3** (`minimaxmusic.cpp`) ve **Cortiq (`.cmf`)**.
* **4 ve 6 Kanallı Enstrüman Ayrıştırma (Stems):** Parça kartının içine aşağı doğru açılan çekmecede tam faz korumalı **4 Kanal** (*Vokal/Lead, Davul/Ritim, Bas, Enstrüman/Synth*) veya **6 Kanal (Pro)** (*Vokal/Lead, Kick/Alt Ritim, Snare/Zil, Bas, Piyano/Akor, Synth/Gitar/Üst*) ayrıştırma ve disk önbellekleme.
* **Sıfır Faz Kaymalı Canlı Mikser:** PyQt6 `QAudioSink` + NumPy RAM mikseri ile parça çalarken anlık **Solo (`S`)**, **Mute (`M`)**, kanal kazancı (%0–150), tekil kanal WAV kaydı, Referans Ses aktarımı ve **Miksi Kaydet (Bounce)**.
* **Zoom Destekli MIDI & Piano Roll:** Kurulu `yue-transcribe` / `SheetSage2` (veya spektral polifonik yedek) ile çakışmasız akor şeritli, `1x / 2x / 4x` yakınlaştırmalı canlı **Piano Roll** ve `.mid` / `.abc` dışa aktarma.
* **Stüdyo Mastering, Kırpma & İçe Aktarma:** Hazır mastering profilleri, **Kırpma (Trim)**, **Fade-In/Out**, **3-Bant EQ**, **Stereo Genişlik**, **Warm Reverb**, **-14 LUFS** ses dengeleme, tempo ayarı, WAV/MP3/OGG/FLAC dışa aktarma ve sürükle-bırak yerel ses içe aktarma.
* **Modele Özel Kalibrasyon & Vokal Modları:** Her motorun prompt grameri, süre sınırları ve vokal modlarına (*Otomatik, Enstrümantal, Sözsüz Vokal / Voice FX, Kadın, Erkek, Düet, Koro*) göre akıllı derleme + müdahalesiz **Ham** modu.

### 3. Görsel Studio
* **Çoklu Referans (1–4 Görsel) & Yüz/Sahne Aktarımı:** `#1 · Ana Sahne` ve `#2–#4 · Aktarım` yönlendirme etiketleri, `sd-cli` için otomatik `--increase-ref-index` ve ikili başlık (DNA) + metadata tabanlı model referans uyumluluk uyarıları.
* **Pro Düzenleme & Tuval:** Bölgesel **Inpaint Maske Fırçası** (*Maske, Yumuşatma, Ters Çevir, Temizle*), **Öncesi / Sonrası Karşılaştırma Perdesi**, hafif/güçlü varyasyonlar, **2x / ESRGAN Upscale**, 8 canlı renk/ton filtresi + hazır presetler, PNG tarif geri yükleme ve Video Studio I2V köprüsü.

### 4. Video Studio, Model Müfettişi, Hugging Face & Yerel API
* **Video Studio:** `stable-diffusion.cpp` Video (**Wan 2.1 / 2.2**, **HunyuanVideo**, **MiniMax-H3**) ve native **ltx.cpp** (**LTX-Video / LTX-2**) ile T2V / I2V üretim ve kare yakalama.
* **Derin Model Müfettişi & Bellek Tahmincisi:** `.gguf`, `.cmf`, `.safetensors` ve `.onnx` dosyalarının ikili başlıklarını okuyarak mimari, yetenek (`MoE, MTP, YaRN, Vision, Audio, Thinking, Tools`), canlı çoklu GPU / iGPU+GTT / RAM bellek hesabı ve eksik/uyumsuz yardımcı dosya tespiti.
* **Hugging Face Hub & 6x İndirici:** Kategori ve format bazlı izole arama, donanım sığma rozetleri, görselli ve çok dilli çevirili README görüntüleyici, duraklat/devam et destekli 6 bağlantılı sıralı disk yazımlı indirme yöneticisi.
* **Hibrit Yerel API Sunucusu:** Uygulama açılışında otomatik başlayan **OpenAI** (`/v1/chat/completions`, `/v1/models`) ve **Ollama** (`/api/chat`, `/api/generate`, `/api/tags`) uyumlu API ağ geçidi (opsiyonel LAN erişimi ve API anahtarı).

---

## Desteklenen Motorlar ve Hızlandırıcılar

| Alan / Motor | Hızlandırıcılar | Kullanım |
| :--- | :--- | :--- |
| **llama.cpp** (`llama-server`) | CPU, Vulkan, CUDA | Yerel LLM sohbet, araç/ajan çağrısı ve iç API |
| **stable-diffusion.cpp** (`sd-cli`) | CPU, Vulkan, CUDA | Görsel & video sentezi, çoklu referans (`-r`), inpaint, upscale |
| **ltx.cpp** (`ltx-generate`) | CPU, Vulkan, CUDA | LTX-Video / LTX-2 yerel C++ video üretimi |
| **Müzik Motorları** (`ACE-Step, YuE 2, HeartMuLa, LeVo 2, MiniMax 3`) | CPU, Vulkan, CUDA | Müzik üretimi, cover/referans ses, nota/akor/söz analizi |
| **Cortiq CMF** (`cortiq`) | Vulkan (wgpu), CUDA, CPU | Tek dosyalık `.cmf` mmap multimodal modeller |

---

## Kurulum ve Çalıştırma

### Kaynak Koddan Hızlı Başlatma
```bash
git clone https://github.com/Bayborahan/Linux-AI-Studio.git
cd Linux-AI-Studio
./run.sh
```

`./run.sh` ilk açılışta `venv` sanal ortamını oluşturur ve `requirements.txt` bağımlılıklarını kurar. Çıkarım motorlarını ilk açılıştaki **Motor Kurulum Sihirbazı** veya **Ayarlar → Motor Yönetimi** sekmesinden donanımınıza uygun şekilde tek tıkla kurabilirsiniz.

### Sistem Paketleri (.deb / .rpm) ve Masaüstü Kısayolu
* Debian/Ubuntu (`.deb`) ve Fedora/openSUSE/RHEL (`.rpm`) paketleri [GitHub Releases](https://github.com/Bayborahan/Linux-AI-Studio/releases) sayfasında otomatik yayınlanır (`.github/workflows/package.yml`).
* Kaynak kurulumda uygulama menüsüne simge ve kısayol eklemek için:

```bash
./packaging/install_local_shortcut.sh
```

---

## Kullanım İpuçları ve Kısayollar

* **Görsel Çoklu Referans (Yüz / Sahne Aktarımı):** `#1 · Ana Sahne` yuvasına poz/gövde/kadraj fotoğrafını, `#2 · Aktarım` yuvasına nakledilecek yüz/kıyafet/obje fotoğrafını koyun; istemde `image 1` ve `image 2` ifadelerini açıkça kullanın.
* **Müzik Studio Kısayolları:** `Space` (Oynat / Duraklat), `←` / `→` (±5 sn sarma), `M` (Sessize al), `L` (Tek parça döngüsü), dalga formunda `Shift + Sürükle` (A–B döngüsü).
* **Çift GPU / APU Sistemler:** **Ayarlar → Donanım Dağıtımı** üzerinden LLM, Görsel, Video ve Müzik kategorilerinin her biri için ayrı birincil ve ikincil GPU (veya CPU) atayabilirsiniz.

---

## Lisans

Bu proje [MIT Lisansı](LICENSE) altında lisanslanmıştır.
