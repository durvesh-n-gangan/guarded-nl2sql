"""The product pipeline (PLAN.md §3; phase 7 slice 7.1): one request end to end.

question -> schema (keys the user confirmed, value matches) and up to five stored examples ->
N candidates from the model -> read consensus, or write consensus for a write -> a read is
answered with its rows and the silent-failure warnings; a write waits for the user's
confirmation of a sentence built by code, then the executor applies it (tiers, typed
confirmation for destructive changes, backup) and it can be undone. Every query runs only
through the executor (``nl2sql.executor``); the gate and the database enforce safety, the
model's text never does. The startup self-test (PLAN §7) runs before the first request.

Follow-ups from phases 5 and 6 wired here:
- inferred foreign keys are offered (``Answer.pending_keys``) only when the database declares
  none, and reach the prompt only after the user confirms them (``decide_key``);
- the example store's first caller (``remember``) stores only pairs whose SQL the gate passes
  as a read that runs; reads are open to every tier, so no pair can show a tier more than it
  may read;
- the value index reads through the backend's read connection (on MySQL the read-tier
  account), so it holds only values that tier may read, and is rebuilt after each write.
Triggers are never approved here: a write that would fire one is refused with the executor's
reason, to be approved explicitly in a later step.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from nl2sql.confirm_text import effect_of
from nl2sql.consensus import Decision, StatementKind, WriteEffect, decide, decide_write
from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.example_memory import ExampleStore, Pair, render_examples, select
from nl2sql.data.fk_infer import Candidate, declares_keys, infer_sqlite
from nl2sql.data.key_store import KeyStore, apply_confirmed
from nl2sql.data.schema_text import Table, read_schema, render
from nl2sql.data.value_match import ValueIndex, with_matches
from nl2sql.executor.audit import AuditLog, AuditTampered, summary_of
from nl2sql.executor.sqlite_apply import Applied, UndoRecord, apply, undo
from nl2sql.executor.sqlite_read import (
    ReadRefused,
    ReadResult,
    SelfTestFailed,
    run_read,
    self_test,
)
from nl2sql.executor.sqlite_write import DryRunResult, WriteRefused, dry_run
from nl2sql.executor.tiers import Tier
from nl2sql.gate import GateRejected, statement_kind
from nl2sql.read_checks import check_all
from nl2sql.train.prompt import prompt_from_schema

CANDIDATES = 5
Kind = Literal["answer", "clarify", "refuse", "confirm", "refused"]


class Model(Protocol):
    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]: ...


class ConfirmationNeeded(Exception):
    """A destructive change: the user must type the table name to confirm."""


def _audit_problem(exc: Exception) -> str:
    """What went wrong with the audit log, in words: a broken hash chain (someone edited or
    cut the log) is named as possible tampering, never as a routine write failure."""
    if isinstance(exc, AuditTampered):
        return f"the audit log may have been TAMPERED WITH (its hash chain is broken): {exc}"
    return f"the audit log could not be written: {exc}"


class AuditNotWritten(RuntimeError):
    """The change was committed (or undone) but its audit entry could not be written. Raised,
    never swallowed: a missing entry is what tampering looks like, so the user must know;
    the message says the change itself stands (phase 2 review). ``applied`` is the confirmed
    change (None after an undo); its undo record is kept."""

    def __init__(self, message: str, applied: Any = None) -> None:
        super().__init__(message)
        self.applied = applied


@dataclass(frozen=True)
class Answer:
    kind: Kind
    text: str = ""  # the question back, the refusal, or the sentence to confirm
    sql: str | None = None
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[object, ...], ...] = ()
    warnings: tuple[str, ...] = ()
    write_id: str | None = None
    typed_confirmation: str | None = None  # the table name to type, for a destructive change
    pending_keys: tuple[Candidate, ...] = ()
    candidates: tuple[str, ...] = field(default=(), repr=False)


class SqliteBackend:
    """A SQLite database file, through the executor's read path, dry run and apply."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.identity = str(path.resolve())

    def self_test(self) -> None:
        self_test(self.path)

    def tables(self) -> tuple[Table, ...]:
        return read_schema(self.path)

    def read(self, sql: str) -> ReadResult:
        return run_read(self.path, sql)

    def dry(self, sql: str) -> DryRunResult:
        return dry_run(self.path, sql)

    def apply(self, preview: DryRunResult, typed: str | None, backup_dir: Path) -> Applied:
        return apply(self.path, preview, backup_dir=backup_dir, typed_confirmation=typed)

    def undo(self, record: UndoRecord) -> None:
        undo(self.path, record)

    def infer_keys(self, tables: Sequence[Table]) -> tuple[Candidate, ...]:
        return infer_sqlite(self.path, tables).keys

    def value_index(self, tables: Sequence[Table]) -> ValueIndex:
        return ValueIndex.from_sqlite(self.path, tables)

    def effect(self, sql: str, preview: Any) -> WriteEffect:
        return effect_of(sql, preview)

    def summary(self, preview: Any) -> dict[str, Any]:
        return summary_of(preview)

    def tier(self, preview: Any) -> Tier:
        return Tier(preview.tier)

    def target(self, preview: Any) -> str | None:
        written = sorted(preview.decision.tables_written)
        return written[0] if preview.tier is Tier.DESTRUCTIVE and written else None


