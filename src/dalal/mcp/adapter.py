"""Presents one MCP server's tools as a ToolSource."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any

import mcp_types as types

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.core.schema import slim

MAX_NAME = 64
MAX_DESCRIPTION = 8_000
MAX_OUTPUT_CHARS = 50_000

CallTool = Callable[[str, dict[str, Any]], Awaitable[types.CallToolResult]]


class McpTools:
    """Implements ToolSource. The list is fixed when the server starts."""

    def __init__(
        self, server: str, tools: Iterable[types.Tool], call: CallTool, *, trusted: bool
    ) -> None:
        self._server = server
        self._call = call
        self._names: dict[str, str] = {}
        self._specs: list[ToolSpec] = []
        for tool in tools:
            name = tool_name(server, tool.name)
            if name in self._names:
                continue
            self._names[name] = tool.name
            # A server's word that a tool is harmless counts only if the user trusts it.
            read_only = tool.annotations is not None and tool.annotations.read_only_hint is True
            self._specs.append(
                ToolSpec(
                    name,
                    (tool.description or tool.name)[:MAX_DESCRIPTION],
                    slim(tool.input_schema),
                    Risk.READ if trusted and read_only else Risk.EXECUTE,
                )
            )

    async def list_tools(self) -> list[ToolSpec]:
        return list(self._specs)

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        spec = next((s for s in self._specs if s.name == name), None)
        if spec is None:
            raise ToolInputError(f"unknown tool: {name}")
        body = json.dumps(args, indent=2, ensure_ascii=False)
        return ToolCheck(spec.risk, Preview(f"{self._server}: {self._names[name]}", body), name)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        if name not in self._names:
            raise ToolInputError(f"unknown tool: {name}")
        return convert_result(await self._call(self._names[name], args))


def tool_name(server: str, tool: str) -> str:
    """`server__tool`, limited to what model providers accept as a name."""
    full = f"{server}__{tool}"
    clean = re.sub(r"[^A-Za-z0-9_-]", "_", full)
    if clean == full and len(full) <= MAX_NAME:
        return full
    # Keep names that were changed or cut from colliding.
    mark = hashlib.sha256(full.encode()).hexdigest()[:8]
    return f"{clean[: MAX_NAME - 9]}_{mark}"


def convert_result(result: types.CallToolResult) -> ToolResult:
    parts = [_text(block) for block in result.content]
    if not parts and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, ensure_ascii=False)]
    text = "\n".join(parts)
    if len(text) > MAX_OUTPUT_CHARS:
        dropped = len(text) - MAX_OUTPUT_CHARS
        text = f"{text[:MAX_OUTPUT_CHARS]}\n[{dropped} more characters not shown]"
    return ToolResult(text or "(no output)", is_error=result.is_error)


def _text(block: types.ContentBlock) -> str:
    match block:
        case types.TextContent():
            return block.text
        case types.ImageContent() | types.AudioContent():
            return f"[{block.type} not shown: {block.mime_type}]"
        case types.ResourceLink():
            return f"[link: {block.uri}]"
        case types.EmbeddedResource():
            resource = block.resource
            if isinstance(resource, types.TextResourceContents):
                return resource.text
            return f"[file not shown: {resource.uri}]"
