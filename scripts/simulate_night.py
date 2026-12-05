"""Seed two weeks of SIMULATED service history so the analytics cards have data.

This is demo data, clearly labelled as such in the README. Live activity from
today onward is real and is logged by the agents themselves.

    uv run python scripts/simulate_night.py            # seed once
    uv run python scripts/simulate_night.py --force    # wipe history before today and re-seed
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import analytics as A  # noqa: E402
from core import billing as B  # noqa: E402
from core import db as D  # noqa: E402
from core import floor as F  # noqa: E402
from core import waitlist as W  # noqa: E402

SIZES = [(1, 8), (2, 46), (3, 12), (4, 22), (5, 5), (6, 5), (8, 2)]
# arrivals per hour on a weekday, by hour of day (11am to 9pm, restaurant time)
RATE = {11: 5, 12: 12, 13: 11, 14: 5, 15: 3, 16: 3, 17: 7, 18: 13, 19: 16, 20: 12, 21: 6}
DAY_MULT = [0.8, 0.85, 0.9, 1.0, 1.35, 1.45, 1.1]  # Mon..Sun
TIPS = [(0, 4), (15, 16), (18, 34), (20, 30), (22, 11), (25, 5)]  # tip percent, weight
NO_SHOW_RATE = 0.05  # of parties called from the waitlist, how many never come to the held table
LARGE_TABLE_DRAG = {6: 0.26, 8: 0.12}  # extra share of cooking and eating time at the big tables
STAGES = ["seated", "ordered", "served", "check_requested", "paid", "dirty", "available"]


def clip(x, lo, hi):
    return max(lo, min(hi, x))


def today_midnight(conn, now: float | None = None) -> float:
    """Start of today on the restaurant's clock."""
    d = A.local(now if now is not None else D.now(), conn)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def simulate(conn, days: int = 14, seed: int = 7, today_start: float | None = None) -> dict:
    rng = random.Random(seed)
    zone = A.tz(conn)
    if today_start is None:
        today_start = today_midnight(conn)
    today = dt.datetime.fromtimestamp(today_start + 1, zone).date()
    cfg = F.cfg(conn)
    th = cfg.get("thresholds_min", {})
    th_order, th_check, th_dirty = th.get("no_order", 5), th.get("check_wait", 5), th.get("dirty", 4)
    th_held, th_req = th.get("held", 10), th.get("request_open", 3)
    tax_pct = float(cfg.get("tax_rate", 0.0)) * 100
    default_turn = cfg.get("default_turn_min", {})
    tables = D.rows(conn, "SELECT id, seats FROM tables")
    seats = {t["id"]: t["seats"] for t in tables}
    servers = [s["id"] for s in D.rows(conn, "SELECT id FROM staff WHERE role='server'")]
    menu = D.rows(conn, "SELECT id, name FROM menu_items")
    stats = {"parties": 0, "walkaways": 0, "no_shows": 0, "requests": 0, "quotes": 0}
    turns: dict[int, list[tuple[float, float]]] = {n: [] for n in set(seats.values())}  # seats -> (closed at, minutes)

    def ev(ts, type_, entity, actor="system", **payload):
        D.log(conn, type_, entity, actor, ts=ts, **payload)

    def timer(ts, table_id, flag):
        ev(ts, "alert", table_id, "floor_watch", kind="timer", timer=True, flag=flag, table_id=table_id)

    def typical_turn(n_seats: int, at: float) -> float:
        """What F.median_turn_min would say at that moment: the median of recent
        finished turns at tables of this size, or the configured default."""
        seen = [m for closed, m in turns[n_seats][-200:] if closed <= at]
        return statistics.median(seen) if len(seen) >= 5 else float(default_turn.get(str(n_seats), 60))

    def quote(size: int, at: float, book: dict, queued: list[tuple[float, int]]) -> dict:
        """The wait a host would have quoted on arrival: the real queue maths
        (W.queue_wait, W.quote_range) and the real table prediction (F.free_in_min)
        over the floor as it stood at that moment."""
        turn = {n: typical_turn(n, at) for n in turns}
        free = {}
        for tid, visits in book.items():
            cur = next((v for v in visits if v["start"] <= at < v["free"]), None)
            if not cur:
                free[tid] = 0.0
                continue
            since, status = max((x for x in cur["states"] if x[0] <= at), key=lambda x: x[0])
            free[tid] = F.free_in_min(status, turn[seats[tid]], (at - cur["start"]) / 60, (at - since) / 60)
        return W.quote_range(W.queue_wait(free, seats, turn, [n for start, n in queued if start > at], size))

    with D.tx(conn):
        for d in range(days, 0, -1):
            day = today - dt.timedelta(days=d)
            midnight = dt.datetime.combine(day, dt.time(0), tzinfo=zone)

            def clock(hours: float) -> float:
                return (midnight + dt.timedelta(hours=hours)).timestamp()

            day0 = clock(0)
            wd = day.weekday()
            free_at = {t["id"]: day0 for t in tables}
            book = {t["id"]: [] for t in tables}     # every visit of the day, per table
            queued: list[tuple[float, int]] = []     # (time their table comes up, size) of parties that waited
            arrivals = []
            for hour, rate in RATE.items():
                n = max(0, round(rng.gauss(rate * DAY_MULT[wd], math.sqrt(rate))))
                arrivals += [clock(hour + rng.random()) for _ in range(n)]
            for k in range(rng.randint(1, 3)):  # a few dishes run out each day
                m = rng.choice(menu)
                ev(clock(rng.uniform(13, 21)), "item_out", m["id"], rng.choice(servers), name=m["name"],
                   reason="sold out", hours=None)
            srv_i = 0
            for t in sorted(arrivals):
                size = rng.choices([s for s, _ in SIZES], [w for _, w in SIZES])[0]
                fits = [x for x in tables if size <= x["seats"] <= size + 3] or [x for x in tables if x["seats"] >= size]
                tb = min(fits, key=lambda x: (max(t, free_at[x["id"]]), x["seats"]))
                tid = tb["id"]
                start = max(t, free_at[tid])
                wait = start - t
                pid = D.new_id("party")
                lo = hi = None
                if wait > 30:
                    q = quote(size, t, book, queued)
                    lo, hi = q["lo"], q["hi"]
                    stats["quotes"] += 1
                    ev(t, "waitlist_joined", pid, "host", size=size, quoted_lo=lo, quoted_hi=hi)
                if wait > rng.uniform(20, 50) * 60:  # ran out of patience
                    gone = t + rng.uniform(15, 30) * 60
                    conn.execute("INSERT INTO parties (id, name, size, status, created_at, closed_at, quoted_lo, quoted_hi, source) "
                                 "VALUES (?,?,?,?,?,?,?,?, 'sim')", (pid, "Walk-in", size, "left", t, gone, lo, hi))
                    ev(gone, "waitlist_left", pid, "guest")
                    stats["walkaways"] += 1
                    continue
                server = servers[srv_i % len(servers)]
                srv_i += 1
                if wait > 30:
                    queued.append((start, size))
                if wait > 30 and rng.random() < NO_SHOW_RATE:
                    # called from the waitlist, table held, nobody comes: the host releases it
                    release = start + rng.uniform(th_held + 0.5, th_held + 5) * 60
                    ev(start, "party_assigned", pid, "host", table_id=tid, size=size, seats=tb["seats"],
                       wasted=tb["seats"] - size, server=server, waited_s=round(wait, 1), quoted_lo=lo, quoted_hi=hi)
                    ev(start, "table_state", tid, "host", frm="available", to="held", party_id=pid, dwell_s=0)
                    timer(start + th_held * 60, tid, "held")
                    ev(release, "table_state", tid, "host", frm="held", to="available", party_id=pid,
                       dwell_s=round(release - start, 1))
                    ev(release, "no_show", pid, "host", table_id=tid)
                    conn.execute(
                        "INSERT INTO parties (id, name, size, status, created_at, quoted_lo, quoted_hi, table_id, "
                        "assigned_at, closed_at, source) VALUES (?,?,?,?,?,?,?,?,?,?, 'sim')",
                        (pid, "Walk-in", size, "left", t, lo, hi, tid, start, release))
                    book[tid].append({"start": start, "free": release, "states": [(start, "held")]})
                    free_at[tid] = release
                    stats["no_shows"] += 1
                    continue
                # bigger parties and bigger tables take longer to order for, cook for and eat
                big = 1 + 0.17 * (size - 2) + 0.05 * (tb["seats"] - 2) + LARGE_TABLE_DRAG.get(tb["seats"], 0)
                dwell = {
                    "seated": clip(rng.lognormvariate(1.2, 0.5), 1, 14) * 60,
                    "ordered": clip(rng.gauss(14, 4), 6, 30) * 60 * big,
                    "served": clip(rng.gauss(24, 7), 10, 50) * 60 * big,
                    "check_requested": clip(rng.lognormvariate(1.6, 0.45), 2, 18) * 60,
                    "dirty": clip(rng.lognormvariate(0.95, 0.45), 1.5, 12) * 60,
                }
                ts = start
                ev(ts, "party_assigned", pid, "host", table_id=tid, size=size, seats=tb["seats"],
                   wasted=tb["seats"] - size, server=server, waited_s=round(wait, 1), quoted_lo=lo, quoted_hi=hi)
                ev(ts, "table_state", tid, "host", frm="available", to="seated", party_id=pid, dwell_s=0)
                states = [(ts, "seated")]
                for frm, to in zip(STAGES, STAGES[1:]):
                    step = dwell.get(frm, 5)
                    if frm == "seated" and step > th_order * 60:
                        timer(ts + th_order * 60, tid, "no_order")
                    if frm == "check_requested" and step > th_check * 60:
                        timer(ts + th_check * 60, tid, "check_wait")
                    if frm == "dirty" and step > th_dirty * 60:
                        timer(ts + th_dirty * 60, tid, "dirty")
                    ts += step
                    if to == "check_requested":
                        check_at = ts
                    if to == "paid":
                        paid_at = ts
                    ev(ts, "table_state", tid, server, frm=frm, to=to, party_id=pid, dwell_s=round(step, 1))
                    states.append((ts, to))
                book[tid].append({"start": start, "free": ts, "states": states})
                free_at[tid] = ts
                turns[tb["seats"]].append((paid_at, (paid_at - start) / 60))
                conn.execute(
                    "INSERT INTO parties (id, name, size, status, created_at, quoted_lo, quoted_hi, table_id, "
                    "assigned_at, seated_at, closed_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?, 'sim')",
                    (pid, "Walk-in", size, "done", t, lo, hi, tid, start, start, paid_at))
                # the check: food and drink, then tax and tip on top, kept apart so net sales can be reported
                subtotal = round(size * rng.uniform(22, 40) * 100)
                tip_pct = rng.choices([p for p, _ in TIPS], [w for _, w in TIPS])[0]
                tax, tip = B.pct_of(subtotal, tax_pct), B.pct_of(subtotal, tip_pct)
                share = {"guest_id": None, "name": "Table", "subtotal": subtotal, "tax": tax, "tip": tip,
                         "amount": subtotal + tax + tip}
                conn.execute("INSERT OR REPLACE INTO bills (party_id, mode, tip_pct, shares, created_at) VALUES (?,?,?,?,?)",
                             (pid, "even", tip_pct, json.dumps([share]), check_at))
                conn.execute("INSERT INTO payments (id, party_id, amount_cents, status, method, paid_at) VALUES (?,?,?, 'paid', 'card', ?)",
                             (D.new_id("pay"), pid, share["amount"], paid_at))
                for _ in range(rng.choices([0, 1, 2], [45, 40, 15])[0]):
                    rt = start + rng.uniform(8, 45) * 60
                    rtype = rng.choices(["water", "order", "cutlery", "check", "problem"], [35, 20, 15, 22, 8])[0]
                    ack = clip(rng.lognormvariate(0.3, 0.7), 0.3, 12) * 60
                    res = ack + clip(rng.gauss(2, 1), 0.5, 6) * 60
                    rid = D.new_id("req")
                    conn.execute("INSERT INTO requests (id, table_id, party_id, type, status, created_at, ack_at, resolved_at, staff_id) "
                                 "VALUES (?,?,?,?, 'resolved', ?,?,?,?)", (rid, tid, pid, rtype, rt, rt + ack, rt + res, server))
                    if ack > th_req * 60:
                        timer(rt + th_req * 60, tid, "request_open")
                    ev(rt + ack, "request_ack", rid, server, table_id=tid, type=rtype, wait_s=round(ack, 1))
                    ev(rt + res, "request_resolved", rid, server, table_id=tid, type=rtype, total_s=round(res, 1))
                    stats["requests"] += 1
                stats["parties"] += 1
        D.set_meta(conn, "sim_seeded", {"days": days, "seed": seed})
    return stats


def wipe_history(conn, before: float):
    with D.tx(conn):
        conn.execute("DELETE FROM events WHERE ts<? AND type!='seeded'", (before,))
        conn.execute("DELETE FROM payments WHERE party_id IN (SELECT id FROM parties WHERE source='sim')")
        conn.execute("DELETE FROM bills WHERE party_id IN (SELECT id FROM parties WHERE source='sim')")
        conn.execute("DELETE FROM requests WHERE party_id IN (SELECT id FROM parties WHERE source='sim')")
        conn.execute("DELETE FROM parties WHERE source='sim'")
        conn.execute("DELETE FROM meta WHERE k='sim_seeded'")


if __name__ == "__main__":
    conn = D.connect()
    D.seed(conn)
    today = today_midnight(conn)
    if D.get_meta(conn, "sim_seeded"):
        if "--force" not in sys.argv:
            print("History already seeded. Use --force to wipe and re-seed.")
            sys.exit(0)
        wipe_history(conn, today)
    print("Seeded simulated history:", simulate(conn, today_start=today))
