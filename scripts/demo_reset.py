"""Put the LIVE floor into a known starting state for a recording or a judging session.

    uv run python scripts/demo_reset.py --yes                  # empty floor, every chat signed out
    uv run python scripts/demo_reset.py --yes --scene evening  # ... plus a staged dining room
    uv run python scripts/demo_reset.py --dry-run --scene evening   # show what it would do, change nothing

What it does, in this order:

1. Backs the database up to backups/tableflow-YYYYMMDD-HHMMSS.db with SQLite's
   backup API (one consistent file that already contains what is in -wal/-shm).
2. Takes the write lock (BEGIN IMMEDIATE). If it cannot, it stops: nothing is changed.
3. Closes every open party, frees every table with a fresh join code, clears
   alerts, bills and payments of the parties it closed, signs every guest and
   staff chat out, lifts a staff sign-in lockout, puts sold-out dishes back.
4. Optionally stages a scene (--scene evening), with realistic ages, through
   the same core functions the agents use, so the event log stays consistent.
5. Checks the floor invariants. Any failure rolls the WHOLE reset back.

The simulated history is never touched: no event, party, bill or payment that
was already closed is deleted or changed.

Steps 3-5 are one transaction. The core functions each open their own
transaction with core.db.tx(); while the reset runs, tx() is swapped for a
SAVEPOINT inside the single outer transaction, so the reset is all-or-nothing.

RAW SQL (state changed without a core function, because none exists):
  * DELETE FROM payments / bills WHERE party_id IN (parties closed by this reset)
  * DELETE FROM sessions                       (sign everyone out)
  * UPDATE guests SET active=0 WHERE active=1  (stray guests of closed parties)
  * UPDATE staff SET last_seated_at=0, on_shift=1 WHERE role='server'
                                               (least-loaded tie-break starts the same on every take)
  * repair only, when the database is already inconsistent:
      UPDATE tables SET party_id=NULL, server_id=NULL  (available table that still names a party)
      UPDATE parties SET status='left', closed_at=?    (open party that no table points to)
      UPDATE requests SET status='resolved', resolved_at=?  (open request of a party that is gone)
Everything else goes through core.floor, core.waitlist, core.orders, core.billing,
core.menu, core.notify and core.db (set_meta, log). floor._free_table is used to
rotate the join code of a table that was already free; it is private to core.floor.
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import os
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import analytics as A  # noqa: E402
from core import billing as B  # noqa: E402
from core import db as D  # noqa: E402
from core import floor as F  # noqa: E402
from core import menu as M  # noqa: E402
from core import notify as N  # noqa: E402
from core import orders as O  # noqa: E402
from core import waitlist as W  # noqa: E402

ACTOR = "demo_reset"
HOST = "s_leo"                     # actor recorded for staged seatings, when that staff id exists
LOGIN_GUARD_KEY = "staff_login_guard"   # agents/staff_logic.py LOGIN_GUARD_KEY
CAST_KEY = "demo_cast"             # scripts/demo_cast.py roster
OCCUPIED = ("held", "seated", "ordered", "served", "check_requested", "paid")
DEFAULT_GUEST_TABLE = "T5"

# --scene evening. Minutes before "now" for each step; None = the table never got that far.
# Thresholds (seed/restaurant.json): no order 5, check waiting 5, uncleared 4. The ages
# below start every clock UNDER its threshold, so nothing is flagged the moment the
# recording starts; T12's check and T7's cleaning become overdue about 3 minutes in,
# which is when Floor Watch pages. The three big tables are all taken, so the two
# waiting parties (6 and 5) really do have to wait.
EVENING = {
    "tables": [
        # table, party, size, phones, seated, ordered, served, check, paid
        ("T2", "Chen", 2, 2, 14, 11, None, None, None),          # seated and ordered
        ("T10", "Okafor", 5, 2, 9, 5, None, None, None),         # seated and ordered
        ("T11", "Haddad", 6, 3, 38, 33, 19, None, None),         # eating
        ("T12", "Morales", 7, 2, 58, 52, 40, 2, None),           # waiting for the check
        ("T7", "Brooks", 3, 1, 55, 50, 38, 8, 1.5),              # paid and gone: needs cleaning
    ],
    "waitlist": [("Nguyen", 6, 12), ("Patel", 5, 4)],            # name, size, minutes waiting
}
SCENES = {"evening": EVENING}
FIRST_NAMES = ["Ava", "Ben", "Cleo", "Dan", "Eve", "Finn", "Gia", "Hugo"]


class Busy(Exception):
    """The database write lock could not be taken."""


class ResetError(Exception):
    """The reset could not be completed; everything was rolled back."""


class _DryRun(Exception):
    pass


# ---------------------------------------------------------------------------
# plumbing: paths, backup, one outer transaction
# ---------------------------------------------------------------------------

def live_db_path() -> str:
    """The database the agents use: TABLEFLOW_DB from the environment or .env, else core.db's default.
    Only that one variable is read from .env."""
    path = os.getenv("TABLEFLOW_DB")
    if not path:
        try:
            from dotenv import dotenv_values
            path = (dotenv_values(ROOT / ".env").get("TABLEFLOW_DB") or "").strip()
        except Exception:
            path = ""
    return path or D.DB_PATH


def same_file(a: str, b: str) -> bool:
    return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()


def backup(db_path: str, backups_dir: Path | str, now: float | None = None) -> Path:
    """Copy the database with SQLite's online backup API. The copy is one file that
    includes whatever is still in the -wal file; it is checked before returning."""
    backups_dir = Path(backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.fromtimestamp(now if now is not None else D.now()).strftime("%Y%m%d-%H%M%S")
    dest = backups_dir / f"tableflow-{stamp}.db"
    n = 1
    while dest.exists():
        n += 1
        dest = backups_dir / f"tableflow-{stamp}-{n}.db"
    src = sqlite3.connect(db_path, timeout=10)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        want = src.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        got = dst.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if ok != "ok" or got < want:  # the live file may gain rows while we copy, never lose them
        raise ResetError(f"The backup at {dest} did not verify (integrity: {ok}, events {got} of {want}). Nothing was changed.")
    return dest


@contextmanager
def atomic(conn: sqlite3.Connection, lock_wait_s: float = 3.0):
    """One write transaction around many core calls.

    core functions call D.tx(), which issues BEGIN IMMEDIATE and would fail inside
    a transaction. For the duration, D.tx is replaced by a SAVEPOINT on this
    connection, so each core call keeps its own rollback-on-error behaviour and
    the whole block commits or rolls back as one."""
    conn.execute(f"PRAGMA busy_timeout={int(lock_wait_s * 1000)}")
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        raise Busy(str(e)) from e
    real_tx, counter = D.tx, itertools.count()

    @contextmanager
    def nested(c):
        if c is not conn:
            with real_tx(c):
                yield c
            return
        name = f"demo_reset_{next(counter)}"
        c.execute(f"SAVEPOINT {name}")
        try:
            yield c
        except BaseException:
            c.execute(f"ROLLBACK TO {name}")
            c.execute(f"RELEASE {name}")
            raise
        c.execute(f"RELEASE {name}")

    D.tx = nested
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        D.tx = real_tx


def today_start(conn, now: float) -> float:
    """Midnight today on the restaurant's clock (what scripts/simulate_night.py calls 'today')."""
    return A.local(now, conn).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def fake_address(label: str) -> str:
    """A well-formed agent address nobody owns, the same on every run."""
    try:
        from uagents_core.identity import Identity
        return Identity.from_seed(f"tableflow-demo:{label}", 0).address
    except Exception:
        return "agent1qdemo" + "".join(ch for ch in label.lower() if ch.isalnum())


