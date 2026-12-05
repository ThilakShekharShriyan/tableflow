"""Guest Concierge logic: everything a customer can do.

Pure functions of (database, sender address, text). No uAgents imports, so it
is fully testable. This module has no access to the floor: it never calls
floor_snapshot, rank_tables or anything that lists other tables.

Every reply is a short text bubble (the key fact and what happens next) plus a
card that holds the detail. The bubble never repeats the card.
"""

from __future__ import annotations

import logging
import re

from core import billing as B
from core import db as D
from core import llm
from core import menu as M
from core import orders as O
from core import waitlist as W
from core.floor import FloorError, guest_view, join_by_code

from .common import MENTION_RE
from .common import (Reply, as_int, as_list, badge, button, choice_grid, col, custom, divider, field, heading,
                     number_field, parse_selection, row, section, truthy, txt)

log = logging.getLogger(__name__)

AGENT = "guest"
CODE_RE = re.compile(r"\b(?:join|code|table code)\s*[:#]?\s*([A-Za-z0-9]{5})\b", re.IGNORECASE)
BARE_CODE_RE = re.compile(r"^[A-HJ-NP-Z2-9]{5}$")
TIPS = [0, 15, 18, 20]
MAX_QTY = 9
PLACEHOLDER_RE = re.compile(r"^Guest \d+$")
NAME_RE = re.compile(r"^(?P<prefix>(?:my name is|my name's|i am|i'm|im|it's|its|this is|call me|name)\s*[:,]?\s+)?"
                     r"(?P<name>[A-Za-z][A-Za-z'\-]{0,19}(?: [A-Za-z][A-Za-z'\-]{0,19})?)\s*[.!]?$", re.IGNORECASE)
RENAME_RE = re.compile(r"^(?:my name is|my name's|call me)\s+", re.IGNORECASE)
NOT_NAMES = set("""menu bill check pay water hi hello hey help order food waiter server allergens allergies allergy
    yes no ok okay thanks thank home back drinks drink dessert desserts starters mains salads floor stats skip later
    none nope send confirm refresh join waitlist cutlery napkin napkins fork spoon knife refill manager tip split
    hungry thirsty ready here done fine good great vegan vegetarian halal gluten dairy please sure what why how
    the table staff""".split())
NUMWORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
PROBLEM_RE = re.compile(r"\b(wrong|cold|problem|complain\w*|mistake|missing|manager|raw|burnt|hair|dirty|rude|sick)\b")
PAGED_FOR = {
    "water": "for water or a refill", "order": "to take your order", "cutlery": "for cutlery or napkins",
    "check": "to bring the check", "allergy": "to confirm an allergy question", "problem": "about a problem",
    "other": "with your request",
}


def money(c: int) -> str:
    return B.fmt(c)


def restaurant(conn) -> str:
    return D.get_meta(conn, "restaurant", {}).get("name", "the restaurant")


def count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def join_words(words: list[str]) -> str:
    words = [w for w in words if w]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1] if words else ""


def who(person: dict, me: str) -> str:
    """How a person is shown to this diner. `person` has 'id' (or 'guest_id') and 'name'."""
    return "You" if (person.get("guest_id") or person.get("id")) == me else (person.get("name") or "Guest")


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def handle(conn, addr: str, text: str, now: float | None = None) -> tuple[Reply, list[dict]]:
    """Returns (reply, events_for_staff). Each event is forwarded to the Staff
    Console agent, which pages the floor team."""
    text = MENTION_RE.sub("", text or "").strip()  # ASI:One prefixes messages with @agent-address
    now = now if now is not None else D.now()
    sess = D.get_session(conn, AGENT, addr)
    fx: list[dict] = []
    # one-message windows: a name we just asked for, an order we just showed for review
    flags = {"ask_name": sess.pop("ask_name", False), "reviewing": sess.pop("reviewing", False)}
    try:
        sel = parse_selection(text, expect=sess.get("expect"))
        if sel:
            reply = dispatch(conn, addr, sess, sel, now, fx)
        else:
            reply = free_text(conn, addr, sess, text, now, fx, flags)
    except FloorError as e:
        reply = home(conn, addr, sess, now, notice=str(e), tone="warning")
    except Exception:  # never leave the guest without an answer
        log.exception("guest handler failed for message %r", text[:200])
        reply = Reply("Sorry, something went wrong on our side. Please try again, or wave to a team member.")
    D.set_session(conn, AGENT, addr, sess)
    return reply, fx


def dispatch(conn, addr, sess, sel, now, fx) -> Reply:
    a = sel["action"]
    handlers = {
        "tf_home": lambda: home(conn, addr, sess, now),
        "tf_join": lambda: do_join(conn, addr, sess, sel.get("code", ""), sel.get("name", ""), now, fx),
        "tf_name": lambda: do_name(conn, addr, sess, sel.get("name", ""), now, skip=truthy(sel.get("skip"))),
        "tf_wl_form": lambda: waitlist_form(conn, sess),
        "tf_wl_join": lambda: do_waitlist_join(conn, addr, sess, sel, now, fx),
        "tf_wl_status": lambda: home(conn, addr, sess, now),
        "tf_wl_leave": lambda: do_waitlist_leave(conn, addr, sess, now),
        "tf_menu": lambda: menu_card(conn, addr, sess, now),
        "tf_prefs": lambda: prefs_card(conn, sess),
        "tf_prefs_save": lambda: do_prefs(conn, addr, sess, sel, now),
        "tf_cart": lambda: do_cart(conn, addr, sess, sel, now),
        "tf_order_confirm": lambda: do_order(conn, addr, sess, sel, now, fx),
        "tf_order_edit": lambda: menu_card(conn, addr, sess, now, prefill=True),
        "tf_order_cancel": lambda: menu_card(conn, addr, sess, now, prefill=True),  # older cards
        "tf_call": lambda: call_card(conn, addr, sess),
        "tf_req": lambda: do_request(conn, addr, sess, sel.get("type", "other"), sel.get("note", ""), now, fx),
        "tf_bill": lambda: bill_card(conn, addr, sess, now),
        "tf_bill_change": lambda: bill_card(conn, addr, sess, now, resplit=True),
        "tf_bill_open": lambda: do_bill_open(conn, addr, sess, sel, now, fx),
        "tf_bill_custom": lambda: do_bill_custom(conn, addr, sess, sel, now, fx),
        "tf_pay": lambda: do_pay(conn, addr, sess, now, fx),
    }
    if a not in handlers:
        return home(conn, addr, sess, now, notice="That button is no longer active.", tone="warning")
    return handlers[a]()


