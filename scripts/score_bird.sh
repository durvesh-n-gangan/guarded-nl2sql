#!/bin/bash
# Slice 9.6: BIRD Mini-Dev execution accuracy (scripts/score_bird.py) for each model, under the
# memory guard (user's rule: check every 15 s, stop at 23 GB, resume below 20 GB). A model
# stopped by the guard is scored again from the start; finished ones are skipped by
# scripts/score_bird.py. Same pattern as scripts/score_spider.sh.
# Usage: nohup caffeinate -i -s scripts/score_bird.sh runs/bird-<stamp>.log &
# Run one guarded job at a time: the pause files in runs/ are shared with other guarded jobs.
# Options by environment: RUNS="base-7b kaggle-7b-r3" (the default).
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/bird.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "BIRD Mini-Dev scoring starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='scripts/score_bird\.py --run' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for run in ${RUNS:-base-7b kaggle-7b-r3}; do
    for attempt in $(seq 1 10); do
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$run: start (attempt $attempt)"
        if uv run python scripts/score_bird.py --run "$run" >> "$LOG" 2>&1; then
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
say "BIRD Mini-Dev scoring done"
