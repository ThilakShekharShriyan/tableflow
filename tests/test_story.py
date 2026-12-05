"""End-to-end story through both agents' logic, with every card validated."""

import json

import pytest

from agents import guest_logic as G
from agents import staff_logic as S
from agents.common import parse_selection
from core import db as D
from core import floor as F
from core import notify as N

T0 = 1_800_000_000.0
MAX_DEPTH = 8


@pytest.fixture
def conn():
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    N.sent.clear()
    return c


def depth(node, d=1):
    kids = []
    if isinstance(node, dict):
        kids = list(node.get("children", []) or [])
        for it in node.get("items", []) or []:
            if isinstance(it, dict):
                kids += it.get("children", []) or []
    return max([d] + [depth(k, d + 1) for k in kids if isinstance(k, dict)])


def check_card(reply):
    """The rules ASI:One enforces; a card that breaks them silently degrades to text."""
    assert reply.text and len(reply.text) > 3
    if not reply.kind:
        return
    msg = reply.message()
    meta = msg.content[1].metadata
    assert meta["card_protocol_version"] == "1" and meta["requires_card_interaction"] == "true"
    assert all(isinstance(v, str) for v in meta.values())
    assert len(meta["card_payload"].encode()) < 64_000
    p = json.loads(meta["card_payload"])
    if reply.kind == "custom":
        assert set(p) == {"root"} and depth(p["root"]) <= MAX_DEPTH
        _walk(p["root"])
    elif reply.kind == "form":
        assert p["fields"] and p["submit_cta"]["selection"]["action"]
        for f in p["fields"]:
            assert f["kind"] in ("text", "number", "email", "select", "checkbox")
            assert f["kind"] != "select" or f["options"]
    elif reply.kind == "review":
        assert p["summary_rows"] and p["approve_cta"]["selection"] and p["reject_cta"]["selection"]
    elif reply.kind == "carousel":
        assert p["items"] and all(i["primary_cta"]["selection"]["action"] for i in p["items"])
    else:
        raise AssertionError(reply.kind)


def _walk(n):
    t = n["type"]
    assert t in ("section", "group", "divider", "text", "heading", "image", "badge", "button", "input", "list",
                 "resource_picker", "choice_grid", "accordion", "video"), t
    if t == "button":
        assert n["action"]["selection"]["action"].startswith("tf_")
    if t == "input" and n["kind"] in ("select", "multiselect"):
        assert n["options"], n
    if t == "group":
        assert n["direction"] in ("row", "column") and n["children"]
    if t in ("text", "heading"):
        assert n["value"]
    if t == "image":
        assert n["src"].startswith("https://")
    for c in n.get("children", []) or []:
        _walk(c)


def guest(conn, addr, text, now):
    r, fx = G.handle(conn, addr, text if isinstance(text, str) else json.dumps(text), now)
    check_card(r)
    return r, fx


def staff(conn, addr, text, now):
    r, fx = S.handle(conn, addr, text if isinstance(text, str) else json.dumps(text), now)
    check_card(r)
    return r, fx


def card(reply):
    return json.loads(reply.message().content[1].metadata["card_payload"])