def free_text(conn, addr, sess, text, now, fx, flags=None) -> Reply:
    flags = flags or {}
    t = text.strip()
    low = t.lower()
    m = CODE_RE.search(t)
    bare = bool(BARE_CODE_RE.match(t.upper()))
    if bare and not m and guest_view(conn, addr):
        # a seated guest typing "water" or "check" means a request, not a table code,
        # unless the word really is a live code
        bare = bool(D.one(conn, "SELECT 1 AS x FROM tables WHERE join_code=?", t.upper()))
    if m or bare:
        return do_join(conn, addr, sess, (m.group(1) if m else t), "", now, fx)
    view = guest_view(conn, addr)
    if not view:
        if re.search(r"\b(wait ?list|queue|how long|table for|party of)\b", low):
            size = as_int(next(iter(re.findall(r"\b(\d{1,2})\b", low)), None))
            if size and W.guest_status(conn, addr, now) is None:
                q = W.quote(conn, size, now)
                if q["possible"]:
                    wait = "we can seat you right away" if q["hi"] == 0 else f"the wait is about {q['lo']}-{q['hi']} minutes"
                    r = waitlist_form(conn, sess, size)
                    r.text = f"For a party of {size}, {wait}. " + r.text
                    return r
            return waitlist_form(conn, sess)
        return home(conn, addr, sess, now)

    # seated guests ---------------------------------------------------------
    if flags.get("ask_name"):  # we asked "what's your first name?" in the previous reply
        if re.fullmatch(r"(skip|no|no thanks|nope|later|not now)\W*", low):
            return do_name(conn, addr, sess, "", now, skip=True)
        name = parse_name(conn, t)
        if name:
            return do_name(conn, addr, sess, name, now)
    elif RENAME_RE.match(t):
        name = parse_name(conn, t)
        if name:
            return do_name(conn, addr, sess, name, now)
    if flags.get("reviewing") and sess.get("cart") and \
            re.fullmatch(r"(send|send it|confirm|yes|yes please|place (the |my )?order|send to (the )?kitchen)\W*", low):
        return do_order(conn, addr, sess, {}, now, fx)

    dish = M.find(conn, low)
    rest = low
    if dish:  # do not read allergens out of the dish's own name ("shrimp pad thai")
        for w in dish["name"].lower().replace("&", " ").split():
            rest = rest.replace(w, " ")
    avoid = M.normalize_allergens(re.findall(r"tree nuts?|[a-z]+", rest))
    if dish and (avoid or re.search(r"\b(allerg|contain|ingredient|what'?s in|what is in|safe|free)", low)):
        return allergen_answer(conn, addr, sess, dish, avoid or sess.get("avoid", []))
    if re.search(r"\b(allerg|gluten|vegan|vegetarian|halal|dairy|diet)", low) and not dish:
        return prefs_card(conn, sess)
    wants = re.search(r"\b(order|add|i'?ll have|i will have|we'?ll have|i'?ll take|can i get the|get me|bring me)\b", low)
    if dish and not wants and re.search(r"\b(available|do you have|any left|sold out|still|run out|in stock)\b", low):
        state = "is available" if dish["available"] else "is sold out right now"
        return simple(f"{dish['name']} {state}.", conn, addr, sess, now)
    if re.fullmatch(r"(pay|pay now|pay my share|pay it)\W*", low) and B.my_share(conn, addr):
        return do_pay(conn, addr, sess, now, fx)
    if re.search(r"\b(bill|check|pay|split|tip)\b", low):
        tip = re.search(r"\b(\d{1,2})\s*(?:%|percent)", low)
        mode = "even" if re.search(r"\b(even|evenly|equal|equally)\b", low) else \
            "by_item" if re.search(r"\b(by item|own|what (we|they|i|each) ordered)\b", low) else None
        if tip and (mode or len(view["party"]["members"]) == 1) and not B.my_share(conn, addr):
            return do_bill_open(conn, addr, sess, {"mode": mode or "even", "tip": tip.group(1)}, now, fx)
        return bill_card(conn, addr, sess, now)
    if re.search(r"\b(read|list|full|whole|text)\b.*\bmenu\b", low):
        return menu_text(conn, addr, sess, now)
    if wants:
        picked = [m for m in M.items(conn, now) if m["name"].lower() in low or any(
            w in low for w in m["name"].lower().replace("&", " ").split() if len(w) > 5)]
        if picked:
            return do_cart(conn, addr, sess, {"qty_" + m["id"]: text_qty(low, m) for m in picked}, now)
        return menu_card(conn, addr, sess, now)
    if re.search(r"\b(menu|food|eat|drink|hungry|dessert|starter)\b", low):
        return menu_card(conn, addr, sess, now)
    for key, words in (("water", "water|refill"), ("cutlery", "fork|knife|spoon|napkin|cutlery|chopstick"),
                       ("problem", "wrong|cold|problem|complain|mistake|missing|manager"),
                       ("order", "ready to order|take our order"), ("other", "waiter|server|help|someone|staff")):
        if re.search(rf"\b({words})\b", low):
            return do_request(conn, addr, sess, key, t if key in ("problem", "other") else "", now, fx)
    if llm.enabled():
        got = llm.extract("A seated restaurant guest wrote a message. Classify it. intent is one of: menu, order, "
                          "allergen_question, call_staff, bill, other. dish is the dish name mentioned. "
                          "request_type is one of water, order, cutlery, check, problem, other.", t,
                          ["intent", "dish", "request_type"])
        intent = got.get("intent")
        if intent == "menu" or intent == "order":
            return menu_card(conn, addr, sess, now)
        if intent == "bill":
            return bill_card(conn, addr, sess, now)
        if intent == "call_staff":
            return do_request(conn, addr, sess, got.get("request_type", "other"), t, now, fx)
        if intent == "allergen_question":
            d2 = M.find(conn, str(got.get("dish", "")).lower())
            return allergen_answer(conn, addr, sess, d2, sess.get("avoid", [])) if d2 else prefs_card(conn, sess)
    return home(conn, addr, sess, now)


def text_qty(low: str, m: dict) -> int:
    """'two burgers', '3 x lemonade' -> the number said just before the dish; otherwise 1."""
    nums = r"\d{1,2}|" + "|".join(NUMWORDS)
    for w in m["name"].lower().replace("&", " ").split():
        if len(w) <= 3:
            continue
        hit = re.search(rf"\b({nums})\s+(?:x\s+|orders? of\s+)?(?:(?!and\b)[a-z'\-]+\s+)?{re.escape(w)}", low)
        if hit:
            n = NUMWORDS.get(hit.group(1)) or as_int(hit.group(1), 1)
            return max(1, min(MAX_QTY, n))
    return 1


def simple(text: str, conn, addr, sess, now) -> Reply:
    r = home(conn, addr, sess, now)
    r.text = text
    return r


# ---------------------------------------------------------------------------
# home / join / waitlist
# ---------------------------------------------------------------------------

def home(conn, addr, sess, now, notice: str | None = None, tone: str = "success") -> Reply:
    sess.pop("expect", None)
    view = guest_view(conn, addr)
    if view:
        return table_home(conn, addr, sess, view, now, notice, tone)
    ws = W.guest_status(conn, addr, now)
    if ws:
        return waitlist_status(conn, sess, ws, notice)
    return welcome(conn, sess, notice)


