"""
Staging-Postgres harness. Opt-in and isolated:

    RUN_STAGING=1 python -m pytest tests/staging -q -p no:cacheprovider

Safety rules enforced here (any failure aborts the whole run):
  * DATABASE_URL is read from .env only, never from the process environment.
  * The known production host is refused outright.
  * A read-only connection must report current_database() == 'ppfs_staging'
    BEFORE app.py is imported (app.py runs init_db() at import time).
  * Every connection the app opens is re-verified as ppfs_staging before use,
    and every write this harness makes re-verifies first.
  * Test users are throwaway e2e+<run>-<n>@example.com rows, removed in
    teardown. The seeded test1..test5 users are snapshotted at session start
    and compared at session end; any difference fails the run.
  * Cookie sessions (no flask_sessions writes), email senders mocked,
    outbound HTTP and Stripe blocked.
Must run in its own process - it refuses if app.py was already imported
against SQLite by the unit suite.
"""
import os
import re
import sys
import uuid
from pathlib import Path
from unittest import mock

import pytest

if os.environ.get("RUN_STAGING") != "1":
    collect_ignore_glob = ["test_*.py"]

PROD_HOST_FRAGMENT = "dpg-d6m123a4d50c73cjavc0"
EXPECTED_DB = "ppfs_staging"
SEEDED = [f"test{i}@example.com" for i in range(1, 6)]
PER_USER_TABLES = ("transactions", "accounts", "scheduled_expenses", "income", "savings_rules", "future_events",
                   "goal_contributions", "goals", "investments", "investment_updates", "balance_adjustments",
                   "cycle_overrides", "bank_connections", "analytics_events")
RUN_ID = uuid.uuid4().hex[:6]
# Fail fast instead of hanging if anything ever waits on a lock.
_TIMEOUTS = "-c lock_timeout=15000 -c statement_timeout=60000"


def _staging_url():
    from dotenv import dotenv_values
    url = dotenv_values(Path(__file__).resolve().parents[2] / ".env").get("DATABASE_URL", "")
    if not url:
        pytest.exit("staging: no DATABASE_URL in .env", returncode=2)
    if PROD_HOST_FRAGMENT in url:
        pytest.exit("staging: .env DATABASE_URL points at PRODUCTION - refusing", returncode=2)
    return url


def _assert_staging(conn):
    cur = conn.cursor()
    cur.execute("SELECT current_database()")
    name = cur.fetchone()[0]
    cur.close()
    if not conn.autocommit:
        conn.rollback()  # end the read-only check's implicit transaction; nothing was written
    if name != EXPECTED_DB:
        raise RuntimeError(f"connected to {name!r}, expected {EXPECTED_DB!r} - refusing to continue")


def _seeded_snapshot(conn):
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE email = ANY(%s) ORDER BY id", (SEEDED,))
    ids = [r[0] for r in cur.fetchall()]
    snap = {}
    cur.execute("SELECT * FROM users WHERE id = ANY(%s) ORDER BY id", (ids,))
    snap["users"] = cur.fetchall()
    for t in PER_USER_TABLES:
        cur.execute(f"SELECT * FROM {t} WHERE user_id = ANY(%s) ORDER BY 1", (ids,))
        snap[t] = cur.fetchall()
    cur.close()
    return snap


@pytest.fixture(scope="session")
def staging_url():
    if "app" in sys.modules:
        import app as _a
        if not _a.USE_POSTGRES:
            pytest.exit("staging: app.py already imported against SQLite - run tests/staging in its own process", returncode=2)
    url = _staging_url()
    import psycopg2
    c = psycopg2.connect(url, sslmode="require", options=_TIMEOUTS)
    c.set_session(readonly=True, autocommit=True)
    _assert_staging(c)
    c.close()
    return url


