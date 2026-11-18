"""Settings and checks for the training runs (PLAN.md §6; slice 4.2).

Pure Python, so the same code runs in the Kaggle notebook (7B, and the 1.5B calibration run)
and on the Mac (3B and 1.5B with mlx-lm, slice 4.4), and is tested here without the training
libraries.

- ``TrainConfig``: QLoRA rank 16, alpha 32, attention and MLP projections, 4-bit base, one
  epoch; the base models come from Qwen's official Hugging Face pages only.
- ``check_answer_mask``: on the real tokenizer, only the answer (and its end-of-turn token)
  carries loss, and the trainer's labels agree. The notebook stops if this fails: a
  mismatched template or mask is the reported cause of "worse than base" fine-tunes.
- ``latest_checkpoint``: where to resume after a session ends (12 h on Kaggle).
- ``batch_options``: batch sizes to fall back to if the first-minute memory check fails.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from nl2sql.train.prompt import IGNORE, answer_only_labels

SIZES = {
    "7b": "Qwen/Qwen2.5-Coder-7B-Instruct",
    "3b": "Qwen/Qwen2.5-Coder-3B-Instruct",
    "1.5b": "Qwen/Qwen2.5-Coder-1.5B-Instruct",
}


END_OF_TURN = "<|im_end|>"  # Qwen2.5's end-of-turn token: it must carry loss, or the model
# never learns to stop (mle-reviewer, 4.2)


class ChatTokenizer(Protocol):
    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        *,
        tokenize: bool,
        add_generation_prompt: bool,
        return_dict: bool = ...,
    ) -> list[int]: ...

    def decode(self, ids: list[int]) -> str: ...


@dataclass(frozen=True)
class TrainConfig:
    size: str
    lora_r: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.0
    target_modules: tuple[str, ...] = field(
        default=("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")
    )
    load_in_4bit: bool = True
    epochs: int = 1
    learning_rate: float = 2e-4
    lr_scheduler: str = "linear"
    warmup_ratio: float = 0.03
    batch_size: int = 4
    grad_accum: int = 4  # 16 examples per optimiser step
    max_seq_length: int = 4096  # longest training example is about 2.5k tokens (4.1 review)
    save_steps: int = 50  # about 425 steps per epoch: little work lost if a session stops
    logging_steps: int = 10
    seed: int = 20261119

    def __post_init__(self) -> None:
        if self.size not in SIZES:
            raise ValueError(f"unknown size {self.size!r}; expected one of {sorted(SIZES)}")

    @property
    def model_id(self) -> str:
        return SIZES[self.size]

    def as_dict(self) -> dict[str, Any]:
        """JSON-native values (lists, not tuples), so a record read back from run_record.json
        compares equal to a fresh one (fresh review, 19 Nov)."""
        plain: dict[str, Any] = _plain({**asdict(self), "model_id": self.model_id})
        return plain


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def check_answer_mask(
    tokenizer: ChatTokenizer,
    messages: list[dict[str, str]],
    *,
    trainer_labels: Sequence[int] | None = None,
) -> list[int]:
    """The expected labels for one conversation; raises if the loss is not exactly on the answer
    and its end-of-turn token.

    ``messages`` ends with the assistant turn. With ``trainer_labels`` (what the trainer's
    data loader actually yields for the same example), they must agree token for token and in
    length; only trailing padding (ignored labels) may follow."""
    prompt_ids = tokenizer.apply_chat_template(
        messages[:-1], tokenize=True, add_generation_prompt=True, return_dict=False
    )
    full_ids = tokenizer.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=False, return_dict=False
    )
    labels = answer_only_labels(prompt_ids, full_ids)
    kept = tokenizer.decode([t for t in labels if t != IGNORE])
    answer = messages[-1]["content"]
    if not kept.startswith(answer):
        raise ValueError(f"the loss does not start at the answer: {kept[:80]!r}")
    if END_OF_TURN not in kept[len(answer) :]:
        raise ValueError(f"the end-of-turn token carries no loss: {kept[-40:]!r}")
    if trainer_labels is not None:
        got = list(trainer_labels)
        while got and got[-1] == IGNORE and len(got) > len(labels):
            got.pop()
        if len(got) != len(labels):
            raise ValueError(f"trainer labels have length {len(got)}, expected {len(labels)}")
        if got != labels:
            first = next(i for i, (a, b) in enumerate(zip(got, labels, strict=True)) if a != b)
            raise ValueError(f"the trainer labels differ from the expected mask at token {first}")
    return labels


def code_sha256(code: Path, *, relative_to: Path) -> str:
    """One hash over the bundled Python files; the export script and the notebook both use it,
    so the notebook can prove it runs the exported code."""
    files = sorted(code.rglob("*.py"))
    lines = "".join(
        f"{p.relative_to(relative_to).as_posix()}:{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
        for p in files
    )
    return hashlib.sha256(lines.encode()).hexdigest()


RESUME_KEYS = ("config", "train_sha256", "code_sha256", "base_revision")


def same_run(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """The keys that differ between a checkpoint's run record and this session's: a resume is
    refused unless settings, data, code and base model revision are all the same. Both sides
    are compared as JSON, the form in which the previous one was saved."""
    old, new = _plain(previous), _plain(current)
    return [k for k in RESUME_KEYS if old.get(k) != new.get(k)]


def newest_checkpoint(roots: Sequence[Path]) -> tuple[Path, Path] | None:
    """The checkpoint with the highest step over several attached runs, and the run folder it
    is in. Steps are compared as numbers (checkpoint-100 is newer than checkpoint-50)."""
    found = [(int(c.name.split("-")[1]), c, r) for r in roots if (c := latest_checkpoint(r))]
    if not found:
        return None
    _, checkpoint, root = max(found, key=lambda f: f[0])
    return checkpoint, root


def tokenize_example(tokenizer: ChatTokenizer, messages: list[dict[str, str]]) -> dict[str, Any]:
    """One training item built here, not by the trainer: the model's own chat template, labels
    on the answer and its end-of-turn token only. Handing the trainer finished input_ids and
    labels keeps library versions from adding tokens or changing the mask."""
    labels = check_answer_mask(tokenizer, messages)
    input_ids = tokenizer.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=False, return_dict=False
    )
    return {"input_ids": list(input_ids), "attention_mask": [1] * len(input_ids),
            "labels": labels}  # fmt: skip


def latest_checkpoint(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    found = [
        (int(m.group(1)), p)
        for p in folder.iterdir()
        if p.is_dir() and (m := re.fullmatch(r"checkpoint-(\d+)", p.name))
    ]
    return max(found)[1] if found else None


def batch_options(cfg: TrainConfig) -> list[tuple[int, int]]:
    """Batch size and gradient accumulation to try, largest batch first, all with the same
    effective batch. The run checks memory in its first minute with one step on a batch of the
    longest examples and steps down if that runs out of memory (PLAN §6, changed 19 Nov: no
    separate timing run)."""
    effective = cfg.batch_size * cfg.grad_accum
    options, batch = [], cfg.batch_size
    while batch >= 1:
        if effective % batch == 0:
            options.append((batch, effective // batch))
        batch //= 2
    return options


MLX_KEYS = {
    "q_proj": "self_attn.q_proj", "k_proj": "self_attn.k_proj", "v_proj": "self_attn.v_proj",
    "o_proj": "self_attn.o_proj", "gate_proj": "mlp.gate_proj", "up_proj": "mlp.up_proj",
    "down_proj": "mlp.down_proj",
}  # fmt: skip


def mlx_config(
    cfg: TrainConfig,
    *,
    model: str,
    data: str,
    adapter_path: str,
    train_examples: int,
    resume_adapter: str | None = None,
    iters_done: int = 0,
) -> dict[str, Any]:
    """mlx-lm settings for the Mac runs (3B, 1.5B; slice 4.4), matching the Kaggle run: same
    rank, alpha (mlx-lm's ``scale`` is alpha/rank), layers, effective batch, learning rate
    with linear decay after warm-up, one epoch, loss on the answer only (``mask_prompt``
    starts the loss where ``answer_only_labels`` does). mlx-lm counts ``iters`` in batches
    and the schedule in optimiser updates. A resume after a memory-guard stop continues the
    schedule from the update it had reached."""
    total_iters = math.ceil(train_examples / cfg.batch_size)
    updates = math.ceil(total_iters / cfg.grad_accum)
    warmup = round(cfg.warmup_ratio * updates)
    done = iters_done // cfg.grad_accum
    decay = updates - warmup
    if done >= warmup:
        schedule: dict[str, Any] = {
            "name": "linear_schedule",
            "arguments": [cfg.learning_rate * (updates - done) / decay, 0.0, updates - done],
        }
    else:
        schedule = {"name": "linear_schedule", "arguments": [cfg.learning_rate, 0.0, decay],
                    "warmup": warmup - done,
                    "warmup_init": cfg.learning_rate * done / warmup}  # fmt: skip
        if not done:
            schedule.pop("warmup_init")
    config: dict[str, Any] = {
        "model": model,
        "data": data,
        "adapter_path": adapter_path,
        "train": True,
        "fine_tune_type": "lora",
        "mask_prompt": True,
        "num_layers": -1,
        "lora_parameters": {
            "rank": cfg.lora_r,
            "scale": cfg.lora_alpha / cfg.lora_r,
            "dropout": cfg.lora_dropout,
            "keys": [MLX_KEYS[m] for m in cfg.target_modules],
        },  # fmt: skip
        "optimizer": "adam",
        "batch_size": cfg.batch_size,
        "grad_accumulation_steps": cfg.grad_accum,
        "iters": total_iters - iters_done,
        "lr_schedule": schedule,
        "learning_rate": cfg.learning_rate,
        "max_seq_length": cfg.max_seq_length,
        "grad_checkpoint": True,
        "save_every": cfg.save_steps * cfg.grad_accum,
        "steps_per_report": cfg.logging_steps * cfg.grad_accum,
        "steps_per_eval": cfg.save_steps * cfg.grad_accum * 4,
        "val_batches": 25,
        "seed": cfg.seed,
    }
    if resume_adapter:
        config["resume_adapter_file"] = resume_adapter
    return config
