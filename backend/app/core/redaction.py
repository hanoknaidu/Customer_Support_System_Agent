"""PII / secret redaction for anything that is persisted or exposed for observability.

Two layers:
1. **Key-based** — values under sensitive keys (email, phone, address lines, card last4,
   processor references, ...) are masked wherever they appear in a JSON structure.
2. **Pattern-based** — free text is scrubbed of payment-card numbers (Luhn-checked), CVV-like
   codes next to card words, emails, phone numbers and bearer tokens.

Customer chat text is passed through :func:`scrub_text` *before* it is stored or sent to the
LLM, so a customer pasting a full card number never lands in the database (GUARD-001).
"""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEYS = frozenset(
    {
        "email", "phone", "line1", "line2", "postal_code", "recipient_name", "first_name", "last_name",
        "full_name", "last4", "exp_month", "exp_year", "processor_ref", "password", "password_hash",
        "token", "access_token", "authorization", "signed_by", "photos_url", "ip", "ip_address",
    }
)
_MASK = "[REDACTED]"

_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\w)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\w)")
_CVV = re.compile(r"(?i)\b(cvv|cvc|security code|csc)\b\W{0,3}\d{3,4}\b")
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{16,}")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")


def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    if 13 <= len(digits) <= 19 and _luhn_ok(digits):
        return "[CARD NUMBER REMOVED]"
    return match.group(0)


def contains_card_number(text: str) -> bool:
    return any(_mask_card(m) != m.group(0) for m in _CARD_CANDIDATE.finditer(text))


def scrub_text(text: str, *, keep_contact: bool = False) -> str:
    """Remove card numbers, CVVs, SSNs and tokens. Emails/phones too unless ``keep_contact``."""
    out = _CARD_CANDIDATE.sub(_mask_card, text)
    out = _CVV.sub(lambda m: f"{m.group(1)} [REMOVED]", out)
    out = _SSN.sub("[SSN REMOVED]", out)
    out = _BEARER.sub("Bearer [REDACTED]", out)
    if not keep_contact:
        out = _EMAIL.sub("[EMAIL]", out)
        out = _PHONE.sub("[PHONE]", out)
    return out


def redact(value: Any, *, max_str: int = 2_000, _depth: int = 0) -> Any:
    """Deep-copy ``value`` with sensitive keys masked and free text scrubbed."""
    if _depth > 12:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in SENSITIVE_KEYS and v is not None:
                out[k] = _MASK
            else:
                out[k] = redact(v, max_str=max_str, _depth=_depth + 1)
        return out
    if isinstance(value, list | tuple):
        return [redact(v, max_str=max_str, _depth=_depth + 1) for v in value[:200]]
    if isinstance(value, str):
        s = scrub_text(value)
        return s if len(s) <= max_str else s[:max_str] + "...[truncated]"
    return value
