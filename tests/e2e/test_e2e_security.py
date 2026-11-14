"""
Audit (Nov 2026) - real-browser security checks.
  * F-05: does the /admin/extend-trial reflection actually execute, and can
    it read same-origin authenticated data?
  * DOM XSS: with script-breakout payloads stored in every text field, does
    any page or JS-rendered popup execute them?
"""
import urllib.parse
from datetime import date, timedelta
from unittest import mock

import pytest

from tests.e2e.conftest import login, new_page, shot

ADMIN_SECRET = "e2e-admin-secret"
PAYLOAD = '</script><script>window.__pwn=1</script><img src=x onerror="window.__pwn=2">'


def _poll_exfil(page):
    title = ""
    for _ in range(25):  # poll up to ~5s for the async fetch to land
        page.wait_for_timeout(200)
        title = page.title()
        if title.startswith("exfil:"):
            break
    return title


def test_f05_reflected_script_does_not_execute(live_server, browser, e2e_user):
    """F-05 regression. The old vector (GET ?email=<script>) and the new POST
    form both get the payload; neither may execute for an unlocked admin."""
    base = live_server["url"]
    payload = ("<script>fetch('/export-data').then(r=>r.text())"
               ".then(t=>{document.title=`exfil:${t.slice(0,4)}`})</script>@x.com")
    titles = {}
    with mock.patch("app.ADMIN_USER_ID", e2e_user["id"]), mock.patch("app.ADMIN_SECRET", ADMIN_SECRET):
        ctx, page = new_page(browser)
        try:
            login(page, base, e2e_user)
            # Home fires background fetches on load; let them finish on a quiet
            # page first, or a late response can overwrite the session cookie
            # written by /admin/unlock (harness uses cookie sessions).
            page.goto(f"{base}/privacy")
            page.wait_for_load_state("networkidle")
            page.goto(f"{base}/admin/unlock?secret={ADMIN_SECRET}")
            assert "/admin/analytics" in page.url and "Not Found" not in page.title(), "precondition: admin unlocked"

            page.goto(f"{base}/admin/extend-trial?email={urllib.parse.quote(payload)}")
            titles["get"] = _poll_exfil(page)

            page.goto(f"{base}/admin/extend-trial")
            with page.expect_navigation():
                page.evaluate("p => { const f = document.querySelector('form'); f.email.value = p; f.submit(); }", payload)
            page.wait_for_load_state("load")
            assert "No user found" in page.inner_text("body"), "precondition: the POST reached the handler"
            titles["post"] = _poll_exfil(page)
            shot(page, "F-05_admin_reflected_xss_fixed")
        finally:
            ctx.close()
    assert not any(t.startswith("exfil:") for t in titles.values()), f"script executed and read /export-data: {titles}"


@pytest.fixture
def poisoned_user(e2e_user):
    c, uid = e2e_user["conn"], e2e_user["id"]
    acc = f"Acc{PAYLOAD}"
    today = date.today()
    c.execute("UPDATE users SET display_name=? WHERE id=?", (f"N{PAYLOAD}", uid))
    c.execute("UPDATE accounts SET name=? WHERE user_id=?", (acc, uid))
    c.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
              (f"Sav{PAYLOAD}", 500.0, "savings", 1, uid, 1))
    c.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
              (today.isoformat(), f"Tx{PAYLOAD}", -5.0, acc, "manual", "Other", uid))
    future = today + timedelta(days=3)
    c.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
              (f"Bill{PAYLOAD}", 20.0, min(future.day, 28), acc, "monthly", uid))
    c.execute("INSERT INTO income (name,amount,frequency,account,day,user_id,rule_type,rule_config,is_primary) VALUES (?,?,?,?,?,?,?,?,?)",
              (f"Inc{PAYLOAD}", 900.0, "monthly", acc, min(future.day, 28), uid, "fixed_date", f'{{"day": {min(future.day, 28)}}}', 1))
    c.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,status,created_at) VALUES (?,?,?,?,?,?)",
              (uid, f"Goal{PAYLOAD}", "savings", 5000.0, "active", "2026-10-01"))
    gid = c.execute("SELECT id FROM goals WHERE user_id=?", (uid,)).fetchone()[0]
    c.execute("INSERT INTO goal_contributions (goal_id,user_id,amount,date,note) VALUES (?,?,?,?,?)",
              (gid, uid, 10.0, "2026-10-02", f"Note{PAYLOAD}"))
    c.execute("INSERT INTO future_events (date,name,amount,account,user_id) VALUES (?,?,?,?,?)",
              ((today + timedelta(days=5)).isoformat(), f"Evt{PAYLOAD}", 50.0, acc, uid))
    c.execute("INSERT INTO investments (user_id,name,type,initial_amount,date) VALUES (?,?,?,?,?)",
              (uid, f"Inv{PAYLOAD}", "stocks", 100.0, "2026-01-01"))
    return {**e2e_user, "goal_id": gid}


