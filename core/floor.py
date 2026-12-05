"""Table state machine, seating ranker, timers and free-time prediction."""

from __future__ import annotations

import statistics

from . import db as D

STATES = ["available", "held", "seated", "ordered", "served", "check_requested", "paid", "dirty"]

ALLOWED = {
    "available": {"held", "seated"},
    "held": {"seated", "available"},
    "seated": {"ordered", "check_requested", "dirty"},
    "ordered": {"served", "ordered", "check_requested"},
    "served": {"ordered", "check_requested"},
    "check_requested": {"paid", "ordered", "dirty"},
    "paid": {"dirty"},
    "dirty": {"available"},
}

# How far through a meal each stage is; used to predict when a table frees.
STAGE_PROGRESS = {"held": 0.0, "seated": 0.1, "ordered": 0.3, "served": 0.6,
                  "check_requested": 0.9, "paid": 0.97, "dirty": 1.0}
CLEAN_MIN = 4


class FloorError(Exception):
    """A rule was broken; the message is safe to show to the user."""


def cfg(conn) -> dict:
    return D.get_meta(conn, "restaurant", {})


def table(conn, table_id: str) -> dict:
    t = D.one(conn, "SELECT * FROM tables WHERE id=?", table_id)
    if not t:
        raise FloorError(f"There is no table {table_id}.")
    return t


def transition(conn, table_id: str, to: str, actor: str = "system", now: float | None = None,
               expect: str | None = None, force: bool = False) -> dict:
    """Move a table to a new state. Must be called inside D.tx().

    The UPDATE is conditional on the state we read, so a double tap or a stale
    card changes nothing and raises a FloorError instead.
    """
    now = now if now is not None else D.now()
    if to not in STATES:  # even a forced move must land on a real state
        raise FloorError(f"'{to}' is not a table state.")
    t = table(conn, table_id)
    frm = t["status"]
    if expect and frm != expect:
        raise FloorError(f"{table_id} is {frm.replace('_', ' ')} right now, so that step does not apply (it was probably already done).")
    if not force and to not in ALLOWED.get(frm, set()):
        raise FloorError(f"{table_id} cannot go from '{frm.replace('_', ' ')}' to '{to.replace('_', ' ')}'.")
    # A same-state step (a second order while the first is still cooking) keeps
    # the stage clock running: the stage did not start again. Its event carries
    # no dwell, so the time is counted once, when the table really leaves the stage.
    same = frm == to
    cur = conn.execute(
        "UPDATE tables SET status=?, status_since=? WHERE id=? AND status=?",
        (to, t["status_since"] if same else now, table_id, frm)
    )
    if cur.rowcount != 1:
        raise FloorError(f"{table_id} was just changed by someone else. Please refresh.")
    D.log(conn, "table_state", table_id, actor, ts=now, frm=frm, to=to, party_id=t["party_id"],
          dwell_s=0 if same else round(now - t["status_since"], 1))
    return table(conn, table_id)


def _free_table(conn, table_id: str):
    """Inside a tx: detach the party and server and rotate the join code, so a
    code handed to the previous party (or to a no-show) cannot open the next one."""
    conn.execute("UPDATE tables SET party_id=NULL, server_id=NULL, join_code=? WHERE id=?", (D.new_code(), table_id))


# ---- seating ---------------------------------------------------------------

def server_load(conn) -> list[dict]:
    """Servers on shift with open covers and tables, least-loaded first."""
    return D.rows(conn, """
        SELECT s.id, s.name, s.last_seated_at,
               COALESCE(SUM(CASE WHEN t.id IS NOT NULL THEN p.size END), 0) AS covers,
               COUNT(t.id) AS tables
        FROM staff s
        LEFT JOIN tables t ON t.server_id = s.id AND t.status NOT IN ('available','dirty')
        LEFT JOIN parties p ON p.id = t.party_id
        WHERE s.role='server' AND s.on_shift=1
        GROUP BY s.id ORDER BY covers ASC, s.last_seated_at ASC, s.id ASC""")


