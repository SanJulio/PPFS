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
    # Safe to Spend     = 1274.61 + 2000.00 - 988.49          = 2286.12
    # End of cycle      = same formula                        = 2286.12
    # Savings           = 2500.00 + 1000.10                   = 3500.10
    # Net worth         = 1274.61 + 3500.10                   = 4774.71
    f = home_figures(app, c)
    assert f == {"safe": "2,286.12", "bills_left": "988.49", "bills_in_safe": "-988.49", "income_due": "2,000.00",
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
    approx(ov["safe_spending"], 2286.12)
    approx(ov["savings_balance"], 3500.10)
    approx(ov["net_worth"], 4774.71)
    assert ov["shortfall"] == 0


def test_s1_bill_due_dates_are_weekend_shifted(app, db_conn, make_user):
    uid, _ = make_user()
    _seed_s1(db_conn, uid)
    ov, _ = overview(app, uid)
    due = {b["name"]: b["due_date"] for b in ov["future_bills_list"]}
    assert due == {"Water": "2026-11-12", "Rent": "2026-11-16", "ISA top-up": "2026-11-20", "Auto-save": "2026-11-20",
                   "Car fund": "2026-11-20", "Gift": "2026-11-25", "Phone": "2026-11-30", "Gym": "2026-11-30"}


def test_s1_paid_bill_drops_out(app, db_conn, make_user):
    """Rent marked paid for its 16 Nov occurrence (last_applied) must leave
    Bills Left and raise Safe to Spend by exactly 850.00."""
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    db_conn.execute("UPDATE scheduled_expenses SET last_applied='2026-11-16' WHERE user_id=? AND name='Rent'", (uid,))
    f = home_figures(app, c)
    assert (f["bills_left"], f["safe"]) == ("138.49", "3,136.12")   # 988.49-850 ; 2286.12+850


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
    # Bills = 3 x 15.00 + 120.00 + 9.99 = 174.99 ; Safe = 1000 - 174.99 = 825.01
    f = home_figures(app, c)
    assert (f["bills_left"], f["safe"], f["eoc"]) == ("174.99", "825.01", "825.01")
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
    #   Safe = 1000 - 174.99 = 825.01 ; Bills Left 174.99 ; Income due 0.00 ; EoC 825.01
    f = home_figures(app, c)
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) ==            ("825.01", "174.99", "-174.99", "0.00", "825.01"), f
    assert (f["available"], f["savings"], f["net_worth"]) == ("1,000.00", "0.00", "1,000.00")
    ov, _ = overview(app, uid)
    # Still listed (so the income popup can show it under savings), tagged, not summed
    interest = [i for i in ov["future_income_list"] if i["name"] == "Interest"]
    assert [(i["date"], i["amount"], i["account_type"]) for i in interest] == [("2026-11-20", 300.0, "savings")]
    approx(ov["future_income"], 0.0)


def test_income_into_current_and_cash_still_counts(app, db_conn, make_user):
    """Control for F-16/F-17: spending-account income is unchanged."""
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    acc(db_conn, uid, "Cash", 10.00, "cash")
    income(db_conn, uid, "Pay", 1000.00, "Current", day=20)
    income(db_conn, uid, "Tips", 25.50, "Cash", day=27)
    # Safe = 110 + 1000 + 25.50 = 1,135.50
    f = home_figures(app, c)
    assert (f["income_due"], f["safe"], f["eoc"]) == ("1,025.50", "1,135.50", "1,135.50"), f


def test_income_on_an_unknown_account_is_unchanged_pending_decision(app, db_conn, make_user):
    """Out of scope for F-16/F-17 (decided separately): income whose account
    matches none of the user's accounts still counts, as before."""
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    income(db_conn, uid, "Orphan", 200.00, "", day=20)
    f = home_figures(app, c)
    assert (f["income_due"], f["safe"]) == ("200.00", "300.00"), f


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


