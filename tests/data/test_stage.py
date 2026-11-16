"""Stage output: kept, dropped and a stats file that records the inputs."""

import json
from pathlib import Path

from nl2sql.data.records import Dropped, load_jsonl
from nl2sql.data.stage import write_stage

from .test_records import read_example


def test_stage_writes_examples_drops_and_input_hashes(tmp_path: Path) -> None:
    source = tmp_path / "in.json"
    source.write_text("[]")
    kept = [read_example()]
    dropped = [Dropped("spider-x", "db", "q?", "SELECT 1", "empty result"), {"reason": "other"}]
    stats = write_stage(tmp_path / "work", "spider", kept, dropped, [source], {"note": 1})
    assert load_jsonl(tmp_path / "work" / "spider.jsonl") == kept
    lines = (tmp_path / "work" / "spider_dropped.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["reason"] == "empty result"
    on_disk = json.loads((tmp_path / "work" / "spider_stats.json").read_text())
    assert on_disk == stats
    assert stats["kept"] == 1
    assert stats["dropped"] == 2
    assert stats["drop_reasons"] == {"empty result": 1, "other": 1}
    assert stats["by_category"] == {"read": 1}
    assert stats["inputs"] == {
        str(source): "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
    }
    assert len(stats["code_commit"]) == 40
    assert stats["note"] == 1