def next_server(conn) -> dict | None:
    load = server_load(conn)
    return load[0] if load else None


def rank_tables(conn, size: int, limit: int = 4) -> list[dict]:
    """Free tables that fit, smallest first (fewest wasted seats)."""
    out = D.rows(conn, "SELECT * FROM tables WHERE status='available' AND seats>=? "
                       "ORDER BY seats ASC, CAST(col AS INTEGER) ASC, id ASC LIMIT ?", size, limit)
    srv = next_server(conn)
    for t in out:
        t["wasted"] = t["seats"] - size
        t["server"] = srv
    return out


def create_party(conn, name: str, size: int, source: str, now: float, guest_addr: str | None = None,
                 needs: str = "", status: str = "waiting") -> str:
    pid = D.new_id("party")
    conn.execute(
        "INSERT INTO parties (id, name, size, status, needs, created_at, guest_addr, source) "
        "VALUES (?,?,?,?,?,?,?,?)", (pid, name, size, status, needs, now, guest_addr, source))
    return pid


def assign_table(conn, party_id: str, table_id: str, actor: str = "host", now: float | None = None,
                 hold: bool = False) -> dict:
    """Give a free table to a party. hold=True keeps it 'held' until guests arrive and scan."""
    now = now if now is not None else D.now()
    with D.tx(conn):
        p = D.one(conn, "SELECT * FROM parties WHERE id=?", party_id)
        if not p or p["status"] not in ("waiting", "assigned"):
            raise FloorError("That party is no longer waiting.")
        t = table(conn, table_id)
        if t["seats"] < p["size"]:
            raise FloorError(f"{table_id} seats {t['seats']}, but the party is {p['size']}.")
        if p["status"] == "assigned" and p["table_id"] and p["table_id"] != table_id:
            # the party is being moved: give back the table that was held for it
            old = D.one(conn, "SELECT * FROM tables WHERE id=?", p["table_id"])
            if old and old["party_id"] == party_id and old["status"] == "held":
                transition(conn, old["id"], "available", actor, now, expect="held")
                _free_table(conn, old["id"])  # the party was shown this table's code
        srv = next_server(conn)
        transition(conn, table_id, "held" if hold else "seated", actor, now, expect="available")
        conn.execute("UPDATE tables SET party_id=?, server_id=? WHERE id=?",
                     (party_id, srv["id"] if srv else None, table_id))
        conn.execute(
            "UPDATE parties SET status=?, table_id=?, assigned_at=?, seated_at=? WHERE id=?",
            ("assigned" if hold else "seated", table_id, now, None if hold else now, party_id))
        if srv:
            conn.execute("UPDATE staff SET last_seated_at=? WHERE id=?", (now, srv["id"]))
        D.log(conn, "party_assigned", party_id, actor, ts=now, table_id=table_id, size=p["size"],
              seats=t["seats"], wasted=t["seats"] - p["size"], server=srv["id"] if srv else None,
              waited_s=round(now - p["created_at"], 1), quoted_lo=p["quoted_lo"], quoted_hi=p["quoted_hi"])
    return table(conn, table_id)


