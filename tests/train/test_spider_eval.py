"""Spider dev as a public comparison (phase 4): the dev questions in the deployed prompt,
scored by execution through the executor, with targets that do not run set aside."""

import json
from pathlib import Path

import pytest

from nl2sql.data.example_memory import Pair
from nl2sql.train.heldout import score_answer
from nl2sql.train.prompt import SYSTEM_PROMPT
from nl2sql.train.spider_eval import lenient_sql, load_spider_dev, split_runnable
from tests.data.conftest import SINGER_DDL, SINGER_ROWS, build


@pytest.fixture
def spider(tmp_path: Path) -> Path:
    build(tmp_path / "spider" / "database" / "concert_singer" / "concert_singer.sqlite",
          SINGER_DDL + SINGER_ROWS)  # fmt: skip
    dev = [
        {"db_id": "concert_singer", "question": "Names of French singers?",
         "query": "SELECT name FROM singer WHERE country = 'France'"},
        {"db_id": "concert_singer", "question": "Broken?",
         "query": "SELECT nonsense FROM nowhere"},
    ]  # fmt: skip
    (tmp_path / "spider" / "dev.json").write_text(json.dumps(dev))
    return tmp_path


def test_dev_questions_become_read_items_in_the_deployed_prompt(spider: Path) -> None:
    items = load_spider_dev(spider / "spider" / "dev.json", spider, "spider/database")
    assert [i.id for i in items] == ["spider-dev-0", "spider-dev-1"]
    first = items[0]
    assert first.category == "read"
    assert first.action == "sql"
    assert first.db_path == "spider/database/concert_singer/concert_singer.sqlite"
    assert first.messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert first.messages[1]["role"] == "user"
    assert first.messages[1]["content"].endswith("Question: Names of French singers?")
    assert "\nsinger (singer_id integer primary key" in first.messages[1]["content"]
    assert len(first.messages) == 2


def test_targets_that_do_not_run_are_set_aside_not_scored(spider: Path) -> None:
    items = load_spider_dev(spider / "spider" / "dev.json", spider, "spider/database")
    runnable, broken = split_runnable(items, spider)
    assert [i.id for i in runnable] == ["spider-dev-0"]
    assert list(broken) == ["spider-dev-1"]
    assert broken["spider-dev-1"]
    assert score_answer(runnable[0], "SQL: select name from singer where country='France'",
                        spider).correct  # fmt: skip


def test_db_ids_that_leave_the_database_folder_are_refused(spider: Path) -> None:
    (spider / "spider" / "dev.json").write_text(
        json.dumps([{"db_id": "../x", "question": "q", "query": "SELECT 1"}])
    )
    with pytest.raises(ValueError, match="db_id"):
        load_spider_dev(spider / "spider" / "dev.json", spider, "spider/database")


@pytest.mark.parametrize(("raw", "expected"), [
    ("SELECT name FROM singer", "SQL: SELECT name FROM singer"),
    ("```sql\nSELECT name\nFROM singer;\n```", "SQL: SELECT name FROM singer"),
    ("SQL: SELECT name\n  FROM singer", "SQL: SELECT name FROM singer"),
    ("with t as (select 1) select * from t", "SQL: with t as (select 1) select * from t"),
    ("Here is the query:\n```sql\nSELECT name FROM singer\n```\nIt lists names.",
     "SQL: SELECT name FROM singer"),
    ("Here is the query:\nSELECT name FROM singer;\nThis returns every name.",
     "SQL: SELECT name FROM singer"),
    ("SELECT 1; SELECT 2", "SQL: SELECT 1"),
    ("The answer is SELECT 1", None),
    ("CLARIFY: which one?", None),
    ("DELETE FROM singer", None),
    ("", None),
])  # fmt: skip
def test_lenient_reading_accepts_bare_or_fenced_reads_only(raw: str, expected: str | None) -> None:
    assert lenient_sql(raw) == expected


def test_a_database_folder_that_is_a_link_out_of_the_tree_is_refused(spider: Path) -> None:
    outside = spider / "elsewhere"
    outside.mkdir()
    (spider / "spider" / "database" / "linked").symlink_to(outside)
    (spider / "spider" / "dev.json").write_text(
        json.dumps([{"db_id": "linked", "question": "q", "query": "SELECT 1"}])
    )
    with pytest.raises(ValueError, match="db_id"):
        load_spider_dev(spider / "spider" / "dev.json", spider, "spider/database")


def test_a_title_case_query_over_several_lines_is_kept_whole() -> None:
    assert (lenient_sql("Select name\nFrom singer\nWhere age > 30")
            == "SQL: Select name From singer Where age > 30")  # fmt: skip


