"""Prometheus metrics. Label values are bounded (route templates, tool names) — never raw ids."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds", "HTTP request latency", ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
AGENT_RUNS = Counter("agent_runs_total", "Agent runs by final status", ["status"])
AGENT_RUN_LATENCY = Histogram(
    "agent_run_duration_seconds", "End-to-end agent run latency",
    buckets=(0.5, 1, 2, 4, 8, 15, 30, 60, 120),
)
TOOL_CALLS = Counter("agent_tool_calls_total", "Agent tool invocations", ["tool", "outcome"])
LLM_REQUESTS = Counter("llm_requests_total", "LLM API requests", ["model", "purpose", "outcome"])
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["model", "kind"])