def welcome(conn, sess, notice=None) -> Reply:
    sess["expect"] = ["code", "name"]
    name = restaurant(conn)
    text = (f"{notice}\n\n" if notice else "") + (
        f"Welcome to {name}. If you are at a table, send the 5-character code printed under its QR code "
        f"(for example: join K7QPD). If you are waiting for a table, say: waitlist.")
    card = custom(f"Welcome to {name}", [
        badge(notice, "warning") if notice else None,
        txt("Already at a table? Enter the code printed under its QR code."),
        field("code", "text", "Table code", required=True, placeholder="e.g. K7QPD"),
        field("name", "text", "Your first name", placeholder="So the table can split the bill"),
        button("Join my table", "tf_join", primary=True),
        divider(),
        txt("Need a table?", "muted"),
        button("Join the waitlist", "tf_wl_form", skip_validation=True),
    ])
    return Reply(text, "custom", card)


def do_join(conn, addr, sess, code, name, now, fx) -> Reply:
    code = str(code or "").strip().upper()
    if not code:
        return welcome(conn, sess, "Please enter the code printed under your table's QR code.")
    name = (str(name).strip() or sess.get("name") or "").title()[:20]
    given = bool(name)
    if not given:  # a stand-in until the guest tells us; we ask once, right after joining
        n = D.one(conn, "SELECT COUNT(*) AS c FROM guests g JOIN tables t ON t.id=g.table_id "
                        "WHERE t.join_code=? AND g.active=1", code)["c"]
        name = f"Guest {n + 1}"
    view = join_by_code(conn, code, addr, name, now)
    sess["cart"], sess["notes"] = [], []
    shown = view["guest"]["name"]  # a returning guest keeps the name they joined with
    fx.append({"kind": "guest_joined", "table_id": view["table"]["id"],
               "message": f"{shown} joined {view['table']['id']} ({len(view['party']['members'])} at the table)"})
    if PLACEHOLDER_RE.match(shown):
        return name_card(conn, addr, sess, view)
    sess["name"] = shown
    return table_home(conn, addr, sess, view, now, f"You're in, {shown}.")


def name_card(conn, addr, sess, view) -> Reply:
    """Shown once after joining without a name, so the bill never reads 'Guest 2'."""
    sess["ask_name"] = True
    sess["expect"] = ["name"]
    t, me = view["table"], view["guest"]["id"]
    others = [m["name"] for m in view["party"]["members"] if m["id"] != me]
    text = (f"You're in. Table {t['id']}" + (f", with {join_words(others)}" if others else "") + ". "
            "What's your first name? It helps when the table splits the bill. Reply with it, or say skip.")
    card = custom(f"You're at table {t['id']}", [
        badge("You're in", "success"),
        txt(f"Also here: {join_words(others)}") if others else None,
        field("name", "text", "Your first name", required=True, placeholder="So the table knows whose share is whose"),
        row(button("Save my name", "tf_name", primary=True), button("Skip", "tf_name", skip_validation=True, skip="1")),
    ], subtitle=restaurant(conn))
    return Reply(text, "custom", card)


def parse_name(conn, text: str) -> str | None:
    """A first name out of 'Sam', "I'm Sam" or 'call me Sam Lee'. None when it reads like a request."""
    m = NAME_RE.match(text.strip())
    if not m:
        return None
    name = m.group("name")
    if " " in name and not m.group("prefix"):
        return None
    if any(w.lower() in NOT_NAMES for w in name.split()):
        return None
    if not m.group("prefix") and M.find(conn, name.lower()):
        return None  # a dish, not a person
    return name.title()[:20]


def do_name(conn, addr, sess, name, now, skip: bool = False) -> Reply:
    view = need_table(conn, addr, sess, now)
    name = re.sub(r"[^A-Za-z'\- ]", "", str(name or "")).strip().title()[:20]
    if skip or not name:
        return table_home(conn, addr, sess, view, now, "No problem, you can tell me your name any time.")
    old = view["guest"]["name"]
    conn.execute("UPDATE guests SET name=? WHERE id=?", (name, view["guest"]["id"]))
    if PLACEHOLDER_RE.match(old or ""):  # a party that seated itself from the QR was named after its first guest
        conn.execute("UPDATE parties SET name=? WHERE id=? AND name=?", (name, view["party"]["id"], old))
    conn.commit()
    sess["name"] = name
    return table_home(conn, addr, sess, guest_view(conn, addr), now, f"Thanks, {name}.")


def my_order(conn, view) -> tuple[list[dict], int]:
    """(this diner's lines incl. shared dishes, how many items the others ordered)."""
    me = view["guest"]["id"]
    status = "Served" if view["table"]["status"] in ("served", "check_requested", "paid") else "With the kitchen"
    lines: dict[tuple, dict] = {}
    others = 0
    for it in O.party_items(conn, view["party"]["id"]):
        if it["shared"] or it["guest_id"] == me:
            key = (it["name"], bool(it["shared"]))
            line = lines.setdefault(key, {"name": it["name"], "shared": bool(it["shared"]), "qty": 0, "status": status})
            line["qty"] += it["qty"]
        else:
            others += it["qty"]
    return list(lines.values()), others


def table_home(conn, addr, sess, view, now, notice=None, tone="success") -> Reply:
    t, members, me = view["table"], view["party"]["members"], view["guest"]["id"]
    mine = view["guest"]["name"]
    people = ["You" if PLACEHOLDER_RE.match(mine or "") else f"You ({mine})"] + [m["name"] for m in members if m["id"] != me]
    reqs = [r for r in O.guest_requests(conn, addr) if r["status"] != "resolved"]
    share = B.my_share(conn, addr)
    order, others = my_order(conn, view)
    n_mine = sum(l["qty"] for l in order)

    lines = [f"Table {t['id']}" + (f", your server is {view['server']}." if view["server"] else ".")]
    for r in reqs:
        lines.append(f"{r['label']}: " + (f"{r['staff_name']} is on the way." if r["status"] == "ack" else "sent, waiting for your server."))
    if order:
        lines.append(f"Your order: {count(n_mine, 'item')}, {order[0]['status'].lower()}.")
    if share and share["status"] == "due":
        lines.append(f"Your share of the bill is {money(share['amount_cents'])}.")
    lines.append("You can ask for the menu, call your server, check allergens or get the bill.")
    text = (f"{notice} " if notice else "") + " ".join(lines)

    kids = [
        (badge(notice, tone) if len(notice) <= 48 else txt(notice, "emphasis")) if notice else None,
        txt("At the table: " + ", ".join(people)),
        txt(f"Your server: {view['server']}", "muted") if view["server"] else None,
        *[badge(f"{r['label']}: {'on the way' if r['status'] == 'ack' else 'sent'}",
                "success" if r["status"] == "ack" else "info") for r in reqs],
    ]
    if order or others:
        kids += [divider(), heading("Your order", 3)]
        for l in order:
            kids.append(row(txt(f"{l['qty']} × {l['name']}" + (" (shared)" if l["shared"] else "")),
                            badge(l["status"], "success" if l["status"] == "Served" else "info")))
        for note in sess.get("notes") or []:
            kids.append(txt(f"Your note to the kitchen: {note}", "muted"))
        if others:
            kids.append(txt(f"Others at the table ordered {count(others, 'more item')}.", "muted"))
        kids.append(divider())
    if share and share["status"] == "due":
        bill_btn = button(f"Pay my share · {money(share['amount_cents'])}", "tf_bill")
    elif share:
        bill_btn = button("Bill status", "tf_bill")
    else:
        bill_btn = button("Get the bill" if len(members) == 1 else "Bill & split", "tf_bill")
    kids += [
        button("Order more" if order else "Menu & order", "tf_menu", primary=True),
        row(button("Call staff", "tf_call"), button("Allergies & diet", "tf_prefs")),
        bill_btn,
    ]
    return Reply(text, "custom", custom(f"Table {t['id']} · {t['zone']}", kids, subtitle=restaurant(conn)))


