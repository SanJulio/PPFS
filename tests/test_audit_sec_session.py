"""
Audit (Nov 2026) - session lifetime and the Flask-Login remember cookie.

login_post() calls login_user(user, remember=True) and app.py sets no
REMEMBER_COOKIE_* config, so Flask-Login's defaults apply (365 days, no
Secure flag, no SameSite). These tests measure what that means in practice.
"""
import pytest
from werkzeug.security import generate_password_hash

# The db_conn fixture (pulled in via test_user) holds one app context open for
# the whole test, and Flask reuses an active app context for every request -
# so flask.g, including Flask-Login's cached g._login_user, would leak between
# "different browsers" (finding F-14). Every simulated request below runs in
# its own fresh app context so each one resolves the user from cookies only.

from tests.conftest import CSRF_TOKEN


def _req(app, client, method, path, **kw):
    with app.app_context():
        return client.open(path, method=method, **kw)


def _login(app, user):
    c = app.test_client()
    _req(app, c, "POST", "/login", data={"email": user["email"], "password": user["password"]})
    return c


def _remember_cookie(client):
    ck = client.get_cookie("remember_token", domain="localhost")
    return ck.value if ck else None


def _fresh_client_with_only_remember(app, value):
    c = app.test_client()
    c.set_cookie("remember_token", value, domain="localhost")
    return c


def _is_logged_in(app, client):
    return _req(app, client, "GET", "/settings").status_code == 200


def test_positive_control_logged_in_client_is_logged_in(app, test_user):
    assert _is_logged_in(app, _login(app, test_user))


def test_negative_control_cookieless_client_is_logged_out(app, test_user):
    assert not _is_logged_in(app, app.test_client())


def test_login_issues_remember_cookie(app, test_user):
    assert _remember_cookie(_login(app, test_user))


@pytest.mark.xfail(strict=True, reason="F-13: remember_token outlives the 24h session - login restored from it alone, for 365 days")
def test_session_expiry_actually_logs_user_out(app, test_user):
    c = _login(app, test_user)
    stolen = _remember_cookie(c)
    assert not _is_logged_in(app, _fresh_client_with_only_remember(app, stolen)), \
        "a client holding only remember_token (no session) is logged in"


@pytest.mark.xfail(strict=True, reason="F-13: remember_token set without Secure / SameSite flags")
def test_remember_cookie_flags(app, test_user):
    r = _req(app, app.test_client(), "POST", "/login", data={"email": test_user["email"], "password": test_user["password"]})
    hdr = next(h for h in r.headers.getlist("Set-Cookie") if h.startswith("remember_token="))
    assert "Secure" in hdr and "SameSite" in hdr, hdr


def test_logout_revokes_remember_cookie_in_that_browser(app, test_user):
    c = _login(app, test_user)
    _req(app, c, "GET", "/logout")
    assert not _is_logged_in(app, c)


@pytest.mark.xfail(strict=True, reason="F-13: a copied remember_token still works after the user logs out")
def test_copied_remember_token_dies_on_logout(app, test_user):
    c = _login(app, test_user)
    stolen = _remember_cookie(c)
    _req(app, c, "GET", "/logout")
    assert not _is_logged_in(app, _fresh_client_with_only_remember(app, stolen))


@pytest.mark.xfail(strict=True, reason="F-13: a copied remember_token still works after a password reset")
def test_copied_remember_token_dies_on_password_reset(app, test_user, db_conn):
    c = _login(app, test_user)
    stolen = _remember_cookie(c)
    # Simulate the end state of /reset-password (new hash written).
    db_conn.execute("UPDATE users SET password=? WHERE id=?", (generate_password_hash("BrandNew9!x"), test_user["id"]))
    assert not _is_logged_in(app, _fresh_client_with_only_remember(app, stolen))


def test_session_cookie_lifetime_is_24h(app):
    from datetime import timedelta
    assert app.permanent_session_lifetime == timedelta(hours=24)
