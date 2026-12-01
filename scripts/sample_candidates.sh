#!/bin/bash
# Phase 6: consensus candidates (scripts/sample_candidates.py) under the memory guard (user's
# rule: check every 15 s, stop at 23 GB, resume below 20 GB). A run stopped by the guard
# resumes where it stopped (the sampler appends one item at a time).
# ITEMS entries are "items" or "items:seed-run", e.g. ITEMS="sealed:0 sealed:1 sealed:2".
# Usage: ITEMS="own spider" nohup caffeinate -i -s scripts/sample_candidates.sh runs/candidates-<stamp>.log &
# Run one guarded job at a time: the pause files in runs/ are shared with other guarded jobs.
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/candidates.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "candidate sampling starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='scripts/sample_candidates\.py --items' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &
GUARD=$!
trap 'kill "$GUARD" 2> /dev/null' EXIT

for items in ${ITEMS:-own spider}; do
    SEED_RUN="${items##*:}"; [ "$SEED_RUN" = "$items" ] && SEED_RUN=0
    items="${items%%:*}"
    for attempt in $(seq 1 10); do
        [ -e "$PAUSE" ] && say "$items: paused by the memory guard"
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$items: start (attempt $attempt)"
        if uv run python scripts/sample_candidates.py --items "$items" --seed-run "$SEED_RUN" >> "$LOG" 2>&1; then
            say "$items: finished"
            break
        fi
        if [ -e "$STOPPED" ]; then
            say "$items: stopped by the memory guard; will continue"
            continue
        fi
        say "$items: FAILED (see above)"
        exit 1
    done
    if [ "$attempt" -eq 10 ] && [ -e "$STOPPED" ]; then
        say "$items: FAILED: stopped by the memory guard 10 times"
        exit 1
    fi
done
say "candidate sampling done"
