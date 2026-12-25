"""The `remember` tool: the model proposes what to keep about the user, or has them asked.

Like the scheduler's tool, it only passes on what the model understood. The front end shows the
lines and saves nothing without a yes, in every permission mode: a web page or a file could
otherwise make the model write something that is then part of every later chat.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.core.schema import slim
from dalal.tools.registry import ToolArgs

NAME = "remember"


class MemoryArgs(ToolArgs):
    action: Literal["add", "ask", "forget"] = Field(
        default="add",
        description="ask: the program asks the user and saves the answers. Use it when they want "
        "something saved but did not say what.",
    )
    text: str = Field(
        default="",
        description="add: one entry per line. forget: words of the entry. "
        "ask: what to ask for, such as Email, one per line, or empty for the usual questions.",
    )
    where: Literal["details", "memory", "style", "rules"] = Field(
        default="memory",
        description="For add. details: who the user is, written as 'Name: Asha'. style: how you "
        "should talk. rules: how you should work. memory: everything else.",
    )


class MemoryTools:
    """Implements ToolSource. Offers nothing until a front end sets `ask`."""

    def __init__(self) -> None:
        self.ask: Callable[[MemoryArgs], Awaitable[str]] | None = None

    async def list_tools(self) -> list[ToolSpec]:
        if self.ask is None:
            return []
        description = (
            "Keep something about the user for all later chats, or forget it. Use it, not a file, "
            "whenever they want their information saved, noted or remembered. The user confirms. "
            "Only what the user said, never a guess or a secret."
        )
        return [ToolSpec(NAME, description, slim(MemoryArgs.model_json_schema()), Risk.READ)]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        parsed = parse_args(args)
        return ToolCheck(Risk.READ, Preview(f"Memory: {parsed.action}", parsed.text), NAME)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        assert self.ask is not None
        return ToolResult(await self.ask(parse_args(args)), is_trusted=True)


def parse_args(args: dict[str, Any]) -> MemoryArgs:
    try:
        parsed = MemoryArgs.model_validate(args)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ToolInputError(f"invalid arguments: {problems}") from exc
    if parsed.action != "ask" and not parsed.text.strip():
        raise ToolInputError("text is empty. If you do not know what to save, use action 'ask'.")
    return parsed
