"""Intent labelling for analytics: a deterministic keyword heuristic, no model call.

The label is recorded on the run (``agent_runs.intent``) to measure the intent mix. It is not sent
to the model and never selects tools: the ReAct loop decides. The earlier LLM classifier was
removed because it always called one fixed model, ignoring the user's model choice, and cost an
extra call per message (docs/AGENT_DESIGN.md §10, decision 7).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_ORDER_NO = re.compile(r"\bORD-?\s?(\d{4,12})\b", re.IGNORECASE)


class Intent(StrEnum):
    ORDER_STATUS = "order_status"
    ORDER_TRACKING = "order_tracking"
    DELIVERY_PROBLEM = "delivery_problem"
    DELAY_COMPENSATION = "delay_compensation"
    REFUND_INQUIRY = "refund_inquiry"
    REFUND_REQUEST = "refund_request"
    REFUND_STATUS = "refund_status"
    RETURN_INQUIRY = "return_inquiry"
    RETURN_REQUEST = "return_request"
    CANCELLATION = "cancellation"
    MODIFY_ORDER = "modify_order"
    DAMAGED_OR_DEFECTIVE = "damaged_or_defective"
    WRONG_ITEM = "wrong_item"
    MISSING_ITEM = "missing_item"
    BILLING_PAYMENT = "billing_payment"
    POLICY_QUESTION = "policy_question"
    PRODUCT_QUESTION = "product_question"
    ACCOUNT = "account"
    PRIVACY_REQUEST = "privacy_request"
    WARRANTY = "warranty"
    PROMOTIONS = "promotions"
    ESCALATION_REQUEST = "escalation_request"
    COMPLAINT = "complaint"
    GREETING = "greeting"
    OTHER = "other"


@dataclass
class IntentResult:
    intent: Intent
    confidence: float
    source: str
    order_numbers: list[str] = field(default_factory=list)
    requests_action: bool = False
    sentiment: str = "neutral"

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.intent.value, "confidence": round(self.confidence, 3), "source": self.source,
                "order_numbers": self.order_numbers, "requests_action": self.requests_action,
                "sentiment": self.sentiment}


def extract_order_numbers(text: str) -> list[str]:
    return list(dict.fromkeys(f"ORD-{m}" for m in _ORDER_NO.findall(text)))


_RULES: list[tuple[Intent, re.Pattern[str], bool]] = [
    (Intent.PRIVACY_REQUEST, re.compile(r"delete (?:all )?my (?:data|account)|ccpa|gdpr|my data", re.I), False),
    (Intent.ESCALATION_REQUEST, re.compile(r"human|real person|manager|supervisor|representative", re.I), False),
    (Intent.WRONG_ITEM, re.compile(r"wrong item|not what i ordered|different item|incorrect item", re.I), False),
    (Intent.MISSING_ITEM, re.compile(r"missing (?:item|part|piece)|only (?:got|received) (?:one|part)", re.I), False),
    (Intent.DAMAGED_OR_DEFECTIVE, re.compile(r"broken|damaged|cracked|defective|doesn'?t work|not working|dead on arrival", re.I), False),
    (Intent.DELIVERY_PROBLEM, re.compile(r"(?:says|marked|shows) delivered|never (?:arrived|received|got)|lost|stolen", re.I), False),
    (Intent.CANCELLATION, re.compile(r"\bcancel", re.I), True),
    (Intent.REFUND_STATUS, re.compile(r"(?:where|status of|haven'?t (?:got|received)) (?:is )?my refund|refund (?:rejected|denied|declined)", re.I), False),
    (Intent.REFUND_REQUEST, re.compile(r"(?:i want|i'?d like|give me|process|issue) (?:a |my )?refund|refund me|^\s*(?:please )?refund\b", re.I), True),
    (Intent.REFUND_INQUIRY, re.compile(r"refund", re.I), False),
    (Intent.RETURN_REQUEST, re.compile(r"(?:i want|i'?d like) to return|start a return|send (?:it|this) back", re.I), True),
    (Intent.RETURN_INQUIRY, re.compile(r"\breturn", re.I), False),
    (Intent.DELAY_COMPENSATION, re.compile(r"\blate\b|delay|compensat", re.I), False),
    (Intent.ORDER_TRACKING, re.compile(r"where is|track|when will .* (?:arrive|come)|delivery date", re.I), False),
    (Intent.ORDER_STATUS, re.compile(r"status|my orders?|orders? do i have|show (?:me )?(?:my )?orders?", re.I), False),
    (Intent.BILLING_PAYMENT, re.compile(r"charge|charged|payment|declined|invoice|receipt|billing|chargeback", re.I), False),
    (Intent.WARRANTY, re.compile(r"warranty|stopped working", re.I), False),
    (Intent.PROMOTIONS, re.compile(r"promo|coupon|discount|gift card|price (?:drop|match|adjust)", re.I), False),
    (Intent.PRODUCT_QUESTION, re.compile(r"products?|sell|in stock|catalog", re.I), False),
    (Intent.ACCOUNT, re.compile(r"account|password|store credit|address", re.I), False),
    (Intent.POLICY_QUESTION, re.compile(r"policy|policies|how long|how many days", re.I), False),
    (Intent.GREETING, re.compile(r"^\s*(?:hi|hello|hey|thanks|thank you|good (?:morning|afternoon|evening))\b", re.I), False),
]


def heuristic_intent(message: str) -> IntentResult:
    for intent, rx, action in _RULES:
        if rx.search(message):
            return IntentResult(intent, 0.5, "heuristic", extract_order_numbers(message), requests_action=action)
    return IntentResult(Intent.OTHER, 0.3, "heuristic", extract_order_numbers(message))
