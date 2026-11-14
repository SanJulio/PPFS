"""
Audit (Nov 2026) - cross-user authorisation.

User A (attacker, a trialing user so Pro-gated routes reach their ownership
checks) targets user B's (victim's) rows by ID or by name on every route that
reads or writes per-user data. Each test snapshots *every* row B owns across
every per-user table before and after, and asserts nothing changed. Read
routes are checked by asserting none of B's unique marker strings or figures
appear in A's response.

Nothing here touches staging or any external service - disposable SQLite via
the existing conftest harness.
"""
import io
import json
import uuid
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.audit_clock import frozen_today
from tests.conftest import CSRF_TOKEN

MARK = "XQ7"                 # appears in every name B owns
B_BALANCE = "98765.43"       # B's distinctive balance
B_BALANCE_FMT = "98,765.43"

PER_USER_TABLES = (
    "accounts", "transactions", "scheduled_expenses", "income", "savings_rules",
    "future_events", "investments", "investment_updates", "goals",
    "goal_contributions", "balance_adjustments", "cycle_overrides",
    "bank_connections", "analytics_events",
)


@pytest.fixture(autouse=True)
def _resolver_active():
    with patch("app.ENTITLEMENT_RESOLVER_ACTIVE", True):
        yield


def _make_user(cur, email, trialing):
    now = datetime.utcnow()
    cur.execute(
        "INSERT INTO users (email, password, created_at, verified, display_name, "
        "fallback_entitlement, trial_started_at, trial_ends_at) VALUES (?,?,?,?,?,?,?,?)",
        (email, generate_password_hash("TestPass1!"), "2026-01-01", 1, "U",
         "basic",
         now.isoformat(sep=" ") if trialing else None,
         (now + timedelta(days=20)).isoformat(sep=" ") if trialing else None),
    )
    return cur.lastrowid


def _purge(cur, uid):
    for t in PER_USER_TABLES:
        cur.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    cur.execute("DELETE FROM users WHERE id=?", (uid,))


@pytest.fixture
def victim(db_conn):
    """User B with one row in every per-user table."""
    cur = db_conn.cursor()
    uid = _make_user(cur, f"victim_{uuid.uuid4().hex[:6]}@example.com", trialing=True)
    ids = {"user_id": uid}
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                (f"BVault{MARK}", float(B_BALANCE), "savings", 1, uid, 1))
    ids["acc"] = cur.lastrowid
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                (f"BCurrent{MARK}", 4321.0, "current", 1, uid, 1))
    ids["acc2"] = cur.lastrowid
    cur.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
                ("2026-11-01", f"BTx{MARK}", -12.34, f"BCurrent{MARK}", "manual", "Other", uid))
    ids["tx"] = cur.lastrowid
    cur.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                (f"BBill{MARK}", 55.0, 20, f"BCurrent{MARK}", "monthly", uid))
    ids["bill"] = cur.lastrowid
    cur.execute("INSERT INTO income (name,amount,frequency,account,day,user_id,rule_type,rule_config) VALUES (?,?,?,?,?,?,?,?)",
                (f"BSalary{MARK}", 2500.0, "monthly", f"BCurrent{MARK}", 25, uid, "fixed_date", '{"day": 25}'))
    ids["inc"] = cur.lastrowid
    cur.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,status,created_at) VALUES (?,?,?,?,?,?)",
                (uid, f"BGoal{MARK}", "savings", 5000.0, "active", "2026-10-01"))
    ids["goal"] = cur.lastrowid
    cur.execute("INSERT INTO goal_contributions (goal_id,user_id,amount,date,note) VALUES (?,?,?,?,?)",
                (ids["goal"], uid, 100.0, "2026-10-05", f"BNote{MARK}"))
    ids["contrib"] = cur.lastrowid
    cur.execute("INSERT INTO savings_rules (name,amount,day,frequency,from_account,to_account,user_id) VALUES (?,?,?,?,?,?,?)",
                (f"BRule{MARK}", 50.0, 3, "monthly", f"BCurrent{MARK}", f"BVault{MARK}", uid))
    ids["rule"] = cur.lastrowid
    cur.execute("INSERT INTO savings_rules (name,amount,day,frequency,from_account,to_account,user_id,goal_id) VALUES (?,?,?,?,?,?,?,?)",
                (f"BGoal{MARK} contribution", 25.0, 1, "monthly", f"BCurrent{MARK}", "", uid, ids["goal"]))
    ids["commit_rule"] = cur.lastrowid
    cur.execute("INSERT INTO future_events (date,name,amount,account,user_id) VALUES (?,?,?,?,?)",
                ("2026-12-20", f"BEvent{MARK}", 300.0, f"BCurrent{MARK}", uid))
    ids["event"] = cur.lastrowid
    cur.execute("INSERT INTO investments (user_id,name,type,initial_amount,date) VALUES (?,?,?,?,?)",
                (uid, f"BFund{MARK}", "stocks", 1000.0, "2026-01-01"))
    ids["inv"] = cur.lastrowid
    cur.execute("INSERT INTO investment_updates (investment_id,user_id,value,date) VALUES (?,?,?,?)",
                (ids["inv"], uid, 1111.0, "2026-06-01"))
    cur.execute("INSERT INTO balance_adjustments (user_id,account,old_balance,new_balance,delta,category,recorded_at) VALUES (?,?,?,?,?,?,?)",
                (uid, f"BCurrent{MARK}", 4000.0, 4321.0, 321.0, "Other", "2026-11-01 10:00:00"))
    cur.execute("INSERT INTO cycle_overrides (user_id,type,source_id,date,amount) VALUES (?,?,?,?,?)",
                (uid, "bill", ids["bill"], "2026-11-20", 60.0))
    cur.close()
    yield ids
    cur = db_conn.cursor()
    _purge(cur, uid)
    cur.close()


