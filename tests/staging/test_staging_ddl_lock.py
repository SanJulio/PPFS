"""
F-22 regression (staging Postgres only). home() used to run
    ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_dismissed ...
on every Postgres request (app.py ~1882, and /onboarding/dismiss ~2047). Even when the column exists, ALTER
TABLE first takes an ACCESS EXCLUSIVE lock on users. Any other open
transaction that has read users (a pg_dump, a reporting query, a script)
makes that ALTER wait - and while it waits, every other query on users,
including every other visitor's load_user(), queues behind it.

Found when this harness's own snapshot connection was left idle-in-
transaction: one Home request stalled for 3.5 hours and blocked a separate
plain SELECT on users. Fixed by removing both ALTERs (init_db owns the
column) and rolling back in the except. The harness now uses autocommit; these tests recreate
the condition deliberately and always release it in finally.

Connections here carry lock_timeout=15s (conftest _TIMEOUTS), so the
"actual" failure is bounded instead of hanging.
"""
import threading
import time

import psycopg2
from tests.staging.conftest import _assert_staging
from tests.test_audit_money_oracles import _seed_s1, home_figures


def _reader_holding_users(url, table="users"):
    """Read-only, NOT autocommit: one SELECT on the table, then left open -
    i.e. exactly what pg_dump or any long read does."""
    c = psycopg2.connect(url, sslmode="require")
    c.set_session(readonly=True)
    _assert_staging(c)                      # rolls back its own check
    cur = c.cursor()
    cur.execute(f"SELECT count(*) FROM {table}")
    cur.fetchone()
    return c                                 # now idle in transaction


def test_control_home_renders_without_a_concurrent_reader(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    t0 = time.monotonic()
    f = home_figures(app, c)
    assert f["safe"] == "2,286.12"
    assert time.monotonic() - t0 < 14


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
    assert elapsed < 14, f"Home took {elapsed:.1f}s waiting on a lock"
    assert f["safe"] == "2,286.12"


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


# --- F-22b: the other per-request DDL routes ---------------------------------
# settings_save_notifications (ALTER users), settings_edit_account (ALTER
# accounts), quick_adjust / api_balance_adjustments (CREATE TABLE IF NOT
# EXISTS balance_adjustments). Each is run with an open reader on the table
# its DDL touched. With the DDL in place the ALTERs wait for lock_timeout
# (15s), the route's except swallows it and the write is lost.
from tests.conftest import CSRF_TOKEN  # noqa: E402


def _timed(holder_table, staging_url, fn):
    holder = _reader_holding_users(staging_url, holder_table)
    try:
        t0 = time.monotonic()
        result = fn()
        return time.monotonic() - t0, result
    finally:
        holder.rollback()
        holder.close()


def test_save_notifications_not_blocked_by_a_users_reader(app, db_conn, make_user, staging_url):
    uid, c = make_user()
    elapsed, r = _timed("users", staging_url, lambda: c.post(
        "/settings/save-notifications", data={"csrf_token": CSRF_TOKEN, "notification_digest": "monthly"}))
    assert r.status_code == 302
    assert elapsed < 14, f"save-notifications took {elapsed:.1f}s waiting on a lock"
    assert db_conn.execute("SELECT notification_digest FROM users WHERE id=?", (uid,)).fetchone()[0] == "monthly"


def test_edit_account_not_blocked_by_an_accounts_reader(app, db_conn, make_user, staging_url):
    uid, c = make_user()
    cur = db_conn.cursor()
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                ("Pot", 100.0, "savings", 1, uid, 1))
    aid = cur.lastrowid
    elapsed, r = _timed("accounts", staging_url, lambda: c.post("/settings/edit-account", data={
        "csrf_token": CSRF_TOKEN, "id": aid, "name": "Pot", "type": "savings", "balance": "100",
        "savings_type": "fixed", "savings_rate": "4.5"}))
    assert r.status_code == 302
    assert elapsed < 14, f"edit-account took {elapsed:.1f}s waiting on a lock"
    row = db_conn.execute("SELECT savings_type, savings_rate FROM accounts WHERE id=?", (aid,)).fetchone()
    assert row[0] == "fixed" and float(row[1]) == 4.5


def test_quick_adjust_and_history_not_blocked_by_a_reader(app, db_conn, make_user, staging_url):
    uid, c = make_user()
    db_conn.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                    ("Current", 1000.0, "current", 1, uid, 1))
    elapsed, r = _timed("balance_adjustments", staging_url, lambda: c.post("/quick-adjust", data={
        "csrf_token": CSRF_TOKEN, "account": "Current", "old_balance": "1000", "new_balance": "975.5"}))
    assert r.status_code == 200 and r.get_json()["ok"], r.get_data(as_text=True)
    assert elapsed < 14, f"quick-adjust took {elapsed:.1f}s"
    elapsed, r = _timed("balance_adjustments", staging_url, lambda: c.get("/api/balance-adjustments"))
    assert elapsed < 14, f"balance-adjustments took {elapsed:.1f}s"
    assert any(a["account"] == "Current" and a["delta"] == -24.5 for a in r.get_json()["adjustments"])
