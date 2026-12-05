"""Fixes from the correctness review that live in the guest card code."""
import json

from agents import guest_logic as G
from core import billing as B
from core import db as D
from core import floor as F
from core import orders as O


T0 = 1_800_000_000.0


def seat(conn, names, table="T5"):
    code = F.table(conn, table)["join_code"]
    for i, n in enumerate(names):
        G.handle(conn, n.lower(), json.dumps({"action": "tf_join", "code": code, "name": n}), T0 + i)
    return code


def card(reply):
    return json.loads(reply.message().content[1].metadata["card_payload"])


def fresh():
    conn = D.connect(":memory:")
    D.seed(conn, ts=T0)
    return conn


def test_short_words_from_a_seated_guest_are_not_table_codes():
    conn = fresh()
    seat(conn, ["Ann"])
    for word in ("water", "check", "salad"):
        reply, _ = G.handle(conn, "ann", word, T0 + 120)
        assert "code is not valid" not in reply.text, word


def test_custom_split_defaults_add_up_for_three():
    conn = fresh()
    seat(conn, ["Ann", "Bob", "Cy"], table="T5")
    item = D.one(conn, "SELECT id FROM menu_items LIMIT 1")["id"]
    O.place_order(conn, "ann", [{"item_id": item, "qty": 1}], now=T0 + 60)
    reply, _ = G.handle(conn, "ann", json.dumps({"action": "tf_bill_open", "mode": "custom", "tip": 18}), T0 + 120)
    ids = [m["id"] for m in F.guest_view(conn, "ann")["party"]["members"]]
    defaults = dict(zip(ids, B.allocate(100, [1.0] * 3)))
    assert sum(defaults.values()) == 100
    reply, _ = G.handle(conn, "ann", json.dumps({"action": "tf_bill_custom", **{k: str(v) for k, v in defaults.items()}}), T0 + 120)
    assert "add up" not in reply.text
    assert B.my_share(conn, "ann") is not None


def test_contested_split_offers_change_split_and_resplit_works():
    conn = fresh()
    seat(conn, ["Ann", "Bob"], table="T5")
    item = D.one(conn, "SELECT id FROM menu_items LIMIT 1")["id"]
    O.place_order(conn, "ann", [{"item_id": item, "qty": 1}], now=T0 + 60)
    ids = {m["name"]: m["id"] for m in F.guest_view(conn, "ann")["party"]["members"]}
    G.handle(conn, "ann", json.dumps({"action": "tf_bill_open", "mode": "custom", "tip": 18}), T0 + 120)
    reply, _ = G.handle(conn, "ann", json.dumps({"action": "tf_bill_custom", ids["Ann"]: "10", ids["Bob"]: "90"}), T0 + 120)
    assert card(reply)["approve_cta"]["selection"]["action"] == "tf_bill_change"
    bob, _ = G.handle(conn, "bob", json.dumps({"action": "tf_bill"}), T0 + 120)
    assert card(bob)["approve_cta"]["selection"]["action"] == "tf_pay"
    assert card(bob)["reject_cta"]["selection"]["action"] == "tf_bill_change"
    form, _ = G.handle(conn, "bob", json.dumps({"action": "tf_bill_change"}), T0 + 120)
    assert "new split" in form.text
    G.handle(conn, "bob", json.dumps({"action": "tf_bill_open", "mode": "even", "tip": 18}), T0 + 120)
    assert B.bill_status(conn, F.guest_view(conn, "bob")["party"]["id"])["mode"] == "even"
