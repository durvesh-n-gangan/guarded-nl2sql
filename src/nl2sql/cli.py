"""The command-line tool (phase 7 slice 7.2).

    nl2sql --db shop.sqlite ask "How many customers are there?"
    nl2sql --mysql shop                  # an interactive session on the local MySQL database

Every answer shows the SQL that ran. A write is described by a sentence built by code and is
applied only after the user answers yes at the keyboard; a destructive change needs its table
name typed. Session commands: ``:undo`` reverses the last confirmed write (after a yes),
``:history`` lists the audit log, ``:remember`` keeps the last answered read as an example,
``:quit`` ends. The model is the fine-tuned one through MLX (``--base`` and ``--adapter``,
or ``NL2SQL_BASE`` and ``NL2SQL_ADAPTER``). State (confirmed keys, examples, audit log,
backups) lives under ``--state`` or ``~/.nl2sql/<database>``.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import unicodedata
from pathlib import Path
from typing import TextIO

from nl2sql.pipeline import (
    Answer,
    AuditNotWritten,
    Backend,
    Model,
    MysqlBackend,
    Pipeline,
    SqliteBackend,
)

MAX_ROWS_SHOWN = 20
MAX_CELL = 200


def safe(value: object) -> str:
    """Printable text: control, format and line-separator characters (escape sequences,
    newlines, bidi controls) are shown escaped, so stored data or model text cannot move the
    cursor, hide a line or forge a prompt; long values are cut."""
    text = "NULL" if value is None else str(value)
    out = "".join(
        ch
        if not (unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp"))
        else ch.encode("unicode_escape").decode("ascii")
        for ch in text
    )
    return out if len(out) <= MAX_CELL else out[: MAX_CELL - 3] + "..."


class _Session:
    def __init__(self, pipe: Pipeline, stdin: TextIO, stdout: TextIO, interactive: bool) -> None:
        self.pipe, self.stdin, self.stdout = pipe, stdin, stdout
        self.interactive = interactive  # confirmations are taken only from a terminal
        self.last_read: tuple[str, str] | None = None

    def say(self, text: str = "") -> None:
        print(text, file=self.stdout)

    def read(self, prompt: str) -> str | None:
        print(prompt, end="", file=self.stdout, flush=True)
        line = self.stdin.readline()
        return line.strip() if line else None

    def decide(self, prompt: str) -> str | None:
        """A confirmation: only from a terminal, with anything typed ahead dropped first, so
        a piped or pasted "yes" cannot answer a question the user has not read."""
        if not self.interactive:
            self.say("Not applied: confirmations are taken only from a terminal.")
            return None
        try:
            import termios

            termios.tcflush(self.stdin.fileno(), termios.TCIFLUSH)
        except (ImportError, OSError, ValueError, AttributeError):
            pass  # not a real terminal (tests): nothing typed ahead to drop
        return self.read(prompt)

    def show(self, question: str, answer: Answer) -> None:
        self.last_read = None
        if answer.sql:
            self.say(f"SQL: {safe(answer.sql)}")
        if answer.kind == "answer":
            if not answer.warnings:  # a read the checks doubted is never kept as an example
                self.last_read = (question, answer.sql or "")
            self.say(" | ".join(safe(c) for c in answer.columns))
            for row in answer.rows[:MAX_ROWS_SHOWN]:
                self.say(" | ".join(safe(v) for v in row))
            if len(answer.rows) > MAX_ROWS_SHOWN:
                self.say(f"... {len(answer.rows) - MAX_ROWS_SHOWN} more rows")
            for note in answer.warnings:
                self.say(f"Note: {safe(note)}")
        elif answer.kind == "clarify":
            self.say(f"Question back: {safe(answer.text)}")
        elif answer.kind == "refuse":
            self.say(f"Cannot answer: {safe(answer.text)}")
        elif answer.kind == "refused":
            self.say(f"Refused: {safe(answer.text)}")
        elif answer.kind == "confirm" and answer.write_id is not None:
            self.confirm(answer)
        for key in answer.pending_keys:
            reply = self.decide(f"Use {safe(key.as_text())} to join these tables? [yes/no] ")
            if reply in ("yes", "y", "no", "n"):
                self.pipe.decide_key(key, confirmed=reply in ("yes", "y"))

    def confirm(self, answer: Answer) -> None:
        if answer.write_id is None:
            return
        self.say(safe(answer.text))
        if answer.typed_confirmation is not None:
            reply = self.decide(f"Type the table name {safe(answer.typed_confirmation)} to "
                                "confirm (anything else cancels): ")  # fmt: skip
            ok, typed = reply == answer.typed_confirmation, reply
        else:
            reply = self.decide("Apply this change? [yes/no] ")
            ok, typed = reply in ("yes", "y"), None
        if not ok:
            self.pipe.decline(answer.write_id)
            self.say("Cancelled.")
            return
        try:
            self.pipe.confirm(answer.write_id, typed=typed)
        except AuditNotWritten as exc:
            self.say(f"Done, with a warning: {safe(exc)}")
            return
        except Exception as exc:  # noqa: BLE001 - the executor's refusal, shown to the user
            self.say(f"Refused: {safe(exc)}")
            return
        self.say("Done.")

    def command(self, line: str) -> bool:
        """Run one session command; False to end the session."""
        if line in (":quit", ":q"):
            return False
        if line == ":undo":
            if self.decide("Undo the last confirmed change? [yes/no] ") not in ("yes", "y"):
                self.say("Not undone.")
                return True
            try:
                self.pipe.undo()
                self.say("Undone.")
            except AuditNotWritten as exc:
                self.say(f"Undone, with a warning: {safe(exc)}")
            except IndexError:
                self.say("Nothing to undo.")
            except Exception as exc:  # noqa: BLE001 - shown to the user, never hidden
                self.say(f"Cannot undo: {safe(exc)}")
        elif line == ":history":
            for entry in self.pipe.audit.entries()[-10:]:
                what = entry.get("chosen_sql") or entry.get("question", "")
                self.say(f"{safe(entry.get('outcome', '?'))}: {safe(what)}")
        elif line == ":remember":
            if self.last_read is None:
                self.say("No answered read to keep.")
            else:
                try:
                    self.pipe.remember(*self.last_read)
                except Exception as exc:  # noqa: BLE001 - shown to the user
                    self.say(f"Not kept: {safe(exc)}")
                else:
                    self.say(f"Kept as an example: {safe(self.last_read[1])}")
        else:
            self.say("Commands: :undo, :history, :remember, :quit")
        return True

    def loop(self) -> None:
        while True:
            line = self.read("> ")
            if line is None:
                return
            if not line:
                continue
            if line.startswith(":"):
                if not self.command(line):
                    return
                continue
            try:
                self.show(line, self.pipe.ask(line))
            except Exception as exc:  # noqa: BLE001 - one failed request does not end the session
                self.say(f"Error: {safe(exc)}")


def _state_dir(given: str | None, identity: str) -> Path:
    """The state folder, private to this user (0700)."""
    if given:
        folder = Path(given)
    else:
        root = Path.home() / ".nl2sql"
        root.mkdir(mode=0o700, exist_ok=True)
        folder = root / hashlib.sha256(identity.encode()).hexdigest()[:16]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def _model(args: argparse.Namespace) -> Model:  # pragma: no cover - loads the weights
    from nl2sql.serve import MLXModel

    base = args.base or os.environ.get("NL2SQL_BASE")
    if not base:
        raise SystemExit("give --base (the MLX model folder) or set NL2SQL_BASE")
    adapter = args.adapter or os.environ.get("NL2SQL_ADAPTER")
    return MLXModel(Path(base), Path(adapter) if adapter else None)


def main(
    argv: list[str] | None = None,
    *,
    model: Model | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    interactive: bool | None = None,
) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    if interactive is None:
        interactive = stdin.isatty()
    parser = argparse.ArgumentParser(prog="nl2sql", description="Ask a database in plain words.")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--db", help="a SQLite database file")
    where.add_argument("--mysql", help="a database on the local MySQL (see .env)")
    parser.add_argument("--state", help="folder for keys, examples, audit log and backups")
    parser.add_argument("--base", help="the MLX base model folder")
    parser.add_argument("--adapter", help="the fine-tuned adapter folder")
    sub = parser.add_subparsers(dest="command")
    ask = sub.add_parser("ask", help="ask one question")
    ask.add_argument("question")
    args = parser.parse_args(argv)
    backend: Backend
    if args.db:
        path = Path(args.db)
        if not path.exists():
            print(f"database not found: {path}", file=stdout)
            return 2
        backend = SqliteBackend(path)
    else:  # pragma: no cover - needs the local MySQL; covered by tests/mysql
        from nl2sql.mysql_setup import load_env

        backend = MysqlBackend(load_env(), args.mysql)
    try:
        backend.self_test()  # before loading the model: a failing database stops at once
        pipe = Pipeline(backend, model or _model(args), _state_dir(args.state, backend.identity))
    except FileNotFoundError as exc:
        print(f"not found: {exc}", file=stdout)
        return 2
    session = _Session(pipe, stdin, stdout, interactive)
    if args.command == "ask":
        session.show(args.question, pipe.ask(args.question))
    else:
        session.loop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