def waitlist_form(conn, sess, size: int | None = None) -> Reply:
    sess["expect"] = ["name", "size", "needs"]
    card = {
        "title": "Join the waitlist",
        "fields": [
            {"name": "name", "kind": "text", "label": "Name for the party", "required": True},
            {"name": "size", "kind": "number", "label": "How many people?", "required": True},
            {"name": "needs", "kind": "select", "label": "Anything we should know?", "options": [
                {"value": "none", "label": "Nothing special"}, {"value": "high chair", "label": "High chair"},
                {"value": "wheelchair access", "label": "Wheelchair access"}, {"value": "patio", "label": "Patio if possible"}]},
        ],
        "submit_cta": {"label": "Get my wait time", "selection": {"action": "tf_wl_join"}},
    }
    return Reply("Tell me the name for the party and how many people, and I'll quote your wait.", "form", card)


def do_waitlist_join(conn, addr, sess, sel, now, fx) -> Reply:
    size = as_int(sel.get("size"))
    name = str(sel.get("name") or "").strip().title()[:24]
    if not size or not name:
        return waitlist_form(conn, sess)
    needs = str(sel.get("needs") or "")
    res = W.join(conn, name, size, "guest", addr, "" if needs == "none" else needs, now)
    sess["name"] = name
    if res.get("updated"):  # same guest sent the form again: keep their place, do not page staff twice
        r = home(conn, addr, sess, now)
        r.text = "Updated your party; you kept your place in line. " + r.text
        return r
    fx.append({"kind": "waitlist", "message": f"Waitlist: {name}, party of {size} (quoted {res['quote']['lo']}-{res['quote']['hi']} min)"})
    return home(conn, addr, sess, now)


def waitlist_status(conn, sess, ws, notice=None) -> Reply:
    if ws["status"] == "assigned":
        t = ws["table"]
        text = (f"Your table is ready, {ws['name']}: table {t['id']} in the {t['zone']} area. "
                f"Tap \"I'm at my table\" when you sit down, or send: join {t['join_code']}")
        card = custom("Your table is ready", [
            heading(f"Table {t['id']} · {t['zone']}", 2),
            txt("The host will walk you over. Tap below once you are seated."),
            button("I'm at my table", "tf_join", primary=True, code=t["join_code"], name=ws["name"]),
        ])
        return Reply(text, "custom", card)
    q = "any minute now" if not ws.get("est_min") else f"about {count(max(1, ws['est_min']), 'more minute')}"
    text = (f"{notice} " if notice else "") + (
        f"{ws['name']}, party of {ws['size']}: you are number {ws['position']} in line, {q}. "
        "Send any message for an update.")
    card = custom("You're on the waitlist", [
        heading(f"#{ws['position']} in line", 2),
        txt(f"{ws['name']} · party of {ws['size']}"),
        row(badge(f"Estimate: {q}", "info"), badge(f"Waited {ws['waited_min']} min", "warning")),
        txt(f"We quoted {ws['quoted_lo']}-{ws['quoted_hi']} minutes when you joined.", "muted") if ws['quoted_hi'] else None,
        row(button("Refresh", "tf_wl_status", primary=True), button("Leave the waitlist", "tf_wl_leave")),
    ])
    return Reply(text, "custom", card)


def do_waitlist_leave(conn, addr, sess, now) -> Reply:
    ws = W.guest_status(conn, addr, now)
    if ws and ws["status"] == "waiting":
        W.leave(conn, ws["party_id"], "guest", now)
    return welcome(conn, sess, "You're off the waitlist. Hope to see you another time.")


# ---------------------------------------------------------------------------
# menu, allergens, ordering
# ---------------------------------------------------------------------------

def need_table(conn, addr, sess, now):
    view = guest_view(conn, addr)
    if not view:
        raise FloorError("Join your table first: send the code printed under its QR code.")
    return view


def prefs_card(conn, sess) -> Reply:
    sess["expect"] = ["avoid", "diets"]
    cur = sess.get("avoid", []) + sess.get("diets", [])
    text = ("Tell me what you avoid and I'll check every dish against the kitchen's records." +
            (f" Right now I'm checking for: {', '.join(cur)}." if cur else "") +
            " You can also ask about one dish, for example: does the pad thai have peanuts?")
    card = custom("Allergies & diet", [
        txt("Pick what you need to avoid. Every dish on the menu is checked against the kitchen's ingredient record."),
        field("avoid", "multiselect", "I am allergic to / avoid", options=[(a, a.title()) for a in M.ALLERGENS]),
        field("diets", "multiselect", "I only eat", options=[(d, d.title()) for d in M.DIETS]),
        row(button("Save and show menu", "tf_prefs_save", primary=True), button("Clear", "tf_prefs_save", clear="1")),
        txt("We answer from the restaurant's records. For a severe allergy, always confirm with staff.", "muted"),
    ])
    return Reply(text, "custom", card)


def do_prefs(conn, addr, sess, sel, now) -> Reply:
    if truthy(sel.get("clear")):
        sess["avoid"], sess["diets"] = [], []
    else:
        sess["avoid"] = M.normalize_allergens(as_list(sel.get("avoid")))
        sess["diets"] = [d for d in as_list(sel.get("diets")) if d in M.DIETS]
    need_table(conn, addr, sess, now)
    return menu_card(conn, addr, sess, now)


def dish_note(m: dict) -> str:
    c = m["check"]
    if c["verdict"] == "contains":
        return "contains " + ", ".join(c["contains"])
    if c["verdict"] == "may_contain":
        return "may contain " + ", ".join(c["may_contain"]) + " - confirm with staff"
    if c["verdict"] == "unknown":
        return "allergens not on record - ask staff"
    return ""


