"""
Audit (Nov 2026) - Stripe webhook handling with production-shaped fixtures.

Differences from tests/test_stripe_webhook.py:
  * Events are real HMAC-signed requests through the real
    stripe.Webhook.construct_event (no mock of signature verification).
  * Subscription.retrieve returns a real stripe.Subscription built with
    construct_from() in the shape the pinned API version returns
    (stripe==15.0.0 -> 2026-03-25.dahlia; same Subscription/Invoice shape as
    basil): no top-level current_period_end, period end lives in
    items.data[].current_period_end, Invoice links its subscription via
    parent.subscription_details.subscription.
  * The resolver is ACTIVE, and outcomes are asserted on the resolved tier
    and account locks, not just on raw columns.
No network: Subscription.retrieve is patched; nothing else Stripe is called.
"""
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import stripe
from werkzeug.security import generate_password_hash

API_VERSION = "2026-03-25.dahlia"
WHSEC = "whsec_audit_webhooks"
FUTURE = int(time.time()) + 20 * 86400
PAST = int(time.time()) - 86400


@pytest.fixture(autouse=True)
def _env():
    with patch("app.ENTITLEMENT_RESOLVER_ACTIVE", True), patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        yield


def live_sub(status, customer, sub_id="sub_audit", cancel_at_period_end=False, cancel_at=None, period_end=FUTURE):
    return stripe.Subscription.construct_from({
        "id": sub_id, "object": "subscription", "customer": customer, "status": status,
        "cancel_at_period_end": cancel_at_period_end, "cancel_at": cancel_at,
        "items": {"object": "list", "data": [{
            "id": "si_audit", "object": "subscription_item",
            "current_period_start": period_end - 30 * 86400, "current_period_end": period_end,
            "price": {"id": "price_audit", "object": "price"}}]},
    }, "sk_test_unused")


def _event(evt_type, obj, evt_id=None, created=None):
    return {"id": evt_id or f"evt_{uuid.uuid4().hex[:12]}", "object": "event", "api_version": API_VERSION,
            "created": created or int(time.time()), "type": evt_type, "livemode": False,
            "data": {"object": obj}}


def checkout_obj(user_id, customer, sub_id="sub_audit"):
    return {"id": "cs_test_audit", "object": "checkout.session", "mode": "subscription", "status": "complete",
            "payment_status": "paid", "customer": customer, "subscription": sub_id,
            "metadata": {"user_id": str(user_id)}, "ui_mode": "hosted_page"}


def sub_obj(customer, status="active", sub_id="sub_audit", **kw):
    return {"id": sub_id, "object": "subscription", "customer": customer, "status": status,
            "cancel_at_period_end": kw.get("cancel_at_period_end", False), "cancel_at": kw.get("cancel_at"),
            "items": {"object": "list", "data": [{"id": "si_audit", "object": "subscription_item",
                                                  "current_period_end": kw.get("period_end", FUTURE)}]}}


def invoice_failed_obj(customer, sub_id="sub_audit"):
    return {"id": "in_audit", "object": "invoice", "customer": customer, "status": "open",
            "billing_reason": "subscription_cycle",
            "parent": {"type": "subscription_details", "subscription_details": {"subscription": sub_id}}}


def post(client, event, live=None, retrieve_error=None):
    body = json.dumps(event, separators=(",", ":")).encode()
    ts = int(time.time())
    sig = hmac.new(WHSEC.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    kw = {"side_effect": retrieve_error} if retrieve_error else {"return_value": live}
    with patch.object(stripe.Subscription, "retrieve", **kw) as r:
        resp = client.post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={ts},v1={sig}",
                                                                  "Content-Type": "application/json"})
    return resp, r


@pytest.fixture
def user(db_conn):
    made = []

    def _make(fallback="basic", customer=None, status=None, n_accounts=2, trial_days=None):
        cur = db_conn.cursor()
        now = datetime.utcnow()
        cur.execute("INSERT INTO users (email,password,created_at,verified,fallback_entitlement,stripe_customer_id,"
                    "stripe_subscription_status,trial_started_at,trial_ends_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (f"wh_{uuid.uuid4().hex[:6]}@example.com", generate_password_hash("x"), "2026-01-01", 1, fallback,
                     customer, status, (now - timedelta(days=5)).isoformat(" ") if trial_days else None,
                     (now + timedelta(days=trial_days)).isoformat(" ") if trial_days else None))
        uid = cur.lastrowid
        for i in range(n_accounts):
            cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                        (f"A{i}", 10.0, "current", 1, uid, 1))
        made.append(uid)
        return uid

    yield _make
    for uid in made:
        db_conn.execute("DELETE FROM accounts WHERE user_id=?", (uid,))
        db_conn.execute("DELETE FROM analytics_events WHERE user_id=?", (uid,))
        db_conn.execute("DELETE FROM users WHERE id=?", (uid,))