def join_by_code(conn, code: str, addr: str, name: str = "Guest", now: float | None = None) -> dict:
    """A guest scans the table QR. Returns {'table', 'party', 'guest'} for that guest only."""
    now = now if now is not None else D.now()
    code = str(code or "").strip().upper()
    name = " ".join(str(name or "").split())[:40] or "Guest"
    with D.tx(conn):
        t = D.one(conn, "SELECT * FROM tables WHERE join_code=?", code)
        if not t:
            raise FloorError("That table code is not valid. Please scan the QR on your table again.")
        if t["status"] in ("dirty", "paid"):
            raise FloorError("This table is being reset for the next guests. Please see the host.")
        existing = D.one(conn, "SELECT * FROM guests WHERE addr=? AND active=1", addr)
        if existing and existing["table_id"] != t["id"]:
            owes = D.one(conn, "SELECT amount_cents FROM payments WHERE party_id=? AND guest_id=? AND status='due' "
                               "AND amount_cents>0", existing["party_id"], existing["id"])
            still_there = D.one(conn, "SELECT 1 AS x FROM tables WHERE id=? AND party_id=?",
                                existing["table_id"], existing["party_id"])
            if owes and still_there:  # leaving now would strand a share nobody else can pay
                raise FloorError(f"You still have ${owes['amount_cents'] / 100:,.2f} to pay at table "
                                 f"{existing['table_id']}. Please pay your share there first, or ask your server "
                                 "to settle it, and then join the new table.")
            conn.execute("UPDATE guests SET active=0 WHERE id=?", (existing["id"],))
            existing = None
        # a party this guest put on the waitlist and that is still waiting for a table
        mine = D.one(conn, "SELECT * FROM parties WHERE guest_addr=? AND status='waiting' "
                           "ORDER BY created_at DESC LIMIT 1", addr)
        if t["status"] == "available":  # self-seating straight from the QR
            srv = next_server(conn)
            if mine and mine["size"] <= t["seats"]:
                # the waitlist party sits down by itself: it is the same party, with its size, wait and quote
                pid, size, waited = mine["id"], mine["size"], round(now - mine["created_at"], 1)
                qlo, qhi = mine["quoted_lo"], mine["quoted_hi"]
                conn.execute("UPDATE parties SET status='seated', table_id=?, seated_at=?, assigned_at=? WHERE id=?",
                             (t["id"], now, now, pid))
            else:
                pid, size, waited = create_party(conn, name, 1, "qr", now, status="seated"), 1, 0
                qlo = qhi = None
                conn.execute("UPDATE parties SET table_id=?, seated_at=?, assigned_at=? WHERE id=?",
                             (t["id"], now, now, pid))
            transition(conn, t["id"], "seated", "guest", now, expect="available")
            conn.execute("UPDATE tables SET party_id=?, server_id=? WHERE id=?",
                         (pid, srv["id"] if srv else None, t["id"]))
            if srv:
                conn.execute("UPDATE staff SET last_seated_at=? WHERE id=?", (now, srv["id"]))
            D.log(conn, "party_assigned", pid, "guest", ts=now, table_id=t["id"], size=size,
                  seats=t["seats"], wasted=t["seats"] - size, server=srv["id"] if srv else None, waited_s=waited,
                  quoted_lo=qlo, quoted_hi=qhi, self_seated=True)
        else:
            pid = t["party_id"]
            if t["status"] == "held":  # waitlisted party arrives
                transition(conn, t["id"], "seated", "guest", now, expect="held")
                conn.execute("UPDATE parties SET status='seated', seated_at=? WHERE id=?", (now, pid))
        # seated now, so no longer in the queue: close any waiting entry that was not the one just seated
        for w in D.rows(conn, "SELECT id FROM parties WHERE guest_addr=? AND status='waiting' AND id!=?", addr, pid or ""):
            conn.execute("UPDATE parties SET status='left', closed_at=? WHERE id=?", (now, w["id"]))
            D.log(conn, "waitlist_closed", w["id"], "guest", ts=now, reason="seated_elsewhere", table_id=t["id"])
        if existing:
            gid = existing["id"]
        else:
            n = D.one(conn, "SELECT COUNT(*) AS c FROM guests WHERE party_id=? AND active=1", pid)["c"]
            if n >= t["seats"]:
                raise FloorError(f"Table {t['id']} is full ({t['seats']} seats). Please see the host.")
            gid = D.new_id("g")
            conn.execute("INSERT INTO guests (id, party_id, table_id, addr, name, joined_at) VALUES (?,?,?,?,?,?)",
                         (gid, pid, t["id"], addr, name, now))
            # the party is at least as big as the number of phones that joined
            conn.execute("UPDATE parties SET size=MAX(size, ?) WHERE id=?", (n + 1, pid))
            D.log(conn, "guest_joined", pid, "guest", ts=now, table_id=t["id"], guest_id=gid)
    return guest_view(conn, addr)