def allergen_line(m: dict) -> str:
    """The kitchen's allergen record for a dish, as one short line."""
    if m["allergens"] is None or m["ingredients"] is None:
        return "Allergens not on record: ask staff."
    line = ("Contains " + ", ".join(m["allergens"]) + ".") if m["allergens"] else "No major allergens on record."
    if m["may_contain"]:
        line += " May contain " + ", ".join(m["may_contain"]) + "."
    return line


def blocked_reason(m: dict, avoid: list, diets: list) -> tuple[str, str] | None:
    """Why this guest cannot order a dish: (badge label, variant)."""
    if not m["available"]:
        return "Sold out", "danger"
    if avoid and m["check"]["verdict"] == "contains":
        return "Contains " + ", ".join(m["check"]["contains"]), "danger"
    if avoid and m["check"]["verdict"] == "unknown":
        return "Allergens not on record", "danger"
    if diets and not m["diet_ok"]:
        return "Not " + " / ".join(diets), "warning"
    return None


def menu_card(conn, addr, sess, now, prefill: bool = False, notice: str | None = None) -> Reply:
    need_table(conn, addr, sess, now)
    avoid, diets = sess.get("avoid", []), sess.get("diets", [])
    menu = M.filtered(conn, avoid, diets, now)
    picked = {c["item_id"]: c["qty"] for c in (sess.get("cart") or [])} if prefill else {}
    expect, children, sold, n_ok = [], [], [], 0
    if notice:
        children.append(badge(notice, "warning"))
    if avoid or diets:
        children.append(row(*[badge("No " + a, "warning") for a in avoid], *[badge(d.title(), "info") for d in diets]))
    for course in M.COURSES:
        kids = []
        for m in (m for m in menu if m["course"] == course):
            title = f"{m['name']} · {money(m['price_cents'])}"
            reason = blocked_reason(m, avoid, diets)
            if reason:
                if not m["available"]:
                    sold.append(m["name"])
                kids.append(row(txt(title, "muted"), badge(*reason)))
                continue
            n_ok += 1
            expect.append("qty_" + m["id"])
            maybe = m["check"]["may_contain"]
            kids.append(col(
                txt(title, "emphasis"),
                txt(" ".join(x for x in (m.get("description"), allergen_line(m)) if x), "muted"),
                badge("May contain " + ", ".join(maybe) + " · confirm with staff", "warning") if maybe else None,
                number_field("qty_" + m["id"], "How many?", minimum=0, maximum=MAX_QTY, placeholder="0",
                             default=picked.get(m["id"]) or None),
            ))
        if kids:
            children.append(section(course, kids))
    children.append(row(button("Review order", "tf_cart", primary=True),
                        button("Allergies & diet", "tf_prefs", skip_validation=True),
                        button("Back", "tf_home", skip_validation=True)))
    sess["expect"] = expect
    text = (f"{notice} " if notice else "") + \
        f"Here's the menu: {count(n_ok, 'dish', 'dishes')} you can order" + \
        (f", checked for {join_words(avoid + diets)}" if avoid or diets else "") + ". " + \
        ("Your picks are filled in, change what you like. " if picked else "") + \
        (f"Sold out right now: {', '.join(sold)}. " if sold else "") + \
        "Set how many you'd like, or just tell me, for example: two tacos and a lemonade. " \
        "Say \"read the menu\" for a text list."
    return Reply(text, "custom", custom("Menu", children, subtitle=restaurant(conn)), width=640)


def menu_text(conn, addr, sess, now) -> Reply:
    """The whole menu as plain text, for a chat client that shows no card."""
    need_table(conn, addr, sess, now)
    avoid, diets = sess.get("avoid", []), sess.get("diets", [])
    lines = []
    for course in M.COURSES:
        tl = []
        for m in (m for m in M.filtered(conn, avoid, diets, now) if m["course"] == course):
            reason = blocked_reason(m, avoid, diets)
            note = dish_note(m)
            tl.append(f"{m['name']} {money(m['price_cents'])}" + (f" ({reason[0].lower()})" if reason else f" ({note})" if note else ""))
        if tl:
            lines.append(f"{course}: " + "; ".join(tl))
    return Reply("\n".join(lines) + "\nTo order, tell me what you'd like, for example: two tacos and a lemonade.")


def allergen_answer(conn, addr, sess, dish, avoid) -> Reply:
    """Deterministic answer from the menu register. Never generated."""
    ask = row(button("Ask staff to confirm", "tf_req", primary=True, type="allergy", note=f"Allergy check: {dish['name']}"),
              button("Back to menu", "tf_menu"))
    if dish["allergens"] is None or dish["ingredients"] is None:
        text = (f"I can't confirm what is in {dish['name']}: the kitchen has no ingredient record for it, and I won't guess. "
                "Tap \"Ask staff to confirm\" (or say: call waiter) and a team member will come to you.")
        card = custom(dish["name"], [
            badge("Can't confirm", "danger"),
            txt("The kitchen has no ingredient record for this dish, so I won't guess."),
            txt("A team member can check with the chef for you.", "muted"),
            ask,
        ])
        return Reply(text, "custom", card)
    has, maybe = dish["allergens"], dish["may_contain"] or []
    if avoid:
        c = M.check(dish, avoid)
        if c["verdict"] == "contains":
            head, verdict, variant = f"Not safe: {dish['name']} contains {', '.join(c['contains'])}.", "Contains " + ", ".join(c["contains"]), "danger"
        elif c["verdict"] == "may_contain":
            head, verdict, variant = (f"Careful: {dish['name']} has no {', '.join(avoid)} in the recipe, but may contain "
                                      f"traces of {', '.join(c['may_contain'])} (shared equipment)."), "May contain traces", "warning"
        else:
            head, verdict, variant = (f"{dish['name']} has no {', '.join(avoid)} in the recipe and no trace warning on record.",
                                      "No " + ", ".join(avoid) + " on record", "success")
    else:
        head = (f"{dish['name']} contains {', '.join(has)}" if has else f"{dish['name']} has none of the nine major allergens on record") + \
            (f", and may contain traces of {', '.join(maybe)}." if maybe else ".")
        verdict, variant = "From the kitchen record", "info"
    text = f"{head} For a severe allergy, please confirm with staff."
    marks = [badge(a.title(), "danger" if a in avoid else "warning") for a in has]
    card = custom(dish["name"], [
        badge(verdict, variant),
        txt("Ingredients: " + ", ".join(dish["ingredients"]) + "."),
        txt("Allergens on record:" if has else "None of the nine major allergens on record.", "emphasis"),
        *[row(*marks[i:i + 4]) for i in range(0, len(marks), 4)],
        txt("May contain traces of: " + ", ".join(maybe) + ".") if maybe else None,
        txt(f"Kitchen record reviewed {dish['reviewed_at']}.", "muted") if dish.get("reviewed_at") else None,
        txt("For a severe allergy, please confirm with staff.", "muted"),
        ask,
    ])
    return Reply(text, "custom", card)


