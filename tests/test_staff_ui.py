"""Staff console cards: what each role sees and taps. Driven through
staff_logic.handle against an in-memory database; every card is validated."""

import asyncio
import json
import os

import pytest

from agents import guest_logic as G
from agents import staff_logic as S
from core import db as D
from core import floor as F
from core import notify as N
from core import orders as O
from test_story import _buttons, card, check_card

T0 = 1_800_000_000.0
MIN = 60


@pytest.fixture
def conn():
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    N.sent.clear()
    return c


def staff(conn, addr, text, now):
    r, fx = S.handle(conn, addr, text if isinstance(text, str) else json.dumps(text), now)
    check_card(r)
    return r


def login(conn, now=T0):
    for addr, pin in (("mgr", "9001"), ("host", "2002"), ("ana", "3003"), ("dev", "4004")):
        assert "Signed in" in staff(conn, addr, f"login PASEO {pin}", now).text


def seat(conn, size, now, name=""):
    """Walk-in through the console: size tap, then the best-fit table. Returns the table id."""
    r = staff(conn, "host", {"action": "tf_seat_find", "size": str(size), "name": name}, now)
    sel = card(r)["items"][0]["primary_cta"]["selection"]
    staff(conn, "host", sel, now)
    return sel["table_id"]


def join(conn, tid, addr, now):
    G.handle(conn, addr, f"join {F.table(conn, tid)['join_code']}", now)


def nodes(reply, type_):
    out = []

    def walk(n):
        if isinstance(n, dict):
            if n.get("type") == type_:
                out.append(n)
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(card(reply))
    return out


def actions(reply):
    return [b["action"]["selection"] for b in _buttons(card(reply))]


def primary(reply):
    return [b["label"] for b in _buttons(card(reply)) if b.get("primary")]


# ---- alerts ----------------------------------------------------------------

def test_duplicate_alerts_collapse_to_one_line_per_table(conn):
    login(conn)
    tid = seat(conn, 4, T0, "Rivera")
    join(conn, tid, "g1", T0 + 10)
    staff(conn, "mgr", f"order taken {tid}", T0 + 20)
    req = O.raise_request(conn, "g1", "water", now=T0 + 30)
    # what the page log looks like after 14 minutes: the same request four times, plus a join
    for i, (key, kind, msg) in enumerate([
            (f"req:{req['id']}", "request", f"{tid}: Water / refill"),
            (f"req:{req['id']}:late", "timer", f"{tid}: Water / refill unanswered for 3 min"),
            (f"req:{req['id']}:late:esc", "timer", f"{tid}: Water / refill unanswered for 13 min - MANAGER"),
            (f"timer:{tid}:request_open:1", "timer", f"{tid}: request open 14 min"),
            (f"guest_joined:{tid}:1", "guest_joined", f"Guest 1 joined {tid} (1 at the table)")]):
        conn.execute("INSERT INTO alerts (key, ts, kind, table_id, message) VALUES (?,?,?,?,?)",
                     (key, T0 + 14 * MIN + i, kind, tid, msg))
    r = staff(conn, "mgr", "home", T0 + 30 + 14 * MIN)
    danger = [b["label"] for b in nodes(r, "badge") if b["variant"] == "danger"]
    assert danger == [f"{tid} · Water · 14m"]
    assert {"action": "tf_ack", "req_id": req["id"]} in actions(r)
    info = [b["label"] for b in nodes(r, "badge") if b["variant"] == "info"]
    assert f"Guest 1 joined {tid} (1 at the table)" in info  # a join is a note, not an alert
    assert "MANAGER" not in json.dumps(card(r)) and "unanswered" not in r.text
    assert r.text == f"1 occupied · 11 free · 1 request. Worst: {tid} water 14m."
    # the note is shown once; the alert stays until someone acts on it
    r = staff(conn, "mgr", "home", T0 + 31 + 14 * MIN)
    assert "joined" not in json.dumps(card(r)) and f"{tid} · Water · 14m" in json.dumps(card(r), ensure_ascii=False)
    r = staff(conn, "mgr", {"action": "tf_ack", "req_id": req["id"]}, T0 + 32 + 14 * MIN)
    r = staff(conn, "mgr", "home", T0 + 33 + 14 * MIN)
    assert not [b for b in nodes(r, "badge") if b["variant"] == "danger"] and "Worst" not in r.text


