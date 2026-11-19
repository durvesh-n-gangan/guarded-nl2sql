#!/bin/bash
# Phase 4 slice 4.3: score every checkpoint of every run on the held-out set, under the memory
# guard (user's rule: check every 15 s, stop at 23 GB, resume below 20 GB). A checkpoint
# stopped by the guard is scored again from the start; finished ones are skipped by
# scripts/score_heldout.py.
# Usage: nohup caffeinate -i -s scripts/score_heldout.sh runs/heldout-<stamp>.log &
# Run one guarded job at a time: the pause files in runs/ are shared with other guarded jobs.
# Options by environment: RUNS="kaggle-7b mlx-3b" (default: all five runs).
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/heldout.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "held-out scoring starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='scripts/score_heldout\.py --run' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for run in ${RUNS:-mlx-1.5b-lr1e-04 kaggle-1.5b mlx-1.5b mlx-3b kaggle-7b}; do
    for attempt in $(seq 1 10); do
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$run: start (attempt $attempt)"
        if uv run python scripts/score_heldout.py --run "$run" >> "$LOG" 2>&1; then
            say "$run: finished"
            break
        fi
        if [ -e "$STOPPED" ]; then
            say "$run: stopped by the memory guard; will continue"
            continue
        fi
        say "$run: FAILED (see above)"
        exit 1
    done
    if [ "$attempt" -eq 10 ] && [ -e "$STOPPED" ]; then
        say "$run: FAILED: stopped by the memory guard 10 times"
        exit 1
    fi
done
say "held-out scoring done"
