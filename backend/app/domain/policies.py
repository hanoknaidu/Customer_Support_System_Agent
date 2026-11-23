"""Policy engine — the single source of truth for every eligibility decision.

Pure functions over plain fact objects: no I/O, no ORM, no clock reads (``now`` is injected), so
every rule is unit-testable against the worked examples in `_KB`. Each decision carries the KB
``policy_id``s it applied, which flow through the Tool APIs to the agent and into the audit log.

Date math mirrors `_DB/schema.sql` views exactly (elapsed days floored, ``julianday`` semantics)
so the API and the database views never disagree; ``scripts/load_data.py --verify-policy``
checks parity across the whole dataset.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from app.domain import enums as E

# ------------------------------------------------------------------------------ config ----


@dataclass(frozen=True)
class PolicyConfig:
    refund_window_days: int = 30  # REF-001 / RET-001 / DMG-001
    agent_approval_limit_cents: int = 10_000  # REF-002: <= $100 agent may approve
    perishable_claim_window_hours: int = 72  # PROD-002
    holiday_extension_enabled: bool = True  # RET-008
    holiday_window_start_month: int = 10  # RET-008: purchases Oct 1 - Dec 31 ...
    holiday_return_deadline: tuple[int, int] = (1, 31)  # ... returnable until Jan 31 next year
    delay_tiers: tuple[tuple[int, int, int], ...] = ((0, 2, 0), (3, 5, 500), (6, 10_000, 1500))  # DELAY-001


ACCOUNT_RESTRICTED = frozenset(
    {E.CustomerStatus.FRAUD_HOLD, E.CustomerStatus.LOCKED, E.CustomerStatus.SUSPENDED, E.CustomerStatus.CLOSED}
)

# ------------------------------------------------------------------------------ facts -----


@dataclass(frozen=True)
class LineFacts:
    order_item_id: int
    sku: str
    title: str
    quantity: int
    line_total_cents: int
    return_policy_class: E.ReturnPolicyClass
    is_returnable: bool = True
    is_final_sale: bool = False
    is_perishable: bool = False
    is_hazmat: bool = False
    hygiene_restricted: bool = False
    requires_data_wipe: bool = False
    is_bulky: bool = False
    restocking_fee_pct: int = 0
    warranty_months: int = 0
    returned_quantity: int = 0  # already on an open/completed return


@dataclass(frozen=True)
class OrderFacts:
    order_number: str
    status: E.OrderStatus
    placed_at: datetime
    order_value_cents: int
    subtotal_cents: int
    shipping_cents: int
    tax_cents: int
    promised_delivery_date: date | None
    delivered_at: datetime | None  # latest carrier-confirmed delivery across shipments
    any_shipment_lost: bool
    any_shipment_shipped: bool  # at least one shipment has left the warehouse
    all_shipments_delivered: bool
    captured_cents: int  # settled captures minus settled refunds
    authorized_only: bool  # pending authorization, nothing captured
    has_prior_refund: bool
    has_open_dispute: bool
    has_pending_refund_approval: bool
    delay_credit_already_given: bool
    customer_status: E.CustomerStatus
    lines: tuple[LineFacts, ...] = ()
    received_return_ids: tuple[int, ...] = ()


# ------------------------------------------------------------------------------ results ---


@dataclass
class Decision:
    eligible: bool
    verdict: str
    policy_ids: list[str]
    reasons: list[str]
    next_steps: list[str] = field(default_factory=list)
    agent_can_approve: bool = False
    requires_human_approval: bool = False
    escalate: bool = False


@dataclass
class RefundDecision(Decision):
    reason: E.ReturnReason = E.ReturnReason.CHANGE_OF_MIND
    order_value_cents: int = 0
    days_since_delivery: int | None = None
    window_ends_on: date | None = None
    holiday_extension_applied: bool = False
    requires_return: bool = False
    evidence_required: bool = False
    estimated_refund: RefundBreakdown | None = None


@dataclass
class RefundBreakdown:
    items_cents: int
    tax_cents: int
    shipping_cents: int
    restocking_fee_cents: int
    total_cents: int
    method: E.RefundMethod = E.RefundMethod.ORIGINAL_PAYMENT
    notes: list[str] = field(default_factory=list)


@dataclass
class LineReturnDecision:
    order_item_id: int
    sku: str
    title: str
    returnable: bool
    returnable_quantity: int
    conditions: list[str]
    restocking_fee_pct_if_opened: int
    policy_ids: list[str]
    reason: str | None = None


@dataclass
class ReturnDecision(Decision):
    days_since_delivery: int | None = None
    window_ends_on: date | None = None
    holiday_extension_applied: bool = False
    return_shipping_payer: E.ShippingPayer = E.ShippingPayer.CUSTOMER
    refund_available: bool = True
    lines: list[LineReturnDecision] = field(default_factory=list)


@dataclass
class CancellationDecision(Decision):
    payment_action: str = "none"  # void_authorization | refund_capture | none
    refund_cents: int = 0


@dataclass
class DelayCreditDecision(Decision):
    days_late: int | None = None
    credit_cents: int = 0
    already_given: bool = False


# ------------------------------------------------------------------------------ date math -


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _midnight(d: date) -> datetime:
    return datetime.combine(d, time.min, tzinfo=UTC)


def elapsed_days(start: datetime, end: datetime) -> int:
    """Whole days elapsed, floored toward zero — SQLite ``CAST(julianday(b) - julianday(a) AS INTEGER)``."""
    return math.trunc((_as_utc(end) - _as_utc(start)).total_seconds() / 86_400)


def days_since_delivery(facts: OrderFacts, now: datetime) -> int | None:
    return None if facts.delivered_at is None else elapsed_days(facts.delivered_at, now)


def days_late(facts: OrderFacts, now: datetime) -> int | None:
    """DELAY-002: actual (or today, if undelivered) minus promised; never negative."""
    if facts.promised_delivery_date is None:
        return None
    end = facts.delivered_at if facts.delivered_at is not None else now
    return max(0, elapsed_days(_midnight(facts.promised_delivery_date), end))


def return_window_end(facts: OrderFacts, cfg: PolicyConfig) -> tuple[date | None, bool]:
    """Last day a return/refund may be requested, and whether the RET-008 holiday extension applied."""
    if facts.delivered_at is None:
        return None, False
    standard = (_as_utc(facts.delivered_at) + timedelta(days=cfg.refund_window_days)).date()
    placed = _as_utc(facts.placed_at)
    if cfg.holiday_extension_enabled and placed.month >= cfg.holiday_window_start_month:
        month, day = cfg.holiday_return_deadline
        holiday = date(placed.year + 1, month, day)
        if holiday > standard:
            return holiday, True
    return standard, False


def _within_window(facts: OrderFacts, now: datetime, cfg: PolicyConfig) -> tuple[bool, date | None, bool]:
    since = days_since_delivery(facts, now)
    end, holiday = return_window_end(facts, cfg)
    if since is None or end is None:
        return False, end, holiday
    if since <= cfg.refund_window_days:
        return True, end, False
    return (holiday and _as_utc(now).date() <= end), end, holiday


# ------------------------------------------------------------------------------ line rules -


def _line_rule(line: LineFacts) -> tuple[bool, list[str], list[str], str | None]:
    """(returnable_for_change_of_mind, conditions, policy_ids, reason_if_not_returnable)."""
    conditions: list[str] = ["new/unused, in original packaging with all tags and parts (RET-003)"]
    policies = ["RET-001", "RET-003"]
    cls = line.return_policy_class

    if line.is_final_sale:
        return False, [], ["RET-002"], "Final-sale item (RET-002)."
    if line.is_perishable or cls is E.ReturnPolicyClass.PERISHABLE:
        return False, [], ["RET-002", "PROD-002"], "Groceries/perishables are non-returnable (PROD-002)."
    if line.is_hazmat:
        return False, [], ["RET-002", "PROD-007"], "Hazmat items are non-returnable (RET-002)."
    if not line.is_returnable:
        return False, [], ["RET-002"], "Item is on the non-returnable list (RET-002)."

    if line.hygiene_restricted or cls is E.ReturnPolicyClass.HYGIENE:
        conditions.append("unopened only - opened beauty/fragrance is non-returnable (PROD-001)")
        policies.append("PROD-001")
    if line.requires_data_wipe or cls is E.ReturnPolicyClass.ELECTRONICS:
        conditions.append("factory reset and signed out of all accounts (PROD-003)")
        policies.append("PROD-003")
    if line.restocking_fee_pct:
        conditions.append(f"{line.restocking_fee_pct}% restocking fee if opened, change of mind only (RET-009)")
        policies.append("RET-009")
    if cls is E.ReturnPolicyClass.APPAREL:
        conditions.append("unworn with tags attached; shoes in original box (PROD-005)")
        policies.append("PROD-005")
    if line.is_bulky or cls is E.ReturnPolicyClass.FURNITURE:
        conditions.append("unassembled; customer pays bulky return freight for change of mind (PROD-004)")
        policies.append("PROD-004")
    if cls is E.ReturnPolicyClass.KITCHEN:
        conditions.append("unused food-contact items only (PROD-008)")
        policies.append("PROD-008")
    if cls is E.ReturnPolicyClass.JEWELRY:
        conditions.append("unworn with tags and protective packaging (PROD-006)")
        policies.append("PROD-006")
    if cls is E.ReturnPolicyClass.VEHICLE_PARTS:
        conditions.append("uninstalled, in original packaging (PROD-007)")
        policies.append("PROD-007")
    return True, conditions, policies, None


def _prorated_tax(facts: OrderFacts, items_cents: int) -> int:
    if facts.subtotal_cents <= 0 or facts.tax_cents <= 0:
        return 0
    return round(facts.tax_cents * items_cents / facts.subtotal_cents)


def refund_breakdown(
    facts: OrderFacts,
    lines: list[tuple[LineFacts, int]],
    *,
    store_fault: bool,
    restocking_fee_cents: int = 0,
    method: E.RefundMethod = E.RefundMethod.ORIGINAL_PAYMENT,
) -> RefundBreakdown:
    """REF-005 / GLOSS-001 refund amount: item price after discounts, plus the tax on those items
    (PAY-005), plus original shipping only when the store is at fault (RET-005), minus fees."""
    items = 0
    for line, qty in lines:
        items += round(line.line_total_cents * qty / line.quantity) if line.quantity else 0
    tax = _prorated_tax(facts, items)
    shipping = facts.shipping_cents if store_fault else 0
    fee = 0 if store_fault else restocking_fee_cents
    notes = ["Tax on refunded items is refunded with them (PAY-005)."]
    if store_fault:
        notes.append("Store at fault: original shipping refunded, no restocking fee (RET-005, RET-009).")
    else:
        notes.append("Change of mind: original shipping is not refunded; return label cost may be deducted (RET-005).")
    return RefundBreakdown(items, tax, shipping, fee, max(0, items + tax + shipping - fee), method, notes)


# ------------------------------------------------------------------------------ refunds ---


def evaluate_refund(
    facts: OrderFacts,
    now: datetime,
    cfg: PolicyConfig = PolicyConfig(),
    reason: E.ReturnReason = E.ReturnReason.CHANGE_OF_MIND,
) -> RefundDecision:
    """REF-001/002/003 + PAY-004 + RET-002/008 + SHIP-006 + DMG-001.

    Precedence follows `v_refund_eligibility` (dispute > prior refund > undelivered > window >
    value), with KB rules the view does not encode layered in.
    """
    reason = E.ReturnReason(reason)
    store_fault = reason in E.STORE_FAULT_REASONS
    since = days_since_delivery(facts, now)
    in_window, window_end, holiday = _within_window(facts, now, cfg)
    over_limit = facts.order_value_cents > cfg.agent_approval_limit_cents

    def result(eligible: bool, verdict: str, policies: list[str], reasons: list[str], **kw) -> RefundDecision:
        return RefundDecision(
            eligible=eligible, verdict=verdict, policy_ids=policies, reasons=reasons, reason=reason,
            order_value_cents=facts.order_value_cents, days_since_delivery=since, window_ends_on=window_end,
            holiday_extension_applied=holiday and since is not None and since > cfg.refund_window_days, **kw,
        )

    if facts.customer_status in ACCOUNT_RESTRICTED:
        return result(False, "blocked_account_restricted", ["ACCT-004", "ESC-001"],
                      ["The account is under review; refunds can't be processed in chat."],
                      next_steps=["Escalate to trust & safety."], escalate=True)
    if facts.has_open_dispute:
        return result(False, "blocked_open_dispute", ["PAY-004"],
                      ["A chargeback is open on this order; the store must not also refund it."],
                      next_steps=["Escalate to the disputes team; do not refund."], escalate=True)
    if facts.has_prior_refund:
        return result(False, "blocked_prior_refund", ["REF-003"],
                      ["This order has already been refunded; only one refund is allowed per order."],
                      next_steps=["Escalate any further refund request for human review."], escalate=True)
    if facts.has_pending_refund_approval:
        return result(False, "pending_human_approval", ["REF-002"],
                      ["A refund request for this order is already waiting for human approval."],
                      next_steps=["Tell the customer it is with a teammate; do not open a duplicate."])
    if facts.status is E.OrderStatus.CANCELLED:
        return result(False, "order_cancelled", ["ORD-001"],
                      ["The order was cancelled; cancellations are refunded in full to the original payment method."],
                      next_steps=["Check the order's refund/payment records for the cancellation refund."])

    if facts.delivered_at is None:
        if facts.any_shipment_lost:
            breakdown = refund_breakdown(facts, [(ln, ln.quantity) for ln in facts.lines], store_fault=True)
            return result(True, "lost_in_transit_needs_human_approval" if over_limit else "lost_in_transit",
                          ["SHIP-006", "REF-002"],
                          ["The carrier reports the package lost in transit; it qualifies for a reship or refund."],
                          next_steps=["Offer reship or refund (SHIP-006)."],
                          agent_can_approve=not over_limit, requires_human_approval=over_limit,
                          escalate=over_limit, estimated_refund=breakdown)
        steps = (["The order hasn't shipped: it can be cancelled for a full refund instead (ORD-001)."]
                 if not facts.any_shipment_shipped
                 else ["Share tracking; once delivered, the 30-day window starts (SHIP-004)."])
        return result(False, "not_yet_delivered", ["REF-001", "GLOSS-001"],
                      ["Refund windows start at carrier-confirmed delivery, and this order hasn't been delivered."],
                      next_steps=steps)

    # Delivered (at least partially).
    if store_fault:
        perishable_lines = [ln for ln in facts.lines if ln.is_perishable]
        if perishable_lines and since is not None and since * 24 > cfg.perishable_claim_window_hours \
                and len(perishable_lines) == len(facts.lines):
            return result(False, "outside_window", ["PROD-002"],
                          ["Spoiled/damaged perishables must be reported within 72 hours of delivery."],
                          next_steps=["Escalate if the customer requests an exception."])
    if not in_window:
        return result(False, "outside_window", ["REF-001", "REF-006"],
                      [f"Delivered {since} days ago; refunds are available within {cfg.refund_window_days} days of delivery."],
                      next_steps=["Decline politely and cite REF-001.",
                                  "Offer a warranty claim if it may be defective (WAR-003), or an exchange where allowed.",
                                  "Escalate if the customer asks for an exception."])

    # Full quantities: items already on a return are exactly what the refund pays for. Double refunds are
    # prevented by REF-003 (has_prior_refund above + uq_refunds_one_per_order), not by line arithmetic.
    eligible_lines = [(ln, ln.quantity) for ln in facts.lines]
    reasons: list[str] = [f"Delivered {since} days ago, within the {cfg.refund_window_days}-day window."]
    policies = ["REF-001", "REF-002"]
    if holiday and since is not None and since > cfg.refund_window_days:
        reasons[0] = f"Holiday purchase: the return window is extended to {window_end.isoformat()}."
        policies.append("RET-008")

    if not store_fault:
        kept = []
        for ln, qty in eligible_lines:
            ok, _, _, why = _line_rule(ln)
            if ok:
                kept.append((ln, qty))
            else:
                reasons.append(f"{ln.title}: {why}")
        if not kept:
            return result(False, "non_returnable", ["RET-002"],
                          reasons[1:] or ["The items are not returnable for a change of mind."],
                          next_steps=["If an item arrived damaged, defective or wrong it is still covered (DMG-001)."])
        if len(kept) < len(eligible_lines):
            policies.append("RET-002")
        eligible_lines = kept

    breakdown = refund_breakdown(facts, eligible_lines, store_fault=store_fault)
    requires_return = not store_fault and not facts.received_return_ids
    evidence = store_fault and reason is not E.ReturnReason.MISSING_ITEM
    next_steps: list[str] = []
    if requires_return:
        next_steps.append("Change of mind: start a return; the refund is issued when the item is received (RET-004).")
    if store_fault:
        policies += ["DMG-001", "DMG-005", "DMG-006"]
        next_steps.append("Store at fault: customer chooses replacement or refund (DMG-006).")
        if evidence:
            next_steps.append("Photos of the item, damage and packaging are required (DMG-005).")
        if reason is E.ReturnReason.MISSING_ITEM:
            next_steps.insert(0, "Check for a split shipment before treating an item as missing (DMG-003).")
            policies.append("DMG-003")
    if over_limit:
        reasons.append(f"Order value ${facts.order_value_cents / 100:,.2f} exceeds the $100 agent approval limit.")
        next_steps.append("Collect details and escalate for human approval (REF-002, ESC-002).")
    return result(True, "eligible_needs_human_approval" if over_limit else "eligible_agent_can_approve",
                  policies, reasons, next_steps=next_steps, agent_can_approve=not over_limit,
                  requires_human_approval=over_limit, escalate=over_limit, requires_return=requires_return,
                  evidence_required=evidence, estimated_refund=breakdown)


# ------------------------------------------------------------------------------ returns ---


def evaluate_return(
    facts: OrderFacts,
    now: datetime,
    cfg: PolicyConfig = PolicyConfig(),
    reason: E.ReturnReason = E.ReturnReason.CHANGE_OF_MIND,
) -> ReturnDecision:
    reason = E.ReturnReason(reason)
    store_fault = reason in E.STORE_FAULT_REASONS
    since = days_since_delivery(facts, now)
    in_window, window_end, holiday = _within_window(facts, now, cfg)
    payer = E.ShippingPayer.STORE if store_fault else E.ShippingPayer.CUSTOMER
    base = dict(days_since_delivery=since, window_ends_on=window_end, return_shipping_payer=payer,
                holiday_extension_applied=holiday and since is not None and since > cfg.refund_window_days)

    if facts.customer_status in ACCOUNT_RESTRICTED:
        return ReturnDecision(False, "blocked_account_restricted", ["ACCT-004"],
                              ["The account is under review."], ["Escalate to trust & safety."], escalate=True, **base)
    if facts.has_open_dispute:
        return ReturnDecision(False, "blocked_open_dispute", ["PAY-004"],
                              ["A chargeback is open on this order."], ["Escalate to the disputes team."],
                              escalate=True, **base)
    if facts.status is E.OrderStatus.CANCELLED:
        return ReturnDecision(False, "order_cancelled", ["ORD-001"], ["The order was cancelled."], **base)
    if facts.delivered_at is None:
        steps = (["Not shipped yet: cancel instead (ORD-001)."] if not facts.any_shipment_shipped
                 else ["Once shipped you can refuse delivery or return it after it arrives (ORD-003)."])
        return ReturnDecision(False, "not_yet_delivered", ["RET-001", "ORD-003"],
                              ["Returns start after carrier-confirmed delivery."], steps, **base)
    if not in_window:
        return ReturnDecision(False, "outside_window", ["RET-001", "REF-006"],
                              [f"Delivered {since} days ago; returns are accepted within {cfg.refund_window_days} days."],
                              ["If it's a defect, a warranty claim may still apply (WAR-003)."], **base)

    lines: list[LineReturnDecision] = []
    for ln in facts.lines:
        remaining = max(0, ln.quantity - ln.returned_quantity)
        ok, conditions, pols, why = _line_rule(ln)
        if store_fault:  # RET-002 key exception: damaged/defective/wrong items are always covered
            ok, why, conditions, pols = True, None, ["photos of item, damage and packaging (DMG-005)"], ["DMG-001", "DMG-005"]
        if remaining == 0:
            ok, why = False, "Already returned."
        lines.append(LineReturnDecision(
            order_item_id=ln.order_item_id, sku=ln.sku, title=ln.title, returnable=ok,
            returnable_quantity=remaining if ok else 0, conditions=conditions,
            restocking_fee_pct_if_opened=0 if store_fault else ln.restocking_fee_pct,
            policy_ids=pols, reason=why))

    eligible = any(ln.returnable for ln in lines)
    if not eligible and lines and all(ln.reason == "Already returned." for ln in lines):
        return ReturnDecision(False, "already_returned", ["RET-004"], ["Every item on this order is already on a return."],
                              ["Share the existing return's status instead (get_order_returns)."], **base)
    policies = sorted({p for ln in lines for p in ln.policy_ids} | {"RET-001", "RET-005"})
    if holiday and since is not None and since > cfg.refund_window_days:
        policies.append("RET-008")
    reasons = [f"Delivered {since} days ago, within the return window (ends {window_end.isoformat()})."]
    steps = ["Store pays return shipping (prepaid label)." if store_fault
             else "Customer pays return shipping for a change of mind (RET-005).",
             "Refund is issued once the return is received (RET-004)."]
    if facts.has_prior_refund:
        reasons.append("This order was already refunded once, so a return can be an exchange but not another refund (REF-003).")
    over = facts.order_value_cents > cfg.agent_approval_limit_cents
    if over:
        steps.append("The refund on receipt will need human approval (order value over $100, REF-002).")
    return ReturnDecision(eligible, "eligible" if eligible else "non_returnable", policies, reasons, steps,
                          agent_can_approve=eligible, requires_human_approval=over,
                          refund_available=not facts.has_prior_refund, lines=lines, **base)


# ------------------------------------------------------------------------------ cancellation


def evaluate_cancellation(facts: OrderFacts, now: datetime, cfg: PolicyConfig = PolicyConfig()) -> CancellationDecision:
    """ORD-001 / ORD-003 / DELAY-003: cancellable only before it ships; full refund to original method."""
    if facts.status is E.OrderStatus.CANCELLED:
        return CancellationDecision(False, "already_cancelled", ["ORD-001"], ["The order is already cancelled."])
    if facts.customer_status in ACCOUNT_RESTRICTED:
        return CancellationDecision(False, "blocked_account_restricted", ["ACCT-004"],
                                    ["The account is under review."], escalate=True)
    if facts.has_open_dispute:
        return CancellationDecision(False, "blocked_open_dispute", ["PAY-004"],
                                    ["A chargeback is open on this order."], escalate=True)
    shipped_states = {E.OrderStatus.SHIPPED, E.OrderStatus.OUT_FOR_DELIVERY, E.OrderStatus.DELIVERED,
                      E.OrderStatus.RETURNED, E.OrderStatus.EXCEPTION}
    if facts.any_shipment_shipped or facts.status in shipped_states:
        return CancellationDecision(
            False, "already_shipped", ["ORD-003"], ["Orders can't be cancelled once they have shipped."],
            ["Refuse the delivery (refunded on receipt) or start a return within 30 days of delivery (ORD-003)."])

    late = days_late(facts, now) or 0
    reasons = ["The order hasn't shipped yet, so it can be cancelled."]
    policies = ["ORD-001"]
    if late > 0:
        reasons.append(f"It is {late} day(s) past the promised date: the customer is entitled to cancel for a full refund (DELAY-003).")
        policies.append("DELAY-003")
    if facts.captured_cents > 0:
        over = facts.order_value_cents > cfg.agent_approval_limit_cents
        steps = ["Full refund to the original payment method - never store credit (DELAY-003, REF-004)."]
        if over:
            steps.append("The cancellation refund needs human approval (order value over $100, ORD-001 step 5).")
        return CancellationDecision(True, "cancellable_refund_needs_approval" if over else "cancellable",
                                    policies + ["REF-004"], reasons, steps, agent_can_approve=not over,
                                    requires_human_approval=over, payment_action="refund_capture",
                                    refund_cents=facts.captured_cents)
    return CancellationDecision(True, "cancellable", policies, reasons,
                                ["Payment was only authorized: the hold is voided, nothing is charged (PAY-003)."],
                                agent_can_approve=True,
                                payment_action="void_authorization" if facts.authorized_only else "none")


# ------------------------------------------------------------------------------ delays ----


def delay_credit_tier(late: int | None, cfg: PolicyConfig = PolicyConfig()) -> int:
    if late is None:
        return 0
    for lo, hi, cents in cfg.delay_tiers:
        if lo <= late <= hi:
            return cents
    return cfg.delay_tiers[-1][2]


def evaluate_delay_credit(facts: OrderFacts, now: datetime, cfg: PolicyConfig = PolicyConfig()) -> DelayCreditDecision:
    """DELAY-001/002/005: $0 / $5 / $15 goodwill store credit by days late; at most one per order."""
    late = days_late(facts, now)
    credit = delay_credit_tier(late, cfg)
    if facts.status is E.OrderStatus.CANCELLED:
        return DelayCreditDecision(False, "order_cancelled", ["DELAY-001", "DELAY-003"],
                                   ["Cancelled orders get a full refund instead of a goodwill credit."], days_late=late)
    if facts.delay_credit_already_given:
        return DelayCreditDecision(False, "already_given", ["DELAY-005"],
                                   ["A delay credit was already applied to this order (max one per order)."],
                                   ["Escalate any further goodwill request."], days_late=late,
                                   already_given=True, escalate=True)
    if late is None or credit == 0:
        return DelayCreditDecision(False, "not_late_enough", ["DELAY-001", "DELAY-002"],
                                   [f"{late or 0} day(s) late; credits start at 3 days late."], days_late=late)
    return DelayCreditDecision(True, "eligible", ["DELAY-001", "DELAY-002", "PROMO-001"],
                               [f"{late} days late -> ${credit / 100:.2f} goodwill store credit."],
                               ["Store credit expires 12 months after issue and isn't redeemable for cash (PROMO-001)."],
                               agent_can_approve=True, days_late=late, credit_cents=credit)
