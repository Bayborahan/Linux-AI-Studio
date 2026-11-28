#!/usr/bin/env bash
set -e

SRC_DIR="$1"
if [ -z "$SRC_DIR" ] || [ ! -d "$SRC_DIR" ]; then
    echo "Kullanım: ./engines/import_native_bins.sh \"/derlenmis/ikililerin/bulundugu/klasor\""
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "[+] Kaynak klasörden native ikililer dağıtılıyor: $SRC_DIR"

mkdir -p "$SCRIPT_DIR/LLM/vulkan"
mkdir -p "$SCRIPT_DIR/Photo/vulkan"
mkdir -p "$SCRIPT_DIR/Cortiq"
mkdir -p "$SCRIPT_DIR/Music_TTS"/{ace_step,yue2,levo2,heartmula,minimax_music,audio_tools}

copy_match() {
    local dst="$1"
    shift
    local copied=0
    for pat in "$@"; do
        for f in "$SRC_DIR"/$pat; do
            if [ -e "$f" ] || [ -L "$f" ]; then
                cp -a "$f" "$dst/"
                copied=$((copied + 1))
            fi
        done
    done
    # Ortak libggml*.so kütüphanelerini de motor klasörüne kopyala (bağımsız çalışma için)
    if [ "$copied" -gt 0 ]; then
        for lib in "$SRC_DIR"/libggml*.so*; do
            if [ -e "$lib" ] || [ -L "$lib" ]; then
                cp -a "$lib" "$dst/"
            fi
        done
    fi
    echo "  • $(basename "$dst"): $copied motor dosyası + libggml*.so aktarıldı"
}

# 1. ACE-Step
copy_match "$SCRIPT_DIR/Music_TTS/ace_step" "ace-lm" "ace-server" "ace-synth" "ace-understand"

# 2. YuE 2
copy_match "$SCRIPT_DIR/Music_TTS/yue2" "yue-plan" "yue-server" "yue-synth" "yue-tokenize" "yue-transcribe"

# 3. LeVo 2
copy_match "$SCRIPT_DIR/Music_TTS/levo2" "levo-cantor" "levo-cli" "levo-quantize" "levo-render" "liblevo*.so*" "levo2_bin"

# 4. HeartMuLa
copy_match "$SCRIPT_DIR/Music_TTS/heartmula" "mula-cli"

# 5. MiniMax Music 3
copy_match "$SCRIPT_DIR/Music_TTS/minimax_music" "mm-server" "mm-synth"

# 6. Yardımcı ses / whisper / codec araçları
copy_match "$SCRIPT_DIR/Music_TTS/audio_tools" "audiocpp_cli" "audiocpp_libs" "whisper-cli" "mp3-codec" "neural-codec" "quantize"

# 7. LLM, Photo ve Cortiq (varsa)
copy_match "$SCRIPT_DIR/LLM/vulkan" "llama-server" "llama-cli"
copy_match "$SCRIPT_DIR/Photo/vulkan" "sd-cli" "sd-server" "sd" "realesrgan"
if [ -f "$SRC_DIR/cortiq" ]; then
    cp -a "$SRC_DIR/cortiq" "$SCRIPT_DIR/Cortiq/"
    chmod +x "$SCRIPT_DIR/Cortiq/cortiq"
    echo "  • Cortiq: cortiq ikilisi aktarıldı"
fi

echo ""
echo "[✓] Tüm native motorlar .venv olmadan kendi klasörlerine yerleştirildi!"
