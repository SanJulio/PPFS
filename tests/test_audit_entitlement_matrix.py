"""
Audit (Nov 2026) - entitlement matrix, resolver ACTIVE (as in production
since 2026-09-22). Fills gaps around the existing entitlement tests:
expired and extended trials, a lapsed scheduled cancellation, past_due,
lock reconciliation on the very first request, the forecast horizon on
every surface that has one, Pro-gated create vs edit routes, Plan wording,
and what /billing/success does before any webhook arrives.
"""
import json
import re
import urllib.parse
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import stripe
from werkzeug.security import generate_password_hash

from tests.conftest import CSRF_TOKEN


def _now():
    return datetime.utcnow().replace(microsecond=0)


def _ts(dt):
    return dt.isoformat(sep=" ") if dt else None


# tier -> (users columns, expected resolved tier, account_limit, forecast_days, pro_features)
TIERS = {
    "legacy_free":    ({"fallback_entitlement": "legacy_free"}, "legacy_free", 3, 90, False),
    "basic":          ({"fallback_entitlement": "basic"}, "basic", 1, 30, False),
    "trialing":       ({"fallback_entitlement": "basic", "trial_started_at": -5, "trial_ends_at": 25}, "trialing", None, 90, True),
    "pro":            ({"fallback_entitlement": "basic", "stripe_subscription_status": "active"}, "pro", None, 90, True),
    "expired_trial":  ({"fallback_entitlement": "basic", "trial_started_at": -31, "trial_ends_at": -1}, "basic", 1, 30, False),
    "extended_trial": ({"fallback_entitlement": "basic", "trial_started_at": -40, "trial_ends_at": 20,
                        "feedback_extension_granted_at": -10}, "trialing", None, 90, True),
    "pro_past_due":   ({"fallback_entitlement": "basic", "stripe_subscription_status": "past_due"}, "pro", None, 90, True),
    "pro_cancel_lapsed": ({"fallback_entitlement": "legacy_free", "stripe_subscription_status": "active",
                           "stripe_cancel_at_period_end": 1, "stripe_current_period_end": -1}, "legacy_free", 3, 90, False),
}


@pytest.fixture(autouse=True)
def _resolver_active():
    with patch("app.ENTITLEMENT_RESOLVER_ACTIVE", True):
        yield


@pytest.fixture
def tier_user(app, db_conn):
    made = []

    def _make(tier, n_accounts=1):
        cols, *_ = TIERS[tier]
        now = _now()
        vals = {k: (_ts(now + timedelta(days=v)) if isinstance(v, int) and k.endswith(("_at", "_end")) else v)
                for k, v in cols.items()}
        email = f"tier_{tier}_{uuid.uuid4().hex[:6]}@example.com"
        names = ["email", "password", "created_at", "verified", "onboarding_dismissed"] + list(vals)
        cur = db_conn.cursor()
        cur.execute(f"INSERT INTO users ({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                    [email, generate_password_hash("x"), "2026-01-01", 1, 1] + list(vals.values()))
        uid = cur.lastrowid
        for i in range(n_accounts):
            cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                        (f"Acc{i + 1}", 100.0 * (i + 1), "current" if i == 0 else "savings", 1, uid, 1))
        made.append(uid)
        c = app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
            s["csrf_token"] = CSRF_TOKEN
        return uid, c

    yield _make
    for uid in made:
        for t in ("transactions", "accounts", "scheduled_expenses", "income", "savings_rules", "future_events",
                  "investments", "investment_updates", "goals", "goal_contributions", "analytics_events"):
            db_conn.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
        db_conn.execute("DELETE FROM users WHERE id=?", (uid,))


def _get(app, c, path):
    # fresh app context per request so each one resolves the user from its
    # own session cookie (see F-14)
    with app.app_context():
        return c.get(path)


def _post(app, c, path, data):
    with app.app_context():
        return c.post(path, data={**data, "csrf_token": CSRF_TOKEN})


def _locked_names(db_conn, uid):
    return sorted(r[0] for r in db_conn.execute("SELECT name FROM accounts WHERE user_id=? AND is_locked=1", (uid,)))


