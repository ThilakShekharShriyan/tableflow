"""Abuse and edge cases: rules enforced inside core/ whatever the callers pass."""

import threading
import time

import pytest

from core import billing as B
from core import db as D
from core import floor as F
from core import llm
from core import menu as M
from core import notify as N
from core import orders as O
from core import waitlist as W

T0 = 1_800_000_000.0


@pytest.fixture
def conn():
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    return c


def code(conn, tid):
    return F.table(conn, tid)["join_code"]


def two_top(conn, tid="T1"):
    """Ann and Bob at one table; Ann ordered a $28 salmon. Returns (party_id, ann_id, bob_id)."""
    F.join_by_code(conn, code(conn, tid), "ann", "Ann", T0)
    F.join_by_code(conn, code(conn, tid), "bob", "Bob", T0 + 5)
    O.place_order(conn, "ann", [{"item_id": "m_salmon"}], T0 + 60)
    view = F.guest_view(conn, "ann")
    ann, bob = [m["id"] for m in view["party"]["members"]]
    return view["party"]["id"], ann, bob


def pay_rows(conn, pid):
    return {p["guest_id"]: p for p in D.rows(conn, "SELECT * FROM payments WHERE party_id=?", pid)}


# ---- 1. tip ----------------------------------------------------------------

@pytest.mark.parametrize("given,stored", [(-109, 0), (-0.01, 0), (1e9, 30), (31, 30), (20, 20), (0, 0),
                                          (float("nan"), 18), (float("inf"), 18), ("abc", 18), (None, 18), ("22", 22)])
def test_tip_is_clamped(conn, given, stored):
    pid, _, _ = two_top(conn)
    bill = B.open_bill(conn, "ann", "even", given, now=T0 + 100)
    assert bill["tip_pct"] == stored and bill["tip"] == round(2800 * stored / 100)
    assert bill["total"] == bill["subtotal"] + bill["tax"] + bill["tip"] >= 2800
    assert sum(s["amount"] for s in bill["shares"]) == bill["total"]
    st = B.bill_status(conn, pid)
    assert st["tip_pct"] == stored and st["total"] == bill["total"] and st["due"] == bill["total"]


def test_negative_tip_cannot_shrink_the_bill_anywhere(conn):
    pid, _, _ = two_top(conn)
    assert B.totals(conn, pid, -109)["total"] == B.totals(conn, pid, 0)["total"]
    assert B.compute_shares(conn, pid, "even", -109)["total"] == B.totals(conn, pid, 0)["total"]
    assert B.totals(conn, pid, 5000)["tip"] == round(2800 * 0.30)
    assert B.totals(conn, pid, "x")["tip"] == 0 and B.totals(conn, pid, float("nan"))["tip"] == 0


# ---- 2. custom split -------------------------------------------------------

def test_zero_share_is_settled_and_does_not_lock_the_split(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 0, bob: 100}, T0 + 100)   # Ann pushes it all onto Bob
    rows = pay_rows(conn, pid)
    assert rows[ann]["amount_cents"] == 0 and rows[ann]["status"] == "paid"   # nothing for Ann to "pay"
    assert rows[bob]["status"] == "due"
    assert B.bill_status(conn, pid)["contested"] == ["Bob"]
    with pytest.raises(F.FloorError):                 # Ann cannot lock it with a $0.00 payment
        B.pay(conn, pid, ann, "card", "guest", T0 + 110)
    bill = B.open_bill(conn, "bob", "even", 0, now=T0 + 120)             # Bob may still re-split
    assert [s["amount"] for s in bill["shares"]] == B.allocate(bill["total"], [1, 1])
    assert all(p["status"] == "due" for p in pay_rows(conn, pid).values())


def test_opener_cannot_lock_an_unfair_custom_split_by_paying_first(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 1, bob: 99}, T0 + 100)
    with pytest.raises(F.FloorError) as e:
        B.pay(conn, pid, ann, "card", "guest", T0 + 110)
    assert "Bob" in str(e.value) and "even share" in str(e.value)
    assert pay_rows(conn, pid)[ann]["status"] == "due"                    # nothing was recorded
    B.open_bill(conn, "bob", "by_item", 0, now=T0 + 120)                 # still open to re-split
    assert pay_rows(conn, pid)[ann]["amount_cents"] == B.totals(conn, pid)["total"]


