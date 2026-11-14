"""
F-22 regression guard (runs on SQLite). Schema changes belong in
database.init_db(), never in a request handler: on Postgres an ALTER TABLE
takes an ACCESS EXCLUSIVE lock even when it's a no-op, so a per-request one
can stall the whole users table behind any open reader. The behavioural
proof is tests/staging/test_staging_ddl_lock.py; this guard catches a
reintroduction anywhere in app.py's view functions without needing Postgres.
"""
import inspect
import re

import pytest

DDL = re.compile(r"\b(ALTER\s+TABLE|CREATE\s+TABLE|DROP\s+TABLE|CREATE\s+INDEX)\b", re.I)


def _view_functions(app):
    seen = {}
    for rule in app.url_map.iter_rules():
        fn = app.view_functions.get(rule.endpoint)
        if fn is not None:
            seen[rule.endpoint] = inspect.unwrap(fn)
    return seen


# F-22b: the four other routes that used to run DDL per request. Their
# columns/table are created by init_db() on both engines.
F22B = {
    "settings_save_notifications": ["notification_digest"],
    "settings_edit_account": ["savings_rate", "savings_type"],
    "quick_adjust": ["balance_adjustments"],
    "api_balance_adjustments": ["balance_adjustments"],
}


@pytest.mark.parametrize("name", ["onboarding_dismissed", "notification_digest", "savings_rate",
                                  "savings_type", "balance_adjustments"])
def test_schema_object_comes_from_init_db(name):
    import database
    assert name in inspect.getsource(database.init_db)


@pytest.mark.parametrize("endpoint", ["home", "onboarding_dismiss", *F22B])
def test_route_runs_no_ddl(app, endpoint):
    src = inspect.getsource(_view_functions(app)[endpoint])
    assert not DDL.search(src), f"{endpoint} runs DDL per request"


def test_no_new_per_request_ddl_in_any_route(app):
    offenders = {ep for ep, fn in _view_functions(app).items()
                 if fn.__module__ == "app" and DDL.search(inspect.getsource(fn))}
    assert not offenders, f"per-request DDL in: {sorted(offenders)}"


# Behaviour still works with the DDL gone (SQLite; the Postgres lock proof is
# tests/staging/test_staging_ddl_lock.py).
from tests.conftest import CSRF_TOKEN  # noqa: E402


def test_save_notifications_persists(auth_client, db_conn, test_user):
    r = auth_client.post("/settings/save-notifications", data={"csrf_token": CSRF_TOKEN, "notification_digest": "weekly"})
    assert r.status_code == 302
    row = db_conn.execute("SELECT notification_digest FROM users WHERE id=?", (test_user["id"],)).fetchone()
    assert row[0] == "weekly"


def test_edit_account_persists_savings_type(auth_client, db_conn, test_user):
    cur = db_conn.cursor()
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                ("Pot", 100.0, "savings", 1, test_user["id"], 1))
    aid = cur.lastrowid
    r = auth_client.post("/settings/edit-account", data={"csrf_token": CSRF_TOKEN, "id": aid, "name": "Pot",
                                                         "type": "savings", "balance": "100", "savings_type": "fixed"})
    assert r.status_code == 302
    assert db_conn.execute("SELECT savings_type FROM accounts WHERE id=?", (aid,)).fetchone()[0] == "fixed"


def test_quick_adjust_then_balance_adjustments_api(auth_client, test_account):
    r = auth_client.post("/quick-adjust", data={"csrf_token": CSRF_TOKEN, "account": "Current",
                                                "old_balance": "1000", "new_balance": "975.5"})
    assert r.status_code == 200 and r.get_json()["ok"], r.get_data(as_text=True)
    adj = auth_client.get("/api/balance-adjustments").get_json()["adjustments"]
    assert any(a["account"] == "Current" and a["delta"] == -24.5 for a in adj)
