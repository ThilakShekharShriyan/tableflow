"""Regression tests for the review fixes in core/, and numeric tests for the
analytics on a small hand-built history whose right answers are worked out by
hand in the comments."""

import datetime as dt
import json
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core import analytics as A
from core import billing as B
from core import db as D
from core import floor as F
from core import menu as M
from core import notify as N
from core import orders as O
from core import waitlist as W

T0 = 1_800_000_000.0
LA = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def conn():
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    N.sent.clear()
    return c


def code(conn, tid):
    return F.table(conn, tid)["join_code"]


def at(day: dt.date, hh: int, mm: int = 0) -> float:
    """A wall-clock time in the restaurant's timezone as a timestamp."""
    return dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=LA).timestamp()


# ---- 1. "nuts" means tree nuts AND peanuts ----------------------------------

@pytest.mark.parametrize("words", [["nuts"], ["nut"], ["Nuts"], ["nut allergy"], ["nut free"], ["nut-free"],
                                   ["a", "nut", "allergy"], ["nut", "free"], [" NUT  ALLERGY "]])
def test_unqualified_nut_checks_tree_nuts_and_peanuts(words):
    assert set(M.normalize_allergens(words)) == {"tree nuts", "peanuts"}


def test_specific_nut_words_stay_specific():
    assert M.normalize_allergens(["peanut"]) == ["peanuts"]
    assert M.normalize_allergens(["peanuts"]) == ["peanuts"]
    assert M.normalize_allergens(["tree nuts"]) == ["tree nuts"]
    assert M.normalize_allergens(["tree nut"]) == ["tree nuts"]
    assert M.normalize_allergens(["almond"]) == ["tree nuts"]
    assert M.normalize_allergens(["nuts", "peanut", "nut"]) == ["tree nuts", "peanuts"]   # no repeats
    assert M.normalize_allergens(["dairy", "nuts", "banana"]) == ["milk", "tree nuts", "peanuts"]
    assert all(isinstance(a, str) and a in M.ALLERGENS for a in M.normalize_allergens(list(M.ALIASES)))


def test_pad_thai_is_not_safe_for_a_nut_allergy(conn):
    pad_thai = M.item(conn, "m_padthai")
    c = M.check(pad_thai, M.normalize_allergens(["nuts"]))
    assert c["verdict"] == "contains" and c["contains"] == ["peanuts"] and c["may_contain"] == ["tree nuts"]
    # a dish with a peanut trace warning only is flagged too, not cleared
    trace = {"allergens": ["milk"], "ingredients": ["milk"], "may_contain": ["peanuts"]}
    assert M.check(trace, M.normalize_allergens(["nut"]))["verdict"] == "may_contain"
    clear = M.check(M.item(conn, "m_lemonade"), M.normalize_allergens(["nuts"]))
    assert clear["verdict"] == "clear"


@pytest.mark.parametrize("question", ["does the pad thai have nuts?", "is the pad thai nut free?",
                                      "I have a nut allergy, is the pad thai safe?", "pad thai - any nuts in it"])
def test_guest_asking_about_nuts_is_told_about_the_peanuts(conn, question):
    from agents import guest_logic as G
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    reply, _ = G.handle(conn, "ann", question, T0 + 10)
    assert "peanuts" in reply.text.lower() and "Not safe" in reply.text
    assert "no tree nuts in the recipe" not in reply.text


# ---- 2. a released hold cannot be reused ------------------------------------

def test_no_show_code_does_not_open_the_next_party(conn):
    pid = W.join(conn, "Rivera", 2, guest_addr="noshow", now=T0)["party_id"]
    F.assign_table(conn, pid, "T1", hold=True, now=T0 + 10)
    old = W.guest_status(conn, "noshow", T0 + 20)["table"]["join_code"]
    F.release_hold(conn, "T1", "s_leo", T0 + 700)
    assert code(conn, "T1") != old
    nxt = W.join(conn, "Okafor", 2, now=T0 + 710)["party_id"]
    F.assign_table(conn, nxt, "T1", now=T0 + 720)
    with pytest.raises(F.FloorError):
        F.join_by_code(conn, old, "noshow", "Rivera", T0 + 730)
    assert F.guest_view(conn, "noshow") is None
    assert D.one(conn, "SELECT COUNT(*) AS c FROM guests WHERE party_id=?", nxt)["c"] == 0


def test_moving_a_held_party_rotates_the_code_of_the_table_given_back(conn):
    pid = W.join(conn, "Rivera", 2, guest_addr="riv", now=T0)["party_id"]
    F.assign_table(conn, pid, "T1", hold=True, now=T0 + 10)
    old = code(conn, "T1")
    F.assign_table(conn, pid, "T2", hold=True, now=T0 + 20)
    assert code(conn, "T1") != old and F.table(conn, "T1")["status"] == "available"


def test_every_way_a_table_becomes_free_gives_it_a_new_code(conn):
    old = code(conn, "T3")
    F.join_by_code(conn, old, "ann", "Ann", T0)
    with D.tx(conn):
        F.close_party(conn, "T3", "s_ana", T0 + 100, reason="left")
    with pytest.raises(F.FloorError):                       # not joinable while it waits for cleaning
        F.join_by_code(conn, old, "bob", "Bob", T0 + 110)
    F.clean_table(conn, "T3", "s_ana", T0 + 200)
    assert code(conn, "T3") != old


# ---- 3. alerts: only what was shown is marked seen, urgent first --------------

