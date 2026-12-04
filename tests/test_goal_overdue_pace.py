"""
Production crash (GET /manage -> 500): _build_goal_display() did
    gap = pace["monthly_pace"] - current_monthly
but _suggest_goal_pace() returns monthly_pace=None (overdue=True) when the
target date is today or already past. Any active goal with such a target
date and a positive real or estimated pace (projection state "projected",
so days_over_target > 0) raised TypeError and took the whole page down.

monthly_pace is None on exactly one path: days_remaining <= 0 (target date
today or past). No target date / an unparseable one makes the whole pace
None (already guarded); a reached goal gets monthly_pace 0.0, not None.

Today is frozen to Wed 11 Nov 2026.
"""
import datetime

import pytest

from tests.audit_clock import frozen_today
from tests.conftest import csrf  # noqa: F401

TODAY = datetime.date(2026, 11, 11)
OVERDUE_TARGETS = {
    "target_today": "2026-11-11",        # days_remaining == 0
    "target_yesterday": "2026-11-10",    # days_remaining == -1
    "target_long_past": "2025-06-30",    # days_remaining == -499
}


@pytest.fixture(autouse=True)
def _frozen_today():
    with frozen_today(TODAY):
        yield


def _progress(target=1000.0, achieved=200.0):
    return {"target_amount": target, "progress_amount": achieved, "raw_ratio": achieved / target}


@pytest.mark.parametrize("target_date", OVERDUE_TARGETS.values(), ids=OVERDUE_TARGETS.keys())
def test_overdue_target_gives_no_monthly_pace(app, target_date):
    """The only None path: target date today or past."""
    import app as app_module
    pace = app_module._suggest_goal_pace(1000.0, 200.0, target_date)
    assert pace["overdue"] is True and pace["monthly_pace"] is None
    assert pace["remaining_amount"] == 800.0


@pytest.mark.parametrize("target_date", OVERDUE_TARGETS.values(), ids=OVERDUE_TARGETS.keys())
def test_build_goal_display_with_overdue_target_does_not_crash(app, target_date):
    import app as app_module
    progress = _progress()
    pace = app_module._suggest_goal_pace(progress["target_amount"], progress["progress_amount"], target_date)
    # 10/day: 800 left -> 80 days -> Mon 30 Jan 2027, after any of these targets
    proj = app_module._project_goal_completion(progress, 10.0, target_date)
    assert proj["state"] == "projected" and proj["days_over_target"] > 0   # the crash precondition
    g = {"name": "Holiday", "goal_type": "savings", "status": "active", "target_date": target_date,
         "progress": progress, "pace": pace, "projection": proj}
    d = app_module._build_goal_display(g)
    # No required pace once the date has passed, so no "extra £/month" figure
    assert d["extra_monthly_needed"] is None
    # How late the projection is stays a real, computed figure
    assert d["months_behind"] == round(proj["days_over_target"] / 30.44, 1)


def _add_goal(db_conn, uid, name, target, target_date):
    cur = db_conn.cursor()
    cur.execute("INSERT INTO goals (user_id, name, goal_type, target_amount, target_date, status, created_at) "
                "VALUES (?,?,?,?,?,?,?)", (uid, name, "savings", target, target_date, "active", "2026-08-01"))
    db_conn.commit()
    return cur.lastrowid


def _get_manage(app, client):
    with frozen_today(TODAY), app.app_context():
        return client.get("/manage?tab=goals")


def test_manage_renders_overdue_goal_with_real_pace(app, auth_client, db_conn, test_user):
    """Real tracked pace: two logged contributions."""
    uid = test_user["id"]
    gid = _add_goal(db_conn, uid, "Overdue real pace", 1000.0, "2026-10-31")
    for amt, day in ((100.0, "2026-10-01"), (100.0, "2026-11-01")):
        db_conn.execute("INSERT INTO goal_contributions (goal_id, user_id, amount, date, note) VALUES (?,?,?,?,?)",
                        (gid, uid, amt, day, ""))
    db_conn.commit()
    r = _get_manage(app, auth_client)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "Overdue real pace" in body and "31/10/2026" in body


def test_manage_renders_overdue_goal_with_estimated_pace(app, auth_client, db_conn, test_user):
    """Estimated (Safe to Spend fallback) pace: no contributions, but real
    recurring income above bills, so the fallback gives a positive pace."""
    uid = test_user["id"]
    db_conn.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                    ("Current", 1000.0, "current", 1, uid, 1))
    db_conn.execute("INSERT INTO income (name,amount,frequency,account,day,user_id,rule_type,rule_config) "
                    "VALUES (?,?,?,?,?,?,?,?)", ("Salary", 2000.0, "monthly", "Current", 25, uid, "fixed_date", '{"day": 25}'))
    db_conn.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                    ("Rent", 500.0, 15, "Current", "monthly", uid))
    db_conn.commit()
    _add_goal(db_conn, uid, "Overdue estimate", 50000.0, "2026-09-30")
    r = _get_manage(app, auth_client)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "Overdue estimate" in body and "30/09/2026" in body
