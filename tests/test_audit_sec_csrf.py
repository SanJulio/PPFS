"""
Audit (Nov 2026) - CSRF on every state-changing method, including
state-changing GET routes, plus the admin-route reflection found while
reviewing /admin/extend-trial.

The session cookie is SameSite=Lax (app.py config + PostgresSessionInterface),
so a cross-site POST never carries the session, but a cross-site top-level GET
navigation does. That's why state-changing GETs are tested separately below.
"""
import uuid
from datetime import datetime, timedelta
from unittest import mock

import pytest
from werkzeug.security import generate_password_hash

from tests.conftest import CSRF_TOKEN

# POST routes that intentionally skip the form-token hook. Each must still
# be accounted for below (handler-level JSON check, signature, or a finding).
HOOK_EXEMPT = {
    "/login", "/register", "/stripe/webhook", "/auto-apply", "/mark-bill-paid",
    "/dismiss-auto-apply", "/api/income-preview", "/api/edit-pending-item",
    "/api/edit-cycle-item", "/api/set-primary-income", "/my-money/setup/dismiss",
    "/api/goal-pace-preview", "/api/goal-commitment-preview",
}
# Pre-auth routes where "no CSRF" is a login-CSRF question, not a data one.
PRE_AUTH_EXEMPT = {"/login", "/register"}


def _post_rules(app):
    out = []
    for rule in app.url_map.iter_rules():
        if "POST" in rule.methods:
            path = rule.rule.replace("<token>", "sometoken")
            out.append(path)
    return sorted(set(out))


def _user_snapshot(db_conn, uid):
    tables = ("accounts", "transactions", "scheduled_expenses", "income", "savings_rules",
              "future_events", "investments", "goals", "goal_contributions", "cycle_overrides")
    snap = {t: [tuple(r) for r in db_conn.execute(f"SELECT * FROM {t} WHERE user_id=?", (uid,)).fetchall()] for t in tables}
    snap["users"] = [tuple(r) for r in db_conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchall()]
    return snap


def test_exempt_list_in_app_matches_audited_list(app):
    """Regression guard: a new exemption must be audited, not silently added."""
    import inspect
    import app as app_mod
    src = inspect.getsource(app_mod.check_csrf)
    for p in HOOK_EXEMPT:
        assert f"'{p}'" in src
    assert src.count("'/") == len(HOOK_EXEMPT), "check_csrf exempt list changed - re-audit"


def test_every_post_route_is_enumerated(app):
    rules = _post_rules(app)
    assert len(rules) >= 70, rules  # sanity: we really are iterating the map


@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_non_exempt_post_routes_reject_missing_or_wrong_token(app, auth_client, test_user, test_account, db_conn, token):
    rules = [r for r in _post_rules(app) if r not in HOOK_EXEMPT]
    before = _user_snapshot(db_conn, test_user["id"])
    failures = []
    for path in rules:
        data = {"id": "1", "name": "x", "amount": "1", "account": "Current"}
        if token:
            data["csrf_token"] = token
        resp = auth_client.post(path, data=data)
        if resp.status_code != 403:
            failures.append((path, resp.status_code))
    assert not failures, f"routes accepted a POST without a valid CSRF token: {failures}"
    assert _user_snapshot(db_conn, test_user["id"]) == before


JSON_HANDLER_CHECKED = sorted(HOOK_EXEMPT - PRE_AUTH_EXEMPT - {"/stripe/webhook"})


@pytest.mark.parametrize("path", JSON_HANDLER_CHECKED)
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_json_exempt_routes_check_token_in_handler(auth_client, test_user, test_account, db_conn, path, token):
    before = _user_snapshot(db_conn, test_user["id"])
    payload = {"items": [{"type": "bill", "item_id": 1, "name": "x", "amount": 1, "account": "Current", "due_date": "2026-11-01"}],
               "bill_id": 1, "name": "x", "amount": 1, "account": "Current", "due_date": "2026-11-01",
               "income_id": 1, "item_id": 1, "type": "bill", "day": 1, "source_id": 1, "date": "2026-11-01",
               "goal_id": 1, "target_amount": 100, "frequency": "monthly"}
    if token:
        payload["csrf_token"] = token
    resp = auth_client.post(path, json=payload)
    assert resp.status_code in (400, 403), f"{path} -> {resp.status_code}"
    assert _user_snapshot(db_conn, test_user["id"]) == before


