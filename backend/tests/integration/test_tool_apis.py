"""Tool APIs over HTTP against PostgreSQL loaded with the `_DB` eval fixtures (ORD-100001..100011)."""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import new_key, scalar

pytestmark = pytest.mark.db

# Fixture owners (customer_id): 1 Jordan (100001, 100007), 2 Priya (100002, 100008), 3 Marcus (100003, 100009,
# 100011), 4 Sofia (100004, 100010), 5 Dylan (100005), 6 Amara (100006).


# ------------------------------------------------------------------------------ auth -------


async def test_order_verification_login_acct001(client):
    r = await client.post("/auth/token", json={"order_number": "ORD-100001", "email": "JORDAN.LEE@example.com"})
    assert r.status_code == 200 and r.json()["customer_id"] == "CUST1001"
    assert r.json()["scopes"] == ["agent:chat", "agent:read"]
    bad = await client.post("/auth/token", json={"order_number": "ORD-100001", "email": "priya.shah@example.com"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "VERIFICATION_FAILED"


async def test_customer_tokens_cannot_call_tool_apis(client, auth):
    r = await client.get("/orders/ORD-100001", headers=auth.customer(1))
    assert r.status_code == 403 and r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"


async def test_missing_and_garbage_tokens(client):
    assert (await client.get("/orders/ORD-100001")).status_code == 401
    r = await client.get("/orders/ORD-100001", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "TOKEN_INVALID"


async def test_ownership_returns_404_for_other_customers_orders(client, auth):
    r = await client.get("/orders/ORD-100002", headers=auth.agent(1))
    assert r.status_code == 404 and r.json()["error"]["code"] == "ORDER_NOT_FOUND"
    r = await client.get("/customers/CUST1002", headers=auth.agent(1))
    assert r.status_code == 404
    assert (await client.get("/orders/ORD-100002", headers=auth.staff(3))).status_code == 200


async def test_error_envelope_has_request_id_and_echoes_header(client, auth):
    r = await client.get("/orders/ORD-999999", headers={**auth.agent(1), "X-Request-ID": "trace-abc-12345"})
    body = r.json()["error"]
    assert r.status_code == 404 and body["request_id"] == "trace-abc-12345"
    assert r.headers["x-request-id"] == "trace-abc-12345"
    bad = await client.get("/orders/not-an-order", headers=auth.agent(1))
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"


# ------------------------------------------------------------------------------ reads ------


async def test_customer_profile_masks_pii(client, auth):
    d = (await client.get("/customers/me", headers=auth.agent(1))).json()
    assert d["customer_id"] == "CUST1001" and d["email_masked"] == "j***@example.com"
    assert "email" not in d and "phone" not in d and "password_hash" not in d
    acct = (await client.get("/customers/me/account", headers=auth.agent(1))).json()
    assert acct["store_credit_balance"]["display"] == "$15.00"
    assert acct["payment_methods"][0]["display"] == "Visa ending 4242"


async def test_orders_list_pagination_filter_sort(client, auth):
    d = (await client.get("/customers/CUST1003/orders", headers=auth.agent(3), params={"page_size": 2})).json()
    assert d["total"] == 3 and len(d["items"]) == 2 and d["has_next"]
    by_value = (await client.get("/customers/me/orders", headers=auth.agent(3), params={"sort": "-order_value"})).json()
    values = [o["order_value"]["amount_cents"] for o in by_value["items"]]
    assert values == sorted(values, reverse=True)
    shipped = (await client.get("/customers/me/orders", headers=auth.agent(3), params={"status": "shipped"})).json()
    assert [o["order_number"] for o in shipped["items"]] == ["ORD-100009"]
    bad = await client.get("/customers/me/orders", headers=auth.agent(3), params={"sort": "password"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_SORT"


async def test_order_detail_status_items_history_invoice(client, auth):
    h = auth.agent(4)
    d = (await client.get("/orders/ORD-100004", headers=h)).json()
    assert d["order_value"]["display"] == "$55.00" and d["discount"]["display"] == "$5.00" and len(d["items"]) == 2
    s = (await client.get("/orders/ORD-100004/status", headers=h)).json()
    assert s["status"] == "delivered" and "SHIP-007" in s["next_step"]
    hist = (await client.get("/orders/ORD-100004/history", headers=h)).json()
    assert [e["status"] for e in hist] == ["placed", "shipped", "delivered"] and hist[0]["source"] == "derived"
    inv = (await client.get("/orders/ORD-100004/invoice", headers=h)).json()
    assert inv["invoice_number"] == "INV-100004" and inv["total"]["display"] == "$59.40"


async def test_tracking_split_shipment_dmg003(client, auth):
    d = (await client.get("/orders/ORD-100009/tracking", headers=auth.agent(3))).json()
    assert d["split_shipment"] and "DMG-003" in d["policy_ids"]
    statuses = sorted(s["status"] for s in d["shipments"])
    assert statuses == ["delivered", "in_transit"]
    assert all(s["tracking_url"].startswith("https://www.fedex.com/") for s in d["shipments"])


async def test_payment_shows_declined_and_pending_authorization(client, auth):
    d = (await client.get("/orders/ORD-100005/payment", headers=auth.agent(5))).json()
    assert d["authorization_pending"] and {"PAY-002", "PAY-003"} <= set(d["policy_ids"])
    assert any(e["failure_reason"] == "avs_mismatch" for e in d["events"])


EVAL_REFUND_VERDICTS = [
    (1, "ORD-100001", "change_of_mind", "eligible_agent_can_approve"),   # eval 1: start return, refund on receipt
    (3, "ORD-100003", "damaged", "pending_human_approval"),             # eval 7: $140 lamp, already escalated
    (1, "ORD-100007", "change_of_mind", "blocked_prior_refund"),        # eval 4 / REF-003
    (2, "ORD-100008", "change_of_mind", "lost_in_transit"),             # SHIP-006
    (3, "ORD-100009", "change_of_mind", "eligible_needs_human_approval"),  # $260 > $100
    (4, "ORD-100010", "change_of_mind", "pending_human_approval"),      # eval 5: laptop return queued (REF-002)
    (3, "ORD-100011", "not_as_described", "blocked_open_dispute"),      # eval 17 / PAY-004
    (5, "ORD-100005", "change_of_mind", "not_yet_delivered"),
]


@pytest.mark.parametrize(("cid", "order", "reason", "verdict"), EVAL_REFUND_VERDICTS)
async def test_refund_eligibility_eval_cases(client, auth, cid, order, reason, verdict):
    r = await client.get(f"/orders/{order}/refund-eligibility", headers=auth.agent(cid), params={"reason": reason})
    assert r.status_code == 200 and r.json()["verdict"] == verdict


async def test_eval2_31_days_follows_ret008_when_in_season_and_ref006_otherwise(app, client, auth):
    """Fixture dates are relative to today; ORD-100002 is ordered 35 days ago. In Oct-Dec that is a
    holiday purchase (RET-008 extends the window) - otherwise it is the eval-2 decline (REF-006)."""
    settings = app.state.container.settings
    placed_month = await scalar(app.state.container.engine,
                                "SELECT EXTRACT(MONTH FROM placed_at) FROM orders WHERE order_number='ORD-100002'")
    original = settings.holiday_return_extension
    try:
        settings.holiday_return_extension = False
        off = (await client.get("/orders/ORD-100002/refund-eligibility", headers=auth.agent(2))).json()
        settings.holiday_return_extension = True
        on = (await client.get("/orders/ORD-100002/refund-eligibility", headers=auth.agent(2))).json()
    finally:
        settings.holiday_return_extension = original
    assert off["verdict"] == "outside_window" and "REF-006" in off["policy_ids"] and off["days_since_delivery"] == 31
    expected_on = "eligible_agent_can_approve" if int(placed_month) >= 10 else "outside_window"
    assert on["verdict"] == expected_on


async def test_cancellation_and_delay_eligibility(client, auth):
    c = (await client.get("/orders/ORD-100005/cancellation-eligibility", headers=auth.agent(5))).json()
    assert c["eligible"] and c["payment_action"] == "void_authorization"
    shipped = (await client.get("/orders/ORD-100009/cancellation-eligibility", headers=auth.agent(3))).json()
    assert shipped["verdict"] == "already_shipped" and shipped["policy_ids"] == ["ORD-003"]
    d = (await client.get("/orders/ORD-100004/delivery-estimate", headers=auth.agent(4))).json()
    assert d["days_late"] == 4 and d["delay_credit"]["credit"]["display"] == "$5.00"  # eval 11


async def test_get_endpoints_are_read_only(app, client, auth):
    before = await scalar(app.state.container.engine, "SELECT COUNT(*) FROM refunds")
    for path in ("refund-eligibility", "return-eligibility", "cancellation-eligibility", "delivery-estimate"):
        assert (await client.get(f"/orders/ORD-100001/{path}", headers=auth.agent(1))).status_code == 200
    assert await scalar(app.state.container.engine, "SELECT COUNT(*) FROM refunds") == before


async def test_products_and_kb(client, auth):
    h = auth.agent(1)
    d = (await client.get("/products", headers=h, params={"q": "laptop"})).json()
    assert d["items"][0]["sku"] == "LAPTOP-14" and d["items"][0]["restocking_fee_pct"] == 15
    assert (await client.get("/products/EARR-001", headers=h)).json()["final_sale"] is True
    k = (await client.get("/kb/search", headers=h, params={"q": "refund window 30 days"})).json()
    assert k["results"][0]["policy_id"].startswith(("REF", "RET"))
    a = (await client.get("/kb/articles/REF-002", headers=h)).json()
    assert "$100" in a["body"] and a["agent_reference_only"] is False


# ------------------------------------------------------------------------------ writes -----


async def test_writes_require_scope_and_idempotency_key(client, auth):
    r = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1),
                          json={"reason": "change_of_mind", "resolution": "refund"})
    assert r.status_code == 403
    r = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1, "returns:write"),
                          json={"reason": "change_of_mind", "resolution": "refund"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


async def test_return_then_refund_on_receipt_full_lifecycle(app, client, auth):
    key = new_key()
    body = {"reason": "change_of_mind", "resolution": "refund"}
    r = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1, "returns:write", key=key), json=body)
    assert r.status_code == 201
    ret = r.json()
    assert ret["rma_number"].startswith("RMA-") and ret["return_shipping_payer"] == "customer"
    assert ret["estimated_refund"]["display"] == "$64.80"  # $60 + $4.80 tax (PAY-005), no shipping (RET-005)

    replay = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1, "returns:write", key=key), json=body)
    assert replay.status_code == 201 and replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["rma_number"] == ret["rma_number"]
    reused = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1, "returns:write", key=key),
                               json={**body, "reason": "wrong_size"})
    assert reused.status_code == 422 and reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    early = await client.post("/orders/ORD-100001/refunds", headers=auth.agent(1, "refunds:write", key=new_key()),
                              json={"reason": "change_of_mind"})
    assert early.json()["error"]["code"] == "RETURN_NOT_YET_RECEIVED"
    assert early.json()["error"]["details"]["rma_number"] == ret["rma_number"]

    eng = app.state.container.engine
    async with eng.begin() as conn:  # the warehouse receives the parcel
        from sqlalchemy import text
        await conn.execute(text("UPDATE returns SET status='received', received_at=now() WHERE rma_number=:r"),
                           {"r": ret["rma_number"]})
    r = await client.post("/orders/ORD-100001/refunds", headers=auth.agent(1, "refunds:write", key=new_key()),
                          json={"reason": "change_of_mind"})
    assert r.status_code == 201
    d = r.json()
    assert d["outcome"] == "refund_issued" and d["refund"]["amount"]["display"] == "$64.80"
    assert d["refund"]["approved_by"] == "ai_agent" and "3-5 business days" in d["refund"]["expected_posting"]
    assert await scalar(eng, "SELECT status FROM returns WHERE rma_number=:r", r=ret["rma_number"]) == "completed"
    second = await client.post("/orders/ORD-100001/refunds", headers=auth.agent(1, "refunds:write", key=new_key()),
                               json={"reason": "change_of_mind"})
    assert second.json()["error"]["code"] == "REFUND_BLOCKED_PRIOR_REFUND"
    audits = await scalar(eng, "SELECT COUNT(*) FROM audit_logs WHERE action IN ('return.create','refund.create')")
    assert audits == 2


