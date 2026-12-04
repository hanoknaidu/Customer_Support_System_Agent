"""The model gateway: resolve the user's model choice, then route the call to that provider.

Rules (docs/AGENT_DESIGN.md §4):
* Only the selected model is called. There is no cross-model or cross-provider fallback.
* Unknown, disabled or keyless models are rejected (``422 MODEL_NOT_AVAILABLE``).
* No model in the request -> ``LLM_DEFAULT_MODEL`` (or the first available model if the default's
  provider has no key).
* Every provider has its own retries and circuit breaker, so one provider's outage never affects
  another's models.
* Models are LangChain chat models (``init_chat_model``), one adapter per provider
  (``langchain_adapter.py``).
"""

from __future__ import annotations

from typing import Any, Protocol

from app.core.config import Settings
from app.core.logging import get_logger
from app.harness.gateway.base import LLMError, LLMResponse, ModelNotAvailableError, ModelSpec, ProviderAdapter
from app.harness.gateway.catalog import CATALOG, CATALOG_BY_ID

log = get_logger(__name__)


class LLMClient(Protocol):
    """What the harness depends on. :class:`LLMGateway` is the real one; tests provide a scripted one."""

    @property
    def available(self) -> bool: ...

    @property
    def unavailable_reason(self) -> str | None: ...

    def models(self) -> list[ModelSpec]: ...

    def model_options(self) -> list[tuple[ModelSpec, bool]]: ...

    def default_model(self) -> ModelSpec | None: ...

    def resolve(self, model_id: str | None) -> ModelSpec: ...

    def provider_status(self) -> dict[str, dict[str, Any]]: ...

    async def complete(self, *, model: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse: ...


class ModelRouter:
    """Catalog resolution shared by the real gateway and test doubles."""

    def __init__(self, settings: Settings, configured: dict[str, bool]) -> None:
        self._s = settings
        self._configured = configured
        unknown = [m for m in settings.llm_models if m not in CATALOG_BY_ID]
        if unknown:
            log.warning("llm_models_not_in_catalog", models=unknown)
        self._enabled = [m for m in CATALOG if m.id in settings.llm_models]

    @property
    def available(self) -> bool:
        return self._s.llm_provider != "disabled" and bool(self.models())

    @property
    def unavailable_reason(self) -> str | None:
        if self._s.llm_provider == "disabled":
            return "LLM_PROVIDER=disabled"
        if not self.models():
            return "no enabled model has provider credentials (set ANTHROPIC_API_KEY and/or OPENAI_API_KEY)"
        return None

    def models(self) -> list[ModelSpec]:
        if self._s.llm_provider == "disabled":
            return []
        return [m for m in self._enabled if self._configured.get(m.provider)]

    def model_options(self) -> list[tuple[ModelSpec, bool]]:
        """Every model enabled in ``LLM_MODELS``, paired with whether it can run now (its provider has a
        key). The picker shows the keyless ones disabled; :meth:`resolve` still rejects them."""
        if self._s.llm_provider == "disabled":
            return []
        return [(m, bool(self._configured.get(m.provider))) for m in self._enabled]

    def default_model(self) -> ModelSpec | None:
        models = self.models()
        return next((m for m in models if m.id == self._s.llm_default_model), models[0] if models else None)

    def resolve(self, model_id: str | None) -> ModelSpec:
        if model_id is None:
            spec = self.default_model()
            if spec is None:
                raise LLMError("The assistant is not available right now.", code="AGENT_UNAVAILABLE",
                               details={"reason": self.unavailable_reason})
            return spec
        spec = next((m for m in self.models() if m.id == model_id), None)
        if spec is None:
            raise ModelNotAvailableError(f"Model '{model_id}' is not available. Choose one from GET /agent/models.",
                                         details={"model": model_id, "available": [m.id for m in self.models()]})
        return spec


class LLMGateway(ModelRouter):
    def __init__(self, settings: Settings, adapters: dict[str, ProviderAdapter] | None = None) -> None:
        if adapters is None:
            from app.harness.gateway.langchain_adapter import LangChainAdapter

            adapters = {p: LangChainAdapter(p, settings) for p in ("anthropic", "openai")}
        self._adapters = adapters
        super().__init__(settings, {p: a.configured for p, a in adapters.items()})
        if not self.models():
            log.warning("llm_no_models_available", reason=self.unavailable_reason)

    def provider_status(self) -> dict[str, dict[str, Any]]:
        return {p: {"configured": a.configured, "circuit": a.circuit_state,
                    "models": [m.id for m in self.models() if m.provider == p]}
                for p, a in self._adapters.items()}

    async def complete(self, *, model: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse:
        adapter = self._adapters[model.provider]
        return await adapter.complete(spec=model, purpose=purpose, system=system, messages=messages, tools=tools,
                                      max_tokens=max_tokens, effort=effort, tool_choice_none=tool_choice_none)


def build_llm(settings: Settings) -> LLMClient:
    return LLMGateway(settings)
