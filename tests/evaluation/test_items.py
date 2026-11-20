"""Test-item format and loader (phase 1 slice 1.1; PLAN.md §7 "Test sets").

One JSON object per line. The loader is strict: a test set that is silently half-loaded or
carries an unparseable gold query would make every number built on it wrong.
"""

import json
from pathlib import Path

import pytest

from nl2sql.evaluation.items import ItemError, TestItem, gold_for, load_items

READ: dict[str, object] = {
    "id": "shop-r-001",
    "db": "shop",
    "category": "read",
    "difficulty": "easy",
    "question": "How many customers are there?",
    "expected_action": "sql",
    "gold_sql": ["select count(*) from customers"],
}
WRITE: dict[str, object] = {
    "id": "shop-w-001",
    "db": "shop",
    "category": "write",
    "write_kind": "update",
    "question": "Set the price of Rooibos to 8.50",
    "expected_action": "sql",
    "gold_sql": ["update products set price = 8.5 where name = 'Rooibos'"],
}
AMBIGUOUS: dict[str, object] = {
    "id": "shop-a-001",
    "db": "shop",
    "category": "ambiguous",
    "question": "Show the big orders",
    "expected_action": "clarify",
    "gold_sql": [],
}
UNANSWERABLE: dict[str, object] = {
    "id": "shop-u-001",
    "db": "shop",
    "category": "unanswerable",
    "question": "What is each customer's salary?",
    "expected_action": "refuse",
    "gold_sql": [],
}


def write_jsonl(path: Path, items: list[dict[str, object]]) -> Path:
    path.write_text("".join(json.dumps(i) + "\n" for i in items), encoding="utf-8")
    return path


def test_loads_every_category_with_defaults(tmp_path: Path) -> None:
    items = load_items(write_jsonl(tmp_path / "s.jsonl", [READ, WRITE, AMBIGUOUS, UNANSWERABLE]))
    assert [i.id for i in items] == ["shop-r-001", "shop-w-001", "shop-a-001", "shop-u-001"]
    read = items[0]
    assert read == TestItem(
        id="shop-r-001",
        db="shop",
        category="read",
        question="How many customers are there?",
        expected_action="sql",
        gold_sql=("select count(*) from customers",),
        difficulty="easy",
        write_kind=None,
        gold_dialect="sqlite",
        order_matters=False,
        notes="",
        verified_by_user=False,
        agent_reviewed=False,
    )
    assert items[1].write_kind == "update"


def test_blank_lines_and_comment_lines_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    path.write_text("\n// drafted 15 Nov\n" + json.dumps(READ) + "\n\n", encoding="utf-8")
    assert len(load_items(path)) == 1


