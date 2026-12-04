"""GGUF export, Ollama model and the llama.cpp backend for the quantisation check (slice 9.7).

The adapter is merged into the base one weight file at a time; llama.cpp's convert script and
llama-quantize run with command lines built here; the Ollama Modelfile sets the chat template explicitly
(PLAN §6); the scoring backend sends llama-server the exact prompt token ids that mlx-lm uses
and refuses any reply that did not evaluate exactly those tokens."""

import json
from pathlib import Path

import httpx
import mlx.core as mx
import pytest

from nl2sql.llm import LLMError
from nl2sql.train.gguf import (
    OLLAMA_TEMPLATE,
    LlamaServerClient,
    export_commands,
    lora_pairs,
    merge_weights,
    modelfile,
    server_command,
)

IDS = [151644, 8948, 198, 9707, 151645, 198, 151644, 77091, 198]


def _client(handler: httpx.MockTransport) -> LlamaServerClient:
    return LlamaServerClient("http://127.0.0.1:9931", api_key="k3y", transport=handler)


def _reply(body: dict[str, object], seen: list[dict[str, object]] | None = None,
           status: int = 200) -> httpx.MockTransport:  # fmt: skip
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append({"path": request.url.path, "auth": request.headers.get("authorization"),
                         **json.loads(request.content)})  # fmt: skip
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handle)


def test_completion_sends_the_prompt_ids_greedily_without_prompt_cache() -> None:
    seen: list[dict[str, object]] = []
    body = {"content": "SQL: SELECT 1", "stop_type": "eos", "tokens_evaluated": len(IDS)}
    text, finish = _client(_reply(body, seen)).complete(IDS, max_tokens=400)
    assert (text, finish) == ("SQL: SELECT 1", "stop")
    sent = seen[0]
    assert sent["path"] == "/completion"
    assert sent["auth"] == "Bearer k3y"
    assert sent["prompt"] == IDS
    assert sent["n_predict"] == 400
    assert sent["temperature"] == 0.0
    assert sent["top_k"] == 1
    assert sent["cache_prompt"] is False
    assert sent["stream"] is False


@pytest.mark.parametrize(("stop_type", "finish"), [("eos", "stop"), ("word", "stop"),
                                                    ("limit", "length")])  # fmt: skip
def test_stop_reasons_map_to_mlx_lm_names(stop_type: str, finish: str) -> None:
    body = {"content": "x", "stop_type": stop_type, "tokens_evaluated": len(IDS)}
    assert _client(_reply(body)).complete(IDS, max_tokens=8)[1] == finish


@pytest.mark.parametrize("body", [
    {"content": "x", "stop_type": "eos", "tokens_evaluated": len(IDS) + 1},  # an extra BOS
    {"content": "x", "stop_type": "eos", "tokens_evaluated": 3},  # truncated prompt
    {"content": "x", "stop_type": "none", "tokens_evaluated": len(IDS)},
    {"stop_type": "eos", "tokens_evaluated": len(IDS)},
    {"content": 5, "stop_type": "eos", "tokens_evaluated": len(IDS)},
])  # fmt: skip
def test_replies_that_did_not_use_exactly_the_prompt_are_refused(
    body: dict[str, object],
) -> None:
    with pytest.raises(LLMError):
        _client(_reply(body)).complete(IDS, max_tokens=8)


def test_server_errors_and_bad_arguments_raise() -> None:
    with pytest.raises(LLMError):
        _client(_reply({"error": "boom"}, status=500)).complete(IDS, max_tokens=8)
    with pytest.raises(ValueError, match="prompt token ids"):
        _client(_reply({})).complete([], max_tokens=8)
    with pytest.raises(ValueError, match="prompt token ids"):
        _client(_reply({})).complete(IDS, max_tokens=0)


def test_health_is_true_only_when_the_model_is_loaded() -> None:
    assert _client(_reply({"status": "ok"})).healthy()
    assert not _client(_reply({"error": "loading"}, status=503)).healthy()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert not _client(httpx.MockTransport(refuse)).healthy()


