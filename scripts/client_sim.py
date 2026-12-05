"""Wiring check: runs the three real agents plus two scripted "users" in one
local process (no Agentverse mailbox) and plays a short service through the
actual chat protocol, agent-to-agent messages and the Floor Watch timer.

    uv run python scripts/client_sim.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TABLEFLOW_LOCAL"] = "1"
os.environ["TABLEFLOW_DB"] = os.path.join(tempfile.mkdtemp(), "sim.db")
os.environ["WATCH_PERIOD_SECONDS"] = "1"
os.environ["NTFY_TOPIC"] = ""
os.environ["PUSH_TO_CHAT"] = "1"

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, MetadataContent, TextContent, chat_protocol_spec  # noqa: E402

from agents import config as C  # noqa: E402
from agents.common import text_msg  # noqa: E402
from agents.floor_watch import agent as watch  # noqa: E402
from agents.guest_agent import agent as guest  # noqa: E402
from agents.staff_agent import agent as staff  # noqa: E402
from core import db as D  # noqa: E402
from core import floor as F  # noqa: E402
from core import notify as N  # noqa: E402


def make_user(name: str):
    a = Agent(name=name, seed=f"client-sim-{name}-seed-000000")
    proto = Protocol(spec=chat_protocol_spec)
    inbox: asyncio.Queue = asyncio.Queue()
    acks = []

    @proto.on_message(ChatMessage)
    async def got(ctx: Context, sender: str, msg: ChatMessage):
        text = " ".join(c.text for c in msg.content if isinstance(c, TextContent))
        cards = [json.loads(c.metadata["card_payload"]) for c in msg.content if isinstance(c, MetadataContent)]
        await inbox.put((text, cards[0] if cards else None))

    @proto.on_message(ChatAcknowledgement)
    async def got_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        acks.append(msg.acknowledged_msg_id)

    a.include(proto)
    return a, inbox, acks


diner, diner_in, diner_acks = make_user("diner")
host, host_in, host_acks = make_user("host")


async def say(ctx, inbox, to, text):
    await ctx.send(to, text_msg(text if isinstance(text, str) else json.dumps(text)))
    return await asyncio.wait_for(inbox.get(), timeout=10)


CTX = {}


@diner.on_interval(period=3600.0)
async def diner_ready(ctx: Context):
    CTX["diner"] = ctx  # the diner must send from its own identity so replies come back to it


@host.on_interval(period=3600.0)  # runs once, as its own task, after the agents are up
async def script(ctx: Context):
    await asyncio.sleep(1.5)
    dctx = CTX["diner"]
    try:
        conn = C.conn()
        text, card = await say(ctx, host_in, staff.address, "login PASEO 9001")
        assert "Signed in as Maya" in text, text
        text, card = await say(ctx, host_in, staff.address, "seat Rivera 2")
        assert card and card["items"][0]["id"] == "T1", text
        await say(ctx, host_in, staff.address, card["items"][0]["primary_cta"]["selection"])
        code = F.table(conn, "T1")["join_code"]

        text, card = await say(dctx, diner_in, guest.address, f"join {code}")
        assert "Table T1" in text, text
        text, card = await say(dctx, diner_in, guest.address, "could we get some water?")
        assert "paged" in text, text
        await asyncio.sleep(0.5)  # FloorEvent travels guest agent -> staff agent
        assert any(p["kind"] == "request" for p in N.sent), N.sent
        print("OK  guest request reached the Staff Console agent and paged the team")

        # make the table look neglected, then let Floor Watch notice by itself
        conn.execute("UPDATE tables SET status_since=status_since-400 WHERE id='T1'")
        await asyncio.sleep(2.5)
        assert any("no waiter" in p["message"] for p in N.sent), N.sent
        print("OK  Floor Watch raised the 5-minute no-waiter alert on its own")
        text, card = await say(ctx, host_in, staff.address, "home")
        assert "Worst" in text and "T1" in text, text
        print("OK  alert appears on the staff console")

        text, card = await say(ctx, host_in, staff.address, "requests")
        ack_sel = card["root"]["children"][0]["children"][1]["children"][0]["action"]["selection"]
        await say(ctx, host_in, staff.address, ack_sel)
        pushed = await asyncio.wait_for(diner_in.get(), timeout=5)  # GuestNotice staff agent -> guest agent -> diner
        assert "on the way" in pushed[0], pushed
        print("OK  staff acknowledgement was relayed back to the guest")
        assert len(diner_acks) >= 2 and len(host_acks) >= 4
        print("OK  every chat message was acknowledged")
        print("\nPASS: chat protocol, agent-to-agent messages and Floor Watch all work end to end.")
        os._exit(0)
    except Exception as e:  # noqa: BLE001
        print(f"\nFAIL: {type(e).__name__}: {e}")
        os._exit(1)


if __name__ == "__main__":
    b = Bureau(port=8765)
    for a in (guest, staff, watch, diner, host):
        b.add(a)
    b.run()