def test_full_evening(conn):
    t = T0
    # --- staff must sign in; a guest cannot use the console -----------------
    r, _ = staff(conn, "host", "floor", t)
    assert r.kind == "form" and "Sign in" in r.text or "sign in" in r.text.lower()
    r, _ = staff(conn, "host", {"action": "tf_login", "code": "paseo", "pin": "0000"}, t)
    assert "Wrong" in r.text
    r, _ = staff(conn, "host", {"action": "tf_login", "code": "PASEO", "pin": "2002"}, t)
    assert "Leo" in r.text
    r, _ = staff(conn, "host", {"action": "tf_stats"}, t)  # host is not a manager
    assert "cannot do that" in r.text
    r, _ = staff(conn, "host", {"action": "tf_86"}, t)
    assert "cannot do that" in r.text

    # --- host seats a walk-in party of 3: best fit is a 4-top ---------------
    r, _ = staff(conn, "host", "seat Rivera 3", t)
    assert r.kind == "carousel"
    first = card(r)["items"][0]
    assert first["id"] == "T5" and "Best fit" in str(first["badges"])
    r, _ = staff(conn, "host", first["primary_cta"]["selection"], t + 5)
    assert F.table(conn, "T5")["status"] == "seated"
    code = F.table(conn, "T5")["join_code"]
    assert code in r.text

    # --- guests join by table code -----------------------------------------
    r, fx = guest(conn, "ann", "hi", t + 10)
    assert "code" in r.text.lower() and "T5" not in r.text
    r, fx = guest(conn, "ann", {"action": "tf_join", "code": code.lower(), "name": "ann"}, t + 20)
    assert "Table T5" in r.text and fx[0]["kind"] == "guest_joined"
    r, _ = guest(conn, "bob", f"join {code}", t + 30)
    assert "Ann" in r.text and "first name" in r.text  # a typed join asks for a name once
    r, _ = guest(conn, "eve", "join ZZZZZ", t + 31)
    assert "not valid" in r.text

    # --- allergens: deterministic answers ----------------------------------
    r, _ = guest(conn, "ann", "does the pad thai have peanuts?", t + 40)
    assert r.text.startswith("Not safe:") and "peanuts" in r.text
    r, _ = guest(conn, "ann", "what's in the chef's special", t + 41)
    assert "can't confirm" in r.text and "won't guess" in r.text
    r, _ = guest(conn, "ann", {"action": "tf_prefs_save", "avoid": ["peanuts", "shellfish"], "diets": []}, t + 50)
    opts = json.dumps(card(r))  # each dish that can be ordered has a quantity input named qty_<id>
    assert "qty_m_padthai" not in opts and "qty_m_calamari" not in opts and "qty_m_special" not in opts and "qty_m_salmon" in opts

    # --- manager marks salmon out; the guest menu changes immediately -------
    staff(conn, "mgr", {"action": "tf_login", "code": "PASEO", "pin": "9001"}, t + 55)
    r, _ = staff(conn, "mgr", "86 salmon", t + 56)
    assert r.kind == "review"
    r, _ = staff(conn, "mgr", card(r)["approve_cta"]["selection"], t + 57)
    assert "marked out" in r.text
    r, _ = guest(conn, "ann", "menu", t + 60)
    assert "Sold out right now: Grilled Salmon" in r.text
    r, _ = guest(conn, "ann", "is the salmon still available?", t + 61)
    assert "sold out" in r.text

    # --- ordering ------------------------------------------------------------
    r, _ = guest(conn, "ann", {"action": "tf_cart", "picks_mains": ["m_tacos"], "picks_starters": ["m_guac"], "shared": False}, t + 70)
    assert r.kind == "custom" and "Carne Asada Tacos" in json.dumps(card(r)) and "2 items" in r.text
    r, fx = guest(conn, "ann", {"action": "tf_order_confirm"}, t + 75)
    assert "Sent to kitchen" in r.text and fx[0]["kind"] == "order"
    r, _ = guest(conn, "ann", {"action": "tf_order_confirm"}, t + 76)  # double tap
    assert "already sent" in r.text
    r, _ = guest(conn, "bob", "I'll have the burger and a lemonade", t + 80)
    assert r.kind == "custom" and "Ready to send" in r.text
    guest(conn, "bob", {"action": "tf_order_confirm"}, t + 85)
    assert F.table(conn, "T5")["status"] == "ordered"

    # --- call the waiter ----------------------------------------------------
    r, fx = guest(conn, "bob", "can we get some water", t + 100)
    assert "paged" in r.text and fx[0]["kind"] == "request"
    staff(conn, "srv", "login PASEO 3003", t + 110)
    r, _ = staff(conn, "srv", "requests", t + 120)
    assert "T5 Water" in r.text
    ack = next(b for b in _buttons(card(r)) if b["action"]["selection"]["action"] == "tf_ack")
    r, fx = staff(conn, "srv", ack["action"]["selection"], t + 130)
    assert {f["addr"] for f in fx} == {"ann", "bob"} and "on the way" in fx[0]["message"]
    r, _ = guest(conn, "bob", "hi", t + 140)
    assert "Ana is on the way" in r.text
    r, _ = staff(conn, "srv", "requests", t + 150)
    done = next(b for b in _buttons(card(r)) if b["action"]["selection"]["action"] == "tf_resolve")
    staff(conn, "srv", done["action"]["selection"], t + 160)

    # --- bill split by item -------------------------------------------------
    r, _ = guest(conn, "ann", "can we get the bill", t + 2400)
    assert "Choose how to split" in r.text
    r, fx = guest(conn, "ann", {"action": "tf_bill_open", "mode": "by_item", "tip": "20"}, t + 2410)
    assert r.kind == "review" and fx[0]["kind"] == "check"
    ann_share = 1800 + 1100  # tacos + guacamole
    bob_share = 1900 + 500
    tax = round((ann_share + bob_share) * 0.09375)
    tip = round((ann_share + bob_share) * 0.20)
    assert f"Table total ${(ann_share + bob_share + tax + tip) / 100:,.2f}" in r.text
    assert F.table(conn, "T5")["status"] == "check_requested"
    r, fx = guest(conn, "ann", "pay", t + 2420)
    assert "paid" in r.text.lower() and F.table(conn, "T5")["status"] == "check_requested"
    r, fx = guest(conn, "bob", {"action": "tf_pay"}, t + 2430)
    assert "fully paid" in r.text and fx[0]["kind"] == "table_paid"
    assert F.table(conn, "T5")["status"] == "dirty"
    pays = D.rows(conn, "SELECT amount_cents FROM payments WHERE status='paid'")
    assert sum(p["amount_cents"] for p in pays) == ann_share + bob_share + tax + tip

    # --- guest is detached; table goes to staff for cleaning ----------------
    r, _ = guest(conn, "ann", "menu", t + 2440)
    assert "Welcome" in r.text and "T5" not in r.text
    r, _ = guest(conn, "walkin", {"action": "tf_wl_join", "name": "Okafor", "size": "4", "needs": "none"}, t + 2445)
    r, _ = staff(conn, "srv", "dirty", t + 2450)
    assert "T5" in r.text
    r, _ = staff(conn, "srv", "clean T5", t + 2700)
    assert F.table(conn, "T5")["status"] == "available"
    assert F.table(conn, "T5")["join_code"] != code  # old code no longer works
    r2, _ = guest(conn, "bob", f"join {code}", t + 2710)
    assert "not valid" in r2.text

    # --- manager analytics --------------------------------------------------
    r, _ = staff(conn, "mgr", "stats", t + 2800)
    assert "1 parties" in r.text or "parties" in r.text


