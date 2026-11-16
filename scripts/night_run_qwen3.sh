#!/bin/bash
# Night run of the Qwen3-family baselines (BUILD_STATE.md "Night-run plan"; PLAN.md §4.2).
# Started detached (nohup + caffeinate) so it survives closing the Claude app.
# Order puts the most useful numbers first (3 models, 18 runs):
#   1. every model with thinking off, 3 runs each
#   2. every model with thinking on, 1 run each
#   3. thinking on, runs 2 and 3
# A run that already finished validly (same name and seed) is skipped, so a restart never
# redoes finished work. scripts/memory_guard.sh (started below) stops a run and unloads the
# model when memory used reaches 22.5 GB; this script then waits for the pause to end and
# redoes that run (at most 3 attempts).
# Results: runs/<stamp>-baseline-<model>-think-<mode>/ ; log: the file given as $1.
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/night-run.log}"
ITEMS="eval/items/own_v1.jsonl"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"
# qwen3.5:9b is not run now; the user will give permission for it later (16 Nov).
# Override with: MODELS="..." scripts/night_run_qwen3.sh <log>
MODELS="${MODELS:-qwen3:4b qwen3:8b qwen3.5:4b}"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

finished() {  # name seed -> exit 0 if a valid run with this name and seed exists
    uv run python - "$1" "$2" <<'EOF'
import json, pathlib, sys
name, seed = sys.argv[1], int(sys.argv[2])
for manifest in pathlib.Path("runs").glob(f"*-{name}/manifest.json"):
    m = json.loads(manifest.read_text(encoding="utf-8"))
    if m.get("valid") and m.get("run_name") == name and m.get("options", {}).get("seed") == seed:
        sys.exit(0)
sys.exit(1)
EOF
}

wait_while_paused() {
    if [ -e "$PAUSE" ]; then say "paused by the memory guard; waiting"; fi
    while [ -e "$PAUSE" ]; do sleep 15; done
}

run() {  # model mode seed
    local model="$1" mode="$2" seed="$3"
    local name="baseline-${model//:/-}-think-${mode}"
    if finished "$name" "$seed"; then
        say "skip  $model think=$mode seed=$seed (already finished)"
        return
    fi
    for attempt in 1 2 3; do
        wait_while_paused
        rm -f "$STOPPED"
        say "start $model think=$mode seed=$seed (attempt $attempt)"
        if uv run python -m nl2sql.evaluation.runner --items "$ITEMS" --model "$model" \
            --name "$name" --runs 1 --seed "$seed" --think "$mode" >> "$LOG" 2>&1; then
            say "done  $model think=$mode seed=$seed"
            return
        fi
        if [ -e "$STOPPED" ]; then
            say "stopped by the memory guard: $model think=$mode seed=$seed; will redo"
            continue
        fi
        say "FAILED $model think=$mode seed=$seed"
        return
    done
    say "gave up on $model think=$mode seed=$seed after 3 memory stops"
}

say "night run starting (pid $$)"
rm -f "$PAUSE" "$STOPPED"
scripts/mysql_local.sh stop >> "$LOG" 2>&1 || true   # frees memory; restart with: scripts/mysql_local.sh start
nohup scripts/memory_guard.sh "$LOG" "$$" > /dev/null 2>&1 &

for model in $MODELS; do
    if ! ollama list | awk '{print $1}' | grep -qx "$model"; then
        say "pulling $model"
        ollama pull "$model" >> "$LOG" 2>&1 || say "pull of $model FAILED; its runs will fail"
    fi
done

for model in $MODELS; do for seed in 0 1 2; do run "$model" off "$seed"; done; done
# THINK_ON=0 runs thinking off only (qwen3.5:9b, user's request 16 Nov).
if [ "${THINK_ON:-1}" = 1 ]; then
    for model in $MODELS; do run "$model" on 0; done
    for seed in 1 2; do for model in $MODELS; do run "$model" on "$seed"; done; done
fi

say "night run finished"
