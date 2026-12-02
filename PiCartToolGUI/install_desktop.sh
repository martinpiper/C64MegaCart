#!/bin/bash
# Puts the PiCartTool GUI into the application menu (Linux, freedesktop .desktop file), with its icon.
# Run it again after the repository was moved. Remove: rm ~/.local/share/applications/picartgui.desktop
set -e
GUI=$(cd "$(dirname "$0")" && pwd)
target=${XDG_DATA_HOME:-$HOME/.local/share}/applications
mkdir -p "$target"
cat > "$target/picartgui.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=PiCartTool GUI
Comment=Flash and read C64 cartridges with PiCartTool on Raspberry Pis
Exec=$GUI/run.sh
Icon=$GUI/icon.svg
Terminal=false
Categories=Development;Utility;
StartupWMClass=python3
DESKTOP
command -v update-desktop-database > /dev/null && update-desktop-database "$target" > /dev/null 2>&1 || true
echo "Installed: $target/picartgui.desktop"
