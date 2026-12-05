"""Agent Payment Protocol for the Guest Concierge (seller side), on Stripe test mode.

Flow: guest taps "Pay" -> we create a Stripe Checkout Session for exactly the
share stored in the database and send a native `RequestPayment` -> ASI:One shows
its payment sheet and answers `CommitPayment` (or `RejectPayment`) -> we ask
Stripe whether that session is really paid for the right amount, record the
share with `core.billing.pay`, answer `CompletePayment` and page the floor.

Money is deterministic: the amount always comes from the `payments` table and
is re-checked against Stripe before anything is recorded. Nothing in a chat or
protocol message can change it.

Layout: pure functions first (database + a stripe-like client + a key-value
store, no uAgents context), then thin async handlers that the agent registers.
`client` is the `stripe` module or anything with the same
`checkout.Session.create / retrieve / expire` surface (the tests pass a fake).

Metadata shape copied from fetchai/innovation-lab-examples:
`pydantic-agent/shipping-label-agent/payment.py` (create_checkout_session,
request_payment) and `stripe-horoscope-agent/stripe_payments.py`.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any

from uagents_core.contrib.protocols.payment import (
    CancelPayment,
    CommitPayment,
    CompletePayment,
    Funds,
    RejectPayment,
    RequestPayment,
)

from core import billing as B
from core import db as D
from core.floor import FloorError, guest_view

from . import guest_logic as G
from .common import MENTION_RE, Reply, badge, custom, parse_selection, text_msg, txt

TEST_SECRET_PREFIX = "sk_test_"
TEST_PUBLISHABLE_PREFIX = "pk_test_"
CURRENCY = "usd"
METHOD = "stripe"                 # what lands in payments.method
SERVICE = "tableflow_bill_share"
CHECKOUT_TTL = 30 * 60            # Stripe's minimum Checkout Session lifetime
UI_EMBEDDED = ("embedded_page", "embedded")  # current Stripe API name, then the pre-2025 name

PAY_RE = re.compile(r"(pay|pay now|pay my share|pay it)\W*")  # same phrases guest_logic sends to do_pay
PAID_RE = re.compile(r"(i\s*(have|'ve|ve)?\s*)?(paid|payed)(\s+(it|now|my share|the bill))?\W*"
                     r"|(payment\s+)?(done|complete|completed)\W*|done paying\W*")
LINK_RE = re.compile(r"(pay(ment)?|checkout|stripe)\s+(by\s+|with\s+)?link\W*|link\W*")


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------

def key_problem(secret_key: str) -> str | None:
    """Why Stripe cannot be used with this key, or None when it can."""
    if not secret_key:
        return "STRIPE_SECRET_KEY is not set"
    if not secret_key.startswith(TEST_SECRET_PREFIX):
        return "STRIPE_SECRET_KEY is not a test key (sk_test_...); live charges are refused"
    return None


def make_client(secret_key: str) -> Any | None:
    """The configured stripe module, or None (-> the agent keeps its built-in test mode)."""
    if key_problem(secret_key):
        return None
    try:
        import stripe
    except ImportError:
        return None
    stripe.api_key = secret_key
    stripe.max_network_retries = 1
    return stripe


def usable_publishable_key(key: str) -> str:
    """Only a test publishable key is ever sent to the client."""
    return key if key.startswith(TEST_PUBLISHABLE_PREFIX) else ""


# ---------------------------------------------------------------------------
# reading the guest's message
# ---------------------------------------------------------------------------

def _plain(text: str) -> str:
    return MENTION_RE.sub("", text or "").strip()


def is_pay_intent(text: str) -> bool:
    """The Pay button (action tf_pay, as JSON or as planner prose) or a typed 'pay'."""
    t = _plain(text)
    sel = parse_selection(t)
    if sel:
        return sel.get("action") == "tf_pay"
    return bool(PAY_RE.fullmatch(t.lower()))


def is_paid_claim(text: str) -> bool:
    t = _plain(text)
    return not parse_selection(t) and bool(PAID_RE.fullmatch(t.lower()))


def is_link_request(text: str) -> bool:
    t = _plain(text)
    return not parse_selection(t) and bool(LINK_RE.fullmatch(t.lower()))


# ---------------------------------------------------------------------------
# pending-payment state (ctx.storage or any object with get/set/remove)
# ---------------------------------------------------------------------------

def pending_key(sender: str) -> str:
    return f"tfpay:pending:{sender}"


def done_key(txn_id: str) -> str:
    return f"tfpay:done:{txn_id}"


def load_pending(store, sender: str, now: float | None = None) -> dict | None:
    """The guest's open Stripe session, or None. Expired records are dropped."""
    now = now if now is not None else time.time()
    p = store.get(pending_key(sender))
    if not isinstance(p, dict):
        return None
    if now >= float(p.get("expires", 0)):
        store.remove(pending_key(sender))
        return None
    return p


