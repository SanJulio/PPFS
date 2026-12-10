"""
Case a of the Safe to Spend wording in a real browser, at desktop and 412x915:
lowest point today with a bill later in the period.

Manual cycle 1-30 Nov, today frozen to Wed 11 Nov 2026, Current 500.00,
Salary 1,000.00 on Fri 20 Nov, Rent 700.00 on Wed 25 Nov:
    11 Nov 500.00 (lowest) ; 20 Nov 1,500.00 ; 25 Nov 800.00
Headline £500.00 ; End of cycle £800.00 ; Rent listed under
"Covered by pay arriving first" in the card and in the bills popup.
"""
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import login, new_page, shot

TODAY = date(2026, 11, 11)
A_TEXT = "Nothing dips lower than today. Your pay arrives before these bills."


@pytest.fixture
def case_a_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    c.execute("UPDATE users SET cycle_mode='manual', budget_cycle_start=1 WHERE id=?", (uid,))
    c.execute("UPDATE accounts SET balance=500.00 WHERE user_id=?", (uid,))
    c.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
              ("Rent", 700.00, 25, "Current", "monthly", uid))
    c.execute("INSERT INTO income (name,amount,frequency,account,day,weekly_day,user_id,rule_type,rule_config,"
              "weekend_rule,bank_holiday_rule,is_primary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              ("Salary", 1000.00, "monthly", "Current", 20, None, uid, "fixed_date", '{"day": 20}', "before", "before", 1))
    return e2e_user


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_case_a_line_card_and_popup(live_server, browser, case_a_user, viewport):
    errors = []
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and errors.append(f"console.error: {m.text}"))
        try:
            login(page, live_server["url"], case_a_user)
            page.goto(live_server["url"] + "/")
            page.wait_for_load_state("networkidle")
            headline = page.inner_text("#safe-spending-val").strip()
            note = page.inner_text("#safe-spending-note").strip()
            note_visible = page.is_visible("#safe-spending-note")
            eoc = page.inner_text("#safe-eoc-val").strip()
            # the line wraps inside its card: no sideways scrolling at 412 px
            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            shot(page, f"sts_wording_case_a_{viewport}")
            page.click("[onclick=\"toggleTile('safe')\"]")
            page.click("[onclick=\"toggleTile('bills')\"]")
            card = page.evaluate("document.getElementById('tile-bills').textContent")
            page.click("#safe-bills-row")
            page.wait_for_selector("#breakdownModal", state="visible")
            popup = page.evaluate("document.getElementById('breakdownList').textContent")
            page.evaluate("_closeBreakdown()")
        finally:
            ctx.close()
    assert (headline, note, eoc) == ("£500.00", A_TEXT, "£800.00")
    assert note_visible and not overflow
    assert "Covered by pay arriving first" in card and "Rent" in card.split("Covered by pay arriving first", 1)[1]
    assert "Covered by pay arriving first" in popup and "Rent" in popup.split("Covered by pay arriving first", 1)[1]
    assert not errors, errors