def guest_view(conn, addr: str) -> dict | None:
    """Everything a guest may know about the floor: their own table and party. Nothing else."""
    g = D.one(conn, "SELECT * FROM guests WHERE addr=? AND active=1", addr)
    if not g:
        return None
    t = table(conn, g["table_id"])
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", g["party_id"])
    if t["party_id"] != g["party_id"] or (p and p["status"] in ("done", "left")):
        conn.execute("UPDATE guests SET active=0 WHERE id=?", (g["id"],))
        return None
    mates = D.rows(conn, "SELECT id, name FROM guests WHERE party_id=? AND active=1 ORDER BY joined_at", g["party_id"])
    srv = D.one(conn, "SELECT name FROM staff WHERE id=?", t["server_id"]) if t["server_id"] else None
    return {
        "guest": {"id": g["id"], "name": g["name"]},
        "table": {"id": t["id"], "zone": t["zone"], "seats": t["seats"], "status": t["status"]},
        "party": {"id": p["id"], "size": p["size"], "members": mates},
        "server": srv["name"] if srv else None,
    }


def mark(conn, table_id: str, to: str, actor: str, now: float | None = None) -> dict:
    """Staff-driven single step (served, check_requested, dirty...)."""
    with D.tx(conn):
        return transition(conn, table_id, to, actor, now)


def close_party(conn, table_id: str, actor: str, now: float, reason: str = "paid"):
    """Inside a tx: party leaves, table goes dirty, bussing task is logged."""
    t = table(conn, table_id)
    if t["status"] == "available":
        raise FloorError(f"{table_id} is free; there is nobody to clear.")
    if t["status"] == "dirty":
        p = D.one(conn, "SELECT status FROM parties WHERE id=?", t["party_id"]) if t["party_id"] else None
        if not p or p["status"] in ("done", "left"):
            return  # already closed: a second tap must not rewrite the party or log another bussing task
    else:
        transition(conn, table_id, "dirty", actor, now, force=(reason != "paid"))
    if t["party_id"]:
        conn.execute("UPDATE parties SET status=?, closed_at=? WHERE id=?",
                     ("done" if reason == "paid" else "left", now, t["party_id"]))
        conn.execute("UPDATE guests SET active=0 WHERE party_id=?", (t["party_id"],))
        conn.execute("UPDATE requests SET status='resolved', resolved_at=? WHERE party_id=? AND status!='resolved'",
                     (now, t["party_id"]))
    D.log(conn, "bussing_needed", table_id, actor, ts=now, party_id=t["party_id"], reason=reason)


def clean_table(conn, table_id: str, actor: str, now: float | None = None) -> dict:
    """Busser finished: table is available again with a fresh join code."""
    now = now if now is not None else D.now()
    with D.tx(conn):
        transition(conn, table_id, "available", actor, now, expect="dirty")
        _free_table(conn, table_id)
        conn.execute("DELETE FROM alerts WHERE table_id=?", (table_id,))
    return table(conn, table_id)


def release_hold(conn, table_id: str, actor: str, now: float | None = None):
    """A held table whose party never showed goes back to available."""
    now = now if now is not None else D.now()
    with D.tx(conn):
        t = table(conn, table_id)
        transition(conn, table_id, "available", actor, now, expect="held")
        _free_table(conn, table_id)  # the no-show was given this code; it must not open the next party's table
        if t["party_id"]:
            conn.execute("UPDATE parties SET status='left', closed_at=? WHERE id=?", (now, t["party_id"]))
            D.log(conn, "no_show", t["party_id"], actor, ts=now, table_id=table_id)


# ---- timers and prediction -------------------------------------------------

def median_turn_min(conn, seats: int) -> float:
    """Median seated-to-closed minutes for tables of this size, from history."""
    r = D.rows(conn, """SELECT (p.closed_at - p.seated_at)/60.0 AS m FROM parties p
                        JOIN tables t ON t.id = p.table_id
                        WHERE p.status='done' AND p.seated_at IS NOT NULL AND t.seats=?
                        ORDER BY p.closed_at DESC LIMIT 200""", seats)
    vals = [x["m"] for x in r if x["m"] and x["m"] > 5]
    if len(vals) >= 5:
        return statistics.median(vals)
    d = cfg(conn).get("default_turn_min", {})
    return float(d.get(str(seats), 60))


