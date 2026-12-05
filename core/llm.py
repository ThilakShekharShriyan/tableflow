"""Optional ASI:One LLM helper. Used only to understand free text; it never
answers allergen questions and never decides state changes on its own."""

from __future__ import annotations

import json
import os

TIMEOUT_S = 6  # extract() is called from a chat handler; never hold a guest longer than this
_client = None


def enabled() -> bool:
    return bool(os.getenv("ASI_ONE_API_KEY"))


def _get():
    global _client
    if _client is None:
        from openai import OpenAI
        _client = OpenAI(base_url="https://api.asi1.ai/v1", api_key=os.getenv("ASI_ONE_API_KEY"),
                         timeout=TIMEOUT_S, max_retries=0)  # the SDK default of 2 retries would triple the wait
    return _client


def extract(instruction: str, text: str, keys: list[str]) -> dict:
    """Ask the model for a flat JSON object with exactly `keys` (null when absent).
    Returns {} on any failure so callers fall back to asking the user."""
    if not enabled():
        return {}
    try:
        r = _get().chat.completions.create(
            model=os.getenv("ASI_ONE_MODEL", "asi1-mini"), temperature=0, max_tokens=300, timeout=TIMEOUT_S,
            messages=[
                {"role": "system", "content": instruction + "\nReply with ONLY a JSON object with these keys: "
                 + ", ".join(keys) + ". Use null for anything not stated. No prose."},
                {"role": "user", "content": str(text)[:1500]},
            ])
        raw = r.choices[0].message.content or ""
        raw = raw[raw.find("{"): raw.rfind("}") + 1]
        data = json.loads(raw)
        return {k: data.get(k) for k in keys if data.get(k) is not None}
    except Exception:
        return {}
