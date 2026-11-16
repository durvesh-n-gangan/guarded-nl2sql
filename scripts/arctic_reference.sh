#!/bin/bash
# Arctic-Text2SQL-R1-7B reference runs (PLAN.md §4.2 "Reference baselines"; user approved the
# 15.25 GB download on 16 Nov). Waits for the download (pid $1) and the qwen3.5:9b runs (pid $2),
# imports models/Arctic-Text2SQL-R1-7B into Ollama as a 4-bit MLX model (int4: this Ollama build
# rejects q4_K_M for safetensors imports; it offers int4, int8, nvfp4, mxfp4, mxfp8) with the chat TEMPLATE set
# explicitly (copied from qwen2.5-coder:7b, which uses the same chat template), then runs the
# 60 items 3 times through scripts/after_night_non_qwen.sh (memory guard included).
# The import is stopped if Memory Used reaches 22.5 GB and retried once memory is below 20 GB.
# Usage: scripts/arctic_reference.sh <download pid> <9b run pid> <log>
set -u
cd "$(dirname "$0")/.." || exit 1
DL_PID="$1"; RUN_PID="$2"; LOG="$3"
NAME="arctic-text2sql-r1:7b"
SRC="models/Arctic-Text2SQL-R1-7B"
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') [arctic] $*" >> "$LOG"; }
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

while kill -0 "$DL_PID" 2>/dev/null; do sleep 30; done
if [ ! -f "$SRC/model-00004-of-00004.safetensors" ]; then say "download incomplete; stopping"; exit 1; fi
say "download finished ($(du -sh "$SRC" | cut -f1))"
while kill -0 "$RUN_PID" 2>/dev/null; do sleep 30; done

if ! ollama list | awk '{print $1}' | grep -qx "$NAME"; then
    {
        echo "FROM $PWD/$SRC"
        echo 'TEMPLATE """'"$(ollama show qwen2.5-coder:7b --template)"'"""'
        echo 'PARAMETER stop "<|im_end|>"'
    } > "$SRC.Modelfile"
    for attempt in 1 2 3; do
        say "importing as $NAME with int4 (attempt $attempt; memory $(used_gb) GB)"
        ollama create "$NAME" -f "$SRC.Modelfile" --quantize int4 >> "$LOG" 2>&1 &
        CREATE=$!
        stopped=0
        while kill -0 "$CREATE" 2>/dev/null; do
            if above "$(used_gb)" 22.5; then
                say "memory $(used_gb) GB >= 22.5 GB: stopping the import"
                kill "$CREATE"; stopped=1; break
            fi
            sleep 15
        done
        if [ "$stopped" = 0 ] && wait "$CREATE"; then say "import done"; break; fi
        until ! above "$(used_gb)" 20.0; do sleep 15; done
    done
fi
if ! ollama list | awk '{print $1}' | grep -qx "$NAME"; then say "import FAILED"; exit 1; fi

MODELS="$NAME" scripts/after_night_non_qwen.sh 999999 "$LOG"
say "finished"
