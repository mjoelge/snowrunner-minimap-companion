#!/usr/bin/env bash
# Installs (or updates) Snowrunner Minimap Companion for the current user. Run it from the unpacked folder:
#   ./install.sh              install or replace the old version completely
#   ./install.sh --uninstall  remove the app (settings and maps in ~/.local/share/trailnav are kept)
# Settings, pairing and downloaded maps live in ~/.local/share/trailnav and are never touched.
set -euo pipefail

data="${XDG_DATA_HOME:-$HOME/.local/share}"
dest="$data/snowrunner-minimap-companion"
bin="$HOME/.local/bin"
link="$bin/snowrunner-minimap-companion"
desktop="$data/applications/snowrunner-minimap-companion.desktop"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${1:-}" = "--uninstall" ]; then
  rm -rf "$dest" "$link" "$desktop"
  echo "Removed. Settings and maps are kept in $data/trailnav."
  exit 0
fi

[ -x "$here/SnowrunnerMinimapCompanion" ] || { echo "Run this from the unpacked SnowrunnerMinimapCompanion folder." >&2; exit 1; }
[ "$here" != "$dest" ] || { echo "Run this from the downloaded folder, not from the installed copy." >&2; exit 1; }

mkdir -p "$bin" "$data/applications"
rm -rf "$dest.new"
cp -a "$here" "$dest.new"
rm -rf "$dest"                      # the old version, completely
mv "$dest.new" "$dest"
ln -sf "$dest/SnowrunnerMinimapCompanion" "$link"
rm -rf "$data/trailnav/updates"     # old builds left behind by --auto-update

cat > "$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Snowrunner Minimap Companion
Comment=Live map for SnowRunner
Exec=$dest/SnowrunnerMinimapCompanion
Terminal=true
Categories=Game;
EOF

echo "Installed to $dest"
echo "Start it from your application menu, or run: snowrunner-minimap-companion"
case ":$PATH:" in *":$bin:"*) ;; *) echo "(add $bin to your PATH to use that command)";; esac
