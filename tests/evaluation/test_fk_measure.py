"""Scoring of the foreign-key inference measurement (phase 5 slice 5.2): each declared key is
counted once, as recovered or by the first reason it could not be."""

from typing import Any

from nl2sql.data.fk_infer import Candidate, Inference
from nl2sql.data.schema_text import Column, Table
from nl2sql.evaluation.fk_measure import REASONS, classify, summarise

TABLES = (
    Table("team", (Column("team_id", "integer", True), Column("name", "text", False)), ()),
    Table("pair", (Column("a", "integer", True), Column("b", "integer", True)), ()),
    Table("player", (Column("player_id", "integer", True), Column("team_id", "integer", False),
                     Column("team_name", "text", False), Column("winner_id", "integer", False),
                     Column("pair_a", "integer", False)), ()),
)  # fmt: skip
FK = ("player", "team_id", "team", "team_id")
CAND = Candidate(*FK, named=True)
NONE = Inference((), (), (), ())


def test_each_reason_for_a_declared_key() -> None:
    assert classify(TABLES, FK, Inference((CAND,), (), (), ())) == "recovered"
    assert classify(TABLES, FK, Inference((), (CAND,), (), ())) == "values under 95%"
    assert classify(TABLES, FK, Inference((), (), (CAND,), ())) == "column holds no values"
    assert classify(TABLES, FK, Inference((), (), (), (CAND,))) == "out of time or not tried"
    assert classify(TABLES, FK, Inference((), (), (), (), not_tried=1)) == (
        "out of time or not tried"
    )
    assert classify(TABLES, ("player", "ghost", "team", "team_id"), NONE) == (
        "table or column missing"
    )
    assert classify(TABLES, ("player", "team_id", "nowhere", "id"), NONE) == (
        "table or column missing"
    )
    assert classify(TABLES, ("player", "team_name", "team", "name"), NONE) == (
        "target not a single-column primary key"
    )
    assert classify(TABLES, ("player", "pair_a", "pair", "a"), NONE) == (
        "target not a single-column primary key"
    )
    assert classify(TABLES, ("team", "team_id", "team", "team_id"), NONE) == (
        "target not a single-column primary key"
    )
    assert classify(TABLES, ("player", "team_name", "team", "team_id"), NONE) == "types differ"
    assert classify(TABLES, ("player", "winner_id", "team", "team_id"), NONE) == (
        "name rule misses"
    )


def test_declared_keys_are_matched_whatever_their_case() -> None:
    upper = Candidate("PLAYER", "Team_ID", "TEAM", "TEAM_ID", named=True)
    assert classify(TABLES, FK, Inference((upper,), (), (), ())) == "recovered"


def test_summary_counts_reasons_recall_and_undeclared_keys() -> None:
    rows: list[dict[str, Any]] = [
        {"db": "a", "declared": [list(FK), ["x", "y", "z", "w"]],
         "reasons": {"k1": "recovered", "k2": "name rule misses"},
         "inferred": [list(FK), ["p", "q", "r", "s"]],
         "inferred_without_names": [list(FK), ["p", "q", "r", "s"], ["t", "u", "v", "w"]],
         "not_tried_without_names": 2},
        {"db": "b", "declared": [], "reasons": {}, "inferred": [["m", "n", "o", "p"]],
         "inferred_without_names": [], "not_tried_without_names": 0},
        {"db": "c", "unreadable": "SchemaUnsafe: bad"},
    ]  # fmt: skip
    s = summarise(rows)
    assert (s["databases"], s["unreadable"], s["without_declared_keys"]) == (3, 1, 1)
    assert s["declared"] == 2
    assert s["reasons"]["recovered"] == 1
    assert s["reasons"]["name rule misses"] == 1
    assert set(s["reasons"]) == set(REASONS)
    assert s["named"] == (3, 1)  # 3 inferred, 1 of them declared
    assert s["loose"] == (3, 1)
    assert s["loose_not_tried"] == 2
