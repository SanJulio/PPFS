"""
Audit (Nov 2026) - independent oracle tests for the Home page money figures.

Every expected value below was worked out by hand from the scenario, with the
working shown next to it. Nothing is computed by calling the code under test.
"Today" is frozen (tests/audit_clock.py) so dates are exact.

Reference calendar (Mon-first):
    November 2026: Sun 1, Sat 7/14/21/28, Sun 8/15/22/29, Mon 30
    Today = Wed 11 Nov 2026 unless stated.

Figures checked, as shown on Home (templates/index.html):
    Safe to Spend   #safe-spending-val      overview.safe_spending
    Bills Left      #future-bills-val       overview.future_bills_spending
    Bills remaining #safe-bills-remaining-val (same figure, inside Safe breakdown)
    Income due      #safe-income-due-val    overview.future_income
    End of cycle    #safe-eoc-val           spending_balance - bills_spending + future_income
    Available       tile                    overview.spending_balance
    Savings         tile                    overview.savings_balance
    Net Worth       tile                    overview.net_worth
"""
import re
import uuid
from datetime import date

import pytest
from werkzeug.security import generate_password_hash

from tests.audit_clock import frozen_today
from tests.conftest import CSRF_TOKEN

TODAY = date(2026, 11, 11)
EPS = 1e-6   # float noise only - a penny of drift fails


# ── harness ──────────────────────────────────────────────────────────────────
@pytest.fixture
def make_user(app, db_conn):
    made = []

    def _make(cycle_mode="manual", cycle_start=1, employment="employed"):
        cur = db_conn.cursor()
        cur.execute(
            "INSERT INTO users (email,password,created_at,verified,display_name,cycle_mode,budget_cycle_start,"
            "employment_type,fallback_entitlement,onboarding_dismissed,show_welcome_modal) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"oracle_{uuid.uuid4().hex[:8]}@example.com", generate_password_hash("x"), "2026-01-01", 1, "O",
             cycle_mode, cycle_start, employment, "legacy_free", 1, 0))
        uid = cur.lastrowid
        made.append(uid)
        c = app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
            s["csrf_token"] = CSRF_TOKEN
        return uid, c

    yield _make
    for uid in made:
        for t in ("transactions", "accounts", "scheduled_expenses", "income", "savings_rules", "future_events",
                  "goals", "goal_contributions", "cycle_overrides", "analytics_events"):
            db_conn.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
        db_conn.execute("DELETE FROM users WHERE id=?", (uid,))


def acc(db, uid, name, bal, typ="current", locked=0, include=1):
    db.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview,is_locked) VALUES (?,?,?,?,?,?,?)",
               (name, bal, typ, 1, uid, include, locked))


def bill(db, uid, name, amt, day, account, freq="monthly", month=None, weekly_day=None, last_applied=None):
    db.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,month,weekly_day,last_applied,user_id) "
               "VALUES (?,?,?,?,?,?,?,?,?)", (name, amt, day, account, freq, month, weekly_day, last_applied, uid))


def income(db, uid, name, amt, account, day=None, freq="monthly", weekly_day=None, primary=0, rule_type="fixed_date"):
    cfg = '{"day": %d}' % day if (rule_type == "fixed_date" and day) else "{}"
    if day is None:
        day = 1  # test schema has income.day NOT NULL; weekly rows ignore it (they use weekly_day)
    db.execute("INSERT INTO income (name,amount,frequency,account,day,weekly_day,user_id,rule_type,rule_config,"
               "weekend_rule,bank_holiday_rule,is_primary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (name, amt, freq, account, day, weekly_day, uid, rule_type if freq == "monthly" else None, cfg,
                "before", "before", primary))


def event(db, uid, name, amt, iso, account):
    db.execute("INSERT INTO future_events (date,name,amount,account,user_id) VALUES (?,?,?,?,?)", (iso, name, amt, account, uid))


def rule(db, uid, name, amt, day, frm, to, paused=0):
    db.execute("INSERT INTO savings_rules (name,amount,day,frequency,from_account,to_account,user_id,is_paused) VALUES (?,?,?,?,?,?,?,?)",
               (name, amt, day, "monthly", frm, to, uid, paused))


