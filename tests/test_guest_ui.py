"""Guest-facing cards and bubbles: what a diner reads, driven through guest_logic.handle."""

import json
import re

import pytest

from agents import guest_logic as G
from core import db as D
from core import floor as F
from core import notify as N
from core import orders as O

T0 = 1_800_000_000.0

# Every node type and field the ASI:One card reference documents for the nodes we use.
# An unknown node or field can make the whole card fail to render, so nothing else is allowed.
DOCUMENTED = {
    "section": {"type", "title", "subtitle", "children"},
    "group": {"type", "direction", "gap", "children"},
    "text": {"type", "value", "style"},
    "heading": {"type", "value", "level"},
    "badge": {"type", "label", "variant"},
    "divider": {"type"},
    "button": {"type", "label", "primary", "action"},
    "input": {"type", "name", "kind", "label", "required", "options", "placeholder", "default", "description",
              "minimum", "maximum", "multiline"},
    "choice_grid": {"type", "name", "choices", "multi", "layout"},
}
INPUT_KINDS = {"text", "number", "email", "select", "checkbox", "date", "time", "multiselect", "phone"}


@pytest.fixture
def conn():
    c = D.connect(":memory:")
    D.seed(c, ts=T0)
    N.sent.clear()
    return c


def payload(reply):
    return json.loads(reply.message().content[1].metadata["card_payload"])


def nodes(n, depth=1, out=None):
    """Every node of a custom card with its depth (the root counts as 1)."""
    out = [] if out is None else out
    out.append((n, depth))
    for c in n.get("children", []) or []:
        nodes(c, depth + 1, out)
    return out


def check(reply):
    assert reply.text and "tf_" not in reply.text
    if not reply.kind:
        return
    raw = reply.message().content[1].metadata["card_payload"]
    assert len(raw.encode()) < 60_000
    p = json.loads(raw)
    if reply.kind == "review":
        assert set(p) == {"title", "summary_rows", "approve_cta", "reject_cta"}
        assert all(set(r) == {"label", "value"} and r["label"] and r["value"] for r in p["summary_rows"])
        return
    if reply.kind == "form":
        return
    assert reply.kind == "custom" and set(p) == {"root"}
    for n, depth in nodes(p["root"]):
        assert depth <= 8
        assert n["type"] in DOCUMENTED, n["type"]
        assert set(n) <= DOCUMENTED[n["type"]], (n["type"], set(n) - DOCUMENTED[n["type"]])
        if n["type"] == "text":
            assert n["value"] and n["style"] in ("body", "muted", "emphasis")
        if n["type"] == "badge":
            assert n["label"] and n["variant"] in ("info", "success", "warning", "danger")
        if n["type"] == "group":
            assert n["direction"] in ("row", "column") and n["children"]
        if n["type"] == "input":
            assert n["kind"] in INPUT_KINDS
            assert n["kind"] not in ("select", "multiselect") or n["options"]
        if n["type"] == "choice_grid":
            assert n["choices"] and all(set(c) == {"value", "label"} for c in n["choices"])
        if n["type"] == "button":
            assert set(n["action"]) <= {"selection", "bypass_required_validation"}
            assert n["action"]["selection"]["action"].startswith("tf_")


def say(conn, addr, msg, now):
    r, fx = G.handle(conn, addr, msg if isinstance(msg, str) else json.dumps(msg), now)
    check(r)
    return r, fx


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def texts(reply):
    """Every visible string of a custom card, in order."""
    return [n.get("value") or n.get("label") or "" for n, _ in nodes(payload(reply)["root"])]


def seat(conn, table="T5", people=(("ann", "Ann"), ("bob", "Bob")), now=T0):
    """Guests join a free table from its QR code; returns the join code."""
    code = F.table(conn, table)["join_code"]
    for i, (addr, name) in enumerate(people):
        say(conn, addr, {"action": "tf_join", "code": code, "name": name}, now + i)
    return code


