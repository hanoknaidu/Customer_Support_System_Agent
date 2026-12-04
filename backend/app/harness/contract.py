"""The API layer -> harness contract (docs/AGENT_HARNESS_PLAN.md §3).

:class:`AgentService` is the boundary: it verifies the customer, resolves the model, and loads the
conversation history from the database (never from the client, which could forge earlier turns),
then hands the harness one :class:`AgentInput`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.harness.context.history import ConversationHistory
from app.harness.gateway import ModelSpec


@dataclass(frozen=True)
class AgentInput:
    message: str  # the customer's question, as typed (the guard node sanitizes it)
    conversation_id: str  # = session_id
    model: ModelSpec  # the model the customer selected (or the default)
    customer_id: int  # from the verified JWT, never from the model
    history: ConversationHistory = field(default_factory=ConversationHistory)
