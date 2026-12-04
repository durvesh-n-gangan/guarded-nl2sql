"""GGUF export, the Ollama model file and a llama.cpp backend for scoring (slice 9.7, approved
5 Dec; PLAN.md §6 "Serving" and "Quantisation check").

The round-3 adapter is merged into the full-precision Hugging Face base one weight file at a
time (W + scale * B @ A, in float32), because mlx-lm's fuse holds the whole 15 GB model in
memory and this Mac does not have it free (5 Dec). Then two fixed programs, whose command lines
are built here, run: llama.cpp's convert_hf_to_gguf.py (bf16 GGUF) and llama-quantize (Q4_K_M,
and Q8_0 as the near-lossless reference of the quantisation check, the user's choice, 5 Dec).
The Ollama Modelfile sets the chat template explicitly, because fine-tuned Qwen models give
inconsistent output without it (PLAN §6); the template reproduces Qwen2.5's own chat template
for a system and a user message.

For the quantisation check the GGUF is scored through llama-server on this machine only. The
client sends the exact prompt token ids that mlx-lm builds with the tokenizer's chat template,
so the two runs differ only in the weights, and it refuses any reply whose server did not
evaluate exactly those tokens (an added BOS or a truncated prompt would change the question).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nl2sql.llm import LLMError
from nl2sql.train.peft_mlx import mlx_adapter_config

QWEN_DEFAULT_SYSTEM = "You are Qwen, created by Alibaba Cloud. You are a helpful assistant."
OLLAMA_TEMPLATE = (
    "{{- if .System }}<|im_start|>system\n{{ .System }}<|im_end|>\n"
    "{{ else }}<|im_start|>system\n" + QWEN_DEFAULT_SYSTEM + "<|im_end|>\n{{ end }}"
    '{{- range .Messages }}{{- if eq .Role "user" }}<|im_start|>user\n{{ .Content }}<|im_end|>\n'
    '{{ else if eq .Role "assistant" }}<|im_start|>assistant\n{{ .Content }}<|im_end|>\n'
    "{{ end }}{{- end }}<|im_start|>assistant\n"
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_FINISH = {"eos": "stop", "word": "stop", "limit": "length"}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
QUANTS = ("Q4_K_M", "Q8_0")
_PEFT_NAME = re.compile(
    r"base_model\.model\.(model\.layers\.\d+\.(?:self_attn|mlp)\.(\w+))\.lora_([AB])\.weight"
)


def _plain_name(name: str, suffix: str = "") -> str:
    if not _NAME.fullmatch(name) or ".." in name or not name.endswith(suffix):
        raise ValueError(f"not a plain file name: {name!r}")
    return name


def modelfile(gguf_name: str, *, num_ctx: int) -> str:
    """An Ollama Modelfile for a GGUF in the same folder: explicit chat template, Qwen's stop
    tokens, greedy decoding (temperature 0, top_k 1) and the context length."""
    name = _plain_name(gguf_name, ".gguf")
    return (
        f"FROM ./{name}\n"
        f'TEMPLATE """{OLLAMA_TEMPLATE}"""\n'
        'PARAMETER stop "<|im_end|>"\n'
        'PARAMETER stop "<|endoftext|>"\n'
        "PARAMETER temperature 0\n"
        "PARAMETER top_k 1\n"
        f"PARAMETER num_ctx {int(num_ctx)}\n"
    )


def server_command(
    binary: Path, gguf: Path, *, port: int, ctx: int, api_key_file: Path
) -> list[str]:
    """llama-server on 127.0.0.1 only, offline (no model download), one slot, all layers on
    the GPU, no web chat app, no slot or property endpoints, and a per-run API key read from a
    private file (never on the command line, where other users' ps would show it), so no other
    local process can use it and the client cannot talk to an impostor on the port."""
    if not 1024 <= port <= 65535:
        raise ValueError(f"port {port} is outside 1024-65535")
    return [str(binary), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(port),
            "-c", str(int(ctx)), "-np", "1", "-ngl", "999", "--offline", "--no-webui",
            "--no-slots", "--api-key-file", str(api_key_file)]  # fmt: skip


def export_commands(
    *, venv_python: Path, convert: Path, quantize: Path, out: Path, name: str
) -> dict[str, list[str]]:
    """The conversion and quantisation command lines; every output is inside ``out``. The
    merged Hugging Face model is read from ``out/merged``."""
    name = _plain_name(name)
    full = out / f"{name}-bf16.gguf"
    cmds = {"convert": [str(venv_python), str(convert), "--outtype", "bf16", "--outfile",
                        str(full), str(out / "merged")]}  # fmt: skip
    for kind in QUANTS:
        cmds[f"quantize-{kind}"] = [str(quantize), str(full), str(out / f"{name}-{kind}.gguf"),
                                    kind]  # fmt: skip
    return cmds


def lora_pairs(
    peft: dict[str, Any], adapter: Mapping[str, Any]
) -> tuple[dict[str, tuple[str, str]], float]:
    """Base weight name -> (lora_A, lora_B) tensor names, and the scale (lora_alpha / r), for a
    PEFT LoRA adapter that a plain merge reproduces exactly. Settings it would get wrong
    (rsLoRA, DoRA, biases, extra modules, per-layer ranks) are refused, as for mlx-lm, and so is
    any tensor that is not one half of a complete pair on a targeted projection."""
    mlx_adapter_config(peft)  # the same refusals as the MLX conversion
    targets = set(peft["target_modules"])
    halves: dict[str, dict[str, str]] = {}
    for name in adapter:
        m = _PEFT_NAME.fullmatch(name)
        if m is None or m.group(2) not in targets:
            raise ValueError(f"unexpected adapter tensor: {name}")
        halves.setdefault(f"{m.group(1)}.weight", {})[m.group(3)] = name
    if incomplete := sorted(k for k, v in halves.items() if set(v) != {"A", "B"}):
        raise ValueError(f"LoRA pair incomplete for {incomplete[0]}")
    return ({k: (v["A"], v["B"]) for k, v in halves.items()},
            float(peft["lora_alpha"]) / float(peft["r"]))  # fmt: skip


def merge_weights(
    weights: Mapping[str, Any], adapter: Mapping[str, Any],
    pairs: Mapping[str, tuple[str, str]], scale: float,
) -> tuple[dict[str, Any], set[str]]:  # fmt: skip
    """One shard of base weights with W + scale * B @ A added where the adapter has a pair,
    computed in float32 and cast back to W's dtype; other weights are passed through. Also
    returns which weights were merged, so the caller can check every pair was used once."""
    import mlx.core as mx

    merged, done = dict(weights), set()
    for name, w in weights.items():
        if name not in pairs:
            continue
        a, b = (adapter[n].astype(mx.float32) for n in pairs[name])
        if b.shape[0] != w.shape[0] or a.shape[1] != w.shape[1] or a.shape[0] != b.shape[1]:
            raise ValueError(f"{name}: adapter shapes {a.shape}, {b.shape} do not fit {w.shape}")
        merged[name] = (w.astype(mx.float32) + scale * (b @ a)).astype(w.dtype)
        mx.eval(merged[name])  # one float32 temporary at a time, not a whole shard's worth
        done.add(name)
    return merged, done


class LlamaServerClient:
    """Greedy completions from a llama-server on this machine, given prompt token ids."""

    def __init__(
        self, base_url: str, *, api_key: str, timeout_s: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:  # fmt: skip
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in _LOCAL_HOSTS:
            raise ValueError(f"llama-server must be on this machine over http: {base_url}")
        # trust_env=False: proxy settings in the environment never route prompts off the Mac
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport,
                                  headers={"Authorization": f"Bearer {api_key}"},
                                  trust_env=False)  # fmt: skip

    def close(self) -> None:
        self._http.close()

    def healthy(self) -> bool:
        try:
            return self._http.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    def complete(self, prompt_ids: list[int], *, max_tokens: int) -> tuple[str, str]:
        """The answer text and why it stopped ("stop" or "length", as mlx-lm names them)."""
        if not prompt_ids or max_tokens < 1:
            raise ValueError("need prompt token ids and max_tokens >= 1")
        payload = {"prompt": prompt_ids, "n_predict": max_tokens, "temperature": 0.0,
                   "top_k": 1, "seed": 0, "cache_prompt": False, "stream": False}  # fmt: skip
        try:
            reply = self._http.post("/completion", json=payload)
            reply.raise_for_status()
            body: dict[str, Any] = reply.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"llama-server request failed: {exc}") from exc
        text, stop = body.get("content"), body.get("stop_type")
        if not isinstance(text, str) or stop not in _FINISH:
            raise LLMError(f"llama-server reply without content or a known stop: {stop!r}")
        if body.get("tokens_evaluated") != len(prompt_ids):
            raise LLMError(f"llama-server evaluated {body.get('tokens_evaluated')!r} prompt "
                           f"tokens, not the {len(prompt_ids)} sent")  # fmt: skip
        return text, _FINISH[stop]