@pytest.fixture
def attacker(app, db_conn):
    """User A: trialing, with its own 'Current' account so routes that need a
    valid account of A's get past basic validation."""
    cur = db_conn.cursor()
    uid = _make_user(cur, f"attacker_{uuid.uuid4().hex[:6]}@example.com", trialing=True)
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                ("Current", 500.0, "current", 1, uid, 1))
    acc = cur.lastrowid
    cur.close()
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
        s["csrf_token"] = CSRF_TOKEN
    yield {"id": uid, "acc": acc, "client": c}
    cur = db_conn.cursor()
    _purge(cur, uid)
    cur.close()


def _snapshot(db_conn, uid):
    out = {}
    for t in PER_USER_TABLES:
        rows = db_conn.execute(f"SELECT * FROM {t} WHERE user_id=? ORDER BY 1", (uid,)).fetchall()
        out[t] = [tuple(r) for r in rows]
    out["users"] = [tuple(r) for r in db_conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchall()]
    return out


def _assert_no_leak(body):
    assert MARK not in body, "victim marker string leaked into attacker response"
    assert B_BALANCE not in body and B_BALANCE_FMT not in body, "victim balance leaked"


# ── WRITE ATTEMPTS BY ID / NAME ───────────────────────────────────────────────
# (path, kind, payload-builder). kind: form | json
def _attacks():
    c = {"csrf_token": CSRF_TOKEN}
    return [
        ("/settings/edit-account", "form", lambda v: {**c, "id": v["acc"], "name": "pwned", "balance": "0", "type": "current"}),
        ("/settings/deactivate-account", "form", lambda v: {**c, "name": f"BVault{MARK}"}),
        ("/toggle-account-overview", "form", lambda v: {**c, "account_id": v["acc"]}),
        ("/settings/edit-bill", "form", lambda v: {**c, "id": v["bill"], "name": "pwned", "amount": "1", "day": "1", "account": "Current", "frequency": "monthly"}),
        ("/settings/delete-bill", "form", lambda v: {**c, "id": v["bill"]}),
        ("/flow/pay-bill", "form", lambda v: {**c, "bill_id": v["bill"]}),
        ("/flow/pay-income", "form", lambda v: {**c, "income_id": v["inc"]}),
        ("/settings/edit-income", "form", lambda v: {**c, "id": v["inc"], "name": "pwned", "amount": "1", "frequency": "monthly", "account": "Current", "rule_type": "fixed_date", "rule_config": '{"day": 1}', "day": "1"}),
        ("/settings/delete-income", "form", lambda v: {**c, "id": v["inc"]}),
        ("/transactions/undo", "form", lambda v: {**c, "tx_id": v["tx"]}),
        ("/transactions/delete", "form", lambda v: {**c, "tx_id": v["tx"]}),
        ("/transactions/edit", "form", lambda v: {**c, "tx_id": v["tx"], "amount": "-1", "description": "pwned", "account": "Current"}),
        ("/transactions/bulk-delete", "form", lambda v: {**c, "tx_ids": [str(v["tx"])]}),
        ("/transactions/bulk-categorize", "form", lambda v: {**c, "tx_ids": [str(v["tx"])], "category": "Pwned"}),
        ("/settings/edit-goal", "form", lambda v: {**c, "id": v["goal"], "name": "pwned", "goal_type": "savings", "target_amount": "1"}),
        ("/settings/delete-goal", "form", lambda v: {**c, "id": v["goal"]}),
        ("/settings/complete-goal", "form", lambda v: {**c, "id": v["goal"]}),
        ("/settings/add-goal-contribution", "form", lambda v: {**c, "goal_id": v["goal"], "amount": "999", "date": "2026-11-01"}),
        ("/settings/delete-goal-contribution", "form", lambda v: {**c, "id": v["contrib"]}),
        ("/settings/set-goal-commitment", "form", lambda v: {**c, "goal_id": v["goal"], "amount": "0", "from_account": "Current"}),
        ("/settings/set-goal-commitment", "form", lambda v: {**c, "goal_id": v["goal"], "amount": "40", "from_account": "Current"}),
        ("/settings/toggle-goal-commitment-pause", "form", lambda v: {**c, "goal_id": v["goal"]}),
        ("/settings/edit-savings-rule", "form", lambda v: {**c, "id": v["rule"], "name": "pwned", "amount": "1", "day": "1", "frequency": "monthly", "from_account": "Current", "to_account": ""}),
        ("/settings/delete-savings-rule", "form", lambda v: {**c, "id": v["rule"]}),
        ("/settings/edit-future-event", "form", lambda v: {**c, "id": v["event"], "name": "pwned", "amount": "1", "date": "2026-12-01", "account": "Current"}),
        ("/settings/delete-future-event", "form", lambda v: {**c, "id": v["event"]}),
        ("/settings/delete-investment", "form", lambda v: {**c, "id": v["inv"]}),
        ("/actions/update-investment", "form", lambda v: {**c, "investment_id": v["inv"], "value": "1", "date": "2026-11-01"}),
        ("/add-expense", "form", lambda v: {**c, "account": f"BCurrent{MARK}", "amount": "10", "description": "x", "date": "2026-11-01"}),
        ("/add-income", "form", lambda v: {**c, "account": f"BCurrent{MARK}", "amount": "10", "description": "x", "date": "2026-11-01"}),
        ("/quick-add", "form", lambda v: {**c, "account": f"BCurrent{MARK}", "amount": "10", "description": "x", "type": "expense"}),
        ("/quick-adjust", "form", lambda v: {**c, "account": f"BCurrent{MARK}", "new_balance": "0", "old_balance": "4321"}),
        ("/transfer", "form", lambda v: {**c, "from_account": f"BCurrent{MARK}", "to_account": "Current", "amount": "100"}),
        ("/transfer", "form", lambda v: {**c, "from_account": "Current", "to_account": f"BVault{MARK}", "amount": "100"}),
        ("/settings/delete-account", "form", lambda v: {**c, "confirm_email": "victim-does-not-matter"}),
        ("/api/set-primary-income", "json", lambda v: {**c, "income_id": v["inc"]}),
        ("/api/edit-pending-item", "json", lambda v: {**c, "type": "bill", "item_id": v["bill"], "name": "pwned", "amount": 1, "account": "Current", "day": 1}),
        ("/api/edit-pending-item", "json", lambda v: {**c, "type": "income", "item_id": v["inc"], "name": "pwned", "amount": 1, "account": "Current", "day": 1}),
        ("/api/edit-cycle-item", "json", lambda v: {**c, "type": "bill", "source_id": v["bill"], "date": "2026-11-20", "amount": 1}),
        ("/dismiss-auto-apply", "json", lambda v: {**c, "items": [{"item_id": v["bill"], "type": "bill"}, {"item_id": v["inc"], "type": "income"}]}),
        ("/auto-apply", "json", lambda v: {**c, "items": [{"type": "bill", "item_id": v["bill"], "name": "x", "amount": 55, "account": f"BCurrent{MARK}", "due_date": "2026-11-20"}]}),
        ("/mark-bill-paid", "json", lambda v: {**c, "bill_id": v["bill"], "name": "x", "amount": 55, "account": f"BCurrent{MARK}", "due_date": "2026-11-20"}),
    ]