# ---- joining and names -------------------------------------------------------

def test_text_join_asks_for_a_name_once_and_marks_you(conn):
    code = seat(conn, people=(("ann", "Ann"),))
    r, fx = say(conn, "bob", f"join {code}", T0 + 10)
    assert "first name" in r.text and "Ann" in r.text and "Guest" not in r.text
    assert fx[0]["kind"] == "guest_joined"
    assert any(n["type"] == "input" and n["name"] == "name" for n, _ in nodes(payload(r)["root"]))
    r, _ = say(conn, "bob", "Bob", T0 + 20)  # the next message is taken as the name
    assert "Thanks, Bob" in r.text
    assert "At the table: You (Bob), Ann" in texts(r)
    r, _ = say(conn, "ann", "hi", T0 + 30)
    assert "At the table: You (Ann), Bob" in texts(r)
    r, _ = say(conn, "bob", "hi", T0 + 40)  # asked once only
    assert "first name" not in r.text


def test_name_prompt_can_be_skipped_and_a_request_is_not_a_name(conn):
    code = seat(conn, people=(("ann", "Ann"),))
    say(conn, "bob", f"join {code}", T0 + 10)
    r, _ = say(conn, "bob", {"action": "tf_name", "skip": "1"}, T0 + 20)
    assert "At the table: You, Ann" in texts(r)
    say(conn, "cy", f"join {code}", T0 + 30)
    r, fx = say(conn, "cy", "menu", T0 + 40)  # not a name: the menu opens
    assert "Here's the menu" in r.text
    assert F.guest_view(conn, "cy")["guest"]["name"] == "Guest 3"
    r, _ = say(conn, "cy", "call me Cy", T0 + 50)  # a name can still be given later
    assert F.guest_view(conn, "cy")["guest"]["name"] == "Cy"


# ---- menu, quantity, review, order status -----------------------------------

def test_menu_shows_description_price_allergens_and_quantity(conn):
    seat(conn)
    r, _ = say(conn, "ann", "menu", T0 + 10)
    assert len(sentences(r.text)) <= 4 and "Carne Asada" not in r.text  # the card holds the dishes
    seen = texts(r)
    assert "Crispy Calamari · $15.00" in seen
    assert any("Lightly fried squid" in s and "Contains shellfish, wheat, eggs" in s for s in seen)
    qty = [n for n, _ in nodes(payload(r)["root"]) if n["type"] == "input"]
    assert len(qty) == 20 and all(n["kind"] == "number" and n["name"].startswith("qty_m_") for n in qty)


def test_quantity_is_respected_and_home_lists_the_order(conn):
    seat(conn)
    r, _ = say(conn, "ann", {"action": "tf_cart", "qty_m_tacos": "2", "qty_m_lemonade": 1, "qty_m_guac": ""}, T0 + 10)
    assert "3 items" in r.text and "$41.00" in r.text and len(sentences(r.text)) <= 2
    assert "2 × Carne Asada Tacos · $36.00" in texts(r)
    r, fx = say(conn, "ann", {"action": "tf_order_confirm", "shared": [], "note": ""}, T0 + 20)
    assert r.text.startswith("Sent to kitchen · 3 items · $41.00")
    assert fx[0]["message"] == "T5 ordered: 2x Carne Asada Tacos, 1x Fresh Lemonade"
    rows = {i["name"]: i["qty"] for i in O.party_items(conn, F.guest_view(conn, "ann")["party"]["id"])}
    assert rows == {"Carne Asada Tacos": 2, "Fresh Lemonade": 1}
    r, _ = say(conn, "ann", "hi", T0 + 30)
    seen = texts(r)
    assert "Your order" in seen and "2 × Carne Asada Tacos" in seen and "With the kitchen" in seen
    assert "Your order: 3 items" in r.text
    r, _ = say(conn, "bob", "hi", T0 + 40)  # Bob ordered nothing himself
    assert "2 × Carne Asada Tacos" not in texts(r) and "Others at the table ordered 3 more items." in texts(r)
    F.mark(conn, "T5", "served", "staff", T0 + 900)
    r, _ = say(conn, "ann", "hi", T0 + 910)
    assert "Served" in texts(r) and "With the kitchen" not in texts(r)


