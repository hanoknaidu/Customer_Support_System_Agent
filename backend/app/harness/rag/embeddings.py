"""Text embeddings for KB retrieval. Both providers run locally: no API key, no customer text leaves
the host, and retrieval works the same whichever chat model the user picked.

* ``ollama`` (default): ``nomic-embed-text`` (768 dimensions) served by a local Ollama, through
  LangChain's ``OllamaEmbeddings``. Adds nomic's task prefixes, which the model expects.
* ``fastembed``: in-process ONNX model, e.g. ``BAAI/bge-small-en-v1.5`` (384 dimensions).

``kb_chunks.embedding`` has one fixed size (``app.models.kb.EMBEDDING_DIM``), so switching to a model
of another size needs a migration and a re-ingest. Each chunk records which model embedded it.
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


# Task prefixes some embedding models are trained with: (document, query).
_TASK_PREFIXES = {"nomic-embed-text": ("search_document: ", "search_query: ")}


class OllamaEmbedder:
    """Local Ollama embeddings via LangChain. Vectors come back L2-normalized."""

    def __init__(self, model_name: str, dim: int, base_url: str, timeout_s: float) -> None:
        from langchain_ollama import OllamaEmbeddings

        self.model_name, self.dim = model_name, dim
        self._doc_prefix, self._query_prefix = _TASK_PREFIXES.get(model_name.split(":")[0], ("", ""))
        self._client = OllamaEmbeddings(model=model_name, base_url=base_url,
                                        client_kwargs={"timeout": timeout_s})

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._client.embed_documents([self._doc_prefix + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._client.embed_query(self._query_prefix + text)


def build_embedder(settings: Settings) -> Embedder | None:
    if settings.kb_embedding_provider == "none":
        return None
    if settings.kb_embedding_provider == "ollama":
        return OllamaEmbedder(settings.kb_embedding_model, settings.kb_embedding_dim, settings.ollama_base_url,
                              settings.kb_embedding_timeout_s)
    import os

    return FastEmbedder(settings.kb_embedding_model, settings.kb_embedding_dim, os.environ.get("FASTEMBED_CACHE_PATH"))


async def embed_query(embedder: Embedder, text: str) -> list[float]:
    """Embedding is CPU-bound: keep it off the event loop."""
    return await asyncio.to_thread(embedder.embed_query, text)
