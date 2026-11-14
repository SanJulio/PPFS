"""
F-22 (staging Postgres only): home() runs
    ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_dismissed ...
on every Postgres request (app.py ~1882). Even when the column exists, ALTER
TABLE first takes an ACCESS EXCLUSIVE lock on users. Any other open
transaction that has read users (a pg_dump, a reporting query, a script)
makes that ALTER wait - and while it waits, every other query on users,
including every other visitor's load_user(), queues behind it.

Found when this harness's own snapshot connection was left idle-in-
transaction: one Home request stalled for 3.5 hours and blocked a separate
plain SELECT on users. The harness now uses autocommit; these tests recreate
the condition deliberately and always release it in finally.

Connections here carry lock_timeout=15s (conftest _TIMEOUTS), so the
"actual" failure is bounded instead of hanging.
"""
import threading
import time

import psycopg2
import pytest

from tests.staging.conftest import _assert_staging
from tests.test_audit_money_oracles import _seed_s1, home_figures


def _reader_holding_users(url):
    """Read-only, NOT autocommit: one SELECT on users, then left open -
    i.e. exactly what pg_dump or any long read does."""
    c = psycopg2.connect(url, sslmode="require")
    c.set_session(readonly=True)
    _assert_staging(c)                      # rolls back its own check
    cur = c.cursor()
    cur.execute("SELECT count(*) FROM users")
    cur.fetchone()
    return c                                 # now idle in transaction


def test_control_home_renders_without_a_concurrent_reader(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    t0 = time.monotonic()
    f = home_figures(app, c)
    assert f["safe"] == "2,286.12"
    assert time.monotonic() - t0 < 14


@pytest.mark.xfail(strict=True, reason="F-22: Home's per-request ALTER TABLE users waits on any open reader of users")
def test_home_is_not_blocked_by_an_unrelated_reader(app, db_conn, make_user, staging_url):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    holder = _reader_holding_users(staging_url)
    try:
        t0 = time.monotonic()
        f = home_figures(app, c)
        elapsed = time.monotonic() - t0
    finally:
        holder.rollback()
        holder.close()
    assert elapsed < 10, f"Home took {elapsed:.1f}s waiting on a lock"
    assert f["safe"] == "2,286.12"


@pytest.mark.xfail(strict=True, reason="F-22: a queued Home ALTER blocks other users' plain reads of the users table")
def test_waiting_home_request_does_not_block_other_users_reads(app, db_conn, make_user, staging_url):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    holder = _reader_holding_users(staging_url)
    other = None
    t = threading.Thread(target=lambda: home_figures(app, c), daemon=True)
    try:
        t.start()
        time.sleep(3)                         # let Home's ALTER enter the lock queue
        other = psycopg2.connect(staging_url, sslmode="require", options="-c lock_timeout=5000")
        other.set_session(readonly=True, autocommit=True)
        _assert_staging(other)
        cur = other.cursor()
        blocked = False
        try:
            cur.execute("SELECT id FROM users WHERE email = 'test1@example.com'")   # what load_user does
            cur.fetchone()
        except psycopg2.errors.LockNotAvailable:
            blocked = True
    finally:
        holder.rollback()
        holder.close()
        if other is not None:
            other.close()
        t.join(timeout=30)
    assert not blocked, "an unrelated read of users timed out behind Home's queued ALTER TABLE"
