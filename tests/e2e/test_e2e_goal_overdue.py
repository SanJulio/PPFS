"""
The goal card's "Target date has passed" line in a real browser, with no
page errors or console errors. Today is frozen to Wed 11 Nov 2026; the goal
targets 31 Oct 2026 with 200.00 of 1,000.00 saved, so 800.00 is still needed.
"""
from datetime import date

import pytest

from tests.audit_clock import frozen_today
from tests.e2e.conftest import login, new_page, shot

TODAY = date(2026, 11, 11)
EXPECTED = "Target date has passed — £800.00 still needed."


@pytest.fixture
def overdue_goal_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    cur = c.execute("INSERT INTO goals (user_id, name, goal_type, target_amount, target_date, status, created_at) "
                    "VALUES (?,?,?,?,?,?,?)", (uid, "Holiday", "savings", 1000.0, "2026-10-31", "active", "2026-01-01"))
    gid = cur.lastrowid
    for amount, day in ((120.0, "2026-09-01"), (80.0, "2026-10-01")):
        c.execute("INSERT INTO goal_contributions (goal_id, user_id, amount, date, note) VALUES (?,?,?,?,?)",
                  (gid, uid, amount, day, ""))
    return e2e_user


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
@pytest.mark.parametrize("path", ["/manage?tab=goals", "/"])
def test_overdue_line_renders_without_errors(live_server, browser, overdue_goal_user, viewport, path):
    errors = []
    with frozen_today(TODAY):
        ctx, page = new_page(browser, viewport)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and errors.append(f"console.error: {m.text}"))
        try:
            login(page, live_server["url"], overdue_goal_user)
            errors.clear()
            page.goto(live_server["url"] + path)
            page.wait_for_load_state("networkidle")
            line = page.locator(".goal-overdue-line")
            count, visible = line.count(), line.first.is_visible()
            text = line.first.inner_text().strip()
            shot(page, f"goal_overdue_{viewport}_{path.strip('/').replace('?', '_') or 'home'}")
        finally:
            ctx.close()
    assert count == 1 and visible
    assert text == EXPECTED
    assert not errors, errors
