#!/bin/bash
# Phase 4: own test set, base against fine-tuned on SQLite and MySQL (scripts/score_own.py) for each model, under the memory
# guard (user's rule: check every 15 s, stop at 23 GB, resume below 20 GB). A model
# stopped by the guard is scored again from the start; finished ones are skipped by
# scripts/score_own.py.
# Usage: nohup caffeinate -i -s scripts/score_own.sh runs/own-<stamp>.log &
# Run one guarded job at a time: the pause files in runs/ are shared with other guarded jobs.
# Options by environment: RUNS="base-3b mlx-3b" (default: three bases, four fine-tuned).
# ITEMS=sealed scores the sealed set (slice 4.12; each model once, runs/sealed/), default dev.
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/own.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

if [ "${ITEMS:-dev}" = sealed ] && [ -z "${RUNS:-}" ]; then
    echo "ITEMS=sealed needs an explicit RUNS list" >&2
    exit 2
fi
say "Own test set scoring (items ${ITEMS:-dev}) starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='scripts/score_own\.py --run' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for run in ${RUNS:-base-1.5b mlx-1.5b-lr1e-04 kaggle-1.5b base-3b mlx-3b base-7b kaggle-7b}; do
    if [ "${ITEMS:-dev}" = sealed ] && ls "runs/sealed/$run"/step-*.json > /dev/null 2>&1; then
        say "$run: already scored on the sealed set; skipped"
        continue
    fi
    for attempt in $(seq 1 10); do
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$run: start (attempt $attempt)"
        if uv run python scripts/score_own.py --items "${ITEMS:-dev}" --run "$run" >> "$LOG" 2>&1; then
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
say "Own test set scoring done"
