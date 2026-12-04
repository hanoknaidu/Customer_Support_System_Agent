"""Embedding provider selection and the Ollama wrapper (no Ollama server needed)."""

from __future__ import annotations

from app.harness.rag import embeddings as E
from app.models.kb import EMBEDDING_DIM
from tests.conftest import make_settings


class FakeOllama:
    def __init__(self) -> None:
        self.docs: list[str] = []
        self.queries: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.docs += texts
        return [[0.0] * EMBEDDING_DIM for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [0.0] * EMBEDDING_DIM


def test_default_provider_is_local_ollama_matching_the_column() -> None:
    s = make_settings(kb_embedding_provider="ollama", kb_embedding_model="nomic-embed-text")
    emb = E.build_embedder(s)
    assert isinstance(emb, E.OllamaEmbedder)
    assert emb.model_name == "nomic-embed-text"
    assert emb.dim == EMBEDDING_DIM == 768
    assert E.build_embedder(make_settings(kb_embedding_provider="none")) is None


def test_nomic_task_prefixes_are_added() -> None:
    emb = E.OllamaEmbedder("nomic-embed-text:latest", EMBEDDING_DIM, "http://localhost:11434", 5)
    emb._client = fake = FakeOllama()
    emb.embed_documents(["Refunds | Summary\nWithin 30 days."])
    emb.embed_query("can I get my money back")
    assert fake.docs == ["search_document: Refunds | Summary\nWithin 30 days."]
    assert fake.queries == ["search_query: can I get my money back"]


def test_models_without_known_prefixes_get_none() -> None:
    emb = E.OllamaEmbedder("mxbai-embed-large", 1024, "http://localhost:11434", 5)
    emb._client = fake = FakeOllama()
    emb.embed_query("hello")
    assert fake.queries == ["hello"]