def test_quantity_from_a_typed_order(conn):
    seat(conn)
    r, _ = say(conn, "ann", "I'll have two burgers and a lemonade", T0 + 10)
    assert "2 × Paseo Burger · $38.00" in texts(r) and "1 × Fresh Lemonade · $5.00" in texts(r)
    r, _ = say(conn, "ann", "send", T0 + 20)  # a client with no card can confirm by text
    assert "Sent to kitchen · 3 items · $43.00" in r.text


def test_change_keeps_the_picks(conn):
    seat(conn)
    r, _ = say(conn, "ann", {"action": "tf_cart", "qty_m_tacos": 2}, T0 + 10)
    change = next(n for n, _ in nodes(payload(r)["root"]) if n["type"] == "button" and n["label"] == "Change")
    r, _ = say(conn, "ann", change["action"]["selection"], T0 + 20)
    filled = {n["name"]: n["default"] for n, _ in nodes(payload(r)["root"]) if n["type"] == "input" and "default" in n}
    assert filled == {"qty_m_tacos": "2"}


def test_shared_per_dish_and_note_reach_staff(conn):
    seat(conn)
    r, _ = say(conn, "ann", {"action": "tf_cart", "qty_m_guac": 1, "qty_m_tacos": 1}, T0 + 10)
    shared = next(n for n, _ in nodes(payload(r)["root"]) if n["type"] == "input" and n["name"] == "shared")
    assert [o["value"] for o in shared["options"]] == ["m_guac", "m_tacos"]
    r, fx = say(conn, "ann", {"action": "tf_order_confirm", "shared": ["m_guac"], "note": "no onions, sesame allergy"}, T0 + 20)
    assert fx[0]["message"].endswith("Note from Ann: no onions, sesame allergy") and fx[0]["urgent"] is True
    items = {i["name"]: i["shared"] for i in O.party_items(conn, F.guest_view(conn, "ann")["party"]["id"])}
    assert items == {"Guacamole & Chips": 1, "Carne Asada Tacos": 0}
    assert "1 × Guacamole & Chips (shared)" in texts(r) and "Your note to the kitchen: no onions, sesame allergy" in texts(r)


def test_allergen_bubble_is_short_and_card_holds_the_detail(conn):
    seat(conn)
    r, _ = say(conn, "ann", "does the pad thai have peanuts?", T0 + 10)
    assert r.text.startswith("Not safe:") and len(sentences(r.text)) <= 2
    assert "rice noodles" not in r.text and "reviewed" not in r.text
    seen = texts(r)
    assert seen[1] == "Contains peanuts"  # the verdict badge leads the card
    assert any(s.startswith("Ingredients: rice noodles") for s in seen)
    assert {"Peanuts", "Shellfish", "Eggs"} <= set(seen)
    assert "Kitchen record reviewed 2026-11-28." in seen
    variants = {n["label"]: n["variant"] for n, _ in nodes(payload(r)["root"]) if n["type"] == "badge"}
    assert variants["Peanuts"] == "danger" and variants["Eggs"] == "warning"


# ---- bill, share, paid --------------------------------------------------------

def order(conn, addr, now, **qty):
    say(conn, addr, {"action": "tf_cart", **{"qty_" + k: v for k, v in qty.items()}}, now)
    say(conn, addr, {"action": "tf_order_confirm"}, now + 1)


