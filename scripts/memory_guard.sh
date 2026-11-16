#!/bin/bash
# Memory guard for the night run (user's request, 16 Nov, option A: pause and resume).
# Every 15 s it computes "Memory Used" as Activity Monitor does: app memory (anonymous pages
# minus purgeable) + wired + compressed. At or above STOP_GB it stops the running evaluation,
# unloads every Ollama model and creates runs/.memory_pause; scripts/night_run_qwen3.sh waits
# while that file exists and then redoes the interrupted run. The pause ends once memory is
# below RESUME_GB for two checks in a row. The guard exits when the night run has ended.
# Usage: scripts/memory_guard.sh <log> <night-run pid>
set -u
cd "$(dirname "$0")/.." || exit 1
LOG="$1"
NIGHT_PID="$2"
STOP_GB="${STOP_GB:-22.5}"
RESUME_GB="${RESUME_GB:-20.0}"
# What to stop at the limit (phase 3 adds the dataset generator; default unchanged).
PATTERN="${GUARD_PATTERN:-nl2sql.evaluation.runner}"
PAUSE="runs/.memory_pause"
STOPPED="runs/.memory_stopped"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S') [memory guard] $*" >> "$LOG"; }

used_gb() {
    vm_stat | awk '
        /page size of/ { ps = $8 }
        /Anonymous pages/ { a = $3 }
        /Pages purgeable/ { p = $3 }
        /Pages wired down/ { w = $4 }
        /occupied by compressor/ { c = $5 }
        END { printf "%.1f", (a - p + w + c) * ps / 1073741824 }'
}

above() { awk -v x="$1" -v y="$2" 'BEGIN { exit !(x >= y) }'; }

say "watching: stop at ${STOP_GB} GB, resume below ${RESUME_GB} GB (now $(used_gb) GB)"
while kill -0 "$NIGHT_PID" 2>/dev/null; do
    now="$(used_gb)"
    if [ ! -e "$PAUSE" ] && above "$now" "$STOP_GB"; then
        touch "$PAUSE" "$STOPPED"
        say "memory used ${now} GB >= ${STOP_GB} GB: stopping the run and unloading models"
        pkill -f "$PATTERN" 2>/dev/null
        for model in $(ollama ps 2>/dev/null | awk 'NR > 1 { print $1 }'); do
            ollama stop "$model" >> "$LOG" 2>&1
        done
        below=0
        while kill -0 "$NIGHT_PID" 2>/dev/null; do
            sleep 15
            now="$(used_gb)"
            if above "$now" "$RESUME_GB"; then below=0; else below=$((below + 1)); fi
            if [ "$below" -ge 2 ]; then break; fi
        done
        rm -f "$PAUSE"
        say "memory used ${now} GB: resuming"
    fi
    sleep 15
done
rm -f "$PAUSE"
say "night run ended; guard exiting"
