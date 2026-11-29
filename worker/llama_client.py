"""LLM backend that calls a local llama-server (llama.cpp) over HTTP.

llama-server offers an OpenAI-compatible API; we use POST /v1/chat/completions
with temperature 0 (deterministic answers) and a token limit per task.
llama-server is started separately (systemd unit edgemind-llama@.service, or
scripts/run_llama_server.sh) and loads one GGUF model.

Config (llm.llama_server in config/workers/*.yaml):
    url: http://127.0.0.1:8080
    model: qwen2.5-0.5b-instruct-q4_k_m   # name shown on the dashboard
    timeout_s: 120
"""

from __future__ import annotations

import logging
import time

import httpx

from common.logging_setup import kv
from worker.prompting import Prompt

log = logging.getLogger("llm")


class LlamaServerLLM:
    def __init__(self, url: str = "http://127.0.0.1:8080", model: str = "llama-server",
                 timeout_s: float = 120.0):  # fmt: skip
        self.url = url.rstrip("/")
        self.name = model
        self.http = httpx.Client(timeout=timeout_s)

    @classmethod
    def from_config(cls, cfg: dict) -> LlamaServerLLM:
        return cls(**{k: cfg[k] for k in ("url", "model", "timeout_s") if k in cfg})

    def wait_ready(self, timeout_s: float = 300) -> None:
        """Block until llama-server has loaded its model (GET /health returns 200)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.http.get(f"{self.url}/health").status_code == 200:
                    log.info(kv("llama_server_ready", url=self.url, model=self.name))
                    return
            except httpx.TransportError:
                pass
            time.sleep(2)
        raise TimeoutError(f"llama-server at {self.url} not ready after {timeout_s:.0f} s")

    def complete(self, prompt: Prompt) -> str:
        response = self.http.post(
            f"{self.url}/v1/chat/completions",
            json={
                "messages": [
                    {"role": "system", "content": prompt.system},
                    {"role": "user", "content": prompt.user},
                ],
                "temperature": 0,
                "max_tokens": prompt.max_tokens,
                "seed": 0,
            },
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage", {})
        log.debug(kv("llm_call", task=prompt.task, prompt_tokens=usage.get("prompt_tokens"),
                     completion_tokens=usage.get("completion_tokens")))  # fmt: skip
        return body["choices"][0]["message"]["content"]
