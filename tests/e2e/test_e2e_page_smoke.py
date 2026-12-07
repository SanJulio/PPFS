"""
Page-by-page browser smoke test. Every page a user can open, logged in or
not, must return HTTP 200, raise no page error, log no console.error, and
show its key element. Then the tabs and popups no other browser test opens
are clicked through. Desktop and 412x915.

Today is frozen to Wed 11 Nov 2026 on the server, so the seeded data
(salary on the 20th, bills on the 16th and 25th) always falls ahead of it.
"""
from datetime import date, datetime, timedelta
from unittest import mock

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import VIEWPORTS, new_page, shot

TODAY = date(2026, 11, 11)
ADMIN_SECRET = "e2e-admin-secret-FAKE-NOT-REAL"
RESET_TOKEN = "e2e-reset-token-FAKE-NOT-REAL"

# (name, path, key element, who visits it)
PAGES = [
    ("home", "/", "#safe-spending-val", "user"),
    ("forecast", "/forecast", "#forecastChart", "user"),
    ("actions", "/actions", "#tab-expense", "user"),
    ("transactions", "/transactions", "#monthlyChartCard", "user"),
    ("manage", "/manage", "#tab-accounts", "user"),
    ("manage-bills", "/manage?tab=bills", "#tab-bills", "user"),
    ("manage-income", "/manage?tab=income", "#tab-income", "user"),
    ("manage-rules", "/manage?tab=rules", "#tab-rules", "user"),
    ("manage-goals", "/manage?tab=goals", "#tab-goals", "user"),
    ("settings", "/settings", "#tab-billing", "user"),
    ("import", "/import", "form[action='/import'] input[name=csv_file]", "user"),
    ("flow", "/flow", "#btnExpenses", "user"),
    ("calendar", "/calendar", "#monthSummary", "user"),
    ("admin-analytics", "/admin/analytics", "h1:has-text('Analytics')", "admin"),
    ("landing", "/", "#forecast-demo", "visitor"),
    ("login", "/login", "form[action='/login'] input[name=password]", "visitor"),
    ("register", "/register", "#pwChecklist", "visitor"),
    ("forgot-password", "/forgot-password", "form[action='/forgot-password']", "visitor"),
    ("reset-password", f"/reset-password/{RESET_TOKEN}", "#pwChecklist", "visitor"),
    ("privacy", "/privacy", "h1:has-text('Privacy Policy')", "visitor"),
    ("welcome", "/welcome", "#welcomeBody", "visitor"),
]

# F-25 (pre-existing, production too): landing.html and welcome.html load a
# Google Fonts stylesheet that the app's own Content-Security-Policy
# (style-src) blocks, so the fonts never load and the browser logs a
# console.error. Only that exact message is tolerated, and only on those two
# pages, so they still get every other check; test_f25_* pins the bug.
F25_PAGES = ("landing", "welcome")


@pytest.fixture
def smoke_user(e2e_user):
    """The logged-in user with enough data for every page to show something."""
    c, uid = e2e_user["conn"], e2e_user["id"]
    c.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
              ("Savings", 500.0, "savings", 1, uid, 1))
    c.execute("INSERT INTO income (name,amount,frequency,account,day,user_id,rule_type,rule_config,is_primary) "
              "VALUES (?,?,?,?,?,?,?,?,?)", ("Salary", 2000.0, "monthly", "Current", 20, uid, "fixed_date", '{"day": 20}', 1))
    for name, amount, day in (("Rent", 300.0, 16), ("Phone", 20.0, 25)):
        c.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                  (name, amount, day, "Current", "monthly", uid))
    c.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
              ("2026-11-05", "Tesco", -12.5, "Current", "manual", "Food", uid))
    gid = c.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,target_date,status,created_at) VALUES (?,?,?,?,?,?,?)",
                    (uid, "Holiday", "savings", 1000.0, "2027-06-30", "active", "2026-01-01")).lastrowid
    c.execute("INSERT INTO goal_contributions (goal_id,user_id,amount,date,note) VALUES (?,?,?,?,?)",
              (gid, uid, 100.0, "2026-10-01", ""))
    # A valid password-reset token, as /forgot-password would store it
    c.execute("UPDATE users SET verify_token=?, verify_token_expires_at=? WHERE id=?",
              (RESET_TOKEN, (datetime.utcnow() + timedelta(hours=1)).isoformat(), uid))
    return e2e_user


def _is_f25(text):
    return "fonts.googleapis.com" in text and "Content Security Policy" in text


class _Errors:
    def __init__(self, page, tolerate_f25=False):
        self.items, self.f25 = [], []
        page.on("pageerror", lambda e: self.items.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and self._console(m.text, tolerate_f25))

    def _console(self, text, tolerate_f25):
        if tolerate_f25 and _is_f25(text):
            self.f25.append(text)
        else:
            self.items.append(f"console.error: {text}")


