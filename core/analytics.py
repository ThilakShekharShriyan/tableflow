"""Analytics: everything is computed from the parties, requests, payments and events tables.

Clock rules used throughout this module:

* Days and hours are the RESTAURANT's, not the server's: every timestamp is
  converted with the IANA `timezone` in the restaurant record.
* A service day runs from 4am to 4am, so a table that pays after midnight still
  belongs to the evening it was seated in. Hours after midnight are reported as
  24, 25... and `fmt_hour` prints them as 12am, 1am...
* Money: "revenue" means net sales (food and drink before tax and tip). Tax and
  tips are reported separately, and `collected_cents` is everything paid.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import math
import statistics
from urllib.parse import quote as urlquote
from zoneinfo import ZoneInfo

from . import db as D
from . import floor as F

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STAGE_LABEL = {"seated": "Seated → order taken", "ordered": "Order → served", "served": "Eating",
               "check_requested": "Check → paid", "dirty": "Paid → table clean"}

DEFAULT_TIMEZONE = "America/Los_Angeles"
DEFAULT_HOURS = {"open": "11:00", "close": "22:00"}
SERVICE_DAY_START_H = 4          # a service day runs 4am to 4am, restaurant time
QUOTE_GRACE_MIN = 5              # a quote "held" if the table came within this many minutes of its upper bound
MIN_WAIT_S = 30                  # seated faster than this = did not wait
# `alert` events that are timer breaches. Live pages log kind 'timer'; the other
# names are the kinds older simulated history used for the same breaches.
TIMER_KINDS = {"timer", "no_order", "dirty", "check_wait", "held", "request_open"}


def _median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _pct(xs, p):
    """Nearest-rank percentile: the smallest value with at least p% of the values at or below it."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, max(0, math.ceil(p / 100 * len(xs)) - 1))]


def _r(x, n=1):
    return None if x is None else round(x, n)


def _events(conn, type_, since, until):
    out = D.rows(conn, "SELECT id, ts, entity, actor, payload FROM events WHERE type=? AND ts>=? AND ts<? ORDER BY ts, id",
                 type_, since, until)
    for e in out:
        e.update(json.loads(e["payload"] or "{}"))
    return out


# ---- restaurant clock -------------------------------------------------------

@functools.lru_cache(maxsize=1)
def _seed_restaurant() -> dict:
    try:
        return json.loads(D.SEED_PATH.read_text()).get("restaurant", {})
    except Exception:
        return {}


def _setting(conn, key: str, default):
    """Restaurant setting: this database's record, else the seed file, else a safe default.
    (A database seeded before a setting existed does not have it in its record.)"""
    v = F.cfg(conn).get(key) if conn is not None else None
    if v is None:
        v = _seed_restaurant().get(key)
    return default if v is None else v


@functools.lru_cache(maxsize=8)
def _zone(name: str):
    for n in (name, DEFAULT_TIMEZONE):
        try:
            return ZoneInfo(str(n))
        except Exception:
            continue
    return dt.timezone.utc  # no timezone database on this machine


def tz(conn=None):
    """The restaurant's timezone."""
    return _zone(str(_setting(conn, "timezone", DEFAULT_TIMEZONE)))


def local(ts: float, conn=None) -> dt.datetime:
    """A timestamp as restaurant wall-clock time."""
    return dt.datetime.fromtimestamp(ts, tz(conn))


def _service(ts: float, zone) -> tuple[dt.date, int]:
    """(service day, hour of that day) for a timestamp. Hours run 4..27."""
    shifted = dt.datetime.fromtimestamp(ts, zone) - dt.timedelta(hours=SERVICE_DAY_START_H)
    return shifted.date(), shifted.hour + SERVICE_DAY_START_H


def _day_start(day: dt.date, zone) -> float:
    return dt.datetime.combine(day, dt.time(SERVICE_DAY_START_H), tzinfo=zone).timestamp()


def weekday_name(ts: float, conn=None) -> str:
    """'Mon'..'Sun' of the service day a timestamp falls in, restaurant time."""
    return DAYS[_service(ts, tz(conn))[0].weekday()]


def shift_window(now: float | None = None, conn=None) -> tuple[float, float]:
    """Today's service so far: from the start of the current service day (4am
    restaurant time) until now."""
    now = now if now is not None else D.now()
    zone = tz(conn)
    return _day_start(_service(now, zone)[0], zone), now + 1


