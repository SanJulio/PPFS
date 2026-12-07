"""
The browser-test safety guard (tests/e2e/safety.py) stops the run before
anything starts when the environment could reach real services. Runs in the
normal suite (no browser needed). Every key below is an obviously fake value;
anything set in os.environ is removed again afterwards.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e.safety import refusal_message, unsafe_environment

ROOT = Path(__file__).resolve().parents[1]
FAKE_LIVE_KEY = "sk_live_FAKE_NOT_A_REAL_KEY_000000"


def test_clean_environment_has_no_problems():
    assert unsafe_environment({"SECRET_KEY": "x", "STRIPE_SECRET_KEY": "sk_test_FAKE"}, dotenv_path=None) == []


@pytest.mark.parametrize("name,value,expected", [
    ("STRIPE_SECRET_KEY", FAKE_LIVE_KEY, "STRIPE_SECRET_KEY holds a live Stripe key"),
    ("ANY_NAME", "rk_live_FAKE_NOT_A_REAL_KEY_000000", "ANY_NAME holds a live Stripe key"),
    ("BREVO_API_KEY", "FAKE-NOT-REAL", "BREVO_API_KEY holds a Brevo API key"),
    ("MAIL_KEY", "xkeysib-FAKE-NOT-REAL", "MAIL_KEY holds a Brevo API key"),
    ("DATABASE_URL", "postgresql://u:p@dpg-d6m123a4d50c73cjavc0-a/db", "DATABASE_URL points at the production database host"),
])
def test_each_unsafe_value_is_reported_by_name_only(name, value, expected):
    problems = unsafe_environment({name: value}, dotenv_path=None)
    assert len(problems) == 1 and problems[0].startswith(expected)
    assert value not in refusal_message(problems)


def test_dotenv_file_is_checked_too(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"STRIPE_SECRET_KEY={FAKE_LIVE_KEY}\n")
    assert unsafe_environment({}, dotenv_path=env_file) == [".env: STRIPE_SECRET_KEY holds a live Stripe key (sk_live_/rk_live_)"]


@pytest.fixture
def fake_live_key_in_environ():
    os.environ["STRIPE_SECRET_KEY"] = FAKE_LIVE_KEY
    try:
        yield
    finally:
        del os.environ["STRIPE_SECRET_KEY"]
        assert "STRIPE_SECRET_KEY" not in os.environ


def _collect_browser_suite(env):
    return subprocess.run([sys.executable, "-m", "pytest", "tests/e2e", "--collect-only", "-q", "-p", "no:cacheprovider"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def test_browser_suite_refuses_to_start_with_a_live_key(fake_live_key_in_environ):
    env = {**os.environ, "RUN_E2E": "1"}
    result = _collect_browser_suite(env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output[-2000:]
    assert "Browser tests refused to start" in output
    assert "STRIPE_SECRET_KEY holds a live Stripe key" in output
    assert FAKE_LIVE_KEY not in output                  # the value itself is never printed


def test_browser_suite_starts_in_a_clean_environment():
    env = {k: v for k, v in os.environ.items() if k != "STRIPE_SECRET_KEY"}
    env["RUN_E2E"] = "1"
    result = _collect_browser_suite(env)
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
    assert "refused" not in result.stdout