def test_bill_form_tip_choices_and_party_of_one(conn):
    seat(conn, people=(("ann", "Ann"),))
    order(conn, "ann", T0 + 10, m_tacos=1)
    r, _ = say(conn, "ann", "bill", T0 + 100)
    kinds = [(n["type"], n.get("name")) for n, _ in nodes(payload(r)["root"])]
    assert ("choice_grid", "tip") in kinds and ("input", "mode") not in kinds
    tip = next(n for n, _ in nodes(payload(r)["root"]) if n["type"] == "choice_grid")
    assert [c["label"] for c in tip["choices"]] == ["No tip", "15%", "18%", "20%", "Custom"]
    labels = [n["label"] for n, _ in nodes(payload(r)["root"]) if n["type"] == "button"]
    assert labels == ["See my total", "Back"]
    r, _ = say(conn, "ann", {"action": "tf_bill_open"}, T0 + 110)  # no tip chosen yet
    assert "choose a tip" in r.text.lower() and r.kind == "custom"
    r, _ = say(conn, "ann", {"action": "tf_bill_open", "tip": "custom", "tip_custom": "25"}, T0 + 120)
    assert r.kind == "review" and "25% tip" in r.text
    assert payload(r)["title"] == "Your bill"

    seat(conn, table="T6", people=(("cy", "Cy"), ("dee", "Dee")))
    order(conn, "cy", T0 + 10, m_tacos=1)
    r, _ = say(conn, "cy", "bill", T0 + 100)
    kinds = [(n["type"], n.get("name")) for n, _ in nodes(payload(r)["root"])]
    assert ("input", "mode") in kinds and "You" in texts(r)
    assert "Split the bill" in [n["label"] for n, _ in nodes(payload(r)["root"]) if n["type"] == "button"]


def test_share_card_lists_people_separately(conn):
    code = seat(conn)
    say(conn, "gus", f"join {code}", T0 + 5)  # never gives a name
    order(conn, "ann", T0 + 10, m_tacos=1)
    order(conn, "bob", T0 + 20, m_burger=1)
    say(conn, "bob", {"action": "tf_bill_open", "mode": "by_item", "tip": "18"}, T0 + 100)
    r, _ = say(conn, "ann", "bill", T0 + 110)
    assert r.kind == "review" and len(sentences(r.text)) <= 2 and "your share is $22.93" in r.text
    p = payload(r)
    rows = [(x["label"], x["value"]) for x in p["summary_rows"]]
    assert "share" not in "".join(l for l, _ in rows).lower() and p["title"] == "Your share of the bill"
    assert rows[:4] == [("Your food and drink", "$18.00"), ("Tax", "$1.69"), ("Tip (18%)", "$3.24"), ("Your total", "$22.93")]
    assert ("You", "$22.93 · Due") in rows and ("Bob", "$24.20 · Due") in rows and ("Guest 3", "$0.00 · Nothing to pay") in rows
    assert rows[-1] == ("Split and tip chosen by Bob", "Each pays what they ordered · 18% tip")
    assert not any(";" in v for _, v in rows)
    r, _ = say(conn, "bob", "bill", T0 + 120)
    assert payload(r)["summary_rows"][-1]["label"] == "Split and tip chosen by you"
    r, _ = say(conn, "gus", "bill", T0 + 130)  # ordered nothing, so owes nothing under a by-item split
    assert payload(r)["root"]["title"] == "Nothing for you to pay" and "2 of 2 still to pay" in texts(r)