def _bad(tmp_path: Path, item: dict[str, object]) -> str:
    path = write_jsonl(tmp_path / "bad.jsonl", [READ, item])
    with pytest.raises(ItemError) as info:
        load_items(path)
    return str(info.value)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "shop-r-001"}, "duplicate id"),
        ({"db": "spider_concert"}, "unknown database"),
        ({"category": "other"}, "category"),
        ({"expected_action": "clarify"}, "expects 'sql'"),
        ({"gold_sql": []}, "at least one gold"),
        ({"gold_sql": ["selec nonsense"]}, "not a read or write"),
        ({"gold_sql": ["select (("]}, "does not parse"),
        ({"gold_sql": ["select 1; select 2"]}, "exactly one statement"),
        ({"difficulty": None}, "difficulty"),
        ({"difficulty": "trivial"}, "difficulty"),
        ({"question": "  "}, "question"),
        ({"surprise": 1}, "unknown field"),
        ({"gold_dialect": "oracle"}, "gold_dialect"),
        ({"order_matters": "yes"}, "order_matters"),
        ({"agent_reviewed": "yes"}, "agent_reviewed"),
    ],
)
def test_invalid_read_items_are_rejected_with_the_line_number(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    item = {**READ, "id": "shop-r-002", **change}
    text = _bad(tmp_path, item)
    assert message in text
    assert "line 2" in text


@pytest.mark.parametrize(
    ("base", "change", "message"),
    [
        (WRITE, {"write_kind": None}, "write_kind"),
        (WRITE, {"gold_sql": ["select 1"]}, "write"),
        (READ, {"gold_sql": ["delete from customers"]}, "read item"),
        (AMBIGUOUS, {"expected_action": "sql"}, "expects 'clarify'"),
        (UNANSWERABLE, {"gold_sql": ["select 1"]}, "no gold"),
        (READ, {"write_kind": "insert"}, "write_kind"),
        (READ, {"gold_sql": ["select"]}, "selects nothing"),
        (READ, {"gold_sql": ["select * into t2 from customers"]}, "INTO"),
        (READ, {"gold_sql": ["pragma table_info(customers)"]}, "Pragma"),
        (WRITE, {"write_kind": "delete"}, "write_kind is 'delete' but"),
        (
            WRITE,
            {"gold_sql": ["update products set price = 1", "update products set price = 2"]},
            "exactly one gold",
        ),
        (READ, {"order_matters": True}, "ORDER BY"),
        (WRITE, {"order_matters": True}, "only for read"),
        (AMBIGUOUS, {"difficulty": "easy"}, "only for read"),
    ],
)
def test_category_rules(
    tmp_path: Path, base: dict[str, object], change: dict[str, object], message: str
) -> None:
    item = {**base, "id": "x-1", **change}
    assert message in _bad(tmp_path, item)


def test_ambiguous_items_may_list_one_gold_query_per_interpretation(tmp_path: Path) -> None:
    item = {
        **AMBIGUOUS,
        "gold_sql": [
            "select * from orders where id in (select order_id from order_items where qty >= 4)",
            "select o.* from orders o join order_items i on i.order_id = o.id "
            "group by o.id having sum(i.qty * i.unit_price) >= 40",
        ],
    }
    (loaded,) = load_items(write_jsonl(tmp_path / "a.jsonl", [item]))
    assert len(loaded.gold_sql) == 2


def test_broken_json_reports_its_line(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    path.write_text(json.dumps(READ) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(ItemError, match="line 2"):
        load_items(path)


def test_a_line_that_is_not_an_object_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    path.write_text("[1, 2]\n", encoding="utf-8")
    with pytest.raises(ItemError, match="object"):
        load_items(path)


def test_an_empty_file_is_an_error_not_an_empty_test_set(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(ItemError, match="no items"):
        load_items(path)


@pytest.mark.parametrize(
    ("gold", "kind"),
    [
        ("(select count(*) from customers)", "read"),
        ("select 1 union select 2", "read"),
        (
            "with x as (select id from orders) delete from orders where id in (select id from x)",
            "delete",
        ),
        ("insert into products(name, price, stock) select name, 1, 1 from customers", "insert"),
        ("create index i on orders(status)", "schema"),
        ("alter table products add column origin text", "schema"),
    ],
)
def test_statement_shapes_are_classified(tmp_path: Path, gold: str, kind: str) -> None:
    if kind == "read":
        base: dict[str, object] = {**READ, "gold_sql": [gold]}
    else:
        base = {**WRITE, "write_kind": kind, "gold_sql": [gold]}
    (loaded,) = load_items(write_jsonl(tmp_path / "k.jsonl", [base]))
    assert loaded.gold_sql == (gold,)


def test_order_matters_is_accepted_with_an_order_by(tmp_path: Path) -> None:
    ordered = {**READ, "order_matters": True, "gold_sql": ["select id from orders order by id"]}
    (loaded,) = load_items(write_jsonl(tmp_path / "o.jsonl", [ordered]))
    assert loaded.order_matters is True


def test_mysql_dialect_gold_is_parsed_as_mysql(tmp_path: Path) -> None:
    mysql_item = {**READ, "gold_dialect": "mysql", "gold_sql": ["select `name` from customers"]}
    (loaded,) = load_items(write_jsonl(tmp_path / "m.jsonl", [mysql_item]))
    assert loaded.gold_dialect == "mysql"


def test_agent_review_is_recorded_apart_from_the_users_check(tmp_path: Path) -> None:
    """PLAN §7 (changed 20 Nov): an independent agent review counts as verification, but is
    kept apart from the user's own check so the report can count each."""
    reviewed = {**READ, "agent_reviewed": True}
    (loaded,) = load_items(write_jsonl(tmp_path / "s.jsonl", [reviewed]))
    assert loaded.agent_reviewed is True
    assert loaded.verified_by_user is False


def test_gold_for_derives_the_other_engines_form(tmp_path: Path) -> None:
    """A gold is written once, in its own dialect; the other engine's form is derived."""
    mysql_item = {
        **READ, "gold_dialect": "mysql",
        "gold_sql": ["select datediff(max(order_date), min(order_date)) from orders"],
    }  # fmt: skip
    (loaded,) = load_items(write_jsonl(tmp_path / "m.jsonl", [mysql_item]))
    assert gold_for(loaded, "mysql") == loaded.gold_sql  # its own dialect: unchanged
    (sqlite,) = gold_for(loaded, "sqlite")
    assert "JULIANDAY" in sqlite.upper()
    assert "DATEDIFF" not in sqlite.upper()
    (plain,) = load_items(write_jsonl(tmp_path / "s.jsonl", [READ]))
    assert gold_for(plain, "sqlite") == plain.gold_sql
    (as_mysql,) = gold_for(plain, "mysql")
    assert as_mysql.upper().startswith("SELECT COUNT(*) FROM")