def whole_days(conn, since: float, until: float) -> tuple[float, float]:
    """A multi-day window snapped to whole service days: it ends at the start of
    the service day `until` falls in (so today's partial day is left out) and
    starts the same number of whole days earlier. Shorter windows are returned unchanged."""
    if until - since < 1.5 * 86400:
        return since, until
    zone = tz(conn)
    n = max(1, round((until - since) / 86400))
    end_day = _service(until, zone)[0]
    return _day_start(end_day - dt.timedelta(days=n), zone), _day_start(end_day, zone)


def _minutes(hhmm, default: int) -> int:
    try:
        h, m = str(hhmm).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return default


def _schedule(conn) -> list[tuple[int, int] | None]:
    """Opening hours per weekday (Mon first) as (open, close) minutes after
    midnight, or None when closed. `hours` in the restaurant record is either
    {"open": "11:00", "close": "22:00"} or one such entry per day name."""
    hours = _setting(conn, "hours", DEFAULT_HOURS)
    if not isinstance(hours, dict):
        hours = DEFAULT_HOURS
    d_open, d_close = _minutes(DEFAULT_HOURS["open"], 660), _minutes(DEFAULT_HOURS["close"], 1320)
    per_day = {str(k).lower()[:3]: v for k, v in hours.items()}
    out = []
    for name in DAYS:
        h = per_day[name.lower()] if name.lower() in per_day else hours if "open" in hours else DEFAULT_HOURS
        if not isinstance(h, dict):
            out.append(None)  # closed that day
            continue
        o, c = _minutes(h.get("open"), d_open), _minutes(h.get("close"), d_close)
        out.append((o, c if c > o else c + 24 * 60))  # closing after midnight
    return out


def open_hours(conn, since: float, until: float) -> float:
    """Scheduled opening hours that fall inside [since, until)."""
    zone, sched = tz(conn), _schedule(conn)
    day = dt.datetime.fromtimestamp(since, zone).date() - dt.timedelta(days=1)
    last = dt.datetime.fromtimestamp(until, zone).date()
    total = 0.0
    while day <= last:
        h = sched[day.weekday()]
        if h:
            midnight = dt.datetime.combine(day, dt.time(0), tzinfo=zone)
            o = (midnight + dt.timedelta(minutes=h[0])).timestamp()
            c = (midnight + dt.timedelta(minutes=h[1])).timestamp()
            total += max(0.0, min(c, until) - max(o, since))
        day += dt.timedelta(days=1)
    return total / 3600


# ---- money ------------------------------------------------------------------

def _split_payments(conn, pays: list[dict]) -> dict:
    """Break paid payments into net sales, tax and tip using the bill each belongs to.

    `pays` rows carry party_id, guest_id, amount_cents and the bill's `shares`
    JSON (None when there is no bill). A payment that matches one share uses that
    share's own figures; otherwise the bill's proportions apply. A payment with no
    bill on record (history written before bills were stored for it) cannot be
    itemised: it is treated as tax-inclusive sales with no tip and reported in
    `unitemised_cents`."""
    rate = float(F.cfg(conn).get("tax_rate", 0.0) or 0.0)
    cache: dict[str, list[dict]] = {}
    net = tax = gross = unitemised = 0.0
    per_party: dict[str, float] = {}
    for p in pays:
        a = p["amount_cents"] or 0
        if a <= 0:
            continue
        pid = p["party_id"]
        if pid not in cache:
            try:
                cache[pid] = json.loads(p["shares"]) if p.get("shares") else []
            except (TypeError, ValueError):
                cache[pid] = []
        shares = cache[pid]
        own = next((s for s in shares if s.get("guest_id") == p["guest_id"] and s.get("amount") == a), None)
        if own:
            n, t = own.get("subtotal", 0), own.get("tax", 0)
        elif shares and sum(s.get("amount", 0) for s in shares) > 0:
            whole = sum(s.get("amount", 0) for s in shares)
            n = a * sum(s.get("subtotal", 0) for s in shares) / whole
            t = a * sum(s.get("tax", 0) for s in shares) / whole
        else:
            n = a / (1 + rate)
            t = a - n
            unitemised += a
        net, tax, gross = net + n, tax + t, gross + a
        per_party[pid] = per_party.get(pid, 0.0) + n
    net_c, tax_c, gross_c = round(net), round(tax), round(gross)
    return {"net": net_c, "tax": tax_c, "tips": gross_c - net_c - tax_c, "gross": gross_c,
            "unitemised": round(unitemised), "net_by_party": per_party}


# ---- headline numbers -------------------------------------------------------

