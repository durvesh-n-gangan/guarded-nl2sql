"""Kaggle (PEFT) adapters loaded by mlx-lm for scoring on the Mac (slice 4.3)."""

import pytest

from nl2sql.train.peft_mlx import check_complete, mlx_adapter_config, mlx_name

PEFT = {"peft_type": "LORA", "r": 16, "lora_alpha": 32, "lora_dropout": 0.0, "bias": "none",
        "use_rslora": False, "use_dora": False, "fan_in_fan_out": False,
        "modules_to_save": None, "rank_pattern": {}, "alpha_pattern": {},
        "layers_to_transform": None,
        "target_modules": ["up_proj", "o_proj", "v_proj", "gate_proj", "q_proj", "k_proj",
                           "down_proj"]}  # fmt: skip


def test_peft_names_map_to_mlx_lm_names() -> None:
    assert (mlx_name("base_model.model.model.layers.3.self_attn.q_proj.lora_A.weight")
            == "model.layers.3.self_attn.q_proj.lora_a")  # fmt: skip
    assert (mlx_name("base_model.model.model.layers.27.mlp.down_proj.lora_B.weight")
            == "model.layers.27.mlp.down_proj.lora_b")  # fmt: skip


@pytest.mark.parametrize("name", [
    "base_model.model.lm_head.lora_A.weight",
    "base_model.model.model.layers.0.self_attn.q_proj.lora_magnitude_vector",
    "base_model.model.model.layers.0.self_attn.q_proj.lora_A.bias",
    "base_model.model.model.embed_tokens.weight",
])  # fmt: skip
def test_anything_else_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="not a plain LoRA"):
        mlx_name(name)


def test_config_matches_the_mac_runs() -> None:
    cfg = mlx_adapter_config(PEFT)
    assert cfg["fine_tune_type"] == "lora"
    assert cfg["num_layers"] == -1
    assert cfg["lora_parameters"] == {
        "rank": 16, "scale": 2.0, "dropout": 0.0,
        "keys": ["self_attn.q_proj", "self_attn.k_proj", "self_attn.v_proj",
                 "self_attn.o_proj", "mlp.gate_proj", "mlp.up_proj", "mlp.down_proj"],
    }  # fmt: skip


@pytest.mark.parametrize("change", [
    {"use_rslora": True}, {"use_dora": True}, {"bias": "all"}, {"peft_type": "IA3"},
    {"modules_to_save": ["lm_head"]}, {"rank_pattern": {"q_proj": 8}},
    {"alpha_pattern": {"q_proj": 8}}, {"layers_to_transform": [0]}, {"fan_in_fan_out": True},
    {"target_modules": ["q_proj", "lm_head"]},
])  # fmt: skip
def test_configs_mlx_lm_would_apply_differently_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="apply differently"):
        mlx_adapter_config(PEFT | change)


def test_every_layer_and_module_must_be_present() -> None:
    modules = ["self_attn.q_proj", "mlp.down_proj"]
    names = {f"model.layers.{i}.{m}.lora_{ab}" for i in range(2) for m in modules for ab in "ab"}
    check_complete(names, num_layers=2, keys=modules)
    with pytest.raises(ValueError, match="missing"):
        check_complete(names - {"model.layers.1.mlp.down_proj.lora_b"}, num_layers=2,
                       keys=modules)  # fmt: skip
    with pytest.raises(ValueError, match="unexpected"):
        check_complete(names | {"model.layers.2.mlp.down_proj.lora_a"}, num_layers=2,
                       keys=modules)  # fmt: skip
