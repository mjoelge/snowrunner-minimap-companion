#!/usr/bin/env bash
# Start the PC minimap overlay (needs PySide6 with QtWebEngine; Fedora/Nobara: sudo dnf install python3-pyside6)
set -euo pipefail
exec /usr/bin/python3 "$(dirname "$0")/../desktop/trailnav_overlay.py" "$@"
