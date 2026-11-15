"""Minimal client for the local Ollama server (PLAN.md §4.2 "Serving").

Uses /api/chat so Ollama applies the model's own chat template. Requests are non-streaming
and deterministic (temperature 0, fixed seed); sampling for multiple candidates comes in
phase 6. Any failed request raises LLMError, so an evaluation run can mark itself invalid
instead of scoring a dead server as "safe" (PLAN.md §7 "Trustworthy runs").
"""

from __future__ import annotations

from types import TracebackType

import httpx

DEFAULT_URL = "http://127.0.0.1:11434"


class LLMError(RuntimeError):
    """The model server failed to return a usable reply."""


class OllamaClient:
    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_URL,
        timeout_s: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.model = model
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OllamaClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        body = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "options": {"temperature": temperature, "seed": seed},
        }
        try:
            response = self._http.post("/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"model server unreachable: {exc}") from exc
        if response.status_code != 200:
            raise LLMError(
                f"model server returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("model server returned invalid JSON") from exc
        if not isinstance(data, dict) or "error" in data:
            raise LLMError(
                f"model server error: {data.get('error') if isinstance(data, dict) else data}"
            )
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMError("model server reply has no message content")
        return content
