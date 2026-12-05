"""Staff Console: the agent the restaurant team talks to in ASI:One."""

from __future__ import annotations

from pathlib import Path

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec
from uagents_core.types import DeliveryStatus

from core import notify as N

from . import config as C
from . import staff_logic as S
from .common import ack, incoming_text
from .messages import FloorEvent, GuestNotice

agent = Agent(
    name="paseo-staff-console",
    seed=C.STAFF_SEED,
    port=C.STAFF_PORT,
    mailbox=not C.LOCAL_ONLY,
    publish_agent_details=not C.LOCAL_ONLY,
    readme_path=str(Path(__file__).parent / "README_staff.md"),
    description="TableFlow staff console for Paseo Kitchen: live table status and timers, seating, "
                "waitlist, service requests, menu availability and analytics. PIN sign-in required.",
)
chat = Protocol(spec=chat_protocol_spec)


@chat.on_message(ChatMessage)
async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ack(msg))
    reply, notices = S.handle(C.conn(), sender, incoming_text(msg) or "home")
    await ctx.send(sender, reply.message())
    for n in notices:  # one notice that cannot be delivered must not hold back the others
        try:
            status = await ctx.send(C.GUEST_ADDRESS, GuestNotice(addr=n["addr"], message=n["message"]))
            if status.status == DeliveryStatus.FAILED:
                ctx.logger.warning(f"Guest notice not delivered ({status.detail}): {n['message']}")
        except Exception as ex:
            ctx.logger.warning(f"Guest notice not delivered ({type(ex).__name__}): {n['message']}")


@chat.on_message(ChatAcknowledgement)
async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    pass


@agent.on_message(FloorEvent)
async def on_floor_event(ctx: Context, sender: str, ev: FloorEvent):
    """Events from the Guest Concierge and Floor Watch. This agent owns paging:
    it records the alert for the console banner and pushes it to staff phones."""
    if sender not in (C.GUEST_ADDRESS, C.WATCH_ADDRESS):
        return
    silent = ev.kind in ("guest_joined", "payment")  # logged for the banner only; not worth a phone buzz
    if silent:
        C.conn().execute("INSERT OR IGNORE INTO alerts (key, ts, kind, table_id, message) VALUES (?, strftime('%s','now'), ?, ?, ?)",
                         (ev.key, ev.kind, ev.table_id, ev.message))
    elif N.page(C.conn(), ev.key, ev.kind, ev.message, ev.table_id or None, urgent=ev.urgent):
        ctx.logger.info(f"PAGED staff: {ev.message}")


agent.include(chat, publish_manifest=True)

if __name__ == "__main__":
    agent.run()
