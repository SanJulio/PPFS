"""
Wording under the Safe to Spend headline and the heading of the list of
bills after the lowest point. Text only: no figure changes.

  a) lowest point today, outgoings still due later in the period:
     "Nothing dips lower than today. Your pay arrives before these bills."
  b) lowest point today, nothing due later: "Nothing dips lower than today."
  c) lowest point on a later date: "Lowest point on 15 Dec (after Rent)"
  d) below zero: red "Short by £X on date" headline (line as in c)
  List heading for bills after the lowest point: "Covered by pay arriving first".

Case a fixture: manual cycle 1-30 Nov, today Wed 11 Nov 2026, Current 500.00,
Salary 1,000.00 on Fri 20 Nov, Rent 700.00 on Wed 25 Nov.
    11 Nov 500.00 (lowest) ; 20 Nov 1,500.00 ; 25 Nov 800.00
"""
from datetime import date

from tests.audit_clock import frozen_today  # noqa: F401
from tests.test_audit_money_oracles import acc, bill, home_figures, income, make_user  # noqa: F401
from tests.test_safe_to_spend_period import _api, _headline, _home_html, _note, _seed_screen

NOV = date(2026, 11, 11)
A_TEXT = "Nothing dips lower than today. Your pay arrives before these bills."
B_TEXT = "Nothing dips lower than today."


def _seed_a(db, uid):
    acc(db, uid, "Current", 500.00)
    income(db, uid, "Salary", 1000.00, "Current", day=20)
    bill(db, uid, "Rent", 700.00, 25, "Current")


def test_case_a_lowest_today_with_bills_later(app, db_conn, make_user):
    uid, c = make_user()
    _seed_a(db_conn, uid)
    html = _home_html(app, c, today=NOV)
    assert _note(html) == A_TEXT
    # figures unchanged: headline 500.00 ; End of cycle 500 + 1,000 - 700 = 800.00
    assert _headline(html)[0] == "£500.00"
    f = home_figures(app, c, today=NOV)
    assert (f["safe"], f["bills_left"], f["eoc"]) == ("500.00", "700.00", "800.00")


def test_case_a_via_date_selector(app, db_conn, make_user):
    uid, c = make_user()
    _seed_a(db_conn, uid)
    d = _api(app, c, "2026-11-11", "2026-11-30", today=NOV)
    assert (d["lowest_point"]["text"], d["lowest_point"]["headline"]) == (A_TEXT, "£500.00")
    # 11-21 Nov: Rent (25 Nov) is outside the period -> case b
    d = _api(app, c, "2026-11-11", "2026-11-21", today=NOV)
    assert (d["lowest_point"]["text"], d["lowest_point"]["headline"]) == (B_TEXT, "£500.00")


def test_case_b_lowest_today_nothing_due_later(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 500.00)
    income(db_conn, uid, "Salary", 1000.00, "Current", day=20)
    html = _home_html(app, c, today=NOV)
    assert _note(html) == B_TEXT
    assert _headline(html)[0] == "£500.00"
    assert "Covered by pay arriving first" not in html.split('id="tile-bills"', 1)[1][:5000]


def test_case_b_savings_linked_bill_does_not_count_as_later(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 500.00)
    acc(db_conn, uid, "Savings", 1000.00, "savings")
    bill(db_conn, uid, "ISA top-up", 100.00, 25, "Savings")   # covered by savings, not by pay
    assert _note(_home_html(app, c, today=NOV)) == B_TEXT


def test_case_c_lowest_point_later_keeps_wording(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid)
    html = _home_html(app, c)
    assert _note(html) == "Lowest point on 15 Dec (after Rent)"
    assert _headline(html)[0] == "£262.54"


def test_case_d_shortfall_keeps_red_short_by(app, db_conn, make_user):
    uid, c = make_user(cycle_mode="automatic")
    _seed_screen(db_conn, uid, rent=900.00)
    html = _home_html(app, c)
    text, cls = _headline(html)
    assert text == "Short by £87.46 on 15 Dec" and "text-danger" in cls
    assert _note(html) == "Lowest point on 15 Dec (after Rent)"


def test_card_list_heading(app, db_conn, make_user):
    uid, c = make_user()
    _seed_a(db_conn, uid)
    tile = _home_html(app, c, today=NOV).split('id="tile-bills"', 1)[1][:5000]
    assert "Covered by pay arriving first" in tile and "Later in this period" not in tile
    later = tile[tile.index("Covered by pay arriving first"):]
    assert "Rent <span" in later


def test_popup_and_js_heading(app, db_conn, make_user):
    """The popup and the date-selector re-render build the heading in JS."""
    uid, c = make_user()
    _seed_a(db_conn, uid)
    html = _home_html(app, c, today=NOV)
    assert "_hdr('Covered by pay arriving first', 14)" in html
    assert "(_curSts ? 'Covered by pay arriving first' : 'Reducing Safe to Spend')" in html
    assert "Later in this period" not in html
