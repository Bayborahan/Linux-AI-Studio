#!/usr/bin/env bash
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Geliştirme klasörü yazılabilirse yerel ./venv, sistem kurulumunda (/opt) kullanıcı dizini kullanılır
if [ -w "$SCRIPT_DIR" ]; then
    VENV_DIR="$SCRIPT_DIR/venv"
else
    VENV_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/linux-ai-studio/venv"
    mkdir -p "$(dirname "$VENV_DIR")"
fi
VENV_PY="$VENV_DIR/bin/python3"

if [ ! -x "$VENV_PY" ]; then
    echo "[+] Sanal ortam (venv) oluşturuluyor: $VENV_DIR"
    rm -rf "$VENV_DIR"
    python3 -m venv "$VENV_DIR"
fi

if ! "$VENV_PY" -c "import PyQt6.QtWidgets, PyQt6.QtMultimedia, PyQt6.QtSvg, requests, psutil, yaml, markdown, PIL" 2>/dev/null; then
    echo "[+] Eksik Python paketleri kuruluyor..."
    "$VENV_PY" -m pip install --upgrade pip
    "$VENV_PY" -m pip install -r "$SCRIPT_DIR/requirements.txt"
fi

if [ -z "$QT_QPA_PLATFORM" ]; then
    export QT_QPA_PLATFORM="xcb;wayland"
fi
export PYTHONFAULTHANDLER=1
export NO_PROXY="127.0.0.1,localhost"
export no_proxy="127.0.0.1,localhost"
exec "$VENV_PY" "$SCRIPT_DIR/main.py" "$@"
