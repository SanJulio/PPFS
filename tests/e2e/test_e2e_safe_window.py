"""
F-18 in a real browser: a weekly earner in automatic cycle mode (the S4
scenario from tests/test_audit_money_oracles.py, today frozen to Wed 11 Nov
2026). The Safe to Spend panel is rendered by Jinja on load and re-rendered by
JS from /api/overview when the date picker applies a custom range or Resets;
both paths must show the Safe to Spend window's figures.
"""
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import login, new_page, shot

TODAY = date(2026, 11, 11)


@pytest.fixture
def s4_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    c.execute("UPDATE users SET cycle_mode='automatic' WHERE id=?", (uid,))
    c.execute("UPDATE accounts SET balance=300.0 WHERE user_id=?", (uid,))
    c.execute("INSERT INTO income (name,amount,frequency,account,day,weekly_day,user_id,rule_type,rule_config,"
              "weekend_rule,bank_holiday_rule,is_primary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              ("Wages", 500.0, "weekly", "Current", 1, 4, uid, None, "{}", "before", "before", 1))   # Fridays
    for name, amt, day in (("Before payday", 50.0, 12), ("After payday", 200.0, 20)):
        c.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                  (name, amt, day, "Current", "monthly", uid))
    return e2e_user


def _panel(page):
    return page.evaluate("""() => {
        const t = id => document.getElementById(id).textContent.replace(/\\s+/g, ' ').trim();
        return {safe: t('safe-spending-val'), bills: t('safe-bills-remaining-val'), income: t('safe-income-due-val'),
                eoc: t('safe-eoc-val'), bills_label: t('safe-bills-label'), income_label: t('safe-income-label'),
                eoc_label: t('safe-eoc-label'), bills_left: t('future-bills-val')};
    }""")


def _refetch(page, js):
    with page.expect_response(lambda r: "/api/overview" in r.url):
        page.evaluate(js)
    page.wait_for_timeout(200)


S4_PANEL = {"safe": "£250.00", "bills": "−£50.00", "income": "+£0.00", "eoc": "£2,050.00",
            "bills_label": "Bills due by 12 Nov", "income_label": "Income due by 12 Nov",
            "eoc_label": "End of cycle (5 Dec)", "bills_left": "£250.00"}


def _home(page, base, user):
    login(page, base, user)
    page.goto(base + "/")
    page.wait_for_load_state("networkidle")


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_safe_panel_first_render(live_server, browser, s4_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        try:
            _home(page, live_server["url"], s4_user)
            panel = _panel(page)
            page.evaluate("toggleTile('safe')")
            shot(page, f"F-18_safe_window_{viewport}")
        finally:
            ctx.close()
    assert panel == S4_PANEL


@pytest.mark.xfail(strict=True, reason="F-24: index.html calls _fmtGBP (39 call sites) but never defines it, "
                                       "so the date-picker re-render and the breakdown popups throw")
@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_safe_panel_custom_range_reset_and_popup(live_server, browser, s4_user, viewport):
    errors = []
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            _home(page, live_server["url"], s4_user)
            # Custom range to Mon 30 Nov: no payday boundary, runs to its end
            _refetch(page, "_fetchOverviewData('2026-11-11', '2026-11-30')")
            custom = _panel(page)
            _refetch(page, "resetDateRange()")
            reset = _panel(page)
            page.evaluate("openIncomeBreakdown()")
            income_popup = page.inner_text("#breakdownList")
            page.evaluate("openBillBreakdown()")
            bills_popup = page.inner_text("#breakdownList")
            bills_total = page.inner_text("#breakdownTotal")
        finally:
            ctx.close()
    # 300 + paydays 13/20/27 Nov (1,500) - bills 250 = 1,550.00 ; EoC equals it, so no date
    assert custom == {"safe": "£1,550.00", "bills": "−£250.00", "income": "+£1,500.00", "eoc": "£1,550.00",
                      "bills_label": "Bills remaining", "income_label": "Income still due",
                      "eoc_label": "End of cycle", "bills_left": "£250.00"}
    assert reset == S4_PANEL, "Reset must not bring back the display-window figure"
    assert "due after 12 nov" in income_popup.lower()   # heading is CSS-uppercased
    # Before payday (12 Nov) under "Reducing Safe to Spend"; After payday (20 Nov) in the later group
    low = bills_popup.lower()
    assert low.index("reducing safe to spend") < low.index("before payday") < low.index("due after 12 nov") < low.index("after payday\n")
    assert "250.00" in bills_total   # Total remaining = Bills Left
    assert not errors, errors


@pytest.mark.xfail(strict=True, reason="F-24: _fmtGBP is not defined on Home (pre-existing since f66baa8)")
def test_f24_fmtgbp_is_defined_on_home(live_server, browser, e2e_user):
    ctx, page = new_page(browser)
    try:
        _home(page, live_server["url"], e2e_user)
        defined = page.evaluate("typeof _fmtGBP")
    finally:
        ctx.close()
    assert defined == "function"
