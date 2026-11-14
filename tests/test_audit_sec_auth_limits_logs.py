"""
Audit (Nov 2026) - auth required on every protected route, admin routes 404
for non-admins, rate limiting, PII in logs, security headers.
"""
import logging
import re
from unittest import mock

import pytest

from tests.conftest import CSRF_TOKEN

# Routes that are meant to work logged-out. Anything not listed here must
# redirect to /login (or 401/403/404) for an anonymous visitor.
PUBLIC = {
    "/", "/sw.js", "/.well-known/assetlinks.json", "/welcome", "/register", "/login",
    "/logout", "/auth/google", "/auth/google/callback", "/forgot-password",
    "/reset-password/<token>", "/verify-email/<token>", "/privacy", "/sitemap.xml",
    "/stripe/webhook", "/static/<path:filename>",
}


def _rules(app):
    for rule in app.url_map.iter_rules():
        for m in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            yield rule.rule, m


def test_public_allowlist_matches_routes_without_login_required(app):
    """Every view function lacking @login_required must be on the audited
    PUBLIC list - catches a new unprotected route."""
    assert _is_login_required(app.view_functions["transactions"])      # control: protected
    assert not _is_login_required(app.view_functions["privacy"])       # control: public
    unprotected = set()
    for rule in app.url_map.iter_rules():
        if not _is_login_required(app.view_functions[rule.endpoint]):
            unprotected.add(rule.rule)
    assert unprotected <= PUBLIC, f"unaudited public routes: {sorted(unprotected - PUBLIC)}"


def _is_login_required(view):
    import inspect
    try:
        src = inspect.getsource(inspect.unwrap(view))
    except (OSError, TypeError):
        return False
    import app as app_mod
    full = inspect.getsource(app_mod)
    name = inspect.unwrap(view).__name__
    m = re.search(rf"((?:@[^\n]+\n)+)def {name}\(", full)
    return bool(m and "@login_required" in m.group(1))