def tier(db_conn, uid):
    import app as app_mod
    return app_mod.get_entitlement(dict(db_conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()))["tier"]


def locked(db_conn, uid):
    return db_conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id=? AND is_locked=1", (uid,)).fetchone()[0]


def processed(db_conn, evt_id):
    return db_conn.execute("SELECT 1 FROM processed_stripe_events WHERE event_id=?", (evt_id,)).fetchone() is not None


# ── happy paths ──────────────────────────────────────────────────────────────
def test_checkout_completed_activates_pro_and_unlocks(client, db_conn, user):
    uid = user(n_accounts=3)
    db_conn.execute("UPDATE accounts SET is_locked=1 WHERE user_id=? AND name!='A0'", (uid,))
    ev = _event("checkout.session.completed", checkout_obj(uid, "cus_wh1"))
    resp, r = post(client, ev, live_sub("active", "cus_wh1"))
    assert resp.status_code == 200 and r.called
    row = db_conn.execute("SELECT stripe_customer_id, stripe_subscription_status, stripe_current_period_end, is_pro "
                          "FROM users WHERE id=?", (uid,)).fetchone()
    assert (row[0], row[1], row[3]) == ("cus_wh1", "active", 1) and row[2]
    assert tier(db_conn, uid) == "pro" and locked(db_conn, uid) == 0 and processed(db_conn, ev["id"])


def test_cancel_at_period_end_keeps_pro_until_end_then_falls_back(client, db_conn, user):
    uid = user(customer="cus_wh2", status="active", n_accounts=3)
    resp, _ = post(client, _event("customer.subscription.updated", sub_obj("cus_wh2", cancel_at_period_end=True, cancel_at=FUTURE)),
                   live_sub("active", "cus_wh2", cancel_at_period_end=True, cancel_at=FUTURE))
    assert resp.status_code == 200 and tier(db_conn, uid) == "pro"
    # period has now passed but the terminal webhook hasn't arrived yet
    db_conn.execute("UPDATE users SET stripe_current_period_end=? WHERE id=?",
                    ((datetime.utcnow() - timedelta(hours=1)).isoformat(" "), uid))
    assert tier(db_conn, uid) == "basic"


def test_past_due_retains_access(client, db_conn, user):
    uid = user(customer="cus_wh3", status="active")
    resp, _ = post(client, _event("customer.subscription.updated", sub_obj("cus_wh3", "past_due")), live_sub("past_due", "cus_wh3"))
    assert resp.status_code == 200 and tier(db_conn, uid) == "pro"


def test_deleted_falls_back_and_locks(client, db_conn, user):
    uid = user(fallback="legacy_free", customer="cus_wh4", status="active", n_accounts=5)
    resp, _ = post(client, _event("customer.subscription.deleted", sub_obj("cus_wh4", "canceled")),
                   live_sub("canceled", "cus_wh4", period_end=PAST))
    assert resp.status_code == 200 and tier(db_conn, uid) == "legacy_free" and locked(db_conn, uid) == 2


def test_deleted_when_subscription_already_gone_resolves_canceled(client, db_conn, user):
    uid = user(customer="cus_wh5", status="active")
    resp, _ = post(client, _event("customer.subscription.deleted", sub_obj("cus_wh5", "canceled")),
                   retrieve_error=stripe.InvalidRequestError("No such subscription", "id"))
    assert resp.status_code == 200 and tier(db_conn, uid) == "basic"


def test_payment_failed_is_recorded_without_changing_state(client, db_conn, user):
    uid = user(customer="cus_wh6", status="active")
    ev = _event("invoice.payment_failed", invoice_failed_obj("cus_wh6"))
    resp, r = post(client, ev, live_sub("active", "cus_wh6"))
    assert resp.status_code == 200 and not r.called and processed(db_conn, ev["id"])
    assert tier(db_conn, uid) == "pro"


# ── duplicates, ordering, failures ───────────────────────────────────────────
def test_duplicate_event_is_a_noop_even_if_live_state_changed(client, db_conn, user):
    uid = user(customer="cus_wh7", status="active")
    ev = _event("customer.subscription.updated", sub_obj("cus_wh7"))
    post(client, ev, live_sub("active", "cus_wh7"))
    resp, r = post(client, ev, live_sub("canceled", "cus_wh7"))   # redelivery
    assert resp.status_code == 200 and not r.called and tier(db_conn, uid) == "pro"


