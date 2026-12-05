"""Orders and service requests."""

from __future__ import annotations

from . import db as D
from . import floor as F
from . import menu as M

REQUEST_TYPES = {
    "water": "Water / refill",
    "order": "Ready to order",
    "cutlery": "Cutlery / napkins",
    "check": "Bring the check",
    "allergy": "Allergy question",
    "problem": "Something is wrong",
    "other": "Other",
}
URGENT = {"allergy", "problem"}
MAX_ORDER_LINES = 12       # dishes in one order message
MAX_QTY_PER_LINE = 10      # of one dish in one order message
MAX_OPEN_REQUESTS = 3      # unanswered non-urgent requests per guest


def place_order(conn, addr: str, cart: list[dict], now: float | None = None) -> dict:
    """cart: [{'item_id', 'qty', 'shared'}]. Availability is re-checked here, at commit."""
    now = now if now is not None else D.now()
    view = F.guest_view(conn, addr)
    if not view:
        raise F.FloorError("Join your table first by scanning its QR code.")
    if not cart or not isinstance(cart, (list, tuple)):
        raise F.FloorError("Your order is empty.")
    if len(cart) > MAX_ORDER_LINES:
        raise F.FloorError(f"That is too much for one order ({len(cart)} dishes). Please send at most "
                           f"{MAX_ORDER_LINES} at a time. Nothing was ordered.")
    wanted = []
    for c in cart:
        if not isinstance(c, dict) or not c.get("item_id"):
            raise F.FloorError("I could not read one of the dishes in that order. Nothing was ordered; please pick again.")
        try:
            qty = max(1, int(c.get("qty", 1) or 1))
        except (TypeError, ValueError, OverflowError):
            raise F.FloorError("A quantity in that order is not a number. Nothing was ordered; please pick again.")
        if qty > MAX_QTY_PER_LINE:
            raise F.FloorError(f"You can order at most {MAX_QTY_PER_LINE} of one dish at a time. Nothing was ordered; "
                               "for a larger order please ask your server.")
        wanted.append((str(c["item_id"]), qty, 1 if c.get("shared") else 0))
    M.restore_expired(conn, now)
    with D.tx(conn):
        lines, gone = [], []
        for item_id, qty, shared in wanted:
            m = M.item(conn, item_id)
            if not m or not m["available"]:
                gone.append(m["name"] if m else item_id[:40])
                continue
            lines.append((m, qty, shared))
        if gone:
            raise F.FloorError("Just sold out: " + ", ".join(gone) + ". Nothing was ordered; please adjust.")
        t = F.table(conn, view["table"]["id"])
        if t["status"] in ("paid", "dirty", "available", "held"):
            raise F.FloorError("This table is closed for ordering.")
        if D.one(conn, "SELECT 1 AS x FROM payments WHERE party_id=? AND status='paid' AND amount_cents>0", view["party"]["id"]):
            raise F.FloorError("Part of the bill is already paid. Please ask your server to add items.")
        total = 0
        for m, qty, shared in lines:
            conn.execute(
                "INSERT INTO order_items (id, party_id, guest_id, item_id, name, price_cents, qty, shared, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (D.new_id("oi"), view["party"]["id"], view["guest"]["id"], m["id"], m["name"],
                 m["price_cents"], qty, shared, now))
            total += m["price_cents"] * qty
        F.transition(conn, t["id"], "ordered", "guest", now)
        # a bill computed before this order is stale
        conn.execute("DELETE FROM bills WHERE party_id=?", (view["party"]["id"],))
        conn.execute("DELETE FROM payments WHERE party_id=?", (view["party"]["id"],))
        D.log(conn, "order_placed", view["party"]["id"], view["guest"]["id"], ts=now, table_id=t["id"],
              items=[{"id": m["id"], "name": m["name"], "qty": q} for m, q, _ in lines], total_cents=total)
    return {"table_id": t["id"], "lines": [{"name": m["name"], "qty": q, "price_cents": m["price_cents"]} for m, q, _ in lines],
            "total_cents": total}


def party_items(conn, party_id: str) -> list[dict]:
    return D.rows(conn, "SELECT o.*, g.name AS guest_name FROM order_items o LEFT JOIN guests g ON g.id=o.guest_id "
                        "WHERE o.party_id=? ORDER BY o.created_at", party_id)


# ---- service requests ("call the waiter") ----------------------------------

