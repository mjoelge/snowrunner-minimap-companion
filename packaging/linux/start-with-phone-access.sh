#!/bin/sh
# Also lets phones on your home Wi-Fi connect (pair them from the map's "Pair phone" button).
exec "$(dirname "$0")/SnowrunnerMinimapCompanion" --lan "$@"
