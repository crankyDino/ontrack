#!/usr/bin/env bash
# Cron entry point: run the tracker tick. Prints due items, or {"wakeAgent": false} when nothing is due.
HERE="$(dirname "$(readlink -f "$0")")"
exec python3 -I "$HERE/../src/tracker.py" tick