# ---------------------------------------------------------------------------
# invariants (also used by the tests)
# ---------------------------------------------------------------------------

def invariant_problems(conn) -> list[str]:
    """Everything that makes the floor impossible. Empty list = consistent."""
    out = []
    tables = D.rows(conn, "SELECT * FROM tables")
    codes = [t["join_code"] for t in tables]
    for t in tables:
        if t["status"] not in F.STATES:
            out.append(f"{t['id']} has unknown status {t['status']!r}")
        if t["status"] == "available" and (t["party_id"] or t["server_id"]):
            out.append(f"{t['id']} is available but still names a party or server")
        if t["status"] in OCCUPIED:
            p = D.one(conn, "SELECT status, table_id FROM parties WHERE id=?", t["party_id"]) if t["party_id"] else None
            if not p:
                out.append(f"{t['id']} is {t['status']} but has no party")
            elif p["status"] not in ("assigned", "seated") or p["table_id"] != t["id"]:
                out.append(f"{t['id']} is {t['status']} but its party is {p['status']} at {p['table_id']}")
        if not t["join_code"]:
            out.append(f"{t['id']} has no join code")
    if len(set(codes)) != len(codes):
        out.append("two tables share a join code")
    seen: dict[str, str] = {}
    for t in tables:
        if t["party_id"] and t["status"] != "available":
            if t["party_id"] in seen:
                out.append(f"{seen[t['party_id']]} and {t['id']} name the same party")
            seen[t["party_id"]] = t["id"]
    for p in D.rows(conn, "SELECT id, name, status, table_id FROM parties WHERE status IN ('assigned','seated')"):
        t = D.one(conn, "SELECT status, party_id FROM tables WHERE id=?", p["table_id"]) if p["table_id"] else None
        if not t or t["party_id"] != p["id"] or t["status"] not in OCCUPIED:
            out.append(f"party {p['name']} ({p['id']}) is {p['status']} but no table holds it")
    return out


