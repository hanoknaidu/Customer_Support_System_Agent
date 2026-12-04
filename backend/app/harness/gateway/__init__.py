"""Model gateway: one interface; models are LangChain chat models (``init_chat_model``). See docs/AGENT_DESIGN.md §4."""

from app.harness.gateway.base import LLMError, LLMResponse, ModelNotAvailableError, ModelSpec, Usage
from app.harness.gateway.catalog import CATALOG, CATALOG_BY_ID, MIN_CONTEXT_WINDOW
from app.harness.gateway.gateway import LLMClient, LLMGateway, ModelRouter, build_llm

__all__ = ["CATALOG", "CATALOG_BY_ID", "MIN_CONTEXT_WINDOW", "LLMClient", "LLMError", "LLMGateway", "LLMResponse",
           "ModelNotAvailableError", "ModelRouter", "ModelSpec", "Usage", "build_llm"]
