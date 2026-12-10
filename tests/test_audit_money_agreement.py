"""
Audit (Nov 2026) - numbers must agree across pages.

Same hand-worked scenarios as test_audit_money_oracles.py. Here the question
is whether Home, /api/snapshot, /forecast and /calendar tell the same story
for the same frozen day, and match the hand-worked balances.

S1 hand-worked daily ledger (today Wed 11 Nov 2026):
  Current 1234.56
    12 Nov  Water          -0.01   -> 1234.55
    16 Nov  Rent         -850.00   ->  384.55
    20 Nov  Auto-save     -50.00   ->  334.55   (lowest point)
    25 Nov  Gift          -45.50
    25 Nov  Salary      +2000.00   -> 2289.05
    30 Nov  Phone/Gym  -42.98      -> 2246.07
  Cash     40.05 unchanged
  Savings 2500.00
    20 Nov  ISA top-up   -100.00, Car fund -200.00, Auto-save +50.00 -> 2250.00
  ISA     1000.10 unchanged
  End of cycle (30 Nov) spending = 2246.07 + 40.05 = 2286.12  == Home Safe to Spend / EoC
"""
import html as _html
import json
import re
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.test_audit_money_oracles import (TODAY, _seed_s1, _seed_s2, _seed_s4, home_figures, make_user)  # noqa: F401

EPS = 1e-6


def snapshot(app, client, days, today=TODAY):
    with frozen_today(today), app.app_context():
        r = client.get(f"/api/snapshot?days={days}")
    assert r.status_code == 200
    return r.get_json()


def forecast_snapshots(app, client, today=TODAY):
    with frozen_today(today), app.app_context():
        body = client.get("/forecast").get_data(as_text=True)
    m = re.search(r"data-snapshots='([^']*)'", body)
    assert m, "data-snapshots attribute not found"
    return {s["date"]: s for s in json.loads(_html.unescape(m.group(1)))}


def _bal(snap_acc, name):
    return snap_acc[name]["balance_on_date"]


def test_snapshot_to_cycle_end_matches_hand_ledger(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    s = snapshot(app, c, days=19)          # 11 Nov + 19 = 30 Nov (cycle end)
    a = s["accounts"]
    assert s["date"] == "30/11/2026"
    for name, exp in {"Current": 2246.07, "Cash": 40.05, "Savings": 2250.00, "ISA": 1000.10}.items():
        assert abs(_bal(a, name) - exp) < EPS, (name, _bal(a, name))
    assert abs(a["Current"]["min_balance"] - 334.55) < EPS and a["Current"]["min_balance_date"] == "20/11/2026"


def test_home_end_of_cycle_equals_snapshot_spending_total(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    a = snapshot(app, c, days=19)["accounts"]
    spending_at_end = round(_bal(a, "Current") + _bal(a, "Cash"), 2)
    f = home_figures(app, c)
    assert f"{spending_at_end:,.2f}" == f["eoc"] == "2,286.12"
    # Owner decision 10 Dec 2026: the headline is the projection's lowest
    # point, Current 334.55 on 20 Nov + Cash 40.05 (unchanged) = 374.60
    low = round(a["Current"]["min_balance"] + a["Cash"]["min_balance"], 2)
    assert f"{low:,.2f}" == f["safe"] == "374.60"


def test_forecast_page_agrees_with_snapshot_and_ledger(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    fs = forecast_snapshots(app, c)
    for iso, exp in {"2026-11-12": 1234.55, "2026-11-16": 384.55, "2026-11-20": 334.55,
                     "2026-11-25": 2289.05, "2026-11-30": 2246.07}.items():
        assert abs(fs[iso]["Current"] - exp) < EPS, (iso, fs[iso]["Current"])
    assert abs(fs["2026-11-30"]["Savings"] - 2250.00) < EPS


def test_snapshot_bill_dates_match_overview_shifting(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    s = snapshot(app, c, days=19)
    due = {b["name"]: b["iso"] for b in s["bills_due"]}
    assert due["Rent"] == "2026-11-16" and due["Phone"] == "2026-11-30" and due["Gym"] == "2026-11-30"


def test_calendar_scheduled_totals_agree(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    with frozen_today(TODAY), app.app_context():
        body = c.get("/calendar?month=2026-11").get_data(as_text=True)
    m = re.search(r"var FUTURE_DAY_DATA = (\{.*?\});", body)
    fd = json.loads(m.group(1))
    # Bills/events per day, all accounts (calendar is not Safe-to-Spend scoped)
    assert fd["2026-11-16"]["bills"] == 850.00
    assert fd["2026-11-25"]["bills"] == 45.50 and fd["2026-11-25"]["income"] == 2000.00
    assert fd["2026-11-30"]["bills"] == pytest.approx(42.98, abs=EPS)


def test_locked_accounts_absent_from_snapshot_and_forecast(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s2(db_conn, uid)
    a = snapshot(app, c, days=19)["accounts"]
    assert set(a) == {"Current", "Savings"}
    assert abs(_bal(a, "Current") - 450.00) < EPS and abs(_bal(a, "Savings") - 200.00) < EPS
    fs = forecast_snapshots(app, c)
    assert "Old Current" not in fs["2026-11-30"] and "Locked Savings" not in fs["2026-11-30"]


def test_s4_snapshot_at_safe_boundary_supports_oracle(app, db_conn, make_user):
    """The projection on Thu 12 Nov (the day before the next payday) is
    300 - 50 = 250.00. Since owner decision 4-5 Dec 2026 Home's Safe to Spend
    follows the selected period; this dip is what its Lowest point line shows."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    a = snapshot(app, c, days=1)["accounts"]
    assert abs(_bal(a, "Current") - 250.00) < EPS


def test_s4_home_safe_agrees_with_snapshot_at_period_end(app, db_conn, make_user):
    """Owner decision 4-5 Dec 2026: the figures follow the selected period, so
    End of cycle agrees with the projection at the period end (Sat 5 Dec).
    Owner decision 10 Dec 2026: the Safe to Spend headline is the projection's
    lowest point over the same period (Thu 12 Nov, 250.00)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    # 11 Nov + 24 days = 5 Dec: 300 - 50 - 200 + 4 x 500 = 2,050.00
    a = snapshot(app, c, days=24)["accounts"]
    assert abs(_bal(a, "Current") - 2050.00) < EPS
    assert (a["Current"]["min_balance"], a["Current"]["min_balance_date"]) == (250.00, "12/11/2026")
    f = home_figures(app, c)
    assert (f["eoc"], f["safe"]) == ("2,050.00", "250.00")