def test_overcharged_guest_accepts_by_paying_then_split_is_locked(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 30, bob: 70}, T0 + 100)
    B.pay(conn, pid, bob, "card", "guest", T0 + 110)                      # Bob agrees by paying
    assert B.bill_status(conn, pid)["contested"] == []
    with pytest.raises(F.FloorError) as e:
        B.open_bill(conn, "ann", "even", 0, now=T0 + 120)
    assert "already paid" in str(e.value)
    assert B.pay(conn, pid, ann, "card", "guest", T0 + 130)["closed"]
    assert F.table(conn, "T1")["status"] == "dirty"


def test_generous_and_near_even_custom_splits_are_not_contested(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 100, bob: 0}, T0 + 100)   # Ann treats Bob
    assert B.bill_status(conn, pid)["contested"] == []
    r = B.pay(conn, pid, ann, "card", "guest", T0 + 110)
    assert r["closed"] and r["remaining_payers"] == 0                     # Bob's $0.00 never blocks closing

    c = code(conn, "T5")
    for i, n in enumerate(["x", "y", "z"]):
        F.join_by_code(conn, c, n, n.upper(), T0 + i)
    O.place_order(conn, "x", [{"item_id": "m_salmon"}], T0 + 60)
    view = F.guest_view(conn, "x")
    x, y, z = [m["id"] for m in view["party"]["members"]]
    B.open_bill(conn, "x", "custom", 18, {x: 33, y: 33, z: 34}, T0 + 100)  # rounding, not cost-pushing
    assert B.bill_status(conn, view["party"]["id"])["contested"] == []
    B.pay(conn, view["party"]["id"], x, "card", "guest", T0 + 110)


def test_staff_can_settle_a_contested_split_at_the_counter(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 1, bob: 99}, T0 + 100)
    res = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 200)
    assert res["closed"] and res["amount_cents"] == B.totals(conn, pid)["total"]


@pytest.mark.parametrize("bad", [
    lambda a, b: {a: -50, b: 150},            # negative share
    lambda a, b: {a: 150, b: -50},
    lambda a, b: {a: 50, b: 49},              # does not total 100
    lambda a, b: {a: 50, b: 50, "g_stranger": 0},   # not at this table
    lambda a, b: {a: float("nan"), b: 100},
    lambda a, b: {a: "half", b: 50},
    lambda a, b: {a: float("inf"), b: 0},
    lambda a, b: None,
])
def test_custom_percentages_are_validated(conn, bad):
    pid, ann, bob = two_top(conn)
    with pytest.raises(F.FloorError):
        B.open_bill(conn, "ann", "custom", 18, bad(ann, bob), T0 + 100)
    assert B.bill_status(conn, pid) is None and pay_rows(conn, pid) == {}   # nothing half-written
    assert F.table(conn, "T1")["status"] == "ordered"


def test_custom_split_rejects_a_guest_from_another_table(conn):
    pid, ann, bob = two_top(conn)
    other = F.join_by_code(conn, code(conn, "T2"), "eve", "Eve", T0)["guest"]["id"]
    with pytest.raises(F.FloorError) as e:
        B.open_bill(conn, "ann", "custom", 18, {ann: 0, bob: 0, other: 100}, T0 + 100)
    assert "this table" in str(e.value)


def test_ordering_is_still_allowed_when_only_a_zero_share_is_settled(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "custom", 0, {ann: 0, bob: 100}, T0 + 100)
    O.place_order(conn, "bob", [{"item_id": "m_tacos"}], T0 + 150)        # not "part of the bill is paid"
    assert B.bill_status(conn, pid) is None


# ---- 3. request spam -------------------------------------------------------

