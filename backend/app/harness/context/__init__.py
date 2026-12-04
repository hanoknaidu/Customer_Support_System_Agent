"""Context engineering: the compress framework (docs/AGENT_HARNESS_PLAN.md §4).

* :mod:`history`     trigger 1 - chat history above the turn limit -> rolling summary + last K turns.
* :mod:`compaction`  trigger 2 - tool definitions + results above their budget share -> older results compacted.
* :mod:`summarizer`  the one summarizer both triggers use (the user's selected model, fixed short prompts).
"""
