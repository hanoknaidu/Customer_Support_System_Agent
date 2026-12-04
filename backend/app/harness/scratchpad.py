"""Short-term memory: one scratchpad per run (docs/AGENT_HARNESS_PLAN.md §5).

Harness-only (Q4): the model never reads or writes it, so it costs no tokens and needs no tool.
Every node writes to it; it feeds tool-result compaction (the facts survive when the raw results
are compacted) and the decision log. It is discarded when the run ends: long-term memory is out
of scope.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

_FACT_FIELDS = ("order_number", "status", "order_status", "verdict", "eligible", "requires_human_approval",
                "policy_ids", "total", "days_late", "ticket_number", "rma_number", "escalated", "outcome")


def _pick(data: dict[str, Any]) -> dict[str, Any]:
    return {k: data[k] for k in _FACT_FIELDS if k in data and len(json.dumps(data[k], default=str)) < 200}


@dataclass
class Decision:
    stage: str
    name: str
    status: str
    detail: str


@dataclass
class Scratchpad:
    request_name: str | None = None
    order_numbers_seen: list[str] = field(default_factory=list)
    facts: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    compression_events: list[dict[str, Any]] = field(default_factory=list)
    exit: dict[str, Any] = field(default_factory=dict)

    def decide(self, stage: str, name: str, status: str = "success", detail: str = "") -> None:
        self.decisions.append(Decision(stage, name, status, detail))

    def see_orders(self, *numbers: str | None) -> None:
        for n in numbers:
            if n and n not in self.order_numbers_seen:
                self.order_numbers_seen.append(n)

    def observe_tool(self, tool_use: dict[str, Any], result: dict[str, Any]) -> None:
        args = tool_use.get("input") or {}
        self.see_orders(args.get("order_number") if isinstance(args, dict) else None)
        self.tool_calls.append({"name": result["name"], "is_error": bool(result.get("is_error"))})
        try:
            data = json.loads(result["content"])
        except ValueError:
            return
        if isinstance(data, dict):
            fact = _pick(data)
            for section, value in data.items():  # fan-out tools nest sections: {"order": {...}, "status": {...}}
                if isinstance(value, dict):
                    fact.update({f"{section}.{k}": v for k, v in _pick(value).items()})
            if fact:
                self.facts.append({"tool": result["name"], **fact})
                self.see_orders(fact.get("order_number"), fact.get("order.order_number"))
