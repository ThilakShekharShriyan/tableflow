import pytest

from core import billing as B
from core import db as D
from core import floor as F
from core import menu as M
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


# ---- split math ------------------------------------------------------------

@pytest.mark.parametrize("total,weights", [(1000, [1, 1, 1]), (1, [1, 1, 1, 1]), (9999, [3, 2, 2]),
                                           (0, [1, 2]), (12345, [0, 0, 5]), (100, [0, 0])])
def test_allocate_sums_exactly(total, weights):
    parts = B.allocate(total, weights)
    assert sum(parts) == total and all(p >= 0 for p in parts)


def test_allocate_is_fair():
    assert sorted(B.allocate(1000, [1, 1, 1])) == [333, 333, 334]


# ---- seating ---------------------------------------------------------------

def test_ranker_prefers_smallest_fit(conn):
    ranked = F.rank_tables(conn, 2)
    assert ranked[0]["seats"] == 2 and ranked[0]["wasted"] == 0
    assert F.rank_tables(conn, 5)[0]["seats"] == 6
    assert F.rank_tables(conn, 9) == []


def test_servers_are_balanced(conn):
    servers = []
    for i, tid in enumerate(["T5", "T6", "T7"]):
        pid = W.join(conn, f"P{i}", 4, now=T0 + i)["party_id"]
        servers.append(F.assign_table(conn, pid, tid, now=T0 + 10 + i)["server_id"])
    assert len(set(servers)) == 3  # three parties, three different servers


def test_double_seat_is_rejected(conn):
    a = W.join(conn, "A", 2, now=T0)["party_id"]
    b = W.join(conn, "B", 2, now=T0)["party_id"]
    F.assign_table(conn, a, "T1", now=T0 + 1)
    with pytest.raises(F.FloorError):
        F.assign_table(conn, b, "T1", now=T0 + 2)
    assert D.one(conn, "SELECT status FROM parties WHERE id=?", b)["status"] == "waiting"


def test_party_too_big_for_table(conn):
    a = W.join(conn, "A", 5, now=T0)["party_id"]
    with pytest.raises(F.FloorError):
        F.assign_table(conn, a, "T1", now=T0 + 1)


def test_illegal_transition(conn):
    with pytest.raises(F.FloorError):
        F.mark(conn, "T1", "paid", "x", T0)


# ---- guest privacy ---------------------------------------------------------

def test_guest_sees_only_own_table(conn):
    F.join_by_code(conn, code(conn, "T1"), "addr_a", "Ann", T0)
    F.join_by_code(conn, code(conn, "T5"), "addr_b", "Bob", T0)
    va = F.guest_view(conn, "addr_a")
    assert va["table"]["id"] == "T1"
    assert "T5" not in str(va) and "Bob" not in str(va)
    assert F.guest_view(conn, "addr_nobody") is None


def test_bad_code_rejected(conn):
    with pytest.raises(F.FloorError):
        F.join_by_code(conn, "ZZZZZ", "addr_a", "Ann", T0)


def test_table_full(conn):
    c = code(conn, "T1")
    F.join_by_code(conn, c, "a1", "A", T0)
    F.join_by_code(conn, c, "a2", "B", T0)
    with pytest.raises(F.FloorError):
        F.join_by_code(conn, c, "a3", "C", T0)


# ---- menu ------------------------------------------------------------------

def test_allergen_lookup(conn):
    pad = M.item(conn, "m_padthai")
    assert M.check(pad, ["peanuts"])["verdict"] == "contains"
    assert M.check(pad, ["tree nuts"])["verdict"] == "may_contain"
    assert M.check(M.item(conn, "m_tacos"), ["milk"])["verdict"] == "clear"
    assert M.check(M.item(conn, "m_special"), ["milk"])["verdict"] == "unknown"  # never guess
    assert M.normalize_allergens(["Dairy", "gluten", "nuts", "banana"]) == ["milk", "wheat", "tree nuts", "peanuts"]


