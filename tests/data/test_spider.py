"""Spider train conversion: every read verified through the executor's read path."""

from pathlib import Path

from nl2sql.data.spider import convert_spider


def test_conversion_keeps_verified_reads_and_records_every_drop(spider_dir: Path) -> None:
    data_root = spider_dir.parent
    kept, dropped = convert_spider(spider_dir, data_root)
    by_question = {e.question: e for e in kept}
    assert set(by_question) == {
        "How many singers do we have?",
        "Show names of singers from France.",
        "List stadium names and capacity.",
    }
    france = by_question["Show names of singers from France."]
    assert france.target == "SELECT name FROM singer WHERE country = 'France'"
    assert france.category == "read"
    assert france.action == "sql"
    assert france.db_path == "spider_data/database/concert_singer/concert_singer.sqlite"
    assert (data_root / france.db_path).is_file()
    assert france.used_tables == ("singer",)
    assert france.meta["gold_rows"] == 2
    assert france.meta["original_sql"] == 'SELECT name FROM singer WHERE country  =  "France"'
    assert france.id == "spider-train_spider-0001"

    reasons = {d.question: d.reason for d in dropped}
    assert reasons["Which singers are from Spain?"] == "empty result"
    assert reasons["Delete singers"].startswith("refused: not a read")
    assert reasons["Bad query"].startswith("refused:")
    assert len(kept) + len(dropped) == 6


def test_a_missing_database_is_a_drop_not_a_crash(spider_dir: Path) -> None:
    (spider_dir / "train_others.json").write_text(
        '[{"db_id": "ghost", "question": "q?", "query": "SELECT 1"}]', encoding="utf-8"
    )
    _, dropped = convert_spider(spider_dir, spider_dir.parent)
    assert any(d.reason == "database missing" for d in dropped)


def test_a_changed_header_or_order_is_caught() -> None:
    from nl2sql.data.spider import _same
    from nl2sql.executor.sqlite_read import ReadResult

    a = ReadResult(("COUNT ( x )",), ((1,), (2,)), False)
    assert _same(a, ReadResult(("COUNT (x)",), ((2,), (1,)), False), ordered=False)
    assert not _same(a, ReadResult(("COUNT (x)",), ((2,), (1,)), False), ordered=True)
    assert not _same(a, ReadResult(("y",), ((1,), (2,)), False), ordered=False)
