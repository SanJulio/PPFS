"""
While the browser suite's live server runs, nothing can reach a real
service: no database URL, no Stripe subscription calls, no outbound HTTP,
no gov.uk bank-holiday fetch, and Google login never leaves localhost.
"""
import os

import pytest

from tests.audit_clock import BANK_HOLIDAYS
from tests.e2e.conftest import GOOGLE_LOGIN_HOSTS, _Blocked, new_page


def test_database_url_is_cleared(live_server):
    import database
    assert "DATABASE_URL" not in os.environ
    assert database.DATABASE_URL is None and database.USE_POSTGRES is False


def test_bank_holidays_are_pinned(live_server):
    import income_engine
    assert income_engine.get_bank_holidays() == set(BANK_HOLIDAYS)


@pytest.mark.parametrize("call", ["list", "cancel"])
def test_account_deletion_stripe_calls_are_blocked(live_server, call):
    import stripe
    with pytest.raises(_Blocked):
        if call == "list":
            stripe.Subscription.list(customer="cus_FAKE_NOT_REAL", status="active")
        else:
            stripe.Subscription.cancel("sub_FAKE_NOT_REAL")


def test_any_outbound_requests_session_call_is_blocked(live_server):
    import requests
    with pytest.raises(_Blocked):
        requests.Session().get("https://accounts.google.com/.well-known/openid-configuration")


def test_google_login_never_leaves_localhost(live_server, browser):
    ctx, page = new_page(browser)
    requested = []
    page.on("request", lambda r: requested.append(r.url))
    try:
        resp = page.goto(live_server["url"] + "/auth/google")
        status, final_url = resp.status, page.url
    finally:
        ctx.close()
    # The server-side metadata fetch is blocked, so the app never redirects to Google
    assert final_url.startswith(live_server["url"])
    assert status >= 500
    assert not [u for u in requested if any(h in u for h in GOOGLE_LOGIN_HOSTS)]