def _val_by_id(html, el_id):
    # "Short by £X on <date>" (owner decision 10 Dec 2026) reads as -X
    m = re.search(rf'id="{el_id}"[^>]*>\s*Short by £([\d,]+\.\d\d)', html)
    if m:
        return "-" + m.group(1)
    m = re.search(rf'id="{el_id}"[^>]*>\s*([−+-]?)£([\d,]+\.\d\d)', html)
    assert m, f"#{el_id} not found"
    return ("-" if m.group(1) in ("−", "-") else "") + m.group(2)


def _tile(html, label):
    m = re.search(rf'small">{label}<.*?£([\d,]+\.\d\d)', html, re.S)
    assert m, f"{label} tile not found"
    return m.group(1)


def home_figures(app, client, today=TODAY):
    with frozen_today(today), app.app_context():
        html = client.get("/").get_data(as_text=True)
    return {
        "safe": _val_by_id(html, "safe-spending-val"),
        "bills_left": _val_by_id(html, "future-bills-val"),
        "bills_in_safe": _val_by_id(html, "safe-bills-remaining-val"),
        "income_due": _val_by_id(html, "safe-income-due-val"),
        "eoc": _val_by_id(html, "safe-eoc-val"),
        "available": _tile(html, "Available"),
        "savings": _tile(html, "Savings"),
        "net_worth": _tile(html, "Net Worth"),
    }


def overview(app, uid, today=TODAY):
    """Call the real function inside a request as `uid`, with home()'s own
    cycle arguments - returns the raw floats."""
    import flask_login
    import app as app_mod
    import cycle_engine
    from models import get_active_accounts
    with frozen_today(today), app.test_request_context():
        flask_login.login_user(app_mod.load_user(uid))
        rows = get_active_accounts(uid)
        accounts = {r["name"]: {"id": r["id"], "balance": r["balance"], "type": r["type"], "active": bool(r["active"]),
                                "include_in_overview": bool(r.get("include_in_overview", 1)),
                                "savings_type": r.get("savings_type"), "is_locked": bool(r.get("is_locked"))}
                    for r in rows}
        cyc = cycle_engine.get_cycle(uid)
        ov = app_mod.calculate_financial_overview(accounts, period_end=cyc["display_end"], safe_boundary=cyc["safe_boundary"])
        return ov, cyc


def approx(actual, expected):
    assert abs(float(actual) - expected) < EPS, f"{actual!r} != {expected}"


# ── S1: monthly bills, weekend shift, events, savings rule, pennies ──────────
def _seed_s1(db, uid):
    acc(db, uid, "Current", 1234.56)
    acc(db, uid, "Cash", 40.05, "cash")
    acc(db, uid, "Savings", 2500.00, "savings")
    acc(db, uid, "ISA", 1000.10, "savings")
    bill(db, uid, "Rent", 850.00, 15, "Current")        # Sun 15 -> Mon 16 Nov: in (11, 30]
    bill(db, uid, "Phone", 12.99, 28, "Current")        # Sat 28 -> Mon 30 Nov: in
    bill(db, uid, "Gym", 29.99, 29, "Current")          # Sun 29 -> Mon 30 Nov: in
    bill(db, uid, "Netflix", 10.99, 5, "Current")       # 5 Nov: past, out
    bill(db, uid, "Insurance", 33.33, 11, "Current")    # today: not "future", out
    bill(db, uid, "Water", 0.01, 12, "Current")         # Thu 12 Nov: in
    bill(db, uid, "ISA top-up", 100.00, 20, "Savings")  # savings-linked: Bills-left list only
    event(db, uid, "Gift", 45.50, "2026-11-25", "Current")     # in, spending
    event(db, uid, "Holiday", 999.00, "2026-12-02", "Current")  # beyond 30 Nov, out
    event(db, uid, "Today thing", 5.00, "2026-11-11", "Current")  # today, out
    event(db, uid, "Car fund", 200.00, "2026-11-20", "Savings")  # savings-linked, out of spending
    rule(db, uid, "Auto-save", 50.00, 20, "Current", "Savings")  # 20 Nov from spending: in
    income(db, uid, "Salary", 2000.00, "Current", day=25)       # Wed 25 Nov: in


