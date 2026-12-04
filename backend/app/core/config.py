"""Environment-based configuration (12-factor). Every knob is an env var; see `.env.example`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[3]  # .../Customer-Support-System
_DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-0123456789abcdef"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- service ---------------------------------------------------------------------------
    app_name: str = "support-agent-api"
    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = True
    cors_allow_origins: list[str] = Field(default_factory=list)

    # --- database ----------------------------------------------------------------------------
    database_url: str = "postgresql+asyncpg://support:support@localhost:5433/support"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout_s: float = 10.0
    db_statement_timeout_ms: int = 10_000
    db_echo: bool = False

    # --- cache / rate limiting ----------------------------------------------------------------
    redis_url: str | None = None  # unset -> in-process limiter (fine for one replica / tests)
    rate_limit_enabled: bool = True
    rate_limit_chat_per_minute: int = 20
    rate_limit_api_per_minute: int = 300
    rate_limit_auth_per_minute: int = 10

    # --- auth --------------------------------------------------------------------------------
    jwt_secret: SecretStr = SecretStr(_DEV_JWT_SECRET)
    jwt_issuer: str = "support-agent-api"
    jwt_audience: str = "support-platform"
    jwt_algorithm: str = "HS256"
    customer_token_ttl_s: int = 3600
    staff_token_ttl_s: int = 8 * 3600
    agent_delegation_ttl_s: int = 300
    # Lets `POST /auth/token` mint staff tokens by email. Never enable outside development.
    auth_dev_staff_login: bool = False

    # --- knowledge base + retrieval ---------------------------------------------------------
    kb_path: Path = _REPO_ROOT / "_KB"
    kb_default_top_k: int = 5
    # Local embeddings only (no key, nothing leaves the host). "ollama": a local Ollama server, via
    # LangChain. "fastembed": in-process ONNX. "none": BM25 only. The dimension must match the
    # kb_chunks.embedding column (768); another size needs a migration and a re-ingest.
    kb_embedding_provider: Literal["ollama", "fastembed", "none"] = "ollama"
    kb_embedding_model: str = "nomic-embed-text"
    kb_embedding_dim: int = 768
    # Docker reaches the host's Ollama at http://host.docker.internal:11434 (set in docker-compose).
    ollama_base_url: str = "http://localhost:11434"
    kb_embedding_timeout_s: float = 10.0  # on timeout or error, retrieval falls back to BM25
    kb_candidates: int = 30  # per method, before fusion
    # Relevance gate: below it a search returns no results ("no policy found") instead of noise.
    # Cosine similarity when vectors are available, BM25 score otherwise. Model-specific. Recalibrated
    # 2026-12-04 for nomic-embed-text on 54 in-scope questions (_KB/_eval + AGENT_DESIGN App. B): in-scope
    # min 0.522, so 0.51 rejects none of them; off-topic questions score 0.50-0.58. The two overlap, so
    # declining out-of-scope requests stays the prompt's job. (bge-small was calibrated at 0.55.)
    kb_min_similarity: float = 0.51
    kb_min_bm25_score: float = 5.0
    store_name: str = "ShopNest"
    support_email: str = "support@shopnest.example"
    support_phone: str = "1-800-555-0142"
    support_hours: str = "Mon-Fri 8am-8pm ET, Sat-Sun 9am-5pm ET"
    returns_portal_url: str = "https://shopnest.example/returns"
    website_url: str = "https://shopnest.example"
    support_sla: str = "24 hours"
    # Business value not defined in the KB or _DB yet. The neutral default reads correctly in SHIP-001
    # ("Standard is free over the amount shown at checkout") until a real amount (e.g. "$50") is set.
    free_shipping_threshold: str = "the amount shown at checkout"

    # --- LLM gateway ------------------------------------------------------------------------
    # The user picks the model per message (ChatRequest.model). Only models in the built-in catalog
    # (app/harness/gateway/catalog.py) that are listed here AND whose provider has a key can run.
    llm_provider: Literal["gateway", "disabled"] = "gateway"
    llm_models: Annotated[list[str], NoDecode] = Field(default_factory=lambda: [
        "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "gpt-6.2-sol", "gpt-6-luna"])
    llm_default_model: str = "claude-sonnet-5-5"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_max_tokens: int = 16_000
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2
    # Anthropic server-side refusal fallback re-runs a refused request on ANOTHER model. Off: the
    # gateway only ever calls the model the user selected.
    llm_refusal_fallback: bool = False
    # Mid-conversation `role: "system"` messages (Anthropic) carry per-run context without editing
    # the cached system prompt. Off -> the context is sent as a tagged block in the user turn.
    llm_system_messages: bool = True
    llm_circuit_failure_threshold: int = 5
    llm_circuit_recovery_s: float = 30.0

    # --- agent -------------------------------------------------------------------------------
    # ReAct loop: one iteration = one model call plus the tools it requests.
    agent_max_iterations: int = 10
    agent_max_tool_calls: int = 20
    agent_run_timeout_s: float = 180.0
    # Safety cap on messages loaded from the DB per run. Compression (below) decides what the model sees.
    agent_history_messages: int = 20
    # --- context engineering (docs/AGENT_HARNESS_PLAN.md §4) ----------------------------------
    # Chat history: when a conversation has more than TURN_LIMIT completed turns, the model gets a
    # rolling summary of the older turns plus the last VERBATIM_TURNS turns word for word.
    agent_history_turn_limit: int = 5
    agent_history_verbatim_turns: int = 2
    # Tool results inside one run: compact older results when tool definitions + results exceed
    # TOOL_BUDGET_SHARE of the working budget (capped by the model's own window).
    agent_context_budget_tokens: int = 64_000
    agent_tool_budget_share: float = 0.20
    # Output cap per summarizer call. Reasoning/thinking tokens share it, so it is well above the
    # 150-200 words the prompts ask for; a summary cut off at the cap is rejected, never stored.
    agent_summary_max_tokens: int = 2_000
    # Markdown decision log, one entry per run (§6). Unset = off. Contains redacted customer text: keep it local.
    agent_decision_log_path: Path | None = None
    agent_confirmation_ttl_s: int = 15 * 60
    agent_run_stale_after_s: int = 240  # must exceed agent_run_timeout_s
    # Where the agent reaches the Tool APIs. Unset -> in-process ASGI transport (same HTTP
    # contract, auth, validation and audit, no network hop). Set it to split the agent and
    # tool tiers into separate deployments.
    tool_api_base_url: str | None = None
    tool_api_timeout_s: float = 10.0
    tool_api_max_retries: int = 2
    tool_circuit_failure_threshold: int = 5
    tool_circuit_recovery_s: float = 20.0

    # --- policy (must match the KB; tests assert parity with _KB front-matter) ------------
    refund_window_days: int = 30
    agent_approval_limit_cents: int = 10_000
    # RET-008: purchases Oct 1 - Dec 31 returnable until Jan 31. Season dates are policy configuration.
    holiday_return_extension: bool = True
    idempotency_ttl_hours: int = 24

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _legacy_provider(cls, v: object) -> object:
        return "gateway" if v in ("anthropic", "openai") else v  # pre-gateway .env files

    @field_validator("llm_models", mode="before")
    @classmethod
    def _split_models(cls, v: object) -> object:
        return [m.strip() for m in v.split(",") if m.strip()] if isinstance(v, str) else v

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.environment == "production":
            if self.jwt_secret.get_secret_value() == _DEV_JWT_SECRET:
                raise ValueError("JWT_SECRET must be set in production")
            if self.auth_dev_staff_login:
                raise ValueError("AUTH_DEV_STAFF_LOGIN must be false in production")
        if self.agent_run_stale_after_s <= self.agent_run_timeout_s:
            raise ValueError("AGENT_RUN_STALE_AFTER_S must exceed AGENT_RUN_TIMEOUT_S")
        if not 1 <= self.agent_history_verbatim_turns < self.agent_history_turn_limit:
            raise ValueError("AGENT_HISTORY_VERBATIM_TURNS must be at least 1 and below AGENT_HISTORY_TURN_LIMIT")
        if not 0 < self.agent_tool_budget_share <= 1:
            raise ValueError("AGENT_TOOL_BUDGET_SHARE must be in (0, 1]")
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return self

    @property
    def is_dev(self) -> bool:
        return self.environment in ("development", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
