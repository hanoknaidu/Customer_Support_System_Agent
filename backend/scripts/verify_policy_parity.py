"""Check the Python policy engine against `_DB`'s `v_refund_eligibility` view for every order.

    python -m scripts.verify_policy_parity [--sqlite ../_DB/ecommerce.db]

The view is the dataset's canonical encoding of REF-001/002/003 + PAY-004. The engine must return the
same verdict, except where it applies KB rules the view does not encode (holiday extension RET-008,
non-returnable items RET-002, lost packages SHIP-006, cancelled orders, already-queued approvals).
Those divergences are reported separately as *expected*; anything else fails the check.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from app.domain import enums as E
from app.domain import policies as P

DEFAULT = Path(__file__).resolve().parents[2] / "_DB" / "ecommerce.db"


def ts(v: str | None) -> datetime | None:
    return None if v is None else datetime.fromisoformat(v).replace(tzinfo=UTC)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", type=Path, default=DEFAULT)
    args = ap.parse_args()
    con = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    now = ts(con.execute("SELECT datetime('now')").fetchone()[0])

    lines: dict[int, list[P.LineFacts]] = {}
    for r in con.execute("""SELECT oi.*, p.is_returnable, p.is_final_sale, p.is_perishable, p.is_hazmat,
                                   p.hygiene_restricted, p.requires_data_wipe, p.is_bulky, p.restocking_fee_pct,
                                   p.warranty_months, c.return_policy_class
                            FROM order_items oi JOIN products p USING (product_id)
                            JOIN categories c ON c.category_id = p.category_id"""):
        lines.setdefault(r["order_id"], []).append(P.LineFacts(
            order_item_id=r["order_item_id"], sku=r["sku"], title=r["title"], quantity=r["quantity"],
            line_total_cents=r["line_total_cents"], return_policy_class=E.ReturnPolicyClass(r["return_policy_class"]),
            is_returnable=bool(r["is_returnable"]), is_final_sale=bool(r["is_final_sale"]),
            is_perishable=bool(r["is_perishable"]), is_hazmat=bool(r["is_hazmat"]),
            hygiene_restricted=bool(r["hygiene_restricted"]), requires_data_wipe=bool(r["requires_data_wipe"]),
            is_bulky=bool(r["is_bulky"]), restocking_fee_pct=r["restocking_fee_pct"]))
    lost = {r[0] for r in con.execute("SELECT DISTINCT order_id FROM shipments WHERE status='lost'")}
    pending = {r[0] for r in con.execute("""SELECT DISTINCT t.order_id FROM approvals a
                                            JOIN support_tickets t USING (ticket_id) WHERE a.status='pending'""")}

    rows = con.execute("""SELECT o.*, v.refund_verdict, v.delivered_at AS v_delivered, v.has_prior_refund,
                                 v.has_open_dispute, c.status AS customer_status
                          FROM orders o JOIN v_refund_eligibility v USING (order_id)
                          JOIN customers c ON c.customer_id = o.customer_id""").fetchall()
    exact, expected, unexpected = 0, Counter(), []
    for r in rows:
        facts = P.OrderFacts(
            order_number=r["order_number"], status=E.OrderStatus(r["status"]), placed_at=ts(r["placed_at"]),
            order_value_cents=r["subtotal_cents"] - r["discount_cents"], subtotal_cents=r["subtotal_cents"],
            shipping_cents=r["shipping_cents"], tax_cents=r["tax_cents"],
            promised_delivery_date=date.fromisoformat(r["promised_delivery_date"]) if r["promised_delivery_date"] else None,
            delivered_at=ts(r["v_delivered"]), any_shipment_lost=r["order_id"] in lost, any_shipment_shipped=True,
            all_shipments_delivered=r["v_delivered"] is not None, captured_cents=0, authorized_only=False,
            has_prior_refund=bool(r["has_prior_refund"]), has_open_dispute=bool(r["has_open_dispute"]),
            has_pending_refund_approval=r["order_id"] in pending, delay_credit_already_given=False,
            customer_status=E.CustomerStatus(r["customer_status"]), lines=tuple(lines.get(r["order_id"], [])))
        d = P.evaluate_refund(facts, now)
        view = r["refund_verdict"]
        if d.verdict == view:
            exact += 1
            continue
        over = facts.order_value_cents > 10_000
        value_verdict = "eligible_needs_human_approval" if over else "eligible_agent_can_approve"
        reason = None
        if d.holiday_extension_applied and view == "outside_window":
            reason = "RET-008 holiday extension"
        elif d.verdict == "non_returnable" and view == value_verdict:
            reason = "RET-002 non-returnable items"
        elif d.verdict.startswith("lost_in_transit") and view == "not_yet_delivered":
            reason = "SHIP-006 lost in transit"
        elif d.verdict == "order_cancelled" and view in ("not_yet_delivered", "outside_window", value_verdict):
            reason = "ORD-001 cancelled order"
        elif d.verdict == "pending_human_approval" and view in (value_verdict, "outside_window"):
            reason = "REF-002 approval already queued"
        if reason:
            expected[reason] += 1
        else:
            unexpected.append((r["order_number"], view, d.verdict))

    print(f"orders checked:          {len(rows)}")
    print(f"identical verdicts:      {exact}")
    for k, v in expected.most_common():
        print(f"expected divergence:     {v:>5}  {k}")
    print(f"unexpected mismatches:   {len(unexpected)}")
    for row in unexpected[:20]:
        print("   ", row)
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
