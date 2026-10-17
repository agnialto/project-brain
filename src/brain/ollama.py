"""The one module that opens a network connection, and only to a local Ollama on this machine (R5).

Ollama is optional: embeddings fall back to the bundled hash embedder and cluster cards to templates.
Set BRAIN_NO_OLLAMA=1 to turn every call off.
"""
import http.client
import json
import os

from brain.errors import EmbedderUnavailable, RuleRefused
from brain.vectors import Embedder

LOOPBACK = ("127.0.0.1", "localhost", "::1")
DEFAULTS = {"host": "127.0.0.1", "port": 11434, "embed_model": "nomic-embed-text", "llm_model": ""}
BATCH = 32


def disabled() -> bool:
    return bool(os.environ.get("BRAIN_NO_OLLAMA"))


class OllamaClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 11434, timeout: float = 30.0):
        if host not in LOOPBACK:
            raise RuleRefused(f"Ollama must run on this machine (got {host!r}); Brain makes no other network calls")
        self.host, self.port, self.timeout = host, int(port), timeout

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        if disabled():
            raise EmbedderUnavailable("Ollama is turned off (BRAIN_NO_OLLAMA)")
        try:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
            try:
                payload = json.dumps(body).encode() if body is not None else None
                conn.request(method, path, body=payload, headers={"Content-Type": "application/json"} if payload else {})
                resp = conn.getresponse()
                data = resp.read()
            finally:
                conn.close()
        except (OSError, http.client.HTTPException) as e:
            raise EmbedderUnavailable(f"Ollama is not reachable: {e}") from e
        if resp.status != 200:
            raise EmbedderUnavailable(f"Ollama answered {resp.status}")
        try:
            return json.loads(data)
        except ValueError as e:
            raise EmbedderUnavailable(f"Ollama sent something unreadable: {e}") from e

    def models(self) -> list[str]:
        return [m.get("name", "") for m in self._call("GET", "/api/tags", timeout=1.5).get("models", [])]

    def has_model(self, name: str) -> bool:
        return any(m == name or m.startswith(name + ":") for m in self.models())

    def embed(self, texts: list[str], model: str) -> list[list[float]]:
        out = self._call("POST", "/api/embed", {"model": model, "input": texts}).get("embeddings")
        if not isinstance(out, list) or len(out) != len(texts):
            raise EmbedderUnavailable("Ollama returned the wrong number of embeddings")
        return out

    def generate_json(self, prompt: str, model: str) -> dict | None:
        out = self._call("POST", "/api/generate", {"model": model, "prompt": prompt, "stream": False, "format": "json"})
        try:
            data = json.loads(out.get("response", ""))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None


def probe(cfg: dict) -> OllamaClient | None:
    """A client when Ollama is running here and has the embedding model, else None. Never raises."""
    if disabled():
        return None
    try:
        client = OllamaClient(cfg["host"], cfg["port"])
        return client if client.has_model(cfg["embed_model"]) else None
    except (EmbedderUnavailable, RuleRefused):
        return None


def llm_client(cfg: dict) -> OllamaClient | None:
    """A client for cluster cards, only when a language model is configured and installed."""
    if not cfg.get("llm_model"):
        return None
    try:
        client = OllamaClient(cfg["host"], cfg["port"])
        return client if client.has_model(cfg["llm_model"]) else None
    except (EmbedderUnavailable, RuleRefused):
        return None


class OllamaEmbedder(Embedder):
    def __init__(self, client: OllamaClient, model: str, dim: int):
        self.client, self.model, self.dim = client, model, dim

    def embed(self, text: str) -> list[float]:
        return self.embed_many([text])[0]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            out += self.client.embed(texts[i:i + BATCH], self.model)
        return out
