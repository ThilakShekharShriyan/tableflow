"""Bill computation and splitting. All money is integer cents."""

from __future__ import annotations

import json
import math
from decimal import ROUND_HALF_UP, Decimal

from . import db as D
from . import floor as F
from . import orders as O

MODES = {"even": "Split evenly", "by_item": "Each pays what they ordered", "custom": "Custom percentages"}
MAX_TIP_PCT = 30.0
# A custom split may differ from an even one by this share of the total before
# it counts as "someone is being charged extra" (covers 33/33/34 style rounding).
FAIR_TOLERANCE = 0.01


def clamp_tip(tip_pct, default: float = 0.0) -> float:
    """Tip percent as a number in 0..MAX_TIP_PCT. Anything that is not a finite
    number (None, text, NaN, infinity) becomes `default`."""
    try:
        v = float(tip_pct)
    except (TypeError, ValueError):
        v = float(default)
    if not math.isfinite(v):
        v = float(default)
    return min(MAX_TIP_PCT, max(0.0, v))


def allocate(total: int, weights: list[float]) -> list[int]:
    """Split `total` cents in proportion to weights so the parts sum exactly
    to `total` (largest-remainder method)."""
    if not weights:
        return []
    wsum = sum(weights)
    if wsum <= 0:
        weights, wsum = [1.0] * len(weights), float(len(weights))
    raw = [total * w / wsum for w in weights]
    parts = [int(x) for x in raw]
    left = total - sum(parts)
    order = sorted(range(len(raw)), key=lambda i: (raw[i] - parts[i], -i), reverse=True)
    for i in order[:left]:
        parts[i] += 1
    return parts


def pct_of(cents: int, rate_pct) -> int:
    """`rate_pct` percent of an amount in cents, rounded half up (a half cent
    always rounds up, as a till does; Python's round() would send 112.5 to 112)."""
    exact = Decimal(int(cents)) * Decimal(str(rate_pct)) / Decimal(100)
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def totals(conn, party_id: str, tip_pct: float = 0.0) -> dict:
    tip_pct = clamp_tip(tip_pct)
    items = O.party_items(conn, party_id)
    subtotal = sum(i["price_cents"] * i["qty"] for i in items)
    tax = pct_of(subtotal, Decimal(str(F.cfg(conn).get("tax_rate", 0.0))) * 100)
    tip = pct_of(subtotal, tip_pct)
    return {"items": items, "subtotal": subtotal, "tax": tax, "tip": tip, "tip_pct": tip_pct,
            "total": subtotal + tax + tip}


def compute_shares(conn, party_id: str, mode: str, tip_pct: float, custom: dict | None = None) -> dict:
    """Pure calculation; writes nothing."""
    tot = totals(conn, party_id, tip_pct)
    guests = D.rows(conn, "SELECT id, name FROM guests WHERE party_id=? AND active=1 ORDER BY joined_at", party_id)
    if not guests:
        raise F.FloorError("Nobody has joined this table yet.")
    if tot["subtotal"] == 0:
        raise F.FloorError("There is nothing on the bill yet.")
    ids = [g["id"] for g in guests]
    if mode == "even":
        weights = [1.0] * len(ids)
    elif mode == "by_item":
        own = {g: 0 for g in ids}
        shared_pool = 0
        for it in tot["items"]:
            line = it["price_cents"] * it["qty"]
            if it["shared"] or it["guest_id"] not in own:
                shared_pool += line  # shared dishes, or ordered by someone who has left
            else:
                own[it["guest_id"]] += line
        shared_parts = allocate(shared_pool, [1.0] * len(ids))
        weights = [own[g] + shared_parts[i] for i, g in enumerate(ids)]
    elif mode == "custom":
        weights = _custom_weights(custom, ids)
    else:
        raise F.FloorError("Unknown split type.")
    sub_parts = allocate(tot["subtotal"], weights)
    tax_parts = allocate(tot["tax"], weights)
    tip_parts = allocate(tot["tip"], weights)
    shares = [{"guest_id": g["id"], "name": g["name"], "subtotal": sub_parts[i], "tax": tax_parts[i],
               "tip": tip_parts[i], "amount": sub_parts[i] + tax_parts[i] + tip_parts[i]}
              for i, g in enumerate(guests)]
    assert sum(s["amount"] for s in shares) == tot["total"]
    return {**tot, "mode": mode, "shares": shares}