def test_every_protected_route_rejects_anonymous(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf_token"] = CSRF_TOKEN
    bad = []
    for path, method in _rules(app):
        if path in PUBLIC:
            continue
        url = re.sub(r"<[^>]+>", "x", path)
        resp = c.open(url, method=method, data={"csrf_token": CSRF_TOKEN})
        loc = resp.headers.get("Location", "")
        ok = (resp.status_code in (301, 302, 303) and "/login" in loc) or resp.status_code in (401, 403, 404)
        if not ok:
            bad.append((method, path, resp.status_code, loc))
    assert not bad, f"anonymous access not rejected: {bad}"


# ── ADMIN ROUTES ─────────────────────────────────────────────────────────────
ADMIN_ROUTES = ["/admin/analytics", "/admin/extend-trial?email=a@b.com", "/admin/unlock?secret=guess"]
SECRET = "audit-secret"


def _client(app, uid, unlocked=None):
    c = app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
        s["csrf_token"] = CSRF_TOKEN
        if unlocked is not None:
            s["admin_unlocked"] = unlocked
    return c


@pytest.mark.parametrize("scenario", ["not_admin", "admin_not_unlocked", "admin_wrong_session_secret",
                                      "secret_unconfigured", "not_admin_with_copied_session_value"])
@pytest.mark.parametrize("path", ADMIN_ROUTES)
def test_admin_routes_404_for_non_admins(app, test_user, scenario, path):
    uid = test_user["id"]
    admin_id = uid if scenario.startswith("admin") or scenario == "secret_unconfigured" else uid + 10_000
    secret = "" if scenario == "secret_unconfigured" else SECRET
    unlocked = {"admin_wrong_session_secret": "nope", "secret_unconfigured": "",
                "not_admin_with_copied_session_value": SECRET}.get(scenario)
    with mock.patch("app.ADMIN_USER_ID", admin_id), mock.patch("app.ADMIN_SECRET", secret):
        resp = _client(app, uid, unlocked).get(path)
    assert resp.status_code == 404, f"{scenario} {path} -> {resp.status_code}"


def test_admin_unlock_positive_control(app, test_user):
    with mock.patch("app.ADMIN_USER_ID", test_user["id"]), mock.patch("app.ADMIN_SECRET", SECRET):
        c = _client(app, test_user["id"])
        assert c.get(f"/admin/unlock?secret={SECRET}").status_code == 302
        assert c.get("/admin/analytics").status_code == 200


# ── RATE LIMITS ──────────────────────────────────────────────────────────────
@pytest.fixture
def limiter_on(app):
    from app import limiter
    limiter.enabled = True
    limiter.reset()
    yield limiter
    limiter.reset()
    limiter.enabled = False


def test_login_rate_limit_triggers(app, limiter_on, test_user):
    c = app.test_client()
    codes = [c.post("/login", data={"email": test_user["email"], "password": "wrong"},
                    environ_base={"REMOTE_ADDR": "203.0.113.9"}).status_code for _ in range(11)]
    assert codes[-1] == 429 and 429 not in codes[:10], codes


@pytest.mark.parametrize("path,n", [("/register", 5), ("/forgot-password", 5)])
def test_preauth_post_rate_limits_trigger(app, limiter_on, path, n):
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf_token"] = CSRF_TOKEN
    with mock.patch("app.send_reset_email", return_value=True), \
         mock.patch("app.send_verification_email", return_value=True):
        codes = [c.post(path, data={"csrf_token": CSRF_TOKEN, "email": "nobody@example.com"},
                        environ_base={"REMOTE_ADDR": "203.0.113.10"}).status_code for _ in range(n + 1)]
    assert codes[-1] == 429, codes


def test_proxyfix_trusts_exactly_one_forwarded_hop(app):
    """ProxyFix(x_proto=1, x_host=1) leaves x_for at Werkzeug's default of 1.
    (An initial audit hypothesis that x_for was 0 was wrong - recorded here
    so it isn't re-raised.)"""
    from werkzeug.middleware.proxy_fix import ProxyFix
    assert isinstance(app.wsgi_app, ProxyFix) and app.wsgi_app.x_for == 1


def test_rotating_spoofed_left_xff_does_not_evade_login_limit(app, limiter_on, test_user):
    """Render appends the real client IP as the right-most XFF entry; a client
    can only prepend. Rotating prepended values must not reset the bucket."""
    c = app.test_client()
    codes = [c.post("/login", data={"email": test_user["email"], "password": "wrong"},
                    environ_base={"REMOTE_ADDR": "10.0.0.5"},
                    headers={"X-Forwarded-For": f"1.2.3.{i}, 198.51.100.77"}).status_code for i in range(11)]
    assert codes[-1] == 429, codes


def test_rate_limit_is_per_client_not_per_proxy(app, limiter_on, test_user):
    """Two different real clients (distinct X-Forwarded-For) arriving via the
    same proxy hop (same REMOTE_ADDR). Client B must not be locked out by A."""
    c = app.test_client()
    proxy = {"REMOTE_ADDR": "10.0.0.5"}
    for _ in range(10):
        c.post("/login", data={"email": test_user["email"], "password": "wrong"},
               environ_base=proxy, headers={"X-Forwarded-For": "198.51.100.1"})
    resp = c.post("/login", data={"email": test_user["email"], "password": test_user["password"]},
                  environ_base=proxy, headers={"X-Forwarded-For": "198.51.100.2"})
    assert resp.status_code != 429, "client B was rate-limited by client A's failed logins"


# ── PII IN LOGS ──────────────────────────────────────────────────────────────
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _pii_hits(caplog, extra=()):
    hits = []
    for r in caplog.records:
        msg = r.getMessage()
        if EMAIL_RE.search(msg) or any(x in msg for x in extra):
            hits.append(f"{r.name}:{r.levelname}: {msg[:160]}")
    return hits


def test_auth_flows_do_not_log_email_or_password(app, test_user, caplog):
    caplog.set_level(logging.DEBUG)
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf_token"] = CSRF_TOKEN
    with mock.patch("app.send_reset_email", return_value=True), \
         mock.patch("app.send_verification_email", return_value=True):
        c.post("/login", data={"email": test_user["email"], "password": "WrongPass9!"})
        c.post("/login", data={"email": "ghost@example.com", "password": "WrongPass9!"})
        c.post("/login", data={"email": test_user["email"], "password": test_user["password"]})
        c.post("/forgot-password", data={"csrf_token": CSRF_TOKEN, "email": test_user["email"]})
        c.post("/forgot-password", data={"csrf_token": CSRF_TOKEN, "email": "ghost@example.com"})
    hits = _pii_hits(caplog, extra=("WrongPass9!", test_user["password"]))
    assert not hits, hits


def test_admin_extend_trial_does_not_log_email(app, test_user, db_conn, caplog):
    """F-08 regression: the INFO (success) and ERROR paths used to log the target's email."""
    caplog.set_level(logging.DEBUG)
    db_conn.execute("UPDATE users SET fallback_entitlement='basic', trial_ends_at='2026-01-01 00:00:00' WHERE id=?", (test_user["id"],))
    with mock.patch("app.ADMIN_USER_ID", test_user["id"]), mock.patch("app.ADMIN_SECRET", SECRET):
        r = _client(app, test_user["id"], SECRET).post("/admin/extend-trial",
                                                        data={"csrf_token": CSRF_TOKEN, "email": test_user["email"]})
    assert r.status_code == 200, "precondition: the grant (and its INFO log line) actually happened"
    assert any("Feedback trial extension granted" in m for m in caplog.messages)
    assert not _pii_hits(caplog)


def test_admin_extend_trial_error_path_does_not_log_email(app, test_user, db_conn, caplog):
    caplog.set_level(logging.DEBUG)
    db_conn.execute("UPDATE users SET fallback_entitlement='basic', trial_ends_at='2026-01-01 00:00:00' WHERE id=?", (test_user["id"],))
    with mock.patch("app.ADMIN_USER_ID", test_user["id"]), mock.patch("app.ADMIN_SECRET", SECRET),          mock.patch("app.sync_account_locks", side_effect=RuntimeError("boom")):
        r = _client(app, test_user["id"], SECRET).post("/admin/extend-trial",
                                                        data={"csrf_token": CSRF_TOKEN, "email": test_user["email"]})
    assert r.status_code == 500
    assert any("admin_extend_trial error" in m for m in caplog.messages)
    assert not _pii_hits(caplog)


def test_feedback_and_delete_account_do_not_log_email(app, auth_client, test_user, caplog):
    caplog.set_level(logging.DEBUG)
    with mock.patch("requests.post") as rp:
        rp.return_value.status_code = 201
        auth_client.post("/profile/send-feedback", data={"csrf_token": CSRF_TOKEN, "message": "hello"})
    auth_client.post("/settings/delete-account", data={"csrf_token": CSRF_TOKEN, "confirm_email": "wrong@example.com"})
    assert not _pii_hits(caplog), _pii_hits(caplog)


# ── SECURITY HEADERS ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/", "/login", "/privacy", "/sw.js", "/static/manifest.json"])
def test_security_headers_present(client, path):
    h = client.get(path).headers
    assert h.get("X-Content-Type-Options") == "nosniff"
    assert h.get("X-Frame-Options") == "DENY"
    assert "max-age=" in h.get("Strict-Transport-Security", "")
    assert "frame-ancestors 'none'" in h.get("Content-Security-Policy", "")
    assert h.get("Referrer-Policy")


def test_authenticated_pages_are_no_store(auth_client, test_account):
    for p in ("/", "/manage", "/transactions", "/forecast", "/settings", "/api/snapshot?days=7"):
        assert "no-store" in auth_client.get(p).headers.get("Cache-Control", ""), p


def test_session_cookie_flags(app, test_user):
    """Production's PostgresSessionInterface sets the cookie itself; check
    its flags directly from source since tests swap in cookie sessions."""
    import inspect, app as app_mod
    src = inspect.getsource(app_mod.PostgresSessionInterface)
    assert 'httponly=True' in src and 'secure=True' in src and 'samesite="Lax"' in src
