"""Per-tier SQLite authorizer (PLAN.md §4.5 "Engine-level allow-list").

The gate approves a statement and the tier says what kind of change it may make; this
authorizer makes the engine itself refuse anything beyond that, so a statement that slips
past the gate still cannot do more than its approved tier. Measured engine facts it relies
on are pinned in tests/sqlite_behaviour/.

Always denied, whatever the tier: transaction control and savepoints (a user COMMIT would
end the dry run, slice 0.2), PRAGMA (also pragma_* table functions), ATTACH and DETACH (so
VACUUM INTO too), virtual tables, views, triggers, ANALYZE, any temporary object, writes to
any database but ``main``, and functions outside the allow-list.

Allowed per tier, only on the tables the policy names:

- READ (0): reads of the readable tables.
- ADD (1): + INSERT into the writable tables.
- CHANGE (2): + UPDATE and DELETE on the writable tables.
- DESTRUCTIVE (3): + the one schema action the gate approved, with SQLite's own bookkeeping
  for it (rows in sqlite_master, the ALTER helper functions, the index build step).

Triggers: SQLite reports every operation a trigger performs with the trigger's name, so a
trigger the user has not approved stops the statement. An approved trigger may still only
write the policy's writable tables, so its targets must be approved too. The executor's own
logging triggers (dry run) may only insert into its change-log table in ``temp``.

One Authorizer serves one statement: ``policy.authorizer()`` makes a fresh one each time, so
state such as "an ALTER is running" never carries over to the next statement.

Known engine gaps the gate closes instead: INSERT OR REPLACE deletes the displaced row with
no DELETE callback (slice 0.2), and NATURAL JOIN / JOIN ... USING report no read at all for
the joined table (slice 2.2). The dry run's row-count cross-check (slice 2.4) is the second
line for the first.

Foreign-key cascades reach the authorizer as plain deletes and updates on the child tables
(slice 0.2), so a cascade is denied unless its tables are in ``extra_writable``; the executor
computes them from the foreign keys and shows them in the dry run.

The executor installs the authorizer after its own BEGIN and removes it before its ROLLBACK
or COMMIT.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from nl2sql.executor.tiers import Tier, assign_tier
from nl2sql.gate import GateDecision, SchemaAction

S = sqlite3

ALLOWED_FUNCTIONS = frozenset(
    {
        # aggregates
        "count", "sum", "total", "avg", "min", "max", "group_concat", "string_agg",
        # text
        "lower", "upper", "length", "substr", "substring", "trim", "ltrim", "rtrim",
        "replace", "instr", "like", "glob", "printf", "format", "concat", "concat_ws",
        # numbers and nulls
        "abs", "round", "coalesce", "ifnull", "nullif", "iif", "typeof", "sign",
        # dates
        "date", "time", "datetime", "julianday", "strftime", "unixepoch",
        # window functions
        "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile",
        "lag", "lead", "first_value", "last_value", "nth_value",
    }
)  # fmt: skip

# Engine limits applied before any user SQL runs (slice 0.5 security review: a doubling string
# in a recursive CTE reached 1.2 GB of memory inside the time limit).
ENGINE_LIMITS = {
    sqlite3.SQLITE_LIMIT_LENGTH: 1_000_000,  # largest string or blob, bytes
    sqlite3.SQLITE_LIMIT_SQL_LENGTH: 100_000,  # longest statement, bytes
    sqlite3.SQLITE_LIMIT_EXPR_DEPTH: 200,
    sqlite3.SQLITE_LIMIT_COMPOUND_SELECT: 50,
}


_ROW_WRITES = {S.SQLITE_INSERT: "INSERT", S.SQLITE_UPDATE: "UPDATE", S.SQLITE_DELETE: "DELETE"}
_TIER_WRITES: dict[Tier, frozenset[int]] = {
    Tier.READ: frozenset(),
    Tier.ADD: frozenset({S.SQLITE_INSERT}),
    Tier.CHANGE: frozenset({S.SQLITE_INSERT, S.SQLITE_UPDATE, S.SQLITE_DELETE}),
    Tier.DESTRUCTIVE: frozenset({S.SQLITE_INSERT, S.SQLITE_UPDATE, S.SQLITE_DELETE}),
}
_ALWAYS_DENIED = {
    S.SQLITE_TRANSACTION: "transaction control",
    S.SQLITE_SAVEPOINT: "transaction control (savepoint)",
    S.SQLITE_PRAGMA: "PRAGMA",
    S.SQLITE_ATTACH: "ATTACH",
    S.SQLITE_DETACH: "DETACH",
    S.SQLITE_ANALYZE: "ANALYZE",
    S.SQLITE_CREATE_VTABLE: "virtual tables",
    S.SQLITE_DROP_VTABLE: "virtual tables",
    S.SQLITE_CREATE_VIEW: "views",
    S.SQLITE_DROP_VIEW: "views",
    S.SQLITE_CREATE_TRIGGER: "triggers",
    S.SQLITE_DROP_TRIGGER: "triggers",
    S.SQLITE_CREATE_TEMP_TABLE: "temporary objects",
    S.SQLITE_CREATE_TEMP_INDEX: "temporary objects",
    S.SQLITE_CREATE_TEMP_TRIGGER: "temporary objects",
    S.SQLITE_CREATE_TEMP_VIEW: "temporary objects",
    S.SQLITE_DROP_TEMP_TABLE: "temporary objects",
    S.SQLITE_DROP_TEMP_INDEX: "temporary objects",
    S.SQLITE_DROP_TEMP_TRIGGER: "temporary objects",
    S.SQLITE_DROP_TEMP_VIEW: "temporary objects",
}
_SCHEMA_ACTIONS: dict[str, frozenset[int]] = {
    "create_table": frozenset({S.SQLITE_CREATE_TABLE}),
    "create_index": frozenset({S.SQLITE_CREATE_INDEX, S.SQLITE_REINDEX}),
    "drop_table": frozenset({S.SQLITE_DROP_TABLE, S.SQLITE_DROP_INDEX}),
    "drop_index": frozenset({S.SQLITE_DROP_INDEX}),
    "alter_table": frozenset({S.SQLITE_ALTER_TABLE}),
}
# Functions the engine itself calls while running ALTER TABLE (measured 15 Nov).
_ALTER_FUNCTIONS = frozenset(
    {"sqlite_rename_table", "sqlite_rename_column", "sqlite_rename_test",
     "sqlite_drop_column", "sqlite_rename_quotefix", "printf", "substr", "like", "length"}
)  # fmt: skip
_SCHEMA_TABLES = frozenset({"sqlite_master", "sqlite_schema", "sqlite_temp_master"})
_LOGGER_FUNCTIONS = frozenset({"quote", "json_array", "typeof", "hex"})


@dataclass(frozen=True)
class AuthPolicy:
    tier: Tier
    readable: frozenset[str]
    writable: frozenset[str]
    schema_action: SchemaAction | None = None
    approved_triggers: frozenset[str] = frozenset()
    logger_triggers: frozenset[str] = frozenset()
    logger_table: str = "_chg"
    cte_names: frozenset[str] = frozenset()  # from the gate decision
    known_triggers: frozenset[str] = frozenset()  # the database's real triggers

    def authorizer(self) -> Authorizer:
        return Authorizer(self)


@dataclass
class Authorizer:
    policy: AuthPolicy
    denied: list[str] = field(default_factory=list)
    _altering: bool = False

    def _deny(self, reason: str) -> int:
        self.denied.append(reason)
        return S.SQLITE_DENY

    def __call__(
        self, action: int, arg1: str | None, arg2: str | None, db: str | None, trig: str | None
    ) -> int:
        p = self.policy
        if (
            action == S.SQLITE_DROP_TEMP_TRIGGER
            and arg1 in p.logger_triggers
            and p.schema_action in ("drop_table", "alter_table")
        ):
            return S.SQLITE_OK  # dropping or rebuilding a table drops the executor's own loggers
        if action in _ALWAYS_DENIED:
            return self._deny(f"{_ALWAYS_DENIED[action]} is not allowed")
        if trig is not None and trig in p.logger_triggers:
            return self._logger(action, arg1, arg2, db)
        if trig is not None and trig.lower() in p.cte_names:
            # Inside a CTE body SQLite puts the CTE's name in the trigger slot (slice 2.2).
            if trig.lower() in p.known_triggers:
                return self._deny(f"CTE {trig} has the name of a trigger; rename the CTE")
            trig = None
        if trig is not None and trig not in p.approved_triggers:
            return self._deny(f"trigger {trig} has not been approved")
        if action in (S.SQLITE_SELECT, S.SQLITE_RECURSIVE):
            return S.SQLITE_OK
        if action == S.SQLITE_READ:
            return self._read(arg1, arg2, db)
        if action == S.SQLITE_FUNCTION:
            return self._function(arg2)
        if action in _ROW_WRITES:
            return self._row_write(action, arg1, db)
        return self._schema(action, arg1, arg2, db)

    def _read(self, table: str | None, column: str | None, db: str | None) -> int:
        name = (table or "").lower()
        p = self.policy
        if db == "main" and (name in p.readable or name in p.writable):
            return S.SQLITE_OK
        if name in _SCHEMA_TABLES and p.schema_action is not None and db in ("main", "temp"):
            return S.SQLITE_OK  # SQLite reads its schema while running DDL
        if db is None and column == "" and (name in p.readable or name in p.cte_names):
            # A column-less read (count(*), ORDER BY) reports the real table, or a recursive
            # CTE's own name. Only readable tables and the statement's CTEs pass (slice 2.2
            # review: a looser rule let count(*) read any table).
            return S.SQLITE_OK
        return self._deny(f"reading {db}.{name} is not allowed")

    def _function(self, name: str | None) -> int:
        fn = (name or "").lower()
        if fn in ALLOWED_FUNCTIONS or (self._altering and fn in _ALTER_FUNCTIONS):
            return S.SQLITE_OK
        return self._deny(f"function {fn} is not allowed")

    def _row_write(self, action: int, table: str | None, db: str | None) -> int:
        p = self.policy
        name = (table or "").lower()
        op = _ROW_WRITES[action]
        if p.schema_action == "drop_table" and (db, name, action) == (
            "temp",
            "sqlite_temp_master",
            S.SQLITE_DELETE,
        ):
            return S.SQLITE_OK  # the dropped table's own logger triggers go with it
        if self._altering and (db, name, action) == ("temp", "sqlite_temp_master", S.SQLITE_UPDATE):
            return S.SQLITE_OK  # RENAME rewrites references in the temp schema (slice 1.3)
        if db != "main":
            return self._deny(f"{op} into {db}.{name} is not allowed")
        if name in _SCHEMA_TABLES:
            if p.schema_action is not None and p.tier is Tier.DESTRUCTIVE:
                return S.SQLITE_OK  # bookkeeping for the approved schema change
            return self._deny(f"{op} on {name} is not allowed")
        if action not in _TIER_WRITES[p.tier]:
            return self._deny(f"{op} on {name} is not allowed for tier {p.tier.name}")
        if name not in p.writable:
            return self._deny(f"{op} on {name} is not allowed: not an approved table")
        return S.SQLITE_OK

    def _schema(self, action: int, arg1: str | None, arg2: str | None, db: str | None) -> int:
        p = self.policy
        allowed = _SCHEMA_ACTIONS.get(p.schema_action or "", frozenset())
        if p.tier is not Tier.DESTRUCTIVE or action not in allowed:
            return self._deny(f"schema operation {action} ({arg1}) is not allowed")
        if action == S.SQLITE_ALTER_TABLE:
            target = arg2
        elif action in (S.SQLITE_CREATE_INDEX, S.SQLITE_DROP_INDEX):
            target = arg2  # (index name, table name)
        elif action == S.SQLITE_REINDEX:
            return S.SQLITE_OK if db == "main" else self._deny("reindex outside main")
        else:
            target = arg1
        if (target or "").lower() not in p.writable:
            return self._deny(f"schema operation on {target} is not allowed: not approved")
        if action == S.SQLITE_ALTER_TABLE:
            self._altering = True
        return S.SQLITE_OK

    def _logger(self, action: int, arg1: str | None, arg2: str | None, db: str | None) -> int:
        p = self.policy
        if action == S.SQLITE_INSERT and db == "temp" and arg1 == p.logger_table:
            return S.SQLITE_OK
        if action == S.SQLITE_READ:
            return S.SQLITE_OK
        if action == S.SQLITE_FUNCTION and (arg2 or "").lower() in _LOGGER_FUNCTIONS:
            return S.SQLITE_OK
        return self._deny(f"the change logger may not perform operation {action} on {arg1}")


def foreign_key_neighbours(con: sqlite3.Connection, tables: frozenset[str]) -> frozenset[str]:
    """Tables linked to ``tables`` by a foreign key in either direction. SQLite reads them to
    enforce the keys when ``tables`` change, so the policy must let it. Run this with the
    executor's own connection before the authorizer is installed."""
    links: set[tuple[str, str]] = set()
    names = [
        str(r[0]) for r in con.execute("select name from main.sqlite_master where type = 'table'")
    ]
    for child in names:
        quoted = '"' + child.replace('"', '""') + '"'
        for row in con.execute(f"pragma main.foreign_key_list({quoted})"):
            links.add((child.lower(), str(row[2]).lower()))
    wanted = {t.lower() for t in tables}
    return frozenset(
        other
        for child, parent in links
        for name, other in ((child, parent), (parent, child))
        if name in wanted and other not in wanted
    )


