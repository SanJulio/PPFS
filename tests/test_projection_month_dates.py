"""
The shared projection (_simulate_balances: Future Balances, Can I Afford This,
and the Safe to Spend headline) works out monthly bill and savings-transfer
dates the same way Safe to Spend's lists do:

  (a) a bill set for a day the month doesn't have moves to the month's last
      day, then a weekend date moves to the Monday (even into the next month);
  (b) a savings transfer due early next month is counted, however close it
      is (it used to be skipped when under 5 days away), and a transfer set
      for the 31st moves to the month's last day.

Every expected value is worked out by hand. Weekdays: Wed 11 Nov 2026, Sat 28
Nov 2026, Mon 30 Nov 2026, Wed 20 Jan 2027, Sun 31 Jan 2027, Mon 1 Feb 2027,
Wed 10 Feb 2027, Sun 28 Feb 2027, Mon 1 Mar 2027, Tue 30 Mar 2027.
"""
from datetime import date

from tests.audit_clock import frozen_today
from tests.test_audit_money_oracles import acc, approx, bill, home_figures, make_user, rule  # noqa: F401
from tests.test_safe_to_spend_period import _api


def _snap(app, client, today, days):
    with frozen_today(today), app.app_context():
        return client.get(f"/api/snapshot?days={days}").get_json()


def _current(snap):
    cur = snap["accounts"]["Current"]
    return cur["min_balance"], cur["min_balance_date"]


# ── (a) monthly bill on a day the month lacks ───────────────────────────────
def test_day31_bill_falls_on_the_30th_in_november(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    bill(db_conn, uid, "Day31", 100.00, 31, "Current")
    # 11 Nov + 30 days = 11 Dec. Nov has 30 days -> Mon 30 Nov: 1000 - 100 = 900.
    # 31 Dec is after 11 Dec. Was: no bill at all, minimum 1,000.00 "Today".
    assert _current(_snap(app, c, date(2026, 11, 11), 30)) == (900.00, "30/11/2026")
    # Headline (manual cycle 1-30 Nov) agrees with Bills Left and End of cycle
    f = home_figures(app, c, today=date(2026, 11, 11))
    assert (f["safe"], f["bills_left"], f["eoc"]) == ("900.00", "100.00", "900.00")


def test_day31_bill_on_a_sunday_moves_to_monday_1_feb(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    bill(db_conn, uid, "Day31", 100.00, 31, "Current")
    # 20 Jan + 20 days = 9 Feb. Sun 31 Jan -> Mon 1 Feb: 900.00. Feb has no
    # 31st -> 28 Feb, after 9 Feb. Was: skipped (no 31 Feb to start from).
    assert _current(_snap(app, c, date(2027, 1, 20), 20)) == (900.00, "01/02/2027")


def test_day30_bill_in_february_moves_to_monday_1_march(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    bill(db_conn, uid, "Day30", 100.00, 30, "Current")
    # 10 Feb + 30 days = 12 Mar. Feb 2027 has 28 days -> Sun 28 Feb -> Mon
    # 1 Mar: 900.00. 30 Mar is after 12 Mar, so charged once only.
    snap = _snap(app, c, date(2027, 2, 10), 30)
    assert _current(snap) == (900.00, "01/03/2027")
    approx(snap["accounts"]["Current"]["balance_on_date"], 900.00)


def test_yearly_bill_on_the_31st_of_a_30_day_month(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    bill(db_conn, uid, "Annual", 60.00, 31, "Current", freq="yearly", month=11)
    # November has 30 days -> Mon 30 Nov: 940.00
    assert _current(_snap(app, c, date(2026, 11, 11), 30)) == (940.00, "30/11/2026")


def test_ordinary_bill_is_charged_once_per_month(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    bill(db_conn, uid, "Phone", 10.00, 12, "Current")
    # Thu 12 Nov, Sat 12 Dec -> Mon 14 Dec, Tue 12 Jan 2027 (11 Nov + 62 days = 12 Jan)
    snap = _snap(app, c, date(2026, 11, 11), 62)
    approx(snap["accounts"]["Current"]["balance_on_date"], 970.00)


# ── (b) savings transfer early next month ───────────────────────────────────
def test_transfer_three_days_away_next_month_is_counted(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    rule(db_conn, uid, "Pot", 50.00, 1, "Current", "")
    # Sat 28 Nov + 7 days = 5 Dec. Tue 1 Dec is 3 days away: 1000 - 50 = 950.
    # Was: skipped as "next month and under 5 days away", minimum 1,000.00.
    assert _current(_snap(app, c, date(2026, 11, 28), 7)) == (950.00, "01/12/2026")
    # A selected period that includes 1 Dec counts it in the headline too
    approx(_api(app, c, "2026-11-28", "2026-12-05", today=date(2026, 11, 28))["safe_spending"], 950.00)


def test_transfer_on_the_31st_falls_on_the_30th(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    acc(db_conn, uid, "Savings", 0.00, "savings")
    rule(db_conn, uid, "Pot", 50.00, 31, "Current", "Savings")
    # Nov has 30 days -> 30 Nov (transfers don't move off weekends; it's a
    # Monday anyway): Current 950, Savings 50. 31 Dec is after 11 Dec.
    snap = _snap(app, c, date(2026, 11, 11), 30)
    assert _current(snap) == (950.00, "30/11/2026")
    approx(snap["accounts"]["Savings"]["balance_on_date"], 50.00)
    # Safe to Spend (manual cycle 1-30 Nov) counts it the same way
    f = home_figures(app, c, today=date(2026, 11, 11))
    assert (f["safe"], f["eoc"]) == ("950.00", "950.00")
