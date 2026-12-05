"""SQLite store: single source of truth for the restaurant.

Every mutation goes through `tx()` so the state change and its event-log row
commit together. Analytics are queries over these tables.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.getenv("TABLEFLOW_DB", str(ROOT / "tableflow.db"))
SEED_PATH = ROOT / "seed" / "restaurant.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS tables (
  id TEXT PRIMARY KEY, seats INTEGER NOT NULL, zone TEXT, row TEXT, col TEXT,
  status TEXT NOT NULL DEFAULT 'available', status_since REAL NOT NULL,
  party_id TEXT, server_id TEXT, join_code TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS staff (
  id TEXT PRIMARY KEY, name TEXT, role TEXT, pin TEXT, on_shift INTEGER DEFAULT 1,
  last_seated_at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS parties (
  id TEXT PRIMARY KEY, name TEXT, size INTEGER, status TEXT, needs TEXT,
  created_at REAL, quoted_lo INTEGER, quoted_hi INTEGER, table_id TEXT,
  assigned_at REAL, seated_at REAL, closed_at REAL, guest_addr TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS guests (
  id TEXT PRIMARY KEY, party_id TEXT, table_id TEXT, addr TEXT, name TEXT,
  joined_at REAL, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS menu_items (
  id TEXT PRIMARY KEY, name TEXT, course TEXT, price_cents INTEGER, description TEXT,
  ingredients TEXT, allergens TEXT, may_contain TEXT, diets TEXT,
  available INTEGER DEFAULT 1, out_reason TEXT, out_until REAL, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS order_items (
  id TEXT PRIMARY KEY, party_id TEXT, guest_id TEXT, item_id TEXT, name TEXT,
  price_cents INTEGER, qty INTEGER DEFAULT 1, shared INTEGER DEFAULT 0,
  status TEXT DEFAULT 'placed', created_at REAL
);
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, table_id TEXT, party_id TEXT, guest_id TEXT, type TEXT,
  note TEXT, status TEXT DEFAULT 'open', created_at REAL, ack_at REAL,
  resolved_at REAL, staff_id TEXT
);
CREATE TABLE IF NOT EXISTS bills (
  party_id TEXT PRIMARY KEY, mode TEXT, tip_pct REAL, shares TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS payments (
  id TEXT PRIMARY KEY, party_id TEXT, guest_id TEXT, amount_cents INTEGER,
  status TEXT, method TEXT, paid_at REAL
);
CREATE TABLE IF NOT EXISTS alerts (
  key TEXT PRIMARY KEY, ts REAL, kind TEXT, table_id TEXT, message TEXT,
  seen INTEGER DEFAULT 0, urgent INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
  agent TEXT, addr TEXT, data TEXT, updated_at REAL, PRIMARY KEY (agent, addr)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, type TEXT,
  entity TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_type ON events(type, ts);
CREATE INDEX IF NOT EXISTS ix_guests_addr ON guests(addr, active);
"""


def now() -> float:
    return time.time()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def new_code() -> str:
    """Short join code printed under each table QR. No 0/O/1/I to avoid misreads."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(5))


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if (path or DB_PATH) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    # databases created before alerts carried an urgency flag
    if "urgent" not in {r["name"] for r in conn.execute("PRAGMA table_info(alerts)")}:
        conn.execute("ALTER TABLE alerts ADD COLUMN urgent INTEGER DEFAULT 0")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """One atomic write transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def log(conn, type_: str, entity: str = "", actor: str = "system", ts: float | None = None, **payload):
    conn.execute(
        "INSERT INTO events (ts, actor, type, entity, payload) VALUES (?,?,?,?,?)",
        (ts if ts is not None else now(), actor, type_, entity, json.dumps(payload)),
    )


def rows(conn, sql: str, *args) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(conn, sql: str, *args) -> dict | None:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def get_meta(conn, key: str, default=None):
    r = one(conn, "SELECT v FROM meta WHERE k=?", key)
    return json.loads(r["v"]) if r else default


def set_meta(conn, key: str, value):
    conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?,?)", (key, json.dumps(value)))


# ---- per-sender session blobs (used by both chat agents) -------------------

def get_session(conn, agent: str, addr: str) -> dict:
    r = one(conn, "SELECT data FROM sessions WHERE agent=? AND addr=?", agent, addr)
    return json.loads(r["data"]) if r else {}


def set_session(conn, agent: str, addr: str, data: dict):
    conn.execute(
        "INSERT OR REPLACE INTO sessions (agent, addr, data, updated_at) VALUES (?,?,?,?)",
        (agent, addr, json.dumps(data), now()),
    )


# ---- seeding ---------------------------------------------------------------

def seed(conn, path: Path | str = SEED_PATH, ts: float | None = None, force: bool = False) -> bool:
    """Load the restaurant definition once. Returns True if it seeded."""
    if not force and one(conn, "SELECT 1 AS x FROM tables LIMIT 1"):
        return False
    data = json.loads(Path(path).read_text())
    ts = ts if ts is not None else now()
    with tx(conn):
        for t in ("tables", "staff", "menu_items"):
            conn.execute(f"DELETE FROM {t}")
        set_meta(conn, "restaurant", data["restaurant"])
        for t in data["tables"]:
            conn.execute(
                "INSERT INTO tables (id, seats, zone, row, col, status, status_since, join_code) "
                "VALUES (?,?,?,?,?, 'available', ?, ?)",
                (t["id"], t["seats"], t["zone"], t["row"], str(t["col"]), ts, t.get("join_code") or new_code()),
            )
        for s in data["staff"]:
            conn.execute(
                "INSERT INTO staff (id, name, role, pin, on_shift) VALUES (?,?,?,?,?)",
                (s["id"], s["name"], s["role"], s["pin"], int(s.get("on_shift", True))),
            )
        for m in data["menu"]:
            conn.execute(
                "INSERT INTO menu_items (id, name, course, price_cents, description, ingredients, "
                "allergens, may_contain, diets, available, reviewed_at) VALUES (?,?,?,?,?,?,?,?,?,1,?)",
                (
                    m["id"], m["name"], m["course"], m["price_cents"], m.get("description", ""),
                    json.dumps(m["ingredients"]) if m.get("ingredients") is not None else None,
                    json.dumps(m["allergens"]) if m.get("allergens") is not None else None,
                    json.dumps(m.get("may_contain", [])), json.dumps(m.get("diets", [])),
                    m.get("reviewed_at"),
                ),
            )
        log(conn, "seeded", data["restaurant"]["name"], ts=ts)
    return True
