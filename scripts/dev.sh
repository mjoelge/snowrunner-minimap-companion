#!/usr/bin/env bash
# Start the bridge (live game provider). Pass --lan to allow paired phones on a trusted LAN.
set -euo pipefail
cd "$(dirname "$0")/../bridge"
exec .venv/bin/python -u -m trailnav serve --provider game --port "${PORT:-8765}" "$@"