def kpis(conn, since: float, until: float) -> dict:
    """Headline numbers for a window (a shift, a day, a week).

    Parties and covers are the parties SEATED in the window, at their current
    size (phones that joined later count; a held table nobody came to does not).
    Revenue is net sales paid in the window. Per-cover revenue is taken over
    finished parties only, so a table still eating does not dilute it."""
    seated = D.rows(conn, """SELECT p.id, p.size, p.status, p.created_at, p.assigned_at, p.seated_at, t.seats
                             FROM parties p LEFT JOIN tables t ON t.id=p.table_id
                             WHERE p.seated_at IS NOT NULL AND p.seated_at>=? AND p.seated_at<?""", since, until)
    covers = sum(p["size"] or 0 for p in seated)
    seats_used = sum(max(p["seats"] or 0, p["size"] or 0) for p in seated)
    finished = [p for p in seated if p["status"] == "done"]
    covers_done = sum(p["size"] or 0 for p in finished)
    waits = [((p["assigned_at"] or p["seated_at"]) - p["created_at"]) / 60 for p in seated if p["created_at"] is not None]
    walk_waits = [w for w in waits if w * 60 > MIN_WAIT_S]

    # wait quotes: a quote held if a table was ready no later than its upper bound plus the grace;
    # a quoted party that gave up and left the waitlist is a quote that did not hold
    offered = D.rows(conn, """SELECT created_at, COALESCE(assigned_at, seated_at) AS ready_at, quoted_hi FROM parties
                              WHERE quoted_hi IS NOT NULL AND COALESCE(assigned_at, seated_at)>=?
                              AND COALESCE(assigned_at, seated_at)<?""", since, until)
    offered = [p for p in offered if p["quoted_hi"] > 0 or p["ready_at"] - p["created_at"] > MIN_WAIT_S]
    held = sum(1 for p in offered if (p["ready_at"] - p["created_at"]) / 60 <= p["quoted_hi"] + QUOTE_GRACE_MIN)
    left_events = _events(conn, "waitlist_left", since, until)
    left_quoted = 0
    for e in left_events:
        p = D.one(conn, "SELECT quoted_hi, assigned_at FROM parties WHERE id=?", e["entity"])
        if p and p["quoted_hi"] is not None and p["assigned_at"] is None:
            left_quoted += 1
    quotes = len(offered) + left_quoted

    turns = D.rows(conn, """SELECT (p.closed_at-p.seated_at)/60.0 AS m, p.size, t.seats FROM parties p
                            JOIN tables t ON t.id=p.table_id
                            WHERE p.status='done' AND p.seated_at>=? AND p.seated_at<?""", since, until)
    by_seats = {}
    for r in turns:
        by_seats.setdefault(r["seats"], []).append(r["m"])

    money = _split_payments(conn, D.rows(conn, """
        SELECT y.party_id, y.guest_id, y.amount_cents, b.shares FROM payments y
        LEFT JOIN bills b ON b.party_id=y.party_id
        WHERE y.status='paid' AND y.paid_at>=? AND y.paid_at<?""", since, until))
    done_money = _split_payments(conn, D.rows(conn, """
        SELECT y.party_id, y.guest_id, y.amount_cents, b.shares FROM payments y
        JOIN parties p ON p.id=y.party_id LEFT JOIN bills b ON b.party_id=y.party_id
        WHERE y.status='paid' AND p.status='done' AND p.seated_at>=? AND p.seated_at<?""", since, until))
    total_seats = D.one(conn, "SELECT SUM(seats) AS s FROM tables")["s"] or 1
    hours, basis = open_hours(conn, since, until), "schedule"
    if hours <= 0:  # service outside the posted hours: fall back to the clock hours that seated anyone
        hours, basis = float(len({int(p["seated_at"] // 3600) for p in seated})), "observed"

    acks = _events(conn, "request_ack", since, until)
    done = _events(conn, "request_resolved", since, until)
    by_type = {}
    for a in acks:
        by_type.setdefault(a.get("type", "other"), []).append(a["wait_s"] / 60)
    alerts = _events(conn, "alert", since, until)
    timers = [a for a in alerts if a.get("timer") or a.get("kind") in TIMER_KINDS]

    return {
        "parties": len(seated), "covers": covers,
        "avg_party": round(covers / len(seated), 1) if seated else None,
        "parties_done": len(finished), "covers_done": covers_done,
        "seat_utilization": round(covers / seats_used, 3) if seats_used else None,
        "seats_wasted": seats_used - covers,
        "median_wait_min": _r(_median(walk_waits)), "p90_wait_min": _r(_pct(walk_waits, 90)),
        "waited_parties": len(walk_waits),
        "quote_accuracy": round(held / quotes, 3) if quotes else None, "quoted_parties": quotes,
        "quote_denominator": quotes, "quotes_held": held, "quotes_left_waitlist": left_quoted,
        "quote_grace_min": QUOTE_GRACE_MIN,
        "median_turn_min": _r(_median([r["m"] for r in turns])),
        "turn_by_seats": {s: _r(_median(v)) for s, v in sorted(by_seats.items())},
        # revenue = net sales (before tax and tip); what was actually paid is collected_cents
        "revenue_cents": money["net"], "net_sales_cents": money["net"],
        "tax_cents": money["tax"], "tips_cents": money["tips"], "collected_cents": money["gross"],
        "unitemised_cents": money["unitemised"],
        "open_hours": round(hours, 2), "open_hours_basis": basis,
        "revpash_cents": round(money["net"] / (total_seats * hours)) if hours > 0 else None,
        "avg_check_per_cover_cents": round(done_money["net"] / covers_done) if covers_done else None,
        "requests": len(acks), "median_ack_min": _r(_median([a["wait_s"] / 60 for a in acks])),
        "p90_ack_min": _r(_pct([a["wait_s"] / 60 for a in acks], 90)),
        "median_resolve_min": _r(_median([d["total_s"] / 60 for d in done])),
        "ack_by_type": {k: _r(_median(v)) for k, v in sorted(by_type.items())},
        "items_out": len(_events(conn, "item_out", since, until)),
        "alerts": len(timers), "notifications": len(alerts) - len(timers),
        "no_shows": len(_events(conn, "no_show", since, until)),
        "walkaways": len(left_events),
    }


def stage_breakdown(conn, since: float, until: float) -> list[dict]:
    """Median minutes a party spends in each stage of a visit.

    Time is summed per (party, stage): a second order while the first is still
    cooking does not start "Order → served" again, and a table that orders dessert
    after eating has both waits added together. Only parties that left the stage count."""
    total, left = {}, set()
    for e in _events(conn, "table_state", since, until):
        frm = e.get("frm")
        if frm not in STAGE_LABEL or e.get("dwell_s") is None:
            continue
        key = (e.get("party_id") or f"event:{e['id']}", frm)
        total[key] = total.get(key, 0.0) + e["dwell_s"] / 60
        if e.get("to") != frm:
            left.add(key)
    dwell = {}
    for key in left:
        dwell.setdefault(key[1], []).append(total[key])
    return [{"stage": k, "label": STAGE_LABEL[k], "median_min": _r(_median(v)), "p90_min": _r(_pct(v, 90)), "n": len(v)}
            for k, v in ((k, dwell.get(k, [])) for k in STAGE_LABEL) if v]


def server_stats(conn, since: float, until: float) -> list[dict]:
    names = {s["id"]: s["name"] for s in D.rows(conn, "SELECT id, name FROM staff")}
    size = {p["id"]: p["size"] or 0 for p in D.rows(
        conn, "SELECT id, size FROM parties WHERE seated_at IS NOT NULL AND seated_at>=? AND seated_at<?", since, until)}
    acks, server_of = {}, {}
    for a in _events(conn, "request_ack", since, until):
        acks.setdefault(a["actor"], []).append(a["wait_s"] / 60)
    for a in _events(conn, "party_assigned", since, until):
        if a.get("server") and a["entity"] in size:  # parties that sat down, at their current size
            server_of[a["entity"]] = a["server"]
    seats = {}
    for pid, sid in server_of.items():
        seats.setdefault(sid, []).append(size[pid])
    out = []
    for sid in sorted(set(acks) | set(seats)):
        out.append({"name": names.get(sid, sid), "parties": len(seats.get(sid, [])), "covers": sum(seats.get(sid, [])),
                    "requests": len(acks.get(sid, [])), "median_ack_min": _r(_median(acks.get(sid, [])))})
    return sorted(out, key=lambda r: -r["covers"])


# ---- hourly load and staffing ----------------------------------------------

def _load(conn, since: float, until: float) -> tuple[list[dict], dict]:
    """Parties seated in the window with their service day, hour and occupied
    10-minute slots, plus the (service day, hour) each slot falls in."""
    zone = tz(conn)
    slot_key: dict[int, tuple] = {}
    out = []
    for p in D.rows(conn, "SELECT seated_at, closed_at, size FROM parties WHERE seated_at IS NOT NULL "
                          "AND seated_at>=? AND seated_at<?", since, until):
        day, hour = _service(p["seated_at"], zone)
        end = p["closed_at"] or p["seated_at"] + 3600
        slots, s = [], int(p["seated_at"] // 600)
        while s * 600 < end:
            if s not in slot_key:
                slot_key[s] = _service(s * 600, zone)
            slots.append(s)
            s += 1
        out.append({"day": day, "hour": hour, "size": p["size"] or 0, "slots": slots})
    return out, slot_key


def _profile(conn, loaded: tuple[list[dict], dict], weekday: int | None) -> tuple[list[dict], int]:
    load, slot_key = loaded
    days = set()
    covers = {}      # (day, hour) -> covers seated
    slots = {}       # 10-minute slot -> tables occupied during it
    for p in load:
        if weekday is not None and p["day"].weekday() != weekday:
            continue
        days.add(p["day"])
        covers[(p["day"], p["hour"])] = covers.get((p["day"], p["hour"]), 0) + p["size"]
        for s in p["slots"]:
            slots[s] = slots.get(s, 0) + 1
    if not days:
        return [], 0
    busy = {}        # (day, hour) -> peak tables occupied at once in that hour
    for s, n in slots.items():
        busy[slot_key[s]] = max(busy.get(slot_key[s], 0), n)
    tps = F.cfg(conn).get("tables_per_server", 4)
    n_tables = D.one(conn, "SELECT COUNT(*) AS c FROM tables")["c"]
    busy = {k: min(v, n_tables) for k, v in busy.items()}  # a turnover inside one slot counts once
    hours = sorted({h for _, h in covers} | {h for _, h in busy})
    out = []
    for h in hours:
        c = sum(v for (d, hh), v in covers.items() if hh == h) / len(days)
        b = sum(v for (d, hh), v in busy.items() if hh == h) / len(days)
        out.append({"hour": h, "covers": round(c, 1), "tables_busy": round(b, 1),
                    "servers": max(1, math.ceil(b / tps))})
    return out, len(days)


def hourly_profile(conn, since: float, until: float, weekday: int | None = None) -> list[dict]:
    """Average covers seated and average peak tables in use, per hour of the service day.

    A multi-day window is snapped to whole service days first (see `whole_days`),
    so a part-day at either end is never averaged in as if it were a full day.
    `hour` is restaurant time; 24 and up are the hours after midnight."""
    since, until = whole_days(conn, since, until)
    return _profile(conn, _load(conn, since, until), weekday)[0]


def staffing_plan(conn, since: float, until: float) -> dict:
    """Suggested servers per hour for each weekday, from observed table load.
    The window is snapped to whole service days, ending before today."""
    since, until = whole_days(conn, since, until)
    load = _load(conn, since, until)
    plan = {}
    for wd in range(7):
        prof, n_days = _profile(conn, load, wd)
        if prof:
            # the peak is the hour with the most tables in use; when several hours fill the room, the one seating most covers
            peak = max(prof, key=lambda r: (r["tables_busy"], r["covers"]))
            plan[DAYS[wd]] = {"profile": prof, "peak_hour": peak["hour"], "peak_servers": peak["servers"],
                              "covers": round(sum(r["covers"] for r in prof)), "days": n_days,
                              "peak_covers": peak["covers"]}
    return plan


def fmt_hour(h: int) -> str:
    h = int(h) % 24
    return f"{(h - 1) % 12 + 1}{'am' if h < 12 else 'pm'}"


# ---- chart images (cards accept https image URLs) --------------------------

def chart_url(config: dict, w: int = 640, h: int = 320) -> str:
    return f"https://quickchart.io/chart?w={w}&h={h}&bkg=white&c=" + urlquote(json.dumps(config, separators=(",", ":")))


def peak_chart(profile: list[dict], title: str) -> str:
    return chart_url({
        "type": "bar",
        "data": {"labels": [fmt_hour(r["hour"]) for r in profile],
                 "datasets": [
                     {"type": "line", "label": "Servers needed", "data": [r["servers"] for r in profile],
                      "borderColor": "#d9480f", "fill": False, "yAxisID": "s"},
                     {"label": "Covers seated", "data": [r["covers"] for r in profile],
                      "backgroundColor": "#3b82f6", "yAxisID": "c"}]},
        "options": {"title": {"display": True, "text": title},
                    "scales": {"yAxes": [{"id": "c", "position": "left", "ticks": {"beginAtZero": True}},
                                         {"id": "s", "position": "right", "ticks": {"beginAtZero": True, "stepSize": 1},
                                          "gridLines": {"display": False}}]}}})


def stage_chart(stages: list[dict]) -> str:
    return chart_url({
        "type": "horizontalBar",
        "data": {"labels": [s["label"] for s in stages],
                 "datasets": [{"label": "Median minutes", "data": [s["median_min"] for s in stages],
                               "backgroundColor": "#10b981"}]},
        "options": {"title": {"display": True, "text": "Where a table's time goes"}, "legend": {"display": False},
                    "scales": {"xAxes": [{"ticks": {"beginAtZero": True}}]}}}, h=260)
