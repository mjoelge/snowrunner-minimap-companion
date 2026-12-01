#!/bin/sh
# Read-only report for co-op testing: run on both PCs while on the same map.
exec "$(dirname "$0")/SnowrunnerMinimapCompanion" coop-check
