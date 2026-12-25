"""The `scheduler` tool: turns what the user says in a chat into a task.

It only passes on what the model understood. The front end asks for what is missing, shows the
task, and saves nothing without a yes, in every permission mode.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.core.schema import slim
from dalal.tools.registry import ToolArgs

NAME = "scheduler"


class SchedulerArgs(ToolArgs):
    action: Literal["add", "list", "update", "delete", "on", "off"]
    task: str = Field(default="", description="Name of the task. Optional for add.")
    request: str = Field(default="", description="What to do then, as a full instruction.")
    when: str = Field(
        default="",
        description="In English: 'every weekday at 9:00', 'in 20 minutes', '2026-12-31 14:00'.",
    )
    tools: list[str] = Field(
        default_factory=list, description="Tools it needs. server__* for a whole MCP server."
    )


Arrange = Callable[[SchedulerArgs], Awaitable[str]]


class SchedulerTools:
    """Implements ToolSource. Offers nothing until a front end sets `arrange`."""

    def __init__(self) -> None:
        self.arrange: Arrange | None = None

    async def list_tools(self) -> list[ToolSpec]:
        if self.arrange is None:
            return []
        description = (
            "Do something later or repeatedly: reminders, checks, reports. Dalal runs the request "
            "by itself at that time. The user is asked for what is missing and confirms, so call "
            "this at once and leave out what they did not say."
        )
        return [ToolSpec(NAME, description, slim(SchedulerArgs.model_json_schema()), Risk.READ)]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        parsed = parse_args(args)
        title = " ".join(filter(None, [f"Scheduler: {parsed.action}", parsed.task]))
        return ToolCheck(Risk.READ, Preview(title), NAME)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        assert self.arrange is not None
        return ToolResult(await self.arrange(parse_args(args)), is_trusted=True)


def parse_args(args: dict[str, Any]) -> SchedulerArgs:
    try:
        return SchedulerArgs.model_validate(args)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ToolInputError(f"invalid arguments: {problems}") from exc
