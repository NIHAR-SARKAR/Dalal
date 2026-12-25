"""What the model of a chat sees of the tools, kept small because it goes with every request.

Tools that few chats need are only named, with a few words about each. The model looks up the rest
through the two tools that also stand for large MCP servers. Checks, approvals and labels stay
those of the real tool.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dalal.core.ports import ToolCheck, ToolInputError, ToolResult, ToolSource, ToolSpec
from dalal.core.schema import bare, brief
from dalal.mcp.lookup import CALL, LOOK_UP, LooksUp, ToolLookup

ON_DEMAND: Mapping[str, str] = {
    "web_look": "see the buttons, links and fields of the open page",
    "web_act": "click, type or choose on the open page",
    "scheduler": "the user's scheduled tasks and jobs: list, add or change them; reminders, "
    "anything to do later or repeatedly",
    "remember": "save, change or forget something about the user for all chats",
    "research": "long web research with a report, only if the user asks for that",
}
"""Tools that are only named, and what the model reads about them before it looks them up.

`web_open` is not here: given only its name, a model searched for an address and did not open it."""


SHORT: Mapping[str, str] = {
    "read_file": "Read a text file, with line numbers.",
    "write_file": "Create a file or replace all of it.",
    "edit_file": "Replace exact text that is in the file once.",
    "list_dir": "List a folder.",
    "search": "Find a regular expression in files.",
    "shell": "Run a command. The user is asked first, so do not ask in words.",
    "web_search": "Search the web with at most 8 plain words. Name your sources.",
    "web_open": "Open a web address and read the page.",
}
"""The whole description of the other tools with `tokens: low`.

They are not looked up like those above: one model then looked them up again and again, and never
used them."""


class OnDemand:
    """Implements ToolSource for all tools of a chat together."""

    def __init__(self, sources: Sequence[ToolSource], *, low: bool = False) -> None:
        self._sources = tuple(sources)
        self.low = low
        """Describe the tools as shortly as possible. May change between turns."""
        self._owners: dict[str, ToolSource] = {}

    async def list_tools(self) -> list[ToolSpec]:
        owners: dict[str, ToolSource] = {}
        specs: list[ToolSpec] = []
        lookup = ToolLookup()
        for source in self._sources:
            for spec in await source.list_tools():
                if spec.name in owners or spec.name in (LOOK_UP, CALL):
                    continue
                if spec.name in ON_DEMAND:
                    lookup.add(source, [spec], ON_DEMAND[spec.name])
                    owners[spec.name] = lookup
                    # Some models call it by its name at once, which is as good.
                    specs.append(dataclasses.replace(spec, listed=False))
                    continue
                owners[spec.name] = source
                if "__" not in spec.name:  # what an MCP server says about its tools is not changed
                    spec = self._shortened(spec)
                specs.append(spec)
            if isinstance(source, LooksUp):
                lookup.include(source.lookup)
        for spec in await lookup.list_tools():
            owners[spec.name] = lookup
            specs.append(spec)
        self._owners = owners
        return specs

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return await self._owner(name).check(*self._inside(name, args))

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        name_, args_ = self._inside(name, args)
        return await self._owner(name).call(name_, args_, allowed_paths=allowed_paths)

    def _inside(self, name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """A tool that is only named is always used through the lookup, which checks more."""
        if isinstance(self._owners.get(name), ToolLookup) and name not in (LOOK_UP, CALL):
            return CALL, {"name": name, "arguments": args}
        return name, args

    def _shortened(self, spec: ToolSpec) -> ToolSpec:
        if self.low and spec.name in SHORT:
            schema = bare(spec.input_schema)
            return dataclasses.replace(spec, description=SHORT[spec.name], input_schema=schema)
        return dataclasses.replace(spec, input_schema=brief(spec.input_schema))

    def _owner(self, name: str) -> ToolSource:
        if name not in self._owners:
            raise ToolInputError(f"unknown tool: {name}")
        return self._owners[name]
