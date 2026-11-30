"""Context builder (PLAN.md §4.1, phase 5 slice 5.1): named prompt configurations for the
Spider dev ablation rows of PLAN §7, all rendered in the trained compact format."""

from pathlib import Path

import pytest

from nl2sql.data.context import CONFIGS, ContextConfig, build_context, config_named
from nl2sql.data.schema_text import read_schema, render


def test_full_is_exactly_the_trained_prompt_format(singer_db: Path) -> None:
    tables = read_schema(singer_db)
    assert build_context(tables, CONFIGS["full"]) == render(tables)


def test_schema_only_has_names_and_types_but_no_keys_or_values(singer_db: Path) -> None:
    text = build_context(read_schema(singer_db), CONFIGS["schema"])
    lines = text.splitlines()
    assert lines[1] == "singer (singer_id integer, name text, country text, age integer)"
    assert "primary key" not in text
    assert "Foreign keys:" not in text
    assert "[values:" not in text


def test_full_without_types_keeps_keys_and_values(singer_db: Path) -> None:
    text = build_context(read_schema(singer_db), CONFIGS["full-no-types"])
    lines = text.splitlines()
    assert lines[1] == (
        "singer (singer_id primary key, name, "
        "country [values: 'France', 'Netherlands', 'United States'], age)"
    )
    assert "concert.stadium_id = stadium.stadium_id" in lines
    assert "integer" not in text


def test_every_named_configuration_records_its_switches() -> None:
    assert set(CONFIGS) == {"full", "schema", "full-no-types", "full-matches", "full-examples"}
    assert CONFIGS["full"] == ContextConfig(types=True, keys=True, values=True)
    assert CONFIGS["schema"].as_record() == {
        "name": "schema", "types": True, "keys": False, "values": False,
    }  # fmt: skip
    # value matches are recorded only where they are on, so 5.1 records still load
    assert "matches" not in CONFIGS["full"].as_record()
    assert CONFIGS["full-matches"].as_record() == {
        "name": "full-matches", "types": True, "keys": True, "values": True, "matches": True,
    }  # fmt: skip
    assert CONFIGS["full-examples"].as_record() == {
        "name": "full-examples", "types": True, "keys": True, "values": True, "examples": True,
    }  # fmt: skip


def test_an_unknown_configuration_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown context"):
        config_named("everything")
    assert config_named("full") is CONFIGS["full"]


def test_a_mysql_value_query_that_times_out_gives_no_values_other_errors_raise() -> None:
    import pymysql  # type: ignore[import-untyped]

    from nl2sql.data.context import _mysql_values

    class Failing:
        def __init__(self, code: int) -> None:
            self.code = code

        def execute(self, *args: object) -> None:
            raise pymysql.err.OperationalError(self.code, "failed")

    assert _mysql_values(Failing(3024), "d", "t", "c", 10) == ()
    assert _mysql_values(Failing(1317), "d", "t", "c", 10) == ()
    with pytest.raises(pymysql.err.OperationalError):
        _mysql_values(Failing(1142), "d", "t", "c", 10)  # permission denied is not hidden
