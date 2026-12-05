"""Read-only checks before a recording. Prints no secrets and changes nothing.

    uv run python scripts/preflight.py

Says which payment line is true for the current .env, whether the database has
the simulated history the stats card needs, and whether a phone topic is set.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402

from core import db as D  # noqa: E402


def _val(env: dict, key: str) -> str:
    return (env.get(key) or "").strip().strip('"').strip("'")


def payment_mode(secret: str, publishable: str) -> tuple[str, str]:
    """(status, sentence). status is ok, warn, or fail."""
    live = secret.startswith("sk_live_") or publishable.startswith("pk_live_")
    if live:
        return "fail", (
            "A live Stripe key is set. Remove it. TableFlow refuses sk_live_ keys, "
            "and a recording must never use one."
        )
    if not secret and not publishable:
        return "ok", (
            "No Stripe keys. On camera, Pay records a built-in test payment. "
            "Say: each guest pays their own share as a built-in test payment; "
            "no Stripe checkout and no real money. Do not say Agent Payment Protocol."
        )
    if secret.startswith("sk_test_") and publishable.startswith("pk_test_"):
        return "ok", (
            "Both Stripe test keys are set. On camera, Pay uses the Agent Payment Protocol "
            "on a Stripe test checkout. Say that, and that no real money moves. "
            "Test card 4242 4242 4242 4242."
        )
    if secret.startswith("sk_test_") and not publishable:
        return "warn", (
            "Only the secret test key is set. Pay returns a Stripe-hosted test link as text "
            "and does not open the payment sheet. Add the matching pk_test_ key for the sheet, "
            "or leave both empty for the built-in test payment."
        )
    return "fail", "STRIPE_SECRET_KEY must be empty or start with sk_test_. Anything else is ignored or refused."


def main() -> int:
    env = dotenv_values(ROOT / ".env")
    problems: list[str] = []
    notes: list[str] = []

    for key in ("GUEST_AGENT_SEED", "STAFF_AGENT_SEED", "WATCH_AGENT_SEED"):
        if len(_val(env, key)) < 16:
            problems.append(f"{key} is missing or shorter than 16 characters.")

    status, sentence = payment_mode(_val(env, "STRIPE_SECRET_KEY"), _val(env, "STRIPE_PUBLISHABLE_KEY"))
    if status == "fail":
        problems.append(sentence)
    elif status == "warn":
        notes.append(sentence)
    else:
        notes.append(sentence)

    if _val(env, "NTFY_TOPIC"):
        notes.append("A phone topic is set. Subscribe to it in the ntfy app before the page shot. Do not show the topic name.")
    else:
        notes.append("No NTFY_TOPIC. Floor Watch still flags the console. The phone will not buzz.")

    if not _val(env, "ASI_ONE_API_KEY"):
        notes.append("No ASI_ONE_API_KEY. Free-text classification is off. Menu words, allergens and commands still work.")

    db = Path(D.DB_PATH)
    if not db.is_file():
        problems.append(f"No database at {db}. Run scripts/simulate_night.py once so stats has history, then start the agents.")
    else:
        conn = D.connect(str(db))
        try:
            tables = D.one(conn, "SELECT COUNT(*) AS c FROM tables")
            events = D.one(conn, "SELECT COUNT(*) AS c FROM events")
            n_tables = tables["c"] if tables else 0
            n_events = events["c"] if events else 0
        except Exception as e:
            problems.append(f"The database could not be read ({e}).")
            n_tables, n_events = 0, 0
        finally:
            conn.close()
        if n_tables < 1:
            problems.append("The database has no tables. Start the agents once so it is seeded.")
        elif n_events < 1:
            notes.append("The database has tables and no event history. stats will be thin until you run scripts/simulate_night.py.")
        else:
            notes.append(f"Database ready: {n_tables} tables, {n_events} events. The history behind stats is simulated.")

    print("TableFlow preflight")
    for line in notes:
        print(f"  {line}")
    if problems:
        print("Not ready:")
        for line in problems:
            print(f"  {line}")
        return 1
    print("Ready to record. Collapse both ASI:One sidebars so no account name is on screen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
