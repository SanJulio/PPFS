"""
Refuse to start the browser tests against anything real.

Checked when tests/e2e/conftest.py loads with RUN_E2E=1, before the app is
imported. Looks at the process environment and at the repo's .env file
(database.py loads .env into the environment, so a value there would reach
the app too). Reports variable names only, never their values.

Stops the run if it finds:
  - a live Stripe key (any value starting sk_live_ or rk_live_),
  - any Brevo API key (a BREVO* variable with a value, or an xkeysib- value),
  - the production database host.
"""
import os
from pathlib import Path

LIVE_STRIPE_PREFIXES = ("sk_live_", "rk_live_")
BREVO_VALUE_PREFIX = "xkeysib-"
PRODUCTION_DB_HOSTS = ("dpg-d6m123a4d50c73cjavc0",)      # Render internal/external production host
DOTENV = Path(__file__).resolve().parents[2] / ".env"


def _problems_in(source, values):
    problems = []
    for name in sorted(values):
        value = (values[name] or "").strip()
        if not value:
            continue
        if value.startswith(LIVE_STRIPE_PREFIXES):
            problems.append(f"{source}{name} holds a live Stripe key (sk_live_/rk_live_)")
        if "BREVO" in name.upper() or value.startswith(BREVO_VALUE_PREFIX):
            problems.append(f"{source}{name} holds a Brevo API key")
        if any(host in value for host in PRODUCTION_DB_HOSTS):
            problems.append(f"{source}{name} points at the production database host")
    return problems


def unsafe_environment(environ=None, dotenv_path=DOTENV):
    """Every reason not to run, as human-readable lines (names only)."""
    problems = _problems_in("", dict(os.environ if environ is None else environ))
    if dotenv_path is not None and Path(dotenv_path).exists():
        from dotenv import dotenv_values
        problems += _problems_in(".env: ", dotenv_values(dotenv_path))
    return problems


def refusal_message(problems):
    return ("Browser tests refused to start - this environment could reach real services:\n"
            + "\n".join(f"  - {p}" for p in problems)
            + "\nRemove these variables (or the .env entries) and run again. Nothing was started.")
