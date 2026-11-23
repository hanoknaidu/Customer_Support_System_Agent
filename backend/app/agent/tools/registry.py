"""Tool registry: the complete, typed catalog of capabilities exposed to the agent.

Three kinds of tool:
* ``read``            — GET on a Tool API. Safe, idempotent, retried on transient failure.
* ``write_low_risk``  — opens a support ticket / escalation. No money moves; no confirmation needed.
* ``proposal``        — a transactional action (refund, return, cancellation, credit). The agent
                        layer runs the eligibility check and records a *pending action*; nothing is
                        executed until the customer explicitly confirms (see ``app/agent/actions.py``).

The LLM never passes a customer id: ``{me}`` in a path is bound to the authenticated customer.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain import enums as E

ToolKind = Literal["read", "write_low_risk", "proposal"]
_UNSUPPORTED_SCHEMA_KEYS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                            "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems",
                            "title", "default", "examples"}

OrderNo = Field(description="Order number, e.g. ORD-100001. Use list_customer_orders if unknown.",
                pattern=r"^ORD-\d{4,12}$")
RefundReasonEnum = Literal["change_of_mind", "wrong_size", "defective", "damaged", "wrong_item", "missing_item",
                           "not_as_described", "other"]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class OrderArgs(_Args):
    order_number: str = OrderNo


class OrderReasonArgs(_Args):
    order_number: str = OrderNo
    reason: RefundReasonEnum = Field(description="The customer's reason. Use change_of_mind unless they say it "
                                                 "arrived damaged/defective/wrong/missing.")


class KbSearchArgs(_Args):
    query: str = Field(description="Natural-language search over store policies, e.g. 'refund window 30 days'.",
                       min_length=2, max_length=300)
    category: Literal["refunds", "returns", "damaged-or-wrong-items", "shipping-and-delivery",
                      "delays-and-compensation", "order-management", "payments-and-billing", "account-and-privacy",
                      "warranty", "product-specific-rules", "store-credit-and-promotions", "escalation",
                      "contact-and-hours"] | None = Field(default=None, description="Optional category filter.")


class PolicyArgs(_Args):
    policy_id: str = Field(description="Policy id such as REF-001 or DMG-002.", pattern=r"^[A-Z]{2,6}-\d{3}$")


class ListOrdersArgs(_Args):
    status: Literal["pending", "processing", "shipped", "out_for_delivery", "delivered", "cancelled", "returned",
                    "exception"] | None = Field(default=None, description="Optional status filter.")
    page: int | None = Field(default=None, description="Page number (10 orders per page, newest first).", ge=1, le=50)


class ProductSearchArgs(_Args):
    query: str | None = Field(default=None, description="Words to match in product title, brand or SKU.", max_length=100)
    category: str | None = Field(default=None, description="Category slug, e.g. laptops, fragrances, furniture.", max_length=60)


class ProductArgs(_Args):
    sku: str = Field(description="Product SKU, e.g. LAPTOP-14.", max_length=64)


class TicketArgs(_Args):
    category: Literal["refunds", "returns", "shipping", "delays", "damaged", "payments", "account", "warranty",
                      "promotions", "order_management", "other"]
    subject: str = Field(description="Short subject line.", min_length=3, max_length=200)
    description: str = Field(description="What happened and what the customer wants, in their words (no card data).",
                             min_length=3, max_length=2000)
    order_number: str | None = Field(default=None, description="Related order, if any.", pattern=r"^ORD-\d{4,12}$")
    claim_type: Literal["damaged", "defective", "wrong_item", "missing_item", "missing_part"] | None = Field(
        default=None, description="Set to open a damaged/wrong/missing claim (photos are then requested, DMG-005).")
    order_item_id: int | None = Field(default=None, description="The affected order line (from get_order_items), for claims.")
    policy_id: str | None = Field(default=None, description="Governing policy id, e.g. DMG-002.", pattern=r"^[A-Z]{2,6}-\d{3}$")


class EscalateArgs(_Args):
    reason: str = Field(description="Why a human is needed, citing the trigger (e.g. 'legal threat (ESC-004)').",
                        min_length=3, max_length=500)
    summary: str = Field(description="ESC-002 handoff: issue, what was checked, what the customer wants.",
                         min_length=3, max_length=2000)
    category: Literal["refunds", "returns", "shipping", "delays", "damaged", "payments", "account", "warranty",
                      "promotions", "order_management", "other"]
    order_number: str | None = Field(default=None, description="Related order, if any.", pattern=r"^ORD-\d{4,12}$")
    priority: Literal["normal", "high", "urgent"] | None = Field(default=None, description="urgent for safety/legal/fraud.")
    policy_id: str | None = Field(default=None, description="Escalation policy id, e.g. ESC-004.", pattern=r"^[A-Z]{2,6}-\d{3}$")


class ProposeRefundArgs(_Args):
    order_number: str = OrderNo
    reason: RefundReasonEnum = Field(description="Why the customer wants the refund.")


class ReturnLine(_Args):
    order_item_id: int = Field(description="order_item_id from get_order_items / check_return_eligibility.")
    quantity: int = Field(description="How many units to return.", ge=1, le=100)
    condition: Literal["new", "opened"] = Field(description="Item condition as stated by the customer.")


class ProposeReturnArgs(_Args):
    order_number: str = OrderNo
    reason: RefundReasonEnum
    resolution: Literal["refund", "exchange", "store_credit"] = Field(description="What the customer wants.")
    items: list[ReturnLine] | None = Field(default=None, description="Specific lines; null returns every returnable line.")


class ProposeCancelArgs(_Args):
    order_number: str = OrderNo
    reason: str = Field(description="Customer's reason for cancelling.", min_length=3, max_length=300)
    delay_related: bool = Field(description="True if they cancel because the order is late (DELAY-003).")


# ------------------------------------------------------------------------------ specs ------


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    kind: ToolKind
    method: str = "GET"
    path: str = ""
    query: dict[str, str] = field(default_factory=dict)  # arg name -> query param name
    action_type: E.ActionType | None = None
    compact: Callable[[Any], Any] | None = None

    @property
    def http(self) -> str:
        return f"{self.method} {self.path}" if self.path else "agent-internal (eligibility check + pending action)"

    def input_schema(self) -> dict[str, Any]:
        return strict_schema(self.args_model)

    def to_anthropic(self, strict: bool) -> dict[str, Any]:
        tool = {"name": self.name, "description": self.description, "input_schema": self.input_schema()}
        if strict:
            tool["strict"] = True
        return tool


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema -> strict-tool-compatible schema: every property required (optional ones
    nullable), ``additionalProperties: false`` everywhere, unsupported keywords removed (Pydantic
    still validates them client-side)."""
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
            return node
        if isinstance(node, list):
            return [fix(v) for v in node]
        return node

    return fix(schema)