def test_the_client_only_talks_to_this_machine() -> None:
    for url in ("http://10.0.0.5:9931", "http://example.com:9931", "https://127.0.0.1:9931"):
        with pytest.raises(ValueError, match="this machine"):
            LlamaServerClient(url, api_key="k")


def test_the_client_ignores_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example:3128")
    client = LlamaServerClient("http://127.0.0.1:9931", api_key="k")
    assert client._http._trust_env is False  # noqa: SLF001


def test_server_command_listens_on_localhost_offline_with_one_slot(tmp_path: Path) -> None:
    gguf = tmp_path / "model-Q4_K_M.gguf"
    keys = tmp_path / "key"
    cmd = server_command(Path("/opt/homebrew/bin/llama-server"), gguf, port=9931, ctx=8192,
                         api_key_file=keys)  # fmt: skip
    assert cmd[cmd.index("--api-key-file") + 1] == str(keys)
    assert "--api-key" not in cmd  # never on the command line, where ps shows it
    assert cmd[0] == "/opt/homebrew/bin/llama-server"
    assert cmd[cmd.index("-m") + 1] == str(gguf)
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == "9931"
    assert cmd[cmd.index("-c") + 1] == "8192"
    assert cmd[cmd.index("-np") + 1] == "1"
    assert {"--offline", "--no-webui", "--no-slots"} <= set(cmd)
    assert not {"-mu", "--model-url", "-hf", "--props", "--metrics"} & set(cmd)
    for bad in (0, 80, 70000):
        with pytest.raises(ValueError, match="1024-65535"):
            server_command(Path("llama-server"), gguf, port=bad, ctx=8192, api_key_file=keys)


def test_modelfile_sets_the_chat_template_stops_and_greedy_decoding() -> None:
    text = modelfile("nl2sql-7b-r3-Q4_K_M.gguf", num_ctx=8192)
    assert text.startswith("FROM ./nl2sql-7b-r3-Q4_K_M.gguf\n")
    assert f'TEMPLATE """{OLLAMA_TEMPLATE}"""' in text
    for line in ('PARAMETER stop "<|im_end|>"', 'PARAMETER stop "<|endoftext|>"',
                 "PARAMETER temperature 0", "PARAMETER top_k 1", "PARAMETER num_ctx 8192"):  # fmt: skip
        assert line in text.splitlines()
    for bad in ("../x.gguf", "a/b.gguf", 'x".gguf', "x\n.gguf", "x.bin"):
        with pytest.raises(ValueError, match="plain file name"):
            modelfile(bad, num_ctx=8192)


def test_ollama_template_follows_qwen_chatml_with_the_default_system_prompt() -> None:
    assert OLLAMA_TEMPLATE.startswith("{{- if .System }}<|im_start|>system\n{{ .System }}")
    assert "You are Qwen, created by Alibaba Cloud. You are a helpful assistant." in OLLAMA_TEMPLATE
    assert OLLAMA_TEMPLATE.endswith("<|im_start|>assistant\n")
    assert '"""' not in OLLAMA_TEMPLATE


def test_export_commands_convert_and_quantise_inside_the_export_folder(tmp_path: Path) -> None:
    out = tmp_path / "export"
    cmds = export_commands(venv_python=Path("/v/bin/python"),
                           convert=Path("/l/convert_hf_to_gguf.py"),
                           quantize=Path("/q/llama-quantize"), out=out, name="nl2sql-7b-r3")  # fmt: skip
    convert = cmds["convert"]
    assert convert[:2] == ["/v/bin/python", "/l/convert_hf_to_gguf.py"]
    assert convert[convert.index("--outtype") + 1] == "bf16"
    assert convert[convert.index("--outfile") + 1] == str(out / "nl2sql-7b-r3-bf16.gguf")
    assert convert[-1] == str(out / "merged")
    for kind in ("Q4_K_M", "Q8_0"):
        assert cmds[f"quantize-{kind}"] == [
            "/q/llama-quantize", str(out / "nl2sql-7b-r3-bf16.gguf"),
            str(out / f"nl2sql-7b-r3-{kind}.gguf"), kind]  # fmt: skip
    with pytest.raises(ValueError, match="plain file name"):
        export_commands(venv_python=Path("p"), convert=Path("c"), quantize=Path("q"), out=out,
                        name="../escape")  # fmt: skip