def test_s1_home_figures_match_hand_worked_oracle(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    # Spending balance  = 1234.56 + 40.05                     = 1274.61
    # Bills (spending)  = 850 + 12.99 + 29.99 + 0.01 + 45.50 + 50 = 988.49
    # Income due        = 2000.00
    # End of cycle      = 1274.61 + 2000.00 - 988.49          = 2286.12
    # Safe to Spend (owner decision 10 Dec 2026) = the lowest point, day by day:
    #   today 1274.61 ; 12 Nov Water -0.01 -> 1274.60 ; 16 Nov Rent -850 -> 424.60 ;
    #   20 Nov Auto-save -50 -> 374.60 (lowest) ; 25 Nov +2000 -45.50 -> 2329.10 ;
    #   30 Nov -12.99 -29.99 -> 2286.12                         = 374.60
    # Savings           = 2500.00 + 1000.10                   = 3500.10
    # Net worth         = 1274.61 + 3500.10                   = 4774.71
    f = home_figures(app, c)
    assert f == {"safe": "374.60", "bills_left": "988.49", "bills_in_safe": "-988.49", "income_due": "2,000.00",
                 "eoc": "2,286.12", "available": "1,274.61", "savings": "3,500.10", "net_worth": "4,774.71"}


def test_s1_raw_overview_has_no_penny_drift(app, db_conn, make_user):
    uid, _ = make_user()
    _seed_s1(db_conn, uid)
    ov, cyc = overview(app, uid)
    assert (cyc["display_start"], cyc["display_end"], cyc["safe_boundary"]) == (date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 30))
    approx(ov["spending_balance"], 1274.61)
    approx(ov["future_bills_spending"], 988.49)
    approx(ov["future_bills"], 988.49 + 100.00 + 200.00)       # all-inclusive list total = 1288.49
    approx(ov["future_income"], 2000.00)
    # Owner decision 10 Dec 2026: the headline is the lowest point (374.60 on
    # 20 Nov, see the oracle above); the old end-of-period figure keeps its own name
    approx(ov["safe_spending"], 374.60)
    approx(ov["end_of_period_spending"], 2286.12)
    approx(ov["savings_balance"], 3500.10)
    approx(ov["net_worth"], 4774.71)
    assert ov["shortfall"] == 0 and ov["end_of_period_shortfall"] == 0


def test_s1_bill_due_dates_are_weekend_shifted(app, db_conn, make_user):
    uid, _ = make_user()
    _seed_s1(db_conn, uid)
    ov, _ = overview(app, uid)
    due = {b["name"]: b["due_date"] for b in ov["future_bills_list"]}
    assert due == {"Water": "2026-11-12", "Rent": "2026-11-16", "ISA top-up": "2026-11-20", "Auto-save": "2026-11-20",
                   "Car fund": "2026-11-20", "Gift": "2026-11-25", "Phone": "2026-11-30", "Gym": "2026-11-30"}


def test_s1_paid_bill_drops_out(app, db_conn, make_user):
    """Rent marked paid for its 16 Nov occurrence (last_applied) must leave
    Bills Left, End of cycle and the Safe to Spend projection."""
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    db_conn.execute("UPDATE scheduled_expenses SET last_applied='2026-11-16' WHERE user_id=? AND name='Rent'", (uid,))
    f = home_figures(app, c)
    # Bills Left 988.49 - 850 = 138.49 ; End of cycle 2286.12 + 850 = 3136.12.
    # Safe to Spend (owner decision 10 Dec 2026), lowest point without Rent:
    #   1274.61 ; 12 Nov -0.01 -> 1274.60 ; 20 Nov -50 -> 1224.60 (lowest) ; then higher
    assert (f["bills_left"], f["eoc"], f["safe"]) == ("138.49", "3,136.12", "1,224.60")


# ── S2: locked accounts excluded everywhere ──────────────────────────────────
def _seed_s2(db, uid, locked_income=False):
    acc(db, uid, "Current", 500.00)
    acc(db, uid, "Old Current", 300.00, locked=1)
    acc(db, uid, "Savings", 200.00, "savings")
    acc(db, uid, "Locked Savings", 1000.00, "savings", locked=1)
    bill(db, uid, "Old bill", 100.00, 20, "Old Current")            # locked: out
    bill(db, uid, "Bill", 50.00, 20, "Current")                     # in
    event(db, uid, "Locked event", 70.00, "2026-11-23", "Locked Savings")  # locked: out
    rule(db, uid, "To locked", 25.00, 18, "Current", "Locked Savings")     # dest locked: whole rule paused
    if locked_income:
        income(db, uid, "Old salary", 400.00, "Old Current", day=25)       # paid into a locked account


