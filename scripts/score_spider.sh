#!/bin/bash
# Phase 4: Spider dev execution accuracy (scripts/score_spider.py) for each model, under the memory
# guard (user's rule: check every 15 s, stop at 23 GB, resume below 20 GB). A model
# stopped by the guard is scored again from the start; finished ones are skipped by
# scripts/score_spider.py.
# Usage: nohup caffeinate -i -s scripts/score_spider.sh runs/spider-<stamp>.log &
# Run one guarded job at a time: the pause files in runs/ are shared with other guarded jobs.
# Options by environment: RUNS="base-3b mlx-3b" (default: three bases, four fine-tuned).
# Phase 5 ablations: an entry "run:context" scores that context (scripts/score_spider.py
# --context), e.g. RUNS="base-7b:schema kaggle-7b-r3:schema kaggle-7b-r3:full-no-types".
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/spider.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "Spider dev scoring starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='scripts/score_spider\.py --run' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for entry in ${RUNS:-base-1.5b mlx-1.5b-lr1e-04 kaggle-1.5b base-3b mlx-3b base-7b kaggle-7b}; do
    run="${entry%%:*}"
    context="full"
    case "$entry" in *:*) context="${entry#*:}" ;; esac
    for attempt in $(seq 1 10); do
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$run ($context): start (attempt $attempt)"
        if uv run python scripts/score_spider.py --run "$run" --context "$context" >> "$LOG" 2>&1; then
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
say "Spider dev scoring done"
