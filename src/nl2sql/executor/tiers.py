"""Risk tiers (PLAN.md §4.4).

=====  ===========  ===========================================================================
tier   name         statements
=====  ===========  ===========================================================================
0      READ         SELECT: runs at once, read-only, row and time limits
1      ADD          INSERT (including INSERT ... ON CONFLICT DO NOTHING): dry run, new rows
                    shown, one-click confirm
2      CHANGE       UPDATE with a WHERE, an upsert, or a DELETE whose WHERE is an exact
                    primary-key lookup: dry run, before-and-after diff, confirm
3      DESTRUCTIVE  UPDATE or DELETE without WHERE, any other DELETE (a bulk delete),
                    TRUNCATE, and every schema change: backup first, typed confirmation,
                    never auto-approved
=====  ===========  ===========================================================================

``assign_tier`` gives the static tier from the gate's decision. After the dry run,
``escalate_tables`` moves a tier-2 statement to tier 3 when it would change more than
TIER2_ROW_LIMIT rows in all tables together (cascaded and trigger rows included) or more
than half of any table. Because each request is one statement,
deletes are also counted per session (``DeleteBudget``): once the rows deleted in the last
hour pass TIER2_ROW_LIMIT, every further delete is tier 3.

CREATE TABLE and CREATE INDEX lose no data but are tier 3 here (a decision of slice 2.2:
PLAN.md does not list them; tier 3 is the conservative choice, and on MySQL they need the
destructive account anyway).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum

from nl2sql.gate import GateDecision

TIER2_ROW_LIMIT = 20
BUDGET_WINDOW_S = 3600.0


class Tier(IntEnum):
    READ = 0
    ADD = 1
    CHANGE = 2
    DESTRUCTIVE = 3


def assign_tier(decision: GateDecision) -> Tier:
    if decision.kind == "read":
        return Tier.READ
    if decision.kind == "insert":
        return Tier.CHANGE if decision.upsert else Tier.ADD
    if decision.kind == "update":
        return Tier.CHANGE if decision.has_where else Tier.DESTRUCTIVE
    if decision.kind == "delete":
        return Tier.CHANGE if decision.where_key_lookup else Tier.DESTRUCTIVE
    return Tier.DESTRUCTIVE  # every schema change


def escalate(tier: Tier, *, changed_rows: int, table_rows: int) -> Tier:
    """The tier after the dry run has counted the rows a tier-2 statement would change."""
    if changed_rows < 0 or table_rows < 0:
        raise ValueError("row counts cannot be negative")
    if tier is Tier.CHANGE and (changed_rows > TIER2_ROW_LIMIT or changed_rows * 2 > table_rows):
        return Tier.DESTRUCTIVE
    return tier


def escalate_tables(
    tier: Tier,
    *,
    changed: Mapping[str, int],
    table_rows: Mapping[str, int],
    inserted: int = 0,
) -> Tier:
    """``escalate`` over every table a statement changes, cascades and triggers included.

    A tier-2 statement becomes tier 3 when the rows it updates or deletes in all tables
    together pass TIER2_ROW_LIMIT, or when it changes more than half of any one table
    (phase 2 review: a key-lookup delete could cascade into any number of child rows).
    ``changed`` counts updated and deleted rows; ``inserted`` counts rows a tier-2 statement
    (an upsert) inserts into its own table. A tier-1 insert is escalated the same way when an
    approved trigger or a cascade updates or deletes rows (slice 2.8c review); the rows it
    inserts itself do not escalate it (PLAN.md §4.4: tier 1 shows the new rows).
    """
    counts = (*changed.values(), *table_rows.values(), inserted)
    if any(n < 0 for n in counts):
        raise ValueError("row counts cannot be negative")
    if tier not in (Tier.ADD, Tier.CHANGE):
        return tier
    own = inserted if tier is Tier.CHANGE else 0
    if sum(changed.values()) + own > TIER2_ROW_LIMIT:
        return Tier.DESTRUCTIVE
    for table, n in changed.items():
        if n and n * 2 > table_rows.get(table, 0):
            return Tier.DESTRUCTIVE
    return tier


@dataclass
class DeleteBudget:
    """Rows deleted in the last hour of a session (PLAN.md §4.4)."""

    clock: Callable[[], float] = time.monotonic
    events: deque[tuple[float, int]] = field(default_factory=deque)

    def _prune(self) -> None:
        cutoff = self.clock() - BUDGET_WINDOW_S
        while self.events and self.events[0][0] <= cutoff:
            self.events.popleft()

    def record(self, rows: int) -> None:
        """Count rows a confirmed delete removed."""
        if rows < 0:
            raise ValueError("rows deleted cannot be negative")
        self.events.append((self.clock(), rows))

    def deleted_last_hour(self) -> int:
        self._prune()
        return sum(rows for _, rows in self.events)

    def tier_for_delete(self, tier: Tier, *, rows: int) -> Tier:
        """The tier for a delete of ``rows`` rows, given what this session already deleted."""
        if self.deleted_last_hour() + rows > TIER2_ROW_LIMIT:
            return Tier.DESTRUCTIVE
        return tier
