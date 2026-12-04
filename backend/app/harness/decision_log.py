"""``decision_log.md``: one markdown entry per agent run (docs/AGENT_HARNESS_PLAN.md §6).

A second sink on the run recorder's events, so the file and the database trace cannot disagree.
It records harness decisions and model actions, never hidden reasoning. Every string is scrubbed
(card numbers, emails, phone numbers, tokens) before it reaches disk. Entries are appended in one
write under an exclusive file lock, so concurrent runs and multiple uvicorn workers never
interleave. Off unless ``AGENT_DECISION_LOG_PATH`` is set; the file is gitignored.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.logging import get_logger
from app.core.redaction import scrub_text
from app.harness.scratchpad import Scratchpad

log = get_logger(__name__)

HEADER = "# Agent decision log\n\nOne entry per agent run, newest last. Customer text is redacted.\n"


def run_label(run_id: uuid.UUID, started: datetime) -> str:
    return f"RUN-{started:%Y%m%d}-{run_id.hex[:6]}"


def _cell(text: str, limit: int = 300) -> str:
    text = scrub_text(" ".join(str(text).split()))
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text.replace("|", "\\|")


@dataclass
class RunEntry:
    run_id: uuid.UUID
    started: datetime
    session_id: str
    trigger: str
    model: str | None
    request: str
    status: str
    scratchpad: Scratchpad
    llm_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    duration_ms: int

    def render(self) -> str:
        pad = self.scratchpad
        name = pad.request_name or self.trigger
        lines = [
            f"## {run_label(self.run_id, self.started)} · {self.started:%Y-%m-%d %H:%M:%S} UTC · {name}",
            "",
            f"- Session: `{self.session_id}` · trigger: {self.trigger} · model: {self.model or '-'}",
            f"- Request: \"{_cell(self.request, 500)}\"",
            "",
            "| # | Stage | Decision | Status | Detail |",
            "|---|---|---|---|---|",
        ]
        for i, d in enumerate(pad.decisions, 1):
            lines.append(f"| {i} | {d.stage} | {_cell(d.name, 80)} | {d.status} | {_cell(d.detail)} |")
        if pad.facts:
            lines += ["", "Facts collected (scratchpad): " + _cell("; ".join(
                ", ".join(f"{k}={v}" for k, v in f.items()) for f in pad.facts), 800)]
        ex = pad.exit
        lines += ["", f"- Exit: {self.status} · stop_reason: {ex.get('stop_reason') or '-'} · "
                      f"iterations: {ex.get('iterations', 0)} · model calls: {self.llm_calls} · "
                      f"tool calls: {self.tool_calls} · tokens: {self.input_tokens} in / {self.output_tokens} out · "
                      f"{self.duration_ms / 1000:.1f} s", "", ""]
        return "\n".join(lines)


class DecisionLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def _append(self, text: str) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                if os.fstat(f.fileno()).st_size == 0:
                    f.write(HEADER + "\n")
                f.write(text)
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    async def write(self, text: str) -> None:
        if not self.enabled:
            return
        try:
            await asyncio.to_thread(self._append, text)
        except Exception:  # noqa: BLE001 - the log must never break a conversation
            log.exception("decision_log_write_failed", path=str(self.path))

    async def write_run(self, entry: RunEntry) -> None:
        await self.write(entry.render())

    async def write_note(self, run_id: uuid.UUID, started: datetime, title: str, detail: str) -> None:
        await self.write(f"### {run_label(run_id, started)} · {title}\n\n{_cell(detail, 800)}\n\n")
