"""Scripted stand-ins for the outside world."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from dalal.cli.panel import Panel, Row
from dalal.cli.prompts import Choice
from dalal.core.context import Session
from dalal.core.messages import Block, Message, TextBlock, ToolCallBlock, ToolResultBlock, Usage
from dalal.core.ports import (
    Decision,
    Preview,
    ProviderCompleted,
    ProviderEvent,
    ProviderTextDelta,
    Risk,
    StopReason,
    ToolCheck,
    ToolRequest,
    ToolResult,
    ToolSpec,
)


def reply(
    text: str = "",
    *calls: ToolCallBlock,
    stop: StopReason | None = None,
    extra: Sequence[Block] = (),
    detail: str = "",
) -> list[ProviderEvent]:
    blocks: list[Block] = [*extra]
    events: list[ProviderEvent] = []
    if text:
        blocks.append(TextBlock(text=text))
        events += [ProviderTextDelta(text[i : i + 5]) for i in range(0, len(text), 5)]
    blocks += calls
    events.append(
        ProviderCompleted(
            Message(role="assistant", blocks=tuple(blocks)),
            stop or (StopReason.TOOL_USE if calls else StopReason.END),
            Usage(input_tokens=10, output_tokens=5),
            detail,
        )
    )
    return events


def call(name: str, /, call_id: str = "c1", **args: Any) -> ToolCallBlock:
    return ToolCallBlock(id=call_id, name=name, args=args)


Step = list[ProviderEvent] | Exception | Callable[[list[Message]], list[ProviderEvent]]


class HangAfter(list[ProviderEvent]):
    """Yields its events and then waits forever."""


@dataclass
class FakeProvider:
    script: list[Step]
    requests: list[list[Message]] = field(default_factory=list)
    tools_seen: list[list[str]] = field(default_factory=list)
    allow_tools_seen: list[bool] = field(default_factory=list)
    closed: int = 0

    async def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        self.requests.append(messages)
        self.tools_seen.append([t.name for t in tools])
        self.allow_tools_seen.append(allow_tools)
        step = self.script.pop(0)
        try:
            if isinstance(step, Exception):
                raise step
            for event in step(messages) if callable(step) else step:
                await asyncio.sleep(0)
                yield event
            if isinstance(step, HangAfter):
                await asyncio.Event().wait()
        finally:
            self.closed += 1


@dataclass
class FakeTools:
    """Tools named after their risk, plus `boom` (raises) and `hang` (never returns)."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    allowed: list[frozenset[Path]] = field(default_factory=list)
    outside: frozenset[Path] = frozenset()
    output: str = "ok"
    news: frozenset[str] = frozenset()
    commands: frozenset[str] = frozenset()
    """Tools that ask every time, like `shell`. What they get as `command` is their key."""
    hanging: asyncio.Event = field(default_factory=asyncio.Event)
    cleaned_up: bool = False

    risks: ClassVar[dict[str, Risk]] = {
        "read": Risk.READ,
        "write": Risk.WRITE,
        "execute": Risk.EXECUTE,
        "boom": Risk.READ,
        "hang": Risk.READ,
    }

    async def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(n, n, {"type": "object"}, r) for n, r in self.risks.items()]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        if name in self.commands:
            key = f"{name}:{args.get('command')}"
            return ToolCheck(self.risks[name], Preview(name), key, always_ask=True)
        return ToolCheck(self.risks[name], Preview(name), name, self.outside)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        self.calls.append((name, args))
        self.allowed.append(allowed_paths)
        if name == "boom":
            raise RuntimeError("kaput")
        if name == "hang":
            self.hanging.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cleaned_up = True
        return ToolResult(self.output, is_news=name in self.news)


@dataclass
class FakeApprover:
    decision: Decision = Decision.YES
    requests: list[ToolRequest] = field(default_factory=list)

    async def approve(self, request: ToolRequest) -> Decision:
        self.requests.append(request)
        return self.decision


class HangingApprover:
    def __init__(self) -> None:
        self.asked = asyncio.Event()

    async def approve(self, request: ToolRequest) -> Decision:
        self.asked.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def assert_valid_history(session: Session) -> None:
    """Every tool call is answered, once and in order, by the very next message."""
    pending: list[str] = []
    for message in session.messages:
        assert message.blocks, "empty message"
        answered = [b.call_id for b in message.blocks if isinstance(b, ToolResultBlock)]
        assert answered == pending
        pending = [c.id for c in message.tool_calls]
    assert pending == []


class ScriptedPrompts:
    """Answers questions in order: a choice's label, key or value, typed text, or an exception.

    Typed text goes through the same check as in the terminal, and is asked for again if refused.
    """

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []
        self.offered: list[list[str]] = []
        self.refused: list[str] = []

    def _next(self, title: str) -> Any:
        self.asked.append(title)
        answer = self.answers.pop(0)
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer
        return answer

    async def select(
        self,
        title: str,
        choices: Sequence[Choice[Any]],
        *,
        help: str = "",
        default: Any = None,
        search: bool = False,
        other: Callable[[str], Any] | None = None,
    ) -> Any:
        self.offered.append([c.label for c in choices])
        answer = self._next(title)
        if answer is None:
            return choices[0].value if default is None else default
        for choice in choices:
            if answer in (choice.label, choice.key, choice.value):
                return choice.value
        assert other is not None, f"{title}: {answer!r} is not one of {self.offered[-1]}"
        return other(answer)

    async def select_many(
        self, title: str, choices: Sequence[Choice[Any]], *, help: str = "", chosen: Any = ()
    ) -> list[Any]:
        self.offered.append([c.label for c in choices])
        wanted = self._next(title)
        picked: list[Choice[Any]] = []
        for choice in choices:
            if choice.label in wanted or choice.value in wanted:
                picked += [choice] if choice.whole or not choice.inside else choice.inside
            else:
                picked += [c for c in choice.inside if c.label in wanted or c.value in wanted]
        return [c.value for c in picked]

    async def text(
        self,
        title: str,
        *,
        help: str = "",
        default: str = "",
        placeholder: str = "",
        hidden: bool = False,
        check: Callable[[str], str | None] | None = None,
    ) -> str:
        while True:
            answer = str(self._next(title)).strip() or default
            problem = check(answer) if check else None
            if problem is None:
                return answer
            self.refused.append(problem)

    async def browse(self, panel: Panel, **_: Any) -> Row | None:
        """Moves in the settings with the same keys as a user: finds a row, then Enter.

        An answer is a row that has questions, `(row, value)` to change one, or "Done".
        """
        panel.visits += 1
        while (answer := self._next("Settings")) != "Done":
            label, value = answer if isinstance(answer, tuple) else (answer, None)
            panel.type(label)
            while panel.active is not None and panel.active.label != label:
                panel.move(1)
                assert panel.index, f"{label!r} is not one of the settings"
            row = panel.active
            assert row is not None, f"{label!r} is not one of the settings"
            if value is None:
                asked = panel.enter()
                assert asked is not None, f"{label!r} asks nothing"
                panel.escape()
                return asked
            tried = 0
            while panel.value(row) != value:
                panel.enter()
                tried += 1
                assert tried < 20, f"{label!r} cannot be {value!r}"
            panel.escape()
        return None