# ---------------------------------------------------------------------------
# the reset
# ---------------------------------------------------------------------------

def _rotate_code(conn, table_id: str):
    for _ in range(5):  # a 5-character code colliding with another table is a 1-in-millions event
        try:
            with D.tx(conn):
                F._free_table(conn, table_id)
            return
        except sqlite3.IntegrityError:
            continue
    raise ResetError(f"Could not give {table_id} a fresh join code.")


def reset_floor(conn, now: float | None = None) -> dict:
    """Empty the floor. Call inside atomic(). Returns what was done."""
    now = now if now is not None else D.now()
    rep = {"closed": [], "released": [], "cleaned": [], "repairs": [], "restored": [], "waitlist_closed": []}
    closed_parties: list[str] = []

    for t in D.rows(conn, "SELECT * FROM tables ORDER BY CAST(SUBSTR(id, 2) AS INTEGER), id"):
        tid, st, pid = t["id"], t["status"], t["party_id"]
        party = D.one(conn, "SELECT name, size, status FROM parties WHERE id=?", pid) if pid else None
        who = f"{party['name']} ({party['size']})" if party else "nobody"
        if st == "available":
            if pid or t["server_id"]:  # impossible state: repair it
                conn.execute("UPDATE tables SET party_id=NULL, server_id=NULL WHERE id=?", (tid,))
                rep["repairs"].append(f"{tid} was available but still named party {pid}")
            _rotate_code(conn, tid)
            continue
        if st == "held":
            F.release_hold(conn, tid, ACTOR, now)  # frees the table, rotates the code, closes the party
            rep["released"].append(f"{tid} (held for {who})")
            if pid:
                closed_parties.append(pid)
            continue
        was_open = bool(party and party["status"] not in ("done", "left"))
        with D.tx(conn):
            F.close_party(conn, tid, ACTOR, now, reason="demo_reset")  # -> dirty, party left, requests resolved
        F.clean_table(conn, tid, ACTOR, now)                           # -> available, fresh code, table alerts gone
        if was_open:
            closed_parties.append(pid)
            rep["closed"].append(f"{tid} {st.replace('_', ' ')}: {who}")
        else:
            rep["cleaned"].append(tid)

    for p in W.waiting(conn):
        W.leave(conn, p["id"], ACTOR, now)
        closed_parties.append(p["id"])
        rep["waitlist_closed"].append(f"{p['name']} ({p['size']})")

    # open parties that no table points to (only possible if the database was already inconsistent)
    for p in D.rows(conn, "SELECT id, name FROM parties WHERE status IN ('waiting','assigned','seated')"):
        conn.execute("UPDATE parties SET status='left', closed_at=? WHERE id=?", (now, p["id"]))
        closed_parties.append(p["id"])
        rep["repairs"].append(f"party {p['name']} ({p['id']}) was open with no table")

    for chunk in (closed_parties[i:i + 400] for i in range(0, len(closed_parties), 400)):
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM payments WHERE party_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM bills WHERE party_id IN ({marks})", chunk)

    stray = conn.execute("UPDATE requests SET status='resolved', resolved_at=? WHERE status!='resolved'", (now,)).rowcount
    if stray:
        rep["repairs"].append(f"{stray} open request(s) of parties that were already gone")
    conn.execute("UPDATE guests SET active=0 WHERE active=1")

    rep["alerts"] = D.one(conn, "SELECT COUNT(*) AS c FROM alerts")["c"]
    N.clear(conn, "")  # every banner alert; the 'alert' events in the log stay
    rep["sessions"] = D.one(conn, "SELECT COUNT(*) AS c FROM sessions")["c"]
    conn.execute("DELETE FROM sessions")
    D.set_meta(conn, LOGIN_GUARD_KEY, {})  # a judge's wrong PINs must not lock the next sign-in
    D.set_meta(conn, CAST_KEY, {})

    for m in D.rows(conn, "SELECT id, name FROM menu_items WHERE available=0"):
        M.set_back(conn, m["id"], ACTOR, now)
        rep["restored"].append(m["name"])
    conn.execute("UPDATE staff SET last_seated_at=0, on_shift=1 WHERE role='server'")

    rep["parties_closed"] = len(closed_parties)
    D.log(conn, "demo_reset", "", ACTOR, ts=now, parties_closed=len(closed_parties), sessions=rep["sessions"])
    return rep


