#!/bin/bash
# Non-Qwen comparison (user approved 16 Nov, "Yes, test three"; BUILD_STATE.md notes).
# Waits for the Qwen night run (pid $1) to end, then pulls and runs granite4.1:8b, gemma3:4b
# and phi4-mini:3.8b, 3 seeds each, with the model's default thinking setting (none of them has
# a thinking switch). Uses the same memory guard. Usage: scripts/after_night_non_qwen.sh <pid> <log>
set -u
cd "$(dirname "$0")/.." || exit 1
NIGHT_PID="$1"; LOG="$2"
ITEMS="eval/items/own_v1.jsonl"; PAUSE="runs/.memory_pause"; STOPPED="runs/.memory_stopped"
MODELS="${MODELS:-granite4.1:8b gemma3:4b phi4-mini:3.8b}"  # MODELS=... runs others (Arctic, 16 Nov)
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }
while kill -0 "$NIGHT_PID" 2>/dev/null; do sleep 30; done
say "non-Qwen comparison starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
nohup scripts/memory_guard.sh "$LOG" "$$" > /dev/null 2>&1 &
for model in $MODELS; do
    if ! ollama list | awk '{print $1}' | grep -qx "$model"; then
        say "pulling $model"; ollama pull "$model" >> "$LOG" 2>&1 || say "pull of $model FAILED"
    fi
done
for model in $MODELS; do
    name="baseline-${model//:/-}"
    for seed in 0 1 2; do
        for attempt in 1 2 3; do
            while [ -e "$PAUSE" ]; do sleep 15; done
            rm -f "$STOPPED"
            say "start $model seed=$seed (attempt $attempt)"
            if uv run python -m nl2sql.evaluation.runner --items "$ITEMS" --model "$model" \
                --name "$name" --runs 1 --seed "$seed" --think default >> "$LOG" 2>&1; then
                say "done  $model seed=$seed"; break
            fi
            if [ -e "$STOPPED" ]; then say "stopped by the memory guard: $model seed=$seed; will redo"; continue; fi
            say "FAILED $model seed=$seed"; break
        done
    done
done
say "non-Qwen comparison finished"