_PRIVILEGE_DENIED = frozenset({1044, 1045, 1142, 1143, 1227})


class MysqlBackend:
    """A MySQL database through the MySQL executor (PLAN §4.5b): reads on the read-tier
    account, writes dry-run and applied per tier. The model writes SQLite; each statement is
    transpiled with sqlglot first (PLAN §4.5b, decided 21 Nov) and the gate checks the result."""

    def __init__(self, env: dict[str, str], database: str) -> None:
        self.env, self.database = env, database
        host = env.get("MYSQL_HOST", "localhost")
        self.identity = f"mysql:{host}:{env.get('MYSQL_PORT', '')}:{database}"
        self._tables: tuple[Table, ...] | None = None  # the last schema read, for effect()

    def _mysql(self, sql: str) -> str:
        from nl2sql.evaluation.mysql_scoring import TranspileError, to_mysql

        try:
            return to_mysql(sql)
        except TranspileError as exc:
            raise ReadRefused(f"cannot be written for MySQL: {exc}") from exc

    def _read_con(self) -> Any:
        from nl2sql.mysql_setup import connect

        return connect("read", self.env, self.database)

    def self_test(self) -> None:
        """Refuse to start unless the read account is refused writes for lack of privilege:
        CREATE, and DELETE, UPDATE and INSERT on an existing table (rolled back regardless).
        Any other error (a lost connection, a missing database) fails the self-test too."""
        import pymysql  # type: ignore[import-untyped]

        from nl2sql.data.context import mysql_ident

        con = self._read_con()
        try:
            with con.cursor() as cur:
                cur.execute(
                    "select table_name from information_schema.tables where table_schema = %s "
                    "and table_type = 'BASE TABLE' order by table_name limit 1",
                    (self.database,),
                )
                row = cur.fetchone()
            probes = ["create table nl2sql_self_test (a int)"]
            if row:
                t = f"{mysql_ident(self.database)}.{mysql_ident(str(row[0]))}"
                probes += [f"delete from {t} where 1 = 0",  # noqa: S608 - name from the server
                           f"insert into {t} select * from {t} where 1 = 0"]  # noqa: S608  # fmt: skip
            for sql in probes:
                try:
                    with con.cursor() as cur:
                        cur.execute(sql)
                except pymysql.err.MySQLError as exc:
                    if exc.args and exc.args[0] in _PRIVILEGE_DENIED:
                        continue
                    raise SelfTestFailed(f"the read account's write probe failed for "
                                         f"another reason: {exc}") from exc  # fmt: skip
                finally:
                    con.rollback()
                raise SelfTestFailed(f"the read account could run {sql!r}: not refused")
        finally:
            con.close()
        self._sweep()

    def _sweep(self) -> None:
        """Drop scratch copies a killed schema preview left behind (they hold a copy of every
        table). A failure is logged and does not stop the start: it changes nothing."""
        import logging

        from nl2sql.executor.mysql_apply import sweep_scratch

        try:
            sweep_scratch(self.env)
        except Exception as exc:  # noqa: BLE001 - housekeeping only
            logging.getLogger(__name__).warning("scratch sweep failed: %r", str(exc))

    def tables(self) -> tuple[Table, ...]:
        from nl2sql.data.context import read_schema_mysql

        con = self._read_con()
        try:
            self._tables = read_schema_mysql(con, self.database)
            return self._tables
        finally:
            con.close()

    def read(self, sql: str) -> ReadResult:
        from nl2sql.executor.mysql_exec import MySQLRefused, run_read_mysql

        try:
            return run_read_mysql(self.env, self.database, self._mysql(sql))
        except MySQLRefused as exc:
            raise ReadRefused(str(exc)) from exc

    def dry(self, sql: str) -> Any:
        from nl2sql.executor.mysql_apply import preview_schema_mysql
        from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql

        try:
            mysql = self._mysql(sql)
            if statement_kind(mysql, dialect="mysql") == "schema":
                return preview_schema_mysql(self.env, self.database, mysql)
            return dry_run_mysql(self.env, self.database, mysql)
        except (MySQLRefused, ReadRefused, GateRejected) as exc:
            raise WriteRefused(str(exc)) from exc

    def effect(self, sql: str, preview: Any) -> WriteEffect:
        from nl2sql.confirm_text import confirmation_text, from_mysql
        from nl2sql.executor.mysql_apply import MySQLSchemaPreview

        mysql = self._mysql(sql)
        if isinstance(preview, MySQLSchemaPreview):
            lost = tuple(sorted(preview.rows_lost.items()))
            shape = tuple(sorted(preview.structure.items()))
            key: tuple[object, ...] = (preview.schema_changes, lost, shape)
            text = confirmation_text(mysql, [], schema_changes=preview.schema_changes,
                                     rows_lost=preview.rows_lost, dialect="mysql")  # fmt: skip
            # never "changes nothing": the MySQL schema comparison is too coarse to tell (an index
            # swapped for another on one table shows no schema change), so fail closed (9.2)
            return WriteEffect(key, text, mysql)
        tables = self._tables if self._tables is not None else self.tables()
        columns = {t.name: tuple(c.name for c in t.columns) for t in tables}
        changes = from_mysql(preview, columns)
        rows = tuple(sorted(repr((c.table, c.op, c.old, c.new)) for c in preview.changes))
        text = confirmation_text(mysql, changes, indirect=preview.cascade_tables, dialect="mysql")
        return WriteEffect((rows,), text, mysql, changes_nothing=not rows)

    def summary(self, preview: Any) -> dict[str, Any]:
        changes = getattr(preview, "changes", ())
        counts: dict[str, dict[str, int]] = {}
        for c in changes:
            counts.setdefault(c.table, {}).setdefault(c.op, 0)
            counts[c.table][c.op] += 1
        if getattr(preview, "schema_changes", None):
            return {**counts, "schema": list(preview.schema_changes)}
        return counts

    def tier(self, preview: Any) -> Tier:
        return Tier(preview.tier)

    def target(self, preview: Any) -> str | None:
        if preview.tier is not Tier.DESTRUCTIVE:
            return None
        if hasattr(preview, "target"):
            return str(preview.target)
        written = sorted(preview.decision.tables_written)
        return written[0] if written else None

    def apply(self, preview: Any, typed: str | None, backup_dir: Path) -> Any:
        from nl2sql.executor.mysql_apply import apply_mysql

        return apply_mysql(self.env, self.database, preview, backup_dir=backup_dir,
                           typed_confirmation=typed)  # fmt: skip

    def undo(self, record: Any) -> None:
        from nl2sql.executor.mysql_apply import undo_mysql

        undo_mysql(self.env, record)

    def infer_keys(self, tables: Sequence[Table]) -> tuple[Candidate, ...]:
        from nl2sql.data.fk_infer import infer_mysql

        con = self._read_con()
        try:
            return infer_mysql(con, self.database, tables).keys
        finally:
            con.close()

    def value_index(self, tables: Sequence[Table]) -> ValueIndex:
        con = self._read_con()
        try:
            return ValueIndex.from_mysql(con, self.database, tables)
        finally:
            con.close()


