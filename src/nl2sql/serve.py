"""The fine-tuned model as the pipeline uses it (phase 7 slice 7.2): MLX on this Mac, offline.

``MLXModel.candidates`` gives N answers to one prompt the way scripts/sample_candidates.py made
them for the phase 6 measurements: candidate 0 greedy, the others sampled at temperature
``TEMP`` with nucleus ``TOP_P``, each seeded from the prompt and its index, so the same
question on the same database gives the same candidates. The chat template is the
tokenizer's own, as in training (PLAN §6). GGUF and Ollama serving waits for the user's
approval of llama.cpp (phase 7 slice list).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

TEMP = 0.7
TOP_P = 0.95
MAX_TOKENS = 400


def seed_for(prompt: str, k: int) -> int:
    return int.from_bytes(hashlib.sha256(f"{prompt}\x00{k}".encode()).digest()[:4], "big")


class MLXModel:  # pragma: no cover - needs the model weights; exercised by hand and in 7.4
    def __init__(self, base: Path, adapter: Path | None) -> None:
        os.environ["HF_HUB_OFFLINE"] = "1"  # never fetch: a missing file is an error
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        from mlx_lm import load

        if not base.is_dir() or not (base / "config.json").exists():
            raise FileNotFoundError(f"no MLX model at {base}")
        if adapter is not None and not (adapter / "adapters.safetensors").exists():
            raise FileNotFoundError(f"no adapter at {adapter}")
        self.base, self.adapter = base, adapter
        loaded: Any = load(str(base), adapter_path=None if adapter is None else str(adapter),
                           tokenizer_config={"trust_remote_code": False})  # fmt: skip
        self.model, self.tokenizer = loaded[0], loaded[1]

    def _generate(self, prompt: list[int], temp: float, seed: int | None) -> str:
        import mlx.core as mx
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler

        if seed is not None:
            mx.random.seed(seed)
        sampler = make_sampler(temp=temp, top_p=TOP_P) if temp > 0 else make_sampler(temp=0.0)
        text = ""
        for response in stream_generate(self.model, self.tokenizer, prompt,
                                        max_tokens=MAX_TOKENS, sampler=sampler):  # fmt: skip
            text += response.text
        return text

    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        prompt = self.tokenizer.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, return_dict=False
        )
        key = json.dumps(messages, sort_keys=True)
        return [
            self._generate(prompt, 0.0 if k == 0 else TEMP, None if k == 0 else seed_for(key, k))
            for k in range(n)
        ]
