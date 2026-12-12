"""Minimal Ollama client. Model and URL come from the environment,
so anyone can switch models without code changes."""
import json
import os
from collections.abc import Iterator

import httpx


def _settings() -> tuple[str, str]:
    url = os.environ.get("LOGSLEUTH_OLLAMA_URL", "http://localhost:11434")
    model = os.environ.get("LOGSLEUTH_CHAT_MODEL", "qwen3.5:4b")
    return url, model


def _payload(model: str, messages: list[dict], think: bool, stream: bool) -> dict:
    return {
        "model": model,
        "messages": messages,
        "stream": stream,
        "think": think,                     # off by default: much faster on small machines
        "options": {"temperature": 0.2},    # low = more factual, less creative
    }


def chat(messages: list[dict], think: bool = False, timeout: float = 180.0) -> str:
    """Send messages, return the complete reply text."""
    url, model = _settings()
    r = httpx.post(f"{url}/api/chat", timeout=timeout,
                   json=_payload(model, messages, think, stream=False))
    r.raise_for_status()
    return r.json()["message"]["content"]


def chat_stream(messages: list[dict], think: bool = False,
                timeout: float = 180.0) -> Iterator[str]:
    """Yield the reply piece by piece as the model writes it.

    Ollama streams one JSON object per line, each with the next bit of text.
    """
    url, model = _settings()
    with httpx.stream("POST", f"{url}/api/chat", timeout=timeout,
                      json=_payload(model, messages, think, stream=True)) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            data = json.loads(line)
            piece = data.get("message", {}).get("content", "")
            if piece:
                yield piece
            if data.get("done"):
                break
