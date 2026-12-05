"""Environment, identities and the shared database connection."""

from __future__ import annotations

import os

from dotenv import load_dotenv
from uagents_core.identity import Identity

load_dotenv()

from core import db as D  # noqa: E402

GUEST_SEED = os.getenv("GUEST_AGENT_SEED", "")
STAFF_SEED = os.getenv("STAFF_AGENT_SEED", "")
WATCH_SEED = os.getenv("WATCH_AGENT_SEED", "")
for _name, _seed in (("GUEST_AGENT_SEED", GUEST_SEED), ("STAFF_AGENT_SEED", STAFF_SEED), ("WATCH_AGENT_SEED", WATCH_SEED)):
    if len(_seed) < 16:
        raise RuntimeError(f"Set {_name} in .env to a long random string (copy .env.example to .env).")

GUEST_ADDRESS = Identity.from_seed(GUEST_SEED, 0).address
STAFF_ADDRESS = Identity.from_seed(STAFF_SEED, 0).address
WATCH_ADDRESS = Identity.from_seed(WATCH_SEED, 0).address

LOCAL_ONLY = os.getenv("TABLEFLOW_LOCAL", "0") == "1"       # no mailbox: used by scripts/client_sim.py
PUSH_TO_CHAT = os.getenv("PUSH_TO_CHAT", "0") == "1"   # off by default: ASI:One may drop unprompted messages
GUEST_PORT = int(os.getenv("GUEST_PORT", "8101"))
STAFF_PORT = int(os.getenv("STAFF_PORT", "8102"))
WATCH_PORT = int(os.getenv("WATCH_PORT", "8103"))
WATCH_PERIOD = float(os.getenv("WATCH_PERIOD_SECONDS", "30"))

# Stripe (Agent Payment Protocol). Test keys only: anything but sk_test_... is ignored and
# the guest agent keeps its built-in test-mode payment. See agents/payments.py.
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_PUBLISHABLE_KEY = os.getenv("STRIPE_PUBLISHABLE_KEY", "").strip()
STRIPE_SUCCESS_URL = os.getenv("STRIPE_SUCCESS_URL", "").strip() or "https://asi1.ai"
# 1 = also send a chat line right after RequestPayment. Off by default: the official
# shipping-label example reports that ASI:One then shows the text and drops the payment sheet.
STRIPE_FOLLOWUP_TEXT = os.getenv("STRIPE_FOLLOWUP_TEXT", "0") == "1"

_conn = None


def conn():
    """One connection for the whole process (all agents share one event loop)."""
    global _conn
    if _conn is None:
        _conn = D.connect()
        D.seed(_conn)
    return _conn
