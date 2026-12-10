"""
Every logged-in page loads in a real browser with no JS errors, and Home's
JS-rendered features work (F-24: index.html called _fmtGBP without defining
it, so Future Balances, Can I Afford This, the date picker and both
breakdown popups threw).

The user is the S1 scenario from tests/test_audit_money_oracles.py (manual
cycle, today frozen to Wed 11 Nov 2026), so the figures are hand-worked
there. The server's clock is frozen; the browser's isn't, which is fine
because the page only uses its own clock for picker defaults/limits.
"""
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import login, new_page, shot
from tests.test_audit_money_oracles import _seed_s1

TODAY = date(2026, 11, 11)
PAGES = ["/", "/forecast", "/actions", "/transactions", "/manage", "/settings", "/import", "/flow", "/calendar"]
VIEWPORTS = ["desktop", "mobile"]   # mobile = 412x915 (tests/e2e/conftest.py)


@pytest.fixture
def s1_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    c.execute("DELETE FROM accounts WHERE user_id=?", (uid,))   # _seed_s1 creates its own Current
    _seed_s1(c, uid)
    c.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
              ("2026-11-05", "Tesco", -12.5, "Current", "manual", "Food", uid))
    c.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,status,created_at) VALUES (?,?,?,?,?,?)",
              (uid, "Holiday", "savings", 2000.0, "active", "2026-10-01"))
    return e2e_user


class _Errors:
    """Collects uncaught page errors and console.error messages."""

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
        return {safe: t('safe-spending-val'), bills_left: t('future-bills-val'), bills: t('safe-bills-remaining-val'),
                income: t('safe-income-due-val'), eoc: t('safe-eoc-val')};
    }""")


# S1, default cycle 1-30 Nov (see test_s1_home_figures_match_hand_worked_oracle).
# Owner decision 10 Dec 2026: Safe is the lowest point, 1,274.61 - 0.01 (Water,
# 12 Nov) - 850 (Rent, 16 Nov) - 50 (Auto-save, 20 Nov) = 374.60 on 20 Nov.
S1_PANEL = {"safe": "£374.60", "bills_left": "£988.49", "bills": "−£988.49", "income": "+£2,000.00", "eoc": "£2,286.12"}


@pytest.mark.parametrize("viewport", VIEWPORTS)
@pytest.mark.parametrize("path", PAGES)
def test_page_loads_without_js_errors(live_server, browser, s1_user, path, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            login(page, live_server["url"], s1_user)
            errors.items.clear()                       # only this page's errors
            resp = page.goto(live_server["url"] + path)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(300)
            if errors.items:
                shot(page, f"pages_{viewport}_{path.strip('/') or 'home'}")
        finally:
            ctx.close()
    assert resp.status == 200
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_future_balances_shows_figures(live_server, browser, s1_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], s1_user)
            page.wait_for_function("!document.getElementById('snapshotResults').innerText.includes('Loading')")
            shown = page.inner_text("#snapshotResults")
            # The page's own request is /api/snapshot?days=30; ask the server for the same projection
            api = page.evaluate("fetch('/api/snapshot?days=30').then(r => r.json())")
        finally:
            ctx.close()
    assert "Failed to load" not in shown
    for name, a in api["accounts"].items():
        assert name in shown, name
        assert f"{abs(a['balance_on_date']):,.2f}" in shown, (name, a["balance_on_date"], shown[:300])
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_can_i_afford_this_add_item_and_check(live_server, browser, s1_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], s1_user)
            page.click("text=Can I afford this?")
            page.fill("#affordItemName", "Shoes")
            page.fill("#affordItemAmount", "40")
            page.click("#affordModal >> text=+ Add")
            basket, total = page.inner_text("#affordBasket"), page.inner_text("#affordTotal")
            with page.expect_response(lambda r: "/api/snapshot" in r.url):
                page.click("#affordModal >> text=Check affordability")
            page.wait_for_function("document.getElementById('snapshotAffordResult').innerText.trim().length > 0")
            result = page.inner_text("#snapshotAffordResult")
            shot(page, f"F-24_afford_{viewport}")
        finally:
            ctx.close()
    assert "Shoes" in basket and "£40.00" in basket
    assert total == "£40.00"
    assert "Failed to load" not in result and "Total £40.00 (1 item)" in result, result
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_date_picker_apply_and_reset(live_server, browser, s1_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            _home(page, live_server["url"], s1_user)
            initial = _panel(page)
            page.evaluate("openDateRangePicker()")
            page.fill("#drpStart", "2026-11-11")
            page.fill("#drpEnd", "2026-11-20")
            with page.expect_response(lambda r: "/api/overview" in r.url):
                page.click("#datePickerSheet >> text=Apply")
            page.wait_for_timeout(300)
            custom, label = _panel(page), page.inner_text("#dateRangeLabel")
            with page.expect_response(lambda r: "/api/overview" in r.url):
                page.evaluate("openDateRangePicker()")
                page.click("#datePickerSheet >> text=Reset")
            page.wait_for_timeout(300)
            reset, reset_label = _panel(page), page.inner_text("#dateRangeLabel")
        finally:
            ctx.close()
    assert initial == S1_PANEL
    # 11-20 Nov: Rent 850 (Mon 16) + Water 0.01 (Thu 12) + Auto-save 50 (Fri 20) = 900.01;
    # Salary (25th) and Gift (25th) fall outside. End of cycle = 1,274.61 - 900.01
    # = 374.60, and the lowest point is that same 20 Nov figure.
    assert custom == {"safe": "£374.60", "bills_left": "£900.01", "bills": "−£900.01", "income": "+£0.00", "eoc": "£374.60"}
    assert label == "11 Nov – 20 Nov"
    assert reset == S1_PANEL and reset_label == "1 Nov – 30 Nov"
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_breakdown_popups_open(live_server, browser, s1_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        popups = {}
        try:
            _home(page, live_server["url"], s1_user)
            page.click("[onclick=\"toggleTile('safe')\"]")
            for row, key in (("#safe-bills-row", "bills"), ("#safe-income-row", "income")):
                page.click(row)
                page.wait_for_selector("#breakdownModal", state="visible")
                popups[key] = (page.inner_text("#breakdownTitle"), page.inner_text("#breakdownList"),
                               page.inner_text("#breakdownTotal"))
                shot(page, f"F-24_popup_{key}_{viewport}")
                page.evaluate("_closeBreakdown()")
                page.wait_for_selector("#breakdownModal", state="hidden")
        finally:
            ctx.close()
    title, items, total = popups["bills"]
    assert title == "Bills remaining"
    for name in ("Rent", "Water", "Phone", "Gym", "Gift", "Auto-save"):
        assert name in items, name
    assert "988.49" in total                          # = Bills Left (spending-linked)
    title, items, total = popups["income"]
    assert title == "Income still due"
    assert "Salary" in items and "2,000.00" in total
    assert not errors.items, errors.items


def test_future_balances_failure_is_logged(live_server, browser, s1_user):
    """A failed Future Balances load must not be silent: the .catch logs it."""
    with frozen_today(TODAY):
        ctx, page = new_page(browser)
        logged = []
        page.on("console", lambda m: m.type == "error" and logged.append(m.text))
        try:
            login(page, live_server["url"], s1_user)
            page.route("**/api/snapshot*", lambda route: route.fulfill(status=200, body="not json",
                                                                       content_type="application/json"))
            page.goto(live_server["url"] + "/")
            page.wait_for_function("document.getElementById('snapshotResults').innerText.includes('Failed to load')")
        finally:
            ctx.close()
    assert any("Future Balances" in t for t in logged), logged
