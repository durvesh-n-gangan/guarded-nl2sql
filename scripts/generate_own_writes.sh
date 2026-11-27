#!/bin/bash
# Phase 3 slices 3.4 and 3.5: teacher stages (own writes, then clarify/refuse rewrites) under
# the memory guard
# (user's rule, 16 Nov: check every 15 s, stop at 22.5 GB, resume below 20 GB).
# The generator appends as it goes and records finished units, so a guard stop loses at most
# the unit in progress; this script waits for the pause to end and starts it again.
# Usage: nohup caffeinate -i -s scripts/generate_own_writes.sh runs/own-writes-<stamp>.log &
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/own-writes.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "own-write generation starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
GUARD_PATTERN='python scripts/build_dataset\.py (variants|clarify_teacher|own_writes|own_inserts|own_reads|own_reads_smoke|clarify_readings|clarify_readings_smoke)' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for attempt in $(seq 1 20); do
    while [ -e "$PAUSE" ]; do sleep 15; done
    rm -f "$STOPPED"
    say "start (attempt $attempt)"
    if uv run python scripts/build_dataset.py ${STAGES:-variants clarify_teacher own_writes} >> "$LOG" 2>&1; then
        say "finished"
        exit 0
    fi
    if [ -e "$STOPPED" ]; then
        say "stopped by the memory guard; will resume"
        continue
    fi
    say "FAILED (see above); retrying in 60 s"
    sleep 60
done
say "gave up after 20 attempts"
exit 1
