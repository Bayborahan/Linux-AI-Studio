import re
from PyQt6.QtWidgets import (
    QApplication, QWidget, QLabel, QAbstractButton, QComboBox,
    QLineEdit, QTextEdit, QTabWidget, QProgressBar, QSpinBox,
    QDoubleSpinBox, QMenu, QDialog, QFrame
)
from PyQt6.QtCore import QObject, QEvent
from core.i18n import i18n

# Tam eşleşen arayüz metinleri, butonlar, çekmece başlıkları, combo öğeleri ve tooltip'ler (TR -> EN)
TR_TO_EN_EXACT = {
    # ---- Genel / Ortak ----
    "Hazır": "Ready",
    "Durum: Hazır": "Status: Ready",
    "Durum: Model seçin": "Status: Select a model",
    "Durum: Video dizinine model ekleyin": "Status: Add a video model to the directory",
    "Model Seçilmedi": "No Model Selected",
    "Seç": "Browse",
    "Temizle": "Clear",
    "Kopyala": "Copy",
    "Kopyalandı ✓": "Copied ✓",
    "Log Kopyala": "Copy Log",
    "Kaydet": "Save",
    "Kapat": "Close",
    "İptal": "Cancel",
    "Durdur": "Stop",
    "Sıfırla": "Reset",
    "Yenile": "Refresh",
    "Otomatik": "Auto",
    "Rastgele": "Random",
    "Özel:": "Custom:",
    "Klasör": "Folder",
    "Klasörü Aç": "Open Folder",
    "Loglar": "Logs",
    "Uygula": "Apply",
    "İdeal": "Ideal",
    "Hızlandırıcı:": "Accelerator:",
    "Vulkan (Evrensel GPU)": "Vulkan (Universal GPU)",
    "CUDA (NVIDIA)": "CUDA (NVIDIA)",
    "CPU (İşlemci)": "CPU (Processor)",
    "Otomatik (Birincil GPU)": "Auto (Primary GPU)",
    "Tüm GPU'lar Birleşik (Multi-GPU)": "All GPUs Combined (Multi-GPU)",
    "Tüm GPU'lar Birleşik (Multi-GPU Split)": "All GPUs Combined (Multi-GPU Split)",
    "Yalnızca CPU": "CPU Only",
    "Birincil GPU ile Aynı": "Same as Primary GPU",
    "Sistem RAM / CPU": "System RAM / CPU",
    "⇄ Donanım seçimleri Ayarlar → Donanım Dağıtımı ile canlı senkronizedir.": "⇄ Hardware selections stay live-synced with Settings → Hardware Allocation.",
    "⇄ Ayarlar → Donanım Dağıtımı ile canlı senkronizedir.": "⇄ Live-synced with Settings → Hardware Allocation.",
    "🎯 Seçili Modelin İdeal Ayarlarını Yükle": "🎯 Load Ideal Preset for Selected Model",
    "Model klasörünü yeniden tara": "Rescan model folder",
    "Paneli Kapat": "Close Panel",

    # ---- Aşama Rozetleri ----
    "1. Hazırlık": "1. Prepare",
    "2. Beste LLM": "2. Planner LLM",
    "3. DiT Sentez": "3. DiT Synth",
    "4. VAE Ses": "4. VAE Audio",
    "2. Kodlama": "2. Encode",
    "3. DiT": "3. DiT",
    "4. VAE": "4. VAE",
    "3. Video DiT": "3. Video DiT",
    "4. VAE & MP4": "4. VAE & MP4",

    # ---- Sohbet (Chat) ----
    "○ Bellekte yüklü model yok": "○ No model loaded in memory",
    "⏳ Model belleğe yükleniyor...": "⏳ Loading model into memory...",
    "Güvenli Otonom": "Safe Autonomous",
    "Tam Hakimiyet (Full)": "Full Control",
    "Her Komutta Sor": "Ask Every Command",
    "Sohbet Geçmişi, Ajan Yetkisi ve RAG": "Chat History, Agent Access & RAG",
    "Açıkken model doğrudan run_terminal aracına sahip olur; terminal komutlarını kendi başına çalıştırıp çıktıları okur.": "When enabled, the model gets direct run_terminal tool access to execute shell commands and inspect outputs.",
    "Önceki mesajları tek paragrafta özetleyip bağlamı hafiflet": "Summarize earlier messages to free up context window",
    "Sohbet içine manuel Linux Terminal kartı ekle": "Insert a manual Linux Terminal card into chat",
    "Sohbet içi Paint / Eskiz Kanvası aç": "Open inline Paint / Sketch Canvas",
    "Görsel, Kod veya Belge ekle (Sürükle-bırak destekli)": "Attach Image, Code, or Document (Drag & Drop supported)",
    "Masaüstü Ekran Görüntüsü Yakala → Vision LLM'e Ekle": "Capture Desktop Screenshot → Attach to Vision LLM",
    "Yanıtı yerel TTS ile sesli oku / durdur": "Read response aloud with local TTS / stop",
    "Bu sohbette ara (Enter: Sonraki • Esc: Kapat)...": "Search in this chat (Enter: Next • Esc: Close)...",
    "Sohbette ara (Ctrl+F)...": "Search in chat (Ctrl+F)...",
    "Tabloda filtrele...": "Filter table...",
    "Ham Kod": "Raw Code",
    "Tabloyu Gör": "View Table",
    "CSV Kaydet": "Save CSV",
    ".patch Kaydet": "Save .patch",
    "LaTeX Kopyala": "Copy LaTeX",
    "Kodu Düzenle": "Edit Code",
    "Kodu Gizle": "Hide Code",
    "Kodu Göster": "Show Code",
    "Onayla ve Çalıştır ▶": "Approve & Run ▶",
    "Reddet ✖": "Reject ✖",
    "Durdur ■": "Stop ■",
    "Çıktıyı Modele Gönder →": "Send Output to Model →",
    "Çıktıyı Göster": "Show Output",
    "Çıktıyı Gizle": "Hide Output",
    "Modele İletildi ✓": "Sent to Model ✓",
    "İletildi ✓": "Sent ✓",
    "🧠 Düşünce Süreci (Reasoning)": "🧠 Reasoning Process",
    "Gizle ▲": "Hide ▲",
    "Göster ▼": "Show ▼",
    "Düşünüyor...": "Thinking...",
    "Sohbeti yeniden adlandır": "Rename chat",
    "Bu sohbeti sil": "Delete this chat",
    "Mesajı düzenle ve buradan yeniden gönder": "Edit message and resend from here",
    "Bu mesajdan yeni sohbet dallandır (Fork)": "Fork new chat from this message",
    "Bu mesajı sil": "Delete this message",
    "Bu yanıtı yeniden üret": "Regenerate this response",
    "Bu yanıttan yeni sohbet dallandır (Fork)": "Fork new chat from this response",
    "Bu yanıtı sil": "Delete this response",

    # ---- Müzik Studio & Çekmece ----
    "Vokal Modu:": "Vocal Mode:",
    "✦ Otomatik (Prompttan Algıla)": "✦ Auto (Detect from Prompt)",
    "🎹 Enstrümantal / Sözsüz": "🎹 Instrumental / Wordless",
    "✨ Sözsüz Vokal Dokusu / Voice FX (Efekt & Tını)": "✨ Wordless Vocal Textures / Voice FX",
    "🎤 Kadın Vokal": "🎤 Female Vocals",
    "🎙 Erkek Vokal": "🎙 Male Vocals",
    "👥 Düet / Çok Sesli": "👥 Duet / Multi-Voice",
    "🎼 Atmosferik Koro": "🎼 Atmospheric Choir",
    "Referans Ses / Cover:": "Reference Audio / Cover:",
    "Ses Seç (--ref-audio)": "Select Audio (--ref-audio)",
    "Referans Modu:": "Reference Mode:",
    "🎵 Melodi & Akor Cover (Yeni Aranje)": "🎵 Melody & Chord Cover (Re-arrange)",
    "🎛 Stil & Enstrüman Referansı": "🎛 Style & Timbre Reference",
    "⏩ Parçayı Uzat (Extend)": "⏩ Extend Track",
    "🎨 Bölüm Yenile (Repaint)": "🎨 Repaint Section",
    "● Prompta Sadakat:": "● Prompt Fidelity:",
    "● Yaratıcılık & Doğaçlama:": "● Creativity & Variation:",
    "Çalınan Parça: —": "Now Playing: —",
    "📦 Müzik Model Paketi (Klasör):": "📦 Music Model Package (Folder):",
    "🎵 Ana Sentezleyici Quant (DiT / Turbo / CMF):": "🎵 Main Synthesizer Quant (DiT / Turbo / CMF):",
    "◆ Prompt & Beste LLM Quant (0.6B / 1.7B / 4B):": "◆ Prompt & Planner LLM Quant (0.6B / 1.7B / 4B):",
    "🎚 VAE / Audio Codec Dosyası:": "🎚 VAE / Audio Codec File:",
    "✨ Müzik & Enstrüman LoRA Eklentisi:": "✨ Music & Instrument LoRA Add-on:",
    "LoRA Yok (Standart Ton)": "No LoRA (Default Tone)",
    "Müzik Motoru:": "Music Engine:",
    "Otomatik (Paketten Algıla)": "Auto (Detect from Bundle)",
    "⚡ Paketi Bellekte Hazır Tut (Ön-Yükle)": "⚡ Preload Package into Memory",
    "✓ Paket Bellekte Hazır (Tekrar Ön-Yükle)": "✓ Package Preloaded (Warm Again)",
    "DiT Sentez GPU:": "DiT Synth GPU:",
    "Beste LLM GPU:": "Planner LLM GPU:",
    "Hedef Süre:": "Target Duration:",
    "DiT Adım:": "DiT Steps:",
    "Tempo (BPM):": "Tempo (BPM):",
    "Müzikal Ton:": "Musical Key:",
    "Varyasyon (Batch):": "Variations (Batch):",
    "1 Parça (Tek Çekim)": "1 Track (Single Take)",
    "2 Varyasyon (Suno A/B)": "2 Variations (A/B)",
    "4 Varyasyon (Stüdyo)": "4 Variations (Studio)",
    "VRAM Profili:": "VRAM Profile:",
    "Otomatik (En Hızlı — Önerilen)": "Auto (Fastest — Recommended)",
    "Düşük VRAM (8 GB Altı • Chunked)": "Low VRAM (< 8 GB • Chunked)",
    "Tam Performans (16+ GB)": "Full Performance (16+ GB)",
    "LLM Yok (Doğrudan Sentez)": "No LLM (Direct Synthesis)",
    "Dahili / Otomatik": "Built-in / Auto",
    "Dahili / Yok": "Built-in / None",
    "— (Müzik model paketi bulunamadı)": "— (No music model bundle found)",
    "Bellekteki yerel LLM ile profesyonel müzik stili istemi oluştur": "Generate a professional music style prompt using the loaded local LLM",
    "Yüklü yerel LLM ile bölümlü şarkı sözü yaz": "Write structured song lyrics using the loaded local LLM",
    "Sadakat, Yaratıcılık ve Adım sayısını aktif modelin resmi en kararlı ayarına sıfırla": "Reset Fidelity, Creativity, and Steps to the active model's official sweet-spot",
    "Bir müzik dosyasından ABC/MIDI Nota, Şarkı Sözü, Stil, BPM ve Ton çıkar": "Extract ABC/MIDI sheet music, lyrics, style, BPM, and key from an audio file",
    "Üretilen tüm müziklerin kaydedildiği klasörü aç": "Open output folder containing generated tracks",
    "Müzik motorunun canlı çalışma, başarım ve hata loglarını aç/kapat": "Toggle live music engine logs and diagnostics",
    "Sağdan kayarak açılan Model Paketi, Quant, Beste LLM ve Donanım panelini aç/kapat": "Toggle right-side Model Package, Quant, Planner LLM & Hardware drawer",
    "Tek Parçayı Döngüye Al (Kapalıysa sıradaki parçaya geçer)": "Loop single track (off = play next track)",
    "Ses Seviyesi": "Volume",
    "Rastgele Seed Üret": "Generate random seed",
    "Oynat / Duraklat": "Play / Pause",
    "Favori": "Favorite",
    "Prompt & Söz Detaylarını Göster/Gizle": "Show/Hide Prompt & Lyrics details",
    "Ayarları Sol Panele Yükle (Remix)": "Load track settings into left panel (Remix)",
    "Cover / Extend Referans Sesi Yap": "Use as Cover / Extend reference audio",
    "Dışa Aktar / İndir (WAV, MP3, OGG, FLAC)": "Export / Download (WAV, MP3, OGG, FLAC)",
    "Sil": "Delete",
    "Prompt & Parça Bilgisi:": "Prompt & Track Info:",
    "Promptu Kopyala": "Copy Prompt",
    "WAV — Kayıpsız Stüdyo Kalitesi (.wav)": "WAV — Lossless Studio Quality (.wav)",
    "MP3 — Yüksek Kalite 320 kbps (.mp3)": "MP3 — High Quality 320 kbps (.mp3)",
    "✨ MP3 Mastered — Dengeli Ses -14 LUFS (.mp3)": "✨ MP3 Mastered — Balanced -14 LUFS (.mp3)",
    "OGG — Vorbis Akış Kalitesi (.ogg)": "OGG — Vorbis Streaming Quality (.ogg)",
    "FLAC — Kayıpsız Sıkıştırılmış (.flac)": "FLAC — Lossless Compressed (.flac)",
    ">_ Müzik Motoru Logları (Canlı Süreç, Başarım & Hata Çıktısı)": ">_ Music Engine Logs (Live Process, Metrics & Errors)",

    # ---- Görsel Studio & Çekmece ----
    "Referans / Düzenleme görseli seçin veya sürükleyin": "Select or drag & drop a reference / edit image",
    "Seçili stil yok": "No style selected",
    "Temel Çözünürlük (Base Resolution):": "Base Resolution:",
    "FİLTRE PRESETLERİ": "FILTER PRESETS",
    "PARLAKLIK (BRIGHTNESS)": "BRIGHTNESS",
    "KONTRAST (CONTRAST)": "CONTRAST",
    "DOYGUNLUK (SATURATE)": "SATURATE",
    "SEPYA (SEPIA)": "SEPIA",
    "SİYAH-BEYAZ (GRAYSCALE)": "GRAYSCALE",
    "BULANIKLIK (BLUR)": "BLUR",
    "RENK TONU (HUE ROTATE)": "HUE ROTATE",
    "KESKİNLEŞTİR (SHARPEN)": "SHARPEN",
    "Çıktı Formatı:": "Output Format:",
    "Dosya Adlandırma:": "Filename:",
    "Prompttan": "Use Prompt",
    "Tarih-Saat": "Use Date",
    "📦 Görsel Model Paketi (Klasör):": "📦 Image Model Package (Folder):",
    "🎨 Ana Model / DiT Quant:": "🎨 Main Model / DiT Quant:",
    "◆ Dil / Metin Kodlayıcı (Qwen-VL / T5-XXL):": "◆ Language / Text Encoder (Qwen-VL / T5-XXL):",
    "🔤 CLIP-L Kodlayıcı:": "🔤 CLIP-L Encoder:",
    "🎚 VAE (Autoencoder):": "🎚 VAE (Autoencoder):",
    "✨ Stil / Karakter LoRA:": "✨ Style / Character LoRA:",
    "LoRA Yok": "No LoRA",
    "🔍 Upscaler Modeli (ESRGAN — Opsiyonel):": "🔍 Upscaler Model (ESRGAN — Optional):",
    "Dahili Lanczos 2x (Hızlı)": "Built-in Lanczos 2x (Fast)",
    "DiT / UNet GPU:": "DiT / UNet GPU:",
    "Text Enc. GPU:": "Text Encoder GPU:",
    "Adım (Steps):": "Steps:",
    "Örnekleyici:": "Sampler:",
    "Adet (Batch):": "Batch Count:",
    "1 Görsel": "1 Image",
    "2 Görsel": "2 Images",
    "3 Görsel": "3 Images",
    "4 Görsel": "4 Images",
    "Edit / Img2Img Gücü:": "Edit / Img2Img Strength:",
    "Otomatik (Modelin Yöntemi)": "Auto (Model Native)",
    "Otomatik Bellek Sığdırma (--auto-fit)": "Auto Memory Fit (--auto-fit)",
    "VAE Tiling (Yüksek çözünürlük / 8 GB VRAM koruması)": "VAE Tiling (High-res / 8 GB VRAM safety)",
    "Ağırlıkları RAM'e Taşı (--offload-to-cpu)": "Offload Weights to RAM (--offload-to-cpu)",
    "Canlı Adım Önizlemesi (--preview proj)": "Live Step Preview (--preview proj)",
    "— (Görsel model paketi bulunamadı)": "— (No image model bundle found)",
    "Bellekteki yerel LLM ile görsel istemi yaz/zenginleştir": "Write or enhance image prompt with the loaded local LLM",
    "Ortadaki tuvaldeki aktif görseli referans olarak al": "Use current canvas image as reference",
    "Görseli ekrana sığdırmak için tıklayın": "Click to fit image to canvas",
    "Tuvaldeki mevcut görsel üzerinde 2. istemle düzenleme / ekleme / çıkarma yap": "Edit, add, or remove elements on the current canvas image",
    "Tuvaldeki aktif görseli 2x (veya seçili ESRGAN ile) büyüt": "Upscale active canvas image 2x (or using selected ESRGAN model)",
    "Aktif görselin Prompt, Negatif İstem, Seed ve Çözünürlük ayarlarını sol panele yükle (Remix)": "Load active image's Prompt, Negative, Seed & Size into left panel (Remix)",
    "Tuvaldeki görseli Video Studio'ya I2V Başlangıç Karesi olarak gönder": "Send canvas image to Video Studio as I2V Start Frame",
    "Kompozisyon Izgarası (Üçler Kuralı)": "Composition Grid (Rule of Thirds)",
    "Tuval Zeminini Değiştir (Koyu / Dama / Açık)": "Cycle Canvas Background (Dark / Checker / Light)",
    "Üretilen görseller klasörünü aç": "Open generated images folder",
    "Bilgisayardan bir görsel açıp tuvalde filtrele veya Magic Edit ile düzenle": "Import an image from disk to filter or Magic Edit",
    "Ekrana Sığdır (Zoom Sıfırla)": "Fit to View (Reset Zoom)",
    "Görseli Dışa Aktar / Kaydet (Aktif filtreler dahil)": "Export / Save Image (including active filters)",
    "Orijinal ile Karşılaştır (Aktifken filtreler geçici gizlenir)": "Compare with Original (temporarily hides filters)",
    "Aktif Görseli Sil": "Delete Active Image",
    ">_ Görsel Motoru Logları (sd-cli / Cortiq)": ">_ Image Engine Logs (sd-cli / Cortiq)",

    # ---- Video Studio & Çekmece ----
    "✦ Metinden Video (T2V)": "✦ Text-to-Video (T2V)",
    "🖼 Görselden Video (I2V)": "🖼 Image-to-Video (I2V)",
    "🎞 İlk + Son Kare (FLF2V)": "🎞 First + Last Frame (FLF2V)",
    "🔊 Sesten Video (S2V)": "🔊 Sound-to-Video (S2V)",
    "Başlangıç Karesi (Init Image) seçin veya sürükleyin": "Select or drag & drop Start Frame (Init Image)",
    "Bitiş Karesi (End Image) seçin veya sürükleyin": "Select or drag & drop End Frame (End Image)",
    "Yönlendirici Ses Dosyası (.wav / .mp3) seçin": "Select driving audio track (.wav / .mp3)",
    "Seçili kamera / stil yok": "No camera / style selected",
    "KAMERA HAREKETİ": "CAMERA MOTION",
    "SİNEMATİK ATMOSFER": "CINEMATIC ATMOSPHERE",
    "Çözünürlük (480p Hızlı / 720p HD):": "Resolution (480p Fast / 720p HD):",
    "Hızlı Süre Seçimi (Kare otomatik hizalanır):": "Quick Duration (auto-aligns frame count):",
    "2 sn": "2 sec", "3 sn": "3 sec", "4 sn": "4 sec", "5 sn": "5 sec",
    "Kare:": "Frames:",
    "Çıktı Video Formatı:": "Output Video Format:",
    "Video Seçilmedi": "No Video Selected",
    "📦 Video Model Paketi (Klasör):": "📦 Video Model Package (Folder):",
    "🎬 Ana Video DiT Quant (Low-Noise / Ana):": "🎬 Main Video DiT Quant (Low-Noise / Base):",
    "⚡ High-Noise DiT (Wan 2.2 MoE — Opsiyonel):": "⚡ High-Noise DiT (Wan 2.2 MoE — Optional):",
    "◆ Metin Kodlayıcı (UMT5-XXL / T5 / LLaVA):": "◆ Text Encoder (UMT5-XXL / T5 / LLaVA):",
    "🎚 3D Video VAE:": "🎚 3D Video VAE:",
    "👁 CLIP Vision (I2V / FLF2V):": "👁 CLIP Vision (I2V / FLF2V):",
    "🔊 Audio VAE (LTX-2 / S2V — Opsiyonel):": "🔊 Audio VAE (LTX-2 / S2V — Optional):",
    "✨ Hareket / Hızlandırma LoRA (LightX2V / Stil):": "✨ Motion / Speed LoRA (LightX2V / Style):",
    "Video Motoru:": "Video Engine:",
    "Yok / Tek DiT": "None / Single DiT",
    "Yok (Sadece T2V)": "None (T2V Only)",
    "Yok": "None",
    "Uzamsal VAE Tiling (--vae-tiling)": "Spatial VAE Tiling (--vae-tiling)",
    "Zamansal VAE Tiling (--temporal-tiling)": "Temporal VAE Tiling (--temporal-tiling)",
    "— (Video model paketi bulunamadı)": "— (No video model bundle found)",
    "Bellekteki yerel LLM ile sinematik video istemi oluştur": "Generate a cinematic video prompt with the loaded local LLM",
    "O anki video karesini PNG kaydet, I2V yap veya Görsel Studio'ya gönder": "Save current frame as PNG, use as I2V start frame, or send to Photo Studio",
    "💾 PNG Olarak Kaydet": "💾 Save as PNG",
    "🖼 I2V Başlangıç Karesi Yap": "🖼 Use as I2V Start Frame",
    "🎨 Görsel Studio'da Aç & Düzenle": "🎨 Open & Edit in Photo Studio",
    "MP4 — H.264 Evrensel Video (.mp4)": "MP4 — H.264 Universal Video (.mp4)",
    "WebM — VP9 Web Videosu (.webm)": "WebM — VP9 Web Video (.webm)",
    "GIF — Hareketli Paylaşım (.gif)": "GIF — Animated Shareable (.gif)",
    "Üretilen videolar klasörünü aç": "Open generated videos folder",
    "Bilgisayardan bir video açıp oynat, kare yakala veya dönüştür": "Import a video from disk to play, capture frames, or convert",
    "Önceki Video": "Previous Video",
    "Sonraki Video": "Next Video",
    "Döngüde Oynat": "Loop Playback",
    "Oynatma Hızı": "Playback Speed",
    "Harici Video Oynatıcıda Aç": "Open in External Video Player",
    "Aktif Videoyu Sil": "Delete Active Video",
    ">_ Video Motoru Logları (sd.cpp Video / ltx.cpp / Cortiq)": ">_ Video Engine Logs (sd.cpp Video / ltx.cpp / Cortiq)",

    # ---- Hugging Face & Sunucu & Sol Kart ----
    "GGUF, SafeTensors, CMF ve Quant (Q4/Q6/Q8/BF16) farklarını göster": "Show GGUF, SafeTensors, CMF and Quant (Q4/Q6/Q8/BF16) guide",
    "Sistem RAM önbelleğini temizle (sudo)": "Clear system RAM page cache (sudo)",
    "Model yüklenirken veya bellekteyken RAM önbelleği temizlenemez": "Cannot drop RAM cache while a model is loading or loaded",
    "Model bellekte aktif; RAM temizlemek için önce modeli boşaltın": "Model is loaded; unload it first to drop RAM cache",
    "Bellekte Model Yok": "No Model Loaded",
    "○ Bellekte Model Yok": "○ No Model Loaded",
    "● Sunucu Aktif": "● Server Active",
    "○ Sunucu Bağlanamadı": "○ Server Offline",
    "⏳ Model Yükleniyor...": "⏳ Loading Model...",
    "Sunucu otomatik olarak çalışır. Gelen tüm yerel/ağ HTTP talepleri, model olayları ve hatalar burada anlık listelenir...": "Server starts automatically. All incoming local/LAN HTTP requests, model events, and errors appear here live...",

    # ---- Sohbet Kartları, Analizör, Stüdyo & Pro Araçlar ----
    "▶ Çalıştır (Python)": "▶ Run (Python)",
    "🌐 Canlı Önizle": "🌐 Live Preview",
    "HTML/CSS/JS kodunu sistem tarayıcısında canlı olarak aç": "Open HTML/CSS/JS live in your system browser",
    "🌐 Açıldı ✓": "🌐 Opened ✓",
    "⏳ Çalışıyor...": "⏳ Running...",
    "▶ Tekrar Çalıştır": "▶ Run Again",
    "✦ Canlı SVG Önizleme": "✦ Live SVG Preview",
    "Değişikliği Uygula ✓": "Apply Changes ✓",
    "⚠ SVG kodu geçersiz veya eksik. 'Kodu Düzenle' ile kontrol edebilirsiniz.": "⚠ SVG code is invalid or incomplete. Check it with 'Edit Code'.",
    "▶ Tekrar İzle": "▶ Replay",
    "Kodu Gör": "View Code",
    "Kalınlık:": "Width:",
    "Yeniden Çiz ✓": "Redraw ✓",
    "Modele Gönder (Vision Eki) →": "Send to Model (Vision Attachment) →",
    "⚠ Geçerli Paint JSON komutu bulunamadı.": "⚠ No valid Paint JSON command found.",
    "📊 MERMAID DİYAGRAM": "📊 MERMAID DIAGRAM",
    "Çalışıyor...": "Running...",
    "Aktif sohbet içinde ara (Ctrl+F)": "Search in active chat (Ctrl+F)",
    "Güvenli Otonom: Okuma/teşhis komutlarını ajan kendi çalıştırır; sudo ve yıkıcı komutlarda sorar.": "Safe Autonomous: Agent runs read-only/diagnostic commands automatically; asks before sudo or destructive commands.",
    "Algılanan Stil / Prompt:": "Detected Style / Prompt:",
    "Çıkarılan Vokal / Şarkı Sözleri:": "Extracted Vocals / Lyrics:",
    "ABC Nota & Akor Çıktısı (SheetSage2):": "ABC Notation & Chords (SheetSage2):",
    "🎹 .mid (MIDI) Dışa Aktar": "🎹 Export .mid (MIDI)",
    "⏳ Analiz başlatılıyor...": "⏳ Starting analysis...",
    "✓ Analiz tamamlandı.": "✓ Analysis complete.",
    "✨ Yerel LLM müzik istemi / söz yazıyor...": "✨ Local LLM is writing music prompt / lyrics...",
    "✓ AI müzik tarzı istemi oluşturuldu.": "✓ AI music style prompt generated.",
    "✓ AI şarkı sözleri oluşturuldu.": "✓ AI song lyrics generated.",
    "✓ Ses analizi (Stil / Söz / BPM / Ton) Müzik Studio'ya aktarıldı.": "✓ Audio analysis (Style / Lyrics / BPM / Key) sent to Music Studio.",
    "⏳ Paket belleğe ön-yükleniyor...": "⏳ Preloading bundle into memory...",
    "🎛 Model & Sentez Ayarları": "🎛 Model & Synthesis Settings",
    "Ölçü (Time Sig):": "Time Signature:",
    "Otomatik (Modelin Kararı)": "Auto (Model Choice)",
    "— (Paket seçilmedi)": "— (No bundle selected)",
    "◆ Paket: Kurulu müzik modeli bulunamadı": "◆ Bundle: No installed music model found",
    "Modeller veya Hugging Face sekmesinden müzik modeli ekleyin.": "Add a music model from the Models or Hugging Face tab.",
    "Parçayı Sil": "Delete Track",
    ".mid İndir": "Save .mid",
    "Görseli Sil": "Delete Image",
    "Aktif görseli nasıl silmek istiyorsunuz?": "How would you like to delete the active image?",
    "⚠ Video Studio'ya göndermek için önce tuvalde bir görsel seçin.": "⚠ Select an image on the canvas first to send to Video Studio.",
    "Referans görsel ekle veya sürükle (1–4 görsel karma)": "Add or drag reference images (1–4 image mix)",
    "⚠ En fazla 4 referans görsel eklenebilir.": "⚠ Up to 4 reference images can be added.",
    "Referans görseller temizlendi.": "Reference images cleared.",
    "⚠ Önce tuvalde bir görsel açık olmalıdır.": "⚠ An image must be open on the canvas first.",
    "ℹ Tuvaldeki görsel zaten referans listesinde ekli.": "ℹ Canvas image is already in the reference list.",
    "✨ Yerel LLM görsel istemi yazıyor...": "✨ Local LLM is writing an image prompt...",
    "✓ AI görsel istemi oluşturuldu.": "✓ AI image prompt generated.",
    "🎛 Görsel Model & Sentez": "🎛 Image Model & Synthesis",
    "✨ Stil / Karakter LoRA (Çoklu Yığın):": "✨ Style / Character LoRA (Multi-Stack):",
    "◆ Paket: Görsel modeli bulunamadı": "◆ Bundle: No image model found",
    "Ayarlar -> Model Dizinleri veya Hugging Face'ten görsel modeli ekleyin.": "Add an image model from Settings → Model Directories or Hugging Face.",
    "🎨 Görsel (Photo)": "🎨 Image (Photo)",
    "🎵 Müzik (Music)": "🎵 Music",
    "Örn: My SQLite / Obsidian": "e.g., My SQLite / Obsidian",
    "◆ Paket: Video modeli bulunamadı": "◆ Bundle: No video model found",
    "Kurulu motorlar hazır: sd.cpp Video (Vulkan/CPU), ltx.cpp (Vulkan/CPU), Cortiq CMF": "Installed engines ready: sd.cpp Video (Vulkan/CPU), ltx.cpp (Vulkan/CPU), Cortiq CMF",
    "Video oynatıldı (Harici oynatıcı ile açabilirsiniz)": "Video ready (you can also open in an external player)",
    "ℹ Bu bileşen için Modeller -> 'HF'de Varyasyon Tara' butonunu kullanabilirsiniz.": "ℹ For this component, use Models → 'Scan Variants on HF'.",
    "✓ Görsel Studio'dan aktarılan görsel I2V Başlangıç Karesi olarak atandı.": "✓ Image from Photo Studio assigned as I2V Start Frame.",
    "⚠ Kare yakalamak için önce tuvalde bir video açın.": "⚠ Open a video on the canvas first to capture a frame.",
    "✓ Yakalanan kare I2V Başlangıç Karesi olarak atandı.": "✓ Captured frame assigned as I2V Start Frame.",
    "Aktif videoyu nasıl silmek istiyorsunuz?": "How would you like to delete the active video?",
    "✨ Yerel LLM sinematik video istemi yazıyor...": "✨ Local LLM is writing a cinematic video prompt...",
    "✓ AI video istemi oluşturuldu.": "✓ AI video prompt generated.",
    "⚠ Sağ panelden bir video modeli seçin (veya Hugging Face'ten Wan 2.2 / LTX-2 indirin).": "⚠ Select a video model from the right panel (or download Wan 2.2 / LTX-2 from Hugging Face).",
    "⚠ Lütfen bir sahne/hareket istemi girin.": "⚠ Please enter a scene/motion prompt.",
    "Video sentezi başlatılıyor...": "Starting video synthesis...",
    "Görsel sentezi başlatılıyor...": "Starting image synthesis...",
    "Müzik sentezi başlatılıyor...": "Starting music synthesis...",
    "⚠ Sağ panelden bir görsel modeli seçin.": "⚠ Select an image model from the right panel.",
    "⚠ Lütfen bir pozitif istem veya stil seçin.": "⚠ Please enter a positive prompt or choose a style.",
    "⚠ Düzenleme için önce tuvalde bir görsel olmalı (üretin veya İçe Aktar ile açın).": "⚠ An image must be on the canvas to edit (generate or Import one first).",
    "⚠ Düzenleme için sağ panelden bir görsel modeli seçin.": "⚠ Select an image model from the right panel to edit.",
    "⚠ Büyütmek için önce tuvalde bir görsel seçin.": "⚠ Select an image on the canvas first to upscale.",
    "🔍 Görsel 2x büyütülüyor...": "🔍 Upscaling image 2x...",
    "⚠ Lütfen sağdaki Model Paneli'nden bir müzik modeli seçin.": "⚠ Please select a music model from the right Model Panel.",
    "⚠ Lütfen sol kutuya bir müzik tarzı/prompt veya şarkı sözü girin.": "⚠ Please enter a music style/prompt or lyrics on the left.",
    "Süreyi Uygula": "Apply Duration",
    "Şablon ▾": "Template ▾",
    "AI Söz": "AI Lyrics",
    "Repaint aralığını temizle": "Clear repaint range",
    "Seçili A-B aralığını Bölüm Yenile (Repaint) hedefi olarak sol panele aktar": "Send selected A-B range to left panel as Repaint target",
    "📱 Telefon / Tablet Uzaktan Kumanda (Web UI)": "📱 Phone / Tablet Mobile Web Remote",
    "🌐 Tarayıcıda Aç": "🌐 Open in Browser",
}