def _buttons(node, out=None):
    out = [] if out is None else out
    if isinstance(node, dict):
        if node.get("type") == "button":
            out.append(node)
        for v in node.values():
            _buttons(v, out)
    elif isinstance(node, list):
        for v in node:
            _buttons(v, out)
    return out


def test_waitlist_to_table_flow(conn):
    t = T0
    staff(conn, "host", "login PASEO 2002", t)
    # fill every 2-top and 4-top
    for i, tid in enumerate(["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9"]):
        r, _ = staff(conn, "host", f"seat Party{chr(65 + i)} {F.table(conn, tid)['seats']}", t + i)
        sel = next(x["primary_cta"]["selection"] for x in card(r)["items"] if x["id"] == tid)
        staff(conn, "host", sel, t + i)
    # a guest joins the waitlist from their phone
    r, _ = guest(conn, "g1", "how long is the wait for 2?", t + 600)
    assert "wait is about" in r.text and r.kind == "form"
    r, fx = guest(conn, "g1", {"action": "tf_wl_join", "name": "Okafor", "size": 2, "needs": "none"}, t + 610)
    assert "number 1 in line" in r.text and fx[0]["kind"] == "waitlist"
    for tid in ("T1", "T2", "T3", "T5", "T10"):
        assert tid not in r.text  # the guest never sees the floor
    r, _ = staff(conn, "host", "waitlist", t + 700)
    assert r.kind == "carousel" and "Okafor" in r.text
    # the host sees which table frees first; the guest does not
    r, _ = staff(conn, "host", "floor", t + 705)
    assert "Frees first" in r.text
    # a table is cleared and cleaned -> the console proposes the waiting party
    r, _ = staff(conn, "host", {"action": "tf_clear", "table_id": "T2"}, t + 900)
    assert r.kind == "review" and F.table(conn, "T2")["status"] == "seated"  # clearing asks first
    r, _ = staff(conn, "host", card(r)["approve_cta"]["selection"], t + 900)
    r, _ = staff(conn, "host", {"action": "tf_clean", "table_id": "T2"}, t + 1100)
    assert r.kind == "review" and "Okafor" in r.text
    r, fx = staff(conn, "host", card(r)["approve_cta"]["selection"], t + 1110)
    assert fx and fx[0]["addr"] == "g1" and "T2" in fx[0]["message"]
    assert F.table(conn, "T2")["status"] == "held"
    r, _ = guest(conn, "g1", "any update?", t + 1120)
    assert "table T2" in r.text and "T1 " not in r.text
    r, _ = guest(conn, "g1", card(r)["root"]["children"][-1]["action"]["selection"], t + 1200)
    assert "Table T2" in r.text and F.table(conn, "T2")["status"] == "seated"