@pytest.fixture(scope="session")
def app(staging_url):
    import psycopg2
    os.environ["DATABASE_URL"] = staging_url
    os.environ.setdefault("PGSSLMODE", "require")

    # Wrap psycopg2.connect so EVERY connection the app opens is verified as
    # staging before anything (including init_db at import) can use it.
    real_connect = psycopg2.connect

    def _verified_connect(*a, **kw):
        kw.setdefault("options", _TIMEOUTS)
        conn = real_connect(*a, **kw)
        _assert_staging(conn)
        return conn
    connect_patch = mock.patch("psycopg2.connect", side_effect=_verified_connect)
    connect_patch.start()

    import requests
    import stripe
    from flask.sessions import SecureCookieSessionInterface

    import database
    assert database.USE_POSTGRES, "database.py did not pick up the staging URL"
    from app import app as flask_app, limiter

    real_get, real_post = requests.get, requests.post

    def _guard(real):
        def _call(url, *a, **kw):
            if "localhost" in str(url):
                return real(url, *a, **kw)
            raise RuntimeError(f"outbound HTTP blocked in staging tests: {url}")
        return _call
    patches = [
        mock.patch("app.send_verification_email", return_value=True),
        mock.patch("app.send_reset_email", return_value=True),
        mock.patch("requests.get", side_effect=_guard(real_get)),
        mock.patch("requests.post", side_effect=_guard(real_post)),
        mock.patch.object(stripe.checkout.Session, "create", side_effect=RuntimeError("stripe blocked")),
        mock.patch.object(stripe.Subscription, "retrieve", side_effect=RuntimeError("stripe blocked")),
    ]
    for p in patches:
        p.start()
    flask_app.session_interface = SecureCookieSessionInterface()
    flask_app.config["TESTING"] = True
    flask_app.config["SERVER_NAME"] = "localhost"
    limiter.enabled = False

    # autocommit: the snapshot must not sit "idle in transaction" holding
    # AccessShare locks - home() runs ALTER TABLE users on every Postgres
    # request (F-22) and would queue behind it, stalling all users-table access.
    guard = real_connect(staging_url, sslmode="require", options=_TIMEOUTS)
    guard.set_session(readonly=True, autocommit=True)
    before = _seeded_snapshot(guard)
    try:
        yield flask_app
    finally:
        after = _seeded_snapshot(guard)
        guard.close()
        for p in reversed(patches):
            p.stop()
        connect_patch.stop()
        assert after == before, "SEEDED USERS test1..test5 CHANGED DURING THE STAGING RUN"


class _Cur:
    def __init__(self, cur):
        self._c, self.lastrowid = cur, None

    def _rows(self, rows):
        cols = [d[0] for d in self._c.description]
        return [dict(zip(cols, r)) | {i: v for i, v in enumerate(r)} for r in rows]

    def fetchone(self):
        r = self._c.fetchone()
        return self._rows([r])[0] if r else None

    def fetchall(self):
        return self._rows(self._c.fetchall())

    def close(self):
        self._c.close()

    def execute(self, sql, params=()):
        return self._owner.execute(sql, params, _cur=self)


class PgConn:
    """sqlite3-shaped wrapper so the SQLite-written oracle seeders run
    unchanged: '?' placeholders, .execute(), row['col'], cursor().lastrowid.
    Re-verifies the database before every write."""

    def __init__(self, url):
        import psycopg2
        self._conn = psycopg2.connect(url, sslmode="require", options=_TIMEOUTS)
        self._conn.autocommit = True
        _assert_staging(self._conn)

    def cursor(self):
        c = _Cur(self._conn.cursor())
        c._owner = self
        return c

    def execute(self, sql, params=(), _cur=None):
        sql = sql.replace("?", "%s")
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", sql, re.I):
            _assert_staging(self._conn)
        insert = re.match(r"\s*INSERT", sql, re.I) and "RETURNING" not in sql.upper()
        if insert:
            sql += " RETURNING id"
        cur = _cur or self.cursor()
        cur._c.execute(sql, params)
        if insert:
            cur.lastrowid = cur._c.fetchone()[0]
        return cur

    def close(self):
        self._conn.close()


@pytest.fixture
def db_conn(app, staging_url):
    c = PgConn(staging_url)
    yield c
    c.close()


@pytest.fixture
def make_user(app, db_conn):
    """Staging override: throwaway e2e+<run>-<n>@example.com users, always
    removed in teardown (runs on failure too)."""
    from werkzeug.security import generate_password_hash
    from tests.conftest import CSRF_TOKEN
    made = []

    def _make(cycle_mode="manual", cycle_start=1, employment="employed"):
        email = f"e2e+{RUN_ID}-{len(made)}@example.com"
        cur = db_conn.cursor()
        cur.execute(
            "INSERT INTO users (email,password,created_at,verified,display_name,cycle_mode,budget_cycle_start,"
            "employment_type,fallback_entitlement,onboarding_dismissed,show_welcome_modal) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (email, generate_password_hash("x"), "2026-01-01", 1, "E2E", cycle_mode, cycle_start, employment,
             "legacy_free", True, 0))   # onboarding_dismissed is BOOLEAN on Postgres
        uid = cur.lastrowid
        made.append(uid)
        c = app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
            s["csrf_token"] = CSRF_TOKEN
        return uid, c

    try:
        yield _make
    finally:
        for uid in made:
            for t in PER_USER_TABLES:
                db_conn.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
            db_conn.execute("DELETE FROM users WHERE id=? AND email LIKE 'e2e+%%@example.com'", (uid,))
