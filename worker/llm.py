"""LLM backends. A backend turns a Prompt into text; it is chosen per worker config."""

from __future__ import annotations

from typing import Protocol

from worker.prompting import Prompt


class LLM(Protocol):
    name: str  # model name shown in heartbeats and on the dashboard

    def complete(self, prompt: Prompt) -> str: ...


def make_llm(cfg: dict) -> LLM:
    """Create the backend named in the worker config (`llm.backend`)."""
    backend = cfg.get("backend", "mock")
    if backend == "mock":
        from worker.mock_llm import MockLLM

        return MockLLM.from_config(cfg.get("mock", {}))
    if backend == "llama_server":
        from worker.llama_client import LlamaServerLLM

        return LlamaServerLLM.from_config(cfg.get("llama_server", {}))
    raise ValueError(f"unknown LLM backend: {backend!r}")
