"""Staff paging. Every page is stored as an alert (shown as a banner on the next
Staff Console card) and, if NTFY_TOPIC is set, pushed to staff phones via ntfy.sh."""

from __future__ import annotations

import os
import threading

import requests

from . import db as D

NTFY_URL = os.getenv("NTFY_URL", "https://ntfy.sh")
NTFY_TIMEOUT_S = 3
sent: list[dict] = []  # in-process record, used by tests and the simulator


def _post(url: str, data: bytes, headers: dict):
    try:
        requests.post(url, data=data, timeout=NTFY_TIMEOUT_S, headers=headers)
    except Exception:
        pass  # paging must never break the chat flow; the banner still shows it


def _push(topic: str, message: str, title: str, urgent: bool):
    """Send to ntfy on a daemon thread so the (async) chat handler never waits on the network."""
    try:
        # HTTP header values must be latin-1; a stray emoji in a title must not lose the page
        title = str(title).encode("latin-1", "replace").decode("latin-1")
        threading.Thread(
            target=_post, daemon=True, name="ntfy-push",
            args=(f"{NTFY_URL}/{topic}", str(message).encode("utf-8"),
                  {"Title": title, "Priority": "urgent" if urgent else "default",
                   "Tags": "rotating_light" if urgent else "bell"})).start()
    except Exception:
        pass


TIMER_KIND = "timer"  # a Floor Watch timer breach; every other kind is a plain notification


def page(conn, key: str, kind: str, message: str, table_id: str | None = None, title: str = "TableFlow",
         urgent: bool = False, now: float | None = None, *, actor: str | None = None) -> bool:
    """Returns True if this is a new alert (same key is only raised once).

    The logged event carries `kind`: 'timer' is a timer breach raised by Floor
    Watch, anything else (order, check, request, item_out...) is a notification.
    Analytics count the two separately."""
    now = now if now is not None else D.now()
    cur = conn.execute("INSERT OR IGNORE INTO alerts (key, ts, kind, table_id, message, urgent) VALUES (?,?,?,?,?,?)",
                       (key, now, kind, table_id, message, int(bool(urgent))))
    if cur.rowcount != 1:
        return False
    if actor is None:
        actor = "floor_watch" if kind == TIMER_KIND else "notify"
    D.log(conn, "alert", table_id or "", actor, ts=now, kind=kind, table_id=table_id, message=message,
          urgent=bool(urgent), timer=kind == TIMER_KIND)
    sent.append({"key": key, "kind": kind, "message": message, "urgent": urgent})
    topic = os.getenv("NTFY_TOPIC")
    if topic:
        _push(topic, message, title, urgent)
    return True


def unseen(conn, mark: bool = True, limit: int = 6) -> list[dict]:
    """Up to `limit` unseen alerts, urgent ones first, then newest. Only the
    alerts returned are marked seen; the rest stay for the next call."""
    out = D.rows(conn, "SELECT * FROM alerts WHERE seen=0 ORDER BY urgent DESC, ts DESC, key ASC LIMIT ?", limit)
    if mark and out:
        conn.executemany("UPDATE alerts SET seen=1 WHERE key=?", [(a["key"],) for a in out])
    return out


def clear(conn, key_prefix: str):
    conn.execute("DELETE FROM alerts WHERE key LIKE ?", (key_prefix + "%",))
