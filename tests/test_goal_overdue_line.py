"""
"Target date has passed — £X still needed." on the goal card (Manage and
Home) for an unfinished goal whose target date is today or past. Same
wording, style and remaining amount as the Add/Edit Goal popup
(_suggest_goal_pace overdue). No pace or per-month figure is shown.

Today is frozen to Wed 11 Nov 2026. Standalone goals, progress = the sum of
logged contributions; remaining = target - contributions.
"""
import re
from datetime import date

import pytest

from tests.audit_clock import frozen_today

TODAY = date(2026, 11, 11)
MANAGE_LINE = re.compile(r'class="small mb-2 goal-overdue-line"><span class="text-danger">([^<]*)</span>')
HOME_LINE = re.compile(r'class="goal-overdue-line" style="font-size:11px;margin-top:3px;"><span class="text-danger">([^<]*)</span>')


@pytest.fixture(autouse=True)
def _frozen():
    with frozen_today(TODAY):
        yield


def _goal(db_conn, uid, target, target_date, contributed=(), name="Holiday"):
    cur = db_conn.cursor()
    cur.execute("INSERT INTO goals (user_id, name, goal_type, target_amount, target_date, status, created_at) "
                "VALUES (?,?,?,?,?,?,?)", (uid, name, "savings", target, target_date, "active", "2026-01-01"))
    gid = cur.lastrowid
    for amount, day in contributed:
        cur.execute("INSERT INTO goal_contributions (goal_id, user_id, amount, date, note) VALUES (?,?,?,?,?)",
                    (gid, uid, amount, day, ""))
    db_conn.commit()
    return gid


def _page(app, client, path):
    with frozen_today(TODAY), app.app_context():
        r = client.get(path)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _manage_lines(app, client):
    return MANAGE_LINE.findall(_page(app, client, "/manage?tab=goals"))


def _home_lines(app, client):
    return HOME_LINE.findall(_page(app, client, "/"))


TWO_HUNDRED = ((120.0, "2026-09-01"), (80.0, "2026-10-01"))    # 200.00 saved so far
EXPECTED_800 = "Target date has passed — £800.00 still needed."


@pytest.mark.parametrize("target_date", ["2026-11-11", "2026-11-10", "2025-06-30"],
                         ids=["target_today", "target_yesterday", "target_long_past"])
def test_line_shown_when_target_date_today_or_past(app, auth_client, db_conn, test_user, test_account, target_date):
    _goal(db_conn, test_user["id"], 1000.0, target_date, TWO_HUNDRED)
    # 1,000 - 200 = 800.00
    assert _manage_lines(app, auth_client) == [EXPECTED_800]
    assert _home_lines(app, auth_client) == [EXPECTED_800]


def test_remaining_amount_is_target_minus_saved(app, auth_client, db_conn, test_user, test_account):
    _goal(db_conn, test_user["id"], 2500.0, "2026-10-31", ((1000.0, "2026-08-01"), (234.56, "2026-09-01")))
    # 2,500 - (1,000 + 234.56) = 1,265.44
    expected = "Target date has passed — £1,265.44 still needed."
    assert _manage_lines(app, auth_client) == [expected]
    assert _home_lines(app, auth_client) == [expected]


def test_no_line_when_goal_reached(app, auth_client, db_conn, test_user, test_account):
    _goal(db_conn, test_user["id"], 1000.0, "2026-10-31", ((600.0, "2026-08-01"), (400.0, "2026-09-01")))
    # 1,000 saved of 1,000: nothing still needed
    assert _home_lines(app, auth_client) == []          # Home before Manage marks it completed
    assert _manage_lines(app, auth_client) == []


def test_no_line_without_a_target_date(app, auth_client, db_conn, test_user, test_account):
    _goal(db_conn, test_user["id"], 1000.0, None, TWO_HUNDRED)
    assert _manage_lines(app, auth_client) == []
    assert _home_lines(app, auth_client) == []


def test_no_line_and_card_unchanged_for_a_future_target_date(app, auth_client, db_conn, test_user, test_account):
    _goal(db_conn, test_user["id"], 1000.0, "2026-12-31", TWO_HUNDRED)
    html = _page(app, auth_client, "/manage?tab=goals")
    assert MANAGE_LINE.findall(html) == []
    assert "Target date: <strong style=\"color:#111;\">31/12/2026</strong>" in html
    assert _home_lines(app, auth_client) == []


def test_display_field_directly(app):
    import app as app_mod
    base = {"name": "Holiday", "goal_type": "savings", "projection": None, "pace": None,
            "progress": {"target_amount": 1000.0, "progress_amount": 200.0, "raw_ratio": 0.2}}
    d = lambda **kw: app_mod._build_goal_display({**base, **kw})["overdue_remaining"]   # noqa: E731
    assert d(status="active", target_date="2026-11-11") == 800.0
    assert d(status="active", target_date="2026-11-12") is None             # tomorrow: not passed
    assert d(status="active", target_date=None) is None
    assert d(status="completed", target_date="2026-11-10") is None