@pytest.mark.parametrize("path", JSON_HANDLER_CHECKED)
def test_json_exempt_routes_reject_form_encoded_without_token(auth_client, test_user, test_account, db_conn, path):
    """A cross-site <form> can only send form-encoded bodies; make sure none
    of the JSON routes fall back to accepting those."""
    before = _user_snapshot(db_conn, test_user["id"])
    resp = auth_client.post(path, data={"bill_id": "1", "amount": "1"})
    assert resp.status_code in (400, 403, 415), f"{path} -> {resp.status_code}"
    assert _user_snapshot(db_conn, test_user["id"]) == before


WHSEC = "whsec_audit_fixture_secret"


def _signed(payload: bytes, secret=WHSEC, ts=None):
    import hashlib, hmac, time
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


_EVT = (b'{"id":"evt_audit_1","object":"event","type":"customer.created",'
        b'"created":1700000000,"data":{"object":{"id":"cus_x","object":"customer"}}}')


@pytest.mark.parametrize("header", [None, "", "t=1,v1=deadbeef", "garbage"])
def test_stripe_webhook_rejects_missing_or_invalid_signature(client, db_conn, header):
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        headers = {} if header is None else {"Stripe-Signature": header}
        resp = client.post("/stripe/webhook", data=_EVT, headers=headers)
    assert resp.status_code == 400
    assert db_conn.execute("SELECT 1 FROM processed_stripe_events WHERE event_id='evt_audit_1'").fetchone() is None


def test_stripe_webhook_rejects_signature_from_other_secret(client):
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        resp = client.post("/stripe/webhook", data=_EVT, headers={"Stripe-Signature": _signed(_EVT, "whsec_attacker")})
    assert resp.status_code == 400


def test_stripe_webhook_rejects_tampered_body(client):
    sig = _signed(_EVT)
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        resp = client.post("/stripe/webhook", data=_EVT.replace(b"cus_x", b"cus_y"), headers={"Stripe-Signature": sig})
    assert resp.status_code == 400


def test_stripe_webhook_rejects_stale_timestamp(client):
    import time
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        resp = client.post("/stripe/webhook", data=_EVT, headers={"Stripe-Signature": _signed(_EVT, ts=int(time.time()) - 3600)})
    assert resp.status_code == 400


def test_stripe_webhook_accepts_valid_signature_positive_control(client):
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", WHSEC):
        resp = client.post("/stripe/webhook", data=_EVT, headers={"Stripe-Signature": _signed(_EVT)})
    assert resp.status_code == 200  # ignored event type, but signature accepted


def test_stripe_webhook_with_unset_secret_fails_closed(client):
    """Observation, not a finding: with STRIPE_WEBHOOK_SECRET unset the SDK
    raises AttributeError (uncaught) -> 500. Nothing is processed."""
    with mock.patch("app.STRIPE_WEBHOOK_SECRET", None):
        try:
            resp = client.post("/stripe/webhook", data=_EVT, headers={"Stripe-Signature": _signed(_EVT)})
            assert resp.status_code >= 400
        except AttributeError:
            pass


# ── LOGIN CSRF (pre-auth exemption) ──────────────────────────────────────────
@pytest.mark.xfail(strict=True, reason="F-03: /login accepts a cross-site POST with no CSRF token (login CSRF)")
def test_login_requires_csrf_token(app, test_user):
    c = app.test_client()
    resp = c.post("/login", data={"email": test_user["email"], "password": test_user["password"]})
    with c.session_transaction() as s:
        logged_in = s.get("_user_id") == str(test_user["id"])
    assert not logged_in, "a token-less POST logged the browser into the supplied account"