def test_unseen_marks_only_what_it_returns_and_puts_urgent_first(conn):
    N.page(conn, "allergy", "request", "T1: allergy question", "T1", urgent=True, now=T0)
    for i in range(8):
        N.page(conn, f"order{i}", "order", f"T2 ordered #{i}", "T2", now=T0 + 10 + i)
    first = N.unseen(conn)
    assert len(first) == 6 and first[0]["key"] == "allergy"          # the old urgent page is not buried
    assert [a["key"] for a in first[1:]] == ["order7", "order6", "order5", "order4", "order3"]
    second = N.unseen(conn)
    assert [a["key"] for a in second] == ["order2", "order1", "order0"]   # nothing vanished unseen
    assert N.unseen(conn) == []


def test_unseen_without_mark_changes_nothing(conn):
    N.page(conn, "k", "order", "T2 ordered", "T2", now=T0)
    assert len(N.unseen(conn, mark=False)) == 1 and len(N.unseen(conn)) == 1 and N.unseen(conn) == []


def test_alerts_table_gains_the_urgent_column_on_an_old_database(tmp_path):
    path = str(tmp_path / "old.db")
    import sqlite3
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE alerts (key TEXT PRIMARY KEY, ts REAL, kind TEXT, table_id TEXT, message TEXT, seen INTEGER DEFAULT 0)")
    raw.execute("INSERT INTO alerts (key, ts, kind, message) VALUES ('old', 1, 'order', 'x')")
    raw.commit()
    raw.close()
    c = D.connect(path)
    assert N.page(c, "new", "request", "T1: allergy", "T1", urgent=True, now=5)
    assert [a["key"] for a in N.unseen(c)] == ["new", "old"]


# ---- 7. settling when the guest who ordered has left the table's chat --------

def test_settle_charges_the_order_when_the_guest_moved_to_another_table(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    O.place_order(conn, "ann", [{"item_id": "m_salmon"}, {"item_id": "m_burger"}], T0 + 60)   # $28 + $19 = $47
    pid = F.table(conn, "T1")["party_id"]
    F.join_by_code(conn, code(conn, "T2"), "ann", "Ann", T0 + 120)                            # scans another table
    res = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 300)
    # tax: 4700 x 9.375% = 440.625 -> 441; no tip at the counter
    assert res["closed"] and res["amount_cents"] == 4700 + 441
    pays = D.rows(conn, "SELECT * FROM payments WHERE party_id=?", pid)
    assert len(pays) == 1 and pays[0]["status"] == "paid" and pays[0]["method"] == "counter"
    assert pays[0]["guest_id"] is None and pays[0]["amount_cents"] == 5141
    assert D.one(conn, "SELECT status FROM parties WHERE id=?", pid)["status"] == "done"      # paid, not a walkout
    assert F.table(conn, "T1")["status"] == "dirty"
    st = B.bill_status(conn, pid)
    assert st["due"] == 0 and st["paid"] == 5141 and st["subtotal"] == 4700
    again = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 310)                      # a second tap charges nothing
    assert again["amount_cents"] == 0
    assert len(D.rows(conn, "SELECT 1 FROM payments WHERE party_id=?", pid)) == 1


def test_settle_with_nothing_ordered_is_still_a_free_release(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    res = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 300)
    assert res == {"closed": True, "amount_cents": 0}
    assert D.one(conn, "SELECT COUNT(*) AS c FROM payments")["c"] == 0