def clear_pending(store, sender: str) -> None:
    store.remove(pending_key(sender))


# ---------------------------------------------------------------------------
# step 1: what does this guest owe?  (database only)
# ---------------------------------------------------------------------------

def quote(conn, sender: str) -> dict | None:
    """The caller's own unpaid share, or None when there is nothing to charge
    (not seated, no bill yet, already paid, zero amount)."""
    share = B.my_share(conn, sender)
    if not share or share["status"] != "due" or int(share["amount_cents"]) <= 0:
        return None
    view = guest_view(conn, sender)
    if not view:
        return None
    return {"party_id": share["party_id"], "guest_id": share["guest_id"], "amount_cents": int(share["amount_cents"]),
            "table_id": share["table_id"], "guest_name": view["guest"]["name"] or "Guest",
            "restaurant": D.get_meta(conn, "restaurant", {}).get("name", "the restaurant")}


# ---------------------------------------------------------------------------
# step 2: Stripe  (network only; run in a thread from the agent)
# ---------------------------------------------------------------------------

def create_checkout(client, q: dict, sender: str, *, publishable_key: str = "", chat_session: str = "",
                    success_url: str = "https://asi1.ai", hosted: bool = False, now: float | None = None) -> dict:
    """Create one Checkout Session for exactly q['amount_cents'].

    Embedded (default) is what ASI:One's native payment sheet mounts from
    client_secret + publishable_key. Hosted gives a plain URL for clients that
    do not render the sheet. Returns the dict that goes into
    RequestPayment.metadata['stripe'] (all values strings), plus 'url' when hosted.
    """
    now = now if now is not None else time.time()
    common = dict(
        allowed_payment_method_types=["card"],
        mode="payment",
        expires_at=int(now) + CHECKOUT_TTL + 60,  # Stripe rejects anything under 30 minutes
        line_items=[{
            "price_data": {
                "currency": CURRENCY,
                "product_data": {"name": f"{q['restaurant']} - table {q['table_id']} - {q['guest_name']}'s share"},
                "unit_amount": q["amount_cents"],
            },
            "quantity": 1,
        }],
        metadata={"user_address": sender, "session_id": chat_session, "service": SERVICE,
                  "party_id": q["party_id"], "guest_id": q["guest_id"], "table_id": q["table_id"]},
    )
    base = success_url.rstrip("/")
    if hosted:
        session = client.checkout.Session.create(success_url=f"{base}?paid=1", **common)
        ui_mode = "hosted"
    else:
        return_url = f"{base}?session_id={{CHECKOUT_SESSION_ID}}&chat_session_id={chat_session}&user={sender}"
        session, ui_mode, err = None, "", None
        for ui_mode in UI_EMBEDDED:
            try:
                session = client.checkout.Session.create(ui_mode=ui_mode, redirect_on_completion="if_required",
                                                         return_url=return_url, **common)
                break
            except Exception as e:  # an account pinned to an older API version only knows "embedded"
                err = e
                if "ui_mode" not in str(e):
                    raise
        if session is None:
            raise err
    out = {
        "client_secret": str(getattr(session, "client_secret", "") or ""),
        "id": str(session.id),
        "checkout_session_id": str(session.id),
        "publishable_key": publishable_key,
        "currency": CURRENCY,
        "amount_cents": str(q["amount_cents"]),
        "ui_mode": ui_mode,
    }
    if hosted:
        out["url"] = str(getattr(session, "url", "") or "")
    return out