def _custom_weights(custom, ids: list[str]) -> list[float]:
    """Validated custom percentages, one per guest in `ids` order."""
    if not isinstance(custom, dict):
        custom = {}
    if any(k not in ids for k in custom):
        raise F.FloorError("A custom split can only include people who have joined this table.")
    weights = []
    for g in ids:
        try:
            w = float(custom.get(g) or 0)
        except (TypeError, ValueError):
            w = float("nan")
        if not math.isfinite(w) or w < 0 or w > 100:
            raise F.FloorError("Each custom percentage must be a number between 0 and 100.")
        weights.append(w)
    if abs(sum(weights) - 100) > 0.01:
        raise F.FloorError(f"Custom percentages must add up to 100 (they add up to {sum(weights):g}).")
    return weights


def _overcharged(mode: str, shares: list[dict]) -> list[dict]:
    """Shares in a custom split that charge someone other than the guest who
    set it up more than an even share. Those guests have not agreed to it."""
    if mode != "custom" or len(shares) < 2:
        return []
    total = sum(s["amount"] for s in shares)
    even = allocate(total, [1.0] * len(shares))
    slack = max(1, round(total * FAIR_TOLERANCE))
    return [s for i, s in enumerate(shares) if not s.get("opener") and s["amount"] > even[i] + slack]


def contested(conn, party_id: str) -> list[dict]:
    """Guests charged more than an even share by someone else's custom split who
    have not paid yet. While this is not empty the split is still open: nobody
    else can pay (which would lock it) and anyone can pick a different split."""
    b = D.one(conn, "SELECT mode, shares FROM bills WHERE party_id=?", party_id)
    if not b:
        return []
    due = {p["guest_id"] for p in D.rows(conn, "SELECT guest_id FROM payments WHERE party_id=? AND status='due'", party_id)}
    return [s for s in _overcharged(b["mode"], json.loads(b["shares"])) if s["guest_id"] in due]


def open_bill(conn, addr: str, mode: str = "even", tip_pct: float = 18.0, custom: dict | None = None,
              now: float | None = None) -> dict:
    """A guest asks for the bill: fixes the split, creates one payment per guest,
    and moves the table to 'check requested'."""
    now = now if now is not None else D.now()
    view = F.guest_view(conn, addr)
    if not view:
        raise F.FloorError("Join your table first by scanning its QR code.")
    pid = view["party"]["id"]
    tip_pct = clamp_tip(tip_pct, 18.0)
    with D.tx(conn):
        # a share of $0.00 is settled automatically and never locks the split
        if D.one(conn, "SELECT 1 AS x FROM payments WHERE party_id=? AND status='paid' AND amount_cents>0", pid):
            raise F.FloorError("Someone has already paid, so the split can no longer be changed.")
        bill = compute_shares(conn, pid, mode, tip_pct, custom)
        for s in bill["shares"]:
            s["opener"] = s["guest_id"] == view["guest"]["id"]
        conn.execute("INSERT OR REPLACE INTO bills (party_id, mode, tip_pct, shares, created_at) VALUES (?,?,?,?,?)",
                     (pid, mode, tip_pct, json.dumps(bill["shares"]), now))
        conn.execute("DELETE FROM payments WHERE party_id=?", (pid,))
        for s in bill["shares"]:
            if s["amount"] > 0:
                conn.execute("INSERT INTO payments (id, party_id, guest_id, amount_cents, status) VALUES (?,?,?,?, 'due')",
                             (D.new_id("pay"), pid, s["guest_id"], s["amount"]))
            else:
                conn.execute("INSERT INTO payments (id, party_id, guest_id, amount_cents, status, method, paid_at) "
                             "VALUES (?,?,?,0, 'paid', 'nothing due', ?)", (D.new_id("pay"), pid, s["guest_id"], now))
        t = F.table(conn, view["table"]["id"])
        if t["status"] != "check_requested":
            F.transition(conn, t["id"], "check_requested", "guest", now)
        D.log(conn, "bill_opened", pid, view["guest"]["id"], ts=now, table_id=t["id"], mode=mode,
              tip_pct=tip_pct, total_cents=bill["total"], payers=len(bill["shares"]))
    return bill


