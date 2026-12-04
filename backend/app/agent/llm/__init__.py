"""Model gateway: one interface, one adapter per provider. See docs/AGENT_DESIGN.md §4."""

from app.agent.llm.base import LLMError, LLMResponse, ModelNotAvailableError, ModelSpec, Usage
from app.agent.llm.catalog import CATALOG, CATALOG_BY_ID, MIN_CONTEXT_WINDOW
from app.agent.llm.gateway import LLMClient, LLMGateway, ModelRouter, build_llm

__all__ = ["CATALOG", "CATALOG_BY_ID", "MIN_CONTEXT_WINDOW", "LLMClient", "LLMError", "LLMGateway", "LLMResponse",
           "ModelNotAvailableError", "ModelRouter", "ModelSpec", "Usage", "build_llm"]
