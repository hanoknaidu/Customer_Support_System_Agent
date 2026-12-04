"""Offline token estimate shared by the context budget checks.

No tokenizer is installed, and provider count endpoints would add a network call per iteration.
Dividing characters by 3 overestimates OpenAI's o200k count by about 50% (measured on the system
prompt: 3,133 chars = 696 tokens), which also covers tokenizers that count ~30% more. Budgets
therefore trigger early rather than late. tests/unit/test_prompt_and_catalog.py uses the same rule.
"""

from __future__ import annotations

import json
from typing import Any

CHARS_PER_TOKEN = 3.0


def estimate_tokens(value: str | Any) -> int:
    text = value if isinstance(value, str) else json.dumps(value, default=str, separators=(",", ":"))
    return int(len(text) / CHARS_PER_TOKEN) + 1 if text else 0
