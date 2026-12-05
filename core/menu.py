"""Menu register: availability and allergen answers.

Allergen answers are a deterministic lookup against what the restaurant
recorded. Nothing here is generated; missing data returns 'unknown'.
"""

from __future__ import annotations

import json
import math

from . import db as D
from .floor import FloorError

ALLERGENS = ["milk", "eggs", "fish", "shellfish", "tree nuts", "peanuts", "wheat", "soybeans", "sesame"]
DIETS = ["vegan", "vegetarian", "gluten-free", "halal", "high-protein"]
COURSES = ["Starters", "Salads", "Mains", "Desserts", "Drinks"]

# A guest who says "nuts" may mean tree nuts or peanuts, and the wrong guess can
# hurt someone, so the unqualified word always checks BOTH.
ANY_NUT = ["tree nuts", "peanuts"]
ALIASES: dict[str, str | list[str]] = {
    "dairy": "milk", "lactose": "milk", "cheese": "milk", "egg": "eggs",
    "nut": ANY_NUT, "nuts": ANY_NUT, "nut allergy": ANY_NUT, "nuts allergy": ANY_NUT, "nut allergies": ANY_NUT,
    "nut free": ANY_NUT, "nut-free": ANY_NUT, "nutfree": ANY_NUT, "nutty": ANY_NUT,
    "tree nut": "tree nuts", "treenut": "tree nuts", "treenuts": "tree nuts", "tree-nut": "tree nuts",
    "tree-nuts": "tree nuts", "almond": "tree nuts", "almonds": "tree nuts", "walnut": "tree nuts",
    "walnuts": "tree nuts", "cashew": "tree nuts", "cashews": "tree nuts", "pecan": "tree nuts",
    "pecans": "tree nuts", "pistachio": "tree nuts", "pistachios": "tree nuts", "hazelnut": "tree nuts",
    "hazelnuts": "tree nuts",
    "peanut": "peanuts", "pea nut": "peanuts", "pea nuts": "peanuts", "groundnut": "peanuts", "groundnuts": "peanuts",
    "gluten": "wheat", "soy": "soybeans", "soya": "soybeans", "shrimp": "shellfish", "prawn": "shellfish",
    "crab": "shellfish", "seafood": "shellfish", "crustacean": "shellfish",
}


def normalize_allergens(words) -> list[str]:
    """Guest words to entries of ALLERGENS, in the order given, without repeats.
    One word can stand for several allergens ("nuts" is tree nuts and peanuts)."""
    out = []
    for w in words or []:
        w = " ".join(str(w).strip().lower().split())
        hit = ALIASES.get(w, w)
        for a in ([hit] if isinstance(hit, str) else hit):
            if a in ALLERGENS and a not in out:
                out.append(a)
    return out


def _row(r: dict) -> dict:
    for k in ("ingredients", "allergens", "may_contain", "diets"):
        r[k] = json.loads(r[k]) if r[k] is not None else None
    return r


def restore_expired(conn, now: float | None = None) -> list[str]:
    """Items marked out 'for N hours' come back automatically."""
    now = now if now is not None else D.now()
    due = D.rows(conn, "SELECT id, name FROM menu_items WHERE available=0 AND out_until IS NOT NULL AND out_until<=?", now)
    if due:
        with D.tx(conn):
            for d in due:
                conn.execute("UPDATE menu_items SET available=1, out_reason=NULL, out_until=NULL WHERE id=?", (d["id"],))
                D.log(conn, "item_restored", d["id"], "system", ts=now, auto=True)
    return [d["name"] for d in due]


def items(conn, now: float | None = None) -> list[dict]:
    restore_expired(conn, now)
    order = {c: i for i, c in enumerate(COURSES)}
    out = [_row(r) for r in D.rows(conn, "SELECT * FROM menu_items")]
    return sorted(out, key=lambda m: (order.get(m["course"], 99), m["name"]))


def item(conn, item_id: str) -> dict | None:
    r = D.one(conn, "SELECT * FROM menu_items WHERE id=?", item_id)
    return _row(r) if r else None


def find(conn, text: str) -> dict | None:
    """Loose name match for free-text questions ('is the pad thai ok?')."""
    text = text.lower()
    best = None
    for m in items(conn):
        name = m["name"].lower()
        words = [w for w in name.replace("&", " ").split() if len(w) > 3]
        if name in text or m["id"] in text:
            return m
        hits = sum(1 for w in words if w in text)
        if hits and (best is None or hits > best[0]):
            best = (hits, m)
    return best[1] if best else None


def check(m: dict, avoid: list[str]) -> dict:
    """Is this dish safe for someone avoiding `avoid`?

    verdict: 'contains' | 'may_contain' | 'clear' | 'unknown'
    """
    if m["allergens"] is None or m["ingredients"] is None:
        return {"verdict": "unknown", "contains": [], "may_contain": []}
    contains = [a for a in avoid if a in m["allergens"]]
    maybe = [a for a in avoid if a in (m["may_contain"] or []) and a not in contains]
    verdict = "contains" if contains else "may_contain" if maybe else "clear"
    return {"verdict": verdict, "contains": contains, "may_contain": maybe}


def filtered(conn, avoid: list[str] | None = None, diets: list[str] | None = None, now: float | None = None) -> list[dict]:
    """Menu annotated for one guest's needs. Dishes are never hidden silently:
    each carries its verdict so the card can show why."""
    out = []
    for m in items(conn, now):
        m["check"] = check(m, avoid or [])
        m["diet_ok"] = all(d in (m["diets"] or []) for d in (diets or []))
        out.append(m)
    return out


def set_out(conn, item_id: str, actor: str, reason: str = "", hours: float | None = None, now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    if hours:
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            hours = float("nan")
        if not math.isfinite(hours) or hours < 0 or hours > 24 * 14:
            raise FloorError("How long it is out must be a number of hours (up to two weeks), or left empty.")
    with D.tx(conn):
        m = item(conn, item_id)
        if not m:
            raise FloorError("That menu item does not exist.")
        if not m["available"]:
            raise FloorError(f"{m['name']} is already marked out.")
        conn.execute("UPDATE menu_items SET available=0, out_reason=?, out_until=? WHERE id=?",
                     (reason, now + hours * 3600 if hours else None, item_id))
        D.log(conn, "item_out", item_id, actor, ts=now, name=m["name"], reason=reason, hours=hours)
    return item(conn, item_id)


def set_back(conn, item_id: str, actor: str, now: float | None = None) -> dict:
    now = now if now is not None else D.now()
    with D.tx(conn):
        m = item(conn, item_id)
        if not m:
            raise FloorError("That menu item does not exist.")
        conn.execute("UPDATE menu_items SET available=1, out_reason=NULL, out_until=NULL WHERE id=?", (item_id,))
        D.log(conn, "item_restored", item_id, actor, ts=now, name=m["name"])
    return item(conn, item_id)