def pick_ids(conn, cart: list[dict], value) -> set[str]:
    """Which cart dishes a multiselect (ids) or a typed answer (names) points at."""
    if isinstance(value, bool) or str(value).strip().lower() in ("true", "false", "yes", "no", "on", "off", "1", "0"):
        return {c["item_id"] for c in cart} if truthy(value) else set()
    out = set()
    for v in as_list(value):
        v = v.strip().lower()
        for c in cart:
            m = M.item(conn, c["item_id"])
            if v == c["item_id"] or (m and v and (v in m["name"].lower() or m["name"].lower() in v)):
                out.add(c["item_id"])
    return out


def do_cart(conn, addr, sess, sel, now) -> Reply:
    need_table(conn, addr, sess, now)
    old = {c["item_id"]: c for c in sess.get("cart") or []}
    qty: dict[str, int] = {}
    for k, v in sel.items():
        if k.startswith("qty_"):
            n = as_int(v, 0) or 0
            if n > 0:
                qty[k[4:]] = min(n, MAX_QTY)
    legacy = as_list(sel.get("picks"))  # older cards sent one multiselect per course
    for c in M.COURSES:
        legacy += as_list(sel.get("picks_" + c.lower()))
    for p in legacy:
        qty.setdefault(p, 1)
    cart = [{"item_id": m["id"], "qty": qty[m["id"]], "shared": bool(old.get(m["id"], {}).get("shared"))}
            for m in M.items(conn, now) if m["id"] in qty]
    if not cart:
        return menu_card(conn, addr, sess, now, notice="Pick at least one dish first.")
    if "shared" in sel:
        marked = pick_ids(conn, cart, sel["shared"])
        for c in cart:
            c["shared"] = c["item_id"] in marked
    sess["cart"] = cart
    return review_card(conn, addr, sess, now)


def review_card(conn, addr, sess, now) -> Reply:
    view = need_table(conn, addr, sess, now)
    cart = sess.get("cart") or []
    avoid = sess.get("avoid", [])
    lines, warn, total, n = [], [], 0, 0
    for c in cart:
        m = M.item(conn, c["item_id"])
        total += m["price_cents"] * c["qty"]
        n += c["qty"]
        lines.append(txt(f"{c['qty']} × {m['name']} · {money(m['price_cents'] * c['qty'])}" + (" (shared)" if c["shared"] else "")))
        if avoid and M.check(m, avoid)["verdict"] != "clear":
            warn.append(f"{m['name']}: {dish_note({**m, 'check': M.check(m, avoid)})}")
        if not m["available"]:
            warn.append(f"{m['name']} just sold out")
    group = len(view["party"]["members"]) > 1
    sess["expect"] = ["shared", "note"]
    sess["reviewing"] = True
    card = custom("Check your order", [
        *[badge(w, "danger") if len(w) <= 48 else txt("Check first: " + w, "emphasis") for w in warn],
        *lines,
        divider(),
        txt(f"Subtotal {money(total)}", "emphasis"),
        txt("Tax and tip are added on the bill.", "muted"),
        field("shared", "multiselect", "Sharing any of these with the whole table?",
              options=[(c["item_id"], M.item(conn, c["item_id"])["name"]) for c in cart],
              description="Shared dishes are divided between everyone when the bill is split by item.") if group else None,
        {**field("note", "text", "Note for the kitchen (optional)", placeholder="e.g. no onions, sesame allergy"), "multiline": True},
        row(button("Send to kitchen", "tf_order_confirm", primary=True),
            button("Change", "tf_order_edit", skip_validation=True)),
    ])
    text = f"Ready to send: {count(n, 'item')}, {money(total)} before tax and tip." + \
        (" Check first: " + "; ".join(warn) + "." if warn else "") + " Tap Send to kitchen, or reply: send."
    return Reply(text, "custom", card)


def do_order(conn, addr, sess, sel, now, fx) -> Reply:
    cart = sess.get("cart") or []
    if not cart:
        return simple("That order was already sent, so there is nothing new to send.", conn, addr, sess, now)
    if sel.get("shared") not in (None, ""):
        marked = pick_ids(conn, cart, sel["shared"])
        for c in cart:
            c["shared"] = c["item_id"] in marked
    note = re.sub(r"\s+", " ", str(sel.get("note") or "")).strip()[:140]
    try:
        res = O.place_order(conn, addr, cart, now)
    except FloorError as e:
        sess["cart"] = []
        return menu_card(conn, addr, sess, now, notice=str(e))
    sess["cart"] = []
    n = sum(l["qty"] for l in res["lines"])
    items = ", ".join(f"{l['qty']}x {l['name']}" for l in res["lines"])
    event = {"kind": "order", "table_id": res["table_id"], "message": f"{res['table_id']} ordered: {items}"}
    if note:  # orders have no note column, so the note travels to staff in the event message
        sess["notes"] = (sess.get("notes") or [])[-2:] + [note]
        event["message"] += f". Note from {view_name(conn, addr)}: {note}"
        if re.search(r"allerg|intoleran|celiac|coeliac|anaphyla", note.lower()):
            event["urgent"] = True
    fx.append(event)
    r = home(conn, addr, sess, now, notice=f"Sent to kitchen · {count(n, 'item')} · {money(res['total_cents'])}")
    r.text = (f"Sent to kitchen · {count(n, 'item')} · {money(res['total_cents'])}. " +
              ("The kitchen has your note. " if note else "") + "You can follow it under \"Your order\".")
    return r


def view_name(conn, addr) -> str:
    view = guest_view(conn, addr)
    return view["guest"]["name"] if view else "guest"


# ---------------------------------------------------------------------------
# call staff
# ---------------------------------------------------------------------------

def call_card(conn, addr, sess) -> Reply:
    sess["expect"] = ["note"]
    card = custom("What do you need?", [
        txt("One tap and your server gets it on their phone."),
        row(button("Water / refill", "tf_req", skip_validation=True, type="water"),
            button("Ready to order", "tf_req", skip_validation=True, type="order")),
        row(button("Cutlery / napkins", "tf_req", skip_validation=True, type="cutlery"),
            button("Bring the check", "tf_req", skip_validation=True, type="check")),
        divider(),
        {**field("note", "text", "Something else, or something wrong?", required=True,
                 placeholder="Tell us in a few words"), "multiline": True},
        row(button("Send", "tf_req", primary=True, type="note"), button("Back", "tf_home", skip_validation=True)),
    ])
    return Reply("What do you need? Reply with water, ready to order, cutlery or the check, or tell me what's wrong.",
                 "custom", card)