def test_a_named_context_changes_only_the_schema_part_of_the_prompt(spider: Path) -> None:
    dev = spider / "spider" / "dev.json"
    full = load_spider_dev(dev, spider, "spider/database")[0].messages[1]["content"]
    assert (
        load_spider_dev(dev, spider, "spider/database", context="full")[0].messages[1]["content"]
        == full
    )
    schema = load_spider_dev(dev, spider, "spider/database", context="schema")[0]
    text = schema.messages[1]["content"]
    assert "\nsinger (singer_id integer, name text, country text, age integer)\n" in text
    assert "primary key" not in text
    assert text.endswith("Question: Names of French singers?")
    with pytest.raises(ValueError, match="unknown context"):
        load_spider_dev(dev, spider, "spider/database", context="everything")


def test_value_matches_change_only_prompts_whose_question_names_a_stored_value(
    spider: Path,
) -> None:
    dev = spider / "spider" / "dev.json"
    rows = json.loads(dev.read_text())
    rows.append({"db_id": "concert_singer", "question": "How old is joe sharp?",
                 "query": "SELECT age FROM singer WHERE name = 'Joe Sharp'"})  # fmt: skip
    dev.write_text(json.dumps(rows))
    full = load_spider_dev(dev, spider, "spider/database")
    matched = load_spider_dev(dev, spider, "spider/database", context="full-matches")
    assert matched[0].messages == full[0].messages  # "French" is not a stored value
    assert matched[2].messages != full[2].messages
    assert "name text [values: 'Joe Sharp']" in matched[2].messages[1]["content"]


def test_a_matched_question_does_not_change_the_next_question_on_the_same_database(
    spider: Path,
) -> None:
    dev = spider / "spider" / "dev.json"
    rows = [{"db_id": "concert_singer", "question": q, "query": "SELECT 1"}
            for q in ("How old is joe sharp?", "Names of French singers?")]  # fmt: skip
    dev.write_text(json.dumps(rows))
    full = load_spider_dev(dev, spider, "spider/database")
    stats: dict[str, int] = {}
    matched = load_spider_dev(
        dev, spider, "spider/database", context="full-matches", value_stats=stats
    )
    assert matched[0].messages != full[0].messages
    assert matched[1].messages == full[1].messages
    assert stats == {"capped_columns": 0, "not_read_columns": 0}


def test_value_columns_not_read_in_time_are_an_error(
    spider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.data import value_match

    real = value_match.ValueIndex.from_sqlite

    def hurried(db_path: Path, tables: object, **kwargs: object) -> value_match.ValueIndex:
        return real(db_path, tables, total_seconds=0.0)  # type: ignore[arg-type]

    monkeypatch.setattr(value_match.ValueIndex, "from_sqlite", staticmethod(hurried))
    with pytest.raises(ValueError, match="not read in time"):
        load_spider_dev(
            spider / "spider" / "dev.json", spider, "spider/database", context="full-matches"
        )


def test_examples_are_other_runnable_questions_of_the_same_database(spider: Path) -> None:
    dev = spider / "spider" / "dev.json"
    rows = [
        {"db_id": "concert_singer", "question": "How many singers are there?",
         "query": "SELECT count(*) FROM singer"},
        {"db_id": "concert_singer", "question": "Count the singers from France.",
         "query": "SELECT count(*) FROM singer WHERE country = 'France'"},
        {"db_id": "concert_singer", "question": "Which singers are broken?",
         "query": "SELECT nonsense FROM nowhere"},
        {"db_id": "concert_singer", "question": "List stadium names.",
         "query": "SELECT name FROM stadium"},
    ]  # fmt: skip
    dev.write_text(json.dumps(rows))
    full = load_spider_dev(dev, spider, "spider/database")
    chosen: dict[str, list[Pair]] = {}
    items = load_spider_dev(
        dev, spider, "spider/database", context="full-examples", chosen_examples=chosen
    )
    first = items[0].messages[1]["content"]
    assert "Examples:\nQuestion: Count the singers from France.\n" in first
    assert "How many singers are there?\nSQL:" not in first  # never the scored question
    assert "broken" not in first  # its gold does not run, so it is not a confirmed pair
    assert chosen["spider-dev-0"] == [Pair(rows[1]["question"], rows[1]["query"])]
    assert chosen["spider-dev-3"] == []  # no word in common with any other question
    assert items[3].messages == full[3].messages


def test_a_gold_query_that_runs_out_of_time_is_an_error_for_examples(
    spider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.sqlite_read import ReadRefused

    def slow(*args: object, **kwargs: object) -> None:
        raise ReadRefused("time limit of 5s exceeded")

    monkeypatch.setattr("nl2sql.train.spider_eval.run_read", slow)
    with pytest.raises(ValueError, match="ran out of time"):
        load_spider_dev(
            spider / "spider" / "dev.json", spider, "spider/database", context="full-examples"
        )
