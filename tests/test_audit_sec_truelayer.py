"""
Audit (Nov 2026) - TrueLayer routes, fully mocked. No request ever leaves the
process: requests.get/post are patched, and any unexpected call fails.
"""
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest

from tests.conftest import CSRF_TOKEN


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._p = payload
        self.text = str(payload)

    def json(self):
        return self._p


def _no_network(*a, **kw):
    raise AssertionError(f"unexpected outbound HTTP call: {a[:1]}")


@pytest.fixture(autouse=True)
def _sqlite_compat(app):
    """_ensure_bank_connections_table() issues Postgres-only DDL (DEFAULT NOW())
    that SQLite can't parse; the table already exists in the test schema.
    SQLite also returns token_expiry as TEXT, so token lookup is stubbed to
    read the stored access_token directly. Neither affects production."""
    import app as app_mod

    def _tok(uid):
        conn = app_mod._get_bank_connection(uid)
        return conn["access_token"] if conn else None
    with mock.patch("app._ensure_bank_connections_table"), mock.patch("app._get_valid_token", side_effect=_tok):
        yield


@pytest.fixture
def no_net():
    with mock.patch("requests.get", side_effect=_no_network) as g, \
         mock.patch("requests.post", side_effect=_no_network) as p:
        yield g, p


def _token_ok(*a, **kw):
    return _Resp(200, {"access_token": "AT_attacker", "refresh_token": "RT_attacker", "expires_in": 3600})


def _me_ok(*a, **kw):
    return _Resp(200, {"results": [{"provider_id": "mock-bank"}]})


# ── LIVE / SANDBOX GATE ──────────────────────────────────────────────────────
def test_env_defaults_to_sandbox(app):
    # Must depend on the `app` fixture: importing app.py before conftest has
    # pointed database.py at SQLite runs init_db() against .env's DATABASE_URL
    # (see finding F-11).
    import app as app_mod
    assert app_mod.TRUELAYER_ENV == "sandbox" and app_mod.TRUELAYER_LIVE is False
    assert "sandbox" in app_mod.TRUELAYER_AUTH_URL and "sandbox" in app_mod.TRUELAYER_API_URL


@pytest.mark.parametrize("path", ["/connect-bank", "/sync-bank"])
def test_gated_routes_do_nothing_when_not_live(auth_client, no_net, path):
    with mock.patch("app.TRUELAYER_LIVE", False):
        resp = auth_client.get(path)
    assert resp.status_code == 302 and "coming+soon" in resp.headers["Location"].replace("%20", "+")


def test_actions_page_hides_connect_button_when_not_live(auth_client):
    with mock.patch("app.TRUELAYER_LIVE", False):
        body = auth_client.get("/actions").get_data(as_text=True)
    assert "/connect-bank" not in body or "coming soon" in body.lower()


@pytest.mark.xfail(strict=True, reason="F-10: /truelayer/callback is not behind the TRUELAYER_LIVE gate - exchanges a code and stores tokens in sandbox mode")
def test_callback_is_gated_when_not_live(auth_client, test_user, db_conn):
    with mock.patch("app.TRUELAYER_LIVE", False), \
         mock.patch("requests.post", side_effect=_token_ok), mock.patch("requests.get", side_effect=_me_ok):
        auth_client.get("/truelayer/callback?code=abc")
    row = db_conn.execute("SELECT 1 FROM bank_connections WHERE user_id=?", (test_user["id"],)).fetchone()
    assert row is None, "callback stored a bank connection while TrueLayer is not live"


# ── OAUTH STATE / CALLBACK CSRF ──────────────────────────────────────────────
@pytest.mark.xfail(strict=True, reason="F-09: /connect-bank sends no OAuth `state` parameter")
def test_connect_bank_sends_state(auth_client):
    with mock.patch("app.TRUELAYER_LIVE", True):
        loc = auth_client.get("/connect-bank").headers["Location"]
    assert "state" in parse_qs(urlparse(loc).query)


