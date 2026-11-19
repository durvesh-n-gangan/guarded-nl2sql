"""Training runbook helpers (PLAN.md §6; slice 4.2). Pure Python, so they run on Kaggle and the
Mac without the training libraries; the notebook calls them around Unsloth/TRL."""

import ast
import json
from pathlib import Path

import pytest

from nl2sql.train.runbook import (
    SIZES,
    TrainConfig,
    batch_options,
    check_answer_mask,
    code_sha256,
    latest_checkpoint,
    newest_checkpoint,
    same_run,
    tokenize_example,
)

NOTEBOOK = Path(__file__).resolve().parents[2] / "notebooks" / "kaggle_train.ipynb"


class ChatMLTokenizer:
    """One token per character, ChatML layout like Qwen2.5's template."""

    eos = "<|im_end|>"

    def _text(self, messages: list[dict[str, str]], add_generation_prompt: bool) -> str:
        text = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)
        return text + ("<|im_start|>assistant\n" if add_generation_prompt else "")

    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        *,
        tokenize: bool,
        add_generation_prompt: bool,
        return_dict: bool = False,
    ) -> list[int]:
        assert return_dict is False  # transformers v5 returns a dict unless told not to
        return [ord(c) for c in self._text(messages, add_generation_prompt)]

    def decode(self, ids: list[int]) -> str:
        return "".join(chr(i) for i in ids)


MESSAGES = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "How many?"},
    {"role": "assistant", "content": "SQL: SELECT count(*) FROM t"},
]


def test_settings_follow_the_plan() -> None:
    c = TrainConfig(size="7b")
    assert c.model_id == "Qwen/Qwen2.5-Coder-7B-Instruct"
    assert (c.lora_r, c.lora_alpha, c.epochs) == (16, 32, 1)
    assert c.load_in_4bit
    assert set(c.target_modules) == {"q_proj", "k_proj", "v_proj", "o_proj",
                                     "gate_proj", "up_proj", "down_proj"}  # fmt: skip
    assert set(SIZES) == {"7b", "3b", "1.5b"}
    assert all(m.startswith("Qwen/") for m in SIZES.values())  # official pages only (PLAN §6)
    with pytest.raises(ValueError, match="size"):
        TrainConfig(size="14b")
    assert json.loads(json.dumps(c.as_dict()))["model_id"] == c.model_id


def test_only_the_answer_and_its_end_token_carry_loss() -> None:
    labels = check_answer_mask(ChatMLTokenizer(), MESSAGES)
    kept = "".join(chr(t) for t in labels if t != -100)
    assert kept == "SQL: SELECT count(*) FROM t<|im_end|>\n"
    assert labels[0] == -100


def test_the_end_of_turn_token_must_carry_loss() -> None:
    class NoEnd(ChatMLTokenizer):
        def _text(self, messages: list[dict[str, str]], add_generation_prompt: bool) -> str:
            return super()._text(messages, add_generation_prompt).replace("t<|im_end|>", "t")

    with pytest.raises(ValueError, match="end-of-turn"):
        check_answer_mask(NoEnd(), MESSAGES)


def test_extra_trainer_tokens_after_the_answer_are_refused() -> None:
    expected = check_answer_mask(ChatMLTokenizer(), MESSAGES)
    padded = expected + [-100, -100]  # padding after the sequence is fine
    assert check_answer_mask(ChatMLTokenizer(), MESSAGES, trainer_labels=padded) == expected
    extra = expected + [ord("<")]  # e.g. a second end token appended by the trainer
    with pytest.raises(ValueError, match="length"):
        check_answer_mask(ChatMLTokenizer(), MESSAGES, trainer_labels=extra)


def test_the_mask_check_refuses_a_template_that_puts_the_answer_elsewhere() -> None:
    class Broken(ChatMLTokenizer):
        def apply_chat_template(
            self,
            messages: list[dict[str, str]],
            *,
            tokenize: bool,
            add_generation_prompt: bool,
            return_dict: bool = False,
        ) -> list[int]:
            if add_generation_prompt:
                return [ord("X")] + super().apply_chat_template(
                    messages, tokenize=tokenize, add_generation_prompt=True
                )
            return super().apply_chat_template(messages, tokenize=tokenize,
                                               add_generation_prompt=False)  # fmt: skip

    with pytest.raises(ValueError, match="prefix"):
        check_answer_mask(Broken(), MESSAGES)


