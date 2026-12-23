# nl2sql

<a href="https://durvesh-n-gangan.github.io/durvesh-n-gangan/#repo=guarded-nl2sql"><img src="https://durvesh-n-gangan.github.io/durvesh-n-gangan/assets/gitworld/cards/guarded-nl2sql.svg" alt="guarded-nl2sql's building in my GitHub city, with a window for each day of commits" width="420"></a>

Ask a SQLite or MySQL database questions in plain words, on your own Mac, offline. A small
fine-tuned model (Qwen2.5-Coder-7B with a LoRA adapter, run through MLX) writes the SQL; the
system decides what may run.

- **Reads** run on a read-only connection behind a SQL gate and the database's own permissions.
  Five candidate answers are compared by their results: if they disagree, you are asked which
  reading you meant instead of getting a guess. Every answer shows the SQL that ran, with notes
  when a check doubts it (no rows, a value from your question missing from the query, rows
  counted twice by a join, a tie at a cut-off).
- **Writes** are never applied on the model's word. They are dry-run first
  (rolled back; a MySQL schema change runs on a scratch copy that is then dropped), and you
  approve a sentence built by code from the statement and its exact effect, for example
  "This will change price from 10 to 12 in 3 rows of products where category = 'tea'."
  Destructive changes need the table name typed, a backup is taken first, the last change can
  be undone, and everything goes to a tamper-evident audit log.

## Install

```bash
./install.sh
```

It needs [uv](https://docs.astral.sh/uv/). The model files are not in this repository; point
the tool at them:

```bash
export NL2SQL_BASE=/path/to/Qwen2.5-Coder-7B-Instruct-4bit      # the MLX base model folder
export NL2SQL_ADAPTER=/path/to/adapter                           # the fine-tuned adapter folder
```

## Use

```bash
uv run nl2sql --db shop.sqlite ask "How many customers are there?"
uv run nl2sql --db shop.sqlite            # a session: :undo, :history, :remember, :quit
uv run nl2sql --mysql shop                # a database on the local MySQL (accounts in .env)
uv run nl2sql-web --db shop.sqlite        # a page at http://127.0.0.1:8765, this machine only
```

Confirmations are taken only from a terminal (the command-line tool) or by a click in the
page, which serves only this machine and needs a per-start token. Confirmed join keys,
examples you keep with `:remember`, the audit log and backups live in `~/.nl2sql/`.

## How well it works

Measured results are in `results/`; the design and the reasons behind it are in `PLAN.md`.
In short, on Spider dev (1,034 questions, this project's executor):
835 correct for the fine-tuned 7B with the prompt it was trained on, 839 with read consensus.
On a sealed test set of 200 requests over three unseen databases, scored on MySQL, comparing five
candidates cut wrong answers from 64 to 43.0 and kept correct ones level (134 to 133.3, mean of
three runs); see `results/final_report.md`. Its items and databases are kept private.

## Development

```bash
uv run pytest            # tests (the MySQL ones need scripts/mysql_local.sh start)
uv run ruff check && uv run mypy
```
