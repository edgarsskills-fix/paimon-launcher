#!/bin/sh
# Установка Paimon для текущего пользователя (без root).
set -eu
SRC=$(cd "$(dirname "$0")" && pwd)
APP_ID=io.github.paimon.Launcher
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
LIB="$HOME/.local/lib/paimon-launcher"
BIN="$HOME/.local/bin/paimon-launcher"

for f in paimon_launcher.py sophon.py hpatch.py selfupdate.py hoyoplay.py backdrop.py news.py; do install -Dm644 "$SRC/$f" "$LIB/$f"; done
rm -f "$DATA/icons/hicolor/scalable/apps/$APP_ID.svg"
install -Dm644 "$SRC/data/icons/hicolor/512x512/apps/$APP_ID.png" "$DATA/icons/hicolor/512x512/apps/$APP_ID.png"
mkdir -p "$(dirname "$BIN")"
printf '#!/bin/sh\nexec python3 "%s/paimon_launcher.py" "$@"\n' "$LIB" > "$BIN"
chmod 755 "$BIN"
sed "s|@EXEC@|$BIN|" "$SRC/data/$APP_ID.desktop.in" > "$DATA/applications/$APP_ID.desktop"
gtk-update-icon-cache -q -t "$DATA/icons/hicolor" 2>/dev/null || true
update-desktop-database -q "$DATA/applications" 2>/dev/null || true
echo "Установлено: $BIN"