def test_trainer_labels_can_be_compared_with_the_expected_mask() -> None:
    expected = check_answer_mask(ChatMLTokenizer(), MESSAGES)
    assert check_answer_mask(ChatMLTokenizer(), MESSAGES, trainer_labels=expected) == expected
    wrong = [-100] * len(expected)
    with pytest.raises(ValueError, match="trainer"):
        check_answer_mask(ChatMLTokenizer(), MESSAGES, trainer_labels=wrong)


def test_the_latest_checkpoint_is_found_for_resuming(tmp_path: Path) -> None:
    assert latest_checkpoint(tmp_path) is None
    for n in (200, 1000, 400):
        (tmp_path / f"checkpoint-{n}").mkdir()
    (tmp_path / "checkpoint-notes.txt").write_text("x")
    assert latest_checkpoint(tmp_path) == tmp_path / "checkpoint-1000"
    assert latest_checkpoint(tmp_path / "missing") is None


def test_batch_options_keep_the_effective_batch() -> None:
    assert batch_options(TrainConfig(size="7b")) == [(4, 4), (2, 8), (1, 16)]
    odd = TrainConfig(size="7b", batch_size=3, grad_accum=4)
    assert all(b * g == 12 for b, g in batch_options(odd))


def test_the_code_hash_matches_the_export_recipe(tmp_path: Path) -> None:
    code = tmp_path / "code" / "nl2sql"
    (code / "train").mkdir(parents=True)
    (code / "a.py").write_text("x = 1\n")
    (code / "train" / "b.py").write_text("y = 2\n")
    (code / "notes.txt").write_text("not code")
    first = code_sha256(code, relative_to=tmp_path)
    assert len(first) == 64
    (code / "a.py").write_text("x = 2\n")
    assert code_sha256(code, relative_to=tmp_path) != first


def test_a_resume_must_use_the_same_settings_data_code_and_base() -> None:
    record = {"config": TrainConfig(size="7b").as_dict(), "train_sha256": "a",
              "code_sha256": "c", "base_revision": "r1", "versions": {"trl": "1"}}  # fmt: skip
    saved = json.loads(json.dumps(record))  # what the next session reads from run_record.json
    assert same_run(saved, record) == []  # a tuple saved as a list is the same setting
    changed = record | {"config": TrainConfig(size="1.5b").as_dict(), "train_sha256": "b",
                        "base_revision": "r2", "versions": {"trl": "2"}}  # fmt: skip
    assert same_run(saved, changed) == ["config", "train_sha256", "base_revision"]


def test_the_newest_checkpoint_is_chosen_by_step_across_attached_runs(tmp_path: Path) -> None:
    first, second = tmp_path / "v1" / "ckpt", tmp_path / "v2" / "ckpt"
    for root, steps in ((first, (50, 100)), (second, (50,))):
        for n in steps:
            (root / f"checkpoint-{n}").mkdir(parents=True)
    assert newest_checkpoint([second, first]) == (first / "checkpoint-100", first)
    assert newest_checkpoint([tmp_path / "none"]) is None


def test_the_notebook_builds_its_own_answer_only_labels() -> None:
    item = tokenize_example(ChatMLTokenizer(), MESSAGES)
    assert item["labels"] == check_answer_mask(ChatMLTokenizer(), MESSAGES)
    assert len(item["input_ids"]) == len(item["labels"]) == len(item["attention_mask"])
    assert set(item["attention_mask"]) == {1}


