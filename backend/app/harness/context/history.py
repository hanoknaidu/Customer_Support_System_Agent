"""Trigger 1: chat history (docs/AGENT_HARNESS_PLAN.md §4.1).

A *turn* is one customer message plus the replies that follow it. With ``N`` =
``AGENT_HISTORY_TURN_LIMIT`` and ``K`` = ``AGENT_HISTORY_VERBATIM_TURNS``:

* prior turns <= N  -> the model sees every prior turn verbatim (turns 1-6 with N = 5).
* prior turns >  N  -> the model sees the stored summary of the older turns + the last K turns.

The summary is rolled forward *after* each run (off the reply path) by :func:`roll_plan`: it folds
every unsummarized turn except the last K into the previous summary, oldest first and in batches, so
a backlog left by failed rolls is caught up in order rather than skipped. If that background roll is
behind or failed, :func:`plan_history` still sends the summary plus the last K + 1 turns and drops
anything older (plain truncation, the pre-compression behaviour), and says so in the decision log.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

HistoryMode = Literal["verbatim", "summary", "summary_lagging", "truncated"]


@dataclass
class Turn:
    messages: list[dict[str, str]]  # plain text {"role", "content"}, customer message first
    last_message_id: uuid.UUID | None = None


@dataclass
class ConversationHistory:
    """What the API layer hands the harness: the stored summary plus the unsummarized tail."""

    summary: str | None = None
    summarized_turns: int = 0
    turns: list[Turn] = field(default_factory=list)
    summary_through_id: uuid.UUID | None = None

    @property
    def total_prior_turns(self) -> int:
        return self.summarized_turns + len(self.turns)


def group_turns(rows: list[Any]) -> list[Turn]:
    """Group stored messages (oldest first) into turns. Leading non-customer messages are dropped."""
    turns: list[Turn] = []
    for m in rows:
        role = m.role.value if hasattr(m.role, "value") else m.role
        if role == "user":
            turns.append(Turn(messages=[], last_message_id=None))
        elif not turns:
            continue
        turns[-1].messages.append({"role": role, "content": m.content})
        turns[-1].last_message_id = m.message_id
    return turns


@dataclass
class HistoryPlan:
    messages: list[dict[str, str]]
    summary: str | None
    mode: HistoryMode
    total_prior_turns: int
    verbatim_turns: int
    dropped_turns: int = 0

    def describe(self) -> str:
        if self.mode == "verbatim":
            return f"{self.total_prior_turns} prior turn(s), all verbatim (limit not exceeded)"
        text = (f"{self.total_prior_turns} prior turns > limit: summary of earlier turns + last "
                f"{self.verbatim_turns} verbatim")
        if self.mode == "summary_lagging":
            text += " (summary one turn behind)"
        if self.dropped_turns:
            text += f"; summary behind, {self.dropped_turns} older turn(s) truncated"
        return text


def plan_history(h: ConversationHistory, *, limit: int, keep: int) -> HistoryPlan:
    def flat(turns: list[Turn]) -> list[dict[str, str]]:
        return [m for t in turns for m in t.messages]

    total = h.total_prior_turns
    if total <= limit:
        return HistoryPlan(flat(h.turns), h.summary, "verbatim", total, len(h.turns))
    if len(h.turns) <= keep:
        return HistoryPlan(flat(h.turns), h.summary, "summary", total, len(h.turns))
    if len(h.turns) == keep + 1 and h.summary:  # background roll has not caught up with the last turn yet
        return HistoryPlan(flat(h.turns), h.summary, "summary_lagging", total, len(h.turns))
    kept = h.turns[-(keep + 1):]
    return HistoryPlan(flat(kept), h.summary, "truncated", total, len(kept), dropped_turns=len(h.turns) - len(kept))


@dataclass
class RollPlan:
    fold: list[Turn]  # turns to fold into the summary, oldest first
    through_id: uuid.UUID
    new_turn_count: int


def roll_plan(h: ConversationHistory, *, pending_turns: int, limit: int, keep: int,
              more: bool = False) -> RollPlan | None:
    """After a run: which turns to fold into the summary so the next message needs no inline work.

    ``h.turns`` is one batch of the *oldest* unsummarized turns, read forward from the summary cursor
    and stopping before the last ``keep`` turns (those stay verbatim). ``pending_turns`` counts every
    unsummarized turn, the verbatim tail included. Reading forward means a backlog left by failed
    rolls is folded in order and never skipped. ``more`` says the batch hit its size cap, so its last
    turn may be cut short: it is left for the next batch, unless it is the only one.
    """
    if h.summarized_turns + pending_turns <= limit or pending_turns <= keep or not h.turns:
        return None
    fold = h.turns[:-1] if more and len(h.turns) > 1 else h.turns
    through = fold[-1].last_message_id
    if through is None:
        return None
    return RollPlan(fold=fold, through_id=through, new_turn_count=h.summarized_turns + len(fold))
