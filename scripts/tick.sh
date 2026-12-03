#!/usr/bin/env bash
# Cron entry point: run the OnTrack tick. Prints due items, or {"wakeAgent": false} when nothing is due.
HERE="$(dirname "$(readlink -f "$0")")"
exec python3 -I "$HERE/../src/ontrack.py" tick