def test_the_kaggle_notebook_parses_and_has_every_required_step() -> None:
    nb = json.loads(NOTEBOOK.read_text())
    code = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    for cell in code:
        lines = [x for x in cell.splitlines() if not x.lstrip().startswith(("!", "%"))]
        ast.parse("\n".join(lines))
    text = "\n".join(code)
    assert "TIMING" not in text  # no separate timing run (user, 19 Nov)
    assert "train_on_responses_only" not in text  # labels are built by tokenize_example
    for step in ("batch_options", "check_answer_mask", "tokenize_example", "newest_checkpoint",
                 "resume_from_checkpoint", "latest_checkpoint", "OutOfMemoryError",
                 "save_steps", "fp16", "/kaggle/working", 'CUDA_VISIBLE_DEVICES"] = "0"',
                 "get_train_dataloader", "same_run", "code_sha256", "max_seq_length",
                 "pip freeze", "reset_peak_memory_stats", "isfinite", "previous[\"layout\"]",
                 "save_steps", "fp16", "/kaggle/working", 'RESUME_FROM = "auto"',
                 "starting a fresh run", "retry", "T0", "sessions", "base_revision",
                 "DataCollatorForSeq2Seq", "empty_cache", "padding_free",
                 "invalidate_caches", "cannot pin the base revision"):  # fmt: skip
        assert step in text, step
    assert "bf16=True" not in text  # the T4 has no bfloat16


def test_the_kaggle_notebook_reports_validation_loss_at_every_checkpoint() -> None:
    """The 19 Nov Kaggle runs logged training loss only (the Mac runs also logged validation
    loss); every later run computes it on valid.jsonl at each saved checkpoint."""
    nb = json.loads(NOTEBOOK.read_text())
    text = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    for step in ('f"{DATA}/valid.jsonl"', 'manifest["outputs"]["valid.jsonl"]',
                 "eval_dataset=valid", "eval_steps=cfg.save_steps", '"eval_loss"',
                 "prediction_loss_only=True"):  # fmt: skip
        assert step in text, step


def test_the_mac_run_uses_the_same_settings_as_kaggle() -> None:
    from nl2sql.train.runbook import mlx_config

    cfg = TrainConfig(size="1.5b")
    c = mlx_config(cfg, model="m", data="d", adapter_path="a", train_examples=6802)
    assert (c["fine_tune_type"], c["mask_prompt"], c["num_layers"]) == ("lora", True, -1)
    lora = c["lora_parameters"]
    assert lora["rank"] == 16
    assert lora["scale"] == 2.0  # alpha / rank, mlx-lm's form of alpha 32
    assert set(lora["keys"]) == {"self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj",
                                 "self_attn.o_proj", "mlp.gate_proj", "mlp.up_proj",
                                 "mlp.down_proj"}  # fmt: skip
    assert (c["batch_size"], c["grad_accumulation_steps"]) == (4, 4)
    assert c["iters"] == 1701  # one epoch of 6,802 examples in batches of 4
    assert c["save_every"] == 200  # every 50 optimiser steps, as on Kaggle
    schedule = c["lr_schedule"]
    assert schedule["name"] == "linear_schedule"
    assert schedule["arguments"] == [2e-4, 0.0, 426 - 13]  # 426 updates, 13 of them warm-up
    assert schedule["warmup"] == 13
    assert c["optimizer"] == "adam"  # Kaggle's AdamW runs with weight decay 0
    assert c["max_seq_length"] == 4096
    assert c["seed"] == cfg.seed
    assert "resume_adapter_file" not in c


def test_a_mac_resume_continues_the_schedule_where_it_stopped() -> None:
    from nl2sql.train.runbook import mlx_config

    cfg = TrainConfig(size="3b")
    c = mlx_config(cfg, model="m", data="d", adapter_path="a", train_examples=6802,
                   resume_adapter="a/0000800_adapters.safetensors", iters_done=800)  # fmt: skip
    assert c["iters"] == 1701 - 800
    assert c["resume_adapter_file"] == "a/0000800_adapters.safetensors"
    assert "warmup" not in c["lr_schedule"]  # 200 updates done: well past the warm-up
    start, end, steps = c["lr_schedule"]["arguments"]
    assert end == 0.0
    assert steps == 426 - 200
    assert start == pytest.approx(2e-4 * (426 - 200) / (426 - 13))
