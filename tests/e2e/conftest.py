"""
Browser E2E harness (Playwright, sync API).

Opt-in only: collected when RUN_E2E=1, so the normal `pytest` run (and CI)
never imports Playwright or changes its pass/skip counts.

    RUN_E2E=1 python -m pytest tests/e2e -q

Serves the *same* disposable-SQLite Flask app the unit suite uses (tests/
conftest.py's session-scoped `app` fixture) on a throwaway localhost port.
For the server's whole lifetime:
  - Brevo email senders are replaced with recorders (nothing is sent),
  - requests.get/post and every requests.Session request (which covers the
    Google login metadata fetch) raise for any non-localhost URL,
  - the Stripe SDK calls the app makes raise unless a test overrides them,
  - bank holidays are pinned (tests/audit_clock.BANK_HOLIDAYS), so gov.uk
    is never fetched,
  - every browser context aborts requests to Google's login domains.
No staging or production database is involved. Before anything starts,
tests/e2e/safety.py refuses to run if the environment or .env holds a live
Stripe key, a Brevo key or the production database host.
"""
import os
import sqlite3
import threading
import uuid
from pathlib import Path
from unittest import mock

import pytest

from tests.e2e.safety import refusal_message, unsafe_environment

if os.environ.get("RUN_E2E") != "1":
    collect_ignore_glob = ["test_*.py"]
else:
    _problems = unsafe_environment()
    if _problems:
        raise pytest.UsageError(refusal_message(_problems))

ARTIFACTS = Path(__file__).parent / "artifacts"
VIEWPORTS = {"desktop": {"width": 1280, "height": 800}, "mobile": {"width": 412, "height": 915}}
PASSWORD = "E2ePass1!x"
GOOGLE_LOGIN_HOSTS = ("accounts.google.com", "oauth2.googleapis.com", "openidconnect.googleapis.com",
                      "www.googleapis.com")


class _Blocked(Exception):
    pass


def _guard_http(real):
    def _call(url, *a, **kw):
        if "://localhost" in str(url) or "://127.0.0.1" in str(url):
            return real(url, *a, **kw)
        raise _Blocked(f"outbound HTTP blocked in E2E: {url}")
    return _call


def _local(url):
    return "://localhost" in str(url) or "://127.0.0.1" in str(url)


@pytest.fixture(scope="session")
def live_server(app):
    import requests
    import stripe
    from werkzeug.serving import make_server
    import income_engine
    from app import limiter
    from tests.audit_clock import BANK_HOLIDAYS

    real_session_request = requests.Session.request

    def guarded_session_request(self, method, url, *a, **kw):
        # Every requests.Session call, e.g. authlib fetching Google's
        # login metadata for /auth/google
        if _local(url):
            return real_session_request(self, method, url, *a, **kw)
        raise _Blocked(f"outbound HTTP blocked in E2E: {method} {url}")

    sent_emails = []
    patches = [
        mock.patch("app.send_verification_email", side_effect=lambda to, tok: sent_emails.append(("verify", to, tok)) or True),
        mock.patch("app.send_reset_email", side_effect=lambda to, url: sent_emails.append(("reset", to, url)) or True),
        mock.patch("requests.get", side_effect=_guard_http(requests.get)),
        mock.patch("requests.post", side_effect=_guard_http(requests.post)),
        mock.patch.object(stripe.checkout.Session, "create", side_effect=_Blocked("stripe blocked")),
        mock.patch.object(stripe.checkout.Session, "retrieve", side_effect=_Blocked("stripe blocked")),
        mock.patch.object(stripe.Subscription, "retrieve", side_effect=_Blocked("stripe blocked")),
        mock.patch.object(stripe.billing_portal.Session, "create", side_effect=_Blocked("stripe blocked")),
        # Account deletion cancels a customer's subscriptions
        mock.patch.object(stripe.Subscription, "list", side_effect=_Blocked("stripe blocked")),
        mock.patch.object(stripe.Subscription, "cancel", side_effect=_Blocked("stripe blocked")),
        mock.patch.object(requests.Session, "request", guarded_session_request),
        mock.patch.object(income_engine, "get_bank_holidays", return_value=set(BANK_HOLIDAYS)),
    ]
    for p in patches:
        p.start()

    srv = make_server("localhost", 0, app, threaded=True)
    port = srv.server_port
    old_server_name = app.config.get("SERVER_NAME")
    app.config["SERVER_NAME"] = f"localhost:{port}"
    limiter.enabled = False
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield {"url": f"http://localhost:{port}", "emails": sent_emails, "db_path": app._test_db_path}
    finally:
        srv.shutdown()
        app.config["SERVER_NAME"] = old_server_name
        for p in reversed(patches):
            p.stop()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


def db(live_server):
    conn = sqlite3.connect(str(live_server["db_path"]), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def e2e_user(live_server):
    """A verified throwaway user with one current account; deleted afterwards."""
    from werkzeug.security import generate_password_hash
    conn = db(live_server)
    email = f"e2e+{uuid.uuid4().hex[:8]}@example.com"
    cur = conn.execute(
        "INSERT INTO users (email,password,created_at,verified,display_name,fallback_entitlement,show_welcome_modal,onboarding_dismissed) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (email, generate_password_hash(PASSWORD), "2026-01-01", 1, "E2E", "legacy_free", 0, 1))
    uid = cur.lastrowid
    conn.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                 ("Current", 1000.0, "current", 1, uid, 1))
    yield {"id": uid, "email": email, "password": PASSWORD, "conn": conn}
    for t in ("transactions", "accounts", "scheduled_expenses", "income", "savings_rules", "future_events",
              "goal_contributions", "goals", "investments", "investment_updates", "balance_adjustments",
              "cycle_overrides", "bank_connections", "analytics_events"):
        conn.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.close()


def _abort_google_login(route):
    route.abort()


def new_page(browser, viewport="desktop"):
    ctx = browser.new_context(viewport=VIEWPORTS[viewport])
    for host in GOOGLE_LOGIN_HOSTS:
        ctx.route(f"**://{host}/**", _abort_google_login)
    page = ctx.new_page()
    page.on("dialog", lambda d: d.accept())
    return ctx, page


def login(page, base, user):
    page.goto(f"{base}/login")
    page.fill("input[name=email]", user["email"])
    page.fill("input[name=password]", user["password"])
    page.click("form[action='/login'] button")
    page.wait_for_load_state("networkidle")


def shot(page, name):
    ARTIFACTS.mkdir(exist_ok=True)
    path = ARTIFACTS / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return path
