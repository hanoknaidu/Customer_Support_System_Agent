"""Contract tests: KB <-> config parity, KB retrieval quality, tool registry <-> API routes."""

from __future__ import annotations

import re

import pytest
import yaml

from app.agent.actions import ACTION_HTTP
from app.agent.tools.registry import TOOLS, anthropic_tools
from app.kb.knowledge_base import KnowledgeBase
from app.main import create_app
from tests.conftest import ROOT, make_settings

FRONT = re.compile(r"\A---\s*\n(.*?)\n---", re.S)


@pytest.fixture(scope="module")
def kb() -> KnowledgeBase:
    return KnowledgeBase(ROOT / "_KB", {"STORE_NAME": "ShopNest"}).load()


# ------------------------------------------------------------------------------ KB parity --


def test_every_kb_approval_limit_matches_configured_agent_limit():
    """If someone edits the $100 threshold in one place, this fails until both agree."""
    limit_usd = make_settings().agent_approval_limit_cents / 100
    declared = {}
    for path in (ROOT / "_KB").rglob("*.md"):
        m = FRONT.match(path.read_text())
        if m and (meta := yaml.safe_load(m.group(1)) or {}).get("approval_limit_usd") is not None:
            declared[path.name] = meta["approval_limit_usd"]
    assert declared, "expected KB articles to declare approval_limit_usd"
    assert {v for v in declared.values()} == {limit_usd}, declared


def test_refund_window_and_delay_tiers_match_kb(kb):
    s = make_settings()
    assert f"{s.refund_window_days} calendar days" in kb.get("REF-001").body
    delay = kb.get("DELAY-001").body
    assert "$5" in delay and "$15" in delay and "3–5 days" in delay


def test_placeholders_are_filled_and_eval_file_is_not_indexed(kb):
    assert all("{{STORE_NAME}}" not in a.body for a in kb.articles.values())
    assert "EVAL-001" not in kb.articles
    assert kb.get("LEGAL-001").agent_reference_only


@pytest.mark.parametrize(("query", "expected"), [
    ("What is your refund policy?", {"REF-001", "RET-001"}),
    ("Can I get a refund for my order?", {"REF-001"}),
    ("where is my order", {"SHIP-004", "ORD-005"}),
    ("Why was my refund rejected?", {"REF-006", "REF-001", "REF-003"}),
    ("Can I return opened perfume?", {"PROD-001"}),
    ("I received the wrong item", {"DMG-002"}),
    ("my lamp arrived cracked", {"DMG-001"}),
    ("I filed a chargeback with my bank", {"PAY-004"}),
    ("please delete all my data", {"ACCT-003"}),
    ("how much credit if my order is 4 days late", {"DELAY-001"}),
    ("restocking fee on an opened laptop", {"RET-009"}),
    ("charged twice for one order", {"PAY-003"}),
])
def test_kb_retrieval_top3_contains_governing_policy(kb, query, expected):
    top = {h.article.policy_id for h in kb.search(query, top_k=3)}
    assert top & expected, (query, top)


# ------------------------------------------------------------------------------ tools ------


def _walk(node, path="$"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}[{i}]")


def test_tool_schemas_are_strict_compatible():
    forbidden = {"minimum", "maximum", "minLength", "maxLength", "pattern", "$ref", "$defs", "default"}
    for tool in anthropic_tools(strict=True):
        assert tool["strict"] is True and tool["description"]
        for path, node in _walk(tool["input_schema"]):
            assert not forbidden & set(node), (tool["name"], path)
            if node.get("type") == "object":
                assert node["additionalProperties"] is False, (tool["name"], path)
                assert sorted(node["required"]) == sorted(node.get("properties", {})), (tool["name"], path)


def test_tool_list_is_deterministic_for_prompt_caching():
    assert anthropic_tools(True) == anthropic_tools(True)
    assert len({t.name for t in TOOLS}) == len(TOOLS)


def test_every_tool_maps_to_a_real_route_with_the_right_method():
    spec = create_app(make_settings()).openapi()  # the published contract
    routes = {(m.upper(), re.sub(r"{[^}]+}", "{}", path)) for path, ops in spec["paths"].items() for m in ops}
    for t in TOOLS:
        if t.kind == "proposal":
            continue
        assert (t.method, re.sub(r"{[^}]+}", "{}", t.path)) in routes, t.name
    for path, _scope in ACTION_HTTP.values():
        assert ("POST", re.sub(r"{[^}]+}", "{}", path)) in routes, path


def test_proposals_have_no_direct_http_route():
    """The LLM can't reach a write endpoint directly: writes only run from the confirmation path."""
    assert all(t.path == "" for t in TOOLS if t.kind == "proposal")
    assert all(t.method == "GET" for t in TOOLS if t.kind == "read")
