"""Trigger 2: tool results inside one run's loop (docs/AGENT_HARNESS_PLAN.md §4.2).

Before each model call: if tokens(tool definitions + every tool result in the run + any earlier
digest) exceed ``AGENT_TOOL_BUDGET_SHARE`` x min(``AGENT_CONTEXT_BUDGET_TOKENS``, model window),
the *content* of every tool result except the latest iteration's is replaced by a short
deterministic stub, and one LLM-written digest of what was removed is kept as a ``context``
message. Never touched: the tool inventory, the system prompt, the latest results, tool-call IDs
(every tool_use/tool_result and function_call/function_call_output pair survives) and the
assistant turns' provider ``raw`` reasoning state. If the summarizer fails, the digest is built
deterministically from the decision fields instead, so compaction never fails the run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.harness.context.summarizer import TOOLS_SYSTEM, SummaryError, summarize
from app.harness.context.tokens import estimate_tokens
from app.harness.gateway import LLMClient, ModelSpec, Usage

DIGEST_HEADER = ("Digest of earlier tool results in this task (their full text was compacted to save context; "
                 "rely on this digest and call a tool again only if a needed detail is missing):")
_KEEP = ("verdict", "eligible", "policy_ids", "requires_human_approval", "status", "order_status", "outcome",
         "days_late", "total", "ticket_number", "rma_number", "escalated", "order_number", "error", "errors")


def tool_budget(model: ModelSpec, *, context_budget: int, share: float) -> int:
    return int(share * min(context_budget, model.context_window))


def tool_tokens(messages: list[dict[str, Any]], tools_schema: list[dict[str, Any]]) -> int:
    total = estimate_tokens(tools_schema)
    for m in messages:
        if m["role"] == "tool":
            total += sum(estimate_tokens(r["content"]) for r in m["results"])
        elif m["role"] == "context" and m.get("digest"):
            total += estimate_tokens(m["content"])
    return total


def stub(name: str, content: str) -> str:
    """Deterministic, tiny replacement for a compacted result: decision fields only."""
    try:
        data = json.loads(content)
    except ValueError:
        data = None
    out: dict[str, Any] = {"compacted": True, "tool": name}
    if isinstance(data, dict):
        out.update({k: data[k] for k in _KEEP if k in data and estimate_tokens(data[k]) < 60})
    return json.dumps(out, default=str, separators=(",", ":"))


@dataclass
class CompactionEvent:
    before_tokens: int
    after_tokens: int
    budget: int
    results_compacted: int
    digest_source: str  # "model" | "fallback" | "none"
    usage: Usage | None = None
    error: str | None = None


def _args_by_call(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for m in messages:
        if m["role"] == "assistant":
            for c in m.get("tool_calls") or []:
                out[c["id"]] = c.get("input") or {}
    return out


async def compact_if_needed(messages: list[dict[str, Any]], *, tools_schema: list[dict[str, Any]], llm: LLMClient,
                            model: ModelSpec, context_budget: int, share: float,
                            max_tokens: int) -> tuple[list[dict[str, Any]], CompactionEvent | None]:
    budget = tool_budget(model, context_budget=context_budget, share=share)
    before = tool_tokens(messages, tools_schema)
    if before <= budget:
        return messages, None
    tool_idx = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    older = [i for i in tool_idx[:-1]
             if any(not r["content"].startswith('{"compacted":true') for r in messages[i]["results"])]
    if not older:  # only the latest results remain: they are never compacted
        return messages, CompactionEvent(before, before, budget, 0, "none")

    args = _args_by_call(messages)
    removed: list[str] = []
    new_messages: list[dict[str, Any]] = []
    previous_digest: str | None = None
    compacted = 0
    for i, m in enumerate(messages):
        if m["role"] == "context" and m.get("digest"):
            previous_digest = m["content"].removeprefix(DIGEST_HEADER).strip()
            continue  # replaced by the merged digest below
        if i in older:
            results = []
            for r in m["results"]:
                if r["content"].startswith('{"compacted":true'):
                    results.append(r)
                    continue
                removed.append(f"- {r['name']}({json.dumps(args.get(r['tool_call_id'], {}), default=str)})"
                               f"{' [error]' if r.get('is_error') else ''} -> {r['content']}")
                results.append({**r, "content": stub(r["name"], r["content"])})
                compacted += 1
            new_messages.append({**m, "results": results})
        else:
            new_messages.append(m)

    usage: Usage | None = None
    error: str | None = None
    try:
        res = await summarize(llm, model, purpose="compact_tools", system=TOOLS_SYSTEM, previous=previous_digest,
                              body="Tool results to compress:\n" + "\n".join(removed), max_tokens=max_tokens)
        digest, source, usage = res.text, "model", res.usage
    except SummaryError as exc:
        error = str(exc)
        fallback = [f"- {line.split(' -> ', 1)[0]} -> {stub('', line.split(' -> ', 1)[-1])}" for line in removed]
        digest = "\n".join(filter(None, [previous_digest, *fallback]))
        source = "fallback"
    new_messages.append({"role": "context", "content": f"{DIGEST_HEADER}\n{digest}", "digest": True})
    after = tool_tokens(new_messages, tools_schema)
    return new_messages, CompactionEvent(before, after, budget, compacted, source, usage, error)
