"""Waitlist: queue, wait-time quotes and best-fit matching."""

from __future__ import annotations

from . import db as D
from . import floor as F


def waiting(conn) -> list[dict]:
    return D.rows(conn, "SELECT * FROM parties WHERE status='waiting' ORDER BY created_at ASC")


def _fits(seats: int, size: int) -> bool:
    """A party may take a table up to 3 seats bigger than it needs."""
    return size <= seats <= size + 3


def estimate_wait_min(conn, size: int, now: float, ahead: list[dict] | None = None) -> float:
    """Simulate the queue: each party ahead takes the soonest table that fits it,
    which then frees again one turn later. The new party gets the next one."""
    tables = D.rows(conn, "SELECT * FROM tables")
    free_at = {t["id"]: F.predicted_free_min(conn, t, now) for t in tables}
    seats = {t["id"]: t["seats"] for t in tables}
    turn = {s: F.median_turn_min(conn, s) for s in set(seats.values())}
    sizes_ahead = [p["size"] for p in (ahead if ahead is not None else waiting(conn))]
    return queue_wait(free_at, seats, turn, sizes_ahead, size)


def queue_wait(free_at: dict, seats: dict, turn: dict, sizes_ahead: list[int], size: int) -> float:
    """The queue simulation as plain arithmetic (also used by the history simulator).
    free_at: minutes until each table is free; seats: seats per table; turn: typical
    turn minutes per table size. Returns inf when no table is big enough."""
    free_at = dict(free_at)
    for psize, is_me in [(s, False) for s in sizes_ahead] + [(size, True)]:
        options = [tid for tid in free_at if _fits(seats[tid], psize)] or \
                  [tid for tid in free_at if seats[tid] >= psize]
        if not options:
            if is_me:
                return float("inf")
            continue  # someone ahead whom no table fits does not block the people behind
        tid = min(options, key=lambda x: (free_at[x], seats[x]))
        if is_me:
            return free_at[tid]
        free_at[tid] = free_at[tid] + turn[seats[tid]] + F.CLEAN_MIN
    return 0.0


def quote(conn, size: int, now: float | None = None) -> dict:
    """Wait quote as a range, never a single number."""
    now = now if now is not None else D.now()
    est = estimate_wait_min(conn, size, now)
    return quote_range(est)


def quote_range(est: float) -> dict:
    """Turn an estimated wait in minutes into the quoted range. "Right away"
    (0 to 0) is only quoted when the estimate is zero, which the queue simulation
    returns only for a fitting table that is available now; a table that still
    has to be cleaned or vacated always gets a real range."""
    if est == float("inf"):
        return {"possible": False, "lo": None, "hi": None, "est": None}
    if est <= 0:
        return {"possible": True, "lo": 0, "hi": 0, "est": 0}
    lo = max(0, int(est * 0.85 // 5 * 5))
    hi = int(-(-est * 1.2 // 5) * 5)
    if hi - lo < 5:
        hi = lo + 5
    return {"possible": True, "lo": lo, "hi": hi, "est": round(est, 1)}


def join(conn, name: str, size: int, source: str = "host", guest_addr: str | None = None,
         needs: str = "", now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    try:
        size = int(size)
    except (TypeError, ValueError, OverflowError):
        size = 0
    if size < 1 or size > 20:
        raise F.FloorError("Party size must be between 1 and 20.")
    name = " ".join(str(name or "").split())[:40] or "Guest"
    needs = str(needs or "")[:200]
    if not D.one(conn, "SELECT 1 AS x FROM tables WHERE seats>=? LIMIT 1", size):
        raise F.FloorError(f"We have no table that seats {size}. Please ask the host about combining tables.")
    if guest_addr:
        # The same person sending the form again is a correction, not a new party:
        # they keep their place in line, their wait so far and the quote they were given.
        with D.tx(conn):
            cur = D.one(conn, "SELECT * FROM parties WHERE guest_addr=? AND status IN ('waiting','assigned') "
                              "ORDER BY created_at DESC LIMIT 1", guest_addr)
            if cur:
                if cur["status"] == "waiting":
                    conn.execute("UPDATE parties SET name=?, size=?, needs=? WHERE id=?", (name, size, needs, cur["id"]))
                    D.log(conn, "waitlist_updated", cur["id"], source, ts=now, size=size, was_size=cur["size"])
                old = {"possible": True, "lo": cur["quoted_lo"], "hi": cur["quoted_hi"], "est": None}
                return {"party_id": cur["id"], "position": position(conn, cur["id"]), "quote": old,
                        "updated": True, "status": cur["status"]}
    q = quote(conn, size, now)
    if not q["possible"]:
        raise F.FloorError(f"We have no table that seats {size}. Please ask the host about combining tables.")
    with D.tx(conn):
        pid = F.create_party(conn, name, size, source, now, guest_addr=guest_addr, needs=needs)
        conn.execute("UPDATE parties SET quoted_lo=?, quoted_hi=? WHERE id=?", (q["lo"], q["hi"], pid))
        D.log(conn, "waitlist_joined", pid, source, ts=now, size=size, quoted_lo=q["lo"], quoted_hi=q["hi"])
    return {"party_id": pid, "position": position(conn, pid), "quote": q, "updated": False, "status": "waiting"}


def position(conn, party_id: str) -> int | None:
    ids = [p["id"] for p in waiting(conn)]
    return ids.index(party_id) + 1 if party_id in ids else None


def leave(conn, party_id: str, actor: str = "guest", now: float | None = None):
    now = now if now is not None else D.now()
    with D.tx(conn):
        cur = conn.execute("UPDATE parties SET status='left', closed_at=? WHERE id=? AND status='waiting'",
                           (now, party_id))
        if cur.rowcount:
            D.log(conn, "waitlist_left", party_id, actor, ts=now)


def best_fit(conn, table_id: str, now: float | None = None) -> dict | None:
    """Which waiting party should get this table: fit first, then time waited."""
    now = now if now is not None else D.now()
    t = F.table(conn, table_id)
    best, best_score = None, None
    for p in waiting(conn):
        if p["size"] > t["seats"]:
            continue
        wasted = t["seats"] - p["size"]
        waited = (now - p["created_at"]) / 60
        score = waited - 8 * wasted  # each wasted seat costs 8 minutes of priority
        if best_score is None or score > best_score:
            best, best_score = p, score
    if best:
        best = {**best, "waited_min": round((now - best["created_at"]) / 60), "wasted": t["seats"] - best["size"]}
    return best


def guest_status(conn, addr: str, now: float | None = None) -> dict | None:
    """What a waiting guest may see: their own position, quote and (once assigned) their table."""
    now = now if now is not None else D.now()
    p = D.one(conn, "SELECT * FROM parties WHERE guest_addr=? AND status IN ('waiting','assigned') "
                    "ORDER BY created_at DESC LIMIT 1", addr)
    if not p:
        return None
    out = {"party_id": p["id"], "name": p["name"], "size": p["size"], "status": p["status"],
           "waited_min": round((now - p["created_at"]) / 60), "quoted_lo": p["quoted_lo"], "quoted_hi": p["quoted_hi"]}
    if p["status"] == "waiting":
        out["position"] = position(conn, p["id"])
        ahead = [x for x in waiting(conn) if x["created_at"] < p["created_at"]]
        est = estimate_wait_min(conn, p["size"], now, ahead)
        out["est_min"] = None if est == float("inf") else round(est)
    else:
        t = F.table(conn, p["table_id"])
        out["table"] = {"id": t["id"], "zone": t["zone"], "join_code": t["join_code"]}
    return out
