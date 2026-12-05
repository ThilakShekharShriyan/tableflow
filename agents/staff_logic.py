"""Staff Console logic: everything the restaurant team can do, gated by role.

Pure functions of (database, sender address, text); no uAgents imports.
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from urllib.parse import quote as urlquote

from core import analytics as A
from core import billing as B
from core import db as D
from core import floor as F
from core import menu as M
from core import notify as N
from core import orders as O
from core import waitlist as W
from core.floor import FloorError

from .common import MENTION_RE
from .common import (Reply, as_int, badge, button, col, custom, divider, field, heading, image,
                     parse_selection, row, section, txt)

AGENT = "staff"
log = logging.getLogger("tableflow.staff")

PERMS = {
    "manager": {"floor", "seat", "waitlist", "requests", "clean", "menu", "table", "stats"},
    "host": {"floor", "seat", "waitlist", "clean", "table"},
    "server": {"floor", "requests", "clean", "menu", "table"},
}
NEED = {
    "tf_floor": "floor", "tf_floormap": "floor", "tf_table": "table", "tf_tstep": "table", "tf_ordered": "table",
    "tf_settle": "table", "tf_settle_confirm": "table", "tf_clear": "table", "tf_clear_confirm": "table",
    "tf_release": "table", "tf_qr": "table", "tf_clean": "clean", "tf_dirty": "clean",
    "tf_seat_form": "seat", "tf_seat_find": "seat", "tf_seat_walkin": "seat", "tf_seat": "seat",
    "tf_wl": "waitlist", "tf_wl_add": "waitlist", "tf_wl_pick": "seat",
    "tf_wl_remove": "waitlist", "tf_reqs": "requests", "tf_ack": "requests", "tf_resolve": "requests",
    "tf_86": "menu", "tf_86_out": "menu", "tf_86_confirm": "menu", "tf_86_back": "menu",
    "tf_stats": "stats", "tf_staffing": "stats",
}
STATUS_LABEL = {"available": "Free", "held": "Held", "seated": "Seated", "ordered": "Ordered", "served": "Served",
                "check_requested": "Check", "paid": "Paid", "dirty": "Needs cleaning"}
STATUS_VARIANT = {"available": "success", "held": "info", "seated": "warning", "ordered": "info", "served": "info",
                  "check_requested": "warning", "paid": "info", "dirty": "danger"}
REQ_SHORT = {"water": "Water", "order": "Ready to order", "cutlery": "Cutlery", "check": "Check",
             "allergy": "Allergy question", "problem": "Problem", "other": "Request"}
OCCUPIED = ("seated", "ordered", "served", "check_requested")

SESSION_TTL = 12 * 3600          # staff sign-ins expire after 12 hours
ADDR_FAILS, ADDR_LOCK = 5, 300   # per chat address: 5 wrong tries lock that address for 5 minutes
GLOBAL_FAILS, GLOBAL_WINDOW, GLOBAL_LOCK = 10, 600, 300  # all addresses together: 10 in 10 min lock sign-in for 5
LOGIN_GUARD_KEY = "staff_login_guard"
INFO_MAX_AGE = 900               # banner notes (joins, orders, payments) older than 15 minutes are dropped
# Which banner notes each role sees; alerts proper are built from live state in alerts_now().
INFO_KINDS = {"host": {"waitlist", "table_paid", "guest_joined", "item_out", "item_back"},
              "server": {"order", "check", "payment", "table_paid", "guest_joined", "item_out", "item_back"}}


def money(c):
    return B.fmt(c or 0)


def na(c):
    """Money, or n/a when the figure cannot be computed for this window."""
    return "n/a" if c is None else B.fmt(c)


def plural(n, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def mm(minutes) -> str:
    return f"{minutes:.0f}m"


def guest_chat_url() -> str:
    return os.getenv("GUEST_CHAT_URL", "https://asi1.ai")


def join_link(code: str) -> str:
    """What the table QR encodes. If GUEST_CHAT_URL contains {code}, the code is prefilled."""
    url = guest_chat_url()
    return url.replace("{code}", code) if "{code}" in url else url


def qr_image(code: str) -> str:
    return "https://api.qrserver.com/v1/create-qr-code/?size=360x360&margin=12&data=" + urlquote(join_link(code), safe="")


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def handle(conn, addr: str, text: str, now: float | None = None) -> tuple[Reply, list[dict]]:
    """Returns (reply, notices_for_guests). Each notice is {'addr', 'message'}."""
    text = MENTION_RE.sub("", text or "").strip()  # ASI:One prefixes messages with @agent-address
    now = now if now is not None else D.now()
    sess = D.get_session(conn, AGENT, addr)
    fx: list[dict] = []
    sel = None
    try:
        expired = bool(sess.get("staff_id")) and now - sess.get("login_at", 0) > SESSION_TTL
        if expired:
            sess.clear()
        sel = parse_selection(text, expect=sess.get("expect")) or text_command(conn, sess, text, now)
        # One-step memory for typed replies ("yes", "T5"); it never outlives the next message.
        sess.pop("pending", None)
        seating = sess.pop("seating", None)
        if sel and seating and sel["action"] in ("tf_seat", "tf_seat_walkin"):
            for k, v in seating.items():
                if sel.get("_prose") or k not in sel:  # planner prose rarely carries form values intact
                    sel[k] = v
        if not sess.get("staff_id") and (not sel or sel["action"] != "tf_login"):
            reply = login_card(conn, sess, "Your sign-in expired after 12 hours. Please sign in again." if expired else None)
        elif not sel:
            reply = home(conn, sess, now)
        else:
            reply = dispatch(conn, sess, sel, now, fx)
    except FloorError as e:
        reply = home(conn, sess, now, notice=str(e)) if sess.get("staff_id") else login_card(conn, sess, str(e))
    except Exception:
        # The detail goes to the log (never the PIN or the raw message), not to the chat.
        log.exception("staff console error: action=%s staff=%s", sel.get("action") if sel else None, sess.get("staff_id"))
        reply = Reply("Something went wrong on our side, so that step may not have gone through. "
                      "Send 'home' to check the floor and try again.")
    D.set_session(conn, AGENT, addr, sess)
    return reply, fx


def text_command(conn, sess, text: str, now: float | None = None) -> dict | None:
    """Typed shortcuts, so the console works even where a card fails to render."""
    low = text.strip().lower().rstrip(".!")
    m = re.match(r"(?:log ?in|sign ?in)\s+(\w+)\s+(\d{3,6})", low)
    if m:
        return {"action": "tf_login", "code": m.group(1), "pin": m.group(2)}
    if low in ("logout", "log out", "sign out"):
        return {"action": "tf_logout"}
    if low in ("confirm", "yes", "y", "ok", "okay", "do it") and sess.get("pending"):
        return dict(sess["pending"])  # the approve button of the review card just shown
    if re.search(r"\b(help|commands)\b", low):
        return {"action": "tf_help"}
    tid = re.search(r"\bt(\d{1,2})\b", low)
    tid = f"T{tid.group(1)}" if tid else None
    if tid and sess.get("seating") and re.fullmatch(r"(?:seat\s+)?(?:them\s+)?(?:at\s+)?(?:table\s+)?t\d{1,2}", low):
        return {"action": "tf_seat" if sess["seating"].get("party_id") else "tf_seat_walkin", "table_id": tid}
    m = re.match(r"(?:seat|walk-?in)\s+(?:a\s+)?(?:party of\s+|for\s+|x\s*)?(\d{1,2})\b", low)
    if m:
        return {"action": "tf_seat_find", "size": m.group(1)}
    m = re.match(r"seat\s+([a-z][a-z .'-]*?)\s+(?:party of\s+|for\s+|x\s*)?(\d{1,2})\b", low)
    if m:
        return {"action": "tf_seat_find", "name": m.group(1).title(), "size": m.group(2)}
    if tid and re.match(r"(order(ed)? taken|ordered|took (the )?order)\b", low):
        return {"action": "tf_ordered", "table_id": tid}
    if tid and re.match(r"(on my way|omw|ack|got it|done|resolved?)\b", low):
        done = re.match(r"(done|resolved?)\b", low)
        r = next((r for r in O.open_requests(conn, now) if r["table_id"] == tid and (done or r["status"] == "open")), None)
        if not r:
            raise FloorError(f"{tid} has no open request.")
        return {"action": "tf_resolve" if done else "tf_ack", "req_id": r["id"]}
    if tid and re.match(r"(settle|pay)\b", low):
        return {"action": "tf_settle", "table_id": tid}
    if tid and re.match(r"(clear|left)\b", low):
        return {"action": "tf_clear", "table_id": tid}
    if re.match(r"(clean|cleaned|bussed)\b", low) and tid:
        return {"action": "tf_clean", "table_id": tid}
    if re.match(r"(86|out|sold out)\b", low):
        d = M.find(conn, low)
        return {"action": "tf_86_out", "item": d["id"], "reason": "sold out", "hours": "0"} if d else {"action": "tf_86"}
    if re.match(r"(back|restock|un-?86)\b", low):
        d = M.find(conn, low)
        return {"action": "tf_86_back", "item_id": d["id"]} if d else {"action": "tf_86"}
    if tid and re.search(r"\b(table|open|show|manage)\b", low) or (tid and low == tid.lower()):
        return {"action": "tf_table", "table_id": tid}
    table = [("tf_floormap", r"\bmap\b"), ("tf_floor", r"\b(floor|tables)\b"), ("tf_seat_form", r"\b(seat|walk-?in)\b"),
             ("tf_wl", r"\b(wait ?list|queue|line)\b"), ("tf_reqs", r"\b(requests?|calls?)\b"),
             ("tf_dirty", r"\b(dirty|clean|bussing)\b"), ("tf_86", r"\b(menu|86|stock|availability)\b"),
             ("tf_staffing", r"\b(staffing|schedule|peak)\b"), ("tf_stats", r"\b(stats|analytics|numbers|report|summary)\b"),
             ("tf_home", r"\b(home|start|hi|hello)\b")]
    for action, rx in table:
        if re.search(rx, low):
            return {"action": action}
    return None


def dispatch(conn, sess, sel, now, fx) -> Reply:
    a = sel["action"]
    if a == "tf_login":
        return do_login(conn, sess, sel, now)
    if a == "tf_logout":
        sess.clear()
        return login_card(conn, sess, "Signed out.")
    need = NEED.get(a)
    if need and need not in PERMS.get(sess.get("role"), set()):
        return home(conn, sess, now, notice=f"Your role ({sess.get('role')}) cannot do that. Ask a manager.")
    tid = sel.get("table_id") or sel.get("table")
    handlers = {
        "tf_home": lambda: home(conn, sess, now),
        "tf_help": lambda: home(conn, sess, now, show_help=True),
        "tf_floor": lambda: floor_card(conn, sess, now),
        "tf_floormap": lambda: floor_map(conn, sess, now),
        "tf_table": lambda: table_card(conn, sess, pick_table(sel), now),
        "tf_tstep": lambda: do_step(conn, sess, tid, sel.get("to"), now),
        "tf_ordered": lambda: do_ordered(conn, sess, tid, now),
        "tf_settle": lambda: review_close(conn, sess, tid, now, "settle"),
        "tf_settle_confirm": lambda: do_settle(conn, sess, tid, now, fx),
        "tf_clear": lambda: review_close(conn, sess, tid, now, "clear"),
        "tf_clear_confirm": lambda: do_clear(conn, sess, tid, now),
        "tf_release": lambda: do_release(conn, sess, tid, now),
        "tf_qr": lambda: qr_card(conn, sess, tid),
        "tf_clean": lambda: do_clean(conn, sess, tid, now),
        "tf_dirty": lambda: dirty_card(conn, sess, now),
        "tf_seat_form": lambda: seat_form(conn, sess),
        "tf_seat_find": lambda: do_seat_find(conn, sess, sel, now),
        "tf_seat_walkin": lambda: do_seat_walkin(conn, sess, sel, tid, now, fx),
        "tf_wl_add": lambda: do_wl_add(conn, sess, sel, now),
        "tf_wl_pick": lambda: options_card(conn, sess, sel.get("party_id"), now),
        "tf_seat": lambda: do_seat(conn, sess, sel.get("party_id"), tid, now, fx),
        "tf_wl": lambda: waitlist_card(conn, sess, now),
        "tf_wl_remove": lambda: do_wl_remove(conn, sess, sel.get("party_id"), now),
        "tf_reqs": lambda: requests_card(conn, sess, now),
        "tf_ack": lambda: do_ack(conn, sess, sel, now, fx),
        "tf_resolve": lambda: do_resolve(conn, sess, sel, now),
        "tf_86": lambda: menu_card(conn, sess, now),
        "tf_86_out": lambda: review_86(conn, sess, sel, now),
        "tf_86_confirm": lambda: do_86(conn, sess, sel, now),
        "tf_86_back": lambda: do_back(conn, sess, sel.get("item_id") or sel.get("item"), now),
        "tf_stats": lambda: stats_card(conn, sess, str(sel.get("range") or "today"), now),
        "tf_staffing": lambda: staffing_card(conn, sess, sel.get("day"), now),
    }
    if a not in handlers:
        return home(conn, sess, now, notice="That button is no longer active.")
    return handlers[a]()


def pick_table(sel) -> str:
    tid = sel.get("table_id") or sel.get("table")
    if isinstance(tid, (list, tuple)):  # resource_picker returns a list
        tid = tid[0] if tid else None
    if not tid:
        raise FloorError("Pick a table first.")
    return str(tid).upper()


# ---------------------------------------------------------------------------
# sign-in
# ---------------------------------------------------------------------------

def login_card(conn, sess, notice=None) -> Reply:
    sess["expect"] = ["code", "pin"]
    name = F.cfg(conn).get("name", "Restaurant")
    card = {"title": f"{name} · staff sign-in",
            "fields": [{"name": "code", "kind": "text", "label": "Restaurant code", "required": True},
                       {"name": "pin", "kind": "text", "label": "Your PIN", "required": True}],
            "submit_cta": {"label": "Sign in", "selection": {"action": "tf_login"}}}
    text = (f"{notice} " if notice else "") + (f"This is the staff console for {name}. Sign in with the restaurant code "
                                              "and your PIN: login CODE PIN. Guests should use the guest agent instead.")
    return Reply(text, "form", card)


def _wait_min(until, now) -> str:
    return plural(max(1, math.ceil((until - now) / 60)), "minute")


def do_login(conn, sess, sel, now) -> Reply:
    guard = D.get_meta(conn, LOGIN_GUARD_KEY, {}) or {}
    if guard.get("locked_until", 0) > now:  # too many wrong tries across all chat addresses
        return login_card(conn, sess, f"Sign-in is paused after too many wrong attempts. Try again in {_wait_min(guard['locked_until'], now)}.")
    if sess.get("locked_until", 0) > now:
        return login_card(conn, sess, f"Too many wrong attempts. Try again in {_wait_min(sess['locked_until'], now)}.")
    code, pin = str(sel.get("code", "")).strip().upper(), str(sel.get("pin", "")).strip()
    s = D.one(conn, "SELECT * FROM staff WHERE pin=?", pin) if pin else None
    if code != F.cfg(conn).get("code", "").upper() or not s:
        sess["fails"] = sess.get("fails", 0) + 1
        if sess["fails"] >= ADDR_FAILS:
            sess["fails"], sess["locked_until"] = 0, now + ADDR_LOCK
        if now - guard.get("since", 0) > GLOBAL_WINDOW:
            guard = {"since": now, "count": 0}
        guard["count"] = guard.get("count", 0) + 1
        if guard["count"] >= GLOBAL_FAILS:
            guard = {"since": now, "count": 0, "locked_until": now + GLOBAL_LOCK}
            log.warning("staff sign-in locked for %s s after %s wrong attempts", GLOBAL_LOCK, GLOBAL_FAILS)
        D.set_meta(conn, LOGIN_GUARD_KEY, guard)
        return login_card(conn, sess, "Wrong restaurant code or PIN.")
    sess.clear()
    sess.update(staff_id=s["id"], role=s["role"], name=s["name"], login_at=now)
    with D.tx(conn):
        D.log(conn, "staff_login", s["id"], s["id"], ts=now, role=s["role"])
    return home(conn, sess, now, notice=f"Signed in as {s['name']} ({s['role']}).", hint=True)


# ---------------------------------------------------------------------------
# home: alerts, notes, shortcuts
# ---------------------------------------------------------------------------

FLAG_KINDS = (("no waiter", "no_order"), ("check waiting", "check"), ("uncleared", "dirty"), ("held", "held"))


def alerts_now(conn, sess, now, snap=None, reqs=None) -> list[dict]:
    """What this person should act on right now, worst first: one entry per table.

    Built from live state (open requests and timer breaches), never from the page
    log, so an alert cannot repeat and disappears the moment it is handled.
    Servers see their own tables; hosts see holds and cleaning, not requests."""
    role, sid = sess.get("role"), sess.get("staff_id")
    can = PERMS.get(role, set())
    snap = snap if snap is not None else F.floor_snapshot(conn, now)
    reqs = reqs if reqs is not None else O.open_requests(conn, now)
    by_id = {t["id"]: t for t in snap}
    limit = F.cfg(conn).get("thresholds_min", {}).get("request_open", 3)

    def mine(t) -> bool:
        return role != "server" or t.get("server_id") in (None, sid)

    per: dict[str, list[dict]] = {}
    if "requests" in can:
        for r in reqs:
            t = by_id.get(r["table_id"])
            if r["status"] != "open" or not t or not mine(t):
                continue
            sev = 4 if r["urgent"] else 3 if r["age_min"] >= limit else 1  # a guest who asked outranks a timer (2)
            per.setdefault(t["id"], []).append({
                "table": t["id"], "kind": "request", "what": REQ_SHORT.get(r["type"], "Request"), "mins": r["age_min"],
                "sev": sev, "button": ("On my way", "tf_ack", {"req_id": r["id"]})})
    for t in snap:
        if not mine(t):
            continue
        kind = next((k for f in t["flags"] for prefix, k in FLAG_KINDS if f.startswith(prefix)), None)
        tid = t["id"]
        if kind == "no_order" and role in ("server", "manager"):
            a = ("No order yet", ("Order taken", "tf_ordered", {"table_id": tid}))
        elif kind == "check" and role in ("server", "manager"):
            a = ("Check waiting", (f"Open {tid}", "tf_table", {"table_id": tid}))
        elif kind == "dirty" and "clean" in can:
            a = ("Not cleaned", (f"{tid} cleaned", "tf_clean", {"table_id": tid}))
        elif kind == "held" and "seat" in can:
            a = ("Held, no arrival", (f"Open {tid}", "tf_table", {"table_id": tid}))
        else:
            continue
        per.setdefault(tid, []).append({"table": tid, "kind": kind, "what": a[0], "mins": t["mins_in_state"],
                                        "sev": 2, "button": a[1]})
    out = []
    for items in per.values():
        worst = max(items, key=lambda x: (x["sev"], x["mins"]))
        worst["more"] = len(items) - 1
        worst["line"] = f"{worst['table']} · {worst['what']} · {mm(worst['mins'])}" + (
            f" · +{worst['more']} more" if worst["more"] else "")
        out.append(worst)
    return sorted(out, key=lambda x: (-x["sev"], -x["mins"]))


def info_now(conn, sess, now, snap) -> list[str]:
    """Recent things worth knowing but not acting on (a guest joined, an order went in).
    Shown once per person, newest per table and kind, at most two."""
    role, sid = sess.get("role"), sess.get("staff_id")
    since = max(sess.get("info_seen", 0), now - INFO_MAX_AGE)
    sess["info_seen"] = now
    kinds = INFO_KINDS.get(role)
    server_of = {t["id"]: t.get("server_id") for t in snap}
    out, seen = [], set()
    for a in D.rows(conn, "SELECT * FROM alerts WHERE kind NOT IN ('timer','request') AND ts>? ORDER BY ts DESC LIMIT 30", since):
        if kinds is not None and a["kind"] not in kinds:
            continue
        if role == "server" and a["table_id"] and server_of.get(a["table_id"]) not in (None, sid):
            continue
        if (a["table_id"], a["kind"]) in seen:
            continue
        seen.add((a["table_id"], a["kind"]))
        out.append(a["message"])
    return out[:2]


def help_text(role) -> str:
    can = PERMS.get(role, set())
    cmds = ["floor", "T5 (open a table)", "order taken T5", "settle T5", "clear T5", "clean T5"]
    if "seat" in can:
        cmds += ["seat 4", "seat Rivera 4", "waitlist"]
    if "requests" in can:
        cmds += ["requests", "on my way T5", "done T5"]
    if "menu" in can:
        cmds += ["86 salmon", "back salmon"]
    if "stats" in can:
        cmds += ["stats", "staffing"]
    return "Commands: " + " · ".join(cmds + ["logout"]) + "."


def home(conn, sess, now, notice=None, show_help=False, hint=False) -> Reply:
    sess.pop("expect", None)
    role = sess.get("role")
    can = PERMS.get(role, set())
    snap = F.floor_snapshot(conn, now)
    free = sum(1 for t in snap if t["status"] == "available")
    dirty = sum(1 for t in snap if t["status"] == "dirty")
    busy = len(snap) - free - dirty
    wl = W.waiting(conn)
    reqs = O.open_requests(conn, now)
    alerts = alerts_now(conn, sess, now, snap, reqs)
    notes = info_now(conn, sess, now, snap)
    counts = [f"{busy} occupied", f"{free} free"]
    if dirty:
        counts.append(f"{dirty} to clean")
    if wl and "waitlist" in can:
        counts.append(f"{len(wl)} waiting")
    if reqs and "requests" in can:
        counts.append(plural(len(reqs), "request"))
    text = (f"{notice} " if notice else "") + " · ".join(counts) + "."
    if alerts:
        w = alerts[0]
        text += f" Worst: {w['table']} {w['what'].lower()} {mm(w['mins'])}" + (
            f" (+{len(alerts) - 1} more)." if len(alerts) > 1 else ".")
    if show_help:
        text += " " + help_text(role)
    elif hint:
        text += " Send 'help' for commands."
    kids = [txt(notice, "emphasis") if notice else None]
    for a in alerts[:3]:
        label, action, extra = a["button"]
        kids.append(row(badge(a["line"], "danger" if a["sev"] >= 2 else "warning"), button(label, action, **extra)))
    if len(alerts) > 3:
        kids.append(txt(f"+{len(alerts) - 3} more need attention: see {'Requests' if 'requests' in can else 'Floor'}.", "muted"))
    kids += [badge(n, "info") for n in notes]
    kids.append(row(badge(f"{busy} occupied", "info"), badge(f"{free} free", "success"),
                    badge(f"{dirty} to clean", "warning" if dirty else "success")))
    main = {"seat": button("Seat a party", "tf_seat_form", primary=role == "host"),
            "requests": button(f"Requests ({len(reqs)})", "tf_reqs", primary=role == "server"),
            "floor": button("Floor", "tf_floor", primary=role not in ("host", "server"))}
    first = {"host": "seat", "server": "requests"}.get(role, "floor")  # the job this role does most
    btns = [main[k] for k in [first] + [k for k in ("floor", "seat", "requests") if k != first] if k in can]
    if "waitlist" in can:
        btns.append(button(f"Waitlist ({len(wl)})", "tf_wl"))
    if "clean" in can:
        btns.append(button(f"To clean ({dirty})", "tf_dirty"))
    if "menu" in can:
        btns.append(button("Menu availability", "tf_86"))
    if "stats" in can:
        btns.append(button("Analytics", "tf_stats"))
    for i in range(0, len(btns), 2):
        kids.append(row(*btns[i:i + 2]))
    if show_help:
        kids.append(txt(help_text(role), "muted"))
    kids += [divider(), button("Sign out", "tf_logout")]
    return Reply(text, "custom", custom(f"{F.cfg(conn).get('name')} · {sess.get('name')} ({role})", kids))


# ---------------------------------------------------------------------------
# floor
# ---------------------------------------------------------------------------

def table_detail(t: dict) -> str:
    """'Rivera x4 · Ordered 2m · Ana · 1 req 14m' (everything about a table except its number)."""
    parts = []
    if t["party"]:
        parts.append(f"{t['party']['name']} x{t['party']['size']}")
    parts.append(STATUS_LABEL[t["status"]] + ("" if t["status"] == "available" else f" {mm(t['mins_in_state'])}"))
    if t["server"]:
        parts.append(t["server"])
    late = next((re.search(r"(\d+) min", f) for f in t["flags"] if f.startswith("request open")), None)
    if t["open_requests"]:
        parts.append(f"{t['open_requests']} req" + (f" {late.group(1)}m" if late else ""))
    note = {"no_order": "no order yet", "check": "check waiting", "dirty": "overdue", "held": "no arrival"}
    parts += [note[k] for f in t["flags"] for prefix, k in FLAG_KINDS if f.startswith(prefix)]
    return " · ".join(parts)


def table_tag(t: dict) -> str:
    """Table number; with its seat count when there is no party to show a size for."""
    return t["id"] if t["party"] else f"{t['id']} ({t['seats']})"


def table_line(t: dict) -> str:
    return f"{table_tag(t)} · {table_detail(t)}"


def free_lines(snap) -> list[str]:
    """One line per zone: 'Main · Free: T7 (4) T8 (4)'."""
    zones: dict[str, list[str]] = {}
    for t in snap:
        if t["status"] == "available":
            zones.setdefault(t["zone"], []).append(f"{t['id']} ({t['seats']})")
    return [f"{z} · Free: " + " ".join(ts) for z, ts in zones.items()]


def busy_first(snap) -> list[dict]:
    """Tables that are not free, the ones needing attention first."""
    busy = [t for t in snap if t["status"] != "available"]
    return [t for t in busy if t["flags"]] + [t for t in busy if not t["flags"]]


def open_button(t: dict, skip_validation: bool = False):
    if t["status"] == "dirty":
        return button(f"{t['id']} cleaned", "tf_clean", skip_validation=skip_validation, table_id=t["id"])
    return button(f"Open {t['id']}", "tf_table", skip_validation=skip_validation, table_id=t["id"])


def floor_card(conn, sess, now) -> Reply:
    snap = F.floor_snapshot(conn, now)
    sess["expect"] = ["table"]
    busy, free = busy_first(snap), [t for t in snap if t["status"] == "available"]
    kids = []
    for t in busy:
        kids.append(row(badge(table_tag(t), "danger" if t["flags"] else STATUS_VARIANT[t["status"]]),
                        txt(table_detail(t), "emphasis" if t["flags"] else "body"), open_button(t)))
    if not busy:
        kids.append(txt("No tables are occupied.", "muted"))
    kids.append(divider())
    kids += [txt(line) for line in free_lines(snap)]
    nxt = F.frees_first(conn, 1, now, 3)
    if nxt:
        kids.append(txt("Frees first: " + ", ".join(f"{t['id']} ({t['seats']} seats) in ~{t['free_in_min']:.0f} min" for t in nxt), "emphasis"))
    if free:
        kids.append(field("table", "select", "Open a free table", options=[(t["id"], f"{t['id']} · {t['seats']} seats · {t['zone']}") for t in free]))
    kids.append(row(button("Open free table", "tf_table", primary=True) if free else None, button("Map view", "tf_floormap"),
                    button("Home", "tf_home")))
    text = "Floor:\n" + "\n".join([table_line(t) for t in busy] + free_lines(snap))
    if nxt:
        text += "\nFrees first: " + ", ".join(f"{t['id']} in ~{t['free_in_min']:.0f} min" for t in nxt)
    text += "\nSend a table number (for example T5) to open it."
    return Reply(text, "custom", custom("Floor", kids, subtitle="Needs attention first, then occupied, then free"), width=680)


def floor_map(conn, sess, now) -> Reply:
    """Positioned table map (web only). The list view is the fallback.

    resource_picker has three statuses and only 'available' can be tapped, so
    free tables open from the map and the others get a button underneath."""
    snap = F.floor_snapshot(conn, now)
    sess["expect"] = ["table"]
    cols = sorted({t["col"] for t in snap}, key=int)
    res = []
    for t in snap:
        mark = "🟢" if t["status"] == "available" else "🧽" if t["status"] == "dirty" else "⚠️" if t["flags"] else "🔴"
        status = "available" if t["status"] == "available" else "blocked" if t["status"] == "dirty" else "unavailable"
        sec = f"{t['seats']} seats · {STATUS_LABEL[t['status']]}"
        if t["status"] != "available":
            sec += f" {mm(t['mins_in_state'])}"
        res.append({"value": t["id"], "row": t["row"], "column": t["col"], "label": f"{mark} {t['id']}", "status": status,
                    "secondary_text": sec, "features": ([t["party"]["name"]] if t["party"] else []) + t["flags"]})
    zone_of = {}
    for t in snap:
        zone_of[t["row"]] = t["zone"]
    picker = {"type": "resource_picker", "name": "table", "label": "Tap a free table to open it", "multi": True,
              "maximum": 1, "column_groups": [cols[:len(cols) // 2], cols[len(cols) // 2:]],
              "resources": res,
              "row_annotations": [{"row": r, "label": z, "variant": "info"} for r, z in zone_of.items()]}
    busy = busy_first(snap)
    kids = [txt("🟢 free   🔴 occupied   ⚠️ needs attention   🧽 to clean", "muted"), picker]
    for i in range(0, len(busy), 3):
        kids.append(row(*[open_button(t, skip_validation=True) for t in busy[i:i + 3]]))
    kids.append(row(button("Open free table", "tf_table", primary=True), button("List view", "tf_floor", skip_validation=True),
                    button("Home", "tf_home", skip_validation=True)))
    text = "Floor map (web only; send 'floor' for the list):\n" + "\n".join([table_line(t) for t in busy] + free_lines(snap))
    return Reply(text, "custom", custom("Floor map", kids), width=760)


def order_lines(items) -> list[str]:
    """'2x Paseo Burger', one line per dish, same dishes added up."""
    qty: dict[str, int] = {}
    for i in items:
        qty[i["name"]] = qty.get(i["name"], 0) + i["qty"]
    return [f"{q}x {name}" for name, q in qty.items()]


def table_card(conn, sess, tid, now, notice=None) -> Reply:
    t = next((x for x in F.floor_snapshot(conn, now) if x["id"] == tid), None)
    if not t:
        raise FloorError(f"There is no table {tid}.")
    st = t["status"]
    can = PERMS.get(sess.get("role"), set())
    kids = [txt(notice, "emphasis") if notice else None,
            row(badge(STATUS_LABEL[st] + ("" if st == "available" else f" {mm(t['mins_in_state'])}"), "danger" if t["flags"] else STATUS_VARIANT[st]),
                badge(f"{t['seats']} seats", "info"), badge(t["zone"], "info"))]
    lines = [(f"{notice} " if notice else "") + table_line(t) + "."]
    if t["party"]:
        kids.append(txt(f"{t['party']['name']} · party of {t['party']['size']}" + (f" · server {t['server']}" if t["server"] else ""), "emphasis"))
    reqs = [r for r in O.open_requests(conn, now) if r["table_id"] == tid]
    limit = F.cfg(conn).get("thresholds_min", {}).get("request_open", 3)
    for r in reqs:
        what = REQ_SHORT.get(r["type"], "Request")
        who = f" · {r['staff_name']} on it" if r["status"] == "ack" else ""
        late = r["status"] == "open" and (r["urgent"] or r["age_min"] >= limit)
        kids.append(row(
            badge(f"{what} · {mm(r['age_min'])}{who}", "danger" if late else "warning"),
            button("On my way", "tf_ack", req_id=r["id"], table_id=tid) if r["status"] == "open" and "requests" in can else None,
            button("Done", "tf_resolve", req_id=r["id"], table_id=tid) if "requests" in can else None))
        if r["note"]:
            kids.append(txt(f"\"{r['note']}\"", "muted"))
    if reqs:
        lines.append("Requests: " + ", ".join(
            f"{REQ_SHORT.get(r['type'], 'Request').lower()} {mm(r['age_min'])}" + (f" ({r['staff_name']} on it)" if r["status"] == "ack" else "")
            for r in reqs) + ".")
    if t["party_id"]:
        items = O.party_items(conn, t["party_id"])
        guests = D.rows(conn, "SELECT name FROM guests WHERE party_id=? AND active=1", t["party_id"])
        if guests:
            kids.append(txt("Joined by phone: " + ", ".join(g["name"] for g in guests), "muted"))
        if items:
            tot = B.totals(conn, t["party_id"])
            kids += [heading("Order", 3), col(*[txt(line) for line in order_lines(items)], gap=2),
                     txt(f"Subtotal {money(tot['subtotal'])} · {money(tot['total'])} with tax", "muted")]
            lines.append("Order: " + ", ".join(order_lines(items)) + f" ({money(tot['subtotal'])} before tax).")
        bs = B.bill_status(conn, t["party_id"])
        if bs:
            pay = "; ".join(f"{p['name'] or 'Guest'} {money(p['amount_cents'])} {p['status']}" for p in bs["payments"])
            kids.append(txt(f"Bill {money(bs['total'])}: {pay}", "emphasis"))
            lines.append(f"Bill {money(bs['total'])}: {pay}.")
    acts, typed = [], []
    if st == "seated":
        acts.append(button("Order taken", "tf_ordered", primary=True, table_id=tid))
        typed.append(f"order taken {tid}")
    if st == "ordered":
        acts.append(button("Mark served", "tf_tstep", primary=True, table_id=tid, to="served"))
    if st == "held":
        acts.append(button("Party arrived", "tf_tstep", primary=True, table_id=tid, to="seated"))
        acts.append(button("No-show: release", "tf_release", table_id=tid))
    if st in OCCUPIED:
        acts.append(button("Settle at counter…", "tf_settle", table_id=tid))
        acts.append(button("Party left…", "tf_clear", table_id=tid))
        typed += [f"settle {tid}", f"clear {tid}"]
    if st == "dirty":
        acts.append(button("Cleaned: make available", "tf_clean", primary=True, table_id=tid))
        typed.append(f"clean {tid}")
    if st != "dirty":
        acts.append(button("Show QR / code", "tf_qr", table_id=tid))
    for i in range(0, len(acts), 2):
        kids.append(row(*acts[i:i + 2]))
    kids.append(row(button("Floor", "tf_floor"), button("Home", "tf_home")))
    lines.append(f"Join code: {t['join_code']}." if st != "dirty" else "Needs cleaning before the next party.")
    if typed:
        lines.append("You can send: " + ", ".join(typed) + ".")
    return Reply(" ".join(lines), "custom", custom(f"Table {tid}", kids))


def qr_card(conn, sess, tid) -> Reply:
    t = F.table(conn, tid)
    text = (f"Table {tid} join code: {t['join_code']}. Guests scan the QR to open the guest agent, then send the code. "
            "The code changes every time the table is cleaned.")
    card = custom(f"Table {tid} · QR", [
        image(qr_image(t["join_code"]), f"QR for table {tid}", "1:1"),
        heading(t["join_code"], 1),
        txt("Scan to open the guest agent, then enter this code. It rotates each time the table is cleaned.", "muted"),
        row(button("Back to table", "tf_table", primary=True, table_id=tid), button("Home", "tf_home")),
    ])
    return Reply(text, "custom", card)


def do_step(conn, sess, tid, to, now) -> Reply:
    if to not in ("served", "seated"):
        raise FloorError("That step is not allowed from the console.")
    if to == "seated":
        with D.tx(conn):
            t = F.transition(conn, tid, "seated", sess["staff_id"], now, expect="held")
            conn.execute("UPDATE parties SET status='seated', seated_at=? WHERE id=?", (now, t["party_id"]))
    else:
        F.mark(conn, tid, "served", sess["staff_id"], now)
    N.clear(conn, f"timer:{tid}:")
    return table_card(conn, sess, tid, now)


def do_ordered(conn, sess, tid, now) -> Reply:
    """The server took the order at the table (nothing was ordered by phone):
    seated -> ordered, which also stops the 'no order yet' timer."""
    if not tid:
        raise FloorError("Pick a table first.")
    with D.tx(conn):
        F.transition(conn, tid, "ordered", sess["staff_id"], now, expect="seated")
    N.clear(conn, f"timer:{tid}:")
    return table_card(conn, sess, tid, now, notice=f"{tid}: order taken.")


def review_close(conn, sess, tid, now, kind) -> Reply:
    """Settling and clearing end the party and cannot be undone: show what is unpaid first."""
    if not tid:
        raise FloorError("Pick a table first.")
    t = next((x for x in F.floor_snapshot(conn, now) if x["id"] == tid), None)
    if not t:
        raise FloorError(f"There is no table {tid}.")
    if t["status"] not in OCCUPIED:
        raise FloorError(f"{tid} has no party to {'settle' if kind == 'settle' else 'clear'} right now.")
    pid = t["party_id"]
    items = O.party_items(conn, pid) if pid else []
    bs = B.bill_status(conn, pid) if pid else None
    tot = B.totals(conn, pid) if pid else {"subtotal": 0, "tax": 0, "total": 0}
    due, paid = (bs["due"], bs["paid"]) if bs else (tot["total"], 0)
    rows_ = [{"label": "Table", "value": table_line(t)},
             {"label": "Order", "value": (plural(sum(i["qty"] for i in items), "item") + f" · {money(tot['subtotal'])} + {money(tot['tax'])} tax")
              if items else "Nothing ordered in the app"}]
    if bs and bs.get("tip"):
        rows_.append({"label": "Tip on the bill", "value": money(bs["tip"])})
    if paid:
        rows_.append({"label": "Already paid", "value": money(paid)})
    rows_.append({"label": "Unpaid", "value": money(due)})
    if kind == "settle":
        title, approve = f"Settle {tid} at the counter?", f"Settle {money(due)}" if due else f"Close {tid}"
        effect = f"Records {money(due)} as paid at the counter, then {tid} goes to cleaning." if due else f"Nothing is due. {tid} goes to cleaning."
        text = f"Settle {tid} at the counter? Unpaid: {money(due)}."
    else:
        title, approve = f"Clear {tid}: party left?", f"Clear {tid}, leave {money(due)} unpaid" if due else f"Clear {tid}"
        effect = (f"No payment is recorded: {money(due)} stays unpaid. " if due else "") + f"The party is closed and {tid} goes to cleaning."
        text = f"Clear {tid} because the party left? " + (f"{money(due)} is unpaid and will stay unpaid." if due else "Nothing is unpaid.")
    rows_.append({"label": "What happens", "value": effect})
    sel = {"action": f"tf_{kind}_confirm", "table_id": tid}
    sess["pending"] = sel
    card = {"title": title, "summary_rows": rows_,
            "approve_cta": {"label": approve, "primary": True, "selection": sel},
            "reject_cta": {"label": "Back", "selection": {"action": "tf_table", "table_id": tid}}}
    return Reply(text + f" Reply 'yes' to confirm, or {tid} to go back.", "review", card)


def _must_be_occupied(conn, tid):
    if not tid or F.table(conn, tid)["status"] not in OCCUPIED:
        raise FloorError(f"{tid or 'That table'} has no party right now (it was probably already closed).")


def do_settle(conn, sess, tid, now, fx) -> Reply:
    _must_be_occupied(conn, tid)
    res = B.pay_all_remaining(conn, tid, sess["staff_id"], "counter", now)
    N.clear(conn, f"timer:{tid}:")
    return dirty_card(conn, sess, now, notice=f"{tid} settled at the counter ({money(res['amount_cents'])}). It now needs cleaning.")


def do_clear(conn, sess, tid, now) -> Reply:
    _must_be_occupied(conn, tid)
    with D.tx(conn):
        F.close_party(conn, tid, sess["staff_id"], now, reason="left")
    N.clear(conn, f"timer:{tid}:")
    return dirty_card(conn, sess, now, notice=f"{tid} cleared. It now needs cleaning.")


def do_release(conn, sess, tid, now) -> Reply:
    F.release_hold(conn, tid, sess["staff_id"], now)
    return after_free(conn, sess, tid, now, f"{tid} released (no-show logged).")


# ---------------------------------------------------------------------------
# cleaning -> available -> next party
# ---------------------------------------------------------------------------

def dirty_card(conn, sess, now, notice=None) -> Reply:
    dirty = [t for t in F.floor_snapshot(conn, now) if t["status"] == "dirty"]
    if not dirty:
        return home(conn, sess, now, notice=(notice + " " if notice else "") + "No tables waiting to be cleaned.")
    kids = [txt(notice, "emphasis") if notice else None]
    for t in dirty:
        kids.append(row(badge(f"{t['id']} · {t['seats']} seats · {mm(t['mins_in_state'])}", "danger" if t["flags"] else "warning"),
                        button(f"{t['id']} cleaned", "tf_clean", primary=True, table_id=t["id"])))
    kids.append(button("Home", "tf_home"))
    text = (f"{notice} " if notice else "") + "To clean: " + ", ".join(
        f"{t['id']} ({mm(t['mins_in_state'])})" for t in dirty) + f". Send 'clean {dirty[0]['id']}' when done."
    return Reply(text, "custom", custom("Tables to clean", kids))


def do_clean(conn, sess, tid, now) -> Reply:
    F.clean_table(conn, tid, sess["staff_id"], now)
    return after_free(conn, sess, tid, now, f"{tid} is clean and available.")


def waited_text(waited_min, lo, hi) -> str | None:
    """'12 min (quoted 10-15)'; None when they did not wait at all."""
    if not waited_min or waited_min < 1:
        return None
    return f"{waited_min:.0f} min" + (f" (quoted {lo}-{hi})" if hi else "")


def after_free(conn, sess, tid, now, notice) -> Reply:
    """A table just became available: propose the best-fit waiting party."""
    p = W.best_fit(conn, tid, now)
    if not p:
        return dirty_card(conn, sess, now, notice=notice + (" Nobody on the waitlist fits it." if W.waiting(conn) else ""))
    if "seat" not in PERMS.get(sess.get("role"), set()):  # servers clean tables but do not seat
        return dirty_card(conn, sess, now, notice=f"{notice} {p['name']} (party of {p['size']}) is waiting and fits: tell the host.")
    t = F.table(conn, tid)
    why = f"best fit for {t['seats']} seats" + (f", {plural(p['wasted'], 'seat')} unused" if p["wasted"] else ", no seats unused")
    waited = waited_text(p["waited_min"], p["quoted_lo"], p["quoted_hi"])
    text = (f"{notice} Next up: {p['name']}, party of {p['size']}" + (f", waited {waited}" if waited else "") +
            f" ({why}). Seat them at {tid}? Reply 'yes' to seat them.")
    sel = {"action": "tf_seat", "party_id": p["id"], "table_id": tid}
    sess["pending"] = sel
    card = {"title": f"Seat the next party at {tid}?",
            "summary_rows": [{"label": "Party", "value": f"{p['name']} · {plural(p['size'], 'person', 'people')}"},
                             *([{"label": "Waited", "value": waited}] if waited else []),
                             {"label": "Table", "value": f"{tid} · {t['seats']} seats · {t['zone']}"},
                             {"label": "Why this party", "value": why}],
            "approve_cta": {"label": f"Seat {p['name']} at {tid}", "primary": True, "selection": sel},
            "reject_cta": {"label": "Not now", "selection": {"action": "tf_wl"}}}
    return Reply(text, "review", card)


# ---------------------------------------------------------------------------
# seating and waitlist
# ---------------------------------------------------------------------------

def party_name(v) -> str:
    name = re.sub(r"\s+", " ", str(v or "")).strip()[:24]
    return "Walk-in" if not name or name.lower() in ("walk-in", "walkin", "walk in") else name.title()


def seat_form(conn, sess) -> Reply:
    """One tap per party size; the name is optional. Nothing is saved until a table is chosen."""
    sess["expect"] = ["name", "size"]
    biggest = max((t["seats"] for t in D.rows(conn, "SELECT seats FROM tables")), default=8)
    sizes = [button(str(n), "tf_seat_find", skip_validation=True, size=str(n)) for n in range(1, min(8, biggest) + 1)]
    kids = [txt("How many people? Tap a number.", "emphasis"),
            *[row(*sizes[i:i + 4]) for i in range(0, len(sizes), 4)],
            field("name", "text", "Party name (optional)", placeholder="Walk-in"),
            button("Home", "tf_home", skip_validation=True)]
    return Reply("How many people? Send the party size, for example: seat 4 (or seat Rivera 4 to add a name).",
                 "custom", custom("Seat a party", kids))


def do_seat_find(conn, sess, sel, now) -> Reply:
    """Show the tables that fit. No party record exists yet, so walking away leaves nothing behind."""
    size, name = as_int(sel.get("size")), party_name(sel.get("name"))
    if not size:
        return seat_form(conn, sess)
    if size < 1 or size > 20:
        raise FloorError("Party size must be between 1 and 20.")
    ranked = F.rank_tables(conn, size)
    if ranked:
        return table_choices(conn, sess, name, size, ranked, {"action": "tf_seat_walkin", "name": name, "size": str(size)})
    q = W.quote(conn, size, now)
    if not q["possible"]:
        raise FloorError(f"No table seats {size}. Split the party or combine tables by hand.")
    nxt = F.frees_first(conn, size, now, 3)
    soon = ", ".join(f"{t['id']} in ~{t['free_in_min']:.0f} min" for t in nxt) or "none yet"
    add = {"action": "tf_wl_add", "name": name, "size": str(size)}
    sess["pending"] = add
    text = (f"No free table fits a party of {size}. Quote them {q['lo']}-{q['hi']} minutes. Frees first: {soon}. "
            "Reply 'yes' to add them to the waitlist.")
    card = custom(f"No table for {size} right now", [
        badge(f"Quote {q['lo']}-{q['hi']} min", "warning"),
        txt("Frees first: " + soon, "emphasis"),
        txt(f"{name} is not on the waitlist yet.", "muted"),
        row(button("Add to waitlist", "tf_wl_add", primary=True, name=name, size=str(size)), button("Home", "tf_home")),
    ])
    return Reply(text, "custom", card)


def table_choices(conn, sess, name, size, ranked, base_sel) -> Reply:
    """Carousel of free tables that fit, best fit first. `base_sel` is the selection
    each 'Seat at Tn' button sends, minus the table."""
    srv = ranked[0]["server"]  # least-loaded server; the same one is named on every table in this list
    items = []
    for i, t in enumerate(ranked):
        badges = [{"label": "Best fit" if i == 0 else "Fits", "variant": "success" if i == 0 else "info"}]
        if t["wasted"]:
            badges.append({"label": f"{plural(t['wasted'], 'seat')} unused", "variant": "warning"})
        items.append({"id": t["id"], "title": f"Table {t['id']} · {t['zone']}", "subtitle": f"{t['seats']} seats",
                      "badges": badges, "secondary_text": "No seats unused" if not t["wasted"] else f"{size} of {t['seats']} seats used",
                      "primary_cta": {"label": f"Seat at {t['id']}", "selection": {**base_sel, "table_id": t["id"]}}})
    sess["seating"] = {k: v for k, v in base_sel.items() if k != "action"}
    text = (f"Tables for {name} (party of {size}), best fit first: " +
            ", ".join(f"{t['id']} ({t['seats']} seats" + (f", {t['wasted']} unused)" if t["wasted"] else ")") for t in ranked) +
            (f". Server: {srv['name']}." if srv else ".") +
            f" Reply with a table, for example {ranked[0]['id']}, to seat them.")
    card = {"title": f"Seat {name} · party of {size}",
            "subtitle": "Smallest table that fits first" + (f" · server: {srv['name']}" if srv else ""), "items": items}
    return Reply(text, "carousel", card)


def do_seat_walkin(conn, sess, sel, tid, now, fx) -> Reply:
    """The table is confirmed: only now is the walk-in party created, then seated."""
    size, name = as_int(sel.get("size")), party_name(sel.get("name"))
    if not size or not tid:
        return seat_form(conn, sess)
    t = F.table(conn, tid)
    if t["status"] != "available":
        raise FloorError(f"{tid} is no longer free. Send 'seat {size}' to pick another table.")
    if t["seats"] < size:
        raise FloorError(f"{tid} seats {t['seats']}, but the party is {size}.")
    pid = W.join(conn, name, size, "host", now=now)["party_id"]
    try:
        return do_seat(conn, sess, pid, tid, now, fx)
    except Exception:
        # seating failed after all: do not leave a party nobody asked to queue
        conn.execute("DELETE FROM parties WHERE id=? AND status='waiting'", (pid,))
        conn.execute("DELETE FROM events WHERE type='waitlist_joined' AND entity=?", (pid,))
        raise


def do_wl_add(conn, sess, sel, now) -> Reply:
    size, name = as_int(sel.get("size")), party_name(sel.get("name"))
    if not size:
        return seat_form(conn, sess)
    dup = D.one(conn, "SELECT id FROM parties WHERE status='waiting' AND source='host' AND name=? AND size=? AND created_at>?",
                name, size, now - 60)  # a double tap must not queue the party twice
    pid = dup["id"] if dup else W.join(conn, name, size, "host", now=now)["party_id"]
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", pid)
    return home(conn, sess, now, notice=f"{name} (party of {size}) is on the waitlist at #{W.position(conn, pid)}. "
                                        f"Quote: {p['quoted_lo']}-{p['quoted_hi']} minutes.")


def options_card(conn, sess, party_id, now) -> Reply:
    """Tables for a party that is already on the waitlist."""
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", party_id)
    if not p or p["status"] != "waiting":
        raise FloorError("That party is no longer waiting.")
    ranked = F.rank_tables(conn, p["size"])
    if ranked:
        return table_choices(conn, sess, p["name"], p["size"], ranked, {"action": "tf_seat", "party_id": party_id})
    q = W.quote(conn, p["size"], now)
    nxt = F.frees_first(conn, p["size"], now, 3)
    soon = ", ".join(f"{t['id']} in ~{t['free_in_min']:.0f} min" for t in nxt) or "none yet"
    with D.tx(conn):
        conn.execute("UPDATE parties SET quoted_lo=COALESCE(quoted_lo, ?), quoted_hi=COALESCE(quoted_hi, ?) WHERE id=?",
                     (q["lo"], q["hi"], party_id))
    lo = p["quoted_lo"] if p["quoted_lo"] is not None else q["lo"]
    hi = p["quoted_hi"] if p["quoted_hi"] is not None else q["hi"]
    pos = W.position(conn, party_id)
    text = (f"No free table fits {p['name']} (party of {p['size']}). They are #{pos} on the waitlist, "
            f"quoted {lo}-{hi} minutes. Frees first: {soon}.")
    card = custom(f"No table for {p['size']} right now", [
        badge(f"Quoted {lo}-{hi} min", "warning"),
        txt(f"{p['name']} is #{pos} on the waitlist."),
        txt("Frees first: " + soon, "emphasis"),
        row(button("Waitlist", "tf_wl", primary=True), button("Home", "tf_home")),
        button("They left: remove from waitlist", "tf_wl_remove", party_id=party_id),
    ])
    return Reply(text, "custom", card)


def do_seat(conn, sess, party_id, tid, now, fx) -> Reply:
    if not party_id or not tid:
        raise FloorError("Pick a party and a table.")
    p = D.one(conn, "SELECT * FROM parties WHERE id=?", party_id)
    if not p:
        raise FloorError("That party no longer exists.")
    remote = bool(p["guest_addr"])  # joined from their own phone: hold until they arrive and scan
    t = F.assign_table(conn, party_id, tid, sess["staff_id"], now, hold=remote)
    srv = D.one(conn, "SELECT name FROM staff WHERE id=?", t["server_id"]) if t["server_id"] else None
    if remote:
        fx.append({"addr": p["guest_addr"], "message": f"Your table is ready: table {tid} ({t['zone']}). "
                                                       f"Open the chat and tap 'I'm at my table' when seated."})
    waited = round((now - p["created_at"]) / 60)
    note = (f"{p['name']} (x{p['size']}) -> {tid}" + (f", server {srv['name']}" if srv else "") +
            (f", waited {waited} min" if waited >= 1 else "") +
            (". Held until they arrive; they were notified in their chat." if remote else f". Join code {t['join_code']}."))
    return home(conn, sess, now, notice=note)


def waitlist_card(conn, sess, now) -> Reply:
    wl = W.waiting(conn)
    if not wl:
        return home(conn, sess, now, notice="The waitlist is empty.")

    def waited_line(p) -> str:
        waited = round((now - p["created_at"]) / 60)
        return (f"waited {waited} min" if waited >= 1 else "just added") + (
            f", quoted {p['quoted_lo']}-{p['quoted_hi']}" if p["quoted_hi"] else "")

    items = []
    for i, p in enumerate(wl[:10]):
        waited = round((now - p["created_at"]) / 60)
        over = p["quoted_hi"] is not None and waited > p["quoted_hi"]
        fits = F.rank_tables(conn, p["size"], 1)
        line = waited_line(p)
        items.append({"id": p["id"], "title": f"#{i + 1} {p['name']} · {plural(p['size'], 'person', 'people')}",
                      "subtitle": line[0].upper() + line[1:] + (f" · {p['needs']}" if p["needs"] and p["needs"] != "none" else ""),
                      "badges": [{"label": "Over quote", "variant": "danger"}] if over else
                                ([{"label": f"{fits[0]['id']} is free", "variant": "success"}] if fits else [{"label": "Waiting", "variant": "info"}]),
                      "secondary_text": "From phone" if p["guest_addr"] else "Added by host",
                      "primary_cta": {"label": "Find a table", "selection": {"action": "tf_wl_pick", "party_id": p["id"]}}})
    text = "Waitlist: " + "; ".join(f"#{i + 1} {p['name']} x{p['size']} ({waited_line(p)})" for i, p in enumerate(wl))
    return Reply(text, "carousel", {"title": f"Waitlist · {len(wl)} waiting", "subtitle": "Oldest first", "items": items})


def do_wl_remove(conn, sess, party_id, now) -> Reply:
    W.leave(conn, party_id, sess["staff_id"], now)
    return waitlist_card(conn, sess, now)


# ---------------------------------------------------------------------------
# service requests
# ---------------------------------------------------------------------------

def requests_card(conn, sess, now, notice=None) -> Reply:
    reqs = O.open_requests(conn, now)
    if not reqs:
        return home(conn, sess, now, notice=(notice + " " if notice else "") + "No open requests.")
    limit = F.cfg(conn).get("thresholds_min", {}).get("request_open", 3)
    kids = [txt(notice, "emphasis") if notice else None]
    for r in reqs[:10]:
        late = r["age_min"] >= limit and r["status"] == "open"
        who = f" · {r['staff_name']} on it" if r["status"] == "ack" else ""
        kids.append(col(
            row(badge(f"{r['table_id']} · {r['label']}", "danger" if r["urgent"] or late else "warning"),
                txt(f"{mm(r['age_min'])}{who}" + (f" · \"{r['note']}\"" if r["note"] else ""))),
            row(button("On my way", "tf_ack", primary=True, req_id=r["id"]) if r["status"] == "open" else None,
                button("Done", "tf_resolve", req_id=r["id"]))))
    kids.append(button("Home", "tf_home"))
    text = (f"{notice} " if notice else "") + "Open requests: " + "; ".join(
        f"{r['table_id']} {r['label']} ({mm(r['age_min'])}" + (", " + r["staff_name"] if r["status"] == "ack" else "") + ")" for r in reqs) + \
        f". Send 'on my way {reqs[0]['table_id']}' or 'done {reqs[0]['table_id']}'."
    return Reply(text, "custom", custom(f"Requests · {len(reqs)} open", kids))


def do_ack(conn, sess, sel, now, fx) -> Reply:
    req_id = sel.get("req_id")
    r = O.ack_request(conn, req_id, sess["staff_id"], now)
    N.clear(conn, f"req:{req_id}")
    for g in D.rows(conn, "SELECT addr FROM guests WHERE party_id=? AND active=1", r["party_id"]):
        fx.append({"addr": g["addr"], "message": f"{sess['name']} is on the way ({O.REQUEST_TYPES.get(r['type'], 'request').lower()})."})
    if sel.get("table_id"):  # tapped on the table card: stay there
        return table_card(conn, sess, r["table_id"], now, notice=f"{r['table_id']}: you're on it.")
    return requests_card(conn, sess, now, notice=f"{r['table_id']}: you're on it.")


def do_resolve(conn, sess, sel, now) -> Reply:
    req_id = sel.get("req_id")
    r = O.resolve_request(conn, req_id, sess["staff_id"], now)
    N.clear(conn, f"req:{req_id}")
    if sel.get("table_id"):
        return table_card(conn, sess, r["table_id"], now, notice=f"{r['table_id']}: request done.")
    return requests_card(conn, sess, now, notice=f"{r['table_id']}: done.")


# ---------------------------------------------------------------------------
# menu availability ("86")
# ---------------------------------------------------------------------------

def menu_card(conn, sess, now, notice=None) -> Reply:
    menu = M.items(conn, now)
    out = [m for m in menu if not m["available"]]
    sess["expect"] = ["item", "reason", "hours"]
    kids = [txt(notice, "emphasis") if notice else None]
    if out:
        kids.append(heading("Currently out", 3))
        for m in out:
            until = time.strftime("%-I:%M %p", time.localtime(m["out_until"])) if m["out_until"] else "until restocked"
            kids.append(row(badge(m["name"], "danger"), txt(f"{m['out_reason'] or 'out'} · {until}"),
                            button("Back in stock", "tf_86_back", skip_validation=True, item_id=m["id"])))
        kids.append(divider())
    kids += [
        field("item", "select", "Mark an item out", required=True, options=[(m["id"], f"{m['course']}: {m['name']}") for m in menu if m["available"]]),
        field("reason", "select", "Reason", default="sold out", options=[("sold out", "Sold out"), ("ingredient missing", "Ingredient missing"),
                                                                           ("quality issue", "Quality issue"), ("equipment down", "Equipment down")]),
        field("hours", "select", "For how long", default="0", options=[("0", "Until restocked"), ("1", "1 hour"), ("3", "3 hours"), ("12", "Rest of today")]),
        row(button("Mark out", "tf_86_out", primary=True), button("Home", "tf_home", skip_validation=True)),
    ]
    text = (f"{notice} " if notice else "") + ("Out right now: " + ", ".join(m["name"] for m in out) + ". " if out else "Everything is in stock. ") + \
        "Send '86 salmon' to mark an item out, or 'back salmon' to restore it."
    return Reply(text, "custom", custom("Menu availability", kids))


def review_86(conn, sess, sel, now) -> Reply:
    m = M.item(conn, str(sel.get("item") or sel.get("item_id") or ""))
    if not m:
        return menu_card(conn, sess, now, "Pick an item first.")
    reason, hours = str(sel.get("reason") or "sold out"), as_int(sel.get("hours"), 0) or 0
    tables = D.one(conn, "SELECT COUNT(*) AS c FROM tables WHERE status IN ('seated','ordered','served')")["c"]
    sess["pending"] = {"action": "tf_86_confirm", "item_id": m["id"], "reason": reason, "hours": str(hours)}
    card = {"title": f"Mark {m['name']} as out?",
            "summary_rows": [{"label": "Item", "value": f"{m['name']} · {money(m['price_cents'])}"},
                             {"label": "Reason", "value": reason},
                             {"label": "Duration", "value": f"{plural(hours, 'hour')}, then back automatically" if hours else "Until someone restores it"},
                             {"label": "Effect", "value": f"Guests at {plural(tables, 'active table')} will see it as sold out immediately"}],
            "approve_cta": {"label": "Mark out", "primary": True, "selection": dict(sess["pending"])},
            "reject_cta": {"label": "Cancel", "selection": {"action": "tf_86"}}}
    return Reply(f"Mark {m['name']} as out ({reason})? Guests will see it as sold out immediately. "
                 "Reply 'yes' to confirm, or 'menu' to cancel.", "review", card)


def do_86(conn, sess, sel, now) -> Reply:
    hours = as_int(sel.get("hours"), 0) or None
    m = M.set_out(conn, str(sel.get("item_id")), sess["staff_id"], str(sel.get("reason") or "sold out"), hours, now)
    N.page(conn, f"86:{m['id']}:{int(now)}", "item_out", f"86: {m['name']} is out ({m['out_reason']})", title="Menu", now=now)
    return menu_card(conn, sess, now, f"{m['name']} is now marked out for guests. The team was paged.")


def do_back(conn, sess, item_id, now) -> Reply:
    m = M.set_back(conn, str(item_id), sess["staff_id"], now)
    N.page(conn, f"back:{m['id']}:{int(now)}", "item_back", f"{m['name']} is back in stock", title="Menu", now=now)
    return menu_card(conn, sess, now, f"{m['name']} is back on the menu.")


# ---------------------------------------------------------------------------
# analytics (manager)
# ---------------------------------------------------------------------------

def pct(x):
    return "n/a" if x is None else f"{x * 100:.0f}%"


def num(x, unit=" min"):
    return "n/a" if x is None else f"{x:g}{unit}"


def stats_card(conn, sess, rng, now) -> Reply:
    if rng == "week":
        since, until, title = now - 7 * 86400, now, "Last 7 days"
    elif rng == "2weeks":
        since, until, title = now - 14 * 86400, now, "Last 14 days"
    else:
        (since, until), title = A.shift_window(now, conn), "Today so far"
    k = A.kpis(conn, since, until)
    if rng == "today" and not k["parties"]:  # nothing seated yet today: show the week instead of zeros
        since, until, title = now - 7 * 86400, now, "Last 7 days (no parties yet today)"
        k = A.kpis(conn, since, until)
    stages = A.stage_breakdown(conn, since, until)
    servers = A.server_stats(conn, since, until)
    rows_ = [
        ("Parties seated / covers", f"{plural(k['parties'], 'party', 'parties')} · {plural(k['covers'], 'cover')}"),
        ("Net sales (before tax and tip)", f"{money(k['revenue_cents'])} · {na(k['avg_check_per_cover_cents'])} per cover, finished parties"),
        ("Collected", f"{money(k.get('collected_cents'))} · tax {money(k.get('tax_cents'))} · tips {money(k.get('tips_cents'))}"),
        ("Net sales per available seat-hour", na(k["revpash_cents"]) + (f" over {k['open_hours']:g} open hours" if k.get("open_hours") else "")),
        ("Table turn (median)", num(k["median_turn_min"]) + " · by table size: " + ", ".join(f"{s}-top {num(v)}" for s, v in k["turn_by_seats"].items())),
        ("Seat utilization", f"{pct(k['seat_utilization'])} · {k['seats_wasted']} seats left empty at seated tables"),
        ("Wait for a table", f"median {num(k['median_wait_min'])}, 90th pct {num(k['p90_wait_min'])} ({plural(k['waited_parties'], 'party', 'parties')} waited)"),
        ("Quotes that held (table ready within 5 min of the quoted maximum)",
         f"{pct(k['quote_accuracy'])} of {plural(k['quoted_parties'], 'quote')} · {k.get('quotes_left_waitlist', 0)} left the list"),
        ("Walked away from the waitlist", str(k["walkaways"])),
        ("Service requests", f"{k['requests']} · answered in median {num(k['median_ack_min'])}, 90th pct {num(k['p90_ack_min'])}"),
        ("Timer alerts", f"{k['alerts']} · staff notifications sent {k.get('notifications', 0)} · "
                         f"items marked out {k['items_out']} · no-shows {k['no_shows']}"),
    ]
    kids = [col(txt(a, "muted"), txt(b, "emphasis")) for a, b in rows_]
    if k.get("unitemised_cents"):
        kids.append(txt(f"Includes {money(k['unitemised_cents'])} with no itemised bill; shown as tax-inclusive, tips unknown.", "muted"))
    if stages:
        kids += [divider(), image(A.stage_chart(stages), "Median minutes per stage, per party", "5:2")]
        slow = max(stages, key=lambda s: s["median_min"] if s["stage"] not in ("served", "ordered") else 0)
        kids.append(txt(f"Slowest controllable stage: {slow['label']} (median {slow['median_min']} min, 90th pct {slow['p90_min']} min).", "emphasis"))
    if servers:
        kids += [divider(), heading("By server", 3),
                 *[txt(f"{s['name']}: {plural(s['parties'], 'party', 'parties')}, {plural(s['covers'], 'cover')}, {plural(s['requests'], 'request')} answered in median {num(s['median_ack_min'])}") for s in servers]]
    kids.append(row(button("Today", "tf_stats", range="today"), button("7 days", "tf_stats", range="week"),
                    button("14 days", "tf_stats", range="2weeks")))
    kids.append(row(button("Peak hours & staffing", "tf_staffing", primary=True), button("Home", "tf_home")))
    text = f"{title}: " + ". ".join(f"{a}: {b}" for a, b in rows_) + "."
    if stages:
        text += " Stage medians: " + ", ".join(f"{s['label']} {s['median_min']} min" for s in stages) + "."
    return Reply(text, "custom", custom(f"Analytics · {title}", kids, subtitle="Computed from the event log"), width=680)


def staffing_card(conn, sess, day, now) -> Reply:
    plan = A.staffing_plan(conn, now - 14 * 86400, now)
    if not plan:
        return home(conn, sess, now, notice="Not enough history yet for a staffing plan.")
    tomorrow = A.weekday_name(now + 86400, conn)
    day = day if day in plan else (tomorrow if tomorrow in plan else next(iter(plan)))
    sess["expect"] = ["day"]
    d = plan[day]
    tps = F.cfg(conn).get("tables_per_server", 4)
    prof = d["profile"]
    blocks, cur = [], None
    for r in prof:  # merge consecutive hours that need the same headcount
        if cur and cur["servers"] == r["servers"] and cur["end"] == r["hour"]:
            cur["end"] = r["hour"] + 1
        else:
            cur = {"start": r["hour"], "end": r["hour"] + 1, "servers": r["servers"]}
            blocks.append(cur)
    sched = ", ".join(f"{A.fmt_hour(b['start'])}-{A.fmt_hour(b['end'])}: {b['servers']}" for b in blocks)
    server_hours = sum(r["servers"] for r in prof)
    flat = max(r["servers"] for r in prof) * len(prof)
    text = (f"{day} staffing, from the last 14 full days (today not included; average of {d.get('days', 1)} "
            f"{day}{'s' if d.get('days', 1) != 1 else ''}): about {d['covers']} covers, busiest hour {A.fmt_hour(d['peak_hour'])} "
            f"needing {d['peak_servers']} servers (one server per {tps} occupied tables). Servers by hour: {sched}. "
            f"That is {server_hours} server-hours, versus {flat} if you staffed the peak all day.")
    kids = [
        image(A.peak_chart(prof, f"{day}: covers seated and servers needed"), f"{day} peak hours", "2:1"),
        row(badge(f"~{d['covers']} covers", "info"), badge(f"Busiest hour {A.fmt_hour(d['peak_hour'])}" + (f" · ~{d['peak_covers']} covers seated" if d.get("peak_covers") else ""), "warning"),
            badge(f"{d['peak_servers']} servers at peak", "danger")),
        heading("Suggested servers on the floor", 3),
        *[txt(f"{A.fmt_hour(b['start'])} - {A.fmt_hour(b['end'])}: {b['servers']} server{'s' if b['servers'] != 1 else ''}") for b in blocks],
        txt(f"{server_hours} server-hours, versus {flat} if the peak headcount worked all day "
            f"({flat - server_hours} hours saved). Rule: one server per {tps} occupied tables.", "emphasis"),
        field("day", "select", "Day", default=day, options=[(x, f"{x} · ~{plan[x]['covers']} covers") for x in A.DAYS if x in plan]),
        row(button("Show day", "tf_staffing", primary=True), button("Analytics", "tf_stats", skip_validation=True),
            button("Home", "tf_home", skip_validation=True)),
    ]
    return Reply(text, "custom", custom(f"Peak hours & staffing · {day}", kids), width=680)
