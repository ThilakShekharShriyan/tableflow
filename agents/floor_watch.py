"""Floor Watch: no chat. Wakes on a timer, checks every table's clock against
the restaurant's thresholds and tells the Staff Console what is overdue.

This replaces the camera in a vision-based system: the same alerts (no waiter
after 5 minutes, table left uncleared, check waiting), driven by exact
registered state instead of inferred video."""

from __future__ import annotations

import re

from uagents import Agent, Context
from uagents_core.types import DeliveryStatus

from core import db as D
from core import floor as F
from core import menu as M
from core import orders as O

from . import config as C
from .messages import FloorEvent

agent = Agent(name="paseo-floor-watch", seed=C.WATCH_SEED, port=C.WATCH_PORT, publish_agent_details=False)


def overdue(conn, now: float | None = None) -> list[FloorEvent]:
    """Every timer breach on the floor right now, each with a stable key."""
    out = []
    th = F.cfg(conn).get("thresholds_min", {})
    for t in F.floor_snapshot(conn, now):
        for flag in t["flags"]:
            kind = re.sub(r"[\d.]+ min.*", "", flag).strip().replace(" ", "_")
            if kind == "request_open":
                continue  # handled per request below
            out.append(FloorEvent(key=f"timer:{t['id']}:{kind}:{int(t['status_since'])}", kind="timer",
                                  table_id=t["id"], message=f"{t['id']}: {flag}", urgent=kind == "no_waiter"))
    limit = th.get("request_open", 3)
    for r in O.open_requests(conn, now):
        if r["status"] == "open" and r["age_min"] >= limit:
            esc = r["age_min"] >= 2 * limit
            out.append(FloorEvent(key=f"req:{r['id']}:late{':esc' if esc else ''}", kind="timer", table_id=r["table_id"],
                                  urgent=True, message=f"{r['table_id']}: {r['label']} unanswered for {r['age_min']:.0f} min"
                                  + (" - MANAGER" if esc else "")))
    return out


SENT_KEY = "sent_breaches"


def unsent(events: list[FloorEvent], sent: dict) -> list[FloorEvent]:
    """Breaches the Staff Console has not been told about yet. An escalation
    has its own key (see overdue), so it goes out once more; nothing else repeats."""
    return [ev for ev in events if ev.key not in sent]


def remember(events: list[FloorEvent], sent: dict, delivered: set[str], now: float) -> dict:
    """The new sent-record: keys still breaching that were delivered now or earlier.
    Breaches that ended are dropped, so the record stays as small as the floor."""
    return {ev.key: sent.get(ev.key, now) for ev in events if ev.key in sent or ev.key in delivered}


@agent.on_interval(period=C.WATCH_PERIOD)
async def scan(ctx: Context):
    conn = C.conn()
    for name in M.restore_expired(conn):
        ctx.logger.info(f"{name} is back on the menu (timed 86 expired)")
    events = overdue(conn)
    sent = ctx.storage.get(SENT_KEY) or {}
    delivered: set[str] = set()
    for ev in unsent(events, sent):
        try:
            status = await ctx.send(C.STAFF_ADDRESS, ev)
            if status.status == DeliveryStatus.FAILED:
                ctx.logger.warning(f"Breach not delivered, will retry ({status.detail}): {ev.message}")
            else:
                delivered.add(ev.key)
        except Exception as ex:  # one failed send must not stop the rest of the scan
            ctx.logger.warning(f"Breach not delivered, will retry ({type(ex).__name__}): {ev.message}")
    ctx.storage.set(SENT_KEY, remember(events, sent, delivered, D.now()))


if __name__ == "__main__":
    agent.run()