def test_paid_card_while_others_owe_then_everyone_paid(conn):
    seat(conn)
    order(conn, "ann", T0 + 10, m_tacos=1)
    order(conn, "bob", T0 + 20, m_burger=1)
    say(conn, "ann", {"action": "tf_bill_open", "mode": "even", "tip": "0"}, T0 + 100)
    r, fx = say(conn, "ann", {"action": "tf_pay"}, T0 + 110)
    p = payload(r)["root"]
    assert p["title"] == "You've paid $20.24" and "all paid" not in json.dumps(p).lower()
    seen = texts(r)
    assert "1 of 2 still to pay" in seen and "You · $20.24" in seen and "Bob · $20.23" in seen
    buttons = [n for n, _ in nodes(p) if n["type"] == "button"]
    assert buttons[0]["label"] == "Back to table" and buttons[0]["primary"] is True
    assert r.text.startswith("You've paid $20.24. 1 of 2 still to pay")
    assert F.table(conn, "T5")["status"] == "check_requested" and fx[0]["kind"] == "payment"
    r, fx = say(conn, "bob", {"action": "tf_pay"}, T0 + 120)
    assert payload(r)["root"]["title"] == "You've paid $20.23"
    assert "Everyone has paid" in texts(r) and "Thank you" in r.text
    assert fx[0]["kind"] == "table_paid" and F.table(conn, "T5")["status"] == "dirty"


# ---- call staff, errors, wording --------------------------------------------

def test_call_card_quick_choices_and_one_send(conn):
    seat(conn)
    r, _ = say(conn, "ann", {"action": "tf_call"}, T0 + 10)
    buttons = [n for n, _ in nodes(payload(r)["root"]) if n["type"] == "button"]
    assert [b["label"] for b in buttons] == ["Water / refill", "Ready to order", "Cutlery / napkins", "Bring the check", "Send", "Back"]
    r, fx = say(conn, "ann", {"action": "tf_req", "type": "water"}, T0 + 20)
    assert r.text == "Got it. Your server has been paged for water or a refill." and fx[0]["kind"] == "request"
    r, fx = say(conn, "ann", {"action": "tf_req", "type": "note", "note": "my soup is cold"}, T0 + 30)
    assert "manager" in r.text and fx[0]["urgent"] is True and fx[0]["message"] == "T5: Something is wrong - my soup is cold"
    r, fx = say(conn, "ann", {"action": "tf_req", "type": "note", "note": "a high chair please"}, T0 + 40)
    assert fx[0]["urgent"] is False and "paged with your request" in r.text


def test_error_reply_hides_internals(conn, monkeypatch):
    def boom(*a, **k):
        raise KeyError("secret_column")
    monkeypatch.setattr(G, "free_text", boom)
    r, _ = say(conn, "ann", "hi", T0)
    assert r.text.startswith("Sorry, something went wrong") and "KeyError" not in r.text and "secret" not in r.text


def test_every_guest_screen_is_valid_and_free_of_internal_names(conn):
    code = seat(conn)
    seen = ""
    for msg in ("hi", "menu", "read the menu", "allergens", {"action": "tf_prefs_save", "avoid": ["peanuts", "wheat"], "diets": ["vegetarian"]},
                "what's in the chef's special", "does the curry have shellfish", "is the salmon available?",
                {"action": "tf_cart"}, {"action": "tf_cart", "qty_m_soup": 1}, {"action": "tf_order_confirm"},
                {"action": "tf_order_confirm"}, {"action": "tf_call"}, "can we get some water", "can we get some water",
                "bill", {"action": "tf_bill_open", "mode": "custom", "tip": "15"}, {"action": "tf_bill"},
                {"action": "tf_bill_open", "mode": "even", "tip": "20"}, "hi", {"action": "tf_nope"}, "pay", "bill", "hi"):
        r, _ = say(conn, "ann", msg, T0 + 100)
        assert "went wrong" not in r.text, msg
        seen += r.text + " " + (" ".join(texts(r)) if r.kind == "custom" else json.dumps(payload(r).get("summary_rows", "")) if r.kind else "") + " "
    assert not re.search(r"tf_|\bg_[0-9a-f]{8}\b|\bm_[a-z]+\b|party_|share\(s\)|\b1 items\b", seen)
    r, _ = say(conn, "nobody", {"action": "tf_menu"}, T0 + 200)  # an old menu button, no longer at a table
    assert "Join your table first" in r.text
