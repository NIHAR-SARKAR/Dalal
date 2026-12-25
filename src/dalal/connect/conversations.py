"""Connects each conversation in a chat app with an agent and a saved chat of its own.

There is one `Agent` for each conversation, built like that of the terminal. Nothing here decides
what a tool may do: that is the permission policy, and a person who answers through `Approvals`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from dalal.connect.access import Access, talk_key
from dalal.connect.approvals import Approvals, question
from dalal.connect.audit import AuditLog
from dalal.connect.desk import DeskTools, Research
from dalal.connect.media import SendFile, describe, fetch_all
from dalal.connect.models import Button, Capability, ConnectError, InboundMessage
from dalal.connect.outlet import Outlet
from dalal.connect.responder import Responder
from dalal.connect.store import ConnectStore, Talk
from dalal.core.agent import Agent
from dalal.core.context import Session
from dalal.core.events import AgentEvent, SecurityAlert
from dalal.core.guard import Guard
from dalal.core.permissions import PermissionPolicy
from dalal.core.ports import Decision, ToolRequest, ToolSource
from dalal.core.text import safe_text
from dalal.mcp.manager import McpManager
from dalal.providers import ModelProvider
from dalal.scheduler.store import TaskStore
from dalal.security.log import SecurityLog
from dalal.skills.loader import Skill
from dalal.storage.about import About
from dalal.storage.config import ConfigError, Settings, change
from dalal.storage.secrets import server_account
from dalal.storage.sessions import SessionError
from dalal.tools.on_demand import OnDemand
from dalal.tools.switches import Switched

WAITING = 3
"""Messages that may wait while another one of the same conversation is worked on."""
IDLE = 1800.0
_NOTE = (
    "(Note from Dalal: I write to you from {app}, not from the terminal. I cannot see your files "
    "or your screen. Keep answers short and without tables.{group})"
)


@dataclass
class Tools:
    """The tools of one conversation, with a browser that no other conversation sees."""

    sources: list[ToolSource]
    trust_links: Callable[[str], None]
    close: Callable[[], Awaitable[None]]
    research: Research | None = None


@dataclass
class Backend:
    """What the front end that starts the gateway has prepared, once for all conversations."""

    settings: Settings
    folder: Path
    system: str
    redact: Callable[[str], str]
    skills: Sequence[Skill]
    mcp: McpManager
    make_tools: Callable[[], Tools]
    make_provider: Callable[[Settings], ModelProvider]
    make_guard: Callable[[], Guard]
    save: Callable[[Session, str, str], None]
    load: Callable[[str], Session]
    profiles: Callable[[], Mapping[str, Settings]]
    tasks: TaskStore
    about: About
    security_log: SecurityLog
    publish: Callable[[AgentEvent], Awaitable[list[str]]]
    day_note: Callable[[], str]
    typed_part: Callable[[str], str]
    """What the user wrote, without what Dalal added."""


class Slot:
    """A place among the turns that run at the same time. Given back while a person thinks."""

    def __init__(self, places: asyncio.Semaphore) -> None:
        self._places, self._held = places, False

    async def take(self) -> None:
        await self._places.acquire()
        self._held = True

    def give(self) -> None:
        if self._held:
            self._held = False
            self._places.release()


@dataclass
class _Turn:
    message: InboundMessage
    outlet: Outlet
    responder: Responder
    slot: Slot


@dataclass
class Conversation:
    key: str
    session: Session
    settings: Settings
    provider: ModelProvider
    agent: Agent
    tools: Tools
    mode: str = ""
    """What the user chose with `mode`. Empty: the usual one."""
    profile: str = ""
    turn: _Turn | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiting: int = 0
    stops: int = 0
    """Counts how often everything was cancelled, so that waiting messages notice it."""
    used: float = field(default_factory=time.monotonic)
    told: str = ""
    """The note that the model got last."""

    @property
    def busy(self) -> bool:
        return self.lock.locked() or self.waiting > 0

    def cancel(self) -> bool:
        """Stop the turn, and drop the messages that wait. False if there was nothing."""
        if not self.busy:
            return False
        self.stops += 1
        self.agent.cancel()
        return True


class _Approver:
    """Implements Approver: asks the person whose message is worked on."""

    def __init__(self, desk: Conversations) -> None:
        self._desk = desk
        self.conversation: Conversation | None = None

    async def approve(self, request: ToolRequest) -> Decision:
        assert self.conversation is not None
        return await self._desk.ask(self.conversation, request)


class Conversations:
    def __init__(
        self, backend: Backend, store: ConnectStore, access: Access, audit: AuditLog
    ) -> None:
        self.backend, self.store, self.access, self.audit = backend, store, access, audit
        self.approvals = Approvals(audit)
        self._open: dict[str, Conversation] = {}
        self._places = asyncio.Semaphore(access.settings.defaults.max_concurrent_tasks)

    # --- opening and closing ---

    def of(self, message: InboundMessage) -> Conversation:
        """The conversation of a message, as it was left. Raises ConfigError for the model."""
        key = talk_key(message.address, self.access.scope(message.channel))
        if key not in self._open:
            self._open[key] = self._build(key)
        found = self._open[key]
        found.used = time.monotonic()
        return found

    def _build(self, key: str) -> Conversation:
        backend, talk = self.backend, self.store.talk(key)
        session, settings, profile = Session(), backend.settings, ""
        if talk is not None:
            with contextlib.suppress(SessionError):  # it may have been empty, and so not saved
                session = backend.load(talk.session)
            saved = backend.profiles().get(talk.profile)
            if saved is not None:
                settings, profile = change(settings, saved.profile), talk.profile
        provider, tools = backend.make_provider(settings), backend.make_tools()
        approver = _Approver(self)
        sender = SendFile(
            backend.folder, lambda path, caption: self._send_file(found, path, caption)
        )
        sender.offered = lambda: found.turn is None or found.turn.outlet.takes_files
        desk = DeskTools(self, tools.research)
        tools.sources.append(Switched(desk, set(settings.disabled_tools)))
        view = OnDemand([*tools.sources, sender], low=settings.tokens == "low")
        agent = Agent(
            provider,
            [view],
            approver,
            PermissionPolicy(self.access.settings.defaults.permission_mode),
            system=backend.system,
            max_turns=settings.max_turns,
            context_window=settings.context_window,
            redact=backend.redact,
            guard=backend.make_guard(),
        )
        mode = talk.mode if talk is not None else ""
        found = Conversation(key, session, settings, provider, agent, tools, mode, profile)
        approver.conversation = desk.conversation = found
        return found

    def remember(self, conversation: Conversation) -> None:
        talk = Talk(conversation.session.id, conversation.mode, conversation.profile)
        self.store.save_talk(conversation.key, talk, time.time())

    def new_session(self, conversation: Conversation, session: Session | None = None) -> None:
        conversation.session = session or Session()
        conversation.told = ""
        conversation.agent.policy.forget_all()
        self.remember(conversation)

    async def use_profile(self, conversation: Conversation, name: str) -> None:
        """Go on with another saved model. Raises ConfigError, and then changes nothing."""
        saved = self.backend.profiles().get(name)
        if saved is None:
            raise ConfigError(f"There is no saved model called {name}.")
        settings = change(self.backend.settings, saved.profile)
        provider = self.backend.make_provider(settings)
        before, conversation.provider = conversation.provider, provider
        conversation.settings, conversation.profile = settings, name
        conversation.agent.provider = provider
        conversation.agent.context_window = settings.context_window
        self.remember(conversation)
        await before.aclose()

    async def drop(self, keep: Callable[[Conversation], bool]) -> None:
        """Close those that nobody uses. They open again with the next message."""
        for key, conversation in list(self._open.items()):
            if not conversation.busy and not keep(conversation):
                del self._open[key]
                await self._close(conversation)

    async def drop_idle(self) -> None:
        now = time.monotonic()
        await self.drop(lambda conversation: now - conversation.used < IDLE)

    def stop_strangers(self) -> None:
        """Stop work for people who were taken off the list."""
        for conversation in self._open.values():
            turn = conversation.turn
            if turn is not None and self.access.problem(turn.message) is not None:
                conversation.cancel()

    def cancel_all(self) -> None:
        for conversation in self._open.values():
            conversation.cancel()

    @property
    def working(self) -> int:
        return sum(c.turn is not None for c in self._open.values())

    async def close(self) -> None:
        opened, self._open = list(self._open.values()), {}
        for conversation in opened:
            await self._close(conversation)

    async def _close(self, conversation: Conversation) -> None:
        for close in (conversation.tools.close, conversation.provider.aclose):
            with contextlib.suppress(Exception):  # the others have to be closed as well
                await close()

    # --- working ---

    async def send(
        self, conversation: Conversation, message: InboundMessage, outlet: Outlet
    ) -> None:
        """Let the agent work on a message, after those that came before it."""
        if conversation.waiting >= WAITING:
            await outlet.send(
                "I am still working on your earlier messages. Send this again later, or stop "
                f"me with {self.prefix(message)}cancel.",
                plain=True,
            )
            return
        stops = conversation.stops
        conversation.waiting += 1
        slot = Slot(self._places)
        try:
            async with conversation.lock:
                await slot.take()
                conversation.waiting -= 1
                try:
                    if stops == conversation.stops:
                        await self._work(conversation, message, outlet, slot)
                finally:
                    conversation.waiting += 1
        finally:
            conversation.waiting -= 1
            conversation.used = time.monotonic()
            slot.give()

    def prefix(self, message: InboundMessage) -> str:
        return self.access.settings.channel(message.channel).command_prefix

    async def _work(
        self, conversation: Conversation, message: InboundMessage, outlet: Outlet, slot: Slot
    ) -> None:
        backend, agent = self.backend, conversation.agent
        who = message.address
        agent.policy.mode = self.access.mode(who, conversation.mode)
        conversation.session.use_server(server_account(conversation.settings))
        async with Responder(
            outlet, reply_to=message.message_id, redact=backend.redact
        ) as responder:
            conversation.turn = _Turn(message, outlet, responder, slot)
            self.remember(conversation)
            began, stops = time.monotonic(), conversation.stops
            try:
                text = await self._request(conversation, message, responder)
                if text and stops == conversation.stops:
                    async with contextlib.aclosing(agent.run(conversation.session, text)) as events:
                        async for event in events:
                            if isinstance(event, SecurityAlert):
                                backend.security_log.add(event)
                            for problem in await backend.publish(event):
                                self.audit.add("plugin failed", problem=problem)
                            await responder.handle(event)
            finally:
                conversation.turn = None
                self._save(conversation)
                self.audit.add(
                    *("turn", who),
                    seconds=round(time.monotonic() - began, 1),
                    chat_id=conversation.session.id[:8],
                    undelivered=responder.lost,
                )

    async def _request(
        self, conversation: Conversation, message: InboundMessage, responder: Responder
    ) -> str:
        """What the model gets: the text, the files, and what it has to know about the app."""
        backend = self.backend
        limit = self.access.settings.max_file_mb * 1_000_000
        for problem in await fetch_all(message, backend.folder, limit):
            await responder.say(problem)
        files = await describe(
            message.attachments, backend.folder, backend.redact, conversation.agent.guard
        )
        text = message.text.strip()
        if not text and not files:
            return ""
        conversation.tools.trust_links(text)
        shared = message.is_group and self.access.scope(message.channel) in ("chat", "thread")
        if shared and message.username:
            name = " ".join(safe_text(message.username).split())[:40]
            text = f"{name} writes: {text}"
        group = " Several people read this chat." if message.is_group else ""
        app = message.channel.capitalize()
        note = f"{_NOTE.format(app=app, group=group)}\n\n{backend.day_note()}"
        parts = [text, files, note if note != conversation.told else ""]
        conversation.told = note
        return "\n\n".join(filter(None, parts))

    def _save(self, conversation: Conversation) -> None:
        settings, provider = conversation.settings, conversation.provider
        try:
            self.backend.save(conversation.session, settings.provider or "", provider.model)
        except SessionError as exc:
            self.audit.add("chat not saved", problem=str(exc))

    async def _send_file(self, conversation: Conversation, path: Path, caption: str) -> None:
        if conversation.turn is None:
            raise ConnectError("nobody is there to get it")
        await conversation.turn.outlet.file(path, caption)
        self.audit.add("file sent", conversation.turn.message.address, name=path.name)

    async def ask(self, conversation: Conversation, request: ToolRequest) -> Decision:
        """Show the whole call to whoever sent the message, and wait for their answer."""
        turn = conversation.turn
        if turn is None:
            return Decision.NO
        outlet, who, prefix = turn.outlet, turn.message.address, self.prefix(turn.message)
        text = self.backend.redact(question(request))
        minutes = self.access.settings.approval_minutes
        pending = self.approvals.add(who, conversation.key, request, minutes * 60)
        text += (
            f"\n\nAllow this once?\n{prefix}approve {pending.id}\n{prefix}reject {pending.id}\n"
            f"It is refused after {minutes:g} minutes."
        )
        turn.responder.waiting = True
        id = ""
        try:
            if len(parts := outlet.parts(text, plain=True)) > outlet.adapter.max_parts:
                await turn.responder.say(
                    f"{request.tool} was refused: the call is too long to show here in full. "
                    "Do this one in the terminal."
                )
                pending.answer.set_result(False)
            else:
                buttons = [
                    Button(label="Approve", data=f"approve:{pending.id}"),
                    Button(label="Reject", data=f"reject:{pending.id}"),
                ]
                id = await outlet.send(text, plain=True, buttons=buttons)
        except ConnectError as exc:  # nobody can approve what they did not see
            self.audit.add("approval not delivered", who, tool=request.tool, problem=str(exc))
            pending.answer.set_result(False)
        turn.slot.give()
        try:
            yes = await self.approvals.wait(pending)
        finally:
            turn.responder.waiting = False
        # The person may have been taken off the list while the question was open.
        yes = yes and self.access.problem(turn.message) is None
        if id and outlet.can(Capability.MESSAGE_EDIT):
            with contextlib.suppress(ConnectError):  # also takes the buttons away
                state = "✓ Approved" if yes else "✗ Not approved"
                await outlet.edit(id, f"{parts[-1]}\n\n{state}", plain=True)
        await turn.slot.take()
        return Decision.YES if yes else Decision.NO