def test_settle_with_a_guest_still_at_the_table_is_unchanged(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    O.place_order(conn, "ann", [{"item_id": "m_salmon"}], T0 + 60)
    res = B.pay_all_remaining(conn, "T1", "s_ana", "counter", T0 + 300)
    assert res["closed"] and res["amount_cents"] == 2800 + 263      # 2800 x 9.375% = 262.5 -> 263
    assert D.one(conn, "SELECT guest_id FROM payments")["guest_id"] is not None


# ---- 8. re-sending the waitlist form ----------------------------------------

def test_rejoining_the_waitlist_updates_in_place(conn):
    for i, tid in enumerate(["T1", "T2", "T3", "T4"]):                 # every 2-top taken: a real wait
        F.assign_table(conn, W.join(conn, f"P{i}", 2, now=T0)["party_id"], tid, now=T0 + 1)
    first = W.join(conn, "Okafor", 2, "guest", "g1", now=T0 + 10)
    other = W.join(conn, "Later", 2, "guest", "g2", now=T0 + 20)
    events = D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE type='waitlist_joined'")["c"]
    again = W.join(conn, "Okafor-Smith", 3, "guest", "g1", "high chair", now=T0 + 600)
    assert first["updated"] is False and again["updated"] is True
    assert again["party_id"] == first["party_id"] and again["position"] == 1 and other["position"] == 2
    assert again["quote"]["lo"] == first["quote"]["lo"] and again["quote"]["hi"] == first["quote"]["hi"]
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", first["party_id"])
    assert (p["name"], p["size"], p["needs"], p["created_at"], p["status"]) == ("Okafor-Smith", 3, "high chair", T0 + 10, "waiting")
    assert (p["quoted_lo"], p["quoted_hi"]) == (first["quote"]["lo"], first["quote"]["hi"])
    assert len(W.waiting(conn)) == 2
    assert D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE type='waitlist_joined'")["c"] == events   # not a new join
    assert D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE type='waitlist_left'")["c"] == 0          # nor a walkaway
    assert W.guest_status(conn, "g1", T0 + 660)["waited_min"] == 11


def test_rejoining_with_a_size_no_table_fits_is_refused_and_changes_nothing(conn):
    first = W.join(conn, "Okafor", 2, "guest", "g1", now=T0)
    with pytest.raises(F.FloorError):
        W.join(conn, "Okafor", 12, "guest", "g1", now=T0 + 10)
    assert D.one(conn, "SELECT size FROM parties WHERE id=?", first["party_id"])["size"] == 2


def test_host_added_parties_are_always_new(conn):
    a = W.join(conn, "Kim", 2, now=T0)
    b = W.join(conn, "Kim", 2, now=T0 + 1)
    assert a["party_id"] != b["party_id"] and not a["updated"] and not b["updated"]


# ---- 9. scanning another table ----------------------------------------------

def test_guest_with_a_due_share_cannot_switch_tables(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    F.join_by_code(conn, code(conn, "T1"), "bob", "Bob", T0 + 1)
    O.place_order(conn, "ann", [{"item_id": "m_salmon"}], T0 + 60)
    B.open_bill(conn, "ann", "even", 0, now=T0 + 100)
    with pytest.raises(F.FloorError) as err:
        F.join_by_code(conn, code(conn, "T2"), "bob", "Bob", T0 + 110)
    msg = str(err.value)
    assert "T1" in msg and "pay" in msg and "$15.31" in msg       # 2800 + 263 tax = 3063 split evenly: Ann 1532, Bob 1531
    assert F.guest_view(conn, "bob")["table"]["id"] == "T1" and F.table(conn, "T2")["status"] == "available"
    pid = F.table(conn, "T1")["party_id"]
    bob = F.guest_view(conn, "bob")["guest"]["id"]
    B.pay(conn, pid, bob, "card", "guest", T0 + 120)
    assert F.join_by_code(conn, code(conn, "T2"), "bob", "Bob", T0 + 130)["table"]["id"] == "T2"   # paid: free to go


def test_guest_with_no_bill_can_still_switch_tables(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    assert F.join_by_code(conn, code(conn, "T2"), "ann", "Ann", T0 + 10)["table"]["id"] == "T2"


def test_waitlist_guest_who_self_seats_leaves_the_queue_as_the_same_party(conn):
    res = W.join(conn, "Okafor", 3, "guest", "g1", now=T0)
    view = F.join_by_code(conn, code(conn, "T5"), "g1", "Okafor", T0 + 300)
    assert W.waiting(conn) == [] and W.guest_status(conn, "g1", T0 + 310) is None
    assert view["party"]["id"] == res["party_id"] and view["party"]["size"] == 3
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", res["party_id"])
    assert p["status"] == "seated" and p["table_id"] == "T5" and p["seated_at"] == T0 + 300
    assert D.one(conn, "SELECT COUNT(*) AS c FROM parties")["c"] == 1          # no second, size-1 party
    assert D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE type='waitlist_left'")["c"] == 0


def test_waitlist_guest_who_joins_friends_or_a_too_small_table_is_taken_off_the_queue(conn):
    W.join(conn, "Okafor", 5, "guest", "g1", now=T0)
    F.join_by_code(conn, code(conn, "T1"), "g1", "Okafor", T0 + 60)     # a 2-top cannot be the party of 5's table
    assert W.waiting(conn) == [] and F.guest_view(conn, "g1")["party"]["size"] == 1
    W.join(conn, "Diaz", 2, "guest", "g2", now=T0 + 70)
    F.join_by_code(conn, code(conn, "T1"), "g2", "Diaz", T0 + 80)       # sits down with the people at T1
    assert W.waiting(conn) == []
    assert D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE type='waitlist_left'")["c"] == 0   # not walkaways


# ---- 10. a dirty table is never "right away" ---------------------------------

def test_dirty_table_never_predicts_free_now(conn):
    t = {"status": "dirty", "status_since": T0, "seats": 2, "party_id": None}
    assert F.predicted_free_min(conn, t, T0) == 4
    assert F.predicted_free_min(conn, t, T0 + 60) == 3
    assert F.predicted_free_min(conn, t, T0 + 30 * 60) == 2          # dirty for half an hour: still not free
    assert F.predicted_free_min(conn, {**t, "status": "available"}, T0 + 30 * 60) == 0


def test_quote_is_zero_only_when_a_fitting_table_is_available(conn):
    with D.tx(conn):
        for t in D.rows(conn, "SELECT id FROM tables"):
            F.transition(conn, t["id"], "dirty", "test", T0, force=True)
    q = W.quote(conn, 2, T0 + 30 * 60)                               # everything dirty for 30 minutes
    assert q["possible"] and (q["lo"], q["hi"]) == (0, 5) and q["est"] == 2
    F.clean_table(conn, "T10", "s_ana", T0 + 31 * 60)                # a 6-top is too big for 2 by the fit rule...
    assert W.quote(conn, 6, T0 + 31 * 60)["hi"] == 0                 # ...but is right away for 6
    assert W.quote(conn, 2, T0 + 31 * 60)["hi"] == 5
    F.clean_table(conn, "T1", "s_ana", T0 + 32 * 60)
    assert W.quote(conn, 2, T0 + 32 * 60) == {"possible": True, "lo": 0, "hi": 0, "est": 0}
    assert W.quote_range(float("inf"))["possible"] is False
    assert W.quote_range(0.5)["hi"] == 5 and W.quote_range(18) == {"possible": True, "lo": 15, "hi": 25, "est": 18}


# ---- 16. half-up rounding of tax and tip --------------------------------------

def test_tax_and_tip_round_half_up(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    O.place_order(conn, "ann", [{"item_id": "m_lemonade"}, {"item_id": "m_flan", "shared": True}], T0 + 10)
    with D.tx(conn):                                                 # make the bill exactly $12.00
        conn.execute("UPDATE order_items SET price_cents=600")
    pid = F.table(conn, "T1")["party_id"]
    tot = B.totals(conn, pid, 18)
    assert tot["subtotal"] == 1200 and tot["tax"] == 113             # 112.5 -> 113, not banker's 112
    assert tot["tip"] == 216 and tot["total"] == 1200 + 113 + 216
    with D.tx(conn):
        conn.execute("UPDATE order_items SET price_cents=125, qty=1")   # $2.50: 18% tip = 45 exactly; 15% = 37.5 -> 38
    assert B.totals(conn, pid, 15)["tip"] == 38 and B.totals(conn, pid, 18)["tip"] == 45
    assert B.pct_of(1200, 9.375) == 113 and B.pct_of(1000, 0.25) == 3 and B.pct_of(0, 20) == 0
    assert B.pct_of(999, 10) == 100 and B.pct_of(994, 10) == 99


# ---- 6. stage clock on a second order ----------------------------------------

def test_second_order_does_not_restart_the_ordered_stage(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    O.place_order(conn, "ann", [{"item_id": "m_salmon"}], T0 + 60)
    since = F.table(conn, "T1")["status_since"]
    O.place_order(conn, "ann", [{"item_id": "m_lemonade"}], T0 + 60 + 174)        # 2.9 min later
    assert F.table(conn, "T1")["status_since"] == since == T0 + 60
    F.mark(conn, "T1", "served", "s_ana", T0 + 60 + 192)                          # 3.2 min after the FIRST order
    stages = {s["stage"]: s for s in A.stage_breakdown(conn, T0 - 1, T0 + 1000)}
    assert stages["ordered"]["median_min"] == 3.2 and stages["ordered"]["n"] == 1
    assert stages["seated"]["median_min"] == 1.0


def test_seated_stage_counts_the_time_before_the_waiter_arrived(conn):
    F.join_by_code(conn, code(conn, "T1"), "ann", "Ann", T0)
    r = O.raise_request(conn, "ann", "order", now=T0 + 120)
    O.ack_request(conn, r["id"], "s_ana", T0 + 240)                 # waiter arrives after 4 min; the clock restarts
    assert F.table(conn, "T1")["status_since"] == T0 + 240
    F.mark(conn, "T1", "ordered", "s_ana", T0 + 360)                # order taken 2 min later
    stages = {s["stage"]: s for s in A.stage_breakdown(conn, T0 - 1, T0 + 1000)}
    assert stages["seated"]["median_min"] == 6.0 and stages["seated"]["n"] == 1


# ---- percentile helper --------------------------------------------------------

def test_percentile_helper_is_nearest_rank():
    assert A._pct([], 90) is None and A._pct([None], 90) is None
    assert A._pct([5], 90) == 5 and A._pct([5], 0) == 5
    ten = [10, 3, 7, 1, 9, 4, 8, 2, 6, 5]
    assert A._pct(ten, 90) == 9 and A._pct(ten, 100) == 10 and A._pct(ten, 50) == 5 and A._pct(ten, 91) == 10
    assert A._pct([1, 2, 3, 4], 50) == 2 and A._pct([1, None, 3], 90) == 3
    assert A._median([1, None, 4]) == 2.5 and A._median([]) is None


# ---- hand-built history --------------------------------------------------------

DAY = dt.date(2026, 11, 10)   # a Tuesday


def _party(conn, pid, size, status, created, table=None, assigned=None, seated=None, closed=None, lo=None, hi=None):
    conn.execute("INSERT INTO parties (id, name, size, status, created_at, quoted_lo, quoted_hi, table_id, assigned_at, "
                 "seated_at, closed_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?, 'test')",
                 (pid, pid, size, status, created, lo, hi, table, assigned, seated, closed))


def _bill(conn, pid, shares, paid_at):
    """shares: [(guest_id, subtotal, tax, tip)]; one paid payment per share."""
    rows = [{"guest_id": g, "name": g or "Counter", "subtotal": s, "tax": x, "tip": t, "amount": s + x + t}
            for g, s, x, t in shares]
    conn.execute("INSERT INTO bills (party_id, mode, tip_pct, shares, created_at) VALUES (?, 'even', 0, ?, ?)",
                 (pid, json.dumps(rows), paid_at))
    for r in rows:
        conn.execute("INSERT INTO payments (id, party_id, guest_id, amount_cents, status, method, paid_at) "
                     "VALUES (?,?,?,?, 'paid', 'card', ?)", (D.new_id("pay"), pid, r["guest_id"], r["amount"], paid_at))


def _state(conn, ts, table, pid, frm, to, minutes):
    D.log(conn, "table_state", table, "test", ts=ts, frm=frm, to=to, party_id=pid, dwell_s=minutes * 60)


@pytest.fixture
def history(conn):
    """One Tuesday, written straight into the tables.

    P1  2 at T1 (2 seats)   walked in 12:00, seated 12:00, paid 12:40. $40.00 + $3.75 tax + $8.00 tip.
    P2  3 at T5 (4 seats)   listed 12:00 quoted 10-15, seated 12:18, paid 13:18. $60.00 + $5.63 tax, two shares.
    P3  4 at T10 (6 seats)  listed 18:00 quoted 10-15, seated 18:30, still eating (no payment).
    P4  2, no table         listed 18:00 quoted 20-30, gave up 18:25.
    P5  2, T3 held          listed 19:00 quoted 0-5, table held 19:04, never came, released 19:16.
    P6  QR self-seat at T2  seated 19:00 as 1, a second phone joined (size 2), paid 19:50 at the counter. $20.00 + $1.88.
    """
    with D.tx(conn):
        _party(conn, "P1", 2, "done", at(DAY, 12), "T1", at(DAY, 12), at(DAY, 12), at(DAY, 12, 40))
        _party(conn, "P2", 3, "done", at(DAY, 12), "T5", at(DAY, 12, 18), at(DAY, 12, 18), at(DAY, 13, 18), 10, 15)
        _party(conn, "P3", 4, "seated", at(DAY, 18), "T10", at(DAY, 18, 30), at(DAY, 18, 30), None, 10, 15)
        _party(conn, "P4", 2, "left", at(DAY, 18), None, None, None, at(DAY, 18, 25), 20, 30)
        _party(conn, "P5", 2, "left", at(DAY, 19), "T3", at(DAY, 19, 4), None, at(DAY, 19, 16), 0, 5)
        _party(conn, "P6", 2, "done", at(DAY, 19), "T2", at(DAY, 19), at(DAY, 19), at(DAY, 19, 50))
        _bill(conn, "P1", [("g1", 4000, 375, 800)], at(DAY, 12, 40))
        _bill(conn, "P2", [("gA", 3000, 282, 0), ("gB", 3000, 281, 0)], at(DAY, 13, 18))
        _bill(conn, "P6", [(None, 2000, 188, 0)], at(DAY, 19, 50))
        # what the event log said at the time: sizes frozen at assignment, the QR party logged as 1
        for pid, tid, size, seats, srv, ts in (("P1", "T1", 2, 2, "s_ana", at(DAY, 12)), ("P2", "T5", 3, 4, "s_dev", at(DAY, 12, 18)),
                                               ("P3", "T10", 4, 6, "s_ana", at(DAY, 18, 30)), ("P5", "T3", 2, 2, "s_dev", at(DAY, 19, 4)),
                                               ("P6", "T2", 1, 2, "s_dev", at(DAY, 19))):
            D.log(conn, "party_assigned", pid, "host", ts=ts, table_id=tid, size=size, seats=seats, server=srv)
        D.log(conn, "waitlist_left", "P4", "guest", ts=at(DAY, 18, 25))
        D.log(conn, "no_show", "P5", "host", ts=at(DAY, 19, 16), table_id="T3")
        # stage dwell, minutes.   P1: seated 4, ordered 2 + 1 (second order re-logged the stage), served 20, check 5, dirty 3
        _state(conn, at(DAY, 12, 4), "T1", "P1", "seated", "ordered", 4)
        _state(conn, at(DAY, 12, 6), "T1", "P1", "ordered", "ordered", 2)
        _state(conn, at(DAY, 12, 7), "T1", "P1", "ordered", "served", 1)
        _state(conn, at(DAY, 12, 27), "T1", "P1", "served", "check_requested", 20)
        _state(conn, at(DAY, 12, 32), "T1", "P1", "check_requested", "paid", 5)
        _state(conn, at(DAY, 12, 43), "T1", "P1", "dirty", "available", 3)
        #                         P2: seated 6, ordered 10, served 30, check 7
        _state(conn, at(DAY, 12, 24), "T5", "P2", "seated", "ordered", 6)
        _state(conn, at(DAY, 12, 34), "T5", "P2", "ordered", "served", 10)
        _state(conn, at(DAY, 13, 4), "T5", "P2", "served", "check_requested", 30)
        _state(conn, at(DAY, 13, 11), "T5", "P2", "check_requested", "paid", 7)
        #                         P3: seated 8, then ordered twice and is still waiting for food
        _state(conn, at(DAY, 18, 38), "T10", "P3", "seated", "ordered", 8)
        _state(conn, at(DAY, 18, 41), "T10", "P3", "ordered", "ordered", 0)
        # requests: answered after 1, 2 and 5 minutes; two resolved after 3 and 4
        for i, wait in enumerate((60, 120, 300)):
            D.log(conn, "request_ack", f"r{i}", "s_ana", ts=at(DAY, 12, 10 + i), table_id="T1", type="water", wait_s=wait)
        for i, total in enumerate((180, 240)):
            D.log(conn, "request_resolved", f"r{i}", "s_ana", ts=at(DAY, 12, 20 + i), table_id="T1", type="water", total_s=total)
    # pages: two timer breaches, one from older history (kind 'no_order'), three plain notifications
    N.page(conn, "t1", "timer", "T1: no waiter 5 min", "T1", urgent=True, now=at(DAY, 12, 5))
    N.page(conn, "t2", "timer", "T5: check waiting 5 min", "T5", now=at(DAY, 13, 9))
    D.log(conn, "alert", "T10", "floor_watch", ts=at(DAY, 18, 35), kind="no_order", table_id="T10")
    for i in range(3):
        N.page(conn, f"o{i}", "order", "T1 ordered", "T1", now=at(DAY, 12, 4 + i))
    return conn


def day_window(day=DAY):
    return at(day, 4), at(day + dt.timedelta(days=1), 4)


def test_kpis_on_hand_built_history(history):
    k = A.kpis(history, *day_window())
    # seated: P1, P2, P3, P6 (the walkaway and the no-show never sat) -> 2 + 3 + 4 + 2 covers, the QR party at its real size
    assert (k["parties"], k["covers"], k["avg_party"]) == (4, 11, 2.8)
    assert (k["parties_done"], k["covers_done"]) == (3, 7)
    # seats at those tables: 2 + 4 + 6 + 2 = 14
    assert k["seat_utilization"] == round(11 / 14, 3) == 0.786 and k["seats_wasted"] == 3
    # waits: P2 18 min, P3 30 min (P1 and P6 sat straight down)
    assert (k["median_wait_min"], k["p90_wait_min"], k["waited_parties"]) == (24.0, 30.0, 2)
    # quotes: P2 18 <= 15+5 held; P3 30 > 20 missed; P5 table ready in 4 <= 5+5 held; P4 left the list = missed
    assert (k["quotes_held"], k["quoted_parties"], k["quote_denominator"], k["quotes_left_waitlist"]) == (2, 4, 4, 1)
    assert k["quote_accuracy"] == 0.5
    # turns: 40 (T1), 60 (T5), 50 (T2)
    assert k["median_turn_min"] == 50.0 and k["turn_by_seats"] == {2: 45.0, 4: 60.0}
    # money: net 4000 + 6000 + 2000; tax 375 + 563 + 188; tips 800
    assert k["revenue_cents"] == k["net_sales_cents"] == 12000
    assert (k["tax_cents"], k["tips_cents"], k["collected_cents"]) == (1126, 800, 13926)
    assert k["net_sales_cents"] + k["tax_cents"] + k["tips_cents"] == k["collected_cents"] and k["unitemised_cents"] == 0
    # per cover over FINISHED parties: 12000 / 7 covers (P3, still eating, is not in the denominator)
    assert k["avg_check_per_cover_cents"] == 1714
    # RevPASH: 48 seats, open 11:00-22:00 = 11 h -> 12000 / 528 = 22.7
    assert (k["open_hours"], k["open_hours_basis"], k["revpash_cents"]) == (11.0, "schedule", 23)
    assert (k["requests"], k["median_ack_min"], k["p90_ack_min"], k["median_resolve_min"]) == (3, 2.0, 5.0, 3.5)
    assert (k["alerts"], k["notifications"]) == (3, 3)
    assert (k["no_shows"], k["walkaways"], k["items_out"]) == (1, 1, 0)


def test_kpis_for_part_of_a_day_and_an_empty_window(history):
    lunch = A.kpis(history, at(DAY, 11), at(DAY, 15))
    assert (lunch["parties"], lunch["covers"], lunch["revenue_cents"]) == (2, 5, 10000)
    assert lunch["open_hours"] == 4.0 and lunch["revpash_cents"] == round(10000 / (48 * 4))   # 52
    assert lunch["avg_check_per_cover_cents"] == 2000
    night = A.kpis(history, at(DAY, 23), at(DAY + dt.timedelta(days=1), 3))   # closed, nobody seated
    assert night["parties"] == 0 and night["revpash_cents"] is None and night["quote_accuracy"] is None
    assert night["avg_check_per_cover_cents"] is None and night["revenue_cents"] == 0


def test_payment_without_a_bill_is_reported_as_unitemised(history):
    with D.tx(history):
        _party(history, "P7", 2, "done", at(DAY, 14), "T4", at(DAY, 14), at(DAY, 14), at(DAY, 14, 30))
        history.execute("INSERT INTO payments (id, party_id, amount_cents, status, method, paid_at) "
                        "VALUES ('legacy', 'P7', 3500, 'paid', 'card', ?)", (at(DAY, 14, 30),))
    k = A.kpis(history, *day_window())
    # 3500 with tax inside and no tip on record: 3500 / 1.09375 = 3200 net, 300 tax
    assert k["unitemised_cents"] == 3500 and k["net_sales_cents"] == 12000 + 3200 and k["tax_cents"] == 1126 + 300
    assert k["tips_cents"] == 800 and k["collected_cents"] == 13926 + 3500


def test_stage_breakdown_on_hand_built_history(history):
    stages = {s["stage"]: (s["median_min"], s["p90_min"], s["n"]) for s in A.stage_breakdown(history, *day_window())}
    assert stages == {
        "seated": (6.0, 8.0, 3),            # 4, 6, 8
        "ordered": (6.5, 10.0, 2),          # P1 2 + 1 = 3, P2 10; P3 has not been served yet
        "served": (25.0, 30.0, 2),          # 20, 30
        "check_requested": (6.0, 7.0, 2),   # 5, 7
        "dirty": (3.0, 3.0, 1),
    }


def test_server_stats_use_current_sizes_and_seated_parties_only(history):
    stats = {s["name"]: s for s in A.server_stats(history, *day_window())}
    assert (stats["Ana"]["parties"], stats["Ana"]["covers"]) == (2, 6)      # P1 (2) + P3 (4)
    assert (stats["Dev"]["parties"], stats["Dev"]["covers"]) == (2, 5)      # P2 (3) + P6 (2, not 1); the no-show is out
    assert stats["Ana"]["requests"] == 3 and stats["Ana"]["median_ack_min"] == 2.0


def test_hourly_profile_on_hand_built_history(history):
    prof = A.hourly_profile(history, *day_window())
    # noon: P1 and P2 overlap (2 tables), 5 covers seated; 1pm: P2 only; 6pm: P3; 7pm: P3 (assumed an hour) and P6
    assert prof == [
        {"hour": 12, "covers": 5.0, "tables_busy": 2.0, "servers": 1},
        {"hour": 13, "covers": 0.0, "tables_busy": 1.0, "servers": 1},
        {"hour": 18, "covers": 4.0, "tables_busy": 1.0, "servers": 1},
        {"hour": 19, "covers": 2.0, "tables_busy": 2.0, "servers": 1},
    ]
    assert A.hourly_profile(history, *day_window(), weekday=2) == []          # nothing on a Wednesday


def test_multi_day_window_is_whole_days_and_leaves_today_out(history):
    wed = DAY + dt.timedelta(days=1)
    now = at(wed, 15)                                   # Wednesday 3pm
    with D.tx(history):
        # the Tuesday a week earlier: 4 covers at 12:30
        _party(history, "Q1", 4, "done", at(DAY - dt.timedelta(days=7), 12, 30), "T5", None,
               at(DAY - dt.timedelta(days=7), 12, 30), at(DAY - dt.timedelta(days=7), 13, 30))
        # the Wednesday two weeks ago at noon: earlier in the day than "now", so a naive now-14d window cuts it off
        _party(history, "Q2", 2, "done", at(wed - dt.timedelta(days=14), 12), "T1", None,
               at(wed - dt.timedelta(days=14), 12), at(wed - dt.timedelta(days=14), 12, 45))
        # today's lunch so far: must not be averaged in as a full Wednesday
        _party(history, "Q3", 6, "seated", at(wed, 12), "T10", None, at(wed, 12), None)
    assert A.whole_days(history, now - 14 * 86400, now) == (at(wed - dt.timedelta(days=14), 4), at(wed, 4))
    tue = A.hourly_profile(history, now - 14 * 86400, now, weekday=1)
    assert tue[0] == {"hour": 12, "covers": 4.5, "tables_busy": 1.5, "servers": 1}      # (5 + 4) / 2 Tuesdays
    weds = A.hourly_profile(history, now - 14 * 86400, now, weekday=2)
    assert weds == [{"hour": 12, "covers": 2.0, "tables_busy": 1.0, "servers": 1}]     # one whole Wednesday, 2 covers
    plan = A.staffing_plan(history, now - 14 * 86400, now)
    assert set(plan) == {"Tue", "Wed"}
    assert (plan["Wed"]["covers"], plan["Wed"]["days"]) == (2, 1)
    assert (plan["Tue"]["covers"], plan["Tue"]["days"]) == (8, 2)                       # (11 + 4) / 2 = 7.5 -> 8
    assert plan["Tue"]["peak_hour"] == 12 and plan["Tue"]["peak_servers"] == 1
    # a one-day window is used as given
    assert A.whole_days(history, at(DAY, 4), at(DAY, 20)) == (at(DAY, 4), at(DAY, 20))


def test_peak_hour_tie_goes_to_the_hour_with_more_covers(conn):
    thu = dt.date(2026, 11, 12)
    with D.tx(conn):
        _party(conn, "L", 2, "done", at(thu, 13), "T1", None, at(thu, 13), at(thu, 13, 50))    # 1pm: 1 table, 2 covers
        _party(conn, "D", 6, "done", at(thu, 20), "T10", None, at(thu, 20), at(thu, 20, 50))   # 8pm: 1 table, 6 covers
    plan = A.staffing_plan(conn, at(thu, 4) - 86400, at(thu, 4) + 2 * 86400)
    assert plan["Thu"]["peak_hour"] == 20 and plan["Thu"]["peak_covers"] == 6.0


def test_fmt_hour_wraps_past_midnight():
    assert [A.fmt_hour(h) for h in (0, 1, 11, 12, 13, 23, 24, 25)] == ["12am", "1am", "11am", "12pm", "1pm", "11pm", "12am", "1am"]


def test_after_midnight_belongs_to_the_evening_before(conn):
    sat = dt.date(2026, 11, 14)
    sun = sat + dt.timedelta(days=1)
    with D.tx(conn):
        _party(conn, "N", 2, "done", at(sat, 23, 30), "T1", None, at(sat, 23, 30), at(sun, 0, 25))
    plan = A.staffing_plan(conn, at(sat, 4), at(sat, 4) + 3 * 86400)
    assert set(plan) == {"Sat"}                                               # not a "Sunday 12am" row
    assert [r["hour"] for r in plan["Sat"]["profile"]] == [23, 24]
    assert A.fmt_hour(plan["Sat"]["profile"][-1]["hour"] + 1) == "1am"
    assert A.weekday_name(at(sun, 0, 25), conn) == "Sat" and A.weekday_name(at(sun, 12), conn) == "Sun"
    assert A.shift_window(at(sun, 0, 25), conn)[0] == at(sat, 4)              # still Saturday's shift at 12:25am
    assert A.shift_window(at(sun, 12), conn) == (at(sun, 4), at(sun, 12) + 1)


# ---- 13. the restaurant's timezone, not the server's --------------------------

def test_day_and_hour_maths_ignore_the_process_timezone(history, monkeypatch):
    expected = (A.hourly_profile(history, *day_window()), A.shift_window(at(DAY, 13), history), A.kpis(history, *day_window()))
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        assert time.localtime(at(DAY, 12)).tm_hour == 5                        # the process clock really moved
        assert A.hourly_profile(history, *day_window())[0]["hour"] == 12
        assert (A.hourly_profile(history, *day_window()), A.shift_window(at(DAY, 13), history),
                A.kpis(history, *day_window())) == expected
        assert A.shift_window(at(DAY, 13))[0] == at(DAY, 4)                    # without a connection: the seed's timezone
        assert A.local(at(DAY, 12), history).hour == 12 and A.weekday_name(at(DAY, 12), history) == "Tue"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_timezone_and_hours_come_from_the_restaurant_record(conn):
    assert F.cfg(conn)["timezone"] == "America/Los_Angeles" and F.cfg(conn)["hours"] == {"open": "11:00", "close": "22:00"}
    cfg = {**F.cfg(conn), "timezone": "America/New_York", "hours": {"open": "17:00", "close": "01:00", "Mon": None}}
    D.set_meta(conn, "restaurant", cfg)
    assert A.local(at(DAY, 12), conn).hour == 15
    tue_ny = dt.datetime(2026, 11, 10, 4, tzinfo=ZoneInfo("America/New_York")).timestamp()
    assert A.open_hours(conn, tue_ny, tue_ny + 86400) == 8.0                   # 5pm to 1am
    assert A.open_hours(conn, tue_ny - 86400, tue_ny) == 0.0                   # closed on Monday
    # a record with neither setting, or a broken one, falls back safely
    D.set_meta(conn, "restaurant", {k: v for k, v in cfg.items() if k not in ("timezone", "hours")})
    assert str(A.tz(conn)) == "America/Los_Angeles" and A.open_hours(conn, at(DAY, 4), at(DAY, 4) + 86400) == 11.0
    D.set_meta(conn, "restaurant", {**cfg, "timezone": "Mars/Olympus", "hours": "all day"})
    assert str(A.tz(conn)) == "America/Los_Angeles" and A.open_hours(conn, at(DAY, 4), at(DAY, 4) + 86400) == 11.0


def test_revpash_outside_posted_hours_uses_hours_that_seated_someone(conn):
    with D.tx(conn):
        _party(conn, "late", 2, "done", at(DAY, 23), "T1", None, at(DAY, 23), at(DAY, 23, 40))
        _bill(conn, "late", [(None, 4800, 450, 0)], at(DAY, 23, 40))
    k = A.kpis(conn, at(DAY, 22, 30), at(DAY, 23, 59))
    assert (k["open_hours"], k["open_hours_basis"]) == (1.0, "observed") and k["revpash_cents"] == 100   # 4800 / 48 seats


# ---- 14. timer breaches and notifications are logged apart --------------------

def test_page_logs_kind_so_timers_and_notifications_can_be_told_apart(conn):
    N.page(conn, "a", "timer", "T1: uncleared 4 min", "T1", now=T0)
    N.page(conn, "b", "order", "T1 ordered", "T1", now=T0 + 1)
    N.page(conn, "c", "item_out", "86: salmon", title="Menu", now=T0 + 2)
    N.page(conn, "a", "timer", "T1: uncleared 5 min", "T1", now=T0 + 3)       # same key: not logged again
    ev = [json.loads(e["payload"]) | {"actor": e["actor"]} for e in D.rows(conn, "SELECT actor, payload FROM events WHERE type='alert' ORDER BY id")]
    assert [(e["kind"], e["timer"], e["actor"]) for e in ev] == [("timer", True, "floor_watch"), ("order", False, "notify"),
                                                                ("item_out", False, "notify")]
    k = A.kpis(conn, T0 - 10, T0 + 10)
    assert (k["alerts"], k["notifications"]) == (1, 2)


# ---- 17. the history simulator ------------------------------------------------

@pytest.fixture(scope="module")
def simulated():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import simulate_night
    c = D.connect(":memory:")
    D.seed(c)
    today = at(dt.date(2026, 12, 4), 0)
    stats = simulate_night.simulate(c, days=14, today_start=today)
    return c, stats, today


def test_simulated_large_tables_turn_slower(simulated):
    c, stats, today = simulated
    turn = A.kpis(c, today - 14 * 86400, today)["turn_by_seats"]
    assert 75 <= turn[6] <= 100 and 75 <= turn[8] <= 100
    assert turn[2] < turn[4] < turn[6] < turn[8]


def test_simulated_history_has_no_shows_and_consistent_money(simulated):
    c, stats, today = simulated
    k = A.kpis(c, today - 14 * 86400, today)
    assert stats["no_shows"] > 0 and k["no_shows"] == stats["no_shows"] and k["walkaways"] == stats["walkaways"]
    assert k["parties"] == stats["parties"]                       # no-shows and walkaways are not seated parties
    assert 0.02 < k["no_shows"] / k["quoted_parties"] < 0.10
    assert k["unitemised_cents"] == 0
    assert k["net_sales_cents"] + k["tax_cents"] + k["tips_cents"] == k["collected_cents"]
    assert abs(k["tax_cents"] / k["net_sales_cents"] - 0.09375) < 0.0005
    assert 2200 <= k["avg_check_per_cover_cents"] <= 4000          # $22 to $40 of food and drink a head
    assert k["notifications"] == 0 and k["alerts"] > 0             # the simulator only logs timer breaches
    held = D.rows(c, "SELECT status, seated_at FROM parties p JOIN events e ON e.entity=p.id WHERE e.type='no_show'")
    assert all(p["status"] == "left" and p["seated_at"] is None for p in held)


def test_simulated_quotes_come_from_the_real_quote_maths(simulated):
    c, stats, today = simulated
    quoted = D.rows(c, "SELECT quoted_lo, quoted_hi FROM parties WHERE quoted_hi IS NOT NULL")
    assert len(quoted) == stats["quotes"] > 100
    for q in quoted:                                               # every range is one W.quote_range can produce
        assert q["quoted_lo"] % 5 == 0 and q["quoted_hi"] % 5 == 0 and q["quoted_hi"] - q["quoted_lo"] >= 5
    k = A.kpis(c, today - 14 * 86400, today)
    assert k["quoted_parties"] == stats["quotes"] and 0.4 < k["quote_accuracy"] < 0.98


def test_simulated_staffing_plan_covers_every_weekday_with_two_whole_days(simulated):
    c, stats, today = simulated
    plan = A.staffing_plan(c, today + 15 * 3600 - 14 * 86400, today + 15 * 3600)     # asked at 3pm "today"
    assert list(plan) == A.DAYS and all(d["days"] == 2 for d in plan.values())
    assert sum(d["covers"] * 2 for d in plan.values()) == pytest.approx(A.kpis(c, today - 14 * 86400, today)["covers"], abs=7)
    assert plan["Fri"]["covers"] > plan["Mon"]["covers"] and plan["Fri"]["peak_servers"] == 3