def test_prose_selection_from_planner():
    s = parse_selection("The user tapped the button with action tf_seat for party_id party_a1b2c3d4 and table_id T7.")
    assert s["action"] == "tf_seat" and s["party_id"] == "party_a1b2c3d4" and s["table_id"] == "T7"
    s = parse_selection('@paseo-staff {"action": "tf_login", "code": "PASEO", "pin": "9001"}')
    assert s == {"action": "tf_login", "code": "PASEO", "pin": "9001"}
    s = parse_selection("User submitted tf_wl_join with name: Rivera, size: 4 and needs: none", ["name", "size", "needs"])
    assert s["name"] == "Rivera" and s["size"] == "4"
    assert parse_selection("can I get some water please") is None


def test_every_staff_screen_renders(conn):
    import sys
    sys.path.insert(0, "scripts")
    import simulate_night
    import time as _t
    now = _t.time()
    lt = _t.localtime(now)
    simulate_night.simulate(conn, days=14, today_start=_t.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))
    staff(conn, "mgr", "login PASEO 9001", now)
    for cmd in ("home", "floor", "map", "T3", "menu", "requests", "dirty", "waitlist", "stats", "staffing",
                {"action": "tf_stats", "range": "week"}, {"action": "tf_staffing", "day": "Sat"},
                {"action": "tf_qr", "table_id": "T3"}, {"action": "tf_seat_form"}):
        r, _ = staff(conn, "mgr", cmd, now)
        assert "went wrong" not in r.text, (cmd, r.text)
    r, _ = staff(conn, "mgr", {"action": "tf_staffing", "day": "Sat"}, now)
    assert "server-hours" in r.text and "quickchart.io" in json.dumps(card(r))


def test_guest_cards_never_mention_other_tables(conn):
    t = T0
    staff(conn, "host", "login PASEO 2002", t)
    for name, size in (("Alpha", 2), ("Beta", 4), ("Gamma", 6)):
        r, _ = staff(conn, "host", f"seat {name} {size}", t)
        staff(conn, "host", card(r)["items"][0]["primary_cta"]["selection"], t)
    code = F.table(conn, "T1")["join_code"]
    seen = ""
    for msg in (f"join {code}", "menu", "call waiter", "allergens", "hi", "bill", "what tables are free?",
                "show me the floor", "floor", "stats", {"action": "tf_floor"}, {"action": "tf_table", "table_id": "T5"},
                {"action": "tf_login", "code": "PASEO", "pin": "9001"}):
        r, _ = guest(conn, "g", msg, t + 50)
        seen += r.text + (r.message().content[1].metadata["card_payload"] if r.kind else "")
    for other in ("T5", "T10", "Beta", "Gamma", "9001", "Leo"):
        assert other not in seen
