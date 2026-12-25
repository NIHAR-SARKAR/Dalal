"""A gateway with a scripted model and a chat app that only exists in memory."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.audit import AuditLog
from dalal.connect.config import ConnectSettings
from dalal.connect.conversations import Backend, Tools
from dalal.connect.desk import Finished
from dalal.connect.gateway import Gateway, Outside
from dalal.connect.models import Capability, InboundMessage, OutboundMessage
from dalal.connect.store import ConnectStore
from dalal.connect.webhooks import Webhooks
from dalal.core.guard import Guard
from dalal.mcp.manager import McpManager
from dalal.research.tool import ResearchArgs
from dalal.scheduler.store import TaskStore
from dalal.security.log import SecurityLog
from dalal.storage.about import About
from dalal.storage.config import Settings, merge
from dalal.storage.secrets import Redactor
from dalal.storage.sessions import SessionInfo, SessionStore
from tests.fakes import FakeTools, Step
from tests.test_cli_repl import ReplProvider

OWNER, FRIEND, STRANGER = "1001", "1002", "6666"


def settings_with(**telegram: Any) -> ConnectSettings:
    channel = {"enabled": True, "allowed_users": [OWNER, FRIEND], **telegram}
    return ConnectSettings.model_validate({"channels": {"telegram": channel}})


_IDS = itertools.count(1)


class MemoryApp(BaseChannelAdapter):
    name = "telegram"

    def __init__(self, context: Context, abilities: frozenset[Capability]) -> None:
        super().__init__(context)
        self.account_id = "bot"
        self._abilities = abilities
        self.sent: list[OutboundMessage] = []
        self.edits: list[tuple[str, str]] = []
        self.files: list[Path] = []
        self.healthy = True
        self.closed = False
        self.failures: list[Exception] = []
        """Raised by the next connections or messages."""

    @property
    def capabilities(self) -> frozenset[Capability]:
        return self._abilities

    async def probe(self) -> str:
        return "memory"

    async def connect(self) -> None:
        return

    async def disconnect(self) -> None:
        self.closed = True

    async def health_check(self) -> bool:
        return self.healthy

    async def handle_incoming(self, payload: Any) -> None:
        await self.context.deliver(payload)

    async def send_message(self, message: OutboundMessage) -> str:
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append(message)
        return str(len(self.sent))

    async def edit_message(self, chat_id: str, message_id: str, message: OutboundMessage) -> None:
        self.edits.append((message_id, message.text))

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        return

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        self.files.append(path)

    def said(self, chat: str = "") -> str:
        return "\n".join(m.text for m in self.sent if not chat or m.chat_id == chat)


class Rig:
    def __init__(
        self,
        folder: Path,
        *script: Step,
        settings: ConnectSettings | None = None,
        abilities: frozenset[Capability] = frozenset({Capability.TEXT, Capability.BUTTONS}),
        tools: Any = None,
        secrets: dict[str, str] | None = None,
        **options: Any,
    ) -> None:
        self.folder = folder / "work"
        self.folder.mkdir(exist_ok=True)
        self.settings = settings or settings_with()
        self.provider = ReplProvider(list(script))
        self.tools = tools or FakeTools()
        self.redact = Redactor()
        self.store = ConnectStore(folder / "connect.db")
        self.audit = AuditLog(folder / "connect.log", self.redact)
        self.sessions = SessionStore(folder / "sessions.db", redact=self.redact)
        self.tasks = TaskStore(folder / "schedule.db")
        self.about = About(folder / "about")
        self.studied: list[ResearchArgs] = []
        self.report: Path | None = None
        self.apps: list[MemoryApp] = []
        self.profiles: dict[str, Settings] = {}

        def build(name: str, context: Context) -> BaseChannelAdapter:
            self.apps.append(MemoryApp(context, abilities))
            return self.apps[-1]

        async def nothing() -> None:
            return

        async def publish(event: object) -> list[str]:
            return []

        async def research(args: ResearchArgs) -> Finished:
            self.studied.append(args)
            return Finished("What was found.", self.report)

        def save(session: Any, provider: str, model: str) -> None:
            info = SessionInfo(session.id, str(self.folder), provider, model)
            self.sessions.save(session, info)

        self.backend = Backend(
            settings=merge({"provider": "anthropic", "model": "m"}),
            folder=self.folder,
            system="s",
            redact=self.redact,
            skills=[],
            mcp=McpManager(self.folder, {}),
            make_tools=lambda: Tools([self.tools], lambda text: None, nothing, research),
            make_provider=lambda settings: self.provider,
            make_guard=Guard,
            save=save,
            load=lambda id: self.sessions.load(id)[0],
            profiles=lambda: self.profiles,
            tasks=self.tasks,
            about=self.about,
            security_log=SecurityLog(folder / "security.log"),
            publish=publish,
            day_note=lambda: "",
            typed_part=lambda text: text.partition("\n\n(Note from Dalal")[0],
        )
        self.gateway = Gateway(
            Outside(lambda: self.settings, lambda name, settings: secrets or {}),
            self.backend,
            self.store,
            self.audit,
            **{"build": build, "pause": 0.01, "health_seconds": 0.05, **options},
        )

    @property
    def app(self) -> MemoryApp:
        return self.apps[-1]

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[Rig]:
        task = asyncio.create_task(self.gateway.run())
        try:
            await until(lambda: task.done() or "connected" in self.gateway.states().values())
            if task.done():
                task.result()
            yield self
        finally:
            self.gateway.stop()
            await asyncio.wait_for(task, 20)

    def message(self, text: str, user: str = OWNER, **fields: Any) -> InboundMessage:
        given = {
            "channel": "telegram",
            "account_id": "bot",
            "user_id": user,
            "chat_id": user,
            "message_id": str(next(_IDS)),
            "text": text,
            **fields,
        }
        return InboundMessage.model_validate(given)

    async def write(self, text: str, user: str = OWNER, **fields: Any) -> None:
        """Send a message, and wait for all work to end."""
        await self.app.handle_incoming(self.message(text, user, **fields))
        await self.settle()

    async def settle(self) -> None:
        await until(lambda: not self.gateway._work)

    async def asked(self) -> str:
        """Wait for a question, and return its number."""
        await until(lambda: "/approve" in self.app.said())
        return str(re.findall(r"/approve ([0-9a-f]{8})", self.app.said())[-1])

    def events(self) -> list[str]:
        return [str(e["event"]) for e in self.audit.last(1000)]


async def until(true: Callable[[], object], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.01)


def web() -> Webhooks:
    return Webhooks("127.0.0.1", 0)