def predicted_free_min(conn, t: dict, now: float) -> float:
    """Minutes until this table can take a new party (0 if available)."""
    if t["status"] in ("available", "dirty"):
        return free_in_min(t["status"], 0.0, 0.0, (now - t["status_since"]) / 60)
    turn = median_turn_min(conn, t["seats"])
    p = D.one(conn, "SELECT seated_at, assigned_at FROM parties WHERE id=?", t["party_id"]) if t["party_id"] else None
    start = (p and (p["seated_at"] or p["assigned_at"])) or t["status_since"]
    return free_in_min(t["status"], turn, (now - start) / 60, (now - t["status_since"]) / 60)


def free_in_min(status: str, turn_min: float, since_start_min: float, in_state_min: float) -> float:
    """The prediction itself, as plain arithmetic (also used by the history simulator).
    Only an available table is free now: one that still has to be cleaned or
    vacated is never under 2 minutes away, however long it has sat."""
    if status == "available":
        return 0.0
    if status == "dirty":
        return max(2.0, CLEAN_MIN - in_state_min)
    by_clock = turn_min - since_start_min
    by_stage = turn_min * (1 - STAGE_PROGRESS.get(status, 0.2))
    # a table already at the check is close, even if the clock says otherwise
    remaining = min(by_clock, by_stage) if status in ("check_requested", "paid") else max(by_clock, by_stage * 0.5)
    return max(2.0, remaining) + CLEAN_MIN


def floor_snapshot(conn, now: float | None = None) -> list[dict]:
    """Staff-only: every table with timers, flags and predicted free time."""
    now = now if now is not None else D.now()
    th = cfg(conn).get("thresholds_min", {})
    out = []
    for t in D.rows(conn, "SELECT * FROM tables ORDER BY row, CAST(col AS INTEGER)"):
        mins = (now - t["status_since"]) / 60
        p = D.one(conn, "SELECT name, size, seated_at FROM parties WHERE id=?", t["party_id"]) if t["party_id"] else None
        srv = D.one(conn, "SELECT name FROM staff WHERE id=?", t["server_id"]) if t["server_id"] else None
        oldest = D.one(conn, "SELECT MIN(created_at) AS c, COUNT(*) AS n FROM requests WHERE table_id=? AND status='open'", t["id"])
        flags = []
        if t["status"] == "seated" and mins >= th.get("no_order", 5):
            flags.append(f"no waiter {mins:.0f} min")
        if t["status"] == "check_requested" and mins >= th.get("check_wait", 5):
            flags.append(f"check waiting {mins:.0f} min")
        if t["status"] == "dirty" and mins >= th.get("dirty", 4):
            flags.append(f"uncleared {mins:.0f} min")
        if t["status"] == "held" and mins >= th.get("held", 10):
            flags.append(f"held {mins:.0f} min, no arrival")
        if oldest["n"] and (now - oldest["c"]) / 60 >= th.get("request_open", 3):
            flags.append(f"request open {(now - oldest['c']) / 60:.0f} min")
        out.append({
            **t, "mins_in_state": round(mins, 1), "party": p, "server": srv["name"] if srv else None,
            "open_requests": oldest["n"], "flags": flags,
            "seated_min": round((now - p["seated_at"]) / 60, 1) if p and p["seated_at"] else None,
            "free_in_min": round(predicted_free_min(conn, t, now), 0),
        })
    return out


def frees_first(conn, size: int = 1, now: float | None = None, limit: int = 3) -> list[dict]:
    """Occupied tables that fit a party of `size`, soonest to free first."""
    snap = [t for t in floor_snapshot(conn, now) if t["seats"] >= size and t["status"] != "available"]
    return sorted(snap, key=lambda t: (t["free_in_min"], t["seats"]))[:limit]
