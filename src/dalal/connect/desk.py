"""The tools `scheduler`, `remember` and `research` in a chat app.

In the terminal they ask with forms. Here a change is a question like that about any other call:
`check` works out exactly what would happen and shows it, and `call` does that and nothing else.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dalal.connect.models import Address, ConnectError
from dalal.connect.tasks import Tasks
from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.research.model import ResearchError
from dalal.research.tool import NAME as RESEARCH
from dalal.research.tool import ResearchArgs, ResearchTools
from dalal.research.tool import parse_args as parse_research
from dalal.scheduler.store import ScheduleError, Task
from dalal.scheduler.tool import NAME as SCHEDULER
from dalal.scheduler.tool import SchedulerArgs, SchedulerTools
from dalal.scheduler.tool import parse_args as parse_schedule
from dalal.scheduler.when import describe, moment_text, next_after
from dalal.storage.about import PLACES, USER, AboutError
from dalal.tools.memory import NAME as REMEMBER
from dalal.tools.memory import MemoryArgs, MemoryTools
from dalal.tools.memory import parse_args as parse_memory

if TYPE_CHECKING:
    from dalal.connect.conversations import Conversation, Conversations

_KEPT = 20
_OPEN = "It runs only while Dalal is open, such as now. Its answer comes to this chat."


@dataclass(frozen=True)
class Finished:
    """A research that is done: what the model learns, and the report."""

    text: str
    report: Path | None


Research = Callable[[ResearchArgs], Awaitable[Finished]]
_Work = Callable[[], Awaitable[ToolResult]]


class DeskTools:
    """Implements ToolSource for one conversation."""

    def __init__(self, desk: Conversations, research: Research | None) -> None:
        self._desk, self._research = desk, research
        self.conversation: Conversation | None = None
        self._ready: dict[str, _Work] = {}
        """What was shown, until it is done."""

    async def list_tools(self) -> list[ToolSpec]:
        scheduler, memory, research = SchedulerTools(), MemoryTools(), ResearchTools()
        scheduler.arrange = memory.ask = _never  # they only describe themselves here
        if self._research is not None:
            research.start = _never
        found = [s for x in (scheduler, memory, research) for s in await x.list_tools()]
        return [replace(spec, risk=Risk.EXECUTE) for spec in found]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        try:
            if name == SCHEDULER:
                check, work = await self._schedule(parse_schedule(args))
            elif name == REMEMBER:
                check, work = self._remember(parse_memory(args))
            elif name == RESEARCH:
                check, work = self._study(parse_research(args))
            else:
                raise ToolInputError(f"unknown tool: {name}")
        except (ScheduleError, AboutError) as exc:
            raise ToolInputError(str(exc)) from exc
        self._ready[_key(name, args)] = work
        while len(self._ready) > _KEPT:
            del self._ready[next(iter(self._ready))]
        return check

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        work = self._ready.pop(_key(name, args), None)
        if work is None:  # never do what nobody saw
            return ToolResult("Not done. Try again.", is_error=True)
        try:
            return await work()
        except (ScheduleError, AboutError, ResearchError) as exc:
            return ToolResult(f"Not done: {exc}", is_error=True)

    def _who(self, command: str = "") -> Address:
        if self.conversation is None or self.conversation.turn is None:
            raise ToolInputError("nobody is there")
        who = self.conversation.turn.message.address
        if command and not self._desk.access.may_use(who, command):
            raise ToolInputError("this person may not use scheduled tasks")
        return who

    # --- scheduler ---

    async def _schedule(self, args: SchedulerArgs) -> tuple[ToolCheck, _Work]:
        tasks = Tasks(self._desk, self._who("task"))
        if args.action == "list":

            async def show() -> ToolResult:
                rows = "\n".join(tasks.rows()) or "Nothing is scheduled."
                hint = "" if tasks.is_owner else "\n(Only the tasks of this person.)"
                return ToolResult(rows + hint)

            return ToolCheck(Risk.READ, Preview("Scheduler: list"), SCHEDULER), show
        if args.action == "add":
            known = await self._known()
            new = tasks.draft(args.request, args.when, args.task)
            if args.tools:
                new = new.model_copy(update={"tools": tasks.tools(args.tools, known)})

            async def add() -> ToolResult:
                saved = tasks.add(new)
                due = moment_text(saved.next_run) if saved.next_run else "never"
                return ToolResult(f"{saved.name} is scheduled. Next: {due}. {_OPEN}")

            return _asks("plan the task", new, known), add
        if not args.task:
            raise ScheduleError("Say which task. The action list shows them.")
        task = tasks.find(args.task)
        if args.action == "delete":

            async def delete() -> ToolResult:
                tasks.delete(task)
                return ToolResult(f"{task.name} was deleted.")

            return _asks("delete the task", task, {}), delete
        changes: dict[str, object] = {}
        known = await self._known()
        if args.action in ("on", "off"):
            changes["active"] = args.action == "on"
        else:
            if args.request:
                changes["request"] = args.request
            if args.when:
                changes |= {"plan": tasks.plan(args.when), "active": True}
            if args.tools:
                changes["tools"] = tasks.tools(args.tools, known)
            if not changes:
                raise ScheduleError("Say what to change: request, when or tools.")

        async def change() -> ToolResult:
            saved = tasks.change(task.id, **changes)
            due = f"Next: {moment_text(saved.next_run)}." if saved.next_run else "It is off."
            return ToolResult(f"{saved.name} is changed. {due}")

        what = {"on": "turn on", "off": "turn off"}.get(args.action, "change")
        return _asks(f"{what} the task", task.model_copy(update=changes), known), change

    async def _known(self) -> dict[str, Risk]:
        """Tools that a scheduled task could use."""
        assert self.conversation is not None
        own = {SCHEDULER, REMEMBER, LOOK_UP, CALL}
        sources = [*self.conversation.tools.sources, *self._desk.backend.mcp.sources()]
        return {s.name: s.risk for x in sources for s in await x.list_tools() if s.name not in own}

    # --- remember ---

    def _remember(self, args: MemoryArgs) -> tuple[ToolCheck, _Work]:
        who, about = self._who(), self._desk.backend.about
        if not self._desk.access.is_owner(who):
            raise ToolInputError("only the owner of this computer can change what is remembered")
        if args.action == "ask":
            raise ToolInputError("ask the user here what to save, then use the action add")
        if args.action == "forget":
            found = about.find(args.text)
            if not found:
                raise ToolInputError(f"nothing like that is saved. Known: {about.known() or '-'}")

            async def forget() -> ToolResult:
                about.drop(found)
                return ToolResult("Forgotten.")

            return _question(REMEMBER, "forget this", "\n".join(x for _, x in found)), forget
        lines = [about.clean(x).removeprefix("- ") for x in args.text.splitlines() if x.strip()]
        name = PLACES[args.where]
        for line in lines:
            about.check_secret(line)
            if name == USER and not line.partition(":")[2].strip():
                raise ToolInputError("write each detail with its name, such as 'Name: Asha'")

        async def save() -> ToolResult:
            for line in lines:
                about.add(name, line)
            return ToolResult(
                "Saved. New chats in the terminal know it at once, chats here after the next "
                "start of Dalal Connect."
            )

        return _question(REMEMBER, f"keep this for all chats ({name})", "\n".join(lines)), save

    # --- research ---

    def _study(self, args: ResearchArgs) -> tuple[ToolCheck, _Work]:
        self._who()
        start = self._research
        if start is None:
            raise ToolInputError("there is no web here")
        given = args.model_dump(include={"rounds", "words", "format"}, exclude_none=True)
        body = [args.topic, args.description, *(f"{k}: {v}" for k, v in given.items())]
        body.append("This takes some minutes, and about 20,000 tokens or more for each round.")

        async def study() -> ToolResult:
            done = await start(args)
            text = done.text
            turn = self.conversation.turn if self.conversation else None
            if done.report is not None and turn is not None and turn.outlet.takes_files:
                try:
                    await turn.outlet.file(done.report)
                    text += "\n\n(The report was sent to this chat as a file.)"
                except ConnectError:
                    text += "\n\n(The report could not be sent as a file.)"
            return ToolResult(text, is_news=True)

        return _question(RESEARCH, "start a research", "\n\n".join(filter(None, body))), study


async def _never(args: object) -> str:
    raise AssertionError("this only makes the tool describe itself")


def _key(name: str, args: dict[str, Any]) -> str:
    return json.dumps([name, args], sort_keys=True, default=str)


def _question(tool: str, title: str, body: str) -> ToolCheck:
    """Asked about in every mode, like in the terminal."""
    return ToolCheck(Risk.EXECUTE, Preview(title, body), tool, always_ask=True)


def _asks(what: str, task: Task, known: dict[str, Risk]) -> ToolCheck:
    """All of the task as it will be, because nobody is asked again when it runs."""
    lines = [f"When: {describe(task.plan)}"]
    if task.active and (first := next_after(task.plan, task.created)) is not None:
        lines.append(f"First time: {moment_text(first)}") if what.startswith("plan") else None
    lines += [f"First runs: {call}" for call in task.calls]
    if task.request:
        lines.append(f"Does: {task.request}")
        lines.append(f"May use: {', '.join(task.tools) or 'no tools'}")
    acting = [t for t in task.tools if known.get(t, Risk.EXECUTE) is not Risk.READ]
    if known and acting:
        lines.append(f"Careful: it will use {', '.join(acting)} without asking anybody.")
    return _question(SCHEDULER, f"{what} {task.name}", "\n".join(lines))
