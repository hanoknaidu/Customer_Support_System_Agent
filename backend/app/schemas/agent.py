"""Agentic API schemas: chat, confirmations, sessions, runs, steps, tool invocations, health."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.common import ApiModel, CustomerRef, SessionId


class ChatRequest(ApiModel):
    customer_id: CustomerRef = Field(description="Must match the authenticated customer (or 'me')")
    session_id: SessionId | None = Field(default=None, description="Omit to start a new session")
    message: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{2,64}$",
                              description="Catalog model id from GET /agent/models. Omit for the default model.")

    model_config = {"json_schema_extra": {"examples": [
        {"customer_id": "CUST1001", "session_id": "SESSION1001", "message": "Where is my latest order?",
         "model": "claude-sonnet-5-5"}]}}


class IntentOut(ApiModel):
    name: str
    confidence: float
    source: Literal["llm", "heuristic"]
    order_numbers: list[str] = []


class ToolUseSummary(ApiModel):
    name: str
    outcome: str
    latency_ms: int | None


class ConfirmationRequest(ApiModel):
    action_id: uuid.UUID
    action_type: str
    order_number: str
    summary: str
    preview: dict[str, Any]
    expires_at: datetime
    confirm_url: str
    decline_url: str


class EscalationOut(ApiModel):
    ticket_number: str
    reason: str


class Citation(ApiModel):
    policy_id: str
    title: str | None = None


class UsageOut(ApiModel):
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = Field(default=None, description="Estimated from catalog list prices")


class ChatResponse(ApiModel):
    run_id: uuid.UUID
    session_id: str
    status: str
    reply: str
    intent: IntentOut | None
    requires_confirmation: ConfirmationRequest | None = None
    escalation: EscalationOut | None = None
    tools_used: list[ToolUseSummary] = []
    citations: list[Citation] = []
    usage: UsageOut = UsageOut()
    model: str | None = Field(default=None, description="The model that ran (null for confirm/decline)")
    iterations: int = Field(default=0, description="Model calls in the ReAct loop (max AGENT_MAX_ITERATIONS)")
    stop_reason: str | None = Field(default=None, description="completed | max_iterations | timeout | "
                                    "model_unavailable | refused | invalid_response")
    latency_ms: int


class ActionDecisionIn(ApiModel):
    note: str | None = Field(default=None, max_length=300)


# ------------------------------------------------------------------------------ conversations


class ConversationCreate(ApiModel):
    session_id: SessionId | None = Field(
        default=None, description="Client-generated conversation id (e.g. a UUID). Omit to have one assigned. "
                                  "Re-sending the id of an open conversation you own returns it unchanged.")


class ConversationOut(ApiModel):
    """One sidebar entry. ``session_id`` is the conversation id."""

    session_id: str
    title: str = Field(description="Derived from the first question; 'New conversation' until there is one")
    status: Literal["active", "closed"]
    message_count: int
    busy: bool = Field(description="A reply is being generated right now")
    created_at: datetime
    last_activity_at: datetime


class StreamAccepted(ApiModel):
    """``event: accepted``: the turn passed validation and the agent run is starting."""

    session_id: str | None = Field(description="null when the server will assign a new conversation id")
    model: str | None


class StreamMessage(ChatResponse):
    """``event: message``: the assistant's reply, with the stored ids of both messages of the turn."""

    message_id: uuid.UUID | None = Field(description="Stored id of the assistant message")
    user_message_id: uuid.UUID | None = Field(description="Stored id of the customer's message")


class StreamError(ApiModel):
    """``event: error``: the turn failed after the stream opened. Same code/message as the JSON envelope."""

    status: int
    code: str
    message: str
    request_id: str | None = None


# ------------------------------------------------------------------------------ observability


class SessionOut(ApiModel):
    session_id: str
    title: str = Field(description="Derived from the first question")
    customer_id: str
    status: str
    channel: str
    message_count: int
    run_count: int
    last_intent: str | None
    active_run_id: uuid.UUID | None
    pending_actions: int
    created_at: datetime
    last_activity_at: datetime


class MessageOut(ApiModel):
    message_id: uuid.UUID
    run_id: uuid.UUID | None
    role: str
    content: str
    created_at: datetime
    metadata: dict[str, Any] = {}
    citations: list[Citation] = Field(default=[], description="Assistant only: KB policies the reply relied on")


class RunOut(ApiModel):
    run_id: uuid.UUID
    session_id: str
    trigger: str
    status: str
    intent: str | None
    intent_confidence: float | None
    model: str | None
    provider: str | None = None
    iterations: int = 0
    stop_reason: str | None = None
    llm_calls: int
    tool_calls: int
    usage: UsageOut
    policy_ids: list[str]
    error_code: str | None
    error_message: str | None
    correlation_id: str | None
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None


class StepOut(ApiModel):
    step_id: uuid.UUID
    seq: int
    step_type: str
    name: str
    status: str
    summary: str | None
    data: dict[str, Any]
    duration_ms: int | None
    created_at: datetime


class ToolInvocationOut(ApiModel):
    invocation_id: uuid.UUID
    tool_name: str
    tool_call_id: str | None
    http_method: str | None
    http_route: str | None
    request_args: dict[str, Any]
    http_status: int | None
    outcome: str
    error_code: str | None
    attempts: int
    latency_ms: int | None
    response_bytes: int | None
    response_summary: dict[str, Any]
    created_at: datetime


class PendingActionOut(ApiModel):
    action_id: uuid.UUID
    action_type: str
    order_number: str
    summary: str
    preview: dict[str, Any]
    policy_ids: list[str]
    status: str
    expires_at: datetime
    decided_at: datetime | None
    result: dict[str, Any] | None
    created_at: datetime


class RunTraceOut(ApiModel):
    run: RunOut
    user_message: str | None
    final_response: str | None
    steps: list[StepOut]
    tools: list[ToolInvocationOut]


class SessionTraceOut(ApiModel):
    session_id: str
    runs: list[RunTraceOut]


class ModelOut(ApiModel):
    id: str
    label: str
    provider: str
    context_window: int
    available: bool = Field(description="False when the provider has no API key configured; not selectable")
    default: bool


class ToolCatalogEntry(ApiModel):
    name: str
    description: str
    kind: Literal["read", "retrieval", "write_low_risk", "proposal"]
    http: str
    requires_confirmation: bool
    input_schema: dict[str, Any]


class DependencyHealth(ApiModel):
    name: str
    status: Literal["ok", "degraded", "down", "disabled"]
    detail: str | None = None
    latency_ms: float | None = None


class HealthOut(ApiModel):
    status: Literal["ok", "degraded", "down"]
    version: str
    dependencies: list[DependencyHealth]
