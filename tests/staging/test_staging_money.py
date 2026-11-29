"""
The money oracle and cross-page agreement tests, re-run unchanged against
staging Postgres (see tests/staging/conftest.py for the safety harness).
make_user / db_conn / app come from the staging conftest - the SQLite
make_user fixture is deliberately NOT imported here.
"""
from tests.test_audit_money_oracles import (  # noqa: F401
    test_s1_home_figures_match_hand_worked_oracle, test_s1_raw_overview_has_no_penny_drift,
    test_s1_bill_due_dates_are_weekend_shifted, test_s1_paid_bill_drops_out,
    test_s2_locked_accounts_excluded, test_s2_income_into_locked_account_excluded,
    test_s3_weekly_annual_monthend, test_s3_income_into_savings_not_spendable,
    test_s4_cycle_dates, test_s4_safe_to_spend_stops_at_next_payday,
    test_s5_figures_at_break_even, test_s5_end_of_cycle_break_even_shows_zero,
    test_s5_no_shortfall_banner_without_a_shortfall,
    test_income_into_current_and_cash_still_counts, test_income_on_an_unknown_account_is_unchanged_pending_decision,
    test_s4_safe_panel_labels_show_the_two_windows, test_manual_mode_safe_panel_labels_unchanged,
    test_s4_breakdown_items_are_tagged_with_the_safe_window,
    test_s6_monthly_28_day_cycle_dates, test_s6_monthly_28_day_cycle_safe_to_spend_stops_at_next_payday,
    test_s4_api_overview_default_cycle_uses_safe_boundary, test_s4_api_overview_custom_range_is_unchanged,
    test_s4_goal_slider_safe_to_spend_uses_safe_boundary,
    test_manual_month_end_near_term_rule_reduces_safe_to_spend,
    test_s4_rule_after_next_payday_stays_out_of_safe_to_spend,
    test_s6_near_term_rule_past_short_cycle_end_stays_out_of_safe_to_spend,
)
from tests.test_audit_money_agreement import (  # noqa: F401
    test_snapshot_to_cycle_end_matches_hand_ledger, test_home_end_of_cycle_equals_snapshot_spending_total,
    test_forecast_page_agrees_with_snapshot_and_ledger, test_snapshot_bill_dates_match_overview_shifting,
    test_calendar_scheduled_totals_agree, test_locked_accounts_absent_from_snapshot_and_forecast,
    test_s4_snapshot_at_safe_boundary_supports_oracle, test_s4_home_safe_agrees_with_snapshot_at_boundary,
)
