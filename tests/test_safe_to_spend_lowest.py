"""
Safe to Spend headline = the lowest point of the projected balance in the
selected period, today included (owner decision 10 Dec 2026).

Every expected value is worked out by hand in the comments. The main fixture
is the owner's Home screen (see tests/test_safe_to_spend_period.py for the
full day-by-day table):

    Fri 4 Dec 461.80 ; 7 Dec 422.87 ; 9 Dec 390.51 ; 11 Dec 812.54 ;
    15 Dec 262.54 (lowest, after Rent) ; 18 Dec 659.57 ; 22 Dec 569.57 ;
    25 Dec 991.60 ; 1 Jan 1,361.28 (end of cycle)
"""
import re
from datetime import date, timedelta

import pytest

from tests.audit_clock import frozen_today
from tests.conftest import CSRF_TOKEN
from tests.test_audit_money_oracles import (TODAY, _seed_s1, _seed_s2, _seed_s3, _seed_s4, _seed_s5, acc, approx,
                                            event, home_figures, income, make_user, rule)  # noqa: F401
from tests.test_safe_to_spend_period import D, _api, _home_html, _seed_screen

ROW = re.compile(r'reducing-row[^>]*>\s*<span>(?:📅 )?([^<]+?) <span class="text-muted">\(([^·]+) · ([^)]+)\)</span></span>'
                 r'\s*<span[^>]*>([−+])£([\d,]+\.\d\d)</span>')


def _tile_bills(html):
    start = html.index('id="tile-bills"')
    return html[start:html.index("Covered by savings", start) if "Covered by savings" in html[start:start + 20000]
                else start + 20000]


def _reducing_rows(html):
    return [(n, a.strip(), lbl, sign, float(amt.replace(",", ""))) for n, a, lbl, sign, amt in ROW.findall(_tile_bills(html))]


def _money(s):
    return float(s.replace(",", ""))


def _safe_and_available(app, client, today):
    """Headline and Available tile only (home_figures also parses End of
    cycle, which renders as "£-0.20" when negative)."""
    from tests.test_audit_money_oracles import _tile, _val_by_id
    with frozen_today(today), app.app_context():
        html = client.get("/").get_data(as_text=True)
    return html, _money(_val_by_id(html, "safe-spending-val")), _money(_tile(html, "Available"))


# ── the four shapes of the headline ─────────────────────────────────────────
def test_no_dip_headline_is_todays_balance(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 500.00)
    income(db_conn, uid, "Salary", 1000.00, "Current", day=20)
    # Manual cycle 1-30 Nov, today 11 Nov: 500 today, 1,500 from 20 Nov.
    # Lowest = 500.00 today ; End of cycle 1,500.00
    f = home_figures(app, c, today=TODAY)
    assert (f["safe"], f["eoc"], f["available"]) == ("500.00", "1,500.00", "500.00")


