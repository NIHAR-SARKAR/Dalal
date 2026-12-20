"""Events the agent emits. Front ends learn about a turn only through these."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from dalal.core.messages import Usage


class FinishReason(StrEnum):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    MAX_TURNS = "max_turns"
    ERROR = "error"


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True)


class TurnStarted(_Event):
    type: Literal["turn_started"] = "turn_started"
    user_input: str


class TextDelta(_Event):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolRequested(_Event):
    type: Literal["tool_requested"] = "tool_requested"
    call_id: str
    name: str
    args: dict[str, Any]


class ToolStarted(_Event):
    type: Literal["tool_started"] = "tool_started"
    call_id: str
    name: str


class ToolFinished(_Event):
    """Sent once for every ToolRequested, even when the tool never ran."""

    type: Literal["tool_finished"] = "tool_finished"
    call_id: str
    name: str
    content: str
    is_error: bool
    duration: float
    """Seconds spent running, excluding time waiting for approval."""


class UsageUpdated(_Event):
    type: Literal["usage_updated"] = "usage_updated"
    last: Usage
    total: Usage


class Compacted(_Event):
    type: Literal["compacted"] = "compacted"
    summary: str


class Error(_Event):
    type: Literal["error"] = "error"
    message: str


class TurnFinished(_Event):
    type: Literal["turn_finished"] = "turn_finished"
    reason: FinishReason


AgentEvent = Annotated[
    TurnStarted
    | TextDelta
    | ToolRequested
    | ToolStarted
    | ToolFinished
    | UsageUpdated
    | Compacted
    | Error
    | TurnFinished,
    Field(discriminator="type"),
]

agent_event_adapter: TypeAdapter[AgentEvent] = TypeAdapter(AgentEvent)
"""Parses any event back from JSON."""
