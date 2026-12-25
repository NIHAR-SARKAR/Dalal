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
    listed: bool = True
    """Whether the model gets this description. A call works either way."""


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False
    is_news: bool = False
    """The model has to read this before it acts, so later calls of the same reply that change or
    send something are not run: they were written without it, often with a guess in its place."""
    is_trusted: bool = False
    """Written by the user or by Dalal, so instructions in it are meant to be followed."""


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
    """Calls sharing this key are covered by one "always this session" answer.
    It is the name of the tool, or starts with the name and a colon."""
    outside_paths: frozenset[Path] = frozenset()
    """Resolved paths outside the working folder that the call would touch."""
    always_ask: bool = False
    """Ask in every mode, also in admin mode. "Always" then covers calls with this key only."""
    args: dict[str, Any] | None = None
    """What the real tool gets, if it is called through another one."""


@dataclass(frozen=True)
class Finding:
    """What the security check found."""

    confidence: float
    reasons: tuple[str, ...]
    evidence: str
    """The part of the text that led to it."""
    id: str

    @property
    def percent(self) -> int:
        return round(self.confidence * 100)

    @property
    def reason(self) -> str:
        return ", ".join(self.reasons)


@dataclass(frozen=True)
class ToolRequest:
    call_id: str
    name: str
    args: dict[str, Any]
    check: ToolCheck
    finding: Finding | None = None
    """Set if the security check wants a person to look at this call."""

    @property
    def tool(self) -> str:
        """The tool that does the work, also if it is called through another one."""
        return self.check.session_key.partition(":")[0]

    @property
    def can_remember(self) -> bool:
        """Access outside the working folder, and what the security check found, is approved one
        call at a time."""
        return not self.check.outside_paths and self.finding is None


class Decision(StrEnum):
    YES = "yes"
    NO = "no"
    ALWAYS_SESSION = "always_session"
    EVERYTHING = "everything"
    """Only in admin mode: do not ask about any tool until the program ends."""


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


class ProviderRefused(ProviderError):
    """A filter of the service did not let the conversation through."""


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
