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


# Pre-existing per-request DDL outside F-22's scope, listed so a NEW one fails.
# Reported as F-22b, not fixed in batch 1. The two ALTERs are the same lock
# hazard as F-22; CREATE TABLE IF NOT EXISTS on an existing table is milder.
KNOWN_OTHER = {
    "settings_save_notifications": "ALTER TABLE users ADD COLUMN IF NOT EXISTS notification_digest",
    "settings_edit_account": "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS savings_rate/savings_type",
    "quick_adjust": "CREATE TABLE IF NOT EXISTS balance_adjustments",
    "api_balance_adjustments": "CREATE TABLE IF NOT EXISTS balance_adjustments",
}


def test_onboarding_dismissed_column_comes_from_init_db():
    import database
    assert "onboarding_dismissed" in inspect.getsource(database.init_db)


@pytest.mark.parametrize("endpoint", ["home", "onboarding_dismiss"])
def test_f22_routes_run_no_ddl(app, endpoint):
    src = inspect.getsource(_view_functions(app)[endpoint])
    assert not DDL.search(src), f"{endpoint} runs DDL per request"


def test_no_new_per_request_ddl_in_any_route(app):
    offenders = {ep for ep, fn in _view_functions(app).items()
                 if fn.__module__ == "app" and DDL.search(inspect.getsource(fn))}
    assert offenders <= set(KNOWN_OTHER), f"new per-request DDL in: {sorted(offenders - set(KNOWN_OTHER))}"
