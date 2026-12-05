"""Guest Concierge: the agent customers talk to in ASI:One."""

from __future__ import annotations

import time
from pathlib import Path

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, chat_protocol_spec
from uagents_core.contrib.protocols.payment import CommitPayment, RejectPayment, payment_protocol_spec

from . import config as C
from . import guest_logic as G
from . import payments as P
from .common import ack, incoming_text, text_msg
from .messages import FloorEvent, GuestNotice

agent = Agent(
    name="paseo-guest-concierge",
    seed=C.GUEST_SEED,
    port=C.GUEST_PORT,
    mailbox=not C.LOCAL_ONLY,
    publish_agent_details=not C.LOCAL_ONLY,
    readme_path=str(Path(__file__).parent / "README_guest.md"),
    description="TableFlow dine-in concierge for Paseo Kitchen: join your table by QR code, check allergens, "
                "order, call your server, split the bill and pay your own share.",
)
chat = Protocol(spec=chat_protocol_spec)
pay = Protocol(spec=payment_protocol_spec, role="seller")

# Stripe test mode when a test key is configured; otherwise None and "pay" stays the built-in test payment.
STRIPE = P.make_client(C.STRIPE_SECRET_KEY)
STRIPE_PK = P.usable_publishable_key(C.STRIPE_PUBLISHABLE_KEY)


async def forward_events(ctx: Context, events: list[dict]):
    """Hand floor events to the Staff Console agent, which pages the team."""
    for e in events:
        key = f"req:{e['req_id']}" if e.get("req_id") else f"{e['kind']}:{e.get('table_id', '')}:{int(time.time())}"
        await ctx.send(C.STAFF_ADDRESS, FloorEvent(key=key, kind=e["kind"], message=e["message"],
                                                   table_id=e.get("table_id", ""), urgent=bool(e.get("urgent"))))


@agent.on_event("startup")
async def payments_status(ctx: Context):
    if STRIPE is not None:
        ctx.logger.info("Payments: Stripe test mode via the Agent Payment Protocol"
                        + ("" if STRIPE_PK else " (no test publishable key: hosted checkout links only)"))
    else:
        why = P.key_problem(C.STRIPE_SECRET_KEY) or "the stripe package is not installed"
        ctx.logger.info(f"Payments: built-in test mode, no charge ({why})")


@chat.on_message(ChatMessage)
async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ack(msg))
    text = incoming_text(msg) or "hi"  # a session start carries no text: greet
    # Payment steps are decided by pattern match, before anything that could call an LLM.
    if await P.on_chat_text(ctx, sender, text, C.conn(), STRIPE, forward_events, publishable_key=STRIPE_PK,
                            success_url=C.STRIPE_SUCCESS_URL, followup_text=C.STRIPE_FOLLOWUP_TEXT):
        return
    reply, events = G.handle(C.conn(), sender, text)
    hint = P.pending_hint(C.conn(), ctx.storage, sender) if STRIPE is not None else None
    if hint:
        reply.text = f"{hint}\n{reply.text}"
    await ctx.send(sender, reply.message())
    await forward_events(ctx, events)


@chat.on_message(ChatAcknowledgement)
async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    pass


@pay.on_message(CommitPayment)
async def on_commit(ctx: Context, sender: str, msg: CommitPayment):
    await P.on_commit(ctx, sender, msg, C.conn(), STRIPE, forward_events)


@pay.on_message(RejectPayment)
async def on_reject(ctx: Context, sender: str, msg: RejectPayment):
    await P.on_reject(ctx, sender, msg, C.conn(), STRIPE)


@agent.on_message(GuestNotice)
async def on_notice(ctx: Context, sender: str, note: GuestNotice):
    """The Staff Console tells a guest something. The guest's next card already
    reflects it (state lives in the database); pushing it into the chat right
    away is optional because unprompted chat messages are not guaranteed to render."""
    if sender != C.STAFF_ADDRESS:
        return
    ctx.logger.info(f"Notice for guest {note.addr[:14]}...: {note.message}")
    if C.PUSH_TO_CHAT:
        await ctx.send(note.addr, text_msg(note.message))


agent.include(chat, publish_manifest=True)
agent.include(pay, publish_manifest=True)

if __name__ == "__main__":
    agent.run()