def _attack_params():
    out = []
    for path, kind, build in _attacks():
        out.append(pytest.param(path, kind, build, id=f"{path}-{len(out)}"))
    return out


@pytest.mark.parametrize("path,kind,build", _attack_params())
def test_attacker_cannot_modify_victim_rows(attacker, victim, db_conn, path, kind, build):
    before = _snapshot(db_conn, victim["user_id"])
    payload = build(victim)
    c = attacker["client"]
    try:
        if kind == "json":
            c.post(path, json=payload)
        else:
            c.post(path, data=payload)
    except Exception:
        # TESTING=True propagates route exceptions; a crash is a separate
        # finding (F-01), this test only cares about the victim's data.
        pass
    # Status is deliberately not asserted here - this test is about the
    # victim's data only. Server errors on unknown IDs are tracked
    # separately (see test_pay_bill_unknown_id_does_not_500 / F-01).
    after = _snapshot(db_conn, victim["user_id"])
    for table in before:
        assert before[table] == after[table], f"{path}: victim's {table} rows changed"


def test_pay_bill_unknown_id_does_not_500(attacker):
    """F-01 regression: used to redirect to a non-existent 'bills' endpoint (BuildError 500)."""
    resp = attacker["client"].post("/flow/pay-bill", data={"csrf_token": CSRF_TOKEN, "bill_id": "999999"})
    assert resp.status_code == 302
    assert "/manage" in resp.headers["Location"] and "tab=bills" in resp.headers["Location"]