def test_other_requests_are_deduplicated_and_capped(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    first = O.raise_request(conn, "ann", "other", "more napkins please", T0 + 1)
    again = O.raise_request(conn, "ann", "other", "  More   NAPKINS please ", T0 + 2)
    assert not first["duplicate"] and again["duplicate"] and again["id"] == first["id"]
    made = 1
    for i in range(20):
        try:
            made += not O.raise_request(conn, "ann", "other", f"spam {i}", T0 + 10 + i)["duplicate"]
        except F.FloorError as e:
            assert "already have" in str(e)
    assert made == O.MAX_OPEN_REQUESTS == len(O.open_requests(conn, T0 + 100))
    with pytest.raises(F.FloorError):                 # the cap covers every non-urgent type
        O.raise_request(conn, "ann", "water", now=T0 + 50)
    urgent = O.raise_request(conn, "ann", "allergy", "is there peanut in this?", T0 + 60)
    assert not urgent["duplicate"]                    # a safety request is never refused
    assert O.raise_request(conn, "ann", "allergy", "hello??", T0 + 61)["duplicate"]
    O.resolve_request(conn, first["id"], "s_ana", T0 + 70)
    assert not O.raise_request(conn, "ann", "water", now=T0 + 80)["duplicate"]   # room again once one is answered


def test_request_cap_is_per_guest_and_note_is_bounded(conn):
    c = code(conn, "T1")
    F.join_by_code(conn, c, "ann", "Ann", T0)
    F.join_by_code(conn, c, "bob", "Bob", T0)
    for i in range(O.MAX_OPEN_REQUESTS):
        O.raise_request(conn, "ann", "other", f"thing {i}", T0 + i)
    r = O.raise_request(conn, "bob", "other", "x" * 5000, T0 + 10)        # Bob is not blocked by Ann
    assert not r["duplicate"] and len(r["note"]) == 200
    assert not O.raise_request(conn, "bob", "other", None, T0 + 11)["duplicate"]   # a missing note is fine


# ---- 4. order size ---------------------------------------------------------

def test_order_lines_and_quantities_are_capped(conn):
    pid, _, _ = two_top(conn)
    before = len(O.party_items(conn, pid))
    for cart in ([{"item_id": "m_tacos"}] * 300,
                 [{"item_id": "m_tacos"}] * (O.MAX_ORDER_LINES + 1),
                 [{"item_id": "m_tacos", "qty": O.MAX_QTY_PER_LINE + 1}],
                 [{"item_id": "m_tacos", "qty": 10 ** 9}],
                 [{"item_id": "m_tacos", "qty": "lots"}],
                 [{"item_id": "m_tacos", "qty": float("nan")}],
                 [{"item_id": "m_tacos", "qty": float("inf")}],
                 [{"qty": 2}], ["m_tacos"], "m_tacos", [{"item_id": "m_tacos"}, None]):
        with pytest.raises(F.FloorError):
            O.place_order(conn, "ann", cart, T0 + 200)
    assert len(O.party_items(conn, pid)) == before    # nothing half-ordered

    res = O.place_order(conn, "ann", [{"item_id": "m_tacos", "qty": O.MAX_QTY_PER_LINE}] * O.MAX_ORDER_LINES, T0 + 300)
    assert len(res["lines"]) == O.MAX_ORDER_LINES and res["total_cents"] == 1800 * 10 * 12
    res = O.place_order(conn, "ann", [{"item_id": "m_tacos", "qty": -5}, {"item_id": "m_tacos", "qty": "3"}], T0 + 310)
    assert [l["qty"] for l in res["lines"]] == [1, 3]  # never a negative line on the bill
    assert all(i["qty"] >= 1 for i in O.party_items(conn, pid))


# ---- 5. network calls ------------------------------------------------------

def test_ntfy_push_does_not_block_the_caller(conn, monkeypatch):
    release, called = threading.Event(), threading.Event()
    seen = {}

    def slow_post(url, **kw):
        seen.update(url=url, **kw)
        called.set()
        release.wait(5)   # a hung ntfy server

    monkeypatch.setenv("NTFY_TOPIC", "tf-test")
    monkeypatch.setattr(N.requests, "post", slow_post)
    start = time.monotonic()
    assert N.page(conn, "k1", "request", "T1: water", "T1", urgent=True, now=T0) is True
    assert time.monotonic() - start < 1.0             # returned while the post is still hanging
    assert called.wait(2) and seen["url"].endswith("/tf-test") and seen["data"] == b"T1: water"
    assert seen["timeout"] <= 4 and seen["headers"]["Priority"] == "urgent"
    assert N.page(conn, "k1", "request", "T1: water", "T1", now=T0) is False   # same key raised once
    release.set()


def test_ntfy_failure_never_breaks_paging(conn, monkeypatch):
    done = threading.Event()

    def boom(url, **kw):
        done.set()
        raise RuntimeError("network down")

    monkeypatch.setenv("NTFY_TOPIC", "tf-test")
    monkeypatch.setattr(N.requests, "post", boom)
    assert N.page(conn, "k2", "timer", "T2 uncleared", "T2", title="Café \U0001F6A8", now=T0) is True
    assert done.wait(2)
    assert [a["key"] for a in N.unseen(conn)] == ["k2"]   # the banner still has it


def test_llm_timeout_is_short_and_failures_return_no_answer(monkeypatch):
    monkeypatch.setenv("ASI_ONE_API_KEY", "test-key")
    monkeypatch.setattr(llm, "_client", None)
    client = llm._get()
    assert llm.TIMEOUT_S <= 6 and client.timeout <= 6 and client.max_retries == 0

    class Completions:
        def __init__(self, result):
            self.result, self.kw = result, None

        def create(self, **kw):
            self.kw = kw
            if isinstance(self.result, Exception):
                raise self.result
            msg = type("M", (), {"content": self.result})
            return type("R", (), {"choices": [type("C", (), {"message": msg})]})

    def use(result):
        comp = Completions(result)
        monkeypatch.setattr(llm, "_client", type("X", (), {"chat": type("Y", (), {"completions": comp})}))
        return comp

    comp = use('Sure! {"intent": "order", "dish": null}')
    assert llm.extract("classify", "a burger please", ["intent", "dish"]) == {"intent": "order"}
    assert comp.kw["timeout"] <= 6
    for bad in (TimeoutError("slow"), RuntimeError("500"), "no json here", "[1, 2]", '"text"', None, ""):
        use(bad)
        assert llm.extract("classify", "hello", ["intent"]) == {}
    use('{"intent": "menu"}')
    assert llm.extract("classify", None, ["intent"]) == {"intent": "menu"}   # odd input does not raise
    monkeypatch.delenv("ASI_ONE_API_KEY")
    assert llm.extract("classify", "hello", ["intent"]) == {}


# ---- 6. other state and validation bugs ------------------------------------

def test_no_share_can_be_paid_twice(conn):
    pid, ann, bob = two_top(conn)
    bill = B.open_bill(conn, "ann", "even", 18, now=T0 + 100)
    B.pay(conn, pid, ann, "card", "guest", T0 + 110)
    with pytest.raises(F.FloorError):
        B.pay(conn, pid, ann, "card", "guest", T0 + 111)
    res = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 120)   # staff settle only what is left
    assert res["closed"] and res["amount_cents"] == pay_rows(conn, pid)[bob]["amount_cents"]
    again = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 130)
    assert again["amount_cents"] == 0
    paid = D.rows(conn, "SELECT amount_cents FROM payments WHERE party_id=? AND status='paid'", pid)
    assert sum(p["amount_cents"] for p in paid) == bill["total"]
    assert len(D.rows(conn, "SELECT 1 FROM events WHERE type='payment'")) == 2


