"""Training runbook helpers (PLAN.md §6; slice 4.2). Pure Python, so they run on Kaggle and the
Mac without the training libraries; the notebook calls them around Unsloth/TRL."""

import ast
import json
from pathlib import Path

import pytest

from nl2sql.train.runbook import (
    SIZES,
    TrainConfig,
    check_answer_mask,
    code_sha256,
    latest_checkpoint,
    same_run,
    timing_report,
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


def test_the_timing_report_projects_the_full_run() -> None:
    r = timing_report(examples=200, seconds=1800, token_lengths=list(range(100, 300)),
                      full_examples=6802, session_hours=12)  # fmt: skip
    assert r["examples_per_hour"] == 400
    assert r["projected_hours"] == pytest.approx(6802 / 400, rel=1e-3)
    assert r["sessions_needed"] == 2  # 17 h does not fit one 12 h session with a margin
    assert r["tokens_p50"] == 200
    assert r["tokens_max"] == 299
    by_tokens = timing_report(examples=200, seconds=100, token_lengths=[100] * 200,
                              full_examples=1000, session_hours=12, full_tokens=200_000)  # fmt: skip
    assert by_tokens["tokens_per_second"] == 200
    assert by_tokens["projected_hours_by_tokens"] == pytest.approx(200_000 / 200 / 3600)
    with pytest.raises(ValueError, match="seconds"):
        timing_report(examples=1, seconds=0, token_lengths=[1], full_examples=1,
                      session_hours=12)  # fmt: skip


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


def test_a_resume_must_use_the_same_settings_data_and_code() -> None:
    old = {"config": {"size": "7b", "lora_r": 16}, "train_sha256": "a", "code_sha256": "c"}
    assert same_run(old, dict(old)) == []
    new = {"config": {"size": "1.5b", "lora_r": 16}, "train_sha256": "b", "code_sha256": "c"}
    assert same_run(old, new) == ["config", "train_sha256"]


def test_the_kaggle_notebook_parses_and_has_every_required_step() -> None:
    nb = json.loads(NOTEBOOK.read_text())
    code = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    for cell in code:
        lines = [x for x in cell.splitlines() if not x.lstrip().startswith(("!", "%"))]
        ast.parse("\n".join(lines))
    text = "\n".join(code)
    for step in ("TIMING", "check_answer_mask", "train_on_responses_only",
                 "resume_from_checkpoint", "latest_checkpoint", "timing_report",
                 "save_steps", "fp16", "/kaggle/working", 'CUDA_VISIBLE_DEVICES"] = "0"',
                 "get_train_dataloader", "same_run", "code_sha256", "max_seq_length",
                 "_commit_hash", "pip freeze", "reset_peak_memory_stats", "isfinite"):  # fmt: skip
        assert step in text, step
    assert "bf16=True" not in text  # the T4 has no bfloat16
