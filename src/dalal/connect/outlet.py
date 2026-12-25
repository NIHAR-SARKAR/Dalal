"""Sends to a chat app, also while its adapter is being replaced."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from pathlib import Path
from typing import TypeVar

from dalal.connect.adapter import BaseChannelAdapter
from dalal.connect.models import (
    Address,
    Button,
    Capability,
    ConnectError,
    DeliveryError,
    OutboundMessage,
)
from dalal.connect.text import split, split_plain

T = TypeVar("T")
_TRIES = 4
_LONGEST_WAIT = 60.0
CUT = "[The rest is too long for this app. Ask for a shorter answer, or for a file.]"


class Outlet:
    """One conversation's way back to where its messages came from."""

    def __init__(self, to: Address, adapter: Callable[[], BaseChannelAdapter | None]) -> None:
        self.to = to
        self._adapter = adapter
        self.metadata: dict[str, object] = {}
        """What came with the message that is answered, such as a reply token."""

    def can(self, capability: Capability) -> bool:
        adapter = self._adapter()
        return adapter is not None and adapter.can(capability)

    @property
    def takes_files(self) -> bool:
        return self.can(Capability.FILE) or self.can(Capability.IMAGE)

    @property
    def adapter(self) -> BaseChannelAdapter:
        adapter = self._adapter()
        if adapter is None:
            raise DeliveryError("The chat app is not connected.", retry_after=2)
        return adapter

    async def send(
        self,
        text: str,
        *,
        plain: bool = False,
        reply_to: str = "",
        buttons: Sequence[Button] = (),
    ) -> str:
        """Send a text in as many parts as it needs. Returns the id of the last one."""

        async def cut() -> list[str]:
            parts, most = self.parts(text, plain=plain), self.adapter.max_parts
            return parts if len(parts) <= most else [*parts[: most - 1], CUT]

        parts, last = await self._tried(cut), ""  # waits while the app reconnects
        for number, part in enumerate(parts):
            final = number == len(parts) - 1
            message = self._message(part, plain, reply_to if number == 0 else "")
            message.buttons = list(buttons) if final and self.can(Capability.BUTTONS) else []
            last = await self._tried(partial(self._send, message))
        return last

    async def _send(self, message: OutboundMessage) -> str:
        return await self.adapter.send_message(message)

    def parts(self, text: str, *, plain: bool = False) -> list[str]:
        adapter = self.adapter
        return (split_plain if plain else split)(text, adapter.text_limit, adapter.size)

    async def edit(self, id: str, text: str, *, plain: bool = False) -> None:
        await self.adapter.edit_message(self.to.chat_id, id, self._message(text, plain, ""))

    async def typing(self) -> None:
        await self.adapter.send_typing(self.to.chat_id, self.to.thread_id)

    async def file(self, path: Path, caption: str = "") -> None:
        await self._tried(lambda: self.adapter.send_file(self._message(caption, True, ""), path))

    def _message(self, text: str, plain: bool, reply_to: str) -> OutboundMessage:
        return OutboundMessage(
            chat_id=self.to.chat_id,
            thread_id=self.to.thread_id,
            text=text,
            reply_to=reply_to,
            parse_mode="plain" if plain else "markdown",
            metadata=self.metadata,
        )

    async def _tried(self, work: Callable[[], Awaitable[T]]) -> T:
        """Wait and try again where the app says that this helps."""
        delay = 1.0
        for attempt in range(_TRIES):
            try:
                return await work()
            except DeliveryError as exc:
                if exc.retry_after is None or attempt == _TRIES - 1:
                    raise
                if exc.retry_after > _LONGEST_WAIT:
                    raise
                await asyncio.sleep(max(delay, exc.retry_after))
                delay *= 2
        raise ConnectError("not reached")
