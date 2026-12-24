"""What a scheduled task may do. Nobody is there to ask, so the user chose its tools before."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from dalal.core.ports import Decision, ToolCheck, ToolRequest, ToolResult, ToolSource, ToolSpec
from dalal.mcp.lookup import CALL, LOOK_UP

_ALWAYS = "load_skill"
"""Only reads instructions that the user has put there or trusted."""
ALL = "__*"
"""Ends the name of an MCP server when all of its tools are meant."""


class Chosen:
    """The tools chosen for a task. Everything else is refused, and so are other folders."""

    def __init__(self, tools: Iterable[str]) -> None:
        self._tools = frozenset(tools)
        self.refused: list[str] = []

    def uses_server(self, name: str) -> bool:
        return any(tool.startswith(f"{name}__") for tool in self._tools)

    def permits(self, tool: str) -> bool:
        server, separator, _ = tool.partition("__")
        whole = f"{server}{ALL}" in self._tools if separator else False
        return whole or tool in self._tools or tool == _ALWAYS

    async def approve(self, request: ToolRequest) -> Decision:
        """Implements Approver. For a call through `mcp_call`, the real tool counts."""
        name = request.check.session_key if request.name == CALL else request.name
        if request.finding is not None:
            return Decision.NO  # the log says why, and the result of the task too
        if request.name == LOOK_UP:
            return Decision.YES  # it only describes the tools
        if self.permits(name) and not request.check.outside_paths:
            return Decision.YES
        why = f"{name} outside the folder" if request.check.outside_paths else name
        if why not in self.refused:
            self.refused.append(why)
        return Decision.NO

    def only(self, sources: Sequence[ToolSource]) -> list[ToolSource]:
        """The same sources, but the model does not see the other tools."""
        return [_Filtered(source, self) for source in sources]

    def shows(self, tool: str) -> bool:
        return self.permits(tool) or (
            tool in (CALL, LOOK_UP) and any("__" in name for name in self._tools)
        )


class _Filtered:
    """Implements ToolSource."""

    def __init__(self, source: ToolSource, chosen: Chosen) -> None:
        self._source, self._chosen = source, chosen

    async def list_tools(self) -> list[ToolSpec]:
        return [t for t in await self._source.list_tools() if self._chosen.shows(t.name)]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return await self._source.check(name, args)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        return await self._source.call(name, args, allowed_paths=allowed_paths)
