"""Agent Payment Protocol on Stripe test mode, with Stripe mocked (no network)."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from uagents_core.contrib.protocols.chat import ChatMessage
from uagents_core.contrib.protocols.payment import (
    CancelPayment,
    CommitPayment,
    CompletePayment,
    Funds,
    RejectPayment,
    RequestPayment,
)

from agents import guest_logic as G
from agents import payments as P
from core import billing as B
from core import db as D
from core import floor as F
from core import orders as O

T0 = 1_800_000_000.0
PK = "pk_test_abc"


class FakeStripe:
    """The slice of the stripe module that payments.py uses."""

    def __init__(self, legacy_ui_mode=False):
        self.sessions, self.created, self.expired, self.fail_create = {}, [], [], False
        self.legacy = legacy_ui_mode
        self.checkout = SimpleNamespace(Session=SimpleNamespace(
            create=self._create, retrieve=self._retrieve, expire=self._expire))

    def _create(self, **kw):
        if self.fail_create:
            raise RuntimeError("stripe is down")
        if self.legacy and kw.get("ui_mode") == "embedded_page":
            raise ValueError("Invalid ui_mode: must be one of hosted, embedded, or custom")
        sid = f"cs_test_{len(self.sessions) + 1}"
        hosted = "ui_mode" not in kw
        s = SimpleNamespace(id=sid, client_secret=None if hosted else f"{sid}_secret",
                            url=f"https://checkout.stripe.test/{sid}" if hosted else None,
                            payment_status="unpaid", currency="usd", metadata=dict(kw["metadata"]),
                            amount_total=sum(li["price_data"]["unit_amount"] * li["quantity"] for li in kw["line_items"]))
        self.sessions[sid] = s
        self.created.append(kw)
        return s

    def _retrieve(self, sid):
        return self.sessions[sid]  # KeyError for an unknown id, like Stripe's error

    def _expire(self, sid):
        self.expired.append(sid)

    def mark_paid(self, sid):
        self.sessions[sid].payment_status = "paid"


class Store(dict):
    def set(self, k, v):
        self[k] = v

    def remove(self, k):
        self.pop(k, None)


class Ctx:
    def __init__(self):
        self.storage, self.sent, self.session = Store(), [], "chat-session-1"
        self.agent = SimpleNamespace(address="agent1seller")
        self.logger = logging.getLogger("test-payments")

    async def send(self, to, msg):
        self.sent.append((to, msg))

    def of(self, kind):
        return [m for _, m in self.sent if isinstance(m, kind)]

    def text(self):
        return " ".join(c.text for m in self.of(ChatMessage) for c in m.content if getattr(c, "text", None))


@pytest.fixture
def conn():
    """Ann and Bob at T5 with an open bill, split by item, both shares due."""
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    pid = F.create_party(c, "Rivera", 2, "walkin", T0)
    F.assign_table(c, pid, "T5", now=T0)
    code = F.table(c, "T5")["join_code"]
    F.join_by_code(c, code, "ann", "Ann", T0 + 1)
    F.join_by_code(c, code, "bob", "Bob", T0 + 2)
    O.place_order(c, "ann", [{"item_id": "m_tacos", "qty": 1}], T0 + 10)
    O.place_order(c, "bob", [{"item_id": "m_burger", "qty": 1}], T0 + 11)
    B.open_bill(c, "ann", "by_item", 20.0, now=T0 + 100)
    return c


def run(coro):
    return asyncio.run(coro)


async def no_forward(ctx, events):
    ctx.forwarded = getattr(ctx, "forwarded", []) + list(events)


def chat(ctx, conn, stripe, sender, text, **kw):
    kw.setdefault("publishable_key", PK)
    return run(P.on_chat_text(ctx, sender, text, conn, stripe, no_forward, **kw))


def commit(ctx, conn, stripe, sender, txn, method="stripe", amount="1.00"):
    msg = CommitPayment(funds=Funds(amount=amount, currency="USD", payment_method=method),
                        recipient="agent1seller", transaction_id=txn)
    run(P.on_commit(ctx, sender, msg, conn, stripe, no_forward))


def status(conn, addr):
    return D.one(conn, "SELECT p.status, p.method FROM payments p JOIN guests g ON g.id=p.guest_id WHERE g.addr=?", addr)


# ---- intent detection ------------------------------------------------------

def test_intents():
    assert P.is_pay_intent('{"action":"tf_pay"}') and P.is_pay_intent("@agent1qxyz pay")
    assert P.is_pay_intent("The user selected tf_pay on the card.") and P.is_pay_intent("Pay my share!")
    assert not P.is_pay_intent("can we pay separately?") and not P.is_pay_intent('{"action":"tf_bill"}')
    assert P.is_paid_claim("paid") and P.is_paid_claim("I have paid.") and P.is_paid_claim("i've paid")
    assert not P.is_paid_claim("who has paid so far?") and not P.is_paid_claim("pay")
    assert P.is_link_request("pay link") and not P.is_link_request("menu")


def test_live_key_is_refused():
    assert P.make_client("") is None
    assert P.make_client("sk_live_abc") is None and "live" in P.key_problem("sk_live_abc")
    assert P.usable_publishable_key("pk_live_abc") == "" and P.usable_publishable_key(PK) == PK


# ---- request ---------------------------------------------------------------

def test_request_payment_uses_the_database_share(conn):
    ctx, stripe = Ctx(), FakeStripe()
    share = B.my_share(conn, "ann")["amount_cents"]
    assert chat(ctx, conn, stripe, "ann", '{"action":"tf_pay","amount":"1"}') is True
    (to, req), = ctx.sent  # the native request goes out alone, before anything else
    assert to == "ann" and isinstance(req, RequestPayment)
    assert req.accepted_funds == [Funds(amount=f"{share / 100:.2f}", currency="USD", payment_method="stripe")]
    assert req.recipient == "agent1seller" and req.reference == "chat-session-1" and req.deadline_seconds > 60
    assert req.metadata == {"service": "tableflow_bill_share", "stripe": {
        "client_secret": "cs_test_1_secret", "id": "cs_test_1", "checkout_session_id": "cs_test_1",
        "publishable_key": PK, "currency": "usd", "amount_cents": str(share), "ui_mode": "embedded_page"}}
    kw = stripe.created[0]
    assert kw["ui_mode"] == "embedded_page" and kw["redirect_on_completion"] == "if_required" and kw["mode"] == "payment"
    assert kw["line_items"][0]["price_data"]["unit_amount"] == share and kw["metadata"]["user_address"] == "ann"
    assert status(conn, "ann")["status"] == "due"  # nothing is recorded until Stripe confirms
    pend = P.load_pending(ctx.storage, "ann")
    assert pend["session_id"] == "cs_test_1" and pend["amount_cents"] == share and pend["created"]
    # a second tap re-sends the same checkout; it does not open another one
    chat(ctx, conn, stripe, "ann", "pay")
    assert len(stripe.sessions) == 1 and len(ctx.of(RequestPayment)) == 2
    # the pending record expires
    assert P.load_pending(ctx.storage, "ann", now=pend["expires"] + 1) is None and not ctx.storage


def test_older_stripe_api_falls_back_to_embedded(conn):
    ctx, stripe = Ctx(), FakeStripe(legacy_ui_mode=True)
    chat(ctx, conn, stripe, "ann", "pay")
    assert ctx.of(RequestPayment)[0].metadata["stripe"]["ui_mode"] == "embedded"


def test_followup_text_is_optional(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay", followup_text=True)
    assert isinstance(ctx.sent[0][1], RequestPayment) and isinstance(ctx.sent[1][1], ChatMessage)


# ---- commit ----------------------------------------------------------------

def test_happy_path_settles_once_and_repeat_commit_is_idempotent(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    stripe.mark_paid("cs_test_1")
    commit(ctx, conn, stripe, "ann", "cs_test_1")
    assert [m.transaction_id for m in ctx.of(CompletePayment)] == ["cs_test_1"] and not ctx.of(CancelPayment)
    assert dict(status(conn, "ann")) == {"status": "paid", "method": "stripe"}
    assert status(conn, "bob")["status"] == "due" and F.table(conn, "T5")["status"] == "check_requested"
    assert "Payment of" in ctx.text() and "paid" in ctx.text().lower()
    (ev,) = ctx.forwarded
    assert ev["kind"] == "payment" and ev["table_id"] == "T5" and "Ann paid" in ev["message"] and "1 share(s) still due" in ev["message"]
    assert P.load_pending(ctx.storage, "ann") is None
    before = D.rows(conn, "SELECT guest_id, status, paid_at FROM payments ORDER BY guest_id")

    n = len(ctx.sent)
    commit(ctx, conn, stripe, "ann", "cs_test_1")  # the UI retries
    assert len(ctx.sent) == n + 1 and isinstance(ctx.sent[-1][1], CompletePayment)
    assert len(ctx.forwarded) == 1
    assert D.rows(conn, "SELECT guest_id, status, paid_at FROM payments ORDER BY guest_id") == before


def test_commit_from_a_different_sender_is_refused(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    stripe.mark_paid("cs_test_1")
    commit(ctx, conn, stripe, "bob", "cs_test_1")  # bob claims ann's paid session
    assert ctx.of(CancelPayment) and not ctx.of(CompletePayment)
    assert status(conn, "bob")["status"] == "due" and status(conn, "ann")["status"] == "due"
    # even with a checkout of his own open, ann's session id pays nothing for bob
    chat(ctx, conn, stripe, "bob", "pay")
    commit(ctx, conn, stripe, "bob", "cs_test_1")
    assert status(conn, "bob")["status"] == "due" and not ctx.of(CompletePayment)
    # and a stored record pointing at someone else's session is rejected on Stripe's metadata
    out = P.settle(conn, ctx.storage, "bob", {**P.load_pending(ctx.storage, "bob"), "session_id": "cs_test_1"},
                   P.fetch_session(stripe, "cs_test_1"), "cs_test_1")
    assert out.status == "refused" and status(conn, "bob")["status"] == "due"
    # after ann's payment is recorded, bob replaying her transaction id still gets nothing
    commit(ctx, conn, stripe, "ann", "cs_test_1")
    assert status(conn, "ann")["status"] == "paid"
    commit(ctx, conn, stripe, "bob", "cs_test_1")
    assert status(conn, "bob")["status"] == "due" and len(ctx.of(CompletePayment)) == 1


def test_unpaid_session_cancels_and_leaves_the_share_due(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    commit(ctx, conn, stripe, "ann", "cs_test_1")  # UI commits before Stripe has the money
    (cancel,) = ctx.of(CancelPayment)
    assert cancel.transaction_id == "cs_test_1" and "not confirmed" in cancel.reason
    assert "counter" in ctx.text() and status(conn, "ann")["status"] == "due" and not ctx.of(CompletePayment)
    assert not getattr(ctx, "forwarded", [])
    stripe.mark_paid("cs_test_1")  # the guest finishes the checkout and the UI commits again
    commit(ctx, conn, stripe, "ann", "cs_test_1")
    assert status(conn, "ann")["status"] == "paid" and len(ctx.of(CompletePayment)) == 1


def test_amount_mismatch_is_refused(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    old = B.my_share(conn, "ann")["amount_cents"]
    B.open_bill(conn, "bob", "even", 0.0, now=T0 + 200)  # the table re-splits while ann's checkout is open
    assert B.my_share(conn, "ann")["amount_cents"] != old
    stripe.mark_paid("cs_test_1")
    commit(ctx, conn, stripe, "ann", "cs_test_1")
    assert "amount" in ctx.of(CancelPayment)[0].reason and not ctx.of(CompletePayment)
    assert status(conn, "ann")["status"] == "due" and "team member" in ctx.text()
    # Stripe reporting a different total than we asked for is refused too
    ctx2, stripe2 = Ctx(), FakeStripe()
    chat(ctx2, conn, stripe2, "bob", "pay")
    stripe2.sessions["cs_test_1"].amount_total -= 1
    stripe2.mark_paid("cs_test_1")
    commit(ctx2, conn, stripe2, "bob", "cs_test_1")
    assert ctx2.of(CancelPayment) and status(conn, "bob")["status"] == "due"


def test_wrong_method_and_unknown_commit_are_refused(conn):
    ctx, stripe = Ctx(), FakeStripe()
    commit(ctx, conn, stripe, "ann", "cs_whatever")  # no request was ever made
    chat(ctx, conn, stripe, "ann", "pay")
    stripe.mark_paid("cs_test_1")
    commit(ctx, conn, stripe, "ann", "cs_test_1", method="fet_direct")
    assert len(ctx.of(CancelPayment)) == 2 and status(conn, "ann")["status"] == "due"


def test_last_payer_closes_the_table(conn):
    ctx, stripe = Ctx(), FakeStripe()
    for who, sid in (("ann", "cs_test_1"), ("bob", "cs_test_2")):
        chat(ctx, conn, stripe, who, '{"action":"tf_pay"}')
        stripe.mark_paid(sid)
        commit(ctx, conn, stripe, who, sid)
    assert len(ctx.of(CompletePayment)) == 2
    assert F.table(conn, "T5")["status"] == "dirty"
    assert [e["kind"] for e in ctx.forwarded] == ["payment", "table_paid"]
    assert ctx.forwarded[-1] == {"kind": "table_paid", "table_id": "T5", "urgent": False,
                                 "message": "T5 is fully paid and needs clearing for the next party"}
    assert "fully paid" in ctx.text() and "Thank you" in ctx.text()
    assert D.rows(conn, "SELECT DISTINCT method FROM payments") == [{"method": "stripe"}]
    commit(ctx, conn, stripe, "bob", "cs_test_2")  # late duplicate after the table closed
    assert len(ctx.of(CompletePayment)) == 3 and not ctx.of(CancelPayment)


# ---- reject, fallbacks, the typed "paid" path ---------------------------------

def test_reject_leaves_the_share_due(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    run(P.on_reject(ctx, "ann", RejectPayment(reason="user cancelled"), conn, stripe))
    assert status(conn, "ann")["status"] == "due" and "still due" in ctx.text()
    assert stripe.expired == ["cs_test_1"] and P.load_pending(ctx.storage, "ann") is None
    commit(ctx, conn, stripe, "ann", "cs_test_1")  # a commit after a reject pays nothing
    assert ctx.of(CancelPayment) and status(conn, "ann")["status"] == "due"


def test_no_key_falls_back_to_test_mode(conn):
    ctx = Ctx()
    assert chat(ctx, conn, None, "ann", '{"action":"tf_pay"}') is False and not ctx.sent
    assert P.start_payment(conn, ctx.storage, None, "ann") is None
    reply, events = G.handle(conn, "ann", '{"action":"tf_pay"}', T0 + 300)  # what on_chat does next
    assert status(conn, "ann")["status"] == "paid" and "test mode" in status(conn, "ann")["method"]
    assert events[0]["kind"] == "payment"
    commit(ctx, conn, None, "bob", "cs_x")  # a stray commit with Stripe off is cancelled, not an error
    assert ctx.of(CancelPayment) and status(conn, "bob")["status"] == "due"


def test_stripe_failure_falls_back(conn):
    ctx, stripe = Ctx(), FakeStripe()
    stripe.fail_create = True
    assert chat(ctx, conn, stripe, "ann", "pay") is False and not ctx.sent and not ctx.storage
    assert P.start_payment(conn, ctx.storage, stripe, "ann") is None


def test_nothing_due_is_left_to_guest_logic(conn):
    ctx, stripe = Ctx(), FakeStripe()
    assert chat(ctx, conn, stripe, "stranger", "pay") is False       # not at a table
    assert chat(ctx, conn, stripe, "ann", "what's on the menu") is False
    assert chat(ctx, conn, stripe, "ann", "paid") is False           # no checkout open
    B.pay(conn, B.my_share(conn, "ann")["party_id"], B.my_share(conn, "ann")["guest_id"], "counter", "staff", T0 + 300)
    assert chat(ctx, conn, stripe, "ann", "pay") is False and not stripe.sessions and not ctx.sent


def test_pay_link_and_typed_paid(conn):
    ctx, stripe = Ctx(), FakeStripe()
    chat(ctx, conn, stripe, "ann", "pay")
    assert "pay link" in P.pending_hint(conn, ctx.storage, "ann")
    assert chat(ctx, conn, stripe, "ann", "pay link") is True  # the sheet did not render: ask for a URL
    assert stripe.expired == ["cs_test_1"] and "https://checkout.stripe.test/cs_test_2" in ctx.text()
    assert "ui_mode" not in stripe.created[1] and stripe.created[1]["success_url"]
    assert "cs_test_2" in P.pending_hint(conn, ctx.storage, "ann")
    assert chat(ctx, conn, stripe, "ann", "I have paid") is True  # too early
    assert status(conn, "ann")["status"] == "due" and "still due" in ctx.text()
    stripe.mark_paid("cs_test_2")
    assert chat(ctx, conn, stripe, "ann", "paid") is True
    assert dict(status(conn, "ann")) == {"status": "paid", "method": "stripe"}
    assert [e["kind"] for e in ctx.forwarded] == ["payment"]
    assert P.pending_hint(conn, ctx.storage, "ann") is None
    assert not ctx.of(CompletePayment)  # the text path is outside the payment protocol dialogue
    # without a publishable key the embedded sheet cannot mount, so Pay gives the link straight away
    ctx2 = Ctx()
    chat(ctx2, conn, stripe, "bob", "pay", publishable_key="")
    assert not ctx2.of(RequestPayment) and "checkout.stripe.test" in ctx2.text()


def test_sync_composition(conn):
    store, stripe = Store(), FakeStripe()
    pend = P.start_payment(conn, store, stripe, "ann", publishable_key=PK, now=T0 + 300)
    req = P.build_request(pend, "agent1seller", now=T0 + 300)
    assert req.deadline_seconds == P.CHECKOUT_TTL and req.reference == "cs_test_1"
    assert P.verify_and_settle(conn, store, stripe, "ann", "cs_test_1", T0 + 310).status == "unpaid"
    stripe.mark_paid("cs_test_1")
    assert P.verify_and_settle(conn, store, stripe, "ann", "cs_test_1", T0 + 320).status == "settled"
    assert P.verify_and_settle(conn, store, stripe, "ann", "cs_test_1", T0 + 330).status == "already"
    assert P.verify_and_settle(conn, store, stripe, "ann", None, T0 + 340).status == "refused"