# ── resolver output ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("tier", list(TIERS))
def test_resolver_output(app, db_conn, tier_user, tier):
    import app as app_mod
    uid, _ = tier_user(tier)
    row = dict(db_conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    ent = app_mod.get_entitlement(row)
    _, exp_tier, limit, days, pro = TIERS[tier]
    assert (ent["tier"], ent["account_limit"], ent["forecast_days"], ent["pro_features"]) == (exp_tier, limit, days, pro)


# ── locks reconciled on the very first request ───────────────────────────────
EXPECTED_LOCKED_WITH_4 = {"legacy_free": ["Acc4"], "basic": ["Acc2", "Acc3", "Acc4"], "trialing": [], "pro": [],
                          "expired_trial": ["Acc2", "Acc3", "Acc4"], "extended_trial": [], "pro_past_due": [],
                          "pro_cancel_lapsed": ["Acc4"]}


@pytest.mark.parametrize("tier", list(TIERS))
def test_first_request_reconciles_locks_oldest_kept(app, db_conn, tier_user, tier):
    uid, c = tier_user(tier, n_accounts=4)
    assert _locked_names(db_conn, uid) == []
    assert _get(app, c, "/").status_code == 200
    assert _locked_names(db_conn, uid) == EXPECTED_LOCKED_WITH_4[tier]


def test_extension_after_expiry_unlocks_on_next_request(app, db_conn, tier_user):
    uid, c = tier_user("expired_trial", n_accounts=3)
    _get(app, c, "/")
    assert _locked_names(db_conn, uid) == ["Acc2", "Acc3"]
    db_conn.execute("UPDATE users SET trial_ends_at=?, feedback_extension_granted_at=? WHERE id=?",
                    (_ts(_now() + timedelta(days=30)), _ts(_now()), uid))
    _get(app, c, "/")
    assert _locked_names(db_conn, uid) == []


# ── account limit on add-account ─────────────────────────────────────────────
@pytest.mark.parametrize("tier,start,allowed", [
    ("legacy_free", 2, True), ("legacy_free", 3, False), ("basic", 1, False), ("basic", 0, True),
    ("trialing", 6, True), ("pro", 6, True), ("expired_trial", 1, False), ("extended_trial", 6, True)])
def test_add_account_limit(app, db_conn, tier_user, tier, start, allowed):
    uid, c = tier_user(tier, n_accounts=start)
    _get(app, c, "/")  # reconcile first, as a real browser would
    _post(app, c, "/settings/add-account", {"name": "New", "type": "current", "balance": "1"})
    n = db_conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id=?", (uid,)).fetchone()[0]
    assert n == start + (1 if allowed else 0)


def test_locked_accounts_do_not_count_toward_limit(app, db_conn, tier_user):
    """legacy_free with 4 accounts -> 1 locked, 3 usable: still at the limit."""
    uid, c = tier_user("legacy_free", n_accounts=4)
    _get(app, c, "/")
    _post(app, c, "/settings/add-account", {"name": "New", "type": "current", "balance": "1"})
    assert db_conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id=?", (uid,)).fetchone()[0] == 4


# ── forecast horizon on every surface ────────────────────────────────────────
@pytest.mark.parametrize("tier", ["legacy_free", "basic", "trialing", "pro", "expired_trial"])
def test_horizon_snapshot_and_forecast(app, tier_user, tier):
    import html, json
    uid, c = tier_user(tier)
    days = TIERS[tier][3]
    assert _get(app, c, "/api/snapshot?days=90").get_json()["days"] == days
    body = _get(app, c, "/forecast").get_data(as_text=True)
    snaps = json.loads(html.unescape(re.search(r"data-snapshots='([^']*)'", body).group(1)))
    from datetime import date
    # the list starts with today's snapshot, then one per day up to the horizon
    assert len(snaps) == days + 1
    assert snaps[-1]["date"] == (date.today() + timedelta(days=days)).isoformat()


@pytest.mark.parametrize("tier", ["basic", "legacy_free"])
def test_horizon_calendar(app, db_conn, tier_user, tier):
    """A bill 45 days out shows on Calendar for a 90-day tier, not for Basic."""
    import json
    from datetime import date
    uid, c = tier_user(tier)
    target = date.today() + timedelta(days=45)
    db_conn.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                    ("Far", 10.0, min(target.day, 28), "Acc1", "monthly", uid))
    month = f"{target.year}-{target.month:02d}"
    body = _get(app, c, f"/calendar?month={month}").get_data(as_text=True)
    fd = json.loads(re.search(r"var FUTURE_DAY_DATA = (\{.*?\});", body).group(1))
    beyond_30 = {k: v for k, v in fd.items() if k > (date.today() + timedelta(days=30)).isoformat()}
    assert (len(beyond_30) > 0) == (tier != "basic")