# Dinamik metinler için sıralı parça eşleştirmeleri (yalnızca UI metinlerinde & loglarda kullanılır)
TR_TO_EN_SUBSTR = [
    ("Tuval Boş", "Canvas Empty"),
    ("Kayıt Klasörü:", "Output Folder:"),
    ("Çalınan Parça:", "Now Playing:"),
    ("Tahmini Video Süresi:", "Estimated Duration:"),
    ("Durum:", "Status:"),
    ("◆ Paket:", "◆ Bundle:"),
    ("Aktif Quant:", "Active Quant:"),
    ("Aktif:", "Active:"),
    ("İdeal:", "Ideal:"),
    ("Maks Süre:", "Max Length:"),
    ("Maks:", "Max:"),
    ("Seçili (", "Selected ("),
    ("✓ Hazır (", "✓ Ready ("),
    ("Eksik Bileşen — Modeller sekmesinden tamamlayın", "Missing Components — Complete from Models tab"),
    ("(Model İdeali)", "(Model Ideal)"),
    ("(Serbest)", "(Free)"),
    ("(Yüksek Sadakat)", "(High Fidelity)"),
    ("(Çok Sıkı)", "(Strict)"),
    ("(Kararlı / Sade)", "(Stable / Clean)"),
    ("(Deneysel / Doğaçlama)", "(Experimental)"),
    ("• Adım ", "• Step "),
    ("adım", "steps"),
    ("kare @", "frames @"),
    (" sn", " s"),
    (" dk", " min"),
    (" quant)", " quants)"),
    ("Ana Quant", "Main Quants"),
    ("Yalnızca Bu Bilgisayar", "Localhost Only"),
    ("Yerel Ağ IP:", "Local LAN IP:"),
    ("● Sunucu Aktif", "● Server Active"),
    ("● Model Yüklü:", "● Model Loaded:"),
    ("Bağlam:", "Context:"),
    ("belge (", "docs ("),
    ("parça)", "chunks)"),
    ("Referans:", "Reference:"),
    ("filtresini uygula", "filter preset"),
    ("Otonom (Modelin Kararı", "Auto (Model Choice"),
    ("Kısa Loop", "Short Loop"),
    ("Standart Demo", "Standard Demo"),
    ("Tam Parça", "Full Track"),
    ("Uzun Parça", "Long Track"),
    ("Genişletilmiş", "Extended"),
    ("Maksimum", "Maximum"),
    (" — Maks)", " — Max)"),
    ("Model Seçilmedi", "No Model Selected"),
]

