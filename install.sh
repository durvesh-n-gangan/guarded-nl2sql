#!/bin/bash
# One-command install (phase 7 slice 7.4): ./install.sh
# Installs the pinned environment from uv.lock (offline when uv's cache already holds every
# package, otherwise it downloads them once), then checks that the tool starts. The model files
# are not in the repository (CLAUDE.md: never committed or published): point NL2SQL_BASE at the
# 4-bit MLX base model folder and NL2SQL_ADAPTER at the fine-tuned adapter folder.
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v uv > /dev/null; then
    echo "uv is needed: https://docs.astral.sh/uv/ (brew install uv)" >&2
    exit 1
fi
uv sync --frozen --offline 2> /dev/null || uv sync --frozen
uv run nl2sql --help > /dev/null
echo "Installed. Ask a question:"
echo "  export NL2SQL_BASE=<folder of the MLX base model>   NL2SQL_ADAPTER=<adapter folder>"
echo "  uv run nl2sql --db path/to/database.sqlite ask \"How many customers are there?\""
echo "  uv run nl2sql-web --db path/to/database.sqlite   # then open http://127.0.0.1:8765"