def test_s4_safe_to_spend_stops_at_next_payday(app, db_conn, make_user):
    """F-18 regression. Was: Safe 2,050.00 (4 future paydays and bills to
    display_end), Bills remaining -250.00, Income due 2,000.00."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    # CLAUDE.md: "safe_boundary governs which bills are deducted from
    # safe-to-spend ... never conflate them". Up to Thu 12 Nov:
    #   balance 300.00 - bill 50.00, no payday inside the window  = 250.00
    # Bills Left is the whole display window (to Sat 5 Dec): 50 + 200 = 250.00
    # End of cycle (5 Dec): 300 - 250 + 4 paydays (13/20/27 Nov, 4 Dec) x 500 = 2,050.00
    f = home_figures(app, c)
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("250.00", "250.00", "-50.00", "0.00", "2,050.00"), f
    assert (f["available"], f["net_worth"]) == ("300.00", "300.00")


def _safe_panel_labels(app, client, today=TODAY):
    with frozen_today(today), app.app_context():
        html = client.get("/").get_data(as_text=True)
    panel = html[html.index('id="tile-safe"'):html.index('id="safe-eoc-val"')]
    return [re.sub(r"\s+", " ", t).strip() for t in re.findall(r'<span id="safe-[a-z-]+-label"[^>]*>(.*?)</span>', panel, re.S)]


def test_s4_safe_panel_labels_show_the_two_windows(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    assert _safe_panel_labels(app, c) == ["Bills due by 12 Nov", "Income due by 12 Nov", "End of cycle (5 Dec)"]


def test_manual_mode_safe_panel_labels_unchanged(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s1(db_conn, uid)
    assert _safe_panel_labels(app, c) == ["Bills remaining", "Income still due", "End of cycle"]


def test_s4_breakdown_items_are_tagged_with_the_safe_window(app, db_conn, make_user):
    uid, _ = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    ov, _ = overview(app, uid)
    assert [(b["name"], b["in_safe_window"]) for b in ov["future_bills_list"]] == \
           [("Before payday", True), ("After payday", False)]
    assert [(i["date"], i["in_safe_window"]) for i in ov["future_income_list"]] == \
           [("2026-11-13", False), ("2026-11-20", False), ("2026-11-27", False), ("2026-12-04", False)]
    approx(ov["safe_bills_spending"], 50.0)
    approx(ov["safe_income"], 0.0)
    approx(ov["future_bills_spending"], 250.0)
    approx(ov["future_income"], 2000.0)
    assert (ov["safe_boundary"], ov["period_end"]) == ("2026-11-12", "2026-12-05")


# ── S6: monthly pay, automatic mode, a 28-day cycle ──────────────────────────
# Feb 2027: Sun 31 Jan -> last working day Fri 29 Jan ; Sun 28 Feb -> Fri 26 Feb.
# Cycle 29 Jan .. Thu 25 Feb = 28 days, so display_end is stretched to
# 29 Jan + 29 = Sat 27 Feb (cycle_engine _MIN_DISPLAY_DAYS). Today Wed 10 Feb.
S6_TODAY = date(2027, 2, 10)


def _seed_s6(db, uid):
    acc(db, uid, "Current", 300.00)
    income(db, uid, "Salary", 2000.00, "Current", freq="monthly", primary=1, rule_type="last_working_day")
    bill(db, uid, "Phone", 50.00, 15, "Current")     # Mon 15 Feb - before payday
    bill(db, uid, "Rent", 200.00, 26, "Current")     # Fri 26 Feb - payday itself, after safe_boundary


def test_s6_monthly_28_day_cycle_dates(app, db_conn, make_user):
    uid, _ = make_user(cycle_mode="automatic")
    _seed_s6(db_conn, uid)
    _, cyc = overview(app, uid, today=S6_TODAY)
    assert cyc["mode_used"] == "automatic"
    assert (cyc["display_start"], cyc["safe_boundary"], cyc["display_end"]) == \
           (date(2027, 1, 29), date(2027, 2, 25), date(2027, 2, 27))
    assert (cyc["safe_boundary"] - cyc["display_start"]).days + 1 == 28


def test_s6_monthly_28_day_cycle_safe_to_spend_stops_at_next_payday(app, db_conn, make_user):
    """F-18 for monthly pay: the 26 Feb salary is inside display_end (27 Feb)
    but after safe_boundary (25 Feb). Was: Safe 2,050.00."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s6(db_conn, uid)
    # Safe (to 25 Feb) = 300 - Phone 50 = 250.00 ; salary and Rent are on 26 Feb
    # Bills Left (to 27 Feb) = 50 + 200 = 250.00
    # End of cycle (27 Feb) = 300 - 250 + 2000 = 2,050.00
    f = home_figures(app, c, today=S6_TODAY)
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("250.00", "250.00", "-50.00", "0.00", "2,050.00"), f
    assert _safe_panel_labels(app, c, today=S6_TODAY) == \
           ["Bills due by 25 Feb", "Income due by 25 Feb", "End of cycle (27 Feb)"]


# ── Near-term savings-rule lookahead (8670b5d) vs the Safe to Spend window ───
# calculate_financial_overview() also lists a monthly savings rule due within
# ~5 days even when that is past period_end (added 27 Jun 2026 so a rule just
# after month end isn't missed), and has always deducted it from Safe to
# Spend. F-18 (8cc3056) dropped that deduction, in manual mode too. These pin
# the intended behaviour: deducted when the Safe to Spend window is the whole
# cycle (manual mode); not when it ends at an earlier payday (short automatic
# cycle), where the payday arrives first.
def test_manual_month_end_near_term_rule_reduces_safe_to_spend(app, db_conn, make_user):
    """F-18 follow-up regression: Safe to Spend showed 1,000.00 from 8cc3056."""
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1000.00)
    rule(db_conn, uid, "Auto save", 150.00, 4, "Current", "")
    # Sun 29 Nov 2026, cycle 1-30 Nov. Rule due Fri 4 Dec = today + 5: listed
    # by the lookahead. Safe = 1,000 - 150 = 850.00 ; Bills Left 150.00 ; EoC 850.00
    f = home_figures(app, c, today=date(2026, 11, 29))
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("850.00", "150.00", "-150.00", "0.00", "850.00"), f
    ov, _ = overview(app, uid, today=date(2026, 11, 29))
    assert [(b["name"], b["due_date"], b["in_safe_window"]) for b in ov["future_bills_list"]] == \
           [("Auto save", "2026-12-04", True)]


