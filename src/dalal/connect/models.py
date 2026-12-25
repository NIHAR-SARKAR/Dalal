"""What messages look like inside Dalal, whichever app they come from."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Capability(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    FILE = "file"
    AUDIO = "audio"
    VOICE = "voice"
    VIDEO = "video"
    MESSAGE_EDIT = "message_edit"
    MESSAGE_DELETE = "message_delete"
    TYPING = "typing"
    BUTTONS = "buttons"
    REACTIONS = "reactions"
    THREADS = "threads"
    WEBHOOKS = "webhooks"


class ConnectError(Exception):
    """A problem with a message fit to show the user."""


class SetupError(ConnectError):
    """Trying again does not help: a token is wrong, or something is missing."""


class DeliveryError(ConnectError):
    """A message could not be sent."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        """`retry_after`: seconds after which it may work. None: it never will."""
        super().__init__(message)
        self.retry_after = retry_after


class UnsupportedError(ConnectError):
    def __init__(self, channel: str, capability: Capability) -> None:
        super().__init__(f"{channel} cannot do this here: {capability.replace('_', ' ')}.")
        self.capability = capability


Fetch = Callable[[Path], Awaitable[None]]


class MessageAttachment(BaseModel):
    """A file. Incoming ones are fetched only after the sender was found to be allowed."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    kind: Literal["image", "document", "audio", "voice", "video"]
    name: str = ""
    mime: str = ""
    size: int | None = None
    path: Path | None = None
    fetch: Fetch | None = Field(default=None, exclude=True, repr=False)
    """Writes it to a path, piece by piece. Raises ConnectError if it is too large."""


@dataclass(frozen=True)
class Address:
    """Where a message came from, and so where the answer goes."""

    channel: str
    account_id: str
    chat_id: str
    thread_id: str
    user_id: str


class InboundMessage(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    channel: str
    account_id: str
    """The bot that got it."""
    user_id: str
    username: str = ""
    """Only for showing. Names can be changed, so nothing is decided by them."""
    chat_id: str
    thread_id: str = ""
    message_id: str
    text: str = ""
    attachments: list[MessageAttachment] = Field(default_factory=list)
    reply_to: str = ""
    timestamp: float = Field(default_factory=time.time)
    is_group: bool = False
    addressed: bool = True
    """In a group: whether it was meant for Dalal, by a mention, a reply or a command."""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def address(self) -> Address:
        return Address(self.channel, self.account_id, self.chat_id, self.thread_id, self.user_id)


class Button(BaseModel):
    label: str
    data: str


class OutboundMessage(BaseModel):
    chat_id: str
    thread_id: str = ""
    text: str = ""
    attachments: list[MessageAttachment] = Field(default_factory=list)
    reply_to: str = ""
    parse_mode: Literal["markdown", "plain"] = "markdown"
    """`plain`: every character has to be shown as it is, because somebody decides by it."""
    buttons: list[Button] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


_ACTION = re.compile(r"(approve|reject):([0-9a-f]{8})")


def action_command(data: str, prefix: str) -> str | None:
    """The command that a pressed button stands for. Buttons can do nothing else."""
    found = _ACTION.fullmatch(data)
    return f"{prefix}{found[1]} {found[2]}" if found else None
