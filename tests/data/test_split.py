"""Split by source database, leak checks, mix and review sheet (PLAN.md §5, §8 phase 3)."""

from pathlib import Path

from nl2sql.data.records import Example
from nl2sql.data.split import (
    base_db,
    leak_check,
    mix,
    review_sheet,
    split_by_database,
)


def ex(i: str, db: str, cat: str = "read", source: str = "spider", **kw: object) -> Example:
    action = {"read": "sql", "write": "sql"}.get(cat, cat)
    return Example(
        id=i, source=source, db_id=db, db_path=f"x/{db}.sqlite",
        question=kw.pop("question", f"question {i}?"),  # type: ignore[arg-type]
        category=cat, action=action,  # type: ignore[arg-type]
        target=kw.pop("target", "SELECT 1"),  # type: ignore[arg-type]
        write_kind="insert" if cat == "write" else None, **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def test_variants_count_as_their_source_database() -> None:
    assert base_db(ex("a", "concert_singer-without-stadium", "refuse", "refuse-missing")) == (
        "concert_singer"
    )
    assert base_db(ex("b", "concert_singer-twin", "clarify", "clarify-twin")) == "concert_singer"
    assert base_db(ex("c", "gretel-train-7", "write", "gretel", meta={"domain": "retail"})) == (
        "gretel-domain:retail"
    )
    assert base_db(ex("d", "flight_1")) == "flight_1"


def test_no_source_database_is_in_both_parts() -> None:
    examples = [ex(f"{db}-{k}", db) for db in ("a", "b", "c", "d", "e", "f") for k in range(5)]
    examples.append(ex("v", "a-without-t", "refuse", "refuse-missing"))
    train, val = split_by_database(examples, val_share=0.34, seed=0)
    train_dbs = {base_db(e) for e in train}
    val_dbs = {base_db(e) for e in val}
    assert train_dbs.isdisjoint(val_dbs)
    assert val
    assert len(train) + len(val) == len(examples)
    assert split_by_database(examples, val_share=0.34, seed=0) == (train, val)  # deterministic


def test_leak_check_drops_test_set_overlaps() -> None:
    examples = [
        ex("ok", "flight_1", question="How many flights leave Boston?"),
        ex("dev-db", "concert_singer"),
        ex("own-q", "flight_1", question="How many customers are there?"),
        ex("own-db", "shop"),
    ]
    kept, dropped, report = leak_check(
        examples,
        dev_dbs={"concert_singer"},
        dev_questions={"what is the oldest singer?"},
        own_questions=["How many customers are there?"],
        own_dbs={"shop", "clinic", "makerspace"},
        own_tables={"customers", "orders", "patients"},
        table_sets={"flight_1": {"flight", "airport"}},
    )
    assert [e.id for e in kept] == ["ok"]
    reasons = {d.id: d.reason for d in dropped}
    assert reasons["dev-db"] == "leak: Spider dev database"
    assert reasons["own-q"].startswith("leak: near an own test question")
    assert reasons["own-db"] == "leak: own test database"
    assert report["checked"] == 4


def test_leak_check_flags_a_database_shaped_like_an_own_test_database() -> None:
    kept, dropped, _ = leak_check(
        [ex("x", "store_1")], dev_dbs=set(), dev_questions=set(), own_questions=[],
        own_dbs={"shop"}, own_tables={"customers", "orders", "order_items", "products"},
        table_sets={"store_1": {"customers", "orders", "order_items", "products", "staff"}},
    )  # fmt: skip
    assert kept == []
    assert dropped[0].reason.startswith("leak: tables match an own test database")


def test_mix_caps_gretel_and_keeps_every_other_source() -> None:
    examples = (
        [ex(f"r{i}", f"db{i}") for i in range(10)]
        + [ex(f"g{i}", f"g{i}", "write", "gretel", meta={"names_table": i % 2 == 0})
           for i in range(10)]
        + [ex(f"o{i}", f"db{i}", "write", "own-write") for i in range(3)]
        + [ex(f"c{i}", f"db{i}", "clarify", "clarify-teacher") for i in range(2)]
    )  # fmt: skip
    out, report = mix(examples, max_gretel=4, seed=0)
    by_source = {s: sum(e.source == s for e in out) for s in ("spider", "gretel", "own-write")}
    assert by_source == {"spider": 10, "gretel": 4, "own-write": 3}
    gretel = [e for e in out if e.source == "gretel"]
    assert sum(not e.meta["names_table"] for e in gretel) == 2  # half and half
    assert report["gretel_capped"] == 6


def test_review_sheet_has_one_checkbox_per_example(tmp_path: Path) -> None:
    examples = [ex(f"r{i}", "db", target=f"SELECT {i}") for i in range(30)] + [
        ex(f"w{i}", "db", "write", "gretel") for i in range(80)
    ]
    path = tmp_path / "sheet.md"
    chosen = review_sheet(examples, path, size=20, seed=0)
    text = path.read_text()
    assert len(chosen) == 20
    assert text.count("- [ ] OK") == 20
    assert "SQL: SELECT" in text or "SQL: SELECT 1" in text


def test_corrections_drop_or_replace_by_id_and_report_unknown_ids() -> None:
    from nl2sql.data.split import apply_corrections

    examples = [ex("a", "db"), ex("b", "db"), ex("c", "db")]
    corrections = [
        {"id": "a", "action": "drop", "reason": "ambiguous question"},
        {"id": "b", "action": "replace", "target": "SELECT DISTINCT 2", "reason": "duplicates"},
        {"id": "zz", "action": "drop", "reason": "gone"},
    ]
    kept, dropped, report = apply_corrections(examples, corrections)
    assert [e.id for e in kept] == ["b", "c"]
    assert kept[0].target == "SELECT DISTINCT 2"
    assert kept[0].meta["corrected"] == "duplicates"
    assert dropped[0].reason == "agent review: ambiguous question"
    assert report == {"dropped": 1, "replaced": 1, "not_found": ["zz"]}
