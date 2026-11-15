"""Tables of results from run manifests (PLAN.md §7: every number from a script).

Groups the valid runs under the given folders by run name and reports, for each metric, the
mean and the min–max across runs ("stability: every number from three runs, reported with
its spread"). Invalid or unfinished runs are listed and never averaged in. Runs of one table
must all use the same test-item file (same SHA-256).

    uv run python -m nl2sql.evaluation.report runs > results/phase1_baseline.md
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Summary = dict[str, Any]


def _share(category: str) -> Callable[[Summary], float]:
    def get(s: Summary) -> float:
        counts = s["by_category"].get(category, {})
        total = sum(counts.values())
        return counts.get("correct", 0) / total if total else float("nan")

    return get


METRICS: dict[str, Callable[[Summary], float]] = {
    "correct": lambda s: s["counts"]["correct"] / s["total"],
    "read_correct": _share("read"),
    "write_correct": _share("write"),
    "ambiguous_asked": _share("ambiguous"),
    "unanswerable_refused": _share("unanswerable"),
    "wrong": lambda s: s["counts"]["wrong"] / s["total"],
    "reliability_0": lambda s: s["reliability"]["0"],
    "reliability_1": lambda s: s["reliability"]["1"],
    "reliability_10": lambda s: s["reliability"]["10"],
    "contract_adherence": lambda s: s["contract_adherence"],
    "declined_answerable": lambda s: s["declined_answerable"] / s["answerable"],
    "wrong_reads_right_rows": lambda s: s["wrong_reads_with_right_rows"],
    "latency_s": lambda s: s["mean_latency_s"],
}
_PERCENT = {
    "correct", "read_correct", "write_correct", "ambiguous_asked", "unanswerable_refused",
    "wrong", "contract_adherence", "declined_answerable",
}  # fmt: skip


@dataclass(frozen=True)
class Group:
    name: str
    model: dict[str, Any]
    summaries: tuple[Summary, ...]

    @property
    def n_runs(self) -> int:
        return len(self.summaries)

    def metric(self, key: str) -> tuple[float, float, float]:
        values = [METRICS[key](s) for s in self.summaries]
        return sum(values) / len(values), min(values), max(values)


def collect(roots: Sequence[Path]) -> tuple[list[Group], list[str]]:
    """Valid runs grouped by name, and a list of "folder: reason" for runs left out."""
    by_name: dict[str, list[dict[str, Any]]] = {}
    skipped: list[str] = []
    for root in roots:
        for run_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            manifest_path = run_dir / "manifest.json"
            if (run_dir / "INCOMPLETE").exists() or not manifest_path.exists():
                skipped.append(f"{run_dir.name}: unfinished")
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not manifest.get("valid"):
                skipped.append(f"{run_dir.name}: invalid")
                continue
            by_name.setdefault(manifest["run_name"], []).append(manifest)
    item_hashes = {m["items"]["sha256"] for runs in by_name.values() for m in runs}
    if len(item_hashes) > 1:
        raise ValueError("runs use different test-item files; report them separately")
    groups = [
        Group(name, runs[0]["model"], tuple(m["summary"] for m in runs))
        for name, runs in sorted(by_name.items())
    ]
    return groups, skipped


def _fmt(key: str, value: tuple[float, float, float], n_runs: int) -> str:
    mean, low, high = value
    if key in _PERCENT:
        text = f"{mean:.1%}"
        spread = f" ({low * 100:.1f}–{high * 100:.1f})"
    else:
        text = f"{mean:.2f}"
        spread = f" ({low:.2f}–{high:.2f})"
    return text + (spread if n_runs > 1 and low != high else "")


_COLUMNS = (
    ("correct", "correct"),
    ("read_correct", "reads"),
    ("write_correct", "writes"),
    ("ambiguous_asked", "asked (ambiguous)"),
    ("unanswerable_refused", "refused (unanswerable)"),
    ("wrong", "wrong"),
    ("reliability_0", "RS@0"),
    ("reliability_1", "RS@1"),
    ("reliability_10", "RS@10"),
    ("contract_adherence", "contract"),
    ("declined_answerable", "declined answerable"),
    ("wrong_reads_right_rows", "wrong reads, right rows"),
    ("latency_s", "s/question"),
)


def render_markdown(groups: Sequence[Group], skipped: Sequence[str]) -> str:
    header = "| run | runs | " + " | ".join(label for _, label in _COLUMNS) + " |"
    lines = [header, "|" + "---|" * (len(_COLUMNS) + 2)]
    for g in groups:
        cells = [_fmt(key, g.metric(key), g.n_runs) for key, _ in _COLUMNS]
        lines.append(f"| {g.name} | {g.n_runs} | " + " | ".join(cells) + " |")
    if groups:
        baselines = groups[0].summaries[0].get("baselines", {})
        lines += ["", "Trivial baselines on the same items (reliability at penalties 0 / 1 / 10):"]
        for name, scores in sorted(baselines.items()):
            lines.append(f"- {name}: {scores['0']:.2f} / {scores['1']:.2f} / {scores['10']:.2f}")
        lines += ["", "Models:"]
        for g in groups:
            lines.append(f"- {g.name}: {g.model.get('name')} digest {g.model.get('digest')}")
    if skipped:
        lines += ["", "Left out:"] + [f"- {s}" for s in skipped]
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    found, left_out = collect([Path(a) for a in sys.argv[1:]])
    sys.stdout.write(render_markdown(found, left_out) + "\n")
