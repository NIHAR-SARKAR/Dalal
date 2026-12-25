"""Two small tools that stand for many others, whose descriptions would go with every request.

They stand for the tools of large MCP servers, and in a chat also for some of Dalal's own
(`tools/on_demand.py`). The model sees only the names. It asks for the details of a
tool when it needs that tool, and then calls it through `mcp_call`. The two never change, so neither
does the list of tools of a chat.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dalal.core.ports import (
    Preview,
    Risk,
    ToolCheck,
    ToolInputError,
    ToolResult,
    ToolSource,
    ToolSpec,
)

LOOK_UP = "mcp_tools"
CALL = "mcp_call"
FEW_CHARS = 2_000
"""A server whose descriptions are shorter than this in all is not worth looking up."""


def size(specs: Sequence[ToolSpec]) -> int:
    """Roughly what they add to a request, in characters. A token is about four."""
    return sum(len(s.name) + len(s.description) + len(_compact(s.input_schema)) for s in specs)


class ToolLookup:
    """Implements ToolSource for the tools of several servers, and for some of Dalal's own."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._owners: dict[str, ToolSource] = {}
        self._about: dict[str, str] = {}
        """A few words about Dalal's own tools, whose names alone do not say enough."""

    def add(self, source: ToolSource, specs: Sequence[ToolSpec], about: str = "") -> None:
        for spec in specs:
            self._specs[spec.name] = spec
            self._owners[spec.name] = source
            if about:
                self._about[spec.name] = about

    def include(self, other: ToolLookup) -> None:
        self._specs |= other._specs
        self._owners |= other._owners
        self._about |= other._about

    async def list_tools(self) -> list[ToolSpec]:
        if not self._specs:
            return []
        servers: dict[str, list[str]] = {}
        for name in self._specs:
            if name in self._about:
                continue
            server, _, tool = name.partition("__")
            servers.setdefault(server, []).append(tool)
        names = "\n".join(
            [
                *(f"{name}: {about}" for name, about in self._about.items()),
                *(f"MCP server {server}: {', '.join(tools)}" for server, tools in servers.items()),
            ]
        )
        example = next(iter(self._specs))
        return [
            ToolSpec(
                LOOK_UP,
                "More tools that you have. Look up what they do and which arguments they take, "
                f"several at once if you need them, before you first use one with {CALL}:\n{names}",
                {
                    "type": "object",
                    "properties": {
                        "names": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": f"Such as {example}.",
                        }
                    },
                    "required": ["names"],
                },
                Risk.READ,
            ),
            ToolSpec(
                CALL,
                f"Use a tool from {LOOK_UP}, with the arguments described there.",
                {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["name", "arguments"],
                },
                Risk.EXECUTE,
            ),
        ]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        """For a call, the check of the real tool: its risk, its preview and its own approval."""
        if name == LOOK_UP:
            found = ", ".join(spec.name for spec in self._wanted(args))
            return ToolCheck(Risk.READ, Preview("Look up tools", found), LOOK_UP)
        spec, arguments = self._parse(args)
        check = await self._owners[spec.name].check(spec.name, arguments)
        return dataclasses.replace(check, args=arguments)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        if name == LOOK_UP:
            found = [_details(spec) for spec in self._wanted(args)]
            return ToolResult("\n\n".join([*found, f"Nothing has run yet. Now use {CALL}."]))
        spec, arguments = self._parse(args)
        return await self._owners[spec.name].call(spec.name, arguments, allowed_paths=allowed_paths)

    def _wanted(self, args: dict[str, Any]) -> list[ToolSpec]:
        names = args.get("names")
        if isinstance(names, str):
            names = [names]
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise ToolInputError("names must be a list of tool names")
        found: dict[str, ToolSpec] = {}
        for name in names:
            whole_server = [s for s in self._specs.values() if s.name.startswith(f"{name}__")]
            for spec in whole_server or [self._find(name)]:
                found[spec.name] = spec
        return list(found.values())

    def _find(self, name: str) -> ToolSpec:
        name = name.removeprefix("functions.")  # some models write it so
        if name in self._specs:
            return self._specs[name]
        # Models often leave out the server.
        same = [s for s in self._specs.values() if name and s.name.partition("__")[2] == name]
        if len(same) == 1:
            return same[0]
        raise ToolInputError(f"there is no tool {name!r}; use a name listed in {LOOK_UP}")

    def _parse(self, args: dict[str, Any]) -> tuple[ToolSpec, dict[str, Any]]:
        name, arguments = unwrap(args)
        spec = self._find(name)
        if arguments is None:
            raise ToolInputError("arguments must be a JSON object")
        schema = spec.input_schema
        required = schema.get("required")
        known = schema.get("properties")
        missing = [n for n in required if n not in arguments] if isinstance(required, list) else []
        extra = []
        if schema.get("additionalProperties") is False and isinstance(known, dict):
            extra = [n for n in arguments if n not in known]
        # Found before the user is asked about a call that cannot work.
        if missing or extra:
            problems = [f"missing: {', '.join(missing)}"] if missing else []
            problems += [f"unknown: {', '.join(extra)}"] if extra else []
            raise ToolInputError(f"wrong arguments ({'; '.join(problems)}).\n{_details(spec)}")
        return spec, arguments


class LooksUp:
    """A ToolSource that lists some of its tools through a lookup."""

    def __init__(self) -> None:
        self.lookup = ToolLookup()


def unwrap(args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """The real tool and its arguments. Some models send those as text, or beside the name."""
    name, arguments = str(args.get("name", "")).removeprefix("functions."), args.get("arguments")
    if "arguments" not in args:
        arguments = {k: v for k, v in args.items() if k != "name"}
    elif isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            arguments = None
    elif arguments is None:
        arguments = {}
    return name, arguments if isinstance(arguments, dict) else None


def _details(spec: ToolSpec) -> str:
    return f"{spec.name}: {spec.description.strip()}\nArguments: {_compact(spec.input_schema)}"


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
