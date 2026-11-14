"""
F-23 (staging Postgres only): money columns on Postgres are `real`
(float4, 24-bit mantissa) - accounts.balance, transactions.amount,
scheduled_expenses.amount, income.amount, savings_rules.amount,
future_events.amount, cycle_overrides.amount, investment_updates.value.
(goals.* are NUMERIC.) SQLite REAL is 8-byte, so the unit suite can't see this.

Above £131,072 adjacent float4 values are 1/64 apart (> 1p), so not every
penny amount can be stored; balance = balance + ? rounds again on every write.

Hand-worked:  150,000.00 - 25.99 = 149,974.01
float4 nearest to 149,974.01 is 149,974.015625 -> displays 149,974.02
"""
import pytest

from tests.audit_clock import frozen_today
from tests.conftest import CSRF_TOKEN
from tests.test_audit_money_oracles import TODAY, acc, home_figures


def _spend(app, client, amount, account="Current"):
    with frozen_today(TODAY), app.app_context():
        r = client.post("/add-expense", data={"csrf_token": CSRF_TOKEN, "description": "Groceries",
                                              "amount": amount, "account": account,
                                              "category": "Other", "date": TODAY.isoformat()})
    assert r.status_code in (200, 302)


def test_control_small_balance_keeps_pennies(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1500.00)
    _spend(app, c, "25.99")
    assert home_figures(app, c)["available"] == "1,474.01"


@pytest.mark.xfail(strict=True, reason="F-23: float4 balance column loses the penny above ~£131k")
def test_large_balance_keeps_pennies_after_a_spend(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 150000.00)
    _spend(app, c, "25.99")
    assert home_figures(app, c)["available"] == "149,974.01"


@pytest.mark.xfail(strict=True, reason="F-23: float4 balance column cannot store 1,234,567.89")
def test_large_opening_balance_is_stored_exactly(app, db_conn, make_user):
    uid, c = make_user()
    acc(db_conn, uid, "Current", 1234567.89)
    assert home_figures(app, c)["available"] == "1,234,567.89"
