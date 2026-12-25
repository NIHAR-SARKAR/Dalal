"""Runs the chat apps side by side, and brings their messages to the agent and back."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any

from dalal.connect.access import Access, RateLimit
from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.audit import AuditLog
from dalal.connect.commands import Commands, Request
from dalal.connect.config import LABELS, ConnectSettings
from dalal.connect.conversations import Backend, Conversations
from dalal.connect.models import Address, ConnectError, InboundMessage, SetupError
from dalal.connect.outlet import Outlet
from dalal.connect.registry import WEBHOOKS, adapter_class
from dalal.connect.store import ConnectStore, Refused
from dalal.connect.webhooks import Webhooks
from dalal.scheduler.runner import Runner
from dalal.scheduler.store import Run, ScheduleError, Task
from dalal.storage.config import ConfigError

BEAT = 1.0
MAX_TEXT = 20_000
MAX_WAITING = 200
"""Messages in the works at once, for all chats together."""
TOO_OLD = 3600.0
"""Seconds. What was sent while no gateway ran is not done unasked long afterwards."""
_CONNECT_SECONDS = 60.0
_HEALTH_SECONDS = 30.0
_FAILURES = 3
_LONGEST_PAUSE = 300.0
_STOP_SECONDS = 15.0

Build = Callable[[str, Context], BaseChannelAdapter]


def build_adapter(name: str, context: Context) -> BaseChannelAdapter:
    return adapter_class(name)(context)


@dataclass
class Outside:
    """How the gateway reaches settings and secrets, which may change while it runs."""

    read: Callable[[], ConnectSettings]
    secrets: Callable[[str, ConnectSettings], Mapping[str, str]]
    """The tokens of one chat app. Raises SetupError if one is missing."""


class Keeper:
    """Keeps one chat app connected. Whatever goes wrong here stays here."""

    def __init__(
        self,
        name: str,
        build: Callable[[], BaseChannelAdapter],
        audit: AuditLog,
        redact: Callable[[str], str],
        *,
        pause: float = 1.0,
        health_seconds: float = _HEALTH_SECONDS,
    ) -> None:
        self.name, self.state = name, "starting"
        self.adapter: BaseChannelAdapter | None = None
        self._build, self._audit, self._redact = build, audit, redact
        self._first_pause, self._health_seconds = pause, health_seconds
        self._again = asyncio.Event()

    def restart(self) -> None:
        self._again.set()

    async def run(self) -> None:
        pause = self._first_pause
        while True:
            self._again.clear()
            adapter: BaseChannelAdapter | None = None
            began = time.monotonic()
            final = False
            try:
                adapter = self._build()
                async with asyncio.timeout(_CONNECT_SECONDS):
                    await adapter.connect()
                self.adapter = adapter
                self._say("connected")
                began = time.monotonic()
                await self._watch(adapter)
                self._say("restarting" if self._again.is_set() else "reconnecting")
            except SetupError as exc:
                final = True
                self._say("failed", str(exc))
            except TimeoutError:
                self._say("reconnecting", "It did not answer in time.")
            except Exception as exc:  # one app must never stop the others
                known = str(exc) if isinstance(exc, ConnectError) else ""
                self._say("reconnecting", known or f"{type(exc).__name__}")
            finally:
                connected = self.adapter is not None
                self.adapter = None
                if adapter is not None:
                    with contextlib.suppress(Exception):
                        async with asyncio.timeout(_STOP_SECONDS):
                            await adapter.disconnect()
            if connected and time.monotonic() - began > _HEALTH_SECONDS:
                pause = self._first_pause
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(None if final else pause):
                    await self._again.wait()
                    pause = self._first_pause
                    continue
            pause = min(pause * 2, _LONGEST_PAUSE)

    async def _watch(self, adapter: BaseChannelAdapter) -> None:
        """Returns when the app has to be connected again."""
        failures = 0
        while failures < _FAILURES:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._health_seconds):
                    await self._again.wait()
                    return
            try:
                async with asyncio.timeout(self._health_seconds):
                    healthy = await adapter.health_check()
            except Exception:  # perhaps only this question failed
                failures += 1
                continue
            if not healthy:
                return
            failures = 0

    def _say(self, state: str, problem: str = "") -> None:
        problem = self._redact(problem)
        self.state = f"{state}: {problem}" if problem else state
        self._audit.add(state, app=self.name, problem=problem)


class Gateway:
    """Implements Listener for scheduled tasks."""

    def __init__(
        self,
        outside: Outside,
        backend: Backend,
        store: ConnectStore,
        audit: AuditLog,
        *,
        build: Build = build_adapter,
        web: Webhooks | None = None,
        only: str = "",
        pause: float = 1.0,
        health_seconds: float = _HEALTH_SECONDS,
    ) -> None:
        self._outside, self.backend, self.store, self.audit = outside, backend, store, audit
        self.settings = outside.read()
        self._only = only
        self.access = Access(self.settings)
        self.desk = Conversations(backend, store, self.access, audit)
        self.commands = Commands()
        self.web = web or Webhooks(self.settings.webhook.host, self.settings.webhook.port)
        self.keepers: dict[str, Keeper] = {}
        self.id = secrets.token_hex(8)
        self._build = build
        self._pause, self._health_seconds = pause, health_seconds
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._work: set[asyncio.Task[None]] = set()
        self._stop = asyncio.Event()
        self._closing = False
        self._limits = self._make_limits()
        self._refusals = RateLimit(1, 3600)
        self._runner = Runner(backend.tasks, self)

    def _make_limits(self) -> tuple[RateLimit, RateLimit]:
        """For messages, and for saying that there were too many."""
        return RateLimit(self.settings.messages_per_minute), RateLimit(1)

    # --- life ---

    async def run(self) -> None:
        """Until `stop`, or until another program orders it. Raises SetupError at the start."""
        names = self._wanted()
        if not names:
            raise SetupError("No chat app is turned on. Add one with `dalal connect add NAME`.")
        if not self.store.begin(self.id, self._state(), time.time()):
            raise SetupError(
                "Dalal Connect runs already. See `dalal connect status`, or stop it with "
                "`dalal connect stop`."
            )
        self.audit.add("started", folder=self.backend.folder.name)
        jobs: list[asyncio.Task[None]] = []
        try:
            for name in names:
                await self._open(name)
            jobs = [
                asyncio.create_task(work)
                for work in (self._beat(), self._runner.run(), self._tell_results(), self._tidy())
            ]
            await self._stop.wait()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await self._shut()

    def stop(self) -> None:
        self._stop.set()

    async def _shut(self) -> None:
        """Take no more messages, let the agent finish cleanly, and only then hang up."""
        self._closing = True
        self.desk.cancel_all()
        if self._work:
            _, late = await asyncio.wait(self._work, timeout=_STOP_SECONDS)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        for name in list(self._watchers):
            await self._hang_up(name)
        await self.web.stop()
        await self.desk.close()
        with contextlib.suppress(ConnectError):
            self.store.end(self.id)
        self.audit.add("stopped")

    def _wanted(self) -> list[str]:
        return [n for n in self.settings.active() if self._only in ("", n)]

    async def _open(self, name: str) -> None:
        if name in WEBHOOKS and not self.web.running:
            try:
                adapter_class(name)  # says what to install, if that is what is missing
                await self.web.start()
            except SetupError as exc:
                self.audit.add("failed", app="webhooks", problem=str(exc))

        def build() -> BaseChannelAdapter:
            channel = self.settings.channel(name)
            if problems := channel.problems():
                raise SetupError(f"{LABELS[name]}: {'; '.join(problems)}.")
            if name in WEBHOOKS and not self.web.running:
                raise SetupError(
                    f"The web server does not run on {self.web.host}:{self.web.port}. "
                    "`dalal connect logs` says why."
                )
            context = Context(
                channel,
                self._outside.secrets(name, self.settings),
                self.deliver,
                self.web if name in WEBHOOKS else None,
                self.settings.max_file_mb * 1_000_000,
                self.commands.names,
                lambda problem: self.audit.add("problem", app=name, problem=problem),
            )
            return self._build(name, context)

        self.keepers[name] = keeper = Keeper(
            *(name, build, self.audit, self.backend.redact),
            pause=self._pause,
            health_seconds=self._health_seconds,
        )
        self._watchers[name] = asyncio.create_task(keeper.run())

    async def _hang_up(self, name: str) -> None:
        watcher = self._watchers.pop(name)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        del self.keepers[name]

    async def _beat(self) -> None:
        """Tell other programs how it goes, and do what they ask for."""
        problem = ""
        while True:
            try:
                orders = self.store.beat(self.id, self._state(), time.time())
                problem = ""
            except ConnectError as exc:
                if str(exc) != problem:
                    problem = str(exc)
                    self.audit.add("problem", problem=problem)
                orders = []
            if orders is None:  # it slept so long that another one has started
                self.audit.add("replaced by another gateway")
                self.stop()
                return
            for order in orders:
                await self._obey(order)
            await asyncio.sleep(BEAT)

    async def _obey(self, order: str) -> None:
        what, _, name = order.partition(" ")
        if what == "stop":
            self.stop()
        elif what in ("reload", "restart"):
            await self.reload()
            for keeper in self.keepers.values():
                if what == "restart" and name in ("", keeper.name):
                    keeper.restart()

    async def reload(self) -> None:
        """Read the settings again. Who was taken off the list is stopped at once."""
        try:
            settings = self._outside.read()
        except ConfigError as exc:
            self.audit.add("problem", problem=f"The settings stay as they were: {exc}")
            return
        self.settings = self.access.settings = settings
        self._limits = self._make_limits()
        self.desk.stop_strangers()
        wanted = self._wanted()
        for name in [n for n in self._watchers if n not in wanted]:
            await self._hang_up(name)
        for name in wanted:
            if name not in self._watchers:
                await self._open(name)

    def _state(self) -> dict[str, Any]:
        return {
            "folder": str(self.backend.folder),
            "apps": self.states(),
            "working": self.desk.working,
        }

    def states(self) -> dict[str, str]:
        return {name: keeper.state for name, keeper in self.keepers.items()}

    async def _tidy(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.desk.drop_idle()

    # --- messages ---

    def outlet(self, to: Address) -> Outlet:
        def adapter() -> BaseChannelAdapter | None:
            keeper = self.keepers.get(to.channel)
            return keeper.adapter if keeper is not None else None

        return Outlet(to, adapter)

    async def deliver(self, message: InboundMessage) -> None:
        """Every message of every app comes through here first. Returns at once."""
        who = message.address
        if self._closing or not message.message_id:
            return
        trigger = self.settings.channel(message.channel).group_trigger
        if message.is_group and trigger == "mention_only" and not message.addressed:
            return
        if (problem := self.access.problem(message)) is not None:
            self._refuse(message, problem)
            return
        now = time.time()
        if not self.store.claim("\x1f".join((*_place(who), message.message_id)), now):
            return
        if len(self._work) >= MAX_WAITING:
            self.audit.add("dropped", who, problem="too many messages at once")
            return
        self._start(self._handle(message, now))

    def _refuse(self, message: InboundMessage, problem: str) -> None:
        """Remember who it was, so that the owner can add them. Said once an hour at most."""
        who = message.address
        if not self._refusals.allows((who.channel, who.user_id, who.chat_id)):
            return
        self.audit.add("refused", who, problem=problem)
        group = message.chat_id if message.is_group else ""
        self.store.refuse(
            Refused(who.channel, who.user_id, message.username[:60], group, problem, time.time())
        )
        if not message.is_group and problem == "the user is not allowed":
            text = f"I only talk to people my owner has added. Your id here is {who.user_id}"
            self._start(self._say(self._answer_to(message), text))

    def _start(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._work.add(task)
        task.add_done_callback(self._work.discard)

    def _answer_to(self, message: InboundMessage) -> Outlet:
        outlet = self.outlet(message.address)
        outlet.metadata = message.metadata
        return outlet

    async def _say(self, outlet: Outlet, text: str, reply_to: str = "") -> None:
        try:
            await outlet.send(self.backend.redact(text), plain=True, reply_to=reply_to)
        except ConnectError as exc:
            self.audit.add("undelivered", outlet.to, problem=str(exc))

    async def _handle(self, message: InboundMessage, now: float) -> None:
        who, outlet = message.address, self._answer_to(message)
        prefix = self.settings.channel(message.channel).command_prefix
        message.text = message.text.replace("\0", "")
        command = self.commands.read(message.text, prefix)
        try:
            allowed, told = self._limits
            stops = command is not None and command[0] in ("cancel", "reject")
            if not stops and not allowed.allows(_place(who)):
                if told.allows(_place(who)):
                    await self._say(outlet, "That is too fast for me. Wait a minute.")
                return
            if len(message.text) > MAX_TEXT:
                await self._say(outlet, "That message is too long. Send it as a file.")
                return
            if now - message.timestamp > TOO_OLD:
                await self._say(outlet, "I was not running when you wrote this. Send it again.")
                return
            if command is not None:
                request = Request(message, self.desk, self.states)
                await self._say(
                    outlet, await self.commands.run(request, *command), message.message_id
                )
                return
            await self.desk.send(self.desk.of(message), message, outlet)
        except (ConnectError, ConfigError) as exc:
            self.audit.add("problem", who, problem=str(exc))
            await self._say(outlet, self._apology(exc))
        except Exception as exc:  # what it says may hold paths or keys, so only the log gets it
            self.audit.add("failed", who, problem=f"{type(exc).__name__}: {exc}")
            await self._say(outlet, self._apology(exc))

    @staticmethod
    def _apology(problem: Exception) -> str:
        if isinstance(problem, ConfigError):
            return "The model is not set up properly. Its owner finds more with `dalal doctor`."
        return "Something went wrong inside Dalal. Its owner finds more in `dalal connect logs`."

    # --- scheduled tasks ---

    async def _tell_results(self) -> None:
        """Send the answers of tasks to whoever planned them, also if another Dalal ran them."""
        while True:
            await asyncio.sleep(3)
            with contextlib.suppress(ScheduleError, ConnectError):
                await self.tell_results()

    async def tell_results(self) -> None:
        links = await asyncio.to_thread(self.store.tasks)
        if not links:
            return
        latest = await asyncio.to_thread(self.backend.tasks.latest)
        names = {t.id: t.name for t in await asyncio.to_thread(self.backend.tasks.list)}
        for id, (who, told) in links.items():
            run = latest.get(id)
            if id not in names:
                self.store.unlink_task(id)
                continue
            keeper = self.keepers.get(who.channel)
            if run is None or run.id == told or run.status == "running":
                continue
            if keeper is None or keeper.adapter is None:
                continue  # it is told when the app is connected again
            self.store.told(id, run.id)
            if not self.access.knows(who):
                continue
            head = {"done": "", "missed": " was missed"}.get(run.status, " failed")
            text = f"Task {names[id]}{head}\n\n{run.result}".strip()
            try:
                await self.outlet(who).send(self.backend.redact(text))
            except ConnectError as exc:
                self.audit.add("undelivered", who, problem=str(exc))

    def started(self, task: Task) -> None:
        self.audit.add("task started", task=task.name)

    def finished(self, task: Task, run: Run) -> None:
        self.audit.add("task ended", task=task.name, status=run.status)

    def missed(self, task: Task) -> None:
        self.audit.add("task missed", task=task.name)

    def failed(self, problem: str) -> None:
        self.audit.add("problem", app="scheduler", problem=problem)


def _place(who: Address) -> tuple[str, ...]:
    return who.channel, who.account_id, who.chat_id, who.user_id
