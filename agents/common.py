"""Chat-protocol helpers shared by both public agents: message builders, card
element builders and the selection parser."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from uuid import uuid4

from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    MetadataContent,
    TextContent,
)

# ---- outgoing messages -----------------------------------------------------


def ack(msg: ChatMessage) -> ChatAcknowledgement:
    return ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id)


def text_msg(text: str) -> ChatMessage:
    return ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(),
                       content=[TextContent(type="text", text=text)])


def card_msg(text: str, kind: str, payload: dict, width: int = 560) -> ChatMessage:
    """One text bubble plus one card. If ASI:One rejects the card it shows only
    the text, so `text` must always be a complete, usable answer by itself."""
    body = json.dumps(payload, separators=(",", ":"))
    if len(body.encode("utf-8")) > 60_000:  # hard limit is 64 KB; degrade to text
        return text_msg(text)
    return ChatMessage(
        timestamp=datetime.now(timezone.utc), msg_id=uuid4(),
        content=[
            TextContent(type="text", text=text),
            MetadataContent(type="metadata", metadata={
                "card_protocol_version": "1",
                "requires_card_interaction": "true",
                "card_kind": kind,
                "card_payload": body,
                "preferred_drawer_width_px": str(width),
            }),
        ])


class Reply:
    """What a handler returns: text, and optionally a card."""

    def __init__(self, text: str, kind: str | None = None, payload: dict | None = None, width: int = 560):
        self.text, self.kind, self.payload, self.width = text, kind, payload, width

    def message(self) -> ChatMessage:
        text = re.sub(r"(?<!\n)\n(?!\n)", "\n\n", self.text)  # ASI:One renders markdown: single newlines collapse
        if self.kind and self.payload:
            return card_msg(text, self.kind, self.payload, self.width)
        return text_msg(text)


def incoming_text(msg: ChatMessage) -> str:
    return " ".join(c.text for c in msg.content if isinstance(c, TextContent) and c.text).strip()


# ---- custom-card element builders -----------------------------------------

def section(title: str, children: list, subtitle: str | None = None) -> dict:
    s = {"type": "section", "title": title, "children": [c for c in children if c]}
    if subtitle:
        s["subtitle"] = subtitle
    return s


def custom(title: str, children: list, subtitle: str | None = None) -> dict:
    return {"root": section(title, children, subtitle)}


def txt(value: str, style: str = "body") -> dict:
    return {"type": "text", "value": value, "style": style}


def heading(value: str, level: int = 3) -> dict:
    return {"type": "heading", "value": value, "level": level}


def badge(label: str, variant: str = "info") -> dict:
    return {"type": "badge", "label": label, "variant": variant}


def divider() -> dict:
    return {"type": "divider"}


def image(src: str, alt: str = "", ratio: str = "2:1") -> dict:
    return {"type": "image", "src": src, "alt": alt, "aspect_ratio": ratio}


def row(*children, gap: int = 8) -> dict:
    return {"type": "group", "direction": "row", "gap": gap, "children": [c for c in children if c]}


def col(*children, gap: int = 6) -> dict:
    return {"type": "group", "direction": "column", "gap": gap, "children": [c for c in children if c]}


def button(label: str, action: str, primary: bool = False, skip_validation: bool = False, **selection) -> dict:
    act = {"selection": {"action": action, **selection}}
    if skip_validation:
        act["bypass_required_validation"] = True
    b = {"type": "button", "label": label, "action": act}
    if primary:
        b["primary"] = True
    return b


def field(name: str, kind: str, label: str, required: bool = False, options: list | None = None,
          placeholder: str | None = None, default: str | None = None, description: str | None = None) -> dict:
    f = {"type": "input", "name": name, "kind": kind, "label": label}
    if required:
        f["required"] = True
    if options is not None:
        f["options"] = [{"value": str(v), "label": str(l)} for v, l in options]
    if placeholder:
        f["placeholder"] = placeholder
    if default is not None:
        f["default"] = str(default)
    if description:
        f["description"] = description
    return f


# ---- incoming selections ---------------------------------------------------

ACTION_RE = re.compile(r"\b(tf_[a-z0-9_]+)\b")
ID_PATTERNS = {
    "party_id": re.compile(r"\b(party_[0-9a-f]{8})\b"),
    "req_id": re.compile(r"\b(req_[0-9a-f]{8})\b"),
    "item_id": re.compile(r"\b(m_[a-z]{3,})\b"),
    "guest_id": re.compile(r"\b(g_[0-9a-f]{8})\b"),
    "table_id": re.compile(r"\b(T\d{1,2})\b"),
}
MENTION_RE = re.compile(r"^\s*@[\w\-.]+\s*")


def parse_selection(text: str, expect: list[str] | None = None) -> dict | None:
    """Recover a card selection from an inbound message.

    ASI:One delivers a click as raw JSON when the user addressed the agent by
    @handle, and as a prose sentence when its planner relayed it. Returns a dict
    containing at least 'action', or None when the text is ordinary chat.
    `expect` names form fields we are waiting for, to pull out of prose.
    """
    if not text:
        return None
    s = MENTION_RE.sub("", text).strip()
    for candidate in (s, s[s.find("{"): s.rfind("}") + 1] if "{" in s and "}" in s else ""):
        if candidate.startswith("{"):
            try:
                data = json.loads(candidate)
                if isinstance(data, dict) and isinstance(data.get("action"), str):
                    return data
            except (ValueError, TypeError):
                pass
    m = ACTION_RE.search(s)
    if not m:
        return None
    sel: dict = {"action": m.group(1), "_prose": True}
    for key, rx in ID_PATTERNS.items():
        hit = rx.search(s)
        if hit:
            sel[key] = hit.group(1)
    for key in expect or []:
        hit = re.search(rf"""["']?{re.escape(key)}["']?\s*(?:is|was|=|:|of|to|as)?\s*["']?([^"',;\n]+?)["']?(?=[,;.\n]|\s+and\s|\s+with\s|$)""",
                        s, re.IGNORECASE)
        if hit and key not in sel:
            sel[key] = hit.group(1).strip()
    return sel


def as_int(v, default=None):
    try:
        return int(float(str(v).strip()))
    except (ValueError, TypeError):
        return default


def as_list(v) -> list[str]:
    """Multiselect values arrive as a list, or as a comma-separated string in prose."""
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def truthy(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "on", "checked")


# ---- appended helpers (guest cards) ----------------------------------------

def choice_grid(name: str, choices: list, multi: bool = False, layout: str = "grid") -> dict:
    """Quick-pick tiles. `choices` is [(value, label)]. The picked value is merged
    into the selection under `name` when a button is clicked (it never submits alone)."""
    return {"type": "choice_grid", "name": name, "multi": multi, "layout": layout,
            "choices": [{"value": str(v), "label": str(l)} for v, l in choices]}


def number_field(name: str, label: str, minimum: int | None = None, maximum: int | None = None,
                 default=None, placeholder: str | None = None, description: str | None = None) -> dict:
    """A number input with optional bounds."""
    f = field(name, "number", label, placeholder=placeholder, default=default, description=description)
    if minimum is not None:
        f["minimum"] = minimum
    if maximum is not None:
        f["maximum"] = maximum
    return f