def raise_request(conn, addr: str, type_: str, note: str = "", now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    view = F.guest_view(conn, addr)
    if not view:
        raise F.FloorError("Join your table first by scanning its QR code.")
    if type_ not in REQUEST_TYPES:
        type_ = "other"
    note = " ".join(str(note or "").split())[:200]
    with D.tx(conn):
        pending = D.rows(conn, "SELECT * FROM requests WHERE table_id=? AND status IN ('open','ack') ORDER BY created_at",
                         view["table"]["id"])
        # one open request per type per table; free-text "other" requests collapse when the text is the same
        dup = next((r for r in pending if r["type"] == type_ and
                    (type_ != "other" or (r["note"] or "").lower() == note.lower())), None)
        if dup:
            return {**dup, "duplicate": True}
        mine = sum(1 for r in pending if r["guest_id"] == view["guest"]["id"] and r["type"] not in URGENT)
        if type_ not in URGENT and mine >= MAX_OPEN_REQUESTS:
            raise F.FloorError(f"You already have {mine} requests with the team and they are on it. "
                               "Please wait for one to be answered before sending another.")
        rid = D.new_id("req")
        conn.execute("INSERT INTO requests (id, table_id, party_id, guest_id, type, note, created_at) VALUES (?,?,?,?,?,?,?)",
                     (rid, view["table"]["id"], view["party"]["id"], view["guest"]["id"], type_, note, now))
        D.log(conn, "request_opened", rid, view["guest"]["id"], ts=now, table_id=view["table"]["id"], type=type_)
    return {**D.one(conn, "SELECT * FROM requests WHERE id=?", rid), "duplicate": False}


def open_requests(conn, now: float | None = None) -> list[dict]:
    now = now if now is not None else D.now()
    out = D.rows(conn, "SELECT r.*, s.name AS staff_name FROM requests r LEFT JOIN staff s ON s.id=r.staff_id "
                       "WHERE r.status IN ('open','ack') ORDER BY r.created_at ASC")
    for r in out:
        r["age_min"] = round((now - r["created_at"]) / 60, 1)
        r["label"] = REQUEST_TYPES.get(r["type"], r["type"])
        r["urgent"] = r["type"] in URGENT
    return sorted(out, key=lambda r: (not r["urgent"], r["created_at"]))


def ack_request(conn, req_id: str, staff_id: str, now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    with D.tx(conn):
        cur = conn.execute("UPDATE requests SET status='ack', ack_at=?, staff_id=? WHERE id=? AND status='open'",
                           (now, staff_id, req_id))
        if cur.rowcount != 1:
            raise F.FloorError("That request was already picked up.")
        r = D.one(conn, "SELECT * FROM requests WHERE id=?", req_id)
        D.log(conn, "request_ack", req_id, staff_id, ts=now, table_id=r["table_id"], type=r["type"],
              wait_s=round(now - r["created_at"], 1))
        if r["type"] == "order":
            t = F.table(conn, r["table_id"])
            if t["status"] == "seated":  # a waiter is now at the table: restart the "no waiter" clock,
                # and log the time already spent so the seated stage is still measured from sitting down
                D.log(conn, "table_state", t["id"], staff_id, ts=now, frm="seated", to="seated",
                      party_id=t["party_id"], dwell_s=round(now - t["status_since"], 1), reason="waiter_at_table")
                conn.execute("UPDATE tables SET status_since=? WHERE id=?", (now, t["id"]))
    return r


def resolve_request(conn, req_id: str, staff_id: str, now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    with D.tx(conn):
        r = D.one(conn, "SELECT * FROM requests WHERE id=?", req_id)
        if not r or r["status"] == "resolved":
            raise F.FloorError("That request is already resolved.")
        conn.execute("UPDATE requests SET status='resolved', resolved_at=?, staff_id=COALESCE(staff_id, ?), "
                     "ack_at=COALESCE(ack_at, ?) WHERE id=?", (now, staff_id, now, req_id))
        D.log(conn, "request_resolved", req_id, staff_id, ts=now, table_id=r["table_id"], type=r["type"],
              total_s=round(now - r["created_at"], 1))
    return D.one(conn, "SELECT * FROM requests WHERE id=?", req_id)


def guest_requests(conn, addr: str) -> list[dict]:
    view = F.guest_view(conn, addr)
    if not view:
        return []
    out = D.rows(conn, "SELECT r.type, r.status, r.created_at, s.name AS staff_name FROM requests r "
                       "LEFT JOIN staff s ON s.id=r.staff_id WHERE r.party_id=? ORDER BY r.created_at DESC LIMIT 5",
                 view["party"]["id"])
    for r in out:
        r["label"] = REQUEST_TYPES.get(r["type"], r["type"])
    return out
