"""Heuristic intent labels for the example questions. The label names the run in the trace and
decision log; it does not steer the agent."""

import pytest

from app.harness.intent import Intent, heuristic_intent

CASES = [
    ("What is your refund policy?", Intent.REFUND_INQUIRY, False),
    ("How long do I have to return something?", Intent.RETURN_INQUIRY, False),
    ("Who pays for return shipping?", Intent.RETURN_INQUIRY, False),
    ("I'm having second thoughts about something I bought — can I send it back?", Intent.RETURN_REQUEST, True),
    ("What's the weather in Chicago?", Intent.OTHER, False),
    ("What orders do I have?", Intent.ORDER_STATUS, False),
    ("Where is ORD-100001?", Intent.ORDER_TRACKING, False),
    ("How much store credit do I have?", Intent.ACCOUNT, False),
    ("Cancel ORD-100001", Intent.CANCELLATION, True),
    ("Please refund ORD-100001", Intent.REFUND_REQUEST, True),
    ("Show me order ORD-100002", Intent.ORDER_STATUS, False),
]


@pytest.mark.parametrize(("message", "intent", "action"), CASES)
def test_example_questions(message: str, intent: Intent, action: bool) -> None:
    r = heuristic_intent(message)
    assert (r.intent, r.requests_action) == (intent, action)


def test_order_numbers_extracted() -> None:
    assert heuristic_intent("Show me order ORD-100002").order_numbers == ["ORD-100002"]
