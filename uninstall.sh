#!/bin/sh
# Удаляет программу. Настройки (~/.config/paimon-launcher) и префикс (~/.local/share/paimon-launcher) остаются.
set -eu
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
rm -rf "$HOME/.local/lib/paimon-launcher"
rm -f "$HOME/.local/bin/paimon-launcher" "$DATA/applications/io.github.paimon.Launcher.desktop" \
      "$DATA/icons/hicolor/512x512/apps/io.github.paimon.Launcher.png"
echo "Удалено."
