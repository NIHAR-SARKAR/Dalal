"""Helpers shared by the adapters."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from dalal.core.messages import ToolCallBlock


def parse_tool_args(raw: str) -> tuple[dict[str, Any], str | None]:
    """Parse streamed arguments strictly. Returns the arguments, or the text if invalid.

    Tolerant parsers turn a cut-off reply into plausible but wrong arguments.
    """
    if not raw.strip():
        return {}, None
    try:
        value = json.loads(raw)
    except ValueError:
        return {}, raw
    return (value, None) if isinstance(value, dict) else ({}, raw)


def replay_args(call: ToolCallBlock) -> dict[str, Any]:
    """Arguments to send back in history. Invalid text is wrapped to stay valid JSON."""
    if call.invalid_json is not None:
        return {"INVALID_JSON": call.invalid_json}
    return call.args


def safe_call_id(call_id: str, allowed: re.Pattern[str]) -> str:
    """An id the provider accepts: a resumed chat may hold another provider's ids."""
    if allowed.fullmatch(call_id):
        return call_id
    return f"call_{hashlib.sha256(call_id.encode()).hexdigest()[:24]}"