async def test_over_100_refund_goes_to_human_approval_then_staff_executes(app, client, auth):
    eng = app.state.container.engine
    r = await client.post("/orders/ORD-100009/returns", headers=auth.agent(3, "returns:write", key=new_key()),
                          json={"reason": "change_of_mind", "resolution": "refund",
                                "items": [{"order_item_id": 11, "quantity": 1, "condition": "new"}]})
    assert r.status_code == 201
    from sqlalchemy import text
    async with eng.begin() as conn:
        await conn.execute(text("UPDATE returns SET status='received' WHERE rma_number=:r"), {"r": r.json()["rma_number"]})
    req = await client.post("/orders/ORD-100009/refunds", headers=auth.agent(3, "refunds:write", key=new_key()),
                            json={"reason": "change_of_mind"})
    assert req.status_code == 202
    d = req.json()
    assert d["outcome"] == "pending_human_approval" and d["ticket_number"].startswith("TKT-3")
    assert await scalar(eng, "SELECT COUNT(*) FROM refunds WHERE order_id=9") == 0

    low = await client.post(f"/approvals/{d['approval_id']}/decision", headers=auth.staff(1), json={"decision": "approve"})
    assert low.status_code == 403 and low.json()["error"]["code"] == "APPROVAL_LIMIT_EXCEEDED"  # $100 limit
    ok = await client.post(f"/approvals/{d['approval_id']}/decision", headers=auth.staff(3), json={"decision": "approve"})
    assert ok.status_code == 200 and ok.json()["refund"]["approved_by"] == "staff"
    assert ok.json()["refund"]["amount"]["display"] == d["amount"]["display"]
    again = await client.post(f"/approvals/{d['approval_id']}/decision", headers=auth.staff(3), json={"decision": "approve"})
    assert again.json()["error"]["code"] == "APPROVAL_NOT_PENDING"


