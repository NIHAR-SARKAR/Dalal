"""Shows a turn of the agent in a chat app, as well as that app can."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable

from dalal.connect.models import Capability, ConnectError
from dalal.connect.outlet import Outlet
from dalal.core import events as ev
from dalal.core.text import safe_text
from dalal.mcp.lookup import CALL, unwrap

QUIET = 45.0
"""Seconds without a message after which "still working" is sent where nothing else shows it."""
_FIRST = 1.5
_SHOWN_TOOLS = 12


class Responder:
    def __init__(
        self,
        outlet: Outlet,
        *,
        reply_to: str = "",
        redact: Callable[[str], str] = lambda text: text,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._out, self._reply_to = outlet, reply_to
        self._redact, self._clock = redact, clock
        self._text = ""
        self._live = ""
        """The message that grows while the answer is written."""
        self._shown = ""
        self._began = self._sent = self._edited = clock()
        self._names: dict[str, str] = {}
        self._tools: list[str] = []
        self._tools_id = ""
        self._running = ""
        self._answered = False
        self._typing: asyncio.Task[None] | None = None
        self.waiting = False
        """A question is on screen, so nothing is being worked on."""
        self.lost: str = ""
        """Why an answer could not be sent."""

    async def __aenter__(self) -> Responder:
        self._typing = asyncio.create_task(self._keep_company())
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._typing is not None:
            self._typing.cancel()
            await asyncio.gather(self._typing, return_exceptions=True)

    async def handle(self, event: ev.AgentEvent) -> None:
        match event:
            case ev.TextDelta():
                if not self._text:
                    self._began = self._clock()
                self._text += event.text
                await self._grow()
            case ev.ToolRequested():
                await self._finish_text()
                name = unwrap(event.args)[0] if event.name == CALL else event.name
                self._names[event.call_id] = safe_text(self._redact(name))[:80]
            case ev.ToolStarted():
                self._running = self._names.get(event.call_id, event.name)
                self._tools.append(f"… {self._running}")
                await self._show_tools()
            case ev.ToolFinished():
                # Only whether it worked: what it returned can hold anything.
                name = self._names.pop(event.call_id, event.name)
                line = f"{'✗' if event.is_error else '✓'} {name}"
                if self._running and self._tools:
                    self._tools[-1] = line
                else:
                    self._tools.append(line)
                self._running = ""
                await self._show_tools()
            case ev.SecurityAlert():
                what = "A tool returned text" if event.place == "result" else "This call"
                await self.say(
                    f"Security check ({event.finding_id}), {event.tool}: {what} that "
                    f"{event.reason}. {event.outcome.capitalize()}."
                )
            case ev.Error() | ev.Notice():
                await self._finish_text()
                await self.say(event.message)
            case ev.TurnFinished():
                await self._finish_text()
                await self._show_tools(last=True)
                if event.reason is ev.FinishReason.CANCELLED:
                    await self.say("Cancelled.")
                elif event.reason is ev.FinishReason.COMPLETED and not self._answered:
                    await self.say("Done.")
            case _:
                pass

    async def say(self, text: str) -> None:
        await self._deliver(safe_text(self._redact(text)), plain=True)

    async def _deliver(self, text: str, *, plain: bool = False) -> None:
        try:
            await self._out.send(text, plain=plain, reply_to=self._reply_to)
        except ConnectError as exc:
            self.lost = str(exc)
            return
        self._reply_to = ""  # only the first message quotes the request
        self._sent = self._clock()

    # --- the answer ---

    async def _grow(self) -> None:
        """Change the message while the answer gets longer, but not too often."""
        now = self._clock()
        if not self._out.can(Capability.MESSAGE_EDIT) or now - self._began < _FIRST:
            return
        if self._live and now - self._edited < self._out.adapter.edit_seconds:
            return
        parts = self._out.parts(self._clean())
        if not parts or parts[0] == self._shown:
            return
        self._edited = now
        with contextlib.suppress(ConnectError):  # the finished answer is what counts
            if self._live:
                await self._out.edit(self._live, parts[0])
            else:
                self._live = await self._out.send(parts[0], reply_to=self._reply_to)
                self._reply_to = ""
            self._shown = parts[0]
            self._sent = self._clock()

    async def _finish_text(self) -> None:
        text, live, shown = self._clean(), self._live, self._shown
        self._text = self._live = self._shown = ""
        if not text.strip():
            return
        self._answered = True
        await self._show_tools(last=True)
        self._tools, self._tools_id = [], ""  # later tools are listed below this text
        if live:
            parts = self._out.parts(text) if self._out.can(Capability.MESSAGE_EDIT) else []
            if parts:
                try:
                    if parts[0] != shown:
                        await self._out.edit(live, parts[0])
                    text = text if len(parts) == 1 else "\n".join(parts[1:])
                    if len(parts) == 1:
                        return
                except ConnectError:
                    pass  # then the whole answer comes as a new message
        await self._deliver(text)

    def _clean(self) -> str:
        return safe_text(self._redact(self._text))

    # --- what goes on meanwhile ---

    async def _show_tools(self, *, last: bool = False) -> None:
        if not self._tools or not self._out.can(Capability.MESSAGE_EDIT):
            return
        now = self._clock()
        if self._tools_id and not last and now - self._edited < self._out.adapter.edit_seconds:
            return
        text = "\n".join(self._tools[-_SHOWN_TOOLS:])
        self._edited = now
        with contextlib.suppress(ConnectError):
            if self._tools_id:
                await self._out.edit(self._tools_id, text, plain=True)
            else:
                self._tools_id = await self._out.send(text, plain=True, reply_to=self._reply_to)
                self._reply_to = ""
            self._sent = self._clock()

    async def _keep_company(self) -> None:
        while True:
            pause = 5.0
            with contextlib.suppress(ConnectError):
                adapter = self._out.adapter
                pause = adapter.typing_seconds
                if not self.waiting:
                    if self._out.can(Capability.TYPING):
                        await self._out.typing()
                    edits = self._out.can(Capability.MESSAGE_EDIT)
                    quiet = self._clock() - self._sent > QUIET
                    if quiet and adapter.tells_progress and not edits:
                        doing = f": {self._running}" if self._running else ""
                        self._sent = self._clock()
                        await self._out.send(f"Still working{doing}", plain=True)
            await asyncio.sleep(pause)