def _open(browser, viewport, who, tolerate_f25=False):
    ctx, page = new_page(browser, viewport, logged_in=(who != "visitor"))
    return ctx, page, _Errors(page, tolerate_f25)


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
@pytest.mark.parametrize("name,path,key,who", PAGES, ids=[p[0] for p in PAGES])
def test_page_loads_cleanly(live_server, browser, smoke_user, name, path, key, who, viewport):
    base = live_server["url"]
    patches = ([mock.patch("app.ADMIN_USER_ID", smoke_user["id"]), mock.patch("app.ADMIN_SECRET", ADMIN_SECRET)]
               if who == "admin" else [])
    with frozen_today(TODAY):
        for p in patches:
            p.start()
        ctx, page, errors = _open(browser, viewport, who, tolerate_f25=name in F25_PAGES)
        try:
            if who == "admin":
                page.goto(f"{base}/admin/unlock?secret={ADMIN_SECRET}")
                page.wait_for_load_state("networkidle")
            resp = page.goto(base + path)
            page.wait_for_load_state("networkidle")
            status, found = resp.status, page.locator(key).count()
            if errors.items or not found or status != 200:
                shot(page, f"page_smoke_{viewport}_{name}")
        finally:
            ctx.close()
            for p in reversed(patches):
                p.stop()
    assert status == 200, f"{path} returned HTTP {status}"
    assert found, f"{path}: key element {key!r} not found"
    assert not errors.items, f"{path}: {errors.items}"


def _visible_after(page, click, target):
    page.click(click)
    page.wait_for_selector(target, state="visible")
    return True


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_settings_tabs(live_server, browser, smoke_user, viewport):
    with frozen_today(TODAY):
        ctx, page, errors = _open(browser, viewport, "user")
        try:
            page.goto(live_server["url"] + "/settings")
            page.wait_for_load_state("networkidle")
            shown = [_visible_after(page, f"[onclick=\"showTab('{t}')\"]", f"#tab-{t}") for t in ("display", "danger", "billing")]
        finally:
            ctx.close()
    assert shown == [True, True, True]
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_manage_tabs_and_popups(live_server, browser, smoke_user, viewport):
    with frozen_today(TODAY):
        ctx, page, errors = _open(browser, viewport, "user")
        try:
            page.goto(live_server["url"] + "/manage")
            page.wait_for_load_state("networkidle")
            for t in ("bills", "income", "rules", "goals", "accounts"):
                _visible_after(page, f"[onclick=\"showTab('{t}')\"]", f"#tab-{t}")
            page.click("[onclick=\"showTab('income')\"]")
            _visible_after(page, "#btn-add-income", "#incomeModal")
            page.evaluate("closeIncomeModal()")
            page.wait_for_selector("#incomeModal", state="hidden")
            _visible_after(page, "#tab-income [onclick^='openEditIncomeModal']", "#incomeModal")
            income_name = page.input_value("#incomeModal input[name=name]")
            page.evaluate("closeIncomeModal()")
            page.click("[onclick=\"showTab('goals')\"]")
            _visible_after(page, "#tab-goals [onclick='openAddGoalModal()']", "#goalModal")
            shot(page, f"page_smoke_goal_modal_{viewport}")
        finally:
            ctx.close()
    assert income_name == "Salary"
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_home_popups(live_server, browser, smoke_user, viewport):
    with frozen_today(TODAY):
        ctx, page, errors = _open(browser, viewport, "user")
        try:
            page.goto(live_server["url"] + "/")
            page.wait_for_load_state("networkidle")
            page.click("#fab-main")
            _visible_after(page, "[onclick='closeFab();openQuickAdd();']", "#quickAddModal")
            page.evaluate("closeQuickAdd()")
            page.wait_for_selector("#quickAddModal", state="hidden")
            page.click("#fab-main")
            _visible_after(page, "[onclick='closeFab();openAdjustModal();']", "#adjustModal")
            page.evaluate("closeAdjustModal()")
            page.wait_for_selector("#adjustModal", state="hidden")
            page.click("#tabFutureBtn")
            page.wait_for_function("!document.getElementById('snapshotResults').innerText.includes('Loading')")
            # The account card, then its transaction list, then one transaction
            page.click("#snapshotResults [onclick=\"window.toggleAccCard('Current')\"]")
            page.click("#snapshotResults [onclick=\"window.toggleTxFlow('Current')\"]")
            _visible_after(page, "#snapshotResults [onclick^='openTxDetail']", "#txDetailOverlay")
            detail = page.inner_text("#txDetailName")
            shot(page, f"page_smoke_tx_detail_{viewport}")
        finally:
            ctx.close()
    assert detail in ("Rent", "Phone", "Salary")
    assert not errors.items, errors.items


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_forecast_chart_draws(live_server, browser, smoke_user, viewport):
    with frozen_today(TODAY):
        ctx, page, errors = _open(browser, viewport, "user")
        try:
            page.goto(live_server["url"] + "/forecast")
            page.wait_for_load_state("networkidle")
            page.wait_for_function("window.Chart && Chart.getChart(document.getElementById('forecastChart'))")
            points = page.evaluate("Chart.getChart(document.getElementById('forecastChart')).data.datasets[0].data.length")
        finally:
            ctx.close()
    assert points > 0
    assert not errors.items, errors.items


@pytest.mark.xfail(strict=True, reason="F-25: the Content-Security-Policy (style-src) blocks the Google Fonts "
                                       "stylesheet on landing.html and welcome.html, so their fonts never load")
@pytest.mark.parametrize("path", ["/", "/welcome"], ids=["landing", "welcome"])
def test_f25_fonts_not_blocked_by_csp(live_server, browser, path):
    ctx, page, errors = _open(browser, "desktop", "visitor", tolerate_f25=True)
    try:
        page.goto(live_server["url"] + path)
        page.wait_for_load_state("networkidle")
    finally:
        ctx.close()
    assert not errors.f25, errors.f25[0][:200]
