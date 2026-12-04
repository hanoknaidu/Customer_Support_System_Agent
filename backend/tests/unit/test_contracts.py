"""Contract tests: KB <-> config parity, KB retrieval quality, tool registry <-> API routes and provider limits."""

from __future__ import annotations

import json
import re

import pytest
import yaml

from app.harness.actions import ACTION_HTTP
from app.harness.rag.knowledge_base import KnowledgeBase
from app.harness.tools.registry import TOOLS, tool_definitions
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


def test_placeholders_are_filled_and_eval_file_is_not_indexed():
    from app.main import _placeholders

    kb = KnowledgeBase(ROOT / "_KB", _placeholders(make_settings())).load()
    assert not [a.policy_id for a in kb.articles.values() if "{{" in a.body]  # every placeholder has a setting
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
    """Strict mode on Anthropic and OpenAI: no oneOf/not, no length/number constraints, every object
    closed with all properties required."""
    forbidden = {"minimum", "maximum", "minLength", "maxLength", "pattern", "$ref", "$defs", "default", "oneOf",
                 "not", "allOf"}
    for tool in tool_definitions():
        assert tool["description"] and set(tool) == {"name", "description", "input_schema"}
        assert tool["input_schema"]["type"] == "object" and "anyOf" not in tool["input_schema"]  # no root union
        for path, node in _walk(tool["input_schema"]):
            assert not forbidden & set(node), (tool["name"], path)
            if node.get("type") == "object":
                assert node["additionalProperties"] is False, (tool["name"], path)
                assert sorted(node["required"]) == sorted(node.get("properties", {})), (tool["name"], path)


def _unions(node) -> int:
    if isinstance(node, dict):
        return ("anyOf" in node or isinstance(node.get("type"), list)) + sum(_unions(v) for v in node.values())
    return sum(_unions(v) for v in node) if isinstance(node, list) else 0


def test_catalog_respects_documented_claude_strict_limits():
    """Anthropic: at most 20 strict tools, 16 union-typed (nullable) parameters and 24 optional
    parameters per request (docs/AGENT_DESIGN.md §1.1). The old 28-tool catalog broke the first."""
    tools = tool_definitions()
    assert len(tools) == 13 <= 20
    assert _unions([t["input_schema"] for t in tools]) <= 16
    optional = sum(len(set(n.get("properties", {})) - set(n.get("required", [])))
                   for t in tools for _, n in _walk(t["input_schema"]) if n.get("type") == "object")
    assert optional == 0 <= 24


def test_tool_list_is_deterministic_for_prompt_caching():
    assert tool_definitions() == tool_definitions()
    assert len({t.name for t in TOOLS}) == len(TOOLS)


def test_published_tool_inventory_matches_the_registry():
    """docs/AGENT_TOOL_INVENTORY.json is what every model call carries; regenerate it on change:
    python -c "import json; from app.harness.tools.registry import tool_definitions as t; print(json.dumps(t(), indent=2))"
    """
    published = json.loads((ROOT / "docs" / "AGENT_TOOL_INVENTORY.json").read_text())
    assert published == tool_definitions()


def test_every_tool_route_is_a_real_route_with_the_right_method():
    spec = create_app(make_settings()).openapi()  # the published contract
    routes = {(m.upper(), re.sub(r"{[^}]+}", "{}", path)) for path, ops in spec["paths"].items() for m in ops}
    for t in TOOLS:
        for method, path in t.routes:
            assert (method, re.sub(r"{[^}]+}", "{}", path)) in routes, (t.name, method, path)
    for path, _scope in ACTION_HTTP.values():
        assert ("POST", re.sub(r"{[^}]+}", "{}", path)) in routes, path


def test_plans_only_call_declared_routes():
    from app.harness.tools import registry as R

    samples = {
        "find_orders": [R.FindOrdersArgs(status="delivered", placed_from="2026-11-01")],
        "get_order": [R.GetOrderArgs(order_number="ORD-100001", include=["tracking", "after_sales", "payment",
                                                                          "invoice"])],
        "check_eligibility": [R.CheckEligibilityArgs(order_number="ORD-100001", action=a, reason="change_of_mind")
                              for a in ("refund", "return", "cancel", "delay_credit")],
        "create_ticket": [R.CreateTicketArgs(category="damaged", subject="Broken", description="It broke",
                                             claim_type="damaged")],
        "escalate_to_human": [R.EscalateArgs(reason="legal threat (ESC-004)", summary="Customer threatens to sue.", category="other")],
        "get_account": [R.NoArgs()],
        "get_tickets": [R.GetTicketsArgs(), R.GetTicketsArgs(ticket_number="TKT-1001")],
        "search_products": [R.SearchProductsArgs(query="lamp"), R.SearchProductsArgs(sku="LAMP-1")],
        "search_policies": [R.SearchPoliciesArgs(query="refund window"),
                            R.SearchPoliciesArgs(query="refund rule", policy_id="REF-001")],
    }
    for name, arg_list in samples.items():
        spec = R.TOOLS_BY_NAME[name]
        for args in arg_list:
            for call in spec.plan(args.model_dump()):
                assert (call.method, call.path) in spec.routes, (name, call)


def test_audited_reads_are_opt_in():
    from app.harness.tools.registry import TOOLS_BY_NAME, GetOrderArgs

    paths = {c.path for c in TOOLS_BY_NAME["get_order"].plan(GetOrderArgs(order_number="ORD-1001").model_dump())}
    assert not any(p.endswith(("/payment", "/invoice")) for p in paths)


def test_eligibility_requires_a_reason_for_refund_and_return():
    from pydantic import ValidationError

    from app.harness.tools.registry import CheckEligibilityArgs

    with pytest.raises(ValidationError):
        CheckEligibilityArgs(order_number="ORD-100001", action="refund")
    assert CheckEligibilityArgs(order_number="ORD-100001", action="cancel").reason == "not_applicable"


def test_proposals_have_no_direct_http_route():
    """The model can't reach a write endpoint directly: writes only run from the confirmation path."""
    assert all(not t.routes and t.plan is None for t in TOOLS if t.kind == "proposal")
    assert all(m == "GET" for t in TOOLS if t.kind in ("read", "retrieval") for m, _ in t.routes)