def do_request(conn, addr, sess, type_, note, now, fx) -> Reply:
    note = str(note or "").strip()
    if type_ == "note":  # the single Send button: a problem pages the manager too
        if not note:
            return call_card(conn, addr, sess)
        type_ = "problem" if PROBLEM_RE.search(note.lower()) else "other"
    r = O.raise_request(conn, addr, type_, note, now)
    label = O.REQUEST_TYPES.get(r["type"], "Request")
    what = PAGED_FOR.get(r["type"], "with your request")
    if r.get("duplicate"):
        msg = f"Your server is already on the way {what}." if r["status"] == "ack" else \
            f"That's already with the team: your server has been paged {what}."
        return simple(msg, conn, addr, sess, now)
    fx.append({"kind": "request", "table_id": r["table_id"], "req_id": r["id"], "urgent": r["type"] in O.URGENT,
               "message": f"{r['table_id']}: {label}" + (f" - {r['note']}" if r["note"] else "")})
    extra = " A manager has been alerted too." if r["type"] == "problem" else ""
    return simple(f"Got it. Your server has been paged {what}.{extra}", conn, addr, sess, now)


# ---------------------------------------------------------------------------
# bill and split
# ---------------------------------------------------------------------------

def bill_card(conn, addr, sess, now, notice: str | None = None, resplit: bool = False) -> Reply:
    view = need_table(conn, addr, sess, now)
    pid, me = view["party"]["id"], view["guest"]["id"]
    share = B.my_share(conn, addr)
    if share and resplit:
        st = B.bill_status(conn, pid)
        if any(p["status"] == "paid" and p["amount_cents"] for p in st["payments"]):
            resplit = False  # someone has paid: the split is fixed
        else:
            notice = notice or "Choose a new split. Nothing has been paid yet."
    if share and not resplit:
        return share_card(conn, addr, sess, share, now)
    tot = B.totals(conn, pid)
    if tot["subtotal"] == 0:
        return simple("There is nothing on your bill yet.", conn, addr, sess, now)
    sess["expect"] = ["mode", "tip", "tip_custom"]
    by: dict[str, list] = {}
    for it in tot["items"]:
        owner = "Shared by the table" if it["shared"] else who({"id": it["guest_id"], "name": it["guest_name"]}, me)
        by.setdefault(owner, []).append(f"{it['qty']} × {it['name']} · {money(it['price_cents'] * it['qty'])}")
    n = len(view["party"]["members"])
    solo = n == 1
    text = (f"{notice} " if notice else "") + (
        f"Your bill is {money(tot['subtotal'])} plus {money(tot['tax'])} tax. Choose a tip to see your total "
        "(or reply, for example: bill with 18% tip)." if solo else
        f"The bill for your table is {money(tot['subtotal'])} plus {money(tot['tax'])} tax. "
        "Choose how to split it and the tip (or reply, for example: split evenly, 18% tip).")
    card = custom(f"Bill · Table {view['table']['id']}", [
        badge(notice, "warning") if notice else None,
        *[col(heading(owner, 3), *[txt(x) for x in v]) for owner, v in by.items() if not (solo and owner == "You")],
        *[txt(x) for x in (by.get("You", []) if solo else [])],
        divider(),
        row(badge(f"Subtotal {money(tot['subtotal'])}", "info"), badge(f"Tax {money(tot['tax'])}", "info")),
        None if solo else field(
            "mode", "select", "How do you want to split?", required=True, default="by_item",
            options=[("by_item", "Each pays for what they ordered (shared dishes divided)"),
                     ("even", f"Split evenly between {n}"), ("custom", "Custom percentages")]),
        txt("Tip", "emphasis"),
        choice_grid("tip", [(t, f"{t}%" if t else "No tip") for t in TIPS] + [("custom", "Custom")]),
        number_field("tip_custom", "Custom tip (%, up to 30)", minimum=0, maximum=30, placeholder="Only if you picked Custom"),
        row(button("See my total" if solo else "Split the bill", "tf_bill_open", primary=True),
            button("Back", "tf_home", skip_validation=True)),
        None if solo else txt("Everyone who joined with the table code gets their own share to pay.", "muted"),
    ])
    return Reply(text, "custom", card)


def read_tip(sel) -> float | None:
    """The tip percentage from the quick choices or the custom box; None when nothing usable was chosen."""
    raw = str(next(iter(as_list(sel.get("tip"))), "")).replace("%", "").strip().lower()
    if raw in ("", "custom"):
        v = as_int(sel.get("tip_custom"))
    elif raw in ("no tip", "none"):
        v = 0
    else:
        v = as_int(raw)
    return float(v) if v is not None and 0 <= v <= 100 else None


def do_bill_open(conn, addr, sess, sel, now, fx) -> Reply:
    view = need_table(conn, addr, sess, now)
    members, me = view["party"]["members"], view["guest"]["id"]
    mode = str(sel.get("mode") or "even")
    if mode not in B.MODES:
        mode = "by_item" if "item" in mode or "order" in mode else "custom" if "custom" in mode else "even"
    if len(members) == 1:
        mode = "even"
    tip = read_tip(sel)
    if tip is None:
        return bill_card(conn, addr, sess, now, notice="Please choose a tip first. No tip is fine.")
    if mode == "custom":
        sess["tip"] = tip
        sess["expect"] = [m["id"] for m in members]
        defaults = B.allocate(100, [1.0] * len(members))  # 34/33/33, so the defaults add up to 100
        card = custom("Custom split", [
            txt("Enter each person's percentage. They must add up to 100."),
            *[field(m["id"], "number", f"{who(m, me)} (%)", required=True, default=str(defaults[i]))
              for i, m in enumerate(members)],
            row(button("Apply", "tf_bill_custom", primary=True), button("Back", "tf_bill", skip_validation=True)),
        ])
        return Reply("Enter a percentage for each person. They must add up to 100.", "custom", card)
    B.open_bill(conn, addr, mode, tip, now=now)
    fx.append({"kind": "check", "table_id": view["table"]["id"], "message": f"{view['table']['id']} opened the bill ({B.MODES[mode].lower()})"})
    return share_card(conn, addr, sess, B.my_share(conn, addr), now, fresh=True)


def do_bill_custom(conn, addr, sess, sel, now, fx) -> Reply:
    view = need_table(conn, addr, sess, now)
    def pct(v) -> float:
        try:
            return float(str(v).strip().rstrip("%"))
        except (TypeError, ValueError):
            return 0.0
    custom_pct = {m["id"]: pct(sel.get(m["id"])) for m in view["party"]["members"]}
    try:
        B.open_bill(conn, addr, "custom", float(sess.get("tip", 18)), custom_pct, now)
    except FloorError as e:
        r = do_bill_open(conn, addr, sess, {"mode": "custom", "tip": sess.get("tip", 18)}, now, fx)
        r.text = str(e) + " " + r.text
        return r
    fx.append({"kind": "check", "table_id": view["table"]["id"], "message": f"{view['table']['id']} opened the bill (custom split)"})
    return share_card(conn, addr, sess, B.my_share(conn, addr), now, fresh=True)