# ── Pro-gated create routes ──────────────────────────────────────────────────
CREATE = {
    "savings_rules": ("/settings/add-savings-rule", {"name": "R", "amount": "5", "day": "3", "frequency": "monthly",
                                                     "from_account": "Acc1", "to_account": "Acc2"}),
    "future_events": ("/settings/add-future-event", {"name": "E", "amount": "5", "date": "2027-01-10", "account": "Acc1"}),
    "investments": ("/settings/add-investment", {"name": "I", "type": "stocks", "initial_amount": "5", "date": "2026-01-01"}),
}


@pytest.mark.parametrize("table", list(CREATE))
@pytest.mark.parametrize("tier", list(TIERS))
def test_pro_gated_create(app, db_conn, tier_user, tier, table):
    uid, c = tier_user(tier, n_accounts=2)
    path, data = CREATE[table]
    _post(app, c, path, data)
    n = db_conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id=?", (uid,)).fetchone()[0]
    assert n == (1 if TIERS[tier][4] else 0)


@pytest.mark.parametrize("tier", ["basic", "legacy_free", "expired_trial"])
def test_non_pro_can_still_edit_and_delete_existing_pro_items(app, db_conn, tier_user, tier):
    """Documents behaviour (not a finding): items created during a trial stay
    editable/deletable after it ends; only creation is gated."""
    uid, c = tier_user(tier)
    db_conn.execute("INSERT INTO future_events (date,name,amount,account,user_id) VALUES ('2027-01-10','E',5,'Acc1',?)", (uid,))
    eid = db_conn.execute("SELECT id FROM future_events WHERE user_id=?", (uid,)).fetchone()[0]
    _post(app, c, "/settings/edit-future-event", {"id": eid, "name": "E2", "amount": "7", "date": "2027-01-11", "account": "Acc1"})
    assert db_conn.execute("SELECT name FROM future_events WHERE id=?", (eid,)).fetchone()[0] == "E2"
    _post(app, c, "/settings/delete-future-event", {"id": eid})
    assert db_conn.execute("SELECT COUNT(*) FROM future_events WHERE id=?", (eid,)).fetchone()[0] == 0


# ── Plan wording ─────────────────────────────────────────────────────────────
PLAN_TEXT = {"legacy_free": "You're on Legacy Free", "basic": "You're on Basic", "trialing": "You're on your 30-day trial",
             "pro": "You're on Spendara Pro", "expired_trial": "You're on Basic", "extended_trial": "You're on your 30-day trial",
             "pro_past_due": "You're on Spendara Pro", "pro_cancel_lapsed": "You're on Legacy Free"}


@pytest.mark.parametrize("tier", list(TIERS))
def test_plan_wording(app, tier_user, tier):
    _, c = tier_user(tier)
    body = _get(app, c, "/settings").get_data(as_text=True).replace("&#39;", "'")
    assert PLAN_TEXT[tier] in body
    others = {v for k, v in PLAN_TEXT.items() if v != PLAN_TEXT[tier]}
    assert not [o for o in others if o in body]


def test_trial_days_remaining_wording(app, db_conn, tier_user):
    uid, c = tier_user("trialing")
    db_conn.execute("UPDATE users SET trial_ends_at=? WHERE id=?", (_ts(_now() + timedelta(hours=5)), uid))
    body = _get(app, c, "/settings").get_data(as_text=True)
    assert "1 day left." in body


# ── /billing/success before the webhook ──────────────────────────────────────
def _paid_session(customer, user_id):
    return stripe.checkout.Session.construct_from(
        {"id": "cs_test_audit", "object": "checkout.session", "payment_status": "paid", "status": "complete",
         "customer": customer, "subscription": "sub_audit", "metadata": {"user_id": str(user_id)}}, None)


def _billing_row(db_conn, uid):
    return tuple(db_conn.execute("SELECT is_pro, stripe_customer_id, stripe_subscription_status FROM users WHERE id=?",
                                 (uid,)).fetchone())