def test_item_out_blocks_order_and_auto_restores(conn):
    F.join_by_code(conn, code(conn, "T1"), "a1", "A", T0)
    M.set_out(conn, "m_salmon", "s_maya", "sold out", hours=1, now=T0)
    with pytest.raises(F.FloorError) as e:
        O.place_order(conn, "a1", [{"item_id": "m_salmon"}, {"item_id": "m_tacos"}], T0 + 60)
    assert "Grilled Salmon" in str(e.value)
    assert O.party_items(conn, F.guest_view(conn, "a1")["party"]["id"]) == []  # nothing half-ordered
    O.place_order(conn, "a1", [{"item_id": "m_salmon"}], T0 + 3700)  # an hour later it is back


# ---- full table lifecycle with bill split ----------------------------------

def seated_table(conn):
    c = code(conn, "T5")
    F.join_by_code(conn, c, "a1", "Ann", T0)
    F.join_by_code(conn, c, "a2", "Bob", T0 + 5)
    F.join_by_code(conn, c, "a3", "Cy", T0 + 9)
    O.place_order(conn, "a1", [{"item_id": "m_salmon"}, {"item_id": "m_guac", "shared": True}], T0 + 300)
    O.place_order(conn, "a2", [{"item_id": "m_tacos"}, {"item_id": "m_lemonade", "qty": 2}], T0 + 320)
    O.place_order(conn, "a3", [{"item_id": "m_sorbet"}], T0 + 340)
    return F.guest_view(conn, "a1")["party"]["id"]


@pytest.mark.parametrize("mode,custom", [("even", None), ("by_item", None), ("custom", "pct")])
def test_split_sums_to_total(conn, mode, custom):
    pid = seated_table(conn)
    if custom:
        ids = [g["id"] for g in F.guest_view(conn, "a1")["party"]["members"]]
        custom = {ids[0]: 50, ids[1]: 30, ids[2]: 20}
    bill = B.open_bill(conn, "a1", mode, 18.0, custom, now=T0 + 2000)
    assert bill["subtotal"] == 2800 + 1100 + 1800 + 1000 + 700
    assert sum(s["amount"] for s in bill["shares"]) == bill["total"]
    assert F.table(conn, "T5")["status"] == "check_requested"


def test_by_item_charges_each_guest_their_own(conn):
    seated_table(conn)
    bill = B.compute_shares(conn, F.guest_view(conn, "a1")["party"]["id"], "by_item", 0.0)
    sub = {s["name"]: s["subtotal"] for s in bill["shares"]}
    shared = B.allocate(1100, [1, 1, 1])  # guacamole split three ways
    assert sub["Ann"] == 2800 + shared[0] and sub["Bob"] == 2800 + shared[1] and sub["Cy"] == 700 + shared[2]


def test_custom_must_total_100(conn):
    pid = seated_table(conn)
    with pytest.raises(F.FloorError):
        B.compute_shares(conn, pid, "custom", 18.0, {"x": 10})


def test_paid_table_goes_dirty_then_clean_then_available(conn):
    pid = seated_table(conn)
    B.open_bill(conn, "a1", "even", 20.0, now=T0 + 2000)
    members = F.guest_view(conn, "a1")["party"]["members"]
    r1 = B.pay(conn, pid, members[0]["id"], "card", "guest", T0 + 2100)
    assert not r1["closed"] and F.table(conn, "T5")["status"] == "check_requested"
    with pytest.raises(F.FloorError):  # no double payment
        B.pay(conn, pid, members[0]["id"], "card", "guest", T0 + 2101)
    B.pay(conn, pid, members[1]["id"], "card", "guest", T0 + 2110)
    r3 = B.pay(conn, pid, members[2]["id"], "card", "guest", T0 + 2120)
    assert r3["closed"] and F.table(conn, "T5")["status"] == "dirty"
    assert F.guest_view(conn, "a1") is None  # guests are detached once the table closes
    old = code(conn, "T5")
    with pytest.raises(F.FloorError):  # nobody can join a table that is being reset
        F.join_by_code(conn, old, "new", "N", T0 + 2130)
    F.clean_table(conn, "T5", "s_ana", T0 + 2400)
    t = F.table(conn, "T5")
    assert t["status"] == "available" and t["party_id"] is None and t["join_code"] != old
    with pytest.raises(F.FloorError):  # double tap on Clean
        F.clean_table(conn, "T5", "s_ana", T0 + 2401)