PEFT = {"peft_type": "LORA", "r": 2, "lora_alpha": 4, "target_modules": ["q_proj", "down_proj"],
        "use_rslora": False, "use_dora": False, "bias": "none"}  # fmt: skip
PREFIX = "base_model.model.model.layers.0"


def _adapter() -> dict[str, mx.array]:
    return {f"{PREFIX}.self_attn.q_proj.lora_A.weight": mx.array([[1.0, 0, 0], [0, 1.0, 0]]),
            f"{PREFIX}.self_attn.q_proj.lora_B.weight": mx.ones((4, 2)),
            f"{PREFIX}.mlp.down_proj.lora_A.weight": mx.zeros((2, 3)),
            f"{PREFIX}.mlp.down_proj.lora_B.weight": mx.zeros((4, 2))}  # fmt: skip


def test_lora_pairs_map_peft_names_to_base_weights_with_alpha_over_rank() -> None:
    pairs, scale = lora_pairs(PEFT, _adapter())
    assert scale == 2.0
    assert pairs == {
        "model.layers.0.self_attn.q_proj.weight": (f"{PREFIX}.self_attn.q_proj.lora_A.weight",
                                                   f"{PREFIX}.self_attn.q_proj.lora_B.weight"),
        "model.layers.0.mlp.down_proj.weight": (f"{PREFIX}.mlp.down_proj.lora_A.weight",
                                                f"{PREFIX}.mlp.down_proj.lora_B.weight"),
    }  # fmt: skip


@pytest.mark.parametrize("change", [
    {"use_rslora": True}, {"use_dora": True}, {"bias": "all"}, {"peft_type": "IA3"},
    {"modules_to_save": ["lm_head"]},
])  # fmt: skip
def test_adapter_settings_a_plain_merge_would_get_wrong_are_refused(
    change: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="adapter settings"):
        lora_pairs(PEFT | change, _adapter())


@pytest.mark.parametrize("drop_or_add", ["drop_b", "stray", "embed"])
def test_incomplete_or_unexpected_adapter_tensors_are_refused(drop_or_add: str) -> None:
    adapter = _adapter()
    if drop_or_add == "drop_b":
        del adapter[f"{PREFIX}.self_attn.q_proj.lora_B.weight"]
    elif drop_or_add == "stray":
        adapter["base_model.model.lm_head.weight"] = mx.zeros((1,))
    else:
        adapter[f"{PREFIX}.self_attn.k_proj.lora_A.weight"] = mx.zeros((2, 3))  # not targeted
        adapter[f"{PREFIX}.self_attn.k_proj.lora_B.weight"] = mx.zeros((4, 2))
    with pytest.raises(ValueError, match="unexpected adapter tensor|incomplete"):
        lora_pairs(PEFT, adapter)


def test_merge_adds_scale_times_b_a_in_float32_and_keeps_dtype_and_other_weights() -> None:
    adapter = _adapter()
    pairs, scale = lora_pairs(PEFT, adapter)
    q = "model.layers.0.self_attn.q_proj.weight"
    other = mx.ones((2, 2), dtype=mx.bfloat16)
    shard = {q: mx.zeros((4, 3), dtype=mx.bfloat16), "model.norm.weight": other}
    merged, done = merge_weights(shard, adapter, pairs, scale)
    assert done == {q}
    assert merged[q].dtype == mx.bfloat16
    assert merged[q].tolist() == [[2.0, 2.0, 0.0]] * 4  # 2 * ones(4,2) @ [[1,0,0],[0,1,0]]
    assert merged["model.norm.weight"] is other
    with pytest.raises(ValueError, match="do not fit"):
        merge_weights({q: mx.zeros((3, 3), dtype=mx.bfloat16)}, adapter, pairs, scale)


def test_client_close_releases_the_connection() -> None:
    client = _client(_reply({}))
    client.close()
    with pytest.raises(RuntimeError):
        client.healthy()