def bill_status(conn, party_id: str) -> dict | None:
    b = D.one(conn, "SELECT * FROM bills WHERE party_id=?", party_id)
    if not b:
        return None
    pays = D.rows(conn, "SELECT p.*, g.name FROM payments p LEFT JOIN guests g ON g.id=p.guest_id WHERE p.party_id=?", party_id)
    return {"mode": b["mode"], "tip_pct": b["tip_pct"], "shares": json.loads(b["shares"]), "payments": pays,
            "contested": [s["name"] for s in contested(conn, party_id)],
            "due": sum(p["amount_cents"] for p in pays if p["status"] != "paid"),
            "paid": sum(p["amount_cents"] for p in pays if p["status"] == "paid"),
            **{k: v for k, v in totals(conn, party_id, b["tip_pct"]).items() if k != "items"}}


def my_share(conn, addr: str) -> dict | None:
    view = F.guest_view(conn, addr)
    if not view:
        return None
    p = D.one(conn, "SELECT * FROM payments WHERE party_id=? AND guest_id=?", view["party"]["id"], view["guest"]["id"])
    if not p:
        return None
    share = next((s for s in bill_status(conn, view["party"]["id"])["shares"] if s["guest_id"] == view["guest"]["id"]), None)
    return {**p, "share": share, "table_id": view["table"]["id"]}


def pay(conn, party_id: str, guest_id: str, method: str, actor: str, now: float | None = None,
        *, force: bool = False) -> dict:
    """Record one guest's payment. When the last share is paid the table is
    closed and handed to staff for cleaning. Returns {'closed': bool, ...}.

    A payment locks the split. So while a custom split charges someone more than
    an even share and they have not paid (= agreed), only they can pay; everyone
    else waits or re-splits. Staff settling at the counter pass force=True."""
    now = now if now is not None else D.now()
    with D.tx(conn):
        waiting_on = [] if force else contested(conn, party_id)
        if waiting_on and guest_id not in {s["guest_id"] for s in waiting_on}:
            names = " and ".join(s["name"] or "Guest" for s in waiting_on)
            raise F.FloorError(f"This custom split charges {names} more than an even share, so {names} must pay first "
                               "to accept it. Anyone at the table can also choose a different split.")
        cur = conn.execute("UPDATE payments SET status='paid', method=?, paid_at=? "
                           "WHERE party_id=? AND guest_id=? AND status='due'", (method, now, party_id, guest_id))
        if cur.rowcount != 1:
            raise F.FloorError("That share is already paid, or there is no open bill.")
        p = D.one(conn, "SELECT * FROM payments WHERE party_id=? AND guest_id=?", party_id, guest_id)
        tbl = D.one(conn, "SELECT id FROM tables WHERE party_id=?", party_id)
        D.log(conn, "payment", party_id, actor, ts=now, guest_id=guest_id, amount_cents=p["amount_cents"],
              method=method, table_id=tbl["id"] if tbl else None)
        left = D.one(conn, "SELECT COUNT(*) AS c, COALESCE(SUM(amount_cents),0) AS due FROM payments "
                           "WHERE party_id=? AND status='due'", party_id)
        closed = False
        if left["c"] == 0 and tbl:
            F.transition(conn, tbl["id"], "paid", actor, now, expect="check_requested")
            F.close_party(conn, tbl["id"], actor, now, reason="paid")
            closed = True
    return {"closed": closed, "amount_cents": p["amount_cents"], "remaining_payers": left["c"],
            "remaining_cents": left["due"], "table_id": tbl["id"] if tbl else None}


