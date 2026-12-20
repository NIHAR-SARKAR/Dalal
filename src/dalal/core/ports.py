"""Interfaces between the core and the outside world."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from dalal.core.messages import Message, Usage


class Risk(StrEnum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    risk: Risk


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Preview:
    """What a person needs to see to judge a tool call."""

    title: str
    body: str = ""
    kind: Literal["text", "command", "diff"] = "text"


@dataclass(frozen=True)
class ToolCheck:
    """What a call would do, worked out without doing it."""

    risk: Risk
    preview: Preview
    session_key: str
    """Calls sharing this key are covered by one "always this session" answer."""
    outside_paths: frozenset[Path] = frozenset()
    """Resolved paths outside the working folder that the call would touch."""


@dataclass(frozen=True)
class ToolRequest:
    call_id: str
    name: str
    args: dict[str, Any]
    check: ToolCheck

    @property
    def can_remember(self) -> bool:
        """Access outside the working folder is approved one call at a time."""
        return not self.check.outside_paths


class Decision(StrEnum):
    YES = "yes"
    NO = "no"
    ALWAYS_SESSION = "always_session"


class StopReason(StrEnum):
    END = "end"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    CONTEXT_FULL = "context_full"
    REFUSAL = "refusal"
    OTHER = "other"


@dataclass(frozen=True)
class ProviderTextDelta:
    text: str


@dataclass(frozen=True)
class ProviderCompleted:
    """Always the last event of a stream."""

    message: Message
    stop_reason: StopReason
    usage: Usage = field(default_factory=Usage)
    detail: str = ""


ProviderEvent = ProviderTextDelta | ProviderCompleted


@dataclass(frozen=True)
class ModelInfo:
    id: str
    context_window: int | None = None
    max_output_tokens: int | None = None


class ProviderError(Exception):
    """A provider failure with a message fit to show the user."""


class ToolInputError(Exception):
    """Arguments a tool cannot accept. The message goes back to the model."""


class Provider(Protocol):
    def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        """Stream one reply.

        With `allow_tools=False` the tools are still declared, so earlier provider
        state stays valid, but the model is told not to call them.
        """
        ...


class ToolSource(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        """Validate a call and describe it. Raises ToolInputError. Has no side effects."""
        ...

    async def call(
        self,
        name: str,
        args: dict[str, Any],
        *,
        allowed_paths: frozenset[Path] = frozenset(),
    ) -> ToolResult:
        """Run a call. Paths outside the working folder must be in `allowed_paths`."""
        ...


class Approver(Protocol):
    async def approve(self, request: ToolRequest) -> Decision: ...