def test_s2_locked_accounts_excluded(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s2(db_conn, uid)
    # Spending = 500 (Old Current locked) ; Savings = 200 ; Net worth = 700
    # Bills (spending) = 50 ; Safe = 500 - 50 = 450
    f = home_figures(app, c)
    assert (f["available"], f["savings"], f["net_worth"], f["bills_left"], f["safe"], f["eoc"]) == \
           ("500.00", "200.00", "700.00", "50.00", "450.00", "450.00")


def test_s2_income_into_locked_account_excluded(app, db_conn, make_user):
    """F-16 regression. The locked account's bills are excluded; its income
    must be too, or Safe to Spend counts money that lands somewhere the user
    can't use. Was: Safe 850.00, Income due 400.00, End of cycle 850.00."""
    uid, c = make_user()
    _seed_s2(db_conn, uid, locked_income=True)
    # Spending 500 - bill 50 ; the 400 into Old Current (locked) is out
    #   Safe = 450.00 ; Bills Left = 50.00 ; Income due = 0.00 ; EoC = 450.00
    f = home_figures(app, c)
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) ==            ("450.00", "50.00", "-50.00", "0.00", "450.00"), f
    ov, _ = overview(app, uid)
    assert not [i for i in ov["future_income_list"] if i["name"] == "Old salary"]   # dropped, like locked bills


# ── S3: weekly, annual, month-end clamp, income into savings ─────────────────
def _seed_s3(db, uid, savings_income=False):
    acc(db, uid, "Current", 1000.00)
    acc(db, uid, "Savings", 0.00, "savings")
    bill(db, uid, "Cleaner", 15.00, None, "Current", freq="weekly", weekly_day=4)  # Fri 13, 20, 27 Nov = 3
    bill(db, uid, "TV licence", 120.00, 22, "Current", freq="yearly", month=11)    # Sun 22 -> Mon 23 Nov: in
    bill(db, uid, "Domain", 8.00, 5, "Current", freq="yearly", month=12)           # Dec: out
    bill(db, uid, "Old annual", 60.00, 10, "Current", freq="yearly", month=11)      # 10 Nov: past, out
    bill(db, uid, "Day31", 9.99, 31, "Current")                                    # Nov has 30 -> Mon 30: in
    if savings_income:
        income(db, uid, "Interest", 300.00, "Savings", day=20)                      # paid into savings


