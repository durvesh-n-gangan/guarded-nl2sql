#!/bin/bash
# Phase 4 slice 4.4: train the 1.5B, then the 3B, on the Mac with mlx-lm under the memory guard
# (user's rule: check every 15 s, stop at 23 GB, resume below 20 GB). A session stopped by the
# guard is continued from its newest adapter by scripts/train_mlx.py.
# Usage: nohup caffeinate -i -s scripts/train_mlx.sh runs/mlx-<stamp>.log &
# Options by environment: SIZES="1.5b" (default "1.5b 3b"); TRAIN_ARGS="--learning-rate 1e-4".
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/mlx-train.log}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

say "mac training starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
STOP_GB="${STOP_GB:-23}" GUARD_PATTERN='mlx_lm lora' nohup scripts/memory_guard.sh "$LOG" "$$" \
    > /dev/null 2>&1 &

for size in ${SIZES:-1.5b 3b}; do
    for attempt in $(seq 1 10); do
        while [ -e "$PAUSE" ]; do sleep 15; done
        rm -f "$STOPPED"
        say "$size: start (attempt $attempt)"
        if uv run python scripts/train_mlx.py --size "$size" ${TRAIN_ARGS:-} >> "$LOG" 2>&1; then
            say "$size: finished"
            break
        fi
        if [ -e "$STOPPED" ]; then
            say "$size: stopped by the memory guard; will continue"
            continue
        fi
        say "$size: FAILED (see above and models/adapters/mlx-$size*/session-*/train.log)"
        exit 1
    done
done
say "mac training done"