# Konsol / Motor logları için güvenli TR -> EN çeviri eşleştirmeleri
LOG_TR_TO_EN = [
    ("Hibrit API Sunucusu (OpenAI + Ollama) aktif ->", "Hybrid API Server (OpenAI + Ollama) active ->"),
    ("Bellekte yüklü dil modeli yok. Modeller sekmesinden yükleyin.", "No LLM loaded in memory. Load one from the Models tab."),
    ("Model yükleniyor", "Loading model"),
    ("Model bellekte hazır", "Model ready in memory"),
    ("Yüklü model bellekten boşaltılıyor...", "Unloading model from memory..."),
    ("Model bellekten boşaltıldı.", "Model unloaded from memory."),
    ("Cortiq CMF yükleniyor", "Loading Cortiq CMF"),
    ("RAM temizlendi", "RAM cache cleared"),
    ("yetim model süreci sonlandırıldı", "orphan model processes terminated"),
    ("kazanıldı", "freed"),
    ("GitHub API kontrol ediliyor...", "Checking GitHub API..."),
    ("Sürüm denetimi tamamlandı.", "Version check completed."),
    ("Başlatıldı:", "Started:"),
    ("Temel motorlar", "Core engines"),
    ("Video motorları", "Video engines"),
    ("Müzik motorları", "Music engines"),
    ("kuruluyor...", "installing..."),
    ("hazırlanıyor", "preparing"),
    ("başlatılıyor", "starting"),
    ("parça üretildi", "track(s) generated"),
    ("görsel üretildi", "image(s) generated"),
    ("Video üretildi", "Video generated"),
    ("Üretim kullanıcı tarafından durduruldu.", "Generation stopped by user."),
    ("Üretim durduruldu.", "Generation stopped."),
    ("Yüksek çözünürlük / VRAM koruması", "High-res / VRAM protection"),
    ("otomatik etkinleştirildi.", "automatically enabled."),
    ("Referans Düzenleme", "Reference Edit"),
    ("Görselden Düzenleme", "Image-to-Image Edit"),
    ("Sohbet / Yerel", "Chat / Local"),
    ("bağlantıyı kapattı.", "closed the connection."),
    ("Yetkisiz API anahtarı", "Unauthorized API key"),
    ("Sunucu aktif (henüz model yüklü değil)", "Server active (no model loaded yet)"),
    ("adım", "steps"),
    ("sn", "s"),
]


