"""Text embeddings via Ollama, plus cosine similarity.

An embedding turns text into a list of numbers where texts with similar
meaning end up close together, so "cert expiry" can match "TLS certificate
expires in 14 days" even though they share few words.
"""
import math
import os

import httpx


def embed(texts: list[str], timeout: float = 60.0) -> list[list[float]]:
    """One vector per text, in the same order."""
    url = os.environ.get("LOGSLEUTH_OLLAMA_URL", "http://localhost:11434")
    model = os.environ.get("LOGSLEUTH_EMBED_MODEL", "nomic-embed-text")
    r = httpx.post(f"{url}/api/embed", json={"model": model, "input": texts}, timeout=timeout)
    r.raise_for_status()
    return r.json()["embeddings"]


def cosine(a: list[float], b: list[float]) -> float:
    """Similarity from -1 to 1: the angle between two vectors, ignoring length."""
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