@pytest.mark.xfail(strict=True, reason="F-09: callback accepts any code with no state check - attacker's bank can be bound to victim")
def test_callback_rejects_code_without_matching_state(auth_client, test_user, db_conn):
    db_conn.execute("INSERT INTO bank_connections (user_id,provider,access_token,refresh_token) VALUES (?,?,?,?)",
                    (test_user["id"], "victim-bank", "AT_victim", "RT_victim"))
    with mock.patch("app.TRUELAYER_LIVE", True), \
         mock.patch("requests.post", side_effect=_token_ok), mock.patch("requests.get", side_effect=_me_ok):
        auth_client.get("/truelayer/callback?code=ATTACKER_CODE")
    tokens = [r[0] for r in db_conn.execute("SELECT access_token FROM bank_connections WHERE user_id=?", (test_user["id"],))]
    assert tokens == ["AT_victim"], f"victim's bank connection replaced: {tokens}"


def test_callback_error_param_is_escaped_on_actions_page(auth_client):
    with mock.patch("app.TRUELAYER_LIVE", True):
        resp = auth_client.get("/truelayer/callback?error=<script>x()</script>", follow_redirects=True)
    assert "<script>x()</script>" not in resp.get_data(as_text=True)


def test_callback_token_exchange_failure_is_handled(auth_client, test_user, db_conn):
    with mock.patch("app.TRUELAYER_LIVE", True), \
         mock.patch("requests.post", return_value=_Resp(400, {"error": "invalid_grant"})), \
         mock.patch("requests.get", side_effect=_no_network):
        resp = auth_client.get("/truelayer/callback?code=bad")
    assert resp.status_code == 302 and "failed" in resp.headers["Location"]
    assert db_conn.execute("SELECT 1 FROM bank_connections WHERE user_id=?", (test_user["id"],)).fetchone() is None


# ── SYNC (mocked, LIVE patched on) ───────────────────────────────────────────
def test_sync_bank_uses_only_current_users_connection(app, auth_client, test_user, test_account, db_conn):
    db_conn.execute("INSERT INTO users (email,password,created_at,verified) VALUES ('other_tl@example.com','x','2026-01-01',1)")
    other = db_conn.execute("SELECT id FROM users WHERE email='other_tl@example.com'").fetchone()[0]
    db_conn.execute("INSERT INTO bank_connections (user_id,provider,access_token,refresh_token,token_expiry) VALUES (?,?,?,?,?)",
                    (other, "b", "AT_OTHER", "RT", "2099-01-01 00:00:00"))
    seen = []

    def _get(url, headers=None, **kw):
        seen.append(headers.get("Authorization"))
        return _Resp(200, {"results": []})
    try:
        with mock.patch("app.TRUELAYER_LIVE", True), mock.patch("requests.get", side_effect=_get), \
             mock.patch("requests.post", side_effect=_no_network):
            resp = auth_client.get("/sync-bank")
        assert "AT_OTHER" not in " ".join(filter(None, seen))
        assert resp.status_code == 302 and "No+bank+connected" in resp.headers["Location"]
    finally:
        db_conn.execute("DELETE FROM bank_connections WHERE user_id=?", (other,))
        db_conn.execute("DELETE FROM users WHERE id=?", (other,))


def test_sync_bank_is_a_state_changing_get(auth_client, test_user, test_account, db_conn):
    """Documents (does not assert a bug): /sync-bank imports transactions and
    updates balances on a plain GET, so a cross-site link triggers a sync of
    the victim's *own* bank. Impact is limited to an unrequested sync."""
    db_conn.execute("INSERT INTO bank_connections (user_id,provider,access_token,refresh_token,token_expiry) VALUES (?,?,?,?,?)",
                    (test_user["id"], "b", "AT", "RT", "2099-01-01 00:00:00"))

    def _get(url, headers=None, **kw):
        if url.endswith("/accounts"):
            return _Resp(200, {"results": [{"account_id": "a1", "display_name": "Current"}]})
        if "/balance" in url:
            return _Resp(200, {"results": [{"current": 1234.56}]})
        return _Resp(200, {"results": [{"transaction_id": "t1", "timestamp": "2026-11-01T00:00:00Z",
                                         "description": "SYNCED", "amount": -5.0}]})
    with mock.patch("app.TRUELAYER_LIVE", True), mock.patch("requests.get", side_effect=_get), \
         mock.patch("requests.post", side_effect=_no_network):
        auth_client.get("/sync-bank")
    n = db_conn.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND description='SYNCED'", (test_user["id"],)).fetchone()[0]
    db_conn.execute("DELETE FROM bank_connections WHERE user_id=?", (test_user["id"],))
    assert n == 1
