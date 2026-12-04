"""System prompt budget and model catalog rules (docs/AGENT_DESIGN.md §4-§5)."""

from __future__ import annotations

from app.harness.gateway import CATALOG, MIN_CONTEXT_WINDOW
from app.harness.prompts import build_system_prompt
from app.harness.tools.registry import TOOLS_BY_NAME
from tests.conftest import make_settings

# Offline token estimate: 3,133 chars measured 696 tokens with OpenAI's o200k tokenizer (~4.5 chars/token).
# Dividing by 3 instead overestimates by ~50%, which covers Claude's newer tokenizer (~30% more tokens).
CHARS_PER_TOKEN_CONSERVATIVE = 3.0
HARD_CAP_TOKENS = 1_100


def _estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN_CONSERVATIVE) + 1


def test_system_prompt_is_under_half_a_percent_of_every_enabled_context_window():
    prompt = build_system_prompt(make_settings())
    tokens = _estimate_tokens(prompt)
    assert tokens <= HARD_CAP_TOKENS, tokens
    for m in CATALOG:
        assert tokens < 0.005 * m.context_window, (m.id, tokens)


def test_catalog_entry_rule():
    assert len({m.id for m in CATALOG}) == len(CATALOG)
    for m in CATALOG:
        assert m.context_window >= MIN_CONTEXT_WINDOW, m.id
        assert m.provider in ("anthropic", "openai")


def test_system_prompt_covers_the_required_sections_and_is_formal():
    prompt = build_system_prompt(make_settings())
    for heading in ("# Objective", "# Scope", "# Tone", "# Guidelines", "# Actions", "# Escalation", "# Security"):
        assert heading in prompt, heading
    assert "Formal" in prompt and "Out of scope" in prompt and "{" not in prompt  # placeholders filled
    assert "CUST" not in prompt  # nothing per-customer: the prompt is a stable cache prefix


def test_every_tool_named_in_the_prompt_exists():
    import re

    prompt = build_system_prompt(make_settings())
    named = set(re.findall(r"\b([a-z]+(?:_[a-z]+)+)\b", prompt))
    tools = {n for n in named if n.split("_")[0] in ("search", "find", "check", "create", "escalate", "get")}
    assert tools and tools <= set(TOOLS_BY_NAME), tools - set(TOOLS_BY_NAME)


def test_llm_models_accepts_a_comma_separated_env_value(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("LLM_MODELS", "claude-sonnet-5-5, gpt-6.2-sol")
    assert Settings(_env_file=None).llm_models == ["claude-sonnet-5-5", "gpt-6.2-sol"]
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")  # pre-gateway .env files keep working
    assert Settings(_env_file=None).llm_provider == "gateway"


def test_model_options_lists_keyless_models_as_unavailable_but_resolve_still_rejects_them():
    import pytest

    from app.harness.gateway import ModelNotAvailableError, ModelRouter

    router = ModelRouter(make_settings(), {"anthropic": True, "openai": False})
    options = {m.id: ok for m, ok in router.model_options()}
    assert options["claude-sonnet-5-5"] is True and options["gpt-6-luna"] is False
    assert [m.id for m in router.models()] == [m for m, ok in options.items() if ok]
    with pytest.raises(ModelNotAvailableError):
        router.resolve("gpt-6-luna")