def test_pay_bill_victims_id_redirects_without_paying(attacker, victim, db_conn):
    before = db_conn.execute("SELECT balance FROM accounts WHERE id=?", (victim["acc2"],)).fetchone()[0]
    resp = attacker["client"].post("/flow/pay-bill", data={"csrf_token": CSRF_TOKEN, "bill_id": str(victim["bill"])})
    assert resp.status_code == 302 and "msg=Bill+not+found" in resp.headers["Location"]
    assert db_conn.execute("SELECT balance FROM accounts WHERE id=?", (victim["acc2"],)).fetchone()[0] == before


def test_delete_account_with_victim_email_does_not_delete_victim(attacker, victim, db_conn):
    email = db_conn.execute("SELECT email FROM users WHERE id=?", (victim["user_id"],)).fetchone()[0]
    before = _snapshot(db_conn, victim["user_id"])
    attacker["client"].post("/settings/delete-account", data={"csrf_token": CSRF_TOKEN, "confirm_email": email})
    assert _snapshot(db_conn, victim["user_id"]) == before


def test_import_into_victim_account_name_does_not_touch_victim(attacker, victim, db_conn):
    before = _snapshot(db_conn, victim["user_id"])
    c = attacker["client"]
    csv_bytes = b"Date,Description,Amount\n01/11/2026,Coffee,-3.50\n"
    c.post("/import", data={"csrf_token": CSRF_TOKEN, "account": f"BCurrent{MARK}",
                            "csv_file": (io.BytesIO(csv_bytes), "x.csv")},
           content_type="multipart/form-data")
    c.post("/import/confirm", data={"csrf_token": CSRF_TOKEN, "include_0": "1"})
    assert _snapshot(db_conn, victim["user_id"]) == before


# ── READ / LEAK ATTEMPTS ──────────────────────────────────────────────────────
READ_ROUTES = [
    "/", "/manage", "/manage?tab=goals", "/manage?tab=rules", "/manage?tab=income",
    "/manage?tab=bills", "/transactions", "/actions", "/flow", "/settings",
    "/forecast", "/calendar", "/calendar/day?date=2026-11-20", "/import",
    "/api/snapshot?days=30", "/api/overview", "/api/balance-adjustments?days=365",
    "/export-data",
]


@pytest.mark.parametrize("path", READ_ROUTES)
def test_attacker_reads_never_contain_victim_data(attacker, victim, path):
    resp = attacker["client"].get(path)
    assert resp.status_code < 500, f"{path} returned {resp.status_code}"
    _assert_no_leak(resp.get_data(as_text=True))


def test_goal_commitment_preview_on_victim_goal_leaks_nothing(attacker, victim):
    resp = attacker["client"].post("/api/goal-commitment-preview",
                                   json={"csrf_token": CSRF_TOKEN, "goal_id": victim["goal"], "amount": 10})
    assert resp.status_code in (400, 403, 404)
    _assert_no_leak(resp.get_data(as_text=True))


