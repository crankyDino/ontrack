#!/usr/bin/env bash
# Cron entry point: run the OnTrack tick. Prints due items, or {"wakeAgent": false} when nothing is due.
# Takes the same lock as the Notion sync so the two jobs never overlap.
HERE="$(dirname "$(readlink -f "$0")")"
LOCK="${HERMES_HOME:-$HOME/.hermes}/home/data/ontrack.lock"
mkdir -p "$(dirname "$LOCK")"
exec flock -w "${ONTRACK_LOCK_WAIT:-60}" "$LOCK" python3 -I "$HERE/../src/ontrack.py" tick