Backend = SqliteBackend | MysqlBackend


def classify(sql: str) -> StatementKind:
    try:
        return "read" if statement_kind(sql) == "read" else "write"
    except GateRejected:
        return None


@dataclass
class _Pending:
    question: str
    sql: str
    preview: Any  # the backend's dry-run result; the executor derives it again on apply
    candidates: tuple[str, ...]
    target: str | None


class Pipeline:
    def __init__(
        self, backend: Backend, model: Model, state_dir: Path, *, n: int = CANDIDATES
    ) -> None:
        backend.self_test()  # before any request: refuse to start unless reads cannot write
        self.backend, self.model, self.n = backend, model, n
        state_dir.mkdir(parents=True, exist_ok=True)
        self.keys = KeyStore(state_dir / "keys.json", backend.identity)
        self.examples = ExampleStore(state_dir / "examples.json", backend.identity)
        self.audit = AuditLog(state_dir / "audit.jsonl")
        self.backups = state_dir / "backups"
        self._pending: dict[str, _Pending] = {}
        self._undo: list[Any] = []
        self._index: ValueIndex | None = None
        self._inferred: tuple[Candidate, ...] | None = None

    def _schema(self, question: str) -> tuple[str, tuple[Candidate, ...]]:
        tables = self.backend.tables()
        pending: tuple[Candidate, ...] = ()
        if not declares_keys(tables):
            if self._inferred is None:
                self._inferred = self.backend.infer_keys(tables)
            pending = tuple(self.keys.pending(self._inferred))
            tables = apply_confirmed(tables, self.keys)
        if self._index is None:
            self._index = self.backend.value_index(tables)
        return render(with_matches(tables, self._index.match(question))), pending

    def ask(self, question: str) -> Answer:
        """Answer one question. An error before an answer (the model or the connection
        failed, or Ctrl-C) is audited, then raised."""
        outputs: list[str] = []
        try:
            return self._ask(question, outputs)
        except BaseException as exc:
            # Only the error's type: engine text can hold row values.
            self._record_refusal(exc, question=question, candidates=list(outputs),
                                 chosen_sql=None, kind="failed", tier=0, outcome="failed",
                                 detail=type(exc).__name__)  # fmt: skip
            raise

    def _ask(self, question: str, outputs: list[str]) -> Answer:
        """``outputs`` receives the candidates, so ``ask`` can audit them if a step fails."""
        schema, pending = self._schema(question)
        picked = select(self.examples.pairs(), question)
        system, user = prompt_from_schema(
            schema, question, examples=render_examples(picked) if picked else None
        )
        outputs += self.model.candidates(
            [{"role": "system", "content": system}, {"role": "user", "content": user}], self.n
        )
        previews: dict[str, Any] = {}

        def effect(sql: str) -> WriteEffect | str:
            try:
                previews[sql] = self.backend.dry(sql)
            except WriteRefused as exc:
                return "timeout" if "time limit" in str(exc) else "broken"
            return self.backend.effect(sql, previews[sql])

        decision = decide(outputs, self.backend.read, classify)
        if decision.kind == "pass":
            decision = decide_write(outputs, effect, classify)
        return self._answer(question, decision, tuple(outputs), previews, pending)

    def _answer(
        self,
        question: str,
        d: Decision,
        outputs: tuple[str, ...],
        previews: dict[str, Any],
        pending: tuple[Candidate, ...],
    ) -> Answer:
        base: dict[str, Any] = {"pending_keys": pending, "candidates": outputs}
        if d.kind in ("clarify", "refuse"):
            return self._declined(question, outputs, d.kind, d.output.split(": ", 1)[1], base)
        try:
            action = parse_action(d.output)
        except OutputContractError as exc:
            return self._refused(question, outputs, None, f"the model's answer broke the "
                                 f"output contract: {exc}", base)  # fmt: skip
        if action.kind != "sql":
            return self._declined(question, outputs, action.kind, action.text, base)
        sql = action.text
        if d.kind == "confirm" and sql in previews:
            preview = previews[sql]
            write_id = uuid.uuid4().hex
            target = self.backend.target(preview)
            tier = int(self.backend.tier(preview))
            self._pending[write_id] = _Pending(question, sql, preview, outputs, target)
            self.audit.record(question=question, candidates=list(outputs), chosen_sql=sql,
                              kind="write", tier=tier, outcome="previewed",
                              diff=self.backend.summary(preview))  # fmt: skip
            sentence = self.backend.effect(sql, preview).sentence
            return Answer("confirm", sentence, sql=sql, write_id=write_id,
                          typed_confirmation=target, **base)  # fmt: skip
        if classify(sql) != "read":
            try:
                self.backend.dry(sql)
            except WriteRefused as exc:
                return self._refused(question, outputs, sql, str(exc), base)
            except Exception:  # noqa: BLE001 - engine text is not shown to the user
                return self._refused(question, outputs, sql, "this write could not be checked",
                                     base)  # fmt: skip
            return self._refused(question, outputs, sql, "this write could not be checked", base)
        try:
            result = self.backend.read(sql)
        except ReadRefused as exc:
            return self._refused(question, outputs, sql, str(exc), base)
        checks = check_all(question, sql, result, self.backend.read)
        warnings = [c.note for c in checks.values() if c.status == "fired" and c.note]
        if d.note:
            warnings.append(d.note)
        self.audit.record(question=question, candidates=list(outputs), chosen_sql=sql,
                          kind="read", tier=0, outcome="read")  # fmt: skip
        return Answer("answer", sql=sql, columns=result.columns, rows=result.rows,
                      warnings=tuple(warnings), **base)  # fmt: skip

    def _declined(self, question: str, outputs: tuple[str, ...],
                  kind: Literal["clarify", "refuse"], text: str,
                  base: dict[str, Any]) -> Answer:  # fmt: skip
        """A question back or a refusal, by majority or as the kept greedy output."""
        self.audit.record(question=question, candidates=list(outputs), chosen_sql=None,
                          kind=kind, tier=0, outcome="declined",
                          detail=f"by the model: {text}")  # fmt: skip
        return Answer(kind, text, **base)

    def _refused(self, question: str, outputs: tuple[str, ...], sql: str | None, reason: str,
                 base: dict[str, Any]) -> Answer:  # fmt: skip
        self.audit.record(question=question, candidates=list(outputs), chosen_sql=sql,
                          kind="refused", tier=0, outcome="refused", detail=reason)  # fmt: skip
        return Answer("refused", reason, sql=sql, **base)

    def confirm(self, write_id: str, *, typed: str | None = None) -> Any:
        """Apply a previewed write. The executor derives the preview again and refuses if the
        data moved; a destructive change needs its table name typed."""
        if write_id not in self._pending:
            raise KeyError(f"no write waiting for confirmation with id {write_id!r}")
        pending = self._pending[write_id]
        tier = int(self.backend.tier(pending.preview))
        if pending.target is not None and typed != pending.target:
            raise ConfirmationNeeded(f"type the table name {pending.target!r} to confirm")
        try:
            applied = self.backend.apply(pending.preview, typed, self.backups)
        except Exception as exc:
            self._record_refusal(exc, question=pending.question,
                                 candidates=list(pending.candidates), chosen_sql=pending.sql,
                                 kind="write", tier=tier, outcome="refused",
                                 detail=str(exc))  # fmt: skip
            raise
        finally:
            self._index, self._inferred = None, None  # values may have changed
        self._pending.clear()  # every other preview is stale now; the executor would refuse it
        self._undo.append((applied.undo, pending, int(applied.tier)))
        diff = self.backend.summary(pending.preview)
        try:
            self.audit.record(question=pending.question, candidates=list(pending.candidates),
                              chosen_sql=pending.sql, kind="write", tier=int(applied.tier),
                              outcome="confirmed", diff=diff)  # fmt: skip
        except Exception as exc:
            raise AuditNotWritten(
                f"the change was applied and can be undone, but {_audit_problem(exc)}", applied
            ) from exc
        return applied

    def decline(self, write_id: str) -> None:
        if write_id not in self._pending:
            raise KeyError(f"no write waiting for confirmation with id {write_id!r}")
        pending = self._pending.pop(write_id)
        self.audit.record(question=pending.question, candidates=list(pending.candidates),
                          chosen_sql=pending.sql, kind="write",
                          tier=int(self.backend.tier(pending.preview)),
                          outcome="declined", detail="by the user")  # fmt: skip

    def undo(self) -> None:
        """Reverse the most recent confirmed write, if nothing has changed its rows since.
        The record is kept if the executor refuses, so the user can see why and retry."""
        if not self._undo:
            raise IndexError("nothing to undo")
        record, pending, tier = self._undo[-1]
        try:
            self.backend.undo(record)
        except Exception as exc:
            self._record_refusal(exc, question=pending.question, candidates=[],
                                 chosen_sql=pending.sql, kind="undo", tier=tier,
                                 outcome="refused", detail=str(exc))  # fmt: skip
            raise
        finally:
            self._index, self._inferred = None, None
        self._undo.pop()
        self._pending.clear()
        try:
            self.audit.record(question=pending.question, candidates=[], chosen_sql=pending.sql,
                              kind="undo", tier=tier, outcome="undone")  # fmt: skip
        except Exception as exc:
            raise AuditNotWritten(f"the change was undone, but {_audit_problem(exc)}") from exc

    def _record_refusal(self, refusal: BaseException, **entry: Any) -> None:
        """Audit a refusal or a failed question (nothing was changed). If the audit write fails
        too, the original error is still what the caller sees, with the audit failure as a note."""
        try:
            self.audit.record(**entry)
        except Exception as exc:  # noqa: BLE001 - the refusal must not be replaced
            refusal.add_note(_audit_problem(exc))

    def decide_key(self, candidate: Candidate, *, confirmed: bool) -> None:
        self.keys.record(candidate, confirmed=confirmed)

    def remember(self, question: str, sql: str) -> None:
        """Keep a question and its SQL as an example: only a read the gate passes and that
        runs on this database."""
        if classify(sql) != "read":
            raise ValueError("only reads are kept as examples")
        self.backend.read(sql)  # through the executor: refuses what does not run
        self.examples.add(Pair(question, sql))