@pytest.mark.parametrize("field", ["acc", "acc2"])
def test_linking_goal_to_victim_account_does_not_expose_balance(attacker, victim, db_conn, field):
    """A goal linked by raw account ID must not let A read B's balance via
    the goal's progress figure (add-goal takes linked_account_id from the form)."""
    c = attacker["client"]
    c.post("/settings/add-goal", data={"csrf_token": CSRF_TOKEN, "name": "Probe", "goal_type": "savings",
                                       "target_amount": "200000", "linked_account_id": str(victim[field])})
    row = db_conn.execute("SELECT linked_account_id, starting_balance FROM goals WHERE user_id=?",
                          (attacker["id"],)).fetchone()
    if row is not None:
        assert row["linked_account_id"] != victim[field], "goal linked to another user's account"
    _assert_no_leak(c.get("/manage?tab=goals").get_data(as_text=True))
    _assert_no_leak(c.get("/").get_data(as_text=True))


def test_export_data_contains_only_own_rows(attacker, victim):
    resp = attacker["client"].get("/export-data")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    _assert_no_leak(body)


# ── F-02 regression: attacker can't suppress or apply victim's items ───────
# Frozen to Wed 11 Nov 2026 with the bill due Mon 9 Nov, so this runs on any
# real date (it used to skip when no earlier weekday existed this month).
_F02_TODAY = date(2026, 11, 11)
_F02_DUE = date(2026, 11, 9)


def _make_victim_bill_pending(db_conn, victim):
    db_conn.execute("UPDATE scheduled_expenses SET day=?, last_applied=? WHERE id=?",
                    (_F02_DUE.day, (_F02_DUE - timedelta(days=31)).isoformat(), victim["bill"]))


def _victim_pending_bills(app, victim):
    import app as app_mod
    with frozen_today(_F02_TODAY), app.test_request_context():
        return [i for i in app_mod.get_pending_auto_apply_items(victim["user_id"]) if i["type"] == "bill"]


def _attacker_posts_victim_bill(app, attacker, victim):
    with frozen_today(_F02_TODAY), app.app_context():
        return attacker["client"].post("/auto-apply", json={"csrf_token": CSRF_TOKEN, "items": [
            {"type": "bill", "item_id": victim["bill"], "name": "x", "amount": -12.34,
             "account": "Current", "due_date": _F02_DUE.isoformat()}]})


def test_auto_apply_cannot_suppress_victim_pending_bill(app, attacker, victim, db_conn):
    _make_victim_bill_pending(db_conn, victim)
    pending_before = _victim_pending_bills(app, victim)
    assert pending_before, "precondition: victim has a pending bill"
    _attacker_posts_victim_bill(app, attacker, victim)
    assert _victim_pending_bills(app, victim) == pending_before, "victim's due bill vanished from their auto-apply queue"


def test_auto_apply_ignores_items_the_user_does_not_own(app, attacker, victim, db_conn):
    """The unowned item is dropped entirely - no transaction, no balance move
    on the attacker's side either."""
    _make_victim_bill_pending(db_conn, victim)
    uid = attacker["id"]
    tx_before = db_conn.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uid,)).fetchone()[0]
    bal_before = db_conn.execute("SELECT balance FROM accounts WHERE user_id=? AND name='Current'", (uid,)).fetchone()[0]
    r = _attacker_posts_victim_bill(app, attacker, victim)
    assert r.status_code == 200
    assert db_conn.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (uid,)).fetchone()[0] == tx_before
    assert db_conn.execute("SELECT balance FROM accounts WHERE user_id=? AND name='Current'", (uid,)).fetchone()[0] == bal_before


def test_auto_apply_still_applies_the_users_own_item(app, victim, db_conn):
    """Positive control: the owner posting their own pending bill applies it."""
    _make_victim_bill_pending(db_conn, victim)
    (item,) = _victim_pending_bills(app, victim)
    owner = app.test_client()
    with owner.session_transaction() as s:
        s["_user_id"] = str(victim["user_id"])
        s["_fresh"] = True
        s["csrf_token"] = CSRF_TOKEN
    with frozen_today(_F02_TODAY), app.app_context():
        r = owner.post("/auto-apply", json={"csrf_token": CSRF_TOKEN, "items": [item]})
    assert r.status_code == 200
    assert _victim_pending_bills(app, victim) == []
