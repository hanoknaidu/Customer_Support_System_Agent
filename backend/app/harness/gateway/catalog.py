"""The model catalog: every model the gateway may route to.

A model runs only if it is (1) in this catalog, (2) listed in ``LLM_MODELS`` and (3) its provider
has an API key. Entry rule (docs/AGENT_DESIGN.md §4): at least a 256K context window, so the
system prompt stays under 0.5% of the window on every model, and parallel tool calling.

Context windows and prices were read from the providers' model pages on 2026-11-25. Recheck them
before changing the default.
"""

from __future__ import annotations

from app.harness.gateway.base import ModelSpec

MIN_CONTEXT_WINDOW = 256_000

CATALOG: tuple[ModelSpec, ...] = (
    ModelSpec("claude-sonnet-5-5", "anthropic", "Claude Sonnet 5.5", 1_000_000, 128_000, 2.0, 10.0),
    ModelSpec("claude-opus-5-5", "anthropic", "Claude Opus 5.5", 1_000_000, 128_000, 4.0, 20.0),
    ModelSpec("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5", 1_000_000, 128_000, 0.10, 0.50),
    ModelSpec("gpt-6.2-sol", "openai", "GPT-6.2 Sol", 1_050_000, 128_000, 2.0, 10.0),
    ModelSpec("gpt-6-luna", "openai", "GPT-6 Luna", 1_050_000, 128_000, 0.10, 0.50),
)

CATALOG_BY_ID: dict[str, ModelSpec] = {m.id: m for m in CATALOG}
