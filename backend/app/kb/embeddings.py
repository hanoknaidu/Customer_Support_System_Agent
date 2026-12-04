"""Text embeddings for KB retrieval.

Default: ``BAAI/bge-small-en-v1.5`` through ``fastembed`` (local ONNX, 384 dimensions). No API key,
no customer text leaves the host, and retrieval works the same whichever chat model the user
picked. Ingestion and queries must use the same model; each chunk records which model embedded it.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Protocol

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedder:
    """Lazy-loading fastembed wrapper. Thread-safe; vectors are L2-normalized (cosine = dot product)."""

    def __init__(self, model_name: str, dim: int, cache_dir: str | None = None) -> None:
        self.model_name, self.dim, self._cache_dir = model_name, dim, cache_dir
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed import TextEmbedding

                    self._model = TextEmbedding(self.model_name, cache_dir=self._cache_dir)
                    log.info("embedding_model_loaded", model=self.model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._load().embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._load().query_embed([text]))).tolist()


def build_embedder(settings: Settings) -> Embedder | None:
    if settings.kb_embedding_provider == "none":
        return None
    import os

    return FastEmbedder(settings.kb_embedding_model, settings.kb_embedding_dim, os.environ.get("FASTEMBED_CACHE_PATH"))


async def embed_query(embedder: Embedder, text: str) -> list[float]:
    """Embedding is CPU-bound: keep it off the event loop."""
    return await asyncio.to_thread(embedder.embed_query, text)