def pay_all_remaining(conn, table_id: str, actor: str, method: str = "counter", now: float | None = None) -> dict:
    """Staff settles whatever is still due at the counter (cash or card terminal)."""
    now = now if now is not None else D.now()
    t = F.table(conn, table_id)
    if not t["party_id"]:
        raise F.FloorError(f"{table_id} has no party.")
    pid = t["party_id"]
    if not D.one(conn, "SELECT 1 AS x FROM bills WHERE party_id=?", pid):
        g = D.one(conn, "SELECT addr FROM guests WHERE party_id=? AND active=1 LIMIT 1", pid)
        tot = totals(conn, pid)
        if tot["subtotal"] > 0 and t["status"] in ("seated", "ordered", "served", "check_requested") \
                and not (g and F.guest_view(conn, g["addr"])):
            # Food was ordered but nobody is on this table's chat any more (the guest who
            # ordered scanned another table, say). The order still has to be paid for:
            # one counter payment for the whole total, and the party closes as paid.
            return _settle_at_counter(conn, t, tot, actor, method, now)
        if g and tot["subtotal"] > 0:
            open_bill(conn, g["addr"], "even", 0.0, now=now)
        else:  # nothing ordered: just release the table
            with D.tx(conn):
                F.close_party(conn, table_id, actor, now, reason="walkout")
            return {"closed": True, "amount_cents": 0}
    res = {"closed": False, "amount_cents": 0}
    total = 0
    for p in D.rows(conn, "SELECT guest_id, amount_cents FROM payments WHERE party_id=? AND status='due'", pid):
        res = pay(conn, pid, p["guest_id"], method, actor, now, force=True)
        total += p["amount_cents"]
    return {**res, "amount_cents": total}


def _settle_at_counter(conn, t: dict, tot: dict, actor: str, method: str, now: float) -> dict:
    """One payment, not tied to a guest, for everything a party ordered."""
    pid = t["party_id"]
    share = {"guest_id": None, "name": "Counter", "subtotal": tot["subtotal"], "tax": tot["tax"], "tip": tot["tip"],
             "amount": tot["total"]}
    with D.tx(conn):
        conn.execute("INSERT OR REPLACE INTO bills (party_id, mode, tip_pct, shares, created_at) VALUES (?,?,?,?,?)",
                     (pid, "even", tot["tip_pct"], json.dumps([share]), now))
        conn.execute("DELETE FROM payments WHERE party_id=?", (pid,))
        conn.execute("INSERT INTO payments (id, party_id, guest_id, amount_cents, status, method, paid_at) "
                     "VALUES (?,?,NULL,?, 'paid', ?, ?)", (D.new_id("pay"), pid, tot["total"], method, now))
        D.log(conn, "bill_opened", pid, actor, ts=now, table_id=t["id"], mode="counter", tip_pct=tot["tip_pct"],
              total_cents=tot["total"], payers=1)
        D.log(conn, "payment", pid, actor, ts=now, guest_id=None, amount_cents=tot["total"], method=method,
              table_id=t["id"])
        if t["status"] != "check_requested":
            F.transition(conn, t["id"], "check_requested", actor, now)
        F.transition(conn, t["id"], "paid", actor, now, expect="check_requested")
        F.close_party(conn, t["id"], actor, now, reason="paid")
    return {"closed": True, "amount_cents": tot["total"], "remaining_payers": 0, "remaining_cents": 0,
            "table_id": t["id"], "counter_total": True}


def fmt(cents: int) -> str:
    return f"${cents / 100:,.2f}"
