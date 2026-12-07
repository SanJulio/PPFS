"""
The three smoke journeys: the short browser run CI does on every push
(RUN_E2E=1 pytest tests/e2e -m smoke). Each one fails on any page error or
console.error, so a broken Home script (like F-24) stops it.

  a) log in, Home loads, Safe to Spend panel and its lowest-point line,
     Can I Afford This with one item, Future Balances shows figures
  b) Home date range change then Reset, and both breakdown popups
  c) quick tour: Manage Goals tab with the Add Goal popup, Settings,
     Forecast (chart drawn), Calendar, Transactions

The user is the owner's Home screen from test_e2e_safe_to_spend_period.py
(today frozen to Fri 4 Dec 2026); its figures are hand-worked there.

Widths come from E2E_VIEWPORTS (comma-separated, default "desktop,mobile");
CI sets E2E_VIEWPORTS=desktop.
"""
import os

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import _form_login, new_page, shot
from tests.e2e.test_e2e_safe_to_spend_period import (CYCLE_PANEL, TODAY, WEEK_PANEL, _apply_range, _panel,
                                                     _reset, screen_user)  # noqa: F401 (fixture)

pytestmark = pytest.mark.smoke
VIEWPORTS = [v.strip() for v in os.environ.get("E2E_VIEWPORTS", "desktop,mobile").split(",") if v.strip()]


class _Errors:
    def __init__(self, page):
        self.items = []
        page.on("pageerror", lambda e: self.items.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and self.items.append(f"console.error: {m.text}"))


def _goto(page, url):
    resp = page.goto(url)
    page.wait_for_load_state("networkidle")
    return resp.status


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_journey_a_login_home_afford_future_balances(live_server, browser, screen_user, viewport):
    base = live_server["url"]
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport, logged_in=False)
        errors = _Errors(page)
        try:
            _form_login(page, base, screen_user)             # the real login form
            landed = page.url
            status = _goto(page, base + "/")
            panel = _panel(page)
            page.click("[onclick=\"toggleTile('safe')\"]")
            lowest_visible = page.is_visible("#safe-lowest-row")

            page.click("text=Can I afford this?")
            page.fill("#affordItemName", "Shoes")
            page.fill("#affordItemAmount", "40")
            page.click("#affordModal >> text=+ Add")
            basket = page.inner_text("#affordBasket")
            with page.expect_response(lambda r: "/api/snapshot" in r.url):
                page.click("#affordModal >> text=Check affordability")
            page.wait_for_function("document.getElementById('snapshotAffordResult').innerText.trim().length > 0")
            afford = page.inner_text("#snapshotAffordResult")

            page.evaluate("document.getElementById('affordModal').style.display='none'")
            page.click("#tabFutureBtn")
            page.wait_for_function("!document.getElementById('snapshotResults').innerText.includes('Loading')")
            future = page.inner_text("#snapshotResults")
            api = page.evaluate("fetch('/api/snapshot?days=30').then(r => r.json())")
            shot(page, f"smoke_a_{viewport}")
        except Exception:
            shot(page, f"smoke_a_{viewport}_failed")
            raise
        finally:
            ctx.close()
    assert "/login" not in landed, "login did not get past the login page"
    assert status == 200
    assert not errors.items, errors.items
    assert panel == CYCLE_PANEL
    assert lowest_visible
    assert "Shoes" in basket and "£40.00" in basket
    assert "Failed to load" not in afford and "Total £40.00 (1 item)" in afford, afford
    assert "Failed to load" not in future
    for name, a in api["accounts"].items():
        assert name in future, name
        assert f"{abs(a['balance_on_date']):,.2f}" in future, (name, a["balance_on_date"], future[:300])


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_journey_b_date_range_reset_and_popups(live_server, browser, screen_user, viewport):
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        popups = {}
        try:
            _goto(page, live_server["url"] + "/")
            _apply_range(page, "2026-12-04", "2026-12-11")
            week = _panel(page)
            _reset(page)
            reset = _panel(page)
            page.click("[onclick=\"toggleTile('safe')\"]")
            for row, key in (("#safe-bills-row", "bills"), ("#safe-income-row", "income")):
                page.click(row)
                page.wait_for_selector("#breakdownModal", state="visible")
                popups[key] = (page.inner_text("#breakdownTitle"), page.inner_text("#breakdownTotal"))
                page.evaluate("_closeBreakdown()")
                page.wait_for_selector("#breakdownModal", state="hidden")
        except Exception:
            shot(page, f"smoke_b_{viewport}_failed")
            raise
        finally:
            ctx.close()
    assert not errors.items, errors.items
    assert week == WEEK_PANEL
    assert reset == CYCLE_PANEL
    assert popups["bills"][0] == "Bills remaining" and "788.64" in popups["bills"][1]
    assert popups["income"][0] == "Income still due" and "1,688.12" in popups["income"][1]


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_journey_c_quick_tour(live_server, browser, screen_user, viewport):
    base = live_server["url"]
    seen = {}
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        errors = _Errors(page)
        try:
            seen["manage"] = _goto(page, base + "/manage?tab=goals")
            page.click("#tab-goals [onclick='openAddGoalModal()']")
            page.wait_for_selector("#goalModal", state="visible")
            seen["settings"] = _goto(page, base + "/settings")
            page.wait_for_selector("#tab-billing", state="visible")
            seen["forecast"] = _goto(page, base + "/forecast")
            page.wait_for_function("window.Chart && Chart.getChart(document.getElementById('forecastChart'))")
            points = page.evaluate("Chart.getChart(document.getElementById('forecastChart')).data.datasets[0].data.length")
            seen["calendar"] = _goto(page, base + "/calendar")
            page.wait_for_selector("#monthSummary")
            seen["transactions"] = _goto(page, base + "/transactions")
            page.wait_for_selector("#monthlyChartCard", state="attached")   # hidden with no transactions
        except Exception:
            shot(page, f"smoke_c_{viewport}_failed")
            raise
        finally:
            ctx.close()
    assert seen == {k: 200 for k in ("manage", "settings", "forecast", "calendar", "transactions")}
    assert points > 0
    assert not errors.items, errors.items
