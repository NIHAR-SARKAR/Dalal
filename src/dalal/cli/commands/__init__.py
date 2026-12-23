"""Slash commands typed in the chat."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dalal.cli.repl import Repl

Handler = Callable[["Repl", str], Awaitable[None]]


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    handler: Handler
    options: Mapping[str, str] = field(default_factory=dict)
    """Words that can follow it, with what they do. Offered while typing."""


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def add(
        self, name: str, help: str, handler: Handler, options: Mapping[str, str] | None = None
    ) -> None:
        if name in self._commands:
            raise ValueError(f"/{name} is already defined")
        self._commands[name] = Command(name, help, handler, options or {})

    def get(self, name: str) -> Command | None:
        return self._commands.get(name)

    def __iter__(self) -> Iterator[Command]:
        return iter(sorted(self._commands.values(), key=lambda c: c.name))