# ── STATE-CHANGING GETs ──────────────────────────────────────────────────────
ADMIN_SECRET = "audit-admin-secret"


@pytest.fixture
def admin_client(app, test_user):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(test_user["id"])
        s["_fresh"] = True
        s["csrf_token"] = CSRF_TOKEN
        s["admin_unlocked"] = ADMIN_SECRET
    with mock.patch("app.ADMIN_USER_ID", test_user["id"]), mock.patch("app.ADMIN_SECRET", ADMIN_SECRET):
        yield c


@pytest.fixture
def target_user(db_conn):
    cur = db_conn.cursor()
    email = f"target_{uuid.uuid4().hex[:6]}@example.com"
    cur.execute("INSERT INTO users (email,password,created_at,verified,fallback_entitlement,trial_started_at,trial_ends_at) VALUES (?,?,?,?,?,?,?)",
                (email, generate_password_hash("x"), "2026-10-01", 1, "basic",
                 "2026-10-01 00:00:00", (datetime.utcnow() - timedelta(days=2)).isoformat(sep=" ")))
    uid = cur.lastrowid
    cur.close()
    yield {"id": uid, "email": email}
    db_conn.execute("DELETE FROM users WHERE id=?", (uid,))


def _trial_state(db_conn, uid):
    return db_conn.execute("SELECT trial_ends_at, feedback_extension_granted_at FROM users WHERE id=?", (uid,)).fetchone()[:]


def test_admin_extend_trial_not_triggerable_by_plain_get(admin_client, target_user, db_conn):
    """F-04 regression: a GET (link, <img>) used to grant the extension."""
    before = _trial_state(db_conn, target_user["id"])
    admin_client.get(f"/admin/extend-trial?email={target_user['email']}")
    assert _trial_state(db_conn, target_user["id"]) == before, "a link click by an unlocked admin extended someone's trial"


def test_admin_extend_trial_post_requires_csrf(admin_client, target_user, db_conn):
    before = _trial_state(db_conn, target_user["id"])
    for data in ({"email": target_user["email"]}, {"email": target_user["email"], "csrf_token": "wrong"}):
        assert admin_client.post("/admin/extend-trial", data=data).status_code == 403
    assert _trial_state(db_conn, target_user["id"]) == before


def test_admin_extend_trial_post_with_csrf_grants(admin_client, target_user, db_conn):
    """Positive control for the two tests above."""
    r = admin_client.post("/admin/extend-trial", data={"csrf_token": CSRF_TOKEN, "email": target_user["email"]})
    assert r.status_code == 200
    assert _trial_state(db_conn, target_user["id"])[1] is not None


@pytest.mark.parametrize("method", ["get", "post"])
def test_admin_extend_trial_does_not_reflect_markup(admin_client, method):
    """F-05 regression: ?email= used to be reflected raw into text/html."""
    payload = '<script>document.title="pwn"</script>@x.com'
    if method == "get":
        resp = admin_client.get("/admin/extend-trial", query_string={"email": payload})
    else:
        resp = admin_client.post("/admin/extend-trial", data={"csrf_token": CSRF_TOKEN, "email": payload})
    body = resp.get_data(as_text=True)
    assert "<script>" not in body, f"raw <script> reflected ({method}, {resp.status_code}, {resp.content_type})"
    if method == "post":
        assert "&lt;script&gt;" in body   # still shown to the admin, just escaped


def test_admin_xss_csp_allows_inline_script(client):
    """Context for F-05's severity: the CSP does not block an inline <script>."""
    csp = client.get("/login").headers.get("Content-Security-Policy", "")
    assert "'unsafe-inline'" in csp.split("script-src", 1)[1].split(";", 1)[0]


@pytest.mark.xfail(strict=True, reason="F-06: /logout is a GET - any cross-site link or <img> logs the user out")
def test_logout_not_triggerable_by_plain_get(auth_client, test_user):
    auth_client.get("/logout")
    with auth_client.session_transaction() as s:
        assert s.get("_user_id") == str(test_user["id"])
