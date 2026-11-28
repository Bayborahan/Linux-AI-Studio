#!/usr/bin/env bash
set -e
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p ~/.local/share/applications
mkdir -p ~/.local/share/icons/hicolor

cp -r "$PROJECT_DIR/packaging/icons/hicolor/"* ~/.local/share/icons/hicolor/
sed "s|Exec=/opt/linux-ai-studio/run.sh|Exec=\"$PROJECT_DIR/run.sh\"|" \
    "$PROJECT_DIR/packaging/linux-ai-studio.desktop" > ~/.local/share/applications/linux-ai-studio.desktop

gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor 2>/dev/null || true
update-desktop-database ~/.local/share/applications 2>/dev/null || true
echo "[✓] Linux AI Studio simgesi ve kısayolu masaüstü menüsüne eklendi!"
