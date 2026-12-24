"""The built-in tool source."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from dalal.core.ports import (
    Preview,
    Risk,
    ToolCheck,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from dalal.core.schema import slim
from dalal.tools.workspace import Workspace


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


ArgsT = TypeVar("ArgsT", bound=ToolArgs)


class Tool(ABC, Generic[ArgsT]):
    name: ClassVar[str]
    risk: ClassVar[Risk]
    always_ask: ClassVar[bool] = False
    """Whether the user is asked before every call, in every mode."""
    args_type: type[ArgsT]

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    @property
    @abstractmethod
    def description(self) -> str: ...

    def paths(self, args: ArgsT) -> tuple[Path, ...]:
        """Resolved paths the call will touch."""
        return ()

    def session_key(self, args: ArgsT) -> str:
        return self.name

    @abstractmethod
    async def preview(self, args: ArgsT) -> Preview: ...

    @abstractmethod
    async def run(self, args: ArgsT) -> ToolResult: ...


class BuiltinTools:
    """Implements ToolSource for a set of Tool objects."""

    def __init__(self, workspace: Workspace, tools: Iterable[Tool[Any]]) -> None:
        self._workspace = workspace
        self._tools = {tool.name: tool for tool in tools}

    async def list_tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(t.name, t.description, slim(t.args_type.model_json_schema()), t.risk)
            for t in self._tools.values()
        ]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        tool, parsed = self._parse(name, args)
        outside = self._workspace.outside(*tool.paths(parsed))
        if outside:
            # Do not open the file for a preview before the user agrees to it.
            target = ", ".join(sorted(str(p) for p in outside))
            preview = Preview(f"{name}: outside the working folder", target)
            if tool.risk is not Risk.READ:
                body = "\n".join(f"{key}: {value}" for key, value in args.items())
                preview = Preview(preview.title, f"{target}\n\n{body}")
        else:
            preview = await tool.preview(parsed)
        return ToolCheck(tool.risk, preview, tool.session_key(parsed), outside, tool.always_ask)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        tool, parsed = self._parse(name, args)
        # Resolved again here: a symlink may have changed since the check.
        if self._workspace.outside(*tool.paths(parsed)) - allowed_paths:
            raise ToolInputError("the path is outside the working folder and was not approved")
        try:
            return await tool.run(parsed)
        except (OSError, UnicodeError) as exc:
            return ToolResult(f"{type(exc).__name__}: {exc}", is_error=True)

    def _parse(self, name: str, args: dict[str, Any]) -> tuple[Tool[Any], ToolArgs]:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolInputError(f"unknown tool: {name}")
        try:
            return tool, tool.args_type.model_validate(args)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
            )
            raise ToolInputError(f"invalid arguments: {problems}") from exc
