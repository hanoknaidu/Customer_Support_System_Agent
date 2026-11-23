"""Policy engine against the worked examples written into `_KB` (policy ids in each test name)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from app.domain import enums as E
from app.domain import policies as P

NOW = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)  # outside the holiday season unless a test says otherwise
NO_HOLIDAY = P.PolicyConfig(holiday_extension_enabled=False)


def line(**kw) -> P.LineFacts:
    base = dict(order_item_id=1, sku="DRS-001-M", title="Linen Summer Dress", quantity=1, line_total_cents=6000,
                return_policy_class=E.ReturnPolicyClass.APPAREL)
    base.update(kw)
    return P.LineFacts(**base)


def order(*, delivered_days_ago: float | None = 10, value: int = 6000, placed_days_ago: float = 14, now=NOW,
          lines: tuple[P.LineFacts, ...] | None = None, **kw) -> P.OrderFacts:
    base = dict(
        order_number="ORD-1", status=E.OrderStatus.DELIVERED if delivered_days_ago is not None else E.OrderStatus.SHIPPED,
        placed_at=now - timedelta(days=placed_days_ago), order_value_cents=value, subtotal_cents=value,
        shipping_cents=799, tax_cents=round(value * 0.08), promised_delivery_date=None,
        delivered_at=None if delivered_days_ago is None else now - timedelta(days=delivered_days_ago),
        any_shipment_lost=False, any_shipment_shipped=True, all_shipments_delivered=delivered_days_ago is not None,
        captured_cents=value, authorized_only=False, has_prior_refund=False, has_open_dispute=False,
        has_pending_refund_approval=False, delay_credit_already_given=False, customer_status=E.CustomerStatus.ACTIVE,
        lines=lines or (line(line_total_cents=value),),
    )
    base.update(kw)
    return P.OrderFacts(**base)


# ------------------------------------------------------------------------------ REF-001/002


def test_ref001_example1_19_days_60_dollars_agent_approves():
    d = P.evaluate_refund(order(delivered_days_ago=19), NOW, NO_HOLIDAY)
    assert (d.eligible, d.verdict, d.agent_can_approve) == (True, "eligible_agent_can_approve", True)
    assert d.requires_return  # change of mind: refund on receipt (eval case 1)
    assert "REF-001" in d.policy_ids


def test_ref001_example2_38_days_declines_with_ref006():
    d = P.evaluate_refund(order(delivered_days_ago=38, placed_days_ago=40), NOW, NO_HOLIDAY)
    assert (d.eligible, d.verdict) == (False, "outside_window")
    assert {"REF-001", "REF-006"} <= set(d.policy_ids)
    assert any("warranty" in s.lower() for s in d.next_steps)


def test_window_boundary_day_30_is_inside_day_31_is_outside():
    assert P.evaluate_refund(order(delivered_days_ago=30), NOW, NO_HOLIDAY).eligible
    assert not P.evaluate_refund(order(delivered_days_ago=31, placed_days_ago=35), NOW, NO_HOLIDAY).eligible


@pytest.mark.parametrize(("value", "verdict"), [(9500, "eligible_agent_can_approve"),
                                                (10_000, "eligible_agent_can_approve"),
                                                (10_100, "eligible_needs_human_approval"),
                                                (14_000, "eligible_needs_human_approval")])
def test_ref002_hundred_dollar_threshold_is_inclusive(value, verdict):
    d = P.evaluate_refund(order(value=value), NOW, NO_HOLIDAY)
    assert d.verdict == verdict
    assert d.requires_human_approval is (value > 10_000)


def test_ref003_prior_refund_blocks_and_escalates():
    d = P.evaluate_refund(order(has_prior_refund=True), NOW)
    assert (d.verdict, d.escalate) == ("blocked_prior_refund", True)


def test_pay004_open_dispute_takes_precedence_over_prior_refund():
    d = P.evaluate_refund(order(has_prior_refund=True, has_open_dispute=True), NOW)
    assert d.verdict == "blocked_open_dispute" and d.policy_ids == ["PAY-004"]


def test_not_delivered_points_to_cancellation_when_unshipped():
    d = P.evaluate_refund(order(delivered_days_ago=None, any_shipment_shipped=False,
                                status=E.OrderStatus.PROCESSING), NOW)
    assert d.verdict == "not_yet_delivered"
    assert "ORD-001" in " ".join(d.next_steps)


def test_ship006_lost_package_is_eligible_and_refunds_shipping():
    d = P.evaluate_refund(order(delivered_days_ago=None, any_shipment_lost=True, value=4800), NOW)
    assert d.verdict == "lost_in_transit" and d.agent_can_approve
    assert d.estimated_refund.shipping_cents == 799


def test_account_hold_blocks_everything():
    d = P.evaluate_refund(order(customer_status=E.CustomerStatus.FRAUD_HOLD), NOW)
    assert d.verdict == "blocked_account_restricted" and d.escalate


# ------------------------------------------------------------------------------ RET-002 / DMG


def test_ret002_perishable_is_non_returnable_for_change_of_mind():
    groceries = (line(sku="COFFEE-001", title="Coffee", is_perishable=True, is_returnable=False,
                      return_policy_class=E.ReturnPolicyClass.PERISHABLE),)
    d = P.evaluate_refund(order(lines=groceries), NOW)
    assert d.verdict == "non_returnable" and "RET-002" in d.policy_ids


def test_ret002_key_exception_damaged_non_returnable_item_is_still_covered():
    perfume = (line(sku="PARF-001", title="Perfume", hygiene_restricted=True,
                    return_policy_class=E.ReturnPolicyClass.HYGIENE, is_returnable=False),)
    d = P.evaluate_refund(order(lines=perfume, delivered_days_ago=2), NOW, reason=E.ReturnReason.DAMAGED)
    assert d.eligible and d.evidence_required and not d.requires_return
    assert "DMG-001" in d.policy_ids


def test_mixed_order_refunds_only_returnable_lines():
    lines = (line(order_item_id=1, line_total_cents=3500),
             line(order_item_id=2, sku="EARR-001", title="Earrings", line_total_cents=9000, is_final_sale=True,
                  return_policy_class=E.ReturnPolicyClass.JEWELRY))
    d = P.evaluate_refund(order(lines=lines, value=12_500), NOW, NO_HOLIDAY)
    assert d.eligible and d.estimated_refund.items_cents == 3500


def test_prod002_spoiled_groceries_must_be_reported_within_72_hours():
    coffee = (line(is_perishable=True, is_returnable=False, return_policy_class=E.ReturnPolicyClass.PERISHABLE),)
    assert P.evaluate_refund(order(lines=coffee, delivered_days_ago=2), NOW, reason=E.ReturnReason.DAMAGED).eligible
    late = P.evaluate_refund(order(lines=coffee, delivered_days_ago=5), NOW, reason=E.ReturnReason.DAMAGED)
    assert late.verdict == "outside_window" and late.policy_ids == ["PROD-002"]


# ------------------------------------------------------------------------------ amounts ----


def test_ref005_change_of_mind_amount_excludes_shipping_includes_item_tax():
    b = P.evaluate_refund(order(value=6000), NOW).estimated_refund
    assert (b.items_cents, b.tax_cents, b.shipping_cents, b.total_cents) == (6000, 480, 0, 6480)


def test_ret005_store_fault_refunds_original_shipping():
    b = P.evaluate_refund(order(value=6000), NOW, reason=E.ReturnReason.WRONG_ITEM).estimated_refund
    assert b.shipping_cents == 799 and b.total_cents == 6000 + 480 + 799


def test_ret009_restocking_fee_deducted_only_for_change_of_mind():
    facts = order(value=20_000)
    laptop = line(sku="LAPTOP-14", line_total_cents=20_000, restocking_fee_pct=15,
                  return_policy_class=E.ReturnPolicyClass.ELECTRONICS)
    fee = round(20_000 * 0.15)  # RET-009 example: $30 on a $200 laptop is 15%
    assert P.refund_breakdown(facts, [(laptop, 1)], store_fault=False, restocking_fee_cents=fee).restocking_fee_cents == 3000
    assert P.refund_breakdown(facts, [(laptop, 1)], store_fault=True, restocking_fee_cents=fee).restocking_fee_cents == 0


# ------------------------------------------------------------------------------ RET-008 ----


def test_ret008_example2_nov1_order_returnable_until_jan31():
    now = datetime(2027, 1, 20, 12, tzinfo=UTC)
    facts = order(now=now, placed_days_ago=(now - datetime(2026, 11, 1, tzinfo=UTC)).days,
                  delivered_days_ago=(now - datetime(2026, 11, 3, tzinfo=UTC)).days)
    d = P.evaluate_refund(facts, now)
    assert d.eligible and d.holiday_extension_applied and "RET-008" in d.policy_ids
    assert d.window_ends_on == date(2027, 1, 31)
    assert not P.evaluate_refund(facts, now, NO_HOLIDAY).eligible  # season can be switched off by config


def test_ret008_example3_dec28_order_returned_feb10_is_outside():
    now = datetime(2027, 2, 10, 12, tzinfo=UTC)
    facts = order(now=now, placed_days_ago=(now - datetime(2026, 12, 28, tzinfo=UTC)).days, delivered_days_ago=40)
    assert P.evaluate_refund(facts, now).verdict == "outside_window"


# ------------------------------------------------------------------------------ returns ----


def test_return_eligibility_lists_conditions_and_fees():
    laptop = line(sku="LAPTOP-14", title="Laptop", line_total_cents=120_000, restocking_fee_pct=15,
                  requires_data_wipe=True, return_policy_class=E.ReturnPolicyClass.ELECTRONICS)
    d = P.evaluate_return(order(lines=(laptop,), value=120_000), NOW)
    ln = d.lines[0]
    assert d.eligible and ln.returnable and ln.restocking_fee_pct_if_opened == 15
    assert any("factory reset" in c for c in ln.conditions) and d.requires_human_approval
    assert d.return_shipping_payer is E.ShippingPayer.CUSTOMER


def test_return_store_fault_store_pays_shipping_and_no_fee():
    laptop = line(restocking_fee_pct=15, return_policy_class=E.ReturnPolicyClass.ELECTRONICS)
    d = P.evaluate_return(order(lines=(laptop,)), NOW, reason=E.ReturnReason.DEFECTIVE)
    assert d.return_shipping_payer is E.ShippingPayer.STORE and d.lines[0].restocking_fee_pct_if_opened == 0


def test_return_already_returned():
    d = P.evaluate_return(order(lines=(line(returned_quantity=1),)), NOW)
    assert d.verdict == "already_returned" and not d.eligible


def test_prior_refund_allows_exchange_but_not_refund():
    d = P.evaluate_return(order(has_prior_refund=True), NOW)
    assert d.eligible and not d.refund_available


# ------------------------------------------------------------------------------ cancellation


def test_ord001_authorization_only_is_voided():
    facts = order(delivered_days_ago=None, any_shipment_shipped=False, status=E.OrderStatus.PROCESSING,
                  captured_cents=0, authorized_only=True, value=69_900)
    d = P.evaluate_cancellation(facts, NOW)
    assert d.eligible and d.payment_action == "void_authorization" and not d.requires_human_approval


def test_ord001_captured_over_100_needs_approval_and_refunds_original_method():
    facts = order(delivered_days_ago=None, any_shipment_shipped=False, status=E.OrderStatus.PROCESSING, value=69_900)
    d = P.evaluate_cancellation(facts, NOW)
    assert d.verdict == "cancellable_refund_needs_approval" and d.payment_action == "refund_capture"
    assert any("never store credit" in s for s in d.next_steps)


def test_delay003_late_unshipped_order_cites_right_to_cancel():
    facts = order(delivered_days_ago=None, any_shipment_shipped=False, status=E.OrderStatus.PROCESSING,
                  promised_delivery_date=(NOW - timedelta(days=4)).date())
    assert "DELAY-003" in P.evaluate_cancellation(facts, NOW).policy_ids


def test_ord003_shipped_order_cannot_be_cancelled():
    d = P.evaluate_cancellation(order(delivered_days_ago=None), NOW)
    assert d.verdict == "already_shipped" and d.policy_ids == ["ORD-003"]


# ------------------------------------------------------------------------------ delays -----


@pytest.mark.parametrize(("late", "cents"), [(0, 0), (2, 0), (3, 500), (5, 500), (6, 1500), (30, 1500)])
def test_delay001_tiers(late, cents):
    assert P.delay_credit_tier(late) == cents


def test_delay002_days_late_uses_delivery_or_today_and_never_negative():
    promised = (NOW - timedelta(days=9)).date()
    delivered = order(delivered_days_ago=5, promised_delivery_date=promised)
    assert P.days_late(delivered, NOW) == 4  # eval case 11: promised Nov 10, delivered Nov 14 -> $5
    early = order(delivered_days_ago=10, promised_delivery_date=promised)
    assert P.days_late(early, NOW) == 0
    undelivered = order(delivered_days_ago=None, promised_delivery_date=promised)
    assert P.days_late(undelivered, NOW) == 9


def test_delay005_one_credit_per_order():
    facts = order(delivered_days_ago=1, promised_delivery_date=(NOW - timedelta(days=9)).date())
    assert P.evaluate_delay_credit(facts, NOW).credit_cents == 1500
    again = P.evaluate_delay_credit(replace(facts, delay_credit_already_given=True), NOW)
    assert again.verdict == "already_given" and again.escalate