def test_ordering_resets_stale_bill(conn):
    seated_table(conn)
    B.open_bill(conn, "a1", "even", 18.0, now=T0 + 2000)
    O.place_order(conn, "a3", [{"item_id": "m_flan"}], T0 + 2050)
    assert B.my_share(conn, "a1") is None and F.table(conn, "T5")["status"] == "ordered"


# ---- service requests ------------------------------------------------------

def test_request_lifecycle(conn):
    F.join_by_code(conn, code(conn, "T1"), "a1", "A", T0)
    r = O.raise_request(conn, "a1", "water", now=T0 + 10)
    assert O.raise_request(conn, "a1", "water", now=T0 + 20)["duplicate"]
    O.raise_request(conn, "a1", "problem", "cold food", now=T0 + 30)
    q = O.open_requests(conn, T0 + 200)
    assert q[0]["type"] == "problem" and len(q) == 2  # urgent first, duplicate collapsed
    O.ack_request(conn, r["id"], "s_ana", T0 + 60)
    with pytest.raises(F.FloorError):
        O.ack_request(conn, r["id"], "s_dev", T0 + 61)
    O.resolve_request(conn, r["id"], "s_ana", T0 + 90)
    assert len(O.open_requests(conn, T0 + 200)) == 1


# ---- waitlist --------------------------------------------------------------

def fill(conn, ids, start):
    for i, tid in enumerate(ids):
        seats = F.table(conn, tid)["seats"]
        pid = W.join(conn, f"F{tid}", seats, now=start)["party_id"]
        F.assign_table(conn, pid, tid, now=start + i)


def test_quote_zero_when_table_free(conn):
    assert W.quote(conn, 2, T0)["hi"] == 0


def test_quote_grows_with_queue_and_is_a_range(conn):
    fill(conn, ["T1", "T2", "T3", "T4"], T0)
    for tid in ["T5", "T6", "T7", "T8", "T9"]:
        fill(conn, [tid], T0)
    now = T0 + 600
    q1 = W.quote(conn, 2, now)
    assert q1["lo"] < q1["hi"] and q1["hi"] > 0
    for i in range(6):
        W.join(conn, f"W{i}", 2, now=now + i)
    q2 = W.quote(conn, 2, now + 10)
    assert q2["est"] > q1["est"]


def test_impossible_party_refused(conn):
    with pytest.raises(F.FloorError):
        W.join(conn, "Huge", 12, now=T0)


def test_best_fit_prefers_fit_over_small_wait_gap(conn):
    W.join(conn, "Two", 2, now=T0)
    W.join(conn, "Four", 4, now=T0 + 120)
    assert W.best_fit(conn, "T5", T0 + 600)["name"] == "Four"   # 4-top goes to the party of 4
    assert W.best_fit(conn, "T1", T0 + 600)["name"] == "Two"


def test_waiting_guest_sees_only_own_assignment(conn):
    fill(conn, ["T1", "T2", "T3", "T4"], T0)
    W.join(conn, "Rivera", 2, source="guest", guest_addr="g1", now=T0 + 60)
    st = W.guest_status(conn, "g1", T0 + 120)
    assert st["position"] == 1 and "table" not in st
    pid = st["party_id"]
    for tid in ["T1"]:
        F.mark(conn, tid, "dirty", "s", T0 + 200)
        F.clean_table(conn, tid, "s", T0 + 300)
    F.assign_table(conn, pid, "T1", hold=True, now=T0 + 310)
    st = W.guest_status(conn, "g1", T0 + 320)
    assert st["table"]["id"] == "T1" and "T2" not in str(st)
    F.join_by_code(conn, st["table"]["join_code"], "g1", "Rivera", T0 + 400)
    assert F.table(conn, "T1")["status"] == "seated"


def test_floor_flags(conn):
    F.join_by_code(conn, code(conn, "T1"), "a1", "A", T0)
    snap = {t["id"]: t for t in F.floor_snapshot(conn, T0 + 6 * 60)}
    assert any("no waiter" in f for f in snap["T1"]["flags"])
    assert snap["T2"]["flags"] == [] and snap["T2"]["free_in_min"] == 0