async def test_concurrent_refunds_on_one_order_issue_exactly_one(app, client, auth):
    from sqlalchemy import text
    eng = app.state.container.engine
    r = await client.post("/orders/ORD-100001/returns", headers=auth.agent(1, "returns:write", key=new_key()),
                          json={"reason": "change_of_mind", "resolution": "refund"})
    async with eng.begin() as conn:
        await conn.execute(text("UPDATE returns SET status='received' WHERE rma_number=:r"), {"r": r.json()["rma_number"]})
    results = await asyncio.gather(*[
        client.post("/orders/ORD-100001/refunds", headers=auth.agent(1, "refunds:write", key=new_key()),
                    json={"reason": "change_of_mind"}) for _ in range(4)])
    assert sorted(r.status_code for r in results).count(201) == 1
    assert await scalar(eng, "SELECT COUNT(*) FROM refunds WHERE order_id=1") == 1


async def test_cancel_unshipped_order_voids_authorization(app, client, auth):
    r = await client.post("/orders/ORD-100005/cancellation", headers=auth.agent(5, "orders:cancel", key=new_key()),
                          json={"reason": "It is taking too long", "delay_related": True})
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "cancelled" and d["refund_outcome"] == "authorization_voided" and "DELAY-003" in d["policy_ids"]
    eng = app.state.container.engine
    assert await scalar(eng, "SELECT COUNT(*) FROM payments WHERE order_id=5 AND txn_type='void'") == 1
    again = await client.post("/orders/ORD-100005/cancellation", headers=auth.agent(5, "orders:cancel", key=new_key()),
                              json={"reason": "again"})
    assert again.json()["error"]["code"] == "CANCEL_ALREADY_CANCELLED"


