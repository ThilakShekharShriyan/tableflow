"""Messages the agents send each other. Both sides import these exact classes
(uAgents matches messages by schema)."""

from uagents import Model


class FloorEvent(Model):
    """Guest Concierge or Floor Watch -> Staff Console: something the floor team must know."""
    key: str            # stable id, so the same event is only paged once
    kind: str           # request | order | check | table_paid | payment | waitlist | guest_joined | timer
    message: str
    table_id: str = ""
    urgent: bool = False


class GuestNotice(Model):
    """Staff Console -> Guest Concierge: tell one guest something (table ready, server on the way)."""
    addr: str
    message: str