def translate_ui_text(text: str) -> str:
    """Türkçe arayüz metnini aktif dil EN ise İngilizceye çevirir (TR ise aynen bırakır)."""
    if not text or i18n.current_lang != "en":
        return text
    if text in TR_TO_EN_EXACT:
        return TR_TO_EN_EXACT[text]
    out = text
    for tr_p, en_p in TR_TO_EN_SUBSTR:
        if tr_p in out:
            out = out.replace(tr_p, en_p)
    # Özel: "'Vivid' filtresini uygula" -> "Apply 'Vivid' filter"
    m_f = re.match(r"^'([^']+)'\s+filter preset$", out)
    if m_f:
        out = f"Apply '{m_f.group(1)}' filter"
    return out


_CACHED_JSON_LOG_PHRASES = None


def _get_log_phrase_pairs() -> list:
    """lang/en.json içindeki logs.phrases sözlüğünü (uzundan kısaya) yerleşik LOG_TR_TO_EN ile birleştirir."""
    global _CACHED_JSON_LOG_PHRASES
    if _CACHED_JSON_LOG_PHRASES is None:
        merged = {}
        try:
            sec = i18n.get_section("logs.phrases", "en")
            if isinstance(sec, dict):
                merged.update({str(k): str(v) for k, v in sec.items() if k and v})
        except Exception:
            pass
        for tr_p, en_p in LOG_TR_TO_EN:
            merged.setdefault(tr_p, en_p)
        _CACHED_JSON_LOG_PHRASES = sorted(merged.items(), key=lambda kv: len(kv[0]), reverse=True)
    return _CACHED_JSON_LOG_PHRASES