def policy_for(
    decision: GateDecision,
    tier: Tier | None = None,
    *,
    approved_triggers: frozenset[str] = frozenset(),
    extra_writable: frozenset[str] = frozenset(),
    extra_readable: frozenset[str] = frozenset(),
    logger_triggers: frozenset[str] = frozenset(),
    known_triggers: frozenset[str] = frozenset(),
) -> AuthPolicy:
    """The policy for a gate-approved statement. ``tier`` defaults to its static tier and
    may only raise it (after the dry run), never lower it. ``extra_readable`` is typically
    ``foreign_key_neighbours`` of the written tables; ``extra_writable`` the tables a cascade
    or an approved trigger changes."""
    static = assign_tier(decision)
    chosen = static if tier is None else tier
    if chosen < static:
        raise ValueError(f"cannot lower tier {static.name} to {chosen.name}")
    writable = decision.tables_written | {t.lower() for t in extra_writable}
    return AuthPolicy(
        tier=chosen,
        readable=decision.tables_read | writable | {t.lower() for t in extra_readable},
        writable=writable,
        schema_action=decision.schema_action,
        approved_triggers=approved_triggers,
        logger_triggers=logger_triggers,
        cte_names=decision.cte_names,
        known_triggers=frozenset(t.lower() for t in known_triggers),
    )


def triggers_of(con: sqlite3.Connection) -> frozenset[str]:
    """The database's own trigger names (run before the authorizer is installed)."""
    rows = con.execute("select name from main.sqlite_master where type = 'trigger'").fetchall()
    return frozenset(str(r[0]).lower() for r in rows)


def is_authorization_error(exc: Exception) -> bool:
    """SQLite's own wording when the authorizer denied something: "not authorized", or
    "access to ... is prohibited" for a denied column read."""
    message = str(exc)
    return "not authorized" in message or "is prohibited" in message


def refusal_reason(denied: list[str], exc: Exception) -> str:
    """Why a statement was refused: the authorizer's own reason when the engine's error is an
    authorization error, otherwise the engine's error itself, so a constraint failure is not
    reported as an unrelated earlier denial (phase 2 review)."""
    if denied and is_authorization_error(exc):
        return denied[0]
    return str(exc)