def test_s3_weekly_annual_monthend(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s3(db_conn, uid)
    # Bills = 3 x 15.00 + 120.00 + 9.99 = 174.99 ; End of cycle = 1000 - 174.99 = 825.01
    # (the Safe to Spend headline is checked in test_s3_headline_counts_the_day31_bill)
    f = home_figures(app, c)
    assert (f["bills_left"], f["eoc"]) == ("174.99", "825.01")
    ov, _ = overview(app, uid)
    cleaner = sorted(b["due_date"] for b in ov["future_bills_list"] if b["name"] == "Cleaner")
    assert cleaner == ["2026-11-13", "2026-11-20", "2026-11-27"]


def test_s3_income_into_savings_not_spendable(app, db_conn, make_user):
    """F-17 regression. Bills on savings accounts are not deducted from Safe
    to Spend, so income into savings must not be added either. Was: Safe
    1,125.01, Income due 300.00, End of cycle 1,125.01."""
    uid, c = make_user()
    _seed_s3(db_conn, uid, savings_income=True)
    # Same as test_s3_weekly_annual_monthend; the 300 interest lands in Savings
    #   Bills Left 174.99 ; Income due 0.00 ; EoC 825.01
    # (the Safe to Spend headline is checked in test_s3_headline_counts_the_day31_bill)
    f = home_figures(app, c)
    assert (f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("174.99", "-174.99", "0.00", "825.01"), f
    assert (f["available"], f["savings"], f["net_worth"]) == ("1,000.00", "0.00", "1,000.00")
    ov, _ = overview(app, uid)
    # Still listed (so the income popup can show it under savings), tagged, not summed
    interest = [i for i in ov["future_income_list"] if i["name"] == "Interest"]
    assert [(i["date"], i["amount"], i["account_type"]) for i in interest] == [("2026-11-20", 300.0, "savings")]
    approx(ov["future_income"], 0.0)


@pytest.mark.xfail(strict=True, reason="gap (a): the projection skips a monthly bill set for the 31st in a "
                                       "30-day month, while Safe to Spend moves it to the 30th")
@pytest.mark.parametrize("savings_income", [False, True])
def test_s3_headline_counts_the_day31_bill(app, db_conn, make_user, savings_income):
    """Owner decision 10 Dec 2026: the headline is the lowest point. S3, Current
    1000, today Wed 11 Nov: Cleaner 13 Nov -15 -> 985 ; 20 Nov -15 -> 970 ;
    TV licence 23 Nov -120 -> 850 ; 27 Nov -15 -> 835 ; Day31 on Mon 30 Nov
    -9.99 -> 825.01 (lowest, after Day31). Interest into Savings changes nothing."""
    uid, c = make_user()
    _seed_s3(db_conn, uid, savings_income=savings_income)
    assert home_figures(app, c)["safe"] == "825.01"


def test_income_into_current_and_cash_still_counts(app, db_conn, make_user):
    """Control for F-16/F-17: spending-account income is unchanged."""
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    acc(db_conn, uid, "Cash", 10.00, "cash")
    income(db_conn, uid, "Pay", 1000.00, "Current", day=20)
    income(db_conn, uid, "Tips", 25.50, "Cash", day=27)
    # End of cycle = 110 + 1000 + 25.50 = 1,135.50
    # Safe to Spend (owner decision 10 Dec 2026): nothing goes out, so the
    # lowest point is today's 100 + 10 = 110.00
    f = home_figures(app, c)
    assert (f["income_due"], f["safe"], f["eoc"]) == ("1,025.50", "110.00", "1,135.50"), f


def test_income_on_an_unknown_account_is_unchanged_pending_decision(app, db_conn, make_user):
    """Out of scope for F-16/F-17 (decided separately): income whose account
    matches none of the user's accounts still counts in Income due and End of
    cycle, as before."""
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    income(db_conn, uid, "Orphan", 200.00, "", day=20)
    f = home_figures(app, c)
    # Income due 200.00 ; End of cycle 100 + 200 = 300.00.
    # Safe to Spend (owner decision 10 Dec 2026): nothing goes out, so the
    # lowest point is today's 100.00 (income can only raise later days)
    assert (f["income_due"], f["eoc"], f["safe"]) == ("200.00", "300.00", "100.00"), f


def test_income_popup_groups_savings_income_separately(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    with frozen_today(TODAY), app.app_context():
        html = c.get("/").get_data(as_text=True)
    js = html[html.index("function openIncomeBreakdown"):]
    js = js[:js.index("_openBreakdownModal();")]
    assert "Paid into savings" in js and "account_type" in js


# ── S4: weekly earner, automatic cycle - safe_boundary vs display_end ────────
def _seed_s4(db, uid):
    acc(db, uid, "Current", 300.00)
    income(db, uid, "Wages", 500.00, "Current", freq="weekly", weekly_day=4, primary=1, rule_type=None)  # Fridays
    bill(db, uid, "Before payday", 50.00, 12, "Current")   # Thu 12 Nov - before next payday (Fri 13)
    bill(db, uid, "After payday", 200.00, 20, "Current")   # Fri 20 Nov - after next payday


def test_s4_cycle_dates(app, db_conn, make_user):
    uid, _ = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    _, cyc = overview(app, uid)
    # last payday Fri 6 Nov ; next Fri 13 Nov -> safe_boundary Thu 12 Nov ;
    # display_end extended to 6 Nov + 29 days = Sat 5 Dec
    assert cyc["mode_used"] == "automatic"
    assert (cyc["display_start"], cyc["safe_boundary"], cyc["display_end"]) == \
           (date(2026, 11, 6), date(2026, 11, 12), date(2026, 12, 5))


def test_s4_weekly_earner_safe_to_spend_follows_selected_period(app, db_conn, make_user):
    """Owner decision 4-5 Dec 2026: Safe to Spend follows the selected period.
    For a weekly earner (automatic mode) the default period is the cycle,
    6 Nov - Sat 5 Dec, so all four future paydays count. Owner decision 10
    Dec 2026: the headline is the lowest point in that period (this test
    used to require the end-of-period figure, 2,050.00)."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    # 300.00 + paydays 13/20/27 Nov, 4 Dec (4 x 500 = 2,000.00) - bills 50 + 200
    #   Bills Left 250.00 ; Income due 2,000.00 ; EoC 2,050.00
    # Lowest point: 12 Nov 300 - 50 = 250.00 (after "Before payday"), then
    # 750 (13 Nov), 1,050 (20 Nov), 1,550 (27 Nov), 2,050 (4 Dec)
    #   Safe = 250.00
    f = home_figures(app, c)
    assert (f["safe"], f["bills_left"], f["income_due"], f["eoc"]) == \
           ("250.00", "250.00", "2,000.00", "2,050.00"), f
    with frozen_today(TODAY), app.app_context():
        html = c.get("/").get_data(as_text=True)
    assert re.search(r'id="safe-spending-note"[^>]*>Lowest point on 12 Nov \(after Before payday\)<', html)


# ── S5: penny rounding and the sub-£1 banner ─────────────────────────────────
def _seed_s5(db, uid, balance):
    acc(db, uid, "Current", balance)
    for n, d in (("A", 12), ("B", 13), ("C", 16)):
        bill(db, uid, n, 0.10, d, "Current")                 # 3 x 0.10 = 0.30
    income(db, uid, "Pay", 1000.00, "Current", day=2)         # received 2 Nov: banner renders


def _banner_text(app, client):
    with frozen_today(TODAY), app.app_context():
        h = client.get("/").get_data(as_text=True)
    m = re.search(r'id="spendBanner">(.{0,900})', h, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip()


def test_s5_figures_at_break_even(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.30)
    with frozen_today(TODAY), app.app_context():
        h = c.get("/").get_data(as_text=True)
    assert re.search(r'id="safe-spending-val"[^>]*>\s*£0\.00', h)
    assert re.search(r'id="future-bills-val"[^>]*>\s*£0\.30', h)


def test_s5_end_of_cycle_break_even_shows_zero(app, db_conn, make_user):
    """F-19 regression: used to render '£-0.00' in red at an exact break-even (float noise)."""
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.30)
    with frozen_today(TODAY), app.app_context():
        h = c.get("/").get_data(as_text=True)
    el = re.search(r'id="safe-eoc-val" class="([^"]*)"[^>]*>([^<]*)', h)
    assert el.group(2).strip() == "£0.00", el.group(0)
    assert "text-danger" not in el.group(1), "break-even is not a negative end of cycle"


def test_s5_end_of_cycle_negative_is_still_red(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.10)          # 0.10 - 0.30 = -0.20
    with frozen_today(TODAY), app.app_context():
        h = c.get("/").get_data(as_text=True)
    el = re.search(r'id="safe-eoc-val" class="([^"]*)"[^>]*>([^<]*)', h)
    assert el.group(2).strip() == "£-0.20" and "text-danger" in el.group(1), el.group(0)


@pytest.mark.parametrize("balance", [0.30, 1.20])   # break-even ; 0.90 spare
def test_s5_no_shortfall_banner_without_a_shortfall(app, db_conn, make_user, balance):
    """F-19 regression: the red banner used to show whenever Safe to Spend <
    £1. With no shortfall it's the amber 'tight' banner. Wording from the
    owner decision of 10 Dec 2026 (the headline is the lowest point):
    balance 0.30 -> 12, 13, 16 Nov bills of 0.10 -> lowest 0.00 on 16 Nov;
    balance 1.20 -> lowest 0.90 on 16 Nov."""
    uid, c = make_user()
    _seed_s5(db_conn, uid, balance)
    text = _banner_text(app, c)
    lowest = {0.30: "0.00", 1.20: "0.90"}[balance]
    assert "below zero" not in text, text[:160]
    assert f"Looking tight. You can spend £{lowest} until 30 Nov and still cover every bill." in text, text[:160]


def test_s5_real_shortfall_still_shows_red_banner(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.10)          # bills 0.30, balance 0.10 -> short by 0.20
    # Owner decision 10 Dec 2026: 0.10 -> 12 Nov 0.00 -> 13 Nov -0.10 -> 16 Nov -0.20
    text = _banner_text(app, c)
    assert "Watch your spending. Your bills take you £0.20 below zero on 16 Nov." in text, text[:160]


def test_s5_js_banner_and_eoc_use_rounded_checks(app, db_conn, make_user):
    """The JS re-render path (_updateBanner / _applyOverviewData) must make the same
    decisions as the Jinja path - checked on the shipped script, since pytest can't run it."""
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.30)
    with frozen_today(TODAY), app.app_context():
        h = c.get("/").get_data(as_text=True)
    fn = h[h.index("function _updateBanner"):h.index("function _drpEsc")]
    assert "safeSpending >= 1" not in fn and "Math.round((shortfall || 0) * 100) > 0" in fn
    assert "Math.round((_ovSpendingBalance - _futureBillsSpending + _fi) * 100) / 100 + 0" in h


# ── Savings transfers follow the selected period ─────────────────────────────
# Owner decision (4-5 Dec 2026): Safe to Spend follows the selected period.
# A savings transfer counts only when it falls in (today, period end]. Before,
# a ~5-day lookahead from today (8670b5d) also counted one just after the
# period end, and transfers in a month after next were never scanned.
def test_savings_transfer_after_period_end_not_counted(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    rule(db_conn, uid, "Auto save", 150.00, 4, "Current", "")
    # Sun 29 Nov 2026, manual cycle 1-30 Nov. The transfer is on Fri 4 Dec,
    # after the period end, so nothing is due in the period:
    #   Safe = 1,000.00 ; Bills Left 0.00 ; End of cycle 1,000.00
    f = home_figures(app, c, today=date(2026, 11, 29))
    assert (f["safe"], f["bills_left"], f["eoc"]) == ("1,000.00", "0.00", "1,000.00"), f


def test_savings_transfer_later_in_period_is_counted(app, db_conn, make_user):
    uid, c = make_user(cycle_start=15)
    acc(db_conn, uid, "Current", 1000.00)
    rule(db_conn, uid, "Auto save", 100.00, 5, "Current", "")
    # Fri 20 Nov 2026, manual cycle 15 Nov - 14 Dec. The transfer on Sat 5 Dec
    # is inside the period (it used to be missed: only months starting by
    # today + 5 days were scanned):
    #   Safe = 1,000 - 100 = 900.00 ; Bills Left 100.00 ; End of cycle 900.00
    f = home_figures(app, c, today=date(2026, 11, 20))
    assert (f["safe"], f["bills_left"], f["eoc"]) == ("900.00", "100.00", "900.00"), f
    ov, cyc = overview(app, uid, today=date(2026, 11, 20))
    assert (cyc["display_start"], cyc["display_end"]) == (date(2026, 11, 15), date(2026, 12, 14))
    assert [(b["name"], b["due_date"]) for b in ov["future_bills_list"]] == [("Auto save", "2026-12-05")]


# ── Panel, lists and number use the same period end ─────────────────────────
# Owner decision (4-5 Dec 2026): Safe to Spend follows the selected period,
# counting from today to the period's end.
def _home_html(app, client, today=TODAY):
    with frozen_today(today), app.app_context():
        return client.get("/").get_data(as_text=True)


def test_panel_wording_follows_period_end(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    html = _home_html(app, c)
    # S1: manual cycle 1-30 Nov
    assert re.search(r'id="safe-bills-label"[^>]*>Bills due by 30 Nov<', html)
    assert re.search(r'id="safe-income-label"[^>]*>Income due by 30 Nov<', html)
    assert '"untilPhrase":"until 30 Nov"' in html.replace(": ", ":")
    assert "before your next payday" not in html


def test_api_overview_future_start_counts_from_today(app, db_conn, make_user):
    """A selected start after today doesn't drop items between today and the
    start: the number counts from today, so the lists and Bills Left do too."""
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    with frozen_today(TODAY), app.app_context():
        d = c.get("/api/overview?start=2026-11-20&end=2026-11-30").get_json()
    # Same end as S1's cycle, so the S1 oracle figures: Safe 374.60 (lowest
    # point, owner decision 10 Dec 2026), End of period 2,286.12,
    # Bills Left (spending) 988.49, Income 2,000.00
    approx(d["safe_spending"], 374.60)
    approx(d["end_of_period_spending"], 2286.12)
    approx(d["future_bills_spending"], 988.49)
    approx(d["future_income"], 2000.00)
    spend_items = [b for b in d["future_bills_list"] if b["account_type"] in ("current", "cash")]
    approx(sum(b["amount"] for b in spend_items), 988.49)
    approx(sum(i["amount"] for i in d["future_income_list"]), 2000.00)
    assert "2026-11-12" in [b["due_date"] for b in spend_items]          # Water, before the selected start
    assert d["display_end"] == "30 Nov"


def test_panel_js_rewords_from_period_end(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    html = _home_html(app, c)
    js = html[html.index("function _applyOverviewData"):html.index("function _getBestAccount")]
    assert "'Bills due by ' + d.display_end" in js and "'Income due by ' + d.display_end" in js
    assert "_ovInitData.untilPhrase = 'until ' + d.display_end" in js
