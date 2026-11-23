"""Mint development tokens (signed with JWT_SECRET from the environment / .env).

    python -m scripts.issue_token customer CUST1001            # Agentic APIs only (what a frontend gets)
    python -m scripts.issue_token agent CUST1001                # delegated agent token: Tool API read scopes
    python -m scripts.issue_token agent CUST1001 --write refunds:write
    python -m scripts.issue_token staff 3                       # staff (approvals, any customer, observability)

Never use this against production secrets; real customer tokens come from POST /api/v1/auth/token.
"""

from __future__ import annotations

import argparse
import uuid

from app.core.config import get_settings
from app.core.security import WRITE_SCOPES, TokenService
from app.schemas.common import parse_customer_ref


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=["customer", "agent", "staff"])
    ap.add_argument("subject", help="CUST1001-style customer ref, or a numeric staff id")
    ap.add_argument("--write", action="append", default=[], choices=sorted(WRITE_SCOPES),
                    help="extra write scope for agent tokens")
    args = ap.parse_args()
    tokens = TokenService(get_settings())
    if args.kind == "staff":
        print(tokens.issue_staff_token(int(args.subject))[0])
    elif args.kind == "customer":
        print(tokens.issue_customer_token(parse_customer_ref(args.subject))[0])
    else:
        print(tokens.issue_agent_token(parse_customer_ref(args.subject), f"dev-{uuid.uuid4().hex[:8]}",
                                       frozenset(args.write)))


if __name__ == "__main__":
    main()