def fetch_session(client, session_id: str) -> dict | None:
    """What Stripe says about a session, or None if it cannot be read."""
    if not session_id:
        return None
    try:
        s = client.checkout.Session.retrieve(session_id)
    except Exception:
        return None
    meta = getattr(s, "metadata", None) or {}
    try:
        meta = dict(meta)
    except Exception:
        meta = {k: meta[k] for k in ("user_address", "guest_id", "party_id") if k in meta}
    return {"id": str(getattr(s, "id", session_id)), "payment_status": getattr(s, "payment_status", None),
            "amount_total": getattr(s, "amount_total", None), "currency": str(getattr(s, "currency", "") or "").lower(),
            "metadata": meta}


def expire_session(client, session_id: str) -> None:
    """Best effort: close a checkout nobody should complete any more."""
    try:
        client.checkout.Session.expire(session_id)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# step 3: remember it and build the protocol message  (no I/O besides the store)
# ---------------------------------------------------------------------------

def remember(store, sender: str, q: dict, checkout: dict, now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    pending = {"session_id": checkout["checkout_session_id"], "party_id": q["party_id"], "guest_id": q["guest_id"],
               "amount_cents": q["amount_cents"], "table_id": q["table_id"], "guest_name": q["guest_name"],
               "restaurant": q["restaurant"], "created": now, "expires": now + CHECKOUT_TTL,
               "hosted": checkout.get("ui_mode") == "hosted", "url": checkout.get("url", ""),
               "checkout": {k: v for k, v in checkout.items() if k != "url"}}
    store.set(pending_key(sender), pending)
    return pending


def build_request(pending: dict, recipient: str, reference: str = "", now: float | None = None) -> RequestPayment:
    """The native payment request. Same fields and metadata shape as the official
    shipping-label example; the amount is the stored share, formatted as dollars."""
    now = now if now is not None else time.time()
    amount = f"{pending['amount_cents'] / 100:.2f}"
    return RequestPayment(
        accepted_funds=[Funds(currency="USD", amount=amount, payment_method="stripe")],
        recipient=recipient,
        deadline_seconds=max(60, int(pending["expires"] - now)),
        reference=reference or pending["session_id"],
        description=f"{pending['restaurant']}: {pending['guest_name']}'s share for table {pending['table_id']}, ${amount}",
        metadata={"stripe": dict(pending["checkout"]), "service": SERVICE},
    )


def start_payment(conn, store, client, sender: str, *, publishable_key: str = "", chat_session: str = "",
                  success_url: str = "https://asi1.ai", hosted: bool = False, now: float | None = None) -> dict | None:
    """Steps 1-3 in one synchronous call. Returns the pending record, or None
    when the caller should fall back to the built-in test-mode payment
    (no Stripe client, nothing due, or Stripe refused to create the session)."""
    if client is None:
        return None
    q = quote(conn, sender)
    if not q:
        return None
    old = load_pending(store, sender, now)
    if old and reusable(old, q, hosted):
        return old
    try:
        checkout = create_checkout(client, q, sender, publishable_key=publishable_key, chat_session=chat_session,
                                   success_url=success_url, hosted=hosted, now=now)
    except Exception:
        return None
    if old:
        expire_session(client, old["session_id"])
    return remember(store, sender, q, checkout, now)


def reusable(pending: dict, q: dict, hosted: bool) -> bool:
    """A second tap on Pay re-sends the same checkout instead of opening another one."""
    return (pending["guest_id"] == q["guest_id"] and pending["party_id"] == q["party_id"]
            and pending["amount_cents"] == q["amount_cents"] and bool(pending.get("hosted")) == hosted)


# ---------------------------------------------------------------------------
# step 4: verify and settle  (shared by CommitPayment and the typed "paid")
# ---------------------------------------------------------------------------

@dataclass
class Outcome:
    status: str            # settled | already | unpaid | refused
    message: str = ""      # for the guest
    reason: str = ""       # short, for CancelPayment / logs
    session_id: str = ""
    amount_cents: int = 0
    closed: bool = False
    table_id: str = ""
    events: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("settled", "already")


RETRY = "Tap Pay to try again, or pay at the counter."
SEE_STAFF = "Please show this to a team member so they can sort it out."


def settle(conn, store, sender: str, pending: dict | None, session: dict | None, txn_id: str | None = None,
           now: float | None = None) -> Outcome:
    """Record the share as paid if, and only if, Stripe confirms this guest's own
    session is paid for exactly the amount still due. Safe to call repeatedly."""
    for key in filter(None, (txn_id, pending and pending["session_id"])):
        done = store.get(done_key(key))
        if isinstance(done, dict):
            if done.get("sender") == sender:
                return Outcome("already", "That payment is already recorded. Thank you!", "already recorded",
                               session_id=done.get("session_id", key), amount_cents=int(done.get("amount_cents", 0)),
                               table_id=done.get("table_id", ""))
            return Outcome("refused", "That payment belongs to another guest.", "payment belongs to another guest")
    if not pending:
        return Outcome("refused", "There is no card payment in progress for you. " + RETRY, "no payment in progress")
    sid = pending["session_id"]
    if session is None:
        return Outcome("unpaid", "We couldn't reach Stripe to confirm the payment. Say 'paid' in a moment to check "
                       "again, or pay at the counter.", "could not verify with Stripe", session_id=sid)
    meta = session.get("metadata") or {}
    if session.get("id") != sid or meta.get("user_address") != sender or meta.get("guest_id") != pending["guest_id"]:
        return Outcome("refused", "That payment was started by someone else, so it can't be applied to your share.",
                       "checkout session was not created for this guest", session_id=sid)
    if session.get("payment_status") != "paid":
        return Outcome("unpaid", "Stripe hasn't confirmed that payment, so your share is still due. Finish the checkout "
                       "and say 'paid', tap Pay to start again, or pay at the counter.",
                       "Stripe has not confirmed the payment", session_id=sid)

    # Stripe has the money. From here a refusal means a human has to look at it.
    amount = session.get("amount_total")
    share = B.my_share(conn, sender)
    if not share or share["guest_id"] != pending["guest_id"] or share["party_id"] != pending["party_id"]:
        clear_pending(store, sender)
        return Outcome("refused", f"Stripe took {B.fmt(int(amount or 0))} but your table's bill is no longer open. " + SEE_STAFF,
                       "no open share for this guest", session_id=sid)
    if share["status"] == "paid":
        clear_pending(store, sender)
        return Outcome("refused", f"Your share was already settled another way, and Stripe also took {B.fmt(int(amount or 0))}. "
                       + SEE_STAFF, "share already settled", session_id=sid)
    due = int(share["amount_cents"])
    if amount != due or pending["amount_cents"] != due or session.get("currency") != CURRENCY:
        clear_pending(store, sender)
        return Outcome("refused", f"The amount paid ({B.fmt(int(amount or 0))}) doesn't match your share ({B.fmt(due)}), "
                       "probably because the split changed. " + SEE_STAFF, "amount does not match the share due",
                       session_id=sid)
    name = (guest_view(conn, sender) or {"guest": {"name": pending.get("guest_name")}})["guest"]["name"] or "Guest"
    try:
        res = B.pay(conn, share["party_id"], share["guest_id"], METHOD, "guest", now)
    except FloorError as e:
        return Outcome("refused", f"{e} " + SEE_STAFF, "could not record the payment", session_id=sid)
    tid = res["table_id"] or pending.get("table_id", "")
    record = {"sender": sender, "session_id": sid, "amount_cents": res["amount_cents"], "table_id": tid,
              "at": now if now is not None else time.time()}
    store.set(done_key(sid), record)
    if txn_id and txn_id != sid:
        store.set(done_key(txn_id), record)
    clear_pending(store, sender)
    if res["closed"]:  # same events guest_logic.do_pay raises
        events = [{"kind": "table_paid", "table_id": tid, "urgent": False,
                   "message": f"{tid} is fully paid and needs clearing for the next party"}]
        sess = D.get_session(conn, G.AGENT, sender)
        sess["cart"] = []
        D.set_session(conn, G.AGENT, sender, sess)
    else:
        events = [{"kind": "payment", "table_id": tid,
                   "message": f"{tid}: {name} paid {B.fmt(res['amount_cents'])}, {res['remaining_payers']} share(s) still due"}]
    return Outcome("settled", f"Payment of {B.fmt(res['amount_cents'])} received by card (Stripe test mode).",
                   session_id=sid, amount_cents=res["amount_cents"], closed=res["closed"], table_id=tid, events=events)


def verify_and_settle(conn, store, client, sender: str, txn_id: str | None = None, now: float | None = None) -> Outcome:
    """Look up the guest's pending session, ask Stripe, settle. Synchronous."""
    pending = load_pending(store, sender, now)
    session = fetch_session(client, pending["session_id"]) if (pending and client is not None) else None
    return settle(conn, store, sender, pending, session, txn_id, now)


def paid_reply(conn, sender: str, out: Outcome) -> tuple[Reply, list[dict]]:
    """The card a guest sees after a settled payment, plus any extra floor events."""
    if out.closed:
        name = D.get_meta(conn, "restaurant", {}).get("name", "the restaurant")
        text = f"{out.message} The table is fully paid. Thank you for dining at {name}!"
        return Reply(text, "custom", custom("Thank you!", [badge("Table fully paid", "success"), txt(text)])), []
    reply, events = G.handle(conn, sender, '{"action":"tf_bill"}')  # the share card, now showing "paid"
    reply.text = f"{out.message} {reply.text}"
    return reply, events


def pending_hint(conn, store, sender: str, now: float | None = None) -> str | None:
    """One line added to ordinary replies while a card payment is open, so a
    guest whose client did not show the payment sheet is never stuck."""
    p = load_pending(store, sender, now)
    if not p:
        return None
    q = quote(conn, sender)
    if not q or q["amount_cents"] != p["amount_cents"]:  # settled another way, or the split changed
        return None
    where = f"Pay here: {p['url']} ." if p.get("url") else "If no payment sheet appeared, say 'pay link' for a checkout link."
    return f"A card payment of {B.fmt(p['amount_cents'])} is waiting. {where} Say 'paid' when you're done."


# ---------------------------------------------------------------------------
# thin async handlers (ctx is a uagents Context; conn the shared connection)
# ---------------------------------------------------------------------------

async def _deliver(ctx, sender: str, conn, out: Outcome, forward) -> None:
    """After verification: tell the guest, and page the floor when money landed."""
    if out.status == "settled":
        reply, extra = paid_reply(conn, sender, out)
        await ctx.send(sender, reply.message())
        await forward(ctx, out.events + extra)
    else:
        await ctx.send(sender, text_msg(out.message))


async def _verify(ctx, sender: str, conn, client, txn_id: str | None) -> Outcome:
    pending = load_pending(ctx.storage, sender)
    session = None
    if pending and client is not None and not ctx.storage.get(done_key(pending["session_id"])):
        session = await asyncio.to_thread(fetch_session, client, pending["session_id"])
    return settle(conn, ctx.storage, sender, pending, session, txn_id)


async def on_chat_text(ctx, sender: str, text: str, conn, client, forward, *, publishable_key: str = "",
                       success_url: str = "https://asi1.ai", followup_text: bool = False) -> bool:
    """Called before guest_logic. Returns True when the message was a payment
    step and has been fully answered; False to let guest_logic handle it
    (which, for 'pay', means the built-in test-mode payment)."""
    if client is None:
        return False
    store = ctx.storage
    pay, claim, link = is_pay_intent(text), is_paid_claim(text), is_link_request(text)
    if not (pay or claim or link):
        return False
    pending = load_pending(store, sender)

    if claim or (link and pending):
        if not pending:
            return False
        out = await _verify(ctx, sender, conn, client, None)
        if claim or out.status != "unpaid":
            await _deliver(ctx, sender, conn, out, forward)
            return True
        # asked for a link and the embedded checkout is still unpaid: fall through and replace it

    q = quote(conn, sender)
    if not q:
        return False  # nothing due: guest_logic shows the bill or the paid card
    hosted = link or not publishable_key
    if pending and reusable(pending, q, hosted):
        fresh = pending
    else:
        try:
            checkout = await asyncio.to_thread(
                create_checkout, client, q, sender, publishable_key=publishable_key, chat_session=str(ctx.session),
                success_url=success_url, hosted=hosted)
        except Exception as e:
            ctx.logger.warning(f"[payment] Stripe session failed ({type(e).__name__}: {e})")
            if pay:
                ctx.logger.warning("[payment] falling back to built-in test-mode payment")
                return False
            await ctx.send(sender, text_msg("We couldn't create a checkout link just now. " + RETRY))
            return True
        if pending:
            await asyncio.to_thread(expire_session, client, pending["session_id"])
        fresh = remember(store, sender, q, checkout)

    amount = B.fmt(fresh["amount_cents"])
    if fresh["hosted"]:
        await ctx.send(sender, text_msg(
            f"Pay your share of {amount} securely with Stripe (test mode, card 4242 4242 4242 4242): {fresh['url']}\n\n"
            "When you're done, come back here and say 'paid'."))
    else:
        # The request goes out first and, by default, alone: the official shipping-label
        # example reports that text sent in the same turn makes ASI:One drop the payment sheet.
        await ctx.send(sender, build_request(fresh, str(ctx.agent.address), str(ctx.session)))
        if followup_text:
            await ctx.send(sender, text_msg(
                f"Your share is {amount}. Complete the Stripe checkout above (test card 4242 4242 4242 4242). "
                "If no payment sheet appeared, say 'pay link'; say 'paid' when you're done."))
    ctx.logger.info(f"[payment] requested {amount} from {sender[:14]}... session={fresh['session_id']} hosted={fresh['hosted']}")
    return True


async def on_commit(ctx, sender: str, msg: CommitPayment, conn, client, forward) -> None:
    txn = msg.transaction_id or ""
    if client is None:
        out = Outcome("refused", "Card payments are not switched on here. " + RETRY, "card payments are not configured")
    elif (msg.funds.payment_method or "").lower() != "stripe":
        out = Outcome("refused", "Only Stripe card payments are accepted. " + RETRY, "unsupported payment method")
    else:
        out = await _verify(ctx, sender, conn, client, txn or None)
    ctx.logger.info(f"[payment] commit from {sender[:14]}... txn={txn} -> {out.status} {out.reason}")
    if out.ok:
        await ctx.send(sender, CompletePayment(transaction_id=txn or out.session_id))
        if out.status == "settled":
            await _deliver(ctx, sender, conn, out, forward)
        return
    await ctx.send(sender, CancelPayment(transaction_id=txn or out.session_id or None, reason=out.reason))
    await ctx.send(sender, text_msg(out.message))


async def on_reject(ctx, sender: str, msg: RejectPayment, conn, client) -> None:
    """The guest declined in the payment sheet: nothing is recorded, the share stays due."""
    pending = load_pending(ctx.storage, sender)
    if pending:
        clear_pending(ctx.storage, sender)
        if client is not None:
            await asyncio.to_thread(expire_session, client, pending["session_id"])
    ctx.logger.info(f"[payment] rejected by {sender[:14]}...: {msg.reason}")
    await ctx.send(sender, text_msg("No problem, nothing was charged and your share is still due. "
                                    "Tap Pay when you're ready, or pay at the counter."))