@pytest.mark.parametrize("tip", [0, 15, 18, 20, 22, 30])
@pytest.mark.parametrize("mode", ["even", "by_item", "custom"])
def test_shares_add_up_to_the_cent(conn, mode, tip):
    c = code(conn, "T5")
    for i, n in enumerate(["x", "y", "z"]):
        F.join_by_code(conn, c, n, n.upper(), T0 + i)
    O.place_order(conn, "x", [{"item_id": "m_salmon"}, {"item_id": "m_guac", "shared": True}], T0 + 60)
    O.place_order(conn, "y", [{"item_id": "m_lemonade", "qty": 7}], T0 + 70)
    x, y, z = [m["id"] for m in F.guest_view(conn, "x")["party"]["members"]]
    bill = B.open_bill(conn, "x", mode, tip, {x: 33.3, y: 33.3, z: 33.4}, T0 + 100)
    for part in ("subtotal", "tax", "tip"):
        assert sum(s[part] for s in bill["shares"]) == bill[part]
    assert all(s["amount"] == s["subtotal"] + s["tax"] + s["tip"] >= 0 for s in bill["shares"])
    pid = F.guest_view(conn, "x")["party"]["id"]
    assert sum(p["amount_cents"] for p in pay_rows(conn, pid).values()) == bill["total"]