def test_dip_above_zero(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    f = home_figures(app, c, today=D)
    # 262.54 on 15 Dec, below Available 461.80
    assert (f["safe"], f["available"]) == ("262.54", "461.80")


def test_dip_below_zero_reads_short_by(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid, rent=900.00)
    # 812.54 - 900.00 = -87.46 on 15 Dec
    d = _api(app, c, "2026-12-04", "2027-01-02")
    lp = d["lowest_point"]
    assert (lp["amount"], lp["short"], lp["headline"]) == (-87.46, True, "Short by £87.46 on 15 Dec")
    approx(d["safe_spending"], -87.46)
    approx(d["shortfall"], 87.46)


def test_dip_below_zero_today_reads_short_by_today(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", -20.00)
    # Overdrawn today, nothing coming: lowest -20.00 today
    d = _api(app, c, "2026-11-11", "2026-11-30", today=TODAY)
    assert (d["lowest_point"]["headline"], d["lowest_point"]["text"]) == ("Short by £20.00 today", "Nothing dips lower than today.")


def test_dip_after_payday(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    # The 11 Dec payday is before the low; Rent on 15 Dec still takes it to 262.54
    lp = _api(app, c, "2026-12-04", "2027-01-02")["lowest_point"]
    assert (lp["date"], lp["item"]) == ("2026-12-15", "Rent")
    assert ("Wages", 422.03, "2026-12-11") in [(i["name"], i["amount"], i["date"]) for i in lp["income"]]


# ── a longer period never raises the number ─────────────────────────────────
@pytest.mark.parametrize("end, expected", [
    ("2026-12-05", 461.80),   # nothing before 7 Dec (end must be after start)
    ("2026-12-06", 461.80),
    ("2026-12-07", 422.87),   # after the four 7 Dec bills
    ("2026-12-09", 390.51),   # after Gym
    ("2026-12-14", 390.51),   # 11 Dec pay lifts it, low stays 9 Dec
    ("2026-12-15", 262.54),   # Rent
    ("2027-01-02", 262.54),
    ("2027-03-04", 262.54),
])
def test_headline_by_period_end(app, db_conn, make_user, end, expected):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    approx(_api(app, c, "2026-12-04", end)["safe_spending"], expected)


def test_longer_period_never_raises_the_headline(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    prev = None
    for n in range(1, 91):
        end = (D + timedelta(days=n)).isoformat()
        v = _api(app, c, "2026-12-04", end)["safe_spending"]
        if prev is not None:
            assert v <= prev + 1e-9, f"end {end}: {v} > {prev}"
        prev = v


# ── date selector and Reset ─────────────────────────────────────────────────
def test_date_selector_then_reset(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    first = _api(app, c, "2026-12-04", "2027-01-02")
    week = _api(app, c, "2026-12-04", "2026-12-11")
    reset = _api(app, c, "2026-12-04", "2027-01-02")
    assert (first["safe_spending"], week["safe_spending"], reset["safe_spending"]) == (262.54, 390.51, 262.54)
    assert reset["lowest_point"] == first["lowest_point"]
    # A start date in the past still counts from today (4 Dec)
    approx(_api(app, c, "2026-12-01", "2026-12-11")["safe_spending"], 390.51)


# ── never above Available, across every fixture ─────────────────────────────
def _screen(db, uid):
    _seed_screen(db, uid)


def _screen_short(db, uid):
    _seed_screen(db, uid, rent=900.00)


FIXTURES = [
    # (seed, cycle_mode, today, strictly lower because a bill falls before enough income)
    ("s1", lambda db, u: _seed_s1(db, u), "manual", TODAY, True),
    ("s2", lambda db, u: _seed_s2(db, u), "manual", TODAY, True),
    ("s2_locked_income", lambda db, u: _seed_s2(db, u, locked_income=True), "manual", TODAY, True),
    ("s3", lambda db, u: _seed_s3(db, u), "manual", TODAY, True),
    ("s3_savings_income", lambda db, u: _seed_s3(db, u, savings_income=True), "manual", TODAY, True),
    ("s4", lambda db, u: _seed_s4(db, u), "automatic", TODAY, True),
    ("s5_0.30", lambda db, u: _seed_s5(db, u, 0.30), "manual", TODAY, True),
    ("s5_1.20", lambda db, u: _seed_s5(db, u, 1.20), "manual", TODAY, True),
    ("s5_0.10", lambda db, u: _seed_s5(db, u, 0.10), "manual", TODAY, True),
    ("screen", _screen, "automatic", D, True),
    ("screen_short", _screen_short, "automatic", D, True),
]


@pytest.mark.parametrize("name, seed, mode, today, strict", FIXTURES, ids=[f[0] for f in FIXTURES])
def test_headline_never_exceeds_available(app, db_conn, make_user, name, seed, mode, today, strict):
    uid, c = make_user(cycle_mode=mode)
    seed(db_conn, uid)
    _, safe, avail = _safe_and_available(app, c, today)
    assert safe <= avail, (safe, avail)
    if strict:
        assert safe < avail, (safe, avail)


@pytest.mark.parametrize("name, seed, mode, today, strict", FIXTURES, ids=[f[0] for f in FIXTURES])
def test_reducing_list_adds_up_exactly(app, db_conn, make_user, name, seed, mode, today, strict):
    """balance + listed income - listed bills = headline, to the penny."""
    uid, c = make_user(cycle_mode=mode)
    seed(db_conn, uid)
    html, safe, avail = _safe_and_available(app, c, today)
    rows = _reducing_rows(html)
    total = avail + sum(a for *_, s, a in rows if s == "+") - sum(a for *_, s, a in rows if s == "−")
    assert round(total, 2) == safe, (rows, safe, avail)


def test_owner_screen_reducing_and_later_lists(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    html = _home_html(app, c)
    rows = sorted(_reducing_rows(html), key=lambda r: (r[2], r[0]))
    assert rows == sorted([
        ("Render", "Current", "7 Dec", "−", 5.95), ("Blink Camera", "Current", "7 Dec", "−", 2.99),
        ("ChatGPT", "Current", "7 Dec", "−", 18.00), ("Spotify", "Current", "7 Dec", "−", 11.99),
        ("Gym", "Current", "9 Dec", "−", 32.36), ("Wages", "Current", "11 Dec", "+", 422.03),
        ("Rent", "Current", "15 Dec", "−", 550.00),
    ], key=lambda r: (r[2], r[0]))
    # 461.80 + 422.03 - 621.29 = 262.54
    tile = _tile_bills(html)
    assert "Reducing Safe to Spend (to 15 Dec)" in tile
    later = tile[tile.index("Covered by pay arriving first"):]
    assert [n for n in ("Phone", "Energy", "Council tax") if f"{n} <span" in later] == ["Phone", "Energy", "Council tax"]
    assert "Rent <span" not in later


def test_event_and_transfer_before_the_low_are_listed(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    event(db_conn, uid, "Gift", 20.00, "2026-12-10", "Current")
    rule(db_conn, uid, "Pot", 40.00, 10, "Current", "")
    # 9 Dec 390.51 ; 10 Dec -60 = 330.51 ; 11 Dec 752.54 ; 15 Dec 202.54 (lowest)
    # End of cycle 1,361.28 - 60 = 1,301.28
    html = _home_html(app, c)
    rows = _reducing_rows(html)
    assert ("Gift", "Current", "10 Dec", "−", 20.00) in rows
    assert ("Pot", "Current", "10 Dec", "−", 40.00) in rows
    assert 'href="/forecast?date=2026-12-10"' in _tile_bills(html)
    f = home_figures(app, c, today=D)
    assert (f["safe"], f["eoc"]) == ("202.54", "1,301.28")


# ── agreement with Future Balances ───────────────────────────────────────────
def test_headline_matches_future_balances_lowest(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid, rent=900.00)
    with frozen_today(D), app.app_context():
        snap = c.get("/api/snapshot?days=29").get_json()
    cur = snap["accounts"]["Current"]
    assert (cur["min_balance"], cur["min_balance_date"]) == (-87.46, "15/12/2026")
    approx(_api(app, c, "2026-12-04", "2027-01-02")["safe_spending"], -87.46)


# ── each consumer keeps its intended behaviour ───────────────────────────────
def test_goals_keep_the_end_of_cycle_figure(app, db_conn, make_user):
    """Goals (slider max, preview, pace) use end_of_period_spending, not the headline."""
    import flask_login
    import app as app_mod
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    with frozen_today(D), app.test_request_context():
        flask_login.login_user(app_mod.load_user(uid))
        approx(app_mod._get_safe_to_spend(uid), 1361.28)
    cur = db_conn.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,status) VALUES (?,?,?,?,?)",
                          (uid, "Trip", "savings", 2000.00, "active"))
    gid = cur.lastrowid
    with frozen_today(D), app.app_context():
        r = c.post("/api/goal-commitment-preview", json={"csrf_token": CSRF_TOKEN, "goal_id": gid, "amount": 100})
        body = c.get("/manage?tab=goals").get_data(as_text=True)
    # 1,361.28 - 100.00 = 1,261.28
    approx(r.get_json()["resulting_safe_to_spend"], 1261.28)
    assert "End of cycle after:" in body and "Safe to Spend after:" not in body


def test_bills_left_and_rows_keep_the_full_period(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    f = home_figures(app, c, today=D)
    # Bills due by 2 Jan 788.64 ; income due 4 x 422.03 = 1,688.12 ; EoC 1,361.28
    assert (f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("788.64", "-788.64", "1,688.12", "1,361.28")