@pytest.mark.parametrize("tier", ["basic", "legacy_free"])
def test_billing_success_message_matches_plan(app, db_conn, tier_user, tier):
    """F-20 regression: used to say "You're now on Pro!" while the user was still
    on their old tier until the webhook landed."""
    uid, c = tier_user(tier)
    with patch.object(stripe.checkout.Session, "retrieve", return_value=_paid_session("cus_audit_1", uid)):
        r = _get(app, c, "/billing/success?session_id=cs_test_audit")
    loc = urllib.parse.unquote_plus(r.headers["Location"])
    assert "Payment received, activating Pro." in loc and "now on Pro" not in loc
    # follow the redirect: the message is shown, and the plan isn't claimed as Pro yet
    body = _get(app, c, r.headers["Location"].replace("http://localhost", "")).get_data(as_text=True)
    assert "Payment received, activating Pro." in body
    assert "You&#39;re on Spendara Pro" not in body and "You're on Spendara Pro" not in body


@pytest.mark.parametrize("tier", ["basic", "legacy_free"])
def test_billing_success_writes_nothing(app, db_conn, tier_user, tier):
    """The webhook is the only writer of entitlement: the success page leaves the
    row exactly as it was and grants no Pro feature."""
    uid, c = tier_user(tier)
    before = _billing_row(db_conn, uid)
    with patch.object(stripe.checkout.Session, "retrieve", return_value=_paid_session("cus_audit_2", uid)):
        _get(app, c, "/billing/success?session_id=cs_test_audit")
    _post(app, c, "/settings/add-future-event", CREATE["future_events"][1])
    assert db_conn.execute("SELECT COUNT(*) FROM future_events WHERE user_id=?", (uid,)).fetchone()[0] == 0
    assert _billing_row(db_conn, uid) == before


def test_billing_success_rejects_another_users_session(app, db_conn, tier_user):
    """F-21 regression: any signed-in user could open another user's session_id
    and take over their stripe_customer_id and is_pro."""
    payer, _ = tier_user("basic")
    other, c_other = tier_user("basic")
    before = _billing_row(db_conn, other)
    with patch.object(stripe.checkout.Session, "retrieve", return_value=_paid_session("cus_payer", payer)):
        r = _get(app, c_other, "/billing/success?session_id=cs_test_audit")
    assert _billing_row(db_conn, other) == before, "non-paying account took over the payer's Stripe customer"
    loc = urllib.parse.unquote_plus(r.headers["Location"])
    assert "activating Pro" not in loc and "couldn't confirm" in loc


@pytest.mark.parametrize("session", [
    {"client_reference_id": "{uid}"},                       # client_reference_id alone is accepted
    {"metadata": {"user_id": "{uid}"}, "payment_status": "unpaid"},   # owned but unpaid
    {"metadata": {}},                                        # no owner at all
])
def test_billing_success_ownership_and_payment_cases(app, db_conn, tier_user, session):
    uid, c = tier_user("basic")
    raw = {"id": "cs_test_audit", "object": "checkout.session", "payment_status": "paid", "status": "complete",
           "customer": "cus_x", "subscription": "sub_x", "metadata": {}}
    raw.update(json.loads(json.dumps(session).replace("{uid}", str(uid))))
    before = _billing_row(db_conn, uid)
    with patch.object(stripe.checkout.Session, "retrieve", return_value=stripe.checkout.Session.construct_from(raw, None)):
        r = _get(app, c, "/billing/success?session_id=cs_test_audit")
    loc = urllib.parse.unquote_plus(r.headers["Location"])
    owned_and_paid = raw.get("client_reference_id") == str(uid) and raw["payment_status"] == "paid"
    assert ("activating Pro" in loc) == owned_and_paid, loc
    assert _billing_row(db_conn, uid) == before


def test_billing_success_stripe_error_writes_nothing(app, db_conn, tier_user):
    uid, c = tier_user("basic")
    before = _billing_row(db_conn, uid)
    with patch.object(stripe.checkout.Session, "retrieve", side_effect=stripe.InvalidRequestError("No such session", "id")):
        r = _get(app, c, "/billing/success?session_id=cs_bogus")
    assert r.status_code == 302 and _billing_row(db_conn, uid) == before
