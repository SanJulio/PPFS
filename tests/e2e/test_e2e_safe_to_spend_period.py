"""
Safe to Spend follows the selected period (owner decision 4-5 Dec 2026), in a
real browser. Home is where F-24 broke silently, so every test also fails on
any page error or console.error.

Fixture: the owner's Home screen, today frozen to Fri 4 Dec 2026, automatic
cycle mode, weekly pay of 422.03 every Friday (paid today; next 11 Dec),
cycle 4 Dec - 2 Jan. Hand-worked day by day:

    Mon  7 Dec  -38.93 (Render, Blink Camera, ChatGPT, Spotify)   422.87
    Wed  9 Dec  -32.36 Gym                                         390.51
    Fri 11 Dec  +422.03 pay                                        812.54
    Tue 15 Dec  -550.00 Rent                                       262.54  <- lowest
    Fri 18 Dec  +422.03 pay, -25.00 Phone                          659.57
    Tue 22 Dec  -90.00 Energy                                      569.57
    Fri 25 Dec  +422.03 pay                                        991.60
    Fri  1 Jan  +422.03 pay, -52.35 Council tax                  1,361.28

Owner decision 10 Dec 2026: the Safe to Spend headline is the lowest point
in the selected period; End of cycle stays its own row.
Whole cycle: Safe 262.54 on 15 Dec ; End of cycle 461.80 + 1,688.12 - 788.64 = 1,361.28.
4-11 Dec:    Safe 390.51 on 9 Dec ; End of cycle 461.80 + 422.03 - 71.29 = 812.54.
Reducing Safe to Spend (to 15 Dec): 461.80 + 422.03 - 621.29 = 262.54.
"""
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import login, new_page, shot

TODAY = date(2026, 12, 4)
BILLS = [("Render", 5.95, 7), ("Blink Camera", 2.99, 7), ("ChatGPT", 18.00, 7), ("Spotify", 11.99, 7),
         ("Gym", 32.36, 9), ("Rent", 550.00, 15), ("Phone", 25.00, 18), ("Energy", 90.00, 22),
         ("Council tax", 52.35, 1)]

CYCLE_PANEL = {"safe": "£262.54", "bills_label": "Bills due by 2 Jan", "bills": "−£788.64",
               "income_label": "Income due by 2 Jan", "income": "+£1,688.12", "eoc": "£1,361.28",
               "note": "Lowest point on 15 Dec (after Rent)", "bills_left": "£788.64"}
WEEK_PANEL = {"safe": "£390.51", "bills_label": "Bills due by 11 Dec", "bills": "−£71.29",
              "income_label": "Income due by 11 Dec", "income": "+£422.03", "eoc": "£812.54",
              "note": "Lowest point on 9 Dec (after Gym)", "bills_left": "£71.29"}
# Reducing Safe to Spend (to 15 Dec), sorted by date then name
CYCLE_REDUCING = [("Blink Camera", "7 Dec", "−£2.99"), ("ChatGPT", "7 Dec", "−£18.00"),
                  ("Render", "7 Dec", "−£5.95"), ("Spotify", "7 Dec", "−£11.99"),
                  ("Gym", "9 Dec", "−£32.36"), ("Wages", "11 Dec", "+£422.03"), ("Rent", "15 Dec", "−£550.00")]
# 4-11 Dec: to 9 Dec, 461.80 - 71.29 = 390.51
WEEK_REDUCING = CYCLE_REDUCING[:5]


@pytest.fixture
def screen_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    c.execute("UPDATE users SET cycle_mode='automatic' WHERE id=?", (uid,))
    c.execute("UPDATE accounts SET balance=461.80 WHERE user_id=?", (uid,))      # the "Current" account
    for name, amount, day in BILLS:
        c.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                  (name, amount, day, "Current", "monthly", uid))
    c.execute("INSERT INTO income (name,amount,frequency,account,day,weekly_day,user_id,rule_type,rule_config,"
              "weekend_rule,bank_holiday_rule,is_primary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              ("Wages", 422.03, "weekly", "Current", 1, 4, uid, None, "{}", "before", "before", 1))
    return e2e_user


class _Errors:
    def __init__(self, page):
        self.items = []
        page.on("pageerror", lambda e: self.items.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and self.items.append(f"console.error: {m.text}"))


def _home(page, base, user):
    login(page, base, user)
    page.goto(base + "/")
    page.wait_for_load_state("networkidle")


def _panel(page):
    return page.evaluate("""() => {
        const t = id => document.getElementById(id).textContent.replace(/\\s+/g, ' ').trim();
        return {safe: t('safe-spending-val'), bills_label: t('safe-bills-label'), bills: t('safe-bills-remaining-val'),
                income_label: t('safe-income-label'), income: t('safe-income-due-val'), eoc: t('safe-eoc-val'),
                note: t('safe-spending-note'), bills_left: t('future-bills-val')};
    }""")


def _apply_range(page, start, end):
    page.evaluate("openDateRangePicker()")
    page.fill("#drpStart", start)
    page.fill("#drpEnd", end)
    with page.expect_response(lambda r: "/api/overview" in r.url):
        page.click("#datePickerSheet >> text=Apply")
    page.wait_for_timeout(300)


def _reset(page):
    page.evaluate("openDateRangePicker()")
    with page.expect_response(lambda r: "/api/overview" in r.url):
        page.click("#datePickerSheet >> text=Reset")
    page.wait_for_timeout(300)


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_first_render(live_server, browser, screen_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], screen_user)
            panel = _panel(page)
            # the headline and its explanatory line show without opening the tile
            note_visible = page.is_visible("#safe-spending-note")
            page.click("[onclick=\"toggleTile('safe')\"]")
            old_row = page.locator("#safe-lowest-row").count()
            shot(page, f"sts_period_first_render_{viewport}")
        finally:
            ctx.close()
    assert panel == CYCLE_PANEL
    assert note_visible and old_row == 0
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_custom_range_then_reset(live_server, browser, screen_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], screen_user)
            _apply_range(page, "2026-12-04", "2026-12-11")
            week, week_label = _panel(page), page.inner_text("#dateRangeLabel")
            _reset(page)
            reset, reset_label = _panel(page), page.inner_text("#dateRangeLabel")
        finally:
            ctx.close()
    assert week == WEEK_PANEL and week_label == "4 Dec – 11 Dec"
    assert reset == CYCLE_PANEL and reset_label == "4 Dec – 2 Jan"
    assert not errors.items, errors.items


