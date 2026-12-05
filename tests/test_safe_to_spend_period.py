"""
Safe to Spend follows the selected period (owner decision 4-5 Dec 2026), with
a "Lowest point" line in its breakdown and an "After this period" savings
heads-up.

The main fixture is the owner's Home screen: Fri 4 Dec 2026, automatic cycle
mode, weekly pay every Friday (paid today; next 11 Dec), cycle 4 Dec - 2 Jan.
Every expected value below is worked out by hand in the comments.

    Day      Change                                   Balance
    Fri  4 Dec  today                                  461.80
    Mon  7 Dec  -38.93 (Render, Blink Camera,           422.87
                ChatGPT, Spotify)
    Wed  9 Dec  -32.36 Gym                              390.51
    Fri 11 Dec  +422.03 pay                             812.54
    Tue 15 Dec  -550.00 Rent                            262.54   <- lowest
    Fri 18 Dec  +422.03 pay, -25.00 Phone               659.57
    Tue 22 Dec  -90.00 Energy                           569.57
    Fri 25 Dec  +422.03 pay                             991.60
    Fri  1 Jan  +422.03 pay, -52.35 Council tax       1,361.28

    Safe to Spend (whole cycle) = 461.80 + 4 x 422.03 - 788.64 = 1,361.28
"""
import re
from datetime import date

from tests.audit_clock import frozen_today
from tests.test_audit_money_oracles import acc, approx, bill, home_figures, income, make_user, rule  # noqa: F401

D = date(2026, 12, 4)
BILLS = [("Render", 5.95, 7), ("Blink Camera", 2.99, 7), ("ChatGPT", 18.00, 7), ("Spotify", 11.99, 7),
         ("Gym", 32.36, 9), ("Phone", 25.00, 18), ("Energy", 90.00, 22), ("Council tax", 52.35, 1)]
PAY = 422.03


def _seed_screen(db, uid, rent=550.00):
    acc(db, uid, "Current", 461.80)
    for name, amount, day in BILLS:
        bill(db, uid, name, amount, day, "Current")
    bill(db, uid, "Rent", rent, 15, "Current")
    income(db, uid, "Wages", PAY, "Current", freq="weekly", weekly_day=4, primary=1, rule_type=None)


def _api(app, client, start, end, today=D):
    with frozen_today(today), app.app_context():
        return client.get(f"/api/overview?start={start}&end={end}").get_json()


def _home_html(app, client, today=D):
    with frozen_today(today), app.app_context():
        return client.get("/").get_data(as_text=True)


def _lowest_text(html):
    m = re.search(r'id="safe-lowest-text"[^>]*>([^<]*)<', html)
    assert m, "lowest point line not rendered"
    return m.group(1).strip()


