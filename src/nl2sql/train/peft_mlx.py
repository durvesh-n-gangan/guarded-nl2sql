"""Kaggle (PEFT) LoRA adapters in mlx-lm's format, so the 7B and the Kaggle 1.5B are scored on
the Mac with the same code as the Mac runs (slice 4.3).

PEFT stores ``lora_A`` as (rank, in) and ``lora_B`` as (out, rank) and adds
``(alpha / r) * B @ A @ x``; mlx-lm's LoRALinear stores ``lora_a`` as (in, rank) and ``lora_b``
as (rank, out) and adds ``scale * x @ a @ b``. So the weights are transposed and
``scale = alpha / r``. Only plain LoRA on the seven projections is accepted: anything that
mlx-lm would apply differently (rsLoRA, DoRA, biases, per-module ranks, extra trained
modules) is refused rather than converted wrongly. The transposition itself is done by the
scoring script with mlx; the names and settings are checked here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from nl2sql.train.runbook import MLX_KEYS, TrainConfig

_NAME = re.compile(
    r"base_model\.model\.(model\.layers\.\d+\.(?:self_attn|mlp)\.[a-z]+_proj)\.lora_([AB])\.weight"
)


def mlx_name(peft_name: str) -> str:
    m = _NAME.fullmatch(peft_name)
    if not m:
        raise ValueError(f"not a plain LoRA weight on a layer projection: {peft_name}")
    return f"{m.group(1)}.lora_{m.group(2).lower()}"


def mlx_adapter_config(peft: dict[str, Any]) -> dict[str, Any]:
    refusals = {
        "peft_type": peft.get("peft_type") != "LORA",
        "use_rslora": bool(peft.get("use_rslora")),
        "use_dora": bool(peft.get("use_dora")),
        "bias": peft.get("bias", "none") != "none",
        "modules_to_save": bool(peft.get("modules_to_save")),
        "rank_pattern": bool(peft.get("rank_pattern")),
        "alpha_pattern": bool(peft.get("alpha_pattern")),
        "layers_to_transform": peft.get("layers_to_transform") is not None,
        "fan_in_fan_out": bool(peft.get("fan_in_fan_out")),
        "target_modules": not set(peft["target_modules"]) <= set(MLX_KEYS),
    }
    bad = [k for k, refused in refusals.items() if refused]
    if bad:
        raise ValueError(f"adapter settings mlx-lm would apply differently: {bad}")
    order = TrainConfig(size="7b").target_modules  # the Mac runs' key order
    modules = [m for m in order if m in peft["target_modules"]]
    return {
        "fine_tune_type": "lora",
        "num_layers": -1,
        "lora_parameters": {
            "rank": peft["r"],
            "scale": peft["lora_alpha"] / peft["r"],
            "dropout": peft.get("lora_dropout", 0.0),
            "keys": [MLX_KEYS[m] for m in modules],
        },
    }


def check_complete(names: Iterable[str], *, num_layers: int, keys: Iterable[str]) -> None:
    """Every layer has both LoRA matrices on every adapted projection, and nothing else."""
    expected = {f"model.layers.{i}.{k}.lora_{ab}"
                for i in range(num_layers) for k in keys for ab in "ab"}  # fmt: skip
    got = set(names)
    if missing := sorted(expected - got):
        raise ValueError(f"{len(missing)} LoRA weights missing, e.g. {missing[0]}")
    if unexpected := sorted(got - expected):
        raise ValueError(f"{len(unexpected)} unexpected LoRA weights, e.g. {unexpected[0]}")