# ---------------------------------------------------------------------------
# scenes
# ---------------------------------------------------------------------------

def _cart(conn, i: int, with_starter: bool) -> list[dict]:
    """A main and a drink for the i-th guest, from whatever the menu holds; the first guest adds a shared starter."""
    by_course: dict[str, list[dict]] = {}
    for m in M.items(conn):
        if m["available"]:
            by_course.setdefault(m["course"], []).append(m)
    pick = lambda course: by_course[course][i % len(by_course[course])] if by_course.get(course) else None  # noqa: E731
    cart = [{"item_id": m["id"], "qty": 1, "shared": False} for m in (pick("Mains"), pick("Drinks")) if m]
    if with_starter and pick("Starters"):
        cart.append({"item_id": pick("Starters")["id"], "qty": 1, "shared": True})
    if not cart:  # a menu without those course names: any dish will do
        anything = next((m for ms in by_course.values() for m in ms), None)
        if not anything:
            raise ResetError("The menu has no available dish to stage an order with.")
        cart = [{"item_id": anything["id"], "qty": 1, "shared": False}]
    return cart


def stage_scene(conn, scene: str, now: float | None = None, guest_table: str = DEFAULT_GUEST_TABLE) -> list[str]:
    """Build a scene on an empty floor through core functions. Call inside atomic()."""
    if scene not in SCENES:
        raise ResetError(f"Unknown scene {scene!r}. Scenes: {', '.join(SCENES)}.")
    spec = SCENES[scene]
    now = now if now is not None else D.now()
    # never write an event dated before today: the history must stay exactly as it was
    max_back = max(0.0, now - today_start(conn, now) - 60)
    at = lambda minutes: now - min(minutes * 60.0, max_back)  # noqa: E731
    host = HOST if D.one(conn, "SELECT 1 AS x FROM staff WHERE id=?", HOST) else "host"
    lines = []

    for tid, name, size, phones, seated, ordered, served, check, paid in spec["tables"]:
        if tid == guest_table:
            raise ResetError(f"{tid} is part of the '{scene}' scene, so it cannot be the live guest's table.")
        pid = W.join(conn, name, size, "host", now=at(seated))["party_id"]  # same two calls as the console's walk-in
        t = F.assign_table(conn, pid, tid, host, at(seated))
        server = t["server_id"] or host
        addrs = [fake_address(f"scene:{scene}:{tid}:{k}") for k in range(max(1, min(phones, size)))]
        for k, addr in enumerate(addrs):
            F.join_by_code(conn, t["join_code"], addr, FIRST_NAMES[k % len(FIRST_NAMES)], at(seated - 0.5))
        state = "seated"
        if ordered is not None:
            for k, addr in enumerate(addrs):
                O.place_order(conn, addr, _cart(conn, k, with_starter=k == 0), at(ordered))
            state = "ordered"
        if served is not None:
            F.mark(conn, tid, "served", server, at(served))
            state = "eating"
        if check is not None:
            B.open_bill(conn, addrs[0], "even", 18.0, now=at(check))
            state = "waiting for the check"
        if paid is not None:
            for g in D.rows(conn, "SELECT id FROM guests WHERE party_id=? AND active=1 ORDER BY joined_at", pid):
                B.pay(conn, pid, g["id"], "card (test mode)", "guest", at(paid))
            state = "paid and gone, needs cleaning"
        mins = next(m for m in (paid, check, served, ordered, seated) if m is not None)
        lines.append(f"{tid}: {name}, party of {size}: {state} ({mins:g} min in that state)")

    for name, size, waited in spec["waitlist"]:
        r = W.join(conn, name, size, "host", now=at(waited))
        q = r["quote"]
        lines.append(f"waitlist: {name}, party of {size}, waiting {waited:g} min, quoted {q['lo']}-{q['hi']} min")
    D.log(conn, "demo_scene", scene, ACTOR, ts=now, guest_table=guest_table)
    return lines


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def run(db_path: str, scene: str | None = None, guest_table: str = DEFAULT_GUEST_TABLE,
        backups_dir: Path | str | None = None, now: float | None = None, dry_run: bool = False,
        do_backup: bool = True, lock_wait_s: float = 3.0) -> dict:
    """Back up, reset, stage, verify. Returns a report; raises Busy or ResetError with nothing changed."""
    if not Path(db_path).is_file():
        raise ResetError(f"No database at {db_path}. Start the agents once (uv run python run.py) or run "
                         "scripts/simulate_night.py first.")
    if scene and scene not in SCENES:
        raise ResetError(f"Unknown scene {scene!r}. Scenes: {', '.join(SCENES)}.")
    now = now if now is not None else D.now()
    rep: dict = {"db": str(db_path), "dry_run": dry_run, "backup": None, "scene": scene, "scene_lines": []}
    if do_backup and not dry_run:
        rep["backup"] = str(backup(db_path, backups_dir or ROOT / "backups", now))
    try:
        conn = D.connect(str(db_path))
    except sqlite3.OperationalError as e:
        raise Busy(str(e)) from e
    try:
        if not D.one(conn, "SELECT 1 AS x FROM tables LIMIT 1"):
            raise ResetError("The database has no tables yet. Start the agents once so it is seeded.")
        start = today_start(conn, now)
        before = D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE ts<?", start)["c"]
        try:
            with atomic(conn, lock_wait_s):
                if not D.one(conn, "SELECT 1 AS x FROM tables WHERE id=?", guest_table):
                    raise ResetError(f"There is no table {guest_table}.")
                rep.update(reset_floor(conn, now))
                if scene:
                    rep["scene_lines"] = stage_scene(conn, scene, now, guest_table)
                problems = invariant_problems(conn)
                gt = F.table(conn, guest_table)
                if gt["status"] != "available":
                    problems.append(f"{guest_table} is {gt['status']}, not free for the live guest")
                after = D.one(conn, "SELECT COUNT(*) AS c FROM events WHERE ts<?", start)["c"]
                if after != before:
                    problems.append(f"history changed: {before} events before today, now {after}")
                if problems:
                    raise ResetError("The reset did not leave a consistent floor and was rolled back: " + "; ".join(problems))
                rep["guest_table"] = guest_table
                rep["guest_code"] = gt["join_code"]
                rep["guest_seats"] = gt["seats"]
                rep["offer"] = [t["id"] for t in F.rank_tables(conn, min(4, gt["seats"]))]
                rep["floor"] = {r["status"]: r["c"] for r in D.rows(conn, "SELECT status, COUNT(*) AS c FROM tables GROUP BY status")}
                rep["waiting"] = len(W.waiting(conn))
                rep["history_events"] = before
                if dry_run:
                    raise _DryRun()
        except _DryRun:
            pass
    finally:
        conn.close()
    return rep


