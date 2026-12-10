#!/usr/bin/env bash
set -e
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
cd "$SCRIPT_DIR"

if [ -w "$SCRIPT_DIR" ]; then
    VENV_DIR="$SCRIPT_DIR/venv"
else
    VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/linux-ai-studio/venv"
    mkdir -p "$(dirname "$VENV_DIR")"
fi
VENV_PY="$VENV_DIR/bin/python3"

LOG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/linux_ai_studio"
mkdir -p "$LOG_DIR"
STARTUP_LOG="$LOG_DIR/startup.log"

run_setup_step() {
    if [ ! -x "$VENV_PY" ]; then
        echo "[+] Sanal ortam (venv) oluşturuluyor: $VENV_DIR"
        rm -rf "$VENV_DIR"
        python3 -m venv "$VENV_DIR"
    fi
    if ! "$VENV_PY" -c "import PyQt6.QtWidgets, PyQt6.QtMultimedia, PyQt6.QtSvg, requests, psutil, yaml, markdown, PIL, numpy" 2>/dev/null; then
        echo "[+] Eksik Python paketleri kuruluyor..."
        "$VENV_PY" -m pip install --upgrade pip
        "$VENV_PY" -m pip install -r "$SCRIPT_DIR/requirements.txt"
    fi
}

NEED_SETUP=0
if [ ! -x "$VENV_PY" ] || ! "$VENV_PY" -c "import PyQt6.QtWidgets, PyQt6.QtMultimedia, PyQt6.QtSvg, requests, psutil, yaml, markdown, PIL, numpy" 2>/dev/null; then
    NEED_SETUP=1
fi

if [ "$NEED_SETUP" = "1" ]; then
    if [ ! -t 1 ] && command -v zenity >/dev/null 2>&1; then
        (
            run_setup_step >>"$STARTUP_LOG" 2>&1
        ) | zenity --progress --pulsate --auto-close --no-cancel             --title="Linux AI Studio"             --text="İlk kurulum: Python bağımlılıkları hazırlanıyor (PyQt6, NumPy, Pillow)...
Bu işlem yalnızca ilk açılışta 1 kez yapılır." 2>/dev/null || run_setup_step >>"$STARTUP_LOG" 2>&1
    else
        if [ ! -t 1 ] && command -v notify-send >/dev/null 2>&1; then
            notify-send "Linux AI Studio" "İlk kurulum yapılıyor, Python bağımlılıkları indiriliyor..." 2>/dev/null || true
        fi
        run_setup_step
    fi
fi

if [ -z "$QT_QPA_PLATFORM" ]; then
    export QT_QPA_PLATFORM="xcb;wayland"
fi
if [ -z "$QT_LOGGING_RULES" ]; then
    export QT_LOGGING_RULES="qt.multimedia.ffmpeg=false;qt.qpa.services=false"
fi
export PYTHONFAULTHANDLER=1
export NO_PROXY="127.0.0.1,localhost"
export no_proxy="127.0.0.1,localhost"

if [ ! -t 1 ]; then
    exec "$VENV_PY" "$SCRIPT_DIR/main.py" "$@" >>"$STARTUP_LOG" 2>&1
else
    exec "$VENV_PY" "$SCRIPT_DIR/main.py" "$@"
fi