def test_s4_rule_after_next_payday_stays_out_of_safe_to_spend(app, db_conn, make_user):
    """Weekly pay (automatic): a rule due after the next payday is funded by it."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    rule(db_conn, uid, "Auto save", 40.00, 16, "Current", "")   # Mon 16 Nov, after Fri 13 payday
    # Safe (to Thu 12 Nov) = 300 - 50 = 250.00, unchanged by the rule
    # Bills Left (to 5 Dec) = 50 + 200 + 40 = 290.00 ; EoC = 300 - 290 + 2,000 = 2,010.00
    f = home_figures(app, c)
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("250.00", "290.00", "-50.00", "0.00", "2,010.00"), f


def test_s6_near_term_rule_past_short_cycle_end_stays_out_of_safe_to_spend(app, db_conn, make_user):
    """28-day monthly cycle: the lookahead lists a rule past display_end, but
    the 26 Feb payday comes first, so it isn't deducted from Safe to Spend."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s6(db_conn, uid)
    rule(db_conn, uid, "Auto save", 150.00, 1, "Current", "")
    # Wed 24 Feb 2027: cycle 29 Jan - Thu 25 Feb (safe_boundary), display to Sat 27 Feb.
    # Rule due Mon 1 Mar = today + 5 (lookahead). Phone (15 Feb) has passed.
    #   Safe (to 25 Feb) = 300.00 (Rent and Salary are on 26 Feb, the rule on 1 Mar)
    #   Bills Left = Rent 200 + rule 150 = 350.00 ; EoC = 300 - 350 + 2,000 = 1,950.00
    f = home_figures(app, c, today=date(2027, 2, 24))
    assert (f["safe"], f["bills_left"], f["bills_in_safe"], f["income_due"], f["eoc"]) == \
           ("300.00", "350.00", "-0.00", "0.00", "1,950.00"), f


def _api_overview(app, client, start, end, today=TODAY):
    with frozen_today(today), app.app_context():
        return client.get(f"/api/overview?start={start}&end={end}").get_json()


def test_s4_api_overview_default_cycle_uses_safe_boundary(app, db_conn, make_user):
    """The date picker's Reset re-fetches the default cycle; it must not bring back 2,050.00."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    d = _api_overview(app, c, "2026-11-06", "2026-12-05")
    approx(d["safe_spending"], 250.0)
    approx(d["safe_bills_spending"], 50.0)
    approx(d["safe_income"], 0.0)
    approx(d["future_bills_spending"], 250.0)
    approx(d["future_income"], 2000.0)
    assert (d["safe_boundary"], d["safe_boundary_label"], d["period_end_label"]) == ("2026-11-12", "12 Nov", "5 Dec")


def test_s4_api_overview_custom_range_is_unchanged(app, db_conn, make_user):
    """A custom range has no payday boundary of its own: Safe to Spend runs to its end, as before."""
    uid, c = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    # To Mon 30 Nov: 300 + paydays 13/20/27 Nov (1,500) - bills 50 + 200 = 1,550.00
    d = _api_overview(app, c, "2026-11-11", "2026-11-30")
    approx(d["safe_spending"], 1550.0)
    approx(d["safe_bills_spending"], 250.0)
    approx(d["safe_income"], 1500.0)
    assert d["safe_boundary"] == "2026-11-30"


def test_s4_goal_slider_safe_to_spend_uses_safe_boundary(app, db_conn, make_user):
    import flask_login
    import app as app_mod
    uid, _ = make_user(cycle_mode="automatic")
    _seed_s4(db_conn, uid)
    with frozen_today(TODAY), app.test_request_context():
        flask_login.login_user(app_mod.load_user(uid))
        approx(app_mod._get_safe_to_spend(uid), 250.0)


def test_safe_panel_js_uses_safe_window_figures(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 100.00)
    with frozen_today(TODAY), app.app_context():
        html = c.get("/").get_data(as_text=True)
    js = html[html.index("function _applyOverviewData"):html.index("function _getBestAccount")]
    assert "d.safe_bills_spending" in js and "d.safe_income" in js and "safe-eoc-label" in js
    for fn in ("function openBillBreakdown", "function openIncomeBreakdown"):
        body = html[html.index(fn):]
        assert "in_safe_window" in body[:body.index("_openBreakdownModal();")], fn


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
    """F-19 regression: the red 'exceed ... by £0.00' banner used to show whenever
    Safe to Spend < £1. With no shortfall it's now the amber 'tight' banner."""
    uid, c = make_user()
    _seed_s5(db_conn, uid, balance)
    text = _banner_text(app, c)
    assert "exceed your available balance" not in text, text[:160]
    assert "Looking tight this month" in text, text[:160]


def test_s5_real_shortfall_still_shows_red_banner(app, db_conn, make_user):
    uid, c = make_user()
    _seed_s5(db_conn, uid, 0.10)          # bills 0.30, balance 0.10 -> short by 0.20
    text = _banner_text(app, c)
    assert "exceed your available balance by £0.20" in text, text[:160]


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
