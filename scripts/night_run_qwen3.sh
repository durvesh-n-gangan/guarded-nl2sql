#!/bin/bash
# Night run of the Qwen3-family baselines (BUILD_STATE.md "Night-run plan"; PLAN.md §4.2).
# Started detached (nohup + caffeinate) so it survives closing the Claude app.
# Order puts the most useful numbers first (3 models: 18 runs, ~7-8 h):
#   1. every model with thinking off, 3 runs each (fast)
#   2. every model with thinking on, 1 run each
#   3. thinking on, runs 2 and 3
# Results: runs/<stamp>-baseline-<model>-think-<mode>/ ; log: the file given as $1.
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="${1:-runs/night-run.log}"
ITEMS="eval/items/own_v1.jsonl"
# qwen3.5:9b skipped for now at the user's request (16 Nov): largest and tightest in memory.
# Override with: MODELS="..." scripts/night_run_qwen3.sh <log>
MODELS="${MODELS:-qwen3:4b qwen3:8b qwen3.5:4b}"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

run() {  # model mode seed
    local model="$1" mode="$2" seed="$3"
    local name="baseline-${model//:/-}-think-${mode}"
    say "start $model think=$mode seed=$seed"
    if uv run python -m nl2sql.evaluation.runner --items "$ITEMS" --model "$model" \
        --name "$name" --runs 1 --seed "$seed" --think "$mode" >> "$LOG" 2>&1; then
        say "done  $model think=$mode seed=$seed"
    else
        say "FAILED $model think=$mode seed=$seed (exit $?)"
    fi
}

say "night run starting (pid $$)"
scripts/mysql_local.sh stop >> "$LOG" 2>&1 || true   # frees memory; restart with: scripts/mysql_local.sh start

for model in qwen3:8b qwen3.5:4b; do   # approved downloads not yet pulled
    if ! ollama list | awk '{print $1}' | grep -qx "$model"; then
        say "pulling $model"
        ollama pull "$model" >> "$LOG" 2>&1 || say "pull of $model FAILED; its runs will fail"
    fi
done

for model in $MODELS; do for seed in 0 1 2; do run "$model" off "$seed"; done; done
for model in $MODELS; do run "$model" on 0; done
for seed in 1 2; do for model in $MODELS; do run "$model" on "$seed"; done; done

say "night run finished"