PAGES = ["/", "/manage", "/manage?tab=goals", "/manage?tab=rules", "/manage?tab=income", "/manage?tab=bills",
         "/transactions", "/actions", "/flow", "/settings", "/forecast", "/calendar", "/import"]

# After load, call JS renderers that build HTML from JSON, if the page has them.
JS_TRIGGERS = {
    "/": ["openBillBreakdown()", "openIncomeBreakdown()"],
    "/forecast": [f"jumpToDate('{(date.today() + timedelta(days=5)).isoformat()}')",
                  f"showDayPanel('{(date.today() + timedelta(days=3)).isoformat()}')"],
    "/manage?tab=goals": ["openEditGoalModal(__GOAL__)"],
    "/manage?tab=income": ["(function(){var b=document.querySelector('[onclick^=\"openEditIncomeModal\"]'); if(b) b.click();})()"],
}


KNOWN = set()  # was {"/forecast"} until F-15 was fixed


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_no_stored_payload_executes(live_server, browser, poisoned_user, viewport):
    executed = _sweep(live_server, browser, poisoned_user, viewport, [p for p in PAGES if p not in KNOWN])
    assert not executed, f"stored payload executed on: {executed}"


@pytest.mark.parametrize("viewport", ["desktop", "mobile"])
def test_forecast_account_name_payload_does_not_execute(live_server, browser, poisoned_user, viewport):
    """F-15 regression: renderSummary() used to put the account name into innerHTML raw."""
    executed = _sweep(live_server, browser, poisoned_user, viewport, ["/forecast"], triggers=False)
    assert not executed, f"stored payload executed on page load: {executed}"


def _sweep(live_server, browser, poisoned_user, viewport, pages, triggers=True):
    base = live_server["url"]
    ctx, page = new_page(browser, viewport)
    executed, js_errors = [], []
    page.on("pageerror", lambda e: js_errors.append(str(e)))
    try:
        login(page, base, poisoned_user)
        for path in pages:
            page.goto(base + path)
            page.wait_for_load_state("networkidle")
            for js in (JS_TRIGGERS.get(path, []) if triggers else []):
                js = js.replace("__GOAL__", str(poisoned_user["goal_id"]))
                fn = js.split("(")[0]
                if fn and fn != "" and not js.startswith("(") and not page.evaluate(f"typeof {fn} === 'function'"):
                    continue
                try:
                    page.evaluate(js)
                except Exception as e:  # a renderer erroring is recorded, not fatal
                    js_errors.append(f"{path} {js}: {e}")
                page.wait_for_timeout(300)
            if page.evaluate("typeof window.__pwn !== 'undefined'"):
                executed.append(path)
                shot(page, f"dom_xss_{viewport}_{path.strip('/').replace('?', '_') or 'home'}")
    finally:
        ctx.close()
    return executed
