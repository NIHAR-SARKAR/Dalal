"""Built-in tools that the user turned off. The model does not see them and cannot use them."""

from __future__ import annotations

from collections.abc import Set
from pathlib import Path
from typing import Any

from dalal.core.ports import ToolCheck, ToolInputError, ToolResult, ToolSource, ToolSpec


class Switched:
    """Implements ToolSource: another source, without the tools in `off`."""

    def __init__(self, source: ToolSource, off: Set[str]) -> None:
        self._source = source
        self._off = off  # the front end may change it between turns

    async def list_tools(self) -> list[ToolSpec]:
        return [spec for spec in await self._source.list_tools() if spec.name not in self._off]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        self._refuse(name)
        return await self._source.check(name, args)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        self._refuse(name)
        return await self._source.call(name, args, allowed_paths=allowed_paths)

    def _refuse(self, name: str) -> None:
        if name in self._off:
            raise ToolInputError(f"the user turned {name} off")