def chosen_by(conn, party_id: str, payments: list[dict], me: str, shares: list[dict] | None = None) -> str | None:
    """Who fixed the split and tip ('you' or a name), from the event log."""
    e = D.one(conn, "SELECT actor FROM events WHERE type='bill_opened' AND entity=? ORDER BY id DESC LIMIT 1", party_id)
    opener = next((s["guest_id"] for s in shares or [] if s.get("opener")), e["actor"] if e else None)
    p = next((p for p in payments if p["guest_id"] == opener), None)
    return ("you" if p["guest_id"] == me else p["name"]) if p and (p["guest_id"] == me or p["name"]) else None


def share_card(conn, addr, sess, share, now, fresh=False) -> Reply:
    view = guest_view(conn, addr)
    me = view["guest"]["id"]
    st = B.bill_status(conn, view["party"]["id"])
    s = share["share"] or {}
    pays = sorted(st["payments"], key=lambda p: p["guest_id"] != me)  # the diner's own row first
    left = sum(1 for p in pays if p["status"] != "paid")
    amount = money(share["amount_cents"])
    if share["status"] == "paid":
        return paid_card(conn, share["amount_cents"], pays, me, left)
    split = B.MODES.get(st["mode"], st["mode"])
    by = chosen_by(conn, view["party"]["id"], pays, me, st.get("shares"))
    rows_ = [
        {"label": "Your food and drink", "value": money(s.get("subtotal", 0))},
        {"label": "Tax", "value": money(s.get("tax", 0))},
        {"label": f"Tip ({st['tip_pct']:g}%)", "value": money(s.get("tip", 0))},
        {"label": "Your total", "value": amount},
    ]
    if len(pays) > 1:
        rows_.append({"label": "Table total", "value": money(st["total"])})
        rows_ += [{"label": who(p, me), "value": f"{money(p['amount_cents'])} · {pay_mark(p)[0]}"} for p in pays]
        rows_.append({"label": f"Split and tip chosen by {by}" if by else "Split and tip",
                      "value": f"{split} · {st['tip_pct']:g}% tip"})
        text = f"Table total {money(st['total'])}, and your share is {amount}. Tap Pay, or reply: pay."
    else:
        text = f"Your total is {amount}, tax and {st['tip_pct']:g}% tip included. Tap Pay, or reply: pay."
    card = {"title": "Your share of the bill" if len(pays) > 1 else "Your bill", "summary_rows": rows_,
            "approve_cta": {"label": f"Pay {amount}", "selection": {"action": "tf_pay"}, "primary": True},
            "reject_cta": {"label": "Back", "selection": {"action": "tf_home"}}}
    over = B.contested(conn, view["party"]["id"])
    if over:
        # a custom split that charges someone more than an even share waits for them to accept it
        names = ", ".join(who(next((p for p in pays if p["guest_id"] == o["guest_id"]), o), me) for o in over)
        if any(o["guest_id"] == me for o in over):
            text = (f"This custom split charges you {amount}, more than an even share. "
                    "Pay to accept it, or choose a different split.")
            card["reject_cta"] = {"label": "Change split", "selection": {"action": "tf_bill_change"}}
        else:
            text = (f"Your share is {amount}. This custom split charges {names} more than an even share, "
                    f"so {names} must accept it by paying first. Anyone can choose a different split.")
            card["approve_cta"] = {"label": "Change split", "selection": {"action": "tf_bill_change"}, "primary": True}
    return Reply(text, "review", card)


def pay_mark(p: dict) -> tuple[str, str]:
    """(label, badge variant) for one person's payment. A $0.00 share is settled without paying."""
    if p["status"] != "paid":
        return "Due", "warning"
    return ("Paid", "success") if p["amount_cents"] else ("Nothing to pay", "info")


def paid_card(conn, cents: int, pays: list[dict], me: str, left: int) -> Reply:
    """After this diner has paid: their receipt line plus who at the table still owes."""
    amount = money(cents)
    people = [row(txt(f"{who(p, me)} · {money(p['amount_cents'])}"), badge(*pay_mark(p))) for p in pays]
    payers = sum(1 for p in pays if p["amount_cents"])
    if not cents:  # nothing of theirs on the bill
        waiting = f"{left} of {payers} still to pay" if left else "Everyone has paid"
        return Reply(f"There is nothing for you to pay on this bill. {waiting} at your table.", "custom",
                     custom("Nothing for you to pay", [
                         badge(waiting, "warning" if left else "success"), *people,
                         button("Back to table", "tf_home", primary=True)]))
    if left:
        status = f"{left} of {payers} still to pay"
        text = f"You've paid {amount}. {status[0].upper() + status[1:]} at your table, so the bill stays open until they do."
        card = custom(f"You've paid {amount}", [
            badge(status, "warning"), *people,
            txt("Nothing more for you to do. The table closes once everyone has paid.", "muted"),
            row(button("Back to table", "tf_home", primary=True), button("Refresh", "tf_bill")),
        ])
    else:
        text = f"You've paid {amount}, and everyone at your table has now paid. Thank you for dining at {restaurant(conn)}!"
        card = custom(f"You've paid {amount}", [
            badge("Everyone has paid", "success"), *people,
            txt(f"Thank you for dining at {restaurant(conn)}!"),
        ])
    return Reply(text, "custom", card)


def do_pay(conn, addr, sess, now, fx) -> Reply:
    view = need_table(conn, addr, sess, now)
    share = B.my_share(conn, addr)
    if not share:
        return bill_card(conn, addr, sess, now)
    if share["status"] == "paid":
        return share_card(conn, addr, sess, share, now)
    res = B.pay(conn, view["party"]["id"], view["guest"]["id"], "card (test mode)", "guest", now)
    tid = res["table_id"]
    if res["closed"]:
        fx.append({"kind": "table_paid", "table_id": tid, "urgent": False,
                   "message": f"{tid} is fully paid and needs clearing for the next party"})
        sess["cart"] = []
        paid = money(res["amount_cents"])
        text = (f"You've paid {paid} (test mode, no real charge). Everyone has paid, so the table is fully paid. "
                f"Thank you for dining at {restaurant(conn)}!")
        return Reply(text, "custom", custom(f"You've paid {paid}", [
            badge("Everyone has paid", "success"),
            txt(f"Thank you for dining at {restaurant(conn)}!"),
            txt("Test mode: no real charge was made.", "muted"),
        ]))
    fx.append({"kind": "payment", "table_id": tid, "message": f"{tid}: {view['guest']['name']} paid {money(res['amount_cents'])}, "
                                                               f"{res['remaining_payers']} share(s) still due"})
    return share_card(conn, addr, sess, B.my_share(conn, addr), now)