def test_reassigning_a_held_party_frees_its_first_table(conn):
    pid = W.join(conn, "Rivera", 2, now=T0)["party_id"]
    F.assign_table(conn, pid, "T1", hold=True, now=T0 + 10)
    F.assign_table(conn, pid, "T2", hold=True, now=T0 + 20)               # host changes their mind
    t1, t2 = F.table(conn, "T1"), F.table(conn, "T2")
    assert t1["status"] == "available" and t1["party_id"] is None        # T1 is not stuck "held" for nobody
    assert t2["status"] == "held" and t2["party_id"] == pid
    assert D.one(conn, "SELECT table_id FROM parties WHERE id=?", pid)["table_id"] == "T2"


def test_closing_a_table_twice_changes_nothing(conn):
    pid, ann, bob = two_top(conn)
    B.open_bill(conn, "ann", "even", 0, now=T0 + 100)
    B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 200)

    def snapshot():
        return (D.one(conn, "SELECT status, closed_at FROM parties WHERE id=?", pid),
                len(D.rows(conn, "SELECT 1 FROM events WHERE type='bussing_needed'")))

    before = snapshot()
    assert before[0]["status"] == "done" and before[1] == 1
    with D.tx(conn):                                   # a stale "clear table" tap on the paid table
        F.close_party(conn, "T1", "s_ana", T0 + 900, reason="left")
    assert snapshot() == before                        # still a paid visit, one bussing task
    with pytest.raises(F.FloorError), D.tx(conn):      # and a free table cannot be "cleared" into dirty
        F.close_party(conn, "T2", "s_ana", T0 + 900, reason="left")
    assert F.table(conn, "T2")["status"] == "available"


def test_forced_transition_still_needs_a_real_state(conn):
    with pytest.raises(F.FloorError), D.tx(conn):
        F.transition(conn, "T1", "on_fire", "x", T0, force=True)
    assert F.table(conn, "T1")["status"] == "available"


def test_waitlist_and_join_inputs_are_validated(conn):
    for size in ("many", None, float("nan"), 0, -3, 21):
        with pytest.raises(F.FloorError):
            W.join(conn, "X", size, now=T0)
    pid = W.join(conn, "  " + "N" * 500, "4", now=T0)["party_id"]         # "4" from a form is fine
    p = D.one(conn, "SELECT name, size FROM parties WHERE id=?", pid)
    assert p["size"] == 4 and len(p["name"]) == 40
    v = F.join_by_code(conn, code(conn, "T1").lower() + " ", "ann", "A" * 500, T0)
    assert len(v["guest"]["name"]) == 40
    assert F.join_by_code(conn, code(conn, "T2"), "bob", "   ", T0)["guest"]["name"] == "Guest"
    for bad in (None, 12345, ""):
        with pytest.raises(F.FloorError):
            F.join_by_code(conn, bad, "eve", "Eve", T0)


def test_item_out_duration_is_validated(conn):
    for hours in (-2, float("nan"), float("inf"), "soon", 10 ** 6):
        with pytest.raises(F.FloorError):
            M.set_out(conn, "m_salmon", "s_maya", "sold out", hours=hours, now=T0)
    assert M.item(conn, "m_salmon")["available"] == 1
    M.set_out(conn, "m_salmon", "s_maya", "sold out", hours="2", now=T0)
    assert M.item(conn, "m_salmon")["out_until"] == T0 + 7200