def test_home_shows_at_most_three_alerts(conn):
    login(conn)
    for i in range(5):
        tid = seat(conn, 2 if i < 4 else 4, T0 + i)
        join(conn, tid, f"g{i}", T0 + 10)
        O.raise_request(conn, f"g{i}", "water", now=T0 + 20 + i)
    r = staff(conn, "mgr", "home", T0 + 4 * MIN)
    acks = [a for a in actions(r) if a["action"] == "tf_ack"]
    assert len(acks) == 3 and "+2 more" in json.dumps(card(r))
    assert "(+4 more)" in r.text and "help" not in r.text.lower() and "Commands" not in r.text
    r = staff(conn, "mgr", "help", T0 + 4 * MIN)
    assert "Commands:" in r.text and "tf_" not in r.text


# ---- roles -----------------------------------------------------------------

def test_host_and_server_homes_differ(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    server_id = F.table(conn, tid)["server_id"]
    mine, other = ("ana", "dev") if server_id == "s_ana" else ("dev", "ana")
    join(conn, tid, "g1", T0 + 10)
    O.raise_request(conn, "g1", "water", now=T0 + 20)
    now = T0 + 6 * MIN  # the request is late and nobody has taken an order

    host = staff(conn, "host", "home", now)
    assert primary(host) == ["Seat a party"]
    assert not [b for b in nodes(host, "badge") if b["variant"] == "danger"]  # nothing a host can act on
    assert not {"tf_ack", "tf_ordered", "tf_reqs", "tf_86"} & {a["action"] for a in actions(host)}
    assert "Worst" not in host.text and "request" not in host.text

    srv = staff(conn, mine, "home", now)
    assert primary(srv) == ["Requests (1)"]
    assert [b["label"] for b in nodes(srv, "badge") if b["variant"] == "danger"] == [f"{tid} · Water · 6m · +1 more"]
    assert "tf_ack" in {a["action"] for a in actions(srv)} and "tf_seat_form" not in {a["action"] for a in actions(srv)}
    assert f"Worst: {tid} water 6m" in srv.text

    colleague = staff(conn, other, "home", now)  # not their table
    assert not [b for b in nodes(colleague, "badge") if b["variant"] == "danger"] and "Worst" not in colleague.text

    mgr = staff(conn, "mgr", "home", now)
    assert primary(mgr) == ["Floor"] and f"Worst: {tid} water 6m" in mgr.text

    # a table left uncleaned is something the host can act on
    staff(conn, "mgr", {"action": "tf_clear_confirm", "table_id": tid}, now)
    host = staff(conn, "host", "home", now + 5 * MIN)
    assert [b["label"] for b in nodes(host, "badge") if b["variant"] == "danger"] == [f"{tid} · Not cleaned · 5m"]
    assert {"action": "tf_clean", "table_id": tid} in actions(host)


# ---- floor -----------------------------------------------------------------

def test_floor_rows_keep_seat_counts_and_open_buttons(conn):
    login(conn)
    tid = seat(conn, 4, T0, "Rivera")
    join(conn, tid, "g1", T0 + 10)
    O.raise_request(conn, "g1", "water", now=T0 + 20)
    r = staff(conn, "mgr", "floor", T0 + 2 * MIN)
    lines = r.text.split("\n")
    server = F.floor_snapshot(conn, T0)[[t["id"] for t in F.floor_snapshot(conn, T0)].index(tid)]["server"]
    assert lines[1] == f"{tid} · Rivera x4 · Seated 2m · {server} · 1 req"
    assert "Window · Free: T1 (2) T2 (2) T3 (2) T4 (2)" in lines
    assert "Patio · Free: T9 (4) T10 (6) T11 (6) T12 (8)" in lines
    texts = [t["value"] for t in nodes(r, "text")]
    assert "Window · Free: T1 (2) T2 (2) T3 (2) T4 (2)" in texts
    assert "Free  Free" not in json.dumps(card(r)) and "request(s)" not in r.text and "!!" not in r.text
    # the occupied table opens in one tap; the dropdown is for free tables only
    assert {"action": "tf_table", "table_id": tid} in actions(r)
    select = nodes(r, "input")[0]
    assert tid not in [o["value"] for o in select["options"]] and len(select["options"]) == 11
    assert not select.get("required")
    r = staff(conn, "mgr", {"action": "tf_table", "table_id": tid, "table": ""}, T0 + 2 * MIN)
    assert f"Table {tid}" in json.dumps(card(r))


def test_floor_map_has_a_real_status_per_table(conn):
    login(conn)
    a, b = seat(conn, 2, T0), seat(conn, 4, T0)
    staff(conn, "mgr", {"action": "tf_clear_confirm", "table_id": b}, T0 + 10)
    r = staff(conn, "mgr", "map", T0 + 20)
    status = {x["value"]: x["status"] for x in nodes(r, "resource_picker")[0]["resources"]}
    assert status[a] == "unavailable" and status[b] == "blocked" and status["T12"] == "available"
    assert set(status.values()) <= {"available", "unavailable", "blocked"}
    # tables that cannot be tapped on the map get their own button
    assert {"action": "tf_table", "table_id": a} in actions(r) and {"action": "tf_clean", "table_id": b} in actions(r)


# ---- table card ------------------------------------------------------------

def order(conn, addr, now):
    O.place_order(conn, addr, [{"item_id": "m_tacos", "qty": 2}, {"item_id": "m_guac", "qty": 1}], now)
    return 2 * 1800 + 1100


def test_settle_needs_confirmation_and_shows_unpaid(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    join(conn, tid, "g1", T0 + 10)
    subtotal = order(conn, "g1", T0 + 60)
    due = subtotal + round(subtotal * 0.09375)
    r = staff(conn, "mgr", tid, T0 + 120)
    assert "2x Carne Asada Tacos" in [t["value"] for t in nodes(r, "text")]  # the order is a list, one dish per line
    sel = next(a for a in actions(r) if a["action"] == "tf_settle")
    r = staff(conn, "mgr", sel, T0 + 130)
    assert r.kind == "review" and F.table(conn, tid)["status"] == "ordered"
    assert {"label": "Unpaid", "value": f"${due / 100:,.2f}"} in card(r)["summary_rows"]
    assert f"${due / 100:,.2f}" in r.text and "tf_" not in r.text
    assert not D.rows(conn, "SELECT 1 FROM payments WHERE status='paid'")
    back = staff(conn, "mgr", card(r)["reject_cta"]["selection"], T0 + 135)
    assert F.table(conn, tid)["status"] == "ordered" and f"Table {tid}" in json.dumps(card(back))
    r = staff(conn, "mgr", card(r)["approve_cta"]["selection"], T0 + 140)
    assert F.table(conn, tid)["status"] == "dirty" and f"${due / 100:,.2f}" in r.text
    assert sum(p["amount_cents"] for p in D.rows(conn, "SELECT amount_cents FROM payments WHERE status='paid'")) == due
    r = staff(conn, "mgr", {"action": "tf_settle_confirm", "table_id": tid}, T0 + 150)  # double tap
    assert "no party" in r.text and F.table(conn, tid)["status"] == "dirty"


def test_clear_needs_confirmation_and_typed_yes_confirms(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    join(conn, tid, "g1", T0 + 10)
    subtotal = order(conn, "g1", T0 + 60)
    due = f"${(subtotal + round(subtotal * 0.09375)) / 100:,.2f}"
    r = staff(conn, "mgr", f"clear {tid}", T0 + 120)
    assert r.kind == "review" and F.table(conn, tid)["status"] == "ordered"
    assert due in r.text and "stay unpaid" in r.text
    assert card(r)["approve_cta"]["selection"] == {"action": "tf_clear_confirm", "table_id": tid}
    # anything else in between cancels the pending confirmation
    staff(conn, "mgr", "floor", T0 + 125)
    staff(conn, "mgr", "yes", T0 + 126)
    assert F.table(conn, tid)["status"] == "ordered"
    staff(conn, "mgr", f"clear {tid}", T0 + 130)
    r = staff(conn, "mgr", "yes", T0 + 131)
    assert F.table(conn, tid)["status"] == "dirty" and "cleared" in r.text
    assert not D.rows(conn, "SELECT 1 FROM payments WHERE status='paid'")


def test_table_card_lists_requests_with_done(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    join(conn, tid, "g1", T0 + 10)
    req = O.raise_request(conn, "g1", "water", now=T0 + 20)
    r = staff(conn, "mgr", tid, T0 + 5 * MIN)
    assert "Water · 5m" in [b["label"] for b in nodes(r, "badge")]
    done = {"action": "tf_resolve", "req_id": req["id"], "table_id": tid}
    assert done in actions(r) and {**done, "action": "tf_ack"} in actions(r)
    r = staff(conn, "mgr", done, T0 + 6 * MIN)
    assert f"Table {tid}" in json.dumps(card(r)) and not O.open_requests(conn)  # stays on the table card
    assert "tf_resolve" not in {a["action"] for a in actions(r)}
    # a host sees the request but has no buttons for it
    O.raise_request(conn, "g1", "cutlery", now=T0 + 7 * MIN)
    r = staff(conn, "host", tid, T0 + 8 * MIN)
    assert "Cutlery · 1m" in [b["label"] for b in nodes(r, "badge")]
    assert not {"tf_ack", "tf_resolve"} & {a["action"] for a in actions(r)}


def test_order_taken_moves_the_table_and_stops_the_timer(conn):
    login(conn)
    tid = seat(conn, 2, T0)
    snap = {t["id"]: t for t in F.floor_snapshot(conn, T0 + 6 * MIN)}
    assert any("no waiter" in f for f in snap[tid]["flags"])
    r = staff(conn, "ana", tid, T0 + 6 * MIN)
    sel = next(a for a in actions(r) if a["action"] == "tf_ordered")
    assert primary(r) == ["Order taken"]
    r = staff(conn, "ana", sel, T0 + 6 * MIN)
    assert F.table(conn, tid)["status"] == "ordered" and "order taken" in r.text
    assert primary(r) == ["Mark served"]
    snap = {t["id"]: t for t in F.floor_snapshot(conn, T0 + 30 * MIN)}
    assert snap[tid]["flags"] == []
    r = staff(conn, "ana", sel, T0 + 7 * MIN)  # double tap: nothing changes, plain explanation
    assert F.table(conn, tid)["status"] == "ordered" and "does not apply" in r.text


# ---- walk-ins --------------------------------------------------------------

def test_walk_in_creates_no_party_until_the_table_is_confirmed(conn):
    login(conn)
    r = staff(conn, "host", "seat", T0)
    sizes = [a["size"] for a in actions(r) if a["action"] == "tf_seat_find"]
    assert sizes == [str(n) for n in range(1, 9)]
    assert not any(i.get("required") for i in nodes(r, "input"))  # the name is optional
    r = staff(conn, "host", {"action": "tf_seat_find", "size": "4", "name": ""}, T0 + 5)
    assert r.kind == "carousel" and "Walk-in" in r.text and "tf_" not in r.text
    assert len({i["subtitle"] for i in card(r)["items"]}) == 1  # no server repeated on every item
    assert D.rows(conn, "SELECT id FROM parties") == []  # abandoning here leaves no ghost party
    staff(conn, "host", "home", T0 + 10)
    assert D.rows(conn, "SELECT id FROM parties") == []
    sel = card(r)["items"][0]["primary_cta"]["selection"]
    done = staff(conn, "host", sel, T0 + 20)
    parties = D.rows(conn, "SELECT name, size, status FROM parties")
    assert parties == [{"name": "Walk-in", "size": 4, "status": "seated"}]
    assert F.table(conn, sel["table_id"])["status"] == "seated" and "waited" not in done.text
    r = staff(conn, "host", sel, T0 + 21)  # double tap
    assert "no longer free" in r.text and len(D.rows(conn, "SELECT id FROM parties")) == 1


def test_walk_in_by_text_and_full_house(conn):
    login(conn)
    r = staff(conn, "host", "seat 2", T0)
    assert r.kind == "carousel"
    r = staff(conn, "host", "T1", T0 + 1)  # typed reply to the carousel
    assert F.table(conn, "T1")["status"] == "seated"
    assert staff(conn, "host", "T2", T0 + 2).kind == "custom" and F.table(conn, "T2")["status"] == "available"
    for i in range(2):
        seat(conn, 8 if i == 0 else 6, T0 + 3)
    seat(conn, 6, T0 + 4)
    r = staff(conn, "host", "seat Okafor 6", T0 + 10)
    assert "No free table fits a party of 6" in r.text and D.one(conn, "SELECT COUNT(*) AS c FROM parties WHERE status='waiting'")["c"] == 0
    add = next(a for a in actions(r) if a["action"] == "tf_wl_add")
    r = staff(conn, "host", add, T0 + 11)
    staff(conn, "host", add, T0 + 12)  # double tap does not queue them twice
    waiting = D.rows(conn, "SELECT name, size FROM parties WHERE status='waiting'")
    assert waiting == [{"name": "Okafor", "size": 6}] and "waitlist at #1" in r.text


def test_next_party_card_hides_a_zero_wait(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    for t in ("T6", "T7", "T8", "T9"):
        seat(conn, 4, T0)
    G.handle(conn, "w1", json.dumps({"action": "tf_wl_join", "name": "Okafor", "size": "4", "needs": "none"}), T0 + 100)
    staff(conn, "host", {"action": "tf_clear_confirm", "table_id": tid}, T0 + 100)
    r = staff(conn, "host", f"clean {tid}", T0 + 110)
    assert r.kind == "review" and "Okafor" in r.text
    labels = [x["label"] for x in card(r)["summary_rows"]]
    assert "Waited" not in labels and "0 min" not in r.text and "0-0" not in json.dumps(card(r))


# ---- sign-in ---------------------------------------------------------------

def test_login_prompt_does_not_reveal_the_code(conn):
    r = staff(conn, "x", "hi", T0)
    assert "PASEO" not in r.text.upper().replace("PASEO KITCHEN", "") and "PASEO" not in json.dumps(card(r)).replace("Paseo Kitchen", "")
    assert "1234" not in r.text


def test_global_login_lockout_across_addresses(conn):
    for i in range(S.GLOBAL_FAILS):  # each address stays under its own limit
        r = staff(conn, f"attacker{i}", f"login PASEO {1000 + i}", T0 + i)
        assert "Wrong" in r.text
    r = staff(conn, "fresh", "login PASEO 9001", T0 + 20)
    assert "paused" in r.text and r.kind == "form" and "Signed in" not in r.text
    assert D.get_session(conn, "staff", "fresh").get("staff_id") is None
    r = staff(conn, "fresh", "login PASEO 9001", T0 + 20 + S.GLOBAL_LOCK + 1)
    assert "Signed in as Maya" in r.text


def test_spread_out_failures_do_not_lock_everyone(conn):
    for i in range(S.GLOBAL_FAILS + 5):
        staff(conn, f"typo{i}", "login PASEO 1111", T0 + i * (S.GLOBAL_WINDOW / 5))
    assert "Signed in" in staff(conn, "fresh", "login PASEO 9001", T0 + 20 * S.GLOBAL_WINDOW).text


def test_per_address_lockout_still_applies(conn):
    for i in range(S.ADDR_FAILS):
        staff(conn, "a", "login PASEO 1111", T0 + i)
    assert "Too many wrong attempts" in staff(conn, "a", "login PASEO 9001", T0 + 10).text
    assert "Signed in" in staff(conn, "b", "login PASEO 9001", T0 + 10).text  # others are unaffected
    assert "Signed in" in staff(conn, "a", "login PASEO 9001", T0 + 10 + S.ADDR_LOCK + 1).text


def test_session_expires_after_12_hours(conn):
    staff(conn, "mgr", "login PASEO 9001", T0)
    r = staff(conn, "mgr", "floor", T0 + S.SESSION_TTL - 60)
    assert r.kind == "custom" and "Floor" in r.text
    r = staff(conn, "mgr", "floor", T0 + S.SESSION_TTL + 60)
    assert r.kind == "form" and "expired" in r.text
    assert D.get_session(conn, "staff", "mgr").get("staff_id") is None
    r = staff(conn, "mgr", {"action": "tf_clear_confirm", "table_id": "T1"}, T0 + S.SESSION_TTL + 70)
    assert r.kind == "form"
    assert "Signed in" in staff(conn, "mgr", "login PASEO 9001", T0 + S.SESSION_TTL + 80).text


def test_errors_are_logged_not_echoed(conn, monkeypatch, caplog):
    staff(conn, "mgr", "login PASEO 9001", T0)

    def boom(*a, **k):
        raise RuntimeError("no such column: secret_detail")
    monkeypatch.setattr(S, "floor_card", boom)
    with caplog.at_level("ERROR", logger="tableflow.staff"):
        r = staff(conn, "mgr", "floor", T0 + 5)
    assert "secret_detail" not in r.text and "RuntimeError" not in r.text and "went wrong" in r.text
    assert "secret_detail" in caplog.text


def test_no_internal_action_names_in_text(conn):
    login(conn)
    tid = seat(conn, 4, T0)
    join(conn, tid, "g1", T0 + 10)
    O.raise_request(conn, "g1", "water", now=T0 + 20)
    for cmd in ("home", "help", "floor", "map", tid, "requests", "seat", "seat 2", "86 salmon", f"settle {tid}",
                f"clear {tid}", "menu", "waitlist", "dirty"):
        r = staff(conn, "mgr", cmd, T0 + 5 * MIN)
        assert "tf_" not in r.text and "party_" not in r.text and "req_" not in r.text, (cmd, r.text)
    r = staff(conn, "mgr", "86 salmon", T0 + 5 * MIN)
    r = staff(conn, "mgr", "yes", T0 + 5 * MIN)
    assert "marked out" in r.text


# ---- floor watch -----------------------------------------------------------

def test_floor_watch_sends_each_breach_once_and_retries_failures(conn):
    for k in ("GUEST_AGENT_SEED", "STAFF_AGENT_SEED", "WATCH_AGENT_SEED"):
        os.environ.setdefault(k, f"test seed for {k} that is long enough")
    asyncio.set_event_loop(asyncio.new_event_loop())  # Agent() needs one at import; earlier tests may have closed theirs
    from agents import floor_watch as FW

    login(conn)
    for i in (1, 2):
        tid = seat(conn, 2, T0)
        staff(conn, "mgr", f"order taken {tid}", T0 + 5)
        join(conn, tid, f"g{i}", T0 + 10)
        O.raise_request(conn, f"g{i}", "water", now=T0 + 20)
    events = FW.overdue(conn, T0 + 20 + 4 * MIN)
    assert len(events) == 2
    late = events[0].key
    assert FW.unsent(events, {}) == events
    # one page was delivered, the other send failed: only the failed one is tried again
    sent = FW.remember(events, {}, {late}, T0)
    assert FW.unsent(events, sent) == [events[1]]
    sent = FW.remember(events, sent, {events[1].key}, T0)
    assert FW.unsent(FW.overdue(conn, T0 + 20 + 5 * MIN), sent) == []  # still open, nothing is repeated
    # both requests escalate: one more page each, then quiet again
    events = FW.overdue(conn, T0 + 20 + 7 * MIN)
    assert sorted(e.key for e in FW.unsent(events, sent)) == sorted(k + ":esc" for k in sent)
    sent = FW.remember(events, sent, {e.key for e in events}, T0)
    assert FW.unsent(FW.overdue(conn, T0 + 20 + 9 * MIN), sent) == []
    # once handled, the record forgets them
    staff(conn, "mgr", "done T1", T0 + 20 + 10 * MIN)
    staff(conn, "mgr", "done T2", T0 + 20 + 10 * MIN)
    assert FW.remember(FW.overdue(conn, T0 + 20 + 10 * MIN), sent, set(), T0) == {}