def translate_log_text(line: str) -> str:
    """Konsol/log satırlarındaki Türkçe uygulama mesajlarını aktif dil EN ise İngilizceye çevirir."""
    if not line or i18n.current_lang != "en":
        return line
    # Ham C++ / CLI komut çıktısına dokunma
    if line.startswith("$ ") or line.startswith("[sd-cli]") or line.startswith("[llama]"):
        return line
    out = line
    for tr_p, en_p in _get_log_phrase_pairs():
        if tr_p in out:
            out = out.replace(tr_p, en_p)
    return out


class UIAutoTranslator(QObject):
    """
    Tüm PyQt6 widget ağacını (Label, Button, CheckBox, ComboBox, TabWidget, SpinBox,
    ProgressBar, Menu ve TÜM ToolTip'ler) kayıpsız biçimde TR <-> EN arasında canlı çevirir.
    """
    def __init__(self, root_window: QWidget, parent=None):
        super().__init__(parent)
        self.root_window = root_window
        self._busy = False
        i18n.language_changed.connect(self.retranslate_all)

    def _sync_prop_str(self, obj, prop_tr: str, prop_en: str, getter, setter):
        cur = getter()
        if not cur:
            return
        cur_lang = i18n.current_lang
        orig_tr = obj.property(prop_tr)
        last_en = obj.property(prop_en)

        if cur_lang == "en":
            # Eğer metin dışarıdan yeni bir Türkçe metinle güncellendiyse orijinali güncelle
            if orig_tr is None or (cur != last_en and cur != orig_tr):
                orig_tr = cur
                obj.setProperty(prop_tr, orig_tr)
            en_val = translate_ui_text(str(orig_tr))
            if en_val != orig_tr:
                obj.setProperty(prop_en, en_val)
                if cur != en_val:
                    setter(en_val)
        else:
            if orig_tr is not None and last_en is not None and cur == last_en and cur != orig_tr:
                setter(str(orig_tr))

    def translate_widget(self, w: QWidget):
        if w is None:
            return
        # 1) Her widget'ın Tooltip'i
        if w.toolTip():
            self._sync_prop_str(w, "_i18n_tip_tr", "_i18n_tip_en", w.toolTip, w.setToolTip)

        # 2) Widget türüne göre güvenli metin çevirisi (kullanıcı metin kutularına ASLA dokunma!)
        if isinstance(w, (QLineEdit, QTextEdit)):
            if w.placeholderText():
                self._sync_prop_str(w, "_i18n_ph_tr", "_i18n_ph_en", w.placeholderText, w.setPlaceholderText)
            return

        if isinstance(w, QLabel):
            # Dosya yolu / mono-path gibi dinamik alanları bozma; yalnızca eşleşenleri çevir
            self._sync_prop_str(w, "_i18n_txt_tr", "_i18n_txt_en", w.text, w.setText)

        elif isinstance(w, QAbstractButton):
            self._sync_prop_str(w, "_i18n_txt_tr", "_i18n_txt_en", w.text, w.setText)

        elif isinstance(w, QComboBox):
            cnt = w.count()
            if cnt > 0:
                saved_tr = w.property("_i18n_cb_tr") or {}
                saved_en = w.property("_i18n_cb_en") or {}
                w.blockSignals(True)
                for i in range(cnt):
                    cur_txt = w.itemText(i)
                    if not cur_txt:
                        continue
                    if i18n.current_lang == "en":
                        if i not in saved_tr or (cur_txt != saved_en.get(i) and cur_txt != saved_tr.get(i)):
                            saved_tr[i] = cur_txt
                        en_txt = translate_ui_text(saved_tr[i])
                        if en_txt != saved_tr[i]:
                            saved_en[i] = en_txt
                            if cur_txt != en_txt:
                                w.setItemText(i, en_txt)
                    else:
                        if i in saved_tr and cur_txt == saved_en.get(i):
                            w.setItemText(i, saved_tr[i])
                w.blockSignals(False)
                w.setProperty("_i18n_cb_tr", saved_tr)
                w.setProperty("_i18n_cb_en", saved_en)

        elif isinstance(w, QProgressBar):
            if w.format():
                self._sync_prop_str(w, "_i18n_fmt_tr", "_i18n_fmt_en", w.format, w.setFormat)

        elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
            if w.specialValueText():
                self._sync_prop_str(w, "_i18n_sp_tr", "_i18n_sp_en", w.specialValueText, w.setSpecialValueText)
            if w.prefix():
                self._sync_prop_str(w, "_i18n_px_tr", "_i18n_px_en", w.prefix, w.setPrefix)
            if w.suffix():
                self._sync_prop_str(w, "_i18n_sx_tr", "_i18n_sx_en", w.suffix, w.setSuffix)

        elif isinstance(w, QMenu):
            for act in w.actions():
                if act.text():
                    self._sync_prop_str(act, "_i18n_act_tr", "_i18n_act_en", act.text, act.setText)

        w.setProperty("_i18n_lang", i18n.current_lang)

    def translate_subtree(self, root: QWidget):
        if root is None:
            return
        self.translate_widget(root)
        for child in root.findChildren(QWidget):
            self.translate_widget(child)

    def retranslate_all(self):
        if self._busy:
            return
        self._busy = True
        try:
            self.translate_subtree(self.root_window)
            app = QApplication.instance()
            if app:
                for tl in app.topLevelWidgets():
                    if tl is not self.root_window:
                        self.translate_subtree(tl)
        finally:
            self._busy = False

    def eventFilter(self, obj, event):
        et = event.type()
        if et == QEvent.Type.ToolTip and isinstance(obj, QWidget):
            if obj.toolTip():
                self._sync_prop_str(obj, "_i18n_tip_tr", "_i18n_tip_en", obj.toolTip, obj.setToolTip)
        elif et == QEvent.Type.Show and isinstance(obj, (QMenu, QDialog, QFrame)):
            if not self._busy and obj.property("_i18n_lang") != i18n.current_lang:
                self._busy = True
                try:
                    self.translate_subtree(obj)
                finally:
                    self._busy = False
        return False
