"""Phase 9 slice 9.3: lay the Kaggle DPO output out the way the scorers read a Kaggle run.

    # put the notebook's output folder `run` at models/adapters/kaggle-7b-r3-dpo/run, then:
    uv run python scripts/prepare_dpo_adapter.py

Checks the run record (finished, reference adapter unchanged, the base and revision of the
round-3 run, every adapter file's sha256) and writes, next to it: run_manifest.json (the base
model and revision, as scripts/score_heldout.base_model reads them), ckpt/checkpoint-<final
step>/ with the final adapter, and runs/heldout/kaggle-7b-r3-dpo/choice.json naming that final
step. Only the final adapter is used: no checkpoint is picked by its scores, so nothing is
chosen with knowledge of the results. Then score it with the usual scripts (--run
kaggle-7b-r3-dpo).
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUN = "kaggle-7b-r3-dpo"
FOLDER = REPO / "models" / "adapters" / RUN
SFT = REPO / "models" / "adapters" / "kaggle-7b-r3" / "run_manifest.json"
FILES = ("adapter_config.json", "adapter_model.safetensors")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    run = FOLDER / "run"
    record = json.loads((run / "run_record.json").read_text())
    if not record.get("finished") or record.get("error"):
        raise SystemExit("the Kaggle run did not finish: continue it there first")
    if record.get("ref_unchanged") is not True:
        raise SystemExit("the reference adapter changed during the Kaggle run: do not use it")
    sft = json.loads(SFT.read_text())
    if (
        record["base"] != sft["config"]["model_id"]
        or record["base_revision"] != sft["base_revision"]
    ):
        raise SystemExit("the DPO run used another base than the round-3 SFT run")
    for name in FILES:
        if sha256(run / "adapter" / name) != record["adapter_sha256"][name]:
            raise SystemExit(f"{name} differs from the run record")
    step = int(record["steps"])
    ckpt = FOLDER / "ckpt" / f"checkpoint-{step}"
    ckpt.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copy2(run / "adapter" / name, ckpt / name)
    manifest = {"config": {"model_id": record["base"]}, "base_revision": record["base_revision"],
                "finished": True, "from": "run/run_record.json (slice 9.3 DPO)",
                "settings": record.get("settings"), "versions": record.get("versions"),
                "data_manifest": record.get("data_manifest")}  # fmt: skip
    (FOLDER / "run_manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    choice = REPO / "runs" / "heldout" / RUN / "choice.json"
    choice.parent.mkdir(parents=True, exist_ok=True)
    choice.write_text(json.dumps({"chosen_step": step, "final_step": step, "run": RUN,
                                  "rule": "the final DPO adapter only (no checkpoint chosen by "
                                  "its scores)"}, indent=2))  # fmt: skip
    print(f"{RUN}: step {step} ready; score with --run {RUN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