# ---- response compaction (keep the context window lean; never drop decision fields) ------
def _tracking(d: dict) -> dict:
    for s in d.get("shipments", []):
        s["events"] = s.get("events", [])[:5]
    return d


def _kb(d: dict) -> dict:
    for r in d.get("results", []):
        if len(r.get("text", "")) > 1500:
            r["text"] = r["text"][:1500] + " ..."
    return d


def _orders(d: dict) -> dict:
    return {"orders": d.get("items", []), "page": d.get("page"), "total": d.get("total"), "has_next": d.get("has_next")}


ME = "/api/v1/customers/{me}"
ORD = "/api/v1/orders/{order_number}"

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("search_knowledge_base",
             "Search the store policy knowledge base (refunds, returns, shipping, delays, damaged items, payments, "
             "privacy, warranty, escalation). Call this for ANY policy question and before explaining a decision, "
             "so the answer cites the governing policy_id. Results marked agent_reference_only must not be quoted.",
             KbSearchArgs, "read", "GET", "/api/v1/kb/search", {"query": "q", "category": "category"}, compact=_kb),
    ToolSpec("get_policy_article", "Fetch one full policy article by policy_id when a search snippet is not enough.",
             PolicyArgs, "read", "GET", "/api/v1/kb/articles/{policy_id}"),
    ToolSpec("get_customer_profile", "Get the authenticated customer's profile (name, loyalty tier, account status).",
             NoArgs, "read", "GET", ME),
    ToolSpec("get_account_summary",
             "Get account details: store-credit balance, saved payment methods (masked), order and open-ticket counts. "
             "Call for store credit, payment-method or account questions.", NoArgs, "read", "GET", ME + "/account"),
    ToolSpec("get_customer_addresses", "List the customer's saved addresses. Only when they ask about addresses.",
             NoArgs, "read", "GET", ME + "/addresses"),
    ToolSpec("list_customer_orders",
             "List the customer's orders, newest first. Call this first whenever the customer refers to an order "
             "without giving its number ('my latest order', 'my laptop order').",
             ListOrdersArgs, "read", "GET", ME + "/orders", {"status": "status", "page": "page"}, compact=_orders),
    ToolSpec("get_order_details", "Full order details: items, amounts, order value, shipments, refund count, disputes.",
             OrderArgs, "read", "GET", ORD),
    ToolSpec("get_order_status", "Current order status with its meaning and next step (ORD-005).",
             OrderArgs, "read", "GET", ORD + "/status"),
    ToolSpec("get_order_tracking",
             "Shipment tracking: carrier, tracking link, scan history, split shipments, days late. Call for "
             "'where is my order', delivery problems, missing items (split shipment check) and lost packages.",
             OrderArgs, "read", "GET", ORD + "/tracking", compact=_tracking),
    ToolSpec("get_order_items", "Order lines with order_item_id, SKU, price and return policy class.",
             OrderArgs, "read", "GET", ORD + "/items"),
    ToolSpec("get_order_payment",
             "Payment events (authorizations, captures, refunds, declines), masked payment method and disputes. "
             "Call for billing, double-charge, declined payment and chargeback questions.",
             OrderArgs, "read", "GET", ORD + "/payment"),
    ToolSpec("get_order_history", "Order status history timeline.", OrderArgs, "read", "GET", ORD + "/history"),
    ToolSpec("get_order_invoice", "Invoice/receipt for an order (PAY-006).", OrderArgs, "read", "GET", ORD + "/invoice"),
    ToolSpec("get_delivery_estimate",
             "Promised vs carrier delivery dates, days late, and delay goodwill credit eligibility (DELAY-001). "
             "Call when the customer says an order is late or asks for compensation.",
             OrderArgs, "read", "GET", ORD + "/delivery-estimate"),
    ToolSpec("check_refund_eligibility",
             "Authoritative refund decision for an order: verdict, reasons, policy_ids, estimated refund, whether "
             "a return or photos are required and whether human approval is needed. Always call before discussing "
             "whether a refund is possible. Read-only: it never issues a refund.",
             OrderReasonArgs, "read", "GET", ORD + "/refund-eligibility", {"reason": "reason"}),
    ToolSpec("check_return_eligibility",
             "Per-item return eligibility, conditions, restocking fees and who pays return shipping. Read-only.",
             OrderReasonArgs, "read", "GET", ORD + "/return-eligibility", {"reason": "reason"}),
    ToolSpec("check_cancellation_eligibility",
             "Whether an order can still be cancelled and how payment would be handled. Read-only.",
             OrderArgs, "read", "GET", ORD + "/cancellation-eligibility"),
    ToolSpec("get_order_refunds", "Existing refunds on an order (status, amount, posting time). Call for "
             "'where is my refund' and 'why was my refund rejected'.", OrderArgs, "read", "GET", ORD + "/refunds"),
    ToolSpec("get_order_returns", "Existing returns (RMAs) on an order and their status.",
             OrderArgs, "read", "GET", ORD + "/returns"),
    ToolSpec("search_products", "Search the product catalog (title, brand, SKU, category) for product questions.",
             ProductSearchArgs, "read", "GET", "/api/v1/products", {"query": "q", "category": "category"}),
    ToolSpec("get_product", "Product details by SKU: price, stock, return rules, warranty.",
             ProductArgs, "read", "GET", "/api/v1/products/{sku}"),
    ToolSpec("list_support_tickets", "The customer's support tickets and their status.",
             NoArgs, "read", "GET", ME + "/tickets"),
    ToolSpec("create_support_ticket",
             "Open a support ticket. Use for wrong/damaged/missing items (set claim_type so photos are requested), "
             "warranty claims and anything needing follow-up. Does not move money.",
             TicketArgs, "write_low_risk", "POST", "/api/v1/support-tickets"),
    ToolSpec("escalate_to_human",
             "Hand the conversation to a human with an ESC-002 summary. REQUIRED for: order value over $100 needing "
             "approval, legal threats, safety/injury, abuse that continues, fraud or account takeover, privacy "
             "requests, open chargebacks, tool failures that block an answer, third contact on the same issue, "
             "or when the customer asks for a human.",
             EscalateArgs, "write_low_risk", "POST", "/api/v1/support-tickets"),
    ToolSpec("propose_refund",
             "Prepare a refund for the customer to confirm. Runs the eligibility check; if eligible it records a "
             "pending action and returns a summary to present. It does NOT issue anything - only call it when the "
             "customer explicitly asks for a refund, then ask them to confirm.",
             ProposeRefundArgs, "proposal", action_type=E.ActionType.REFUND),
    ToolSpec("propose_return",
             "Prepare a return (RMA) for the customer to confirm. Only when they explicitly ask to return items.",
             ProposeReturnArgs, "proposal", action_type=E.ActionType.RETURN),
    ToolSpec("propose_order_cancellation",
             "Prepare an order cancellation for the customer to confirm. Only when they explicitly ask to cancel.",
             ProposeCancelArgs, "proposal", action_type=E.ActionType.CANCELLATION),
    ToolSpec("propose_delay_credit",
             "Prepare the DELAY-001 goodwill store credit for a late order, for the customer to confirm.",
             OrderArgs, "proposal", action_type=E.ActionType.DELAY_CREDIT),
)

TOOLS_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}


def anthropic_tools(strict: bool) -> list[dict[str, Any]]:
    """Deterministic order and content -> byte-stable prefix for prompt caching."""
    return [t.to_anthropic(strict) for t in TOOLS]
