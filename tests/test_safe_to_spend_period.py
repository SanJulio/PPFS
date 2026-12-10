"""
Safe to Spend follows the selected period (owner decision 4-5 Dec 2026), with
an "After this period" savings heads-up. Since the owner decision of 10 Dec
2026 the headline is the lowest point of the projected balance in that period
(the "Lowest point" row it used to sit beside is gone; one explanatory line
sits under the headline instead).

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

    End of cycle (whole cycle) = 461.80 + 4 x 422.03 - 788.64 = 1,361.28
    Safe to Spend (whole cycle) = the lowest point = 262.54 on 15 Dec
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


def _note(html):
    m = re.search(r'id="safe-spending-note"[^>]*>([^<]*)<', html)
    assert m, "explanatory line not rendered"
    return m.group(1).strip()


def _headline(html):
    m = re.search(r'id="safe-spending-val" class="([^"]*)"[^>]*>([^<]*)<', html)
    assert m, "headline not rendered"
    return m.group(2).strip(), m.group(1)


# ── Safe to Spend follows the selected period ────────────────────────────────
def test_default_view_counts_to_the_cycle_end(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    f = home_figures(app, c, today=D)
    # No payday cut-off: all four paydays and all bills to 2 Jan count in the
    # rows. Owner decision 10 Dec 2026: the headline is the lowest point, 262.54
    # on 15 Dec (see the table above); it used to be the end figure 1,361.28.
    assert (f["safe"], f["bills_left"], f["income_due"], f["eoc"]) == \
           ("262.54", "788.64", "1,688.12", "1,361.28"), f


def test_shorter_and_longer_selected_periods(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    # Owner decision 10 Dec 2026: the headline is the lowest point; the old
    # end figure is end_of_period_spending.
    # 4-11 Dec: end 461.80 + 422.03 (11 Dec) - 71.29 (7 and 9 Dec) = 812.54;
    # lowest 390.51 on 9 Dec (after Gym)
    d = _api(app, c, "2026-12-04", "2026-12-11")
    approx(d["end_of_period_spending"], 812.54)
    approx(d["safe_spending"], 390.51)
    # 4 Dec - 4 Mar: 12 Fridays (11 Dec .. 26 Feb) x 422.03 = 5,064.36.
    # Bills: December 7th-22nd 736.29, January 788.64, February 788.64, and
    # Council tax on 1 Mar 52.35 = 2,365.92 (weekend shifts stay in range).
    # End: 461.80 + 5,064.36 - 2,365.92 = 3,160.24. Day by day after 1 Jan
    # (1,361.28): 7 Jan 1,322.35 ; 8 Jan 1,744.38 ; Mon 11 Jan (Gym, from Sat 9)
    # 1,712.02 ; 15 Jan 1,584.05 ; 18 Jan 1,559.05 ; 22 Jan 1,891.08 ;
    # 29 Jan 2,313.11 ; 1 Feb 2,260.76 ; 5 Feb 2,682.79 ; Mon 8 Feb 2,643.86 ;
    # 9 Feb 2,611.50 ; 12 Feb 3,033.53 ; 15 Feb 2,483.53 ; 18 Feb 2,458.53 ;
    # 19 Feb 2,880.56 ; 22 Feb 2,790.56 ; 26 Feb 3,212.59 ; 1 Mar 3,160.24.
    # None is below 15 Dec's 262.54, so the lowest point stays 262.54.
    d = _api(app, c, "2026-12-04", "2027-03-04")
    approx(d["end_of_period_spending"], 3160.24)
    approx(d["safe_spending"], 262.54)


# ── Lowest point ────────────────────────────────────────────────────────────
def test_lowest_point_no_dip_is_today(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 500.00)
    income(db_conn, uid, "Salary", 1000.00, "Current", day=20)
    # Wed 11 Nov 2026, manual cycle 1-30 Nov: nothing goes out, so the lowest
    # balance is today's 500.00 (owner decision 10 Dec 2026: that is the headline)
    html = _home_html(app, c, today=date(2026, 11, 11))
    assert _note(html) == "Nothing dips lower than today."
    assert _headline(html)[0] == "£500.00"


def test_lowest_point_dip_after_payday(app, db_conn, make_user):
    """The lowest point is after the 11 Dec payday (Rent on 15 Dec)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    html = _home_html(app, c)
    # Owner decision 10 Dec 2026: the headline is the lowest point and the
    # separate Lowest point row is gone
    assert _headline(html)[0] == "£262.54"
    assert _note(html) == "Lowest point on 15 Dec (after Rent)"
    assert 'id="safe-lowest-row"' not in html


def test_lowest_point_dip_above_zero_and_period_change(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    # 4-11 Dec: 422.87 (7 Dec), 390.51 (9 Dec, after Gym), 812.54 (11 Dec)
    d = _api(app, c, "2026-12-04", "2026-12-11")
    lp = d["lowest_point"]
    assert (lp["text"], lp["headline"]) == ("Lowest point on 9 Dec (after Gym)", "£390.51")
    assert (lp["amount"], lp["date"], lp["short"]) == (390.51, "2026-12-09", False)
    approx(d["safe_spending"], 390.51)        # owner decision 10 Dec 2026


def test_lowest_point_reset_returns_to_the_cycle_figure(app, db_conn, make_user):
    """Reset re-fetches the default cycle range (4 Dec - 2 Jan)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    _api(app, c, "2026-12-04", "2026-12-11")
    d = _api(app, c, "2026-12-04", "2027-01-02")
    assert d["lowest_point"]["text"] == "Lowest point on 15 Dec (after Rent)"
    approx(d["safe_spending"], 262.54)          # owner decision 10 Dec 2026
    approx(d["end_of_period_spending"], 1361.28)


def test_lowest_point_below_zero_is_a_shortfall(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid, rent=900.00)
    # Rent 900: 15 Dec = 812.54 - 900 = -87.46 ; then 18 Dec 309.57, 22 Dec
    # 219.57, 25 Dec 641.60, 1 Jan 1,011.28 - so -87.46 is the lowest.
    # Owner decision 10 Dec 2026: the headline shows the shortfall in red.
    html = _home_html(app, c)
    text, cls = _headline(html)
    assert text == "Short by £87.46 on 15 Dec" and "text-danger" in cls
    assert _note(html) == "Lowest point on 15 Dec (after Rent)"
    # End of cycle is its own row: 461.80 + 1,688.12 - 1,138.64 = 1,011.28
    assert home_figures(app, c, today=D)["eoc"] == "1,011.28"


def test_lowest_point_is_the_headline(app, db_conn, make_user):
    """Owner decision 10 Dec 2026 (this test used to require the headline to
    stay at the end figure, 1,361.28)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    d = _api(app, c, "2026-12-04", "2027-01-02")
    approx(d["safe_spending"], 262.54)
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
    # Owner decision 10 Dec 2026: the headline and its line come from lowest_point
    assert "_curSts = d.lowest_point" in js and "safe-spending-note" in js and "_curSts.headline" in js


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
