"""Minimal Ollama client. Model and URL come from the environment,
so anyone can switch models without code changes."""
import os

import httpx


def chat(messages: list[dict], think: bool = False, timeout: float = 180.0) -> str:
    """Send messages, return the model's reply text."""
    url = os.environ.get("LOGSLEUTH_OLLAMA_URL", "http://localhost:11434")
    model = os.environ.get("LOGSLEUTH_CHAT_MODEL", "qwen3.5:4b")
    r = httpx.post(f"{url}/api/chat", timeout=timeout, json={
        "model": model,
        "messages": messages,
        "stream": False,
        "think": think,                     # off by default: much faster on small machines
        "options": {"temperature": 0.2},    # low = more factual, less creative
    })
    r.raise_for_status()
    return r.json()["message"]["content"]