# ── Safe to Spend follows the selected period ────────────────────────────────
def test_default_view_counts_to_the_cycle_end(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    f = home_figures(app, c, today=D)
    # No payday cut-off: all four paydays and all bills to 2 Jan count
    assert (f["safe"], f["bills_left"], f["income_due"], f["eoc"]) == \
           ("1,361.28", "788.64", "1,688.12", "1,361.28"), f


def test_shorter_and_longer_selected_periods(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    # 4-11 Dec: 461.80 + 422.03 (11 Dec) - 71.29 (7 and 9 Dec) = 812.54
    approx(_api(app, c, "2026-12-04", "2026-12-11")["safe_spending"], 812.54)
    # 4 Dec - 4 Mar: 12 Fridays (11 Dec .. 26 Feb) x 422.03 = 5,064.36.
    # Bills: December 7th-22nd 736.29, January 788.64, February 788.64, and
    # Council tax on 1 Mar 52.35 = 2,365.92 (weekend shifts stay in range).
    # 461.80 + 5,064.36 - 2,365.92 = 3,160.24
    approx(_api(app, c, "2026-12-04", "2027-03-04")["safe_spending"], 3160.24)


# ── Lowest point ────────────────────────────────────────────────────────────
def test_lowest_point_no_dip_is_today(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 500.00)
    income(db_conn, uid, "Salary", 1000.00, "Current", day=20)
    # Wed 11 Nov 2026, manual cycle 1-30 Nov: nothing goes out, so the lowest
    # balance is today's 500.00
    html = _home_html(app, c, today=date(2026, 11, 11))
    assert _lowest_text(html) == "Lowest point: £500.00 today"


def test_lowest_point_dip_after_payday(app, db_conn, make_user):
    """The lowest point is after the 11 Dec payday (Rent on 15 Dec)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    html = _home_html(app, c)
    assert _lowest_text(html) == "Lowest point: £262.54 on 15 Dec (after Rent)"
    assert re.search(r'<a id="safe-lowest-row" href="#snapshot" onclick="return goToFutureBalances\(\);"', html)


def test_lowest_point_dip_above_zero_and_period_change(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    # 4-11 Dec: 422.87 (7 Dec), 390.51 (9 Dec, after Gym), 812.54 (11 Dec)
    lp = _api(app, c, "2026-12-04", "2026-12-11")["lowest_point"]
    assert lp["text"] == "Lowest point: £390.51 on 9 Dec (after Gym)"
    assert (lp["amount"], lp["date"], lp["short"]) == (390.51, "2026-12-09", False)


def test_lowest_point_reset_returns_to_the_cycle_figure(app, db_conn, make_user):
    """Reset re-fetches the default cycle range (4 Dec - 2 Jan)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    _api(app, c, "2026-12-04", "2026-12-11")
    d = _api(app, c, "2026-12-04", "2027-01-02")
    assert d["lowest_point"]["text"] == "Lowest point: £262.54 on 15 Dec (after Rent)"
    approx(d["safe_spending"], 1361.28)


def test_lowest_point_below_zero_is_a_shortfall(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid, rent=900.00)
    # Rent 900: 15 Dec = 812.54 - 900 = -87.46
    html = _home_html(app, c)
    assert _lowest_text(html) == "Short by £87.46 on 15 Dec (after Rent)"
    assert re.search(r'id="safe-lowest-text"[^>]*color:#dc3545', html)
    # The headline is unchanged by the line: 461.80 + 1,688.12 - 1,138.64 = 1,011.28
    assert home_figures(app, c, today=D)["safe"] == "1,011.28"


def test_lowest_point_never_changes_the_headline(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    d = _api(app, c, "2026-12-04", "2027-01-02")
    approx(d["safe_spending"], 1361.28)
    assert d["lowest_point"]["amount"] == 262.54


def test_lowest_point_agrees_with_the_future_balances_snapshot(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    with frozen_today(D), app.app_context():
        snap = c.get("/api/snapshot?days=29").get_json()            # 4 Dec + 29 = 2 Jan
    lp = _api(app, c, "2026-12-04", "2027-01-02")["lowest_point"]
    cur = snap["accounts"]["Current"]
    assert (cur["min_balance"], cur["min_balance_date"]) == (262.54, "15/12/2026")
    assert (lp["amount"], lp["date"]) == (262.54, "2026-12-15")


def test_lowest_point_js_updates_from_api(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    html = _home_html(app, c, today=date(2026, 11, 11))
    js = html[html.index("function _applyOverviewData"):html.index("function _getBestAccount")]
    assert "d.lowest_point" in js and "safe-lowest-text" in js
    assert "function goToFutureBalances" in html and "switchHomeTab('future')" in html


# ── "After this period" savings heads-up ─────────────────────────────────────
# Manual cycle 1-30 Nov, today Wed 11 Nov 2026, Current 1,000.00. The heads-up
# window is the 5 days after the period end: 1-5 Dec.
NOV = date(2026, 11, 11)
LINE = re.compile(r'<div class="safe-after-line amount-private" style="font-size:12px;color:#6b7280;padding:2px 0;">([^<]*)</div>')
MORE = re.compile(r'<div class="safe-after-more" style="[^"+]*">([^<]*)</div>')


def _heads_up(app, client):
    html = _home_html(app, client, today=NOV)
    return LINE.findall(html), MORE.findall(html)


def _user_with_current(make_user, db_conn):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    return uid, c


def test_heads_up_absent_without_a_savings_rule(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    assert _heads_up(app, c) == ([], [])
    assert home_figures(app, c, today=NOV)["safe"] == "1,000.00"


def test_heads_up_shown_for_a_transfer_just_after_the_period(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    rule(db_conn, uid, "Holiday pot", 300.00, 3, "Current", "")
    # 3 Nov has passed; 3 Dec is 3 days after the 30 Nov period end
    assert _heads_up(app, c) == (["After this period: £300.00 savings transfer on 3 Dec (not counted)"], [])
    # Not deducted: Safe 1,000.00, Bills Left 0.00
    f = home_figures(app, c, today=NOV)
    assert (f["safe"], f["bills_left"]) == ("1,000.00", "0.00")


def test_heads_up_absent_when_no_transfer_falls_in_the_window(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    rule(db_conn, uid, "Holiday pot", 300.00, 10, "Current", "")
    # 10 Nov has passed; 10 Dec is after the 1-5 Dec window
    assert _heads_up(app, c) == ([], [])
    assert home_figures(app, c, today=NOV)["safe"] == "1,000.00"


def test_heads_up_ignores_a_paused_rule(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    rule(db_conn, uid, "Holiday pot", 300.00, 3, "Current", "", paused=1)
    assert _heads_up(app, c) == ([], [])


def test_heads_up_shows_three_then_more(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    for day, amount in ((1, 10.00), (2, 20.00), (3, 30.00), (4, 40.00)):
        rule(db_conn, uid, f"Pot {day}", amount, day, "Current", "")
    # 1-4 Dec all fall in the 1-5 Dec window; first three by date, then "+1 more"
    assert _heads_up(app, c) == ([
        "After this period: £10.00 savings transfer on 1 Dec (not counted)",
        "After this period: £20.00 savings transfer on 2 Dec (not counted)",
        "After this period: £30.00 savings transfer on 3 Dec (not counted)",
    ], ["+1 more"])
    # None of the 100.00 is deducted
    assert home_figures(app, c, today=NOV)["safe"] == "1,000.00"


def test_heads_up_follows_the_selected_period_end(app, db_conn, make_user):
    uid, c = _user_with_current(make_user, db_conn)
    rule(db_conn, uid, "Holiday pot", 50.00, 22, "Current", "")
    # 11-20 Nov: the 22 Nov transfer is 2 days after the end -> heads-up, not counted
    d = _api(app, c, "2026-11-11", "2026-11-20", today=NOV)
    approx(d["safe_spending"], 1000.00)
    assert [(t["label"], t["amount"]) for t in d["after_period_transfers"]] == [("22 Nov", 50.00)]
    # Whole cycle 1-30 Nov: 22 Nov is inside the period -> counted, no heads-up
    d = _api(app, c, "2026-11-01", "2026-11-30", today=NOV)
    approx(d["safe_spending"], 950.00)
    assert d["after_period_transfers"] == []
