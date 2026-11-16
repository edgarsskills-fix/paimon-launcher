#!/bin/sh
# Packaging wrapper; original application and install.sh are preserved.
set -eu
SOURCE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
case "${1:-}" in
    '') CHECK_ONLY=0 ;;
    --check) CHECK_ONLY=1 ;;
    *) printf '%s\n' 'Usage: sh setup.sh [--check]' >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
    printf '%s\n' 'Usage: sh setup.sh [--check]' >&2
    exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Нужен Python >= 3.14.' >&2
    exit 1
fi
if ! python3 - <<'PY'
import sys
if sys.version_info < (3, 14):
    raise SystemExit('Нужен Python >= 3.14 для compression.zstd.')
from compression import zstd
import numpy
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw
print('Зависимости доступны; Python', sys.version.split()[0])
PY
then
    printf '%s\n' 'Arch / CachyOS: sudo pacman -S --needed python python-gobject python-numpy gtk4 libadwaita' >&2
    exit 1
fi
(cd "$SOURCE_DIR" && sha256sum -c SNAPSHOT.sha256)
if [ "$CHECK_ONLY" -eq 1 ]; then
    exit 0
fi
if [ "$(id -u)" -eq 0 ]; then
    printf '%s\n' 'Запустите установщик от обычного пользователя, без sudo.' >&2
    exit 1
fi
DATA_ROOT=${XDG_DATA_HOME:-$HOME/.local/share}
mkdir -p "$DATA_ROOT/applications"
sh "$SOURCE_DIR/install.sh"
NOTICE_DIR="$DATA_ROOT/doc/paimon-launcher"
mkdir -p "$NOTICE_DIR/licenses"
for name in LICENSE THIRD_PARTY_NOTICES.md README.md README.en.md SECURITY.md CONTRIBUTING.md; do
    install -m644 "$SOURCE_DIR/$name" "$NOTICE_DIR/$name"
done
install -m644 "$SOURCE_DIR/licenses/HDiffPatch-MIT.txt" "$NOTICE_DIR/licenses/HDiffPatch-MIT.txt"
