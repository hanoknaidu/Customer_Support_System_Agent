"""Tool registry: the 13 tools the agent sees (12 API tools + 1 retrieval tool).

See docs/AGENT_DESIGN.md §6. Each tool is one flat, strict schema that works on every provider
(no ``oneOf``; nullable fields kept under Anthropic's 16-union limit). One tool may fan out to
several existing Tool APIs; no REST endpoint changed.

Kinds:
* ``read``            GET on Tool APIs. Safe, idempotent, retried on transient failure.
* ``retrieval``       ``search_policies``: hybrid vector + BM25 search over the policy KB.
* ``write_low_risk``  opens a ticket / escalation. No money moves; no confirmation needed.
* ``proposal``        refund, return, cancellation, credit. Runs the eligibility check and records a
                      *pending action*; nothing executes until the customer confirms
                      (``app/harness/actions.py``).

The model never passes a customer id: ``{me}`` in a path is bound to the authenticated customer.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain import enums as E

ToolKind = Literal["read", "retrieval", "write_low_risk", "proposal"]
_UNSUPPORTED_SCHEMA_KEYS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                            "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems",
                            "title", "default", "examples"}

ORDER_NO = r"^ORD-\d{4,12}$"
POLICY_ID = r"^[A-Z]{2,6}-\d{3}$"
Reason = Literal["change_of_mind", "wrong_size", "defective", "damaged", "wrong_item", "missing_item",
                 "not_as_described", "other"]
Category = Literal["refunds", "returns", "shipping", "delays", "damaged", "payments", "account", "warranty",
                   "promotions", "order_management", "other"]
KbCategory = Literal["any", "refunds", "returns", "damaged-or-wrong-items", "shipping-and-delivery",
                     "delays-and-compensation", "order-management", "payments-and-billing", "account-and-privacy",
                     "warranty", "product-specific-rules", "store-credit-and-promotions", "escalation",
                     "contact-and-hours"]


def _order() -> Any:
    return Field(description="Order number, e.g. ORD-100001.", pattern=ORDER_NO)


def _order_or_null() -> Any:
    return Field(default=None, description="Related order, or null.", pattern=ORDER_NO)


def _policy_or_null() -> Any:
    return Field(default=None, description="Governing policy id, or null.", pattern=POLICY_ID)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FindOrdersArgs(_Args):
    status: Literal["any", "pending", "processing", "shipped", "out_for_delivery", "delivered", "cancelled",
                    "returned", "exception"] = "any"
    placed_from: str | None = Field(default=None, description="YYYY-MM-DD or null.", pattern=r"^\d{4}-\d{2}-\d{2}$")
    placed_to: str | None = Field(default=None, description="YYYY-MM-DD or null.", pattern=r"^\d{4}-\d{2}-\d{2}$")
    page: int = Field(default=1, description="1 for the newest 10 orders.", ge=1, le=50)


class GetOrderArgs(_Args):
    order_number: str = _order()
    include: list[Literal["tracking", "after_sales", "payment", "invoice"]] = Field(
        default_factory=list, description="Extra sections; [] for none. payment and invoice are audited: "
                                          "request only when the customer asks about them.")


class CheckEligibilityArgs(_Args):
    order_number: str = _order()
    action: Literal["refund", "return", "cancel", "delay_credit"]
    reason: Literal["change_of_mind", "wrong_size", "defective", "damaged", "wrong_item", "missing_item",
                    "not_as_described", "other", "not_applicable"] = Field(
        default="not_applicable", description="Customer's reason. change_of_mind unless they report a fault; "
                                              "not_applicable for cancel and delay_credit.")

    @model_validator(mode="after")
    def _reason_needed(self) -> CheckEligibilityArgs:
        if self.action in ("refund", "return") and self.reason == "not_applicable":
            raise ValueError("reason is required for refund and return checks")
        return self


class ProposeRefundArgs(_Args):
    order_number: str = _order()
    reason: Reason


class ReturnLine(_Args):
    order_item_id: int = Field(description="order_item_id from get_order or check_eligibility.")
    quantity: int = Field(description="How many units to return.", ge=1, le=100)
    condition: Literal["new", "opened"] = Field(description="Item condition as stated by the customer.")


class ProposeReturnArgs(_Args):
    order_number: str = _order()
    reason: Reason
    resolution: Literal["refund", "exchange", "store_credit"]
    items: list[ReturnLine] = Field(default_factory=list, description="Lines to return; [] for every returnable line.")


class ProposeCancellationArgs(_Args):
    order_number: str = _order()
    reason: str = Field(description="Customer's reason.", min_length=3, max_length=300)
    delay_related: bool = Field(default=False, description="True if cancelling because the order is late.")


class OrderOnlyArgs(_Args):
    order_number: str = _order()


class CreateTicketArgs(_Args):
    category: Category
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(description="What happened and what the customer wants. No card data.",
                             min_length=3, max_length=2000)
    order_number: str | None = _order_or_null()
    claim_type: Literal["none", "damaged", "defective", "wrong_item", "missing_item", "missing_part"] = Field(
        default="none", description="Set for item claims; photos are then requested.")
    order_item_id: int | None = Field(default=None, description="Affected line from get_order, or null.")
    policy_id: str | None = _policy_or_null()


class EscalateArgs(_Args):
    reason: str = Field(description="Trigger, with its policy id.", min_length=3, max_length=500)
    summary: str = Field(description="Handoff: issue, checks made, outcome wanted.", min_length=3, max_length=2000)
    category: Category
    order_number: str | None = _order_or_null()
    priority: Literal["normal", "high", "urgent"] = Field(default="high",
                                                          description="urgent for safety, threats or fraud.")
    policy_id: str | None = _policy_or_null()


class NoArgs(_Args):
    pass


class GetTicketsArgs(_Args):
    ticket_number: str | None = Field(default=None, description="One ticket, e.g. TKT-1001; null lists all.",
                                      pattern=r"^TKT-\d{3,12}$")


class SearchProductsArgs(_Args):
    query: str | None = Field(default=None, description="Title, brand or SKU words, or null.", max_length=100)
    sku: str | None = Field(default=None, description="Exact SKU for full details, or null.",
                            pattern=r"^[A-Za-z0-9_-]{1,64}$")
    category: str | None = Field(default=None, description="Category slug, or null.", max_length=60)
    in_stock_only: bool = False


class SearchPoliciesArgs(_Args):
    query: str = Field(description="The policy question in natural language, restated so it stands alone.",
                       min_length=2, max_length=300)
    policy_id: str | None = Field(default=None, description="Set only to read one full article, e.g. REF-001; "
                                                            "otherwise null.", pattern=POLICY_ID)
    category: KbCategory = "any"


# ------------------------------------------------------------------------------ HTTP plans ---


@dataclass(frozen=True)
class HttpCall:
    """One Tool API request. ``section`` names it in a fan-out result ('' = the whole result)."""

    section: str
    method: str
    path: str
    query: dict[str, Any] = field(default_factory=dict)
    path_params: dict[str, Any] = field(default_factory=dict)
    body: dict[str, Any] | None = None


ME = "/api/v1/customers/{me}"
ORD = "/api/v1/orders/{order_number}"
TICKETS = "/api/v1/support-tickets"


def _o(a: dict) -> dict:
    return {"order_number": a["order_number"]}


def _plan_find_orders(a: dict) -> list[HttpCall]:
    q: dict[str, Any] = {"page": a["page"], "page_size": 10}
    if a["status"] != "any":
        q["status"] = a["status"]
    for k in ("placed_from", "placed_to"):
        if a.get(k):
            q[k] = a[k]
    return [HttpCall("", "GET", ME + "/orders", q)]


def _plan_get_order(a: dict) -> list[HttpCall]:
    p = _o(a)
    calls = [HttpCall("order", "GET", ORD, path_params=p), HttpCall("status", "GET", ORD + "/status", path_params=p)]
    inc = set(a["include"])
    if "tracking" in inc:
        calls += [HttpCall("tracking", "GET", ORD + "/tracking", path_params=p),
                  HttpCall("delivery_estimate", "GET", ORD + "/delivery-estimate", path_params=p)]
    if "after_sales" in inc:
        calls += [HttpCall("refunds", "GET", ORD + "/refunds", path_params=p),
                  HttpCall("returns", "GET", ORD + "/returns", path_params=p)]
    if "payment" in inc:
        calls.append(HttpCall("payment", "GET", ORD + "/payment", path_params=p))
    if "invoice" in inc:
        calls.append(HttpCall("invoice", "GET", ORD + "/invoice", path_params=p))
    return calls


def _plan_check_eligibility(a: dict) -> list[HttpCall]:
    p, action = _o(a), a["action"]
    if action == "refund":
        return [HttpCall("", "GET", ORD + "/refund-eligibility", {"reason": a["reason"]}, p)]
    if action == "return":
        return [HttpCall("", "GET", ORD + "/return-eligibility", {"reason": a["reason"]}, p)]
    if action == "cancel":
        return [HttpCall("", "GET", ORD + "/cancellation-eligibility", path_params=p)]
    return [HttpCall("", "GET", ORD + "/delivery-estimate", path_params=p)]


def _plan_create_ticket(a: dict) -> list[HttpCall]:
    body: dict[str, Any] = {"category": a["category"], "subject": a["subject"], "description": a["description"],
                            "order_number": a.get("order_number"), "policy_id": a.get("policy_id")}
    if a["claim_type"] != "none":
        body["claim"] = {"type": a["claim_type"], "order_item_id": a.get("order_item_id")}
    return [HttpCall("", "POST", TICKETS, body=body)]


def _plan_escalate(a: dict) -> list[HttpCall]:
    body = {"category": a["category"], "subject": f"Escalation: {a['reason'][:150]}", "description": a["summary"],
            "order_number": a.get("order_number"), "priority": a["priority"], "escalate": True,
            "escalation_reason": a["reason"], "policy_id": a.get("policy_id")}
    return [HttpCall("", "POST", TICKETS, body=body)]


def _plan_get_account(_: dict) -> list[HttpCall]:
    return [HttpCall("profile", "GET", ME), HttpCall("account", "GET", ME + "/account")]


def _plan_get_tickets(a: dict) -> list[HttpCall]:
    if a.get("ticket_number"):
        return [HttpCall("", "GET", TICKETS + "/{ticket_number}", path_params={"ticket_number": a["ticket_number"]})]
    return [HttpCall("", "GET", ME + "/tickets", {"page_size": 10, "sort": "-updated_at"})]


def _plan_search_products(a: dict) -> list[HttpCall]:
    if a.get("sku"):
        return [HttpCall("", "GET", "/api/v1/products/{sku}", path_params={"sku": a["sku"]})]
    q: dict[str, Any] = {"page_size": 10}
    if a.get("query"):
        q["q"] = a["query"]
    if a.get("category"):
        q["category"] = a["category"]
    if a.get("in_stock_only"):
        q["in_stock"] = True
    return [HttpCall("", "GET", "/api/v1/products", q)]


def _plan_search_policies(a: dict) -> list[HttpCall]:
    if a.get("policy_id"):
        return [HttpCall("", "GET", "/api/v1/kb/articles/{policy_id}", path_params={"policy_id": a["policy_id"]})]
    q: dict[str, Any] = {"q": a["query"]}  # result count: KB_DEFAULT_TOP_K on the Tool API
    if a["category"] != "any":
        q["category"] = a["category"]
    return [HttpCall("", "GET", "/api/v1/kb/search", q)]


# ---- response compaction (keep the context lean; never drop decision fields) -------------


def _compact_order(d: dict) -> dict:
    t = d.get("tracking")
    if isinstance(t, dict):
        for s in t.get("shipments", []):
            s["events"] = s.get("events", [])[:5]
    return d


def _compact_orders(d: dict) -> dict:
    return {"orders": d.get("items", []), "page": d.get("page"), "total": d.get("total"), "has_next": d.get("has_next")}


def _compact_eligibility(d: dict) -> dict:
    # delay_credit: the delivery estimate's delay_credit block is the decision; keep lateness context.
    if "delay_credit" in d and "verdict" not in d:
        return {**d["delay_credit"], "days_late": d.get("days_late"),
                "promised_delivery_date": d.get("promised_delivery_date")}
    return d


def _compact_products(d: dict) -> dict:
    for p in d.get("items", []) if isinstance(d.get("items"), list) else []:
        if len(p.get("description") or "") > 200:
            p["description"] = p["description"][:200] + "..."
    return d


def _compact_kb(d: dict) -> dict:
    for r in d.get("results", []):
        if len(r.get("text", "")) > 1500:
            r["text"] = r["text"][:1500] + " ..."
    return d


# ------------------------------------------------------------------------------ specs ------


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    kind: ToolKind
    routes: tuple[tuple[str, str], ...] = ()  # every (method, path) the plan may call - contract-tested
    plan: Callable[[dict], list[HttpCall]] | None = None
    action_type: E.ActionType | None = None
    compact: Callable[[Any], Any] | None = None

    @property
    def http(self) -> str:
        if not self.routes:
            return "agent-internal (eligibility check + pending action)"
        return ", ".join(f"{m} {p}" for m, p in self.routes)

    def input_schema(self) -> dict[str, Any]:
        return strict_schema(self.args_model)

    def definition(self) -> dict[str, Any]:
        """Canonical, provider-neutral definition; adapters wrap it for their API."""
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema()}


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema -> strict-tool schema accepted by Anthropic and OpenAI: every property
    required (optional ones nullable), ``additionalProperties: false`` everywhere, ``$ref`` inlined,
    unsupported keywords removed (Pydantic still validates them server-side)."""
    schema = copy.deepcopy(model.model_json_schema())
    defs = schema.pop("$defs", {})

    def fix(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return fix(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            node = {k: fix(v) for k, v in node.items() if k not in _UNSUPPORTED_SCHEMA_KEYS}
            if node.get("type") == "object" or "properties" in node:
                node["type"] = "object"
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
                node.setdefault("properties", {})
            return node
        if isinstance(node, list):
            return [fix(v) for v in node]
        return node

    return fix(schema)


def _r(*pairs: tuple[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(pairs)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("find_orders", "List the customer's orders, newest first. Use when the order number is not known.",
             FindOrdersArgs, "read", _r(("GET", ME + "/orders")), _plan_find_orders, compact=_compact_orders),
    ToolSpec("get_order",
             "Order details, status, next step and items (with order_item_id). Add sections: tracking (carrier, "
             "scans, split shipments, days late), after_sales (existing refunds and returns), payment (charges, "
             "declines, disputes), invoice.",
             GetOrderArgs, "read",
             _r(("GET", ORD), ("GET", ORD + "/status"), ("GET", ORD + "/tracking"), ("GET", ORD + "/delivery-estimate"),
                ("GET", ORD + "/refunds"), ("GET", ORD + "/returns"), ("GET", ORD + "/payment"),
                ("GET", ORD + "/invoice")),
             _plan_get_order, compact=_compact_order),
    ToolSpec("check_eligibility",
             "Authoritative, read-only decision on a refund, return, cancellation or delay credit: verdict, reasons, "
             "amounts, approvals needed, policy_ids. Call before discussing whether one is possible.",
             CheckEligibilityArgs, "read",
             _r(("GET", ORD + "/refund-eligibility"), ("GET", ORD + "/return-eligibility"),
                ("GET", ORD + "/cancellation-eligibility"), ("GET", ORD + "/delivery-estimate")),
             _plan_check_eligibility, compact=_compact_eligibility),
    ToolSpec("propose_refund",
             "Prepare a refund for the customer to confirm. Executes nothing. Only when they explicitly request a "
             "refund.", ProposeRefundArgs, "proposal", action_type=E.ActionType.REFUND),
    ToolSpec("propose_return",
             "Prepare a return for the customer to confirm. Executes nothing. Only when they explicitly request a "
             "return or exchange.", ProposeReturnArgs, "proposal", action_type=E.ActionType.RETURN),
    ToolSpec("propose_cancellation",
             "Prepare an order cancellation for the customer to confirm. Executes nothing. Only when they explicitly "
             "request it.", ProposeCancellationArgs, "proposal", action_type=E.ActionType.CANCELLATION),
    ToolSpec("propose_delay_credit",
             "Prepare a goodwill store credit for a late order, for the customer to confirm. Executes nothing.",
             OrderOnlyArgs, "proposal", action_type=E.ActionType.DELAY_CREDIT),
    ToolSpec("create_ticket",
             "Open a support ticket or an item claim (damaged, defective, wrong, missing). Moves no money. For urgent "
             "or mandatory handoff use escalate_to_human.",
             CreateTicketArgs, "write_low_risk", _r(("POST", TICKETS)), _plan_create_ticket),
    ToolSpec("escalate_to_human",
             "Hand the conversation to a human now, with a summary so the customer need not repeat anything.",
             EscalateArgs, "write_low_risk", _r(("POST", TICKETS)), _plan_escalate),
    ToolSpec("get_account",
             "Customer profile, loyalty tier, store credit, masked payment methods, order and open-ticket counts.",
             NoArgs, "read", _r(("GET", ME), ("GET", ME + "/account")), _plan_get_account),
    ToolSpec("get_tickets", "The customer's support tickets, or one ticket with its messages.",
             GetTicketsArgs, "read", _r(("GET", ME + "/tickets"), ("GET", TICKETS + "/{ticket_number}")),
             _plan_get_tickets),
    ToolSpec("search_products",
             "Search the catalog, or get one product by SKU: price, stock, return rules, warranty.",
             SearchProductsArgs, "read", _r(("GET", "/api/v1/products"), ("GET", "/api/v1/products/{sku}")),
             _plan_search_products, compact=_compact_products),
    ToolSpec("search_policies",
             "Retrieve store policy passages with policy_id and score. Use for every policy question. Results marked "
             "agent_reference_only must not be quoted.",
             SearchPoliciesArgs, "retrieval", _r(("GET", "/api/v1/kb/search"), ("GET", "/api/v1/kb/articles/{policy_id}")),
             _plan_search_policies, compact=_compact_kb),
)

TOOLS_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}


def tool_definitions() -> list[dict[str, Any]]:
    """Deterministic order and content -> byte-stable prefix for prompt caching on every provider.
    docs/AGENT_TOOL_INVENTORY.json is this list (a test keeps them identical)."""
    return [t.definition() for t in TOOLS]