async def test_delay_credit_once_per_order(client, auth):
    first = await client.post("/orders/ORD-100004/delay-credits", headers=auth.agent(4, "credits:write", key=new_key()))
    assert first.status_code == 201 and first.json()["amount"]["display"] == "$5.00"
    second = await client.post("/orders/ORD-100004/delay-credits", headers=auth.agent(4, "credits:write", key=new_key()))
    assert second.status_code == 422 and second.json()["error"]["code"] == "DELAY_CREDIT_ALREADY_GIVEN"


async def test_store_fault_refund_requires_photo_evidence(client, auth):
    r = await client.post("/orders/ORD-100006/refunds", headers=auth.agent(6, "refunds:write", key=new_key()),
                          json={"reason": "damaged"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "EVIDENCE_REQUIRED"


async def test_ticket_with_claim_and_repeat_contact_escalation(client, auth):
    r = await client.post("/support-tickets", headers=auth.agent(1), json={
        "category": "damaged", "subject": "Wrong item received", "description": "I got a red shirt, ordered blue",
        "order_number": "ORD-100001", "claim": {"type": "wrong_item", "order_item_id": 1}, "policy_id": "DMG-002"})
    assert r.status_code == 201 and r.json()["claim_number"].startswith("CLM-")
    # TKT-9001 (ORD-100006, shipping) already exists with contact_count=1 -> 2 -> 3 escalates (ESC-005).
    body = {"category": "shipping", "subject": "Still missing", "description": "Package never arrived",
            "order_number": "ORD-100006"}
    second = (await client.post("/support-tickets", headers=auth.agent(6), json=body)).json()
    third = (await client.post("/support-tickets", headers=auth.agent(6), json=body)).json()
    assert second["ticket_number"] == third["ticket_number"] == "TKT-9001"
    assert (second["contact_count"], second["escalated"]) == (2, False)
    assert (third["contact_count"], third["escalated"], third["status"]) == (3, True, "escalated")
