"""The `research` tool, for the model of a chat and for scheduled tasks.

A chat shows the research and starts it only after a yes. In a task the user has agreed before.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.core.schema import slim
from dalal.research.model import MAX_ROUNDS, MAX_WORDS, MIN_WORDS, ResearchError
from dalal.tools.registry import ToolArgs

NAME = "research"


class ResearchArgs(ToolArgs):
    topic: str = Field(min_length=3, max_length=300)
    description: str = Field(default="", description="What the user wants to know, and for what.")
    rounds: int | None = Field(default=None, ge=1, le=MAX_ROUNDS)
    format: Literal["md", "txt"] | None = Field(
        default=None, description="Only if the user named one."
    )
    words: int | None = Field(
        default=None, ge=MIN_WORDS, le=MAX_WORDS, description="Only a number that the user said."
    )


_NUMBERS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_FORMAT_WORDS = {"md": r"md|markdown", "txt": r"txt|text"}


def only_named(args: ResearchArgs, request: str) -> ResearchArgs:
    """Without the settings that the user did not write. Models add some of their own, and where
    nobody confirms them, more rounds would cost the user tokens without a word."""
    said = re.sub(r"(?<=\d)[,.](?=\d{3})", "", request.lower())

    def named(pattern: str) -> bool:
        return re.search(rf"\b({pattern})\b", said) is not None

    left_out: dict[str, None] = {}
    if args.rounds and not named(rf"({args.rounds}|{_NUMBERS[args.rounds - 1]})[ -]rounds?"):
        left_out["rounds"] = None
    if args.words and not named(rf"{args.words}[ -]words?"):
        left_out["words"] = None
    if args.format and not named(_FORMAT_WORDS[args.format]):
        left_out["format"] = None
    return args.model_copy(update=left_out)


Start = Callable[[ResearchArgs], Awaitable[str]]


def research_spec() -> ToolSpec:
    description = (
        "Thorough web research in rounds with checked facts and a report file. Takes minutes. "
        "Only if the user asks for research or a report; else use web_search. Leave out "
        "settings they did not name."
    )
    return ToolSpec(NAME, description, slim(ResearchArgs.model_json_schema()), Risk.READ)


class ResearchTools:
    """Implements ToolSource. Offers nothing until a front end sets `start`."""

    def __init__(self) -> None:
        self.start: Start | None = None

    async def list_tools(self) -> list[ToolSpec]:
        return [] if self.start is None else [research_spec()]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return ToolCheck(Risk.READ, Preview("Research", parse_args(args).topic), NAME)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        assert self.start is not None
        try:
            return ToolResult(await self.start(parse_args(args)), is_news=True)
        except ResearchError as exc:
            return ToolResult(str(exc), is_error=True, is_news=True)


def parse_args(args: dict[str, Any]) -> ResearchArgs:
    try:
        return ResearchArgs.model_validate(args)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ToolInputError(f"invalid arguments: {problems}") from exc
