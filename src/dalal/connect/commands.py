"""Commands that work the same in every chat app. None of them asks the model."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from dalal.connect.config import LABELS, STRICTNESS
from dalal.connect.conversations import Conversation, Conversations
from dalal.connect.models import InboundMessage
from dalal.connect.tasks import Tasks
from dalal.core.permissions import MODE_HELP, Mode
from dalal.core.ports import Risk
from dalal.core.text import safe_text
from dalal.scheduler.store import ScheduleError, Task
from dalal.scheduler.when import describe, moment_text
from dalal.storage.config import ConfigError
from dalal.storage.sessions import SessionError

_WORD = re.compile(r"([a-z]+)(?:@\w+)?(?:\s+(.*))?", re.S | re.I)
_CLIP = 400


@dataclass(frozen=True)
class Request:
    message: InboundMessage
    desk: Conversations
    states: Callable[[], dict[str, str]]
    """How each chat app is doing."""

    @property
    def conversation(self) -> Conversation:
        return self.desk.of(self.message)

    @property
    def prefix(self) -> str:
        return self.desk.prefix(self.message)


Handler = Callable[[Request, str], Awaitable[str]]


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    handler: Handler


class Commands:
    def __init__(self) -> None:
        self._all: dict[str, Command] = {}
        for name, help, handler in _BUILT_IN:
            self.add(name, help, handler)

    def add(self, name: str, help: str, handler: Handler) -> None:
        if name in self._all:
            raise ValueError(f"{name} is already defined")
        self._all[name] = Command(name, help, handler)

    @property
    def names(self) -> dict[str, str]:
        return {c.name: c.help for c in self._all.values()}

    @staticmethod
    def read(text: str, prefix: str) -> tuple[str, str] | None:
        """The name and the rest, if this is a command. A path such as /etc/hosts is none."""
        text = text.strip()
        if not text.startswith(prefix):
            return None
        found = _WORD.fullmatch(text[len(prefix) :])
        return (found[1].lower(), (found[2] or "").strip()) if found else None

    async def run(self, request: Request, name: str, rest: str) -> str:
        who = request.message.address
        command = self._all.get(name)
        if command is None:
            return f"I do not know {request.prefix}{name}. Try {request.prefix}help."
        if not request.desk.access.may_use(who, name):
            request.desk.audit.add("command refused", who, command=name)
            return f"You may not use {request.prefix}{name}."
        request.desk.audit.add("command", who, command=name)
        if name == "help":
            return self._help(request)
        try:
            return await command.handler(request, rest)
        except (ConfigError, SessionError, ScheduleError) as exc:
            return str(exc)

    def _help(self, request: Request) -> str:
        access, who = request.desk.access, request.message.address
        lines = [
            f"{request.prefix}{c.name} - {c.help}"
            for c in self._all.values()
            if access.may_use(who, c.name)
        ]
        return "\n".join(["Write what you want in your own words, or use:", *lines])


async def _start(request: Request, rest: str) -> str:
    return (
        "Hello, this is Dalal. Write what you want done, in your own words. I ask you before I "
        f"change anything. {request.prefix}help lists the commands."
    )


async def _help(request: Request, rest: str) -> str:
    raise AssertionError("answered by Commands")


async def _status(request: Request, rest: str) -> str:
    found, desk = request.conversation, request.desk
    who = request.message.address
    lines = [
        f"Now: {'working' if found.turn else 'ready'}",
        f"Model: {found.provider.model}",
        f"Mode: {desk.access.mode(who, found.mode)}",
        f"Chat: {found.session.id[:8]}, {_asked(found)} messages from you",
        *(f"{LABELS[name]}: {state}" for name, state in request.states().items()),
    ]
    waiting = [p for p in desk.approvals.of(found.key) if p.who == who]
    lines += [f"Waits for your answer: {p.tool}, {p.id}" for p in waiting]
    return "\n".join(lines)


def _asked(conversation: Conversation) -> int:
    return sum(m.role == "user" and bool(m.text.strip()) for m in conversation.session.messages)


def _busy(request: Request) -> str:
    return f"I am still working. Stop me first with {request.prefix}cancel."


async def _new(request: Request, rest: str) -> str:
    found = request.conversation
    if found.busy:
        return _busy(request)
    request.desk.new_session(found)
    return f"This is a new chat. {request.prefix}resume goes back to an earlier one."


async def _resume(request: Request, rest: str) -> str:
    found, desk = request.conversation, request.desk
    if found.busy:
        return _busy(request)
    # Only the chats of this very conversation: ids of others are not even confirmed.
    chats = []
    for id in desk.store.chats(found.key):
        if id == found.session.id:
            continue
        try:
            chats.append(desk.backend.load(id))
        except SessionError:
            continue
        if len(chats) == 10:
            break
    if not chats:
        return "There is no earlier chat."
    wanted = rest.lower()
    if not wanted:
        rows = [f"{s.id[:8]} - {_clip(desk.backend.typed_part(s.last_request), 60)}" for s in chats]
        return "\n".join([f"Go on with one: {request.prefix}resume ID", *rows])
    fitting = [s for s in chats if len(wanted) >= 4 and s.id.startswith(wanted)]
    if len(fitting) != 1:
        return f"There is no such chat. {request.prefix}resume lists them."
    desk.new_session(found, fitting[0])
    asked = _clip(desk.backend.typed_part(fitting[0].last_request))
    return f"Back in chat {fitting[0].id[:8]}. You asked: {asked}"


async def _cancel(request: Request, rest: str) -> str:
    return "Stopping." if request.conversation.cancel() else "There is nothing to stop."


async def _model(request: Request, rest: str) -> str:
    found, desk = request.conversation, request.desk
    names = desk.backend.profiles()
    if not rest:
        lines = [f"Model: {found.provider.model}"]
        if names:
            lines.append(f"Change it with {request.prefix}model NAME:")
            lines += [f"{name} - {p.model}" for name, p in names.items()]
        return "\n".join(lines)
    if found.busy:
        return _busy(request)
    name = next((n for n in names if n.lower() == rest.lower()), None)
    if name is None:
        return f"There is no saved model called that. {request.prefix}model lists them."
    await desk.use_profile(found, name)
    return f"Now using {name} ({found.provider.model}) in this chat."


async def _mode(request: Request, rest: str) -> str:
    found, access = request.conversation, request.desk.access
    who = request.message.address
    most = access.most(who)
    open_to = STRICTNESS[: STRICTNESS.index(most) + 1]
    if not rest:
        now = access.mode(who, found.mode)
        return "\n".join([f"Mode: {now}", *(f"{m} - {MODE_HELP[m]}" for m in open_to)])
    if rest.lower() not in STRICTNESS:
        return f"Choose {', '.join(open_to)}."
    wanted = Mode(rest.lower())
    if wanted not in open_to:
        request.desk.audit.add("mode refused", who, mode=wanted)
        return f"You may not use {wanted} here. The most is {most}."
    found.mode = wanted
    request.desk.remember(found)
    return f"Mode: {wanted}. It counts from your next message."


async def _tools(request: Request, rest: str) -> str:
    specs = {
        s.name: s
        for source in request.conversation.tools.sources
        for s in await source.list_tools()
    }
    off = ", ".join(sorted(request.desk.backend.settings.disabled_tools))
    hint = f"Turned off in the terminal, /settings, tab Tools: {off}" if off else ""
    if not specs:
        return hint or "There are no tools."
    marks = {Risk.READ: "reads", Risk.WRITE: "changes files", Risk.EXECUTE: "acts"}
    rows = [f"{name} - {marks[s.risk]}" for name, s in sorted(specs.items())]
    return "\n".join(filter(None, [*rows, hint]))


async def _mcp(request: Request, rest: str) -> str:
    rows = [
        # Why it failed can name paths and addresses, so that stays in the terminal.
        f"{s.name}: {f'{s.tools} tools' if s.error is None else 'not available'}"
        for s in request.desk.backend.mcp.statuses()
    ]
    return "\n".join(rows) or "There are no MCP servers."


async def _skills(request: Request, rest: str) -> str:
    rows = [f"{s.name} - {_clip(s.description, 120)}" for s in request.desk.backend.skills]
    return "\n".join(rows) or "There are no skills."


async def _history(request: Request, rest: str) -> str:
    count = min(max(int(rest), 1), 20) if rest.isdecimal() else 5
    typed, rows = request.desk.backend.typed_part, []
    for message in request.conversation.session.messages:
        if text := message.text.strip():
            mine = message.role == "user"
            rows.append(f"{'You' if mine else 'Dalal'}: {_clip(typed(text) if mine else text)}")
    return "\n\n".join(rows[-count * 2 :]) or "This chat is empty."


async def _approve(request: Request, rest: str) -> str:
    return _decide(request, rest, yes=True)


async def _reject(request: Request, rest: str) -> str:
    return _decide(request, rest, yes=False)


def _decide(request: Request, rest: str, *, yes: bool) -> str:
    if not rest:
        word = "approve" if yes else "reject"
        return f"Say which one: {request.prefix}{word} and the number from the question."
    key, who = request.conversation.key, request.message.address
    problem = request.desk.approvals.decide(rest.lower(), who, key, yes=yes)
    return problem or ("Approved, once." if yes else "Rejected.")


# --- tasks ---


async def _task(request: Request, rest: str) -> str:
    tasks = Tasks(request.desk, request.message.address)
    word, _, more = rest.partition(" ")
    word, more = word.lower(), more.strip()
    if word == "add":
        return _add_task(request, tasks, more)
    if word == "delete" and more:
        task = tasks.find(more)
        tasks.delete(task)
        return f"Deleted {task.name}."
    if word in ("on", "off") and more:
        task = tasks.change(tasks.find(more).id, active=word == "on")
        due = f" Next: {moment_text(task.next_run)}." if task.next_run else ""
        return f"{task.name} is {word}.{due}"
    if rest and rest.lower() != "list":
        return _show_task(request, tasks.find(rest))
    help = f"Plan one: {request.prefix}task add every day at 9 search the web for news about solar"
    return "\n".join([*(tasks.rows() or ["You have no tasks."]), help])


def _add_task(request: Request, tasks: Tasks, text: str) -> str:
    who = request.message.address
    if request.desk.access.mode(who, request.conversation.mode) is Mode.CHAT:
        return "Tasks need tools, and in the mode chat there are none."
    task = tasks.add(tasks.draft(text))
    due = moment_text(task.next_run) if task.next_run else "never"
    return (
        f"Planned {task.name}: {describe(task.plan)}, next {due}. The answer comes here. It can "
        "read files and the web, and change nothing."
    )


def _show_task(request: Request, task: Task) -> str:
    runs = request.desk.backend.tasks.runs(task.id)
    lines = [f"{task.name}: {describe(task.plan)}", task.summary]
    if runs:
        lines.append(f"Last run, {moment_text(runs[0].started)}, {runs[0].status}:")
        lines.append(runs[0].result or "No answer yet.")
    return "\n".join(lines)


def _clip(text: str, most: int = _CLIP) -> str:
    text = " ".join(safe_text(text).split())
    return text if len(text) <= most else f"{text[:most]}..."


_BUILT_IN: tuple[tuple[str, str, Handler], ...] = (
    ("help", "list the commands", _help),
    ("start", "say hello", _start),
    ("status", "what Dalal is doing", _status),
    ("new", "start a new chat", _new),
    ("resume", "go back to an earlier chat", _resume),
    ("cancel", "stop the work", _cancel),
    ("model", "show or change the model", _model),
    ("mode", "show or change what runs without asking", _mode),
    ("tools", "list the tools", _tools),
    ("mcp", "list the MCP servers", _mcp),
    ("skills", "list the skills", _skills),
    ("task", "plan tasks, or see their answers", _task),
    ("scheduler", "the same as task", _task),
    ("history", "show the last messages", _history),
    ("approve", "say yes to a question", _approve),
    ("reject", "say no to a question", _reject),
)