def describe(rep: dict) -> str:
    head = "DRY RUN: nothing was changed. This is what the reset would do." if rep["dry_run"] else "Demo reset done."
    out = [head, f"Database: {rep['db']}"]
    if rep["backup"]:
        out.append(f"Backup:   {rep['backup']}")
    listing = lambda xs: ", ".join(xs) if xs else "none"  # noqa: E731
    out += [
        f"Open parties closed: {rep['parties_closed']}",
        f"  at tables:          {listing(rep['closed'])}",
        f"  holds released:     {listing(rep['released'])}",
        f"  waitlist:           {listing(rep['waitlist_closed'])}",
        f"Dirty tables cleaned: {listing(rep['cleaned'])}",
        f"Banner alerts cleared: {rep['alerts']}",
        f"Chat sessions cleared: {rep['sessions']} (every guest chat starts clean; staff must sign in again; sign-in lockout lifted)",
        f"Dishes put back on the menu: {listing(rep['restored'])}",
        "Every table has a fresh join code.",
    ]
    if rep["repairs"]:
        out.append("Repairs to states that were already inconsistent: " + "; ".join(rep["repairs"]))
    if rep["scene"]:
        out.append(f"Scene '{rep['scene']}':")
        out += [f"  {line}" for line in rep["scene_lines"]]
    floor = ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in sorted(rep["floor"].items()))
    out += [
        f"Floor now: {floor}; {rep['waiting']} waiting.",
        f"History untouched: {rep['history_events']} events dated before today, same as before the reset.",
        "",
    ]
    if rep["dry_run"]:
        out.append(f"Live guest table would be {rep['guest_table']} (seats {rep['guest_seats']}); its join code is set by the real run.")
    else:
        out += [
            f"LIVE GUEST TABLE: {rep['guest_table']} (seats {rep['guest_seats']})   JOIN CODE: {rep['guest_code']}",
            f"  Guest chat:  join {rep['guest_code']}",
            f"  Staff chat:  'seat Rivera {min(4, rep['guest_seats'])}' offers {', '.join(rep['offer']) or 'no table'} in that order.",
            "  The code stays valid until that table is cleaned. The printed QR cards in qr/ are now stale:",
            "  re-run 'uv run python scripts/make_qr.py' (or pass --qr) if a QR card will be on camera.",
            "",
            "Agents: no restart is needed for this reset. They keep no floor state in memory and read the database",
            "on every message, so the new state shows on the next card. Restart them only if you edited .env or code.",
            "Floor Watch pages again from the new state within 30 seconds.",
        ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reset the live TableFlow floor for a recording, keeping the history.")
    ap.add_argument("--yes", action="store_true", help="required to change the real database")
    ap.add_argument("--scene", choices=sorted(SCENES), help="stage a dining room after the reset")
    ap.add_argument("--guest-table", default=DEFAULT_GUEST_TABLE, help="table left free for the live guest (default T5)")
    ap.add_argument("--db", help="database file (default: the one the agents use)")
    ap.add_argument("--backups", help="backup directory (default: ./backups)")
    ap.add_argument("--dry-run", action="store_true", help="do everything, report, then roll back; no backup is written")
    ap.add_argument("--qr", action="store_true", help="re-create the QR cards in qr/ afterwards (scripts/make_qr.py)")
    args = ap.parse_args(argv)

    live = live_db_path()
    path = args.db or live
    is_live = same_file(path, live)
    if is_live and not (args.yes or args.dry_run):
        print(f"This would reset the live database at {path}.\nRe-run with --yes to do it, or with --dry-run to see what it would change.")
        return 2
    try:
        rep = run(path, scene=args.scene, guest_table=args.guest_table.upper(), backups_dir=args.backups, dry_run=args.dry_run)
    except Busy as e:
        print(f"REFUSED: could not get the database write lock ({e}). Nothing was changed.\n"
              "Something is writing to it right now. Wait a few seconds and try again; if it keeps happening, "
              "stop the agents (Ctrl-C in the run.py terminal), reset, and start them again.")
        return 3
    except (ResetError, F.FloorError, sqlite3.Error) as e:
        print(f"FAILED, and everything was rolled back: {e}")
        return 1
    print(describe(rep))
    if args.qr and not args.dry_run:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_qr.py")], cwd=ROOT,
                           env={**os.environ, "TABLEFLOW_DB": str(Path(path).resolve())})
        if r.returncode != 0:
            print("make_qr.py failed; the QR cards are still stale.")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