def _sts_popup(page):
    """The bills popup's Safe to Spend sum, read by class (headings are
    uppercased by CSS, so inner_text would change their case)."""
    return page.evaluate("""() => {
        const t = el => el.textContent.replace(/\\s+/g, ' ').trim();
        const q = sel => Array.from(document.querySelectorAll('#breakdownList ' + sel));
        const row = el => Array.from(el.children).map(t).join(' ');
        return {
            balance: q('.sts-balance-row').map(row),
            items: q('.sts-item-row').map(el => {
                const d = el.querySelectorAll(':scope > div > div');
                return [t(d[0]), t(d[1]).split(' · ')[1], t(el.querySelector('span'))];
            }),
            total: q('.sts-total-row').map(row),
            text: t(document.getElementById('breakdownList')),
        };
    }""")


def _sorted(items):
    return sorted((tuple(i) for i in items), key=lambda r: (int(r[1].split()[0]), r[0]))


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_breakdown_popups(live_server, browser, screen_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        popups = {}
        try:
            _home(page, live_server["url"], screen_user)
            page.click("[onclick=\"toggleTile('safe')\"]")
            for row, key in (("#safe-bills-row", "bills"), ("#safe-income-row", "income")):
                page.click(row)
                page.wait_for_selector("#breakdownModal", state="visible")
                popups[key] = (page.inner_text("#breakdownTitle"), page.inner_text("#breakdownList"),
                               page.inner_text("#breakdownTotal"))
                if key == "bills":
                    sts = _sts_popup(page)
                page.evaluate("_closeBreakdown()")
                page.wait_for_selector("#breakdownModal", state="hidden")
            # after choosing 4-11 Dec the popup's sum follows the new low (9 Dec)
            _apply_range(page, "2026-12-04", "2026-12-11")
            if not page.is_visible("#safe-bills-row"):
                page.click("[onclick=\"toggleTile('safe')\"]")
            page.click("#safe-bills-row")
            page.wait_for_selector("#breakdownModal", state="visible")
            week_sts = _sts_popup(page)
            page.evaluate("_closeBreakdown()")
        finally:
            ctx.close()
    title, items, total = popups["bills"]
    assert title == "Bills remaining"
    for name, _amount, _day in BILLS:
        assert name in items, name
    assert "788.64" in total                       # 71.29 + 550 + 25 + 90 + 52.35
    # balance + income - bills to the lowest point = the headline
    assert sts["balance"] == ["Balance today £461.80"]
    assert _sorted(sts["items"]) == CYCLE_REDUCING
    assert sts["total"] == ["Safe to Spend £262.54"]
    later = sts["text"][sts["text"].index("Covered by pay arriving first"):]
    assert all(n in later for n in ("Phone", "Energy", "Council tax")) and "Rent" not in later
    assert week_sts["balance"] == ["Balance today £461.80"]
    assert _sorted(week_sts["items"]) == WEEK_REDUCING
    assert week_sts["total"] == ["Safe to Spend £390.51"]
    assert "Covered by pay arriving first" not in week_sts["text"]
    title, items, total = popups["income"]
    assert title == "Income still due"
    assert items.count("Wages") == 4               # 11, 18, 25 Dec and 1 Jan
    assert "1,688.12" in total                     # 4 x 422.03
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_explanatory_line_and_short_by(live_server, browser, screen_user, viewport):
    """Rent 900: 812.54 - 900.00 = -87.46 on 15 Dec, so the headline reads
    "Short by £87.46 on 15 Dec" in red; End of cycle 1,361.28 - 350 = 1,011.28."""
    screen_user["conn"].execute("UPDATE scheduled_expenses SET amount=900.00 WHERE user_id=? AND name='Rent'",
                                (screen_user["id"],))
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], screen_user)
            panel = _panel(page)
            colour = page.evaluate("getComputedStyle(document.getElementById('safe-spending-val')).color")
            shot(page, f"sts_short_by_{viewport}")
        finally:
            ctx.close()
    assert (panel["safe"], panel["note"], panel["eoc"]) == \
           ("Short by £87.46 on 15 Dec", "Lowest point on 15 Dec (after Rent)", "£1,011.28")
    assert colour == "rgb(220, 53, 69)"      # Bootstrap text-danger
    assert not errors.items, errors.items
