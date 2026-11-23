"""Environment-based configuration (12-factor). Every knob is an env var; see `.env.example`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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

    # --- knowledge base ----------------------------------------------------------------------
    kb_path: Path = _REPO_ROOT / "_KB"
    kb_default_top_k: int = 5
    store_name: str = "ShopNest"
    support_email: str = "support@shopnest.example"
    support_phone: str = "1-800-555-0142"
    support_hours: str = "Mon-Fri 8am-8pm ET, Sat-Sun 9am-5pm ET"
    returns_portal_url: str = "https://shopnest.example/returns"
    website_url: str = "https://shopnest.example"
    support_sla: str = "24 hours"

    # --- LLM (Anthropic) -------------------------------------------------------------------
    llm_provider: Literal["anthropic", "disabled"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-opus-5-5"
    llm_classifier_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    llm_classifier_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    llm_max_tokens: int = 16_000
    llm_classifier_max_tokens: int = 2_048
    llm_timeout_s: float = 90.0
    llm_max_retries: int = 2
    # Server-side refusal fallback (beta). "default" routes by refusal category.
    llm_refusal_fallback: bool = True
    # Mid-conversation `role: "system"` messages carry per-run context without editing the
    # cached system prompt. Turn off for models that don't support them.
    llm_system_messages: bool = True
    llm_strict_tools: bool = True
    llm_circuit_failure_threshold: int = 5
    llm_circuit_recovery_s: float = 30.0

    # --- agent -------------------------------------------------------------------------------
    agent_max_tool_rounds: int = 8
    agent_max_tool_calls: int = 20
    agent_history_messages: int = 20
    agent_confirmation_ttl_s: int = 15 * 60
    agent_run_stale_after_s: int = 180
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

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.environment == "production":
            if self.jwt_secret.get_secret_value() == _DEV_JWT_SECRET:
                raise ValueError("JWT_SECRET must be set in production")
            if self.auth_dev_staff_login:
                raise ValueError("AUTH_DEV_STAFF_LOGIN must be false in production")
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return self

    @property
    def is_dev(self) -> bool:
        return self.environment in ("development", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