def test_out_of_order_old_update_after_delete_stays_canceled(client, db_conn, user):
    uid = user(customer="cus_wh8", status="active")
    t = int(time.time())
    post(client, _event("customer.subscription.deleted", sub_obj("cus_wh8", "canceled"), created=t),
         live_sub("canceled", "cus_wh8", period_end=PAST))
    resp, _ = post(client, _event("customer.subscription.updated", sub_obj("cus_wh8", "active"), created=t - 60),
                   live_sub("canceled", "cus_wh8", period_end=PAST))   # live state is what counts
    assert resp.status_code == 200 and tier(db_conn, uid) == "basic"


def test_equal_timestamps_resolve_by_live_state(client, db_conn, user):
    uid = user(customer="cus_wh9", status="active")
    t = int(time.time())
    post(client, _event("customer.subscription.updated", sub_obj("cus_wh9", "past_due"), created=t), live_sub("active", "cus_wh9"))
    post(client, _event("customer.subscription.updated", sub_obj("cus_wh9", "active"), created=t), live_sub("active", "cus_wh9"))
    assert db_conn.execute("SELECT stripe_subscription_status FROM users WHERE id=?", (uid,)).fetchone()[0] == "active"


def test_retrieve_failure_returns_5xx_and_is_retried(client, db_conn, user):
    uid = user(customer="cus_wh10", status="active")
    ev = _event("customer.subscription.updated", sub_obj("cus_wh10", "canceled"))
    resp, _ = post(client, ev, retrieve_error=stripe.APIConnectionError("network down"))
    assert resp.status_code == 500 and not processed(db_conn, ev["id"]) and tier(db_conn, uid) == "pro"
    resp2, _ = post(client, ev, live_sub("canceled", "cus_wh10", period_end=PAST))
    assert resp2.status_code == 200 and processed(db_conn, ev["id"]) and tier(db_conn, uid) == "basic"


def test_unknown_customer_is_acknowledged(client, db_conn):
    ev = _event("customer.subscription.updated", sub_obj("cus_nobody"))
    resp, _ = post(client, ev, live_sub("active", "cus_nobody"))
    assert resp.status_code == 200


def test_active_status_without_period_end_is_rejected_not_committed(client, db_conn, user):
    uid = user(customer="cus_wh11", status="active")
    bad = stripe.Subscription.construct_from({"id": "sub_audit", "object": "subscription", "customer": "cus_wh11",
                                              "status": "active", "cancel_at_period_end": False,
                                              "items": {"object": "list", "data": []}}, "sk_test_unused")
    ev = _event("customer.subscription.updated", sub_obj("cus_wh11"))
    resp, _ = post(client, ev, bad)
    assert resp.status_code == 500 and not processed(db_conn, ev["id"])


# ── F-21 regression, end to end: hijack attempt, then the payer's webhook ────
def test_hijacked_session_then_cancel_webhook_reaches_the_payer(app, client, db_conn, user):
    """Before F-21 was fixed, /billing/success copied the payer's customer id onto
    the hijacker's row, so the payer's later cancellation landed on the hijacker
    (webhook looks users up by stripe_customer_id). Now the success page writes
    nothing, so there is only one row with that customer id."""
    hijacker = user(customer=None)                              # older account (lower id)
    payer = user(customer="cus_shared", status="active")
    hc = app.test_client()
    with hc.session_transaction() as s:
        s["_user_id"], s["_fresh"] = str(hijacker), True
    paid = stripe.checkout.Session.construct_from(
        {"id": "cs_payer", "object": "checkout.session", "payment_status": "paid", "status": "complete",
         "customer": "cus_shared", "subscription": "sub_audit", "metadata": {"user_id": str(payer)}}, None)
    with patch.object(stripe.checkout.Session, "retrieve", return_value=paid), app.app_context():
        hc.get("/billing/success?session_id=cs_payer")
    assert db_conn.execute("SELECT COUNT(*) FROM users WHERE stripe_customer_id='cus_shared'").fetchone()[0] == 1

    resp, _ = post(client, _event("customer.subscription.updated", sub_obj("cus_shared", cancel_at_period_end=True, cancel_at=FUTURE)),
                   live_sub("active", "cus_shared", cancel_at_period_end=True, cancel_at=FUTURE))
    assert resp.status_code == 200
    payer_row = db_conn.execute("SELECT stripe_cancel_at_period_end FROM users WHERE id=?", (payer,)).fetchone()[0]
    assert payer_row == 1, "the payer's own cancellation was not recorded on the payer"
    assert tier(db_conn, hijacker) != "pro", "the non-paying account was granted Pro"
