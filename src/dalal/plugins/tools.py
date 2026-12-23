"""Turns a plugin's functions into tools."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_type_hints

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.plugins.api import PluginError

MAX_OUTPUT_CHARS = 50_000


@dataclass(frozen=True)
class FunctionTool:
    plugin: str
    spec: ToolSpec
    function: Callable[..., Any]
    arguments: type[BaseModel]

    def parse(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            parsed = self.arguments.model_validate(args)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
            )
            raise ToolInputError(f"invalid arguments: {problems}") from exc
        fields = self.arguments.model_fields
        # Arguments the model left out keep the function's own defaults.
        return {str(fields[f].alias): getattr(parsed, f) for f in parsed.model_fields_set}


def make_tool(
    plugin: str, function: Callable[..., Any], name: str, description: str | None, risk: Risk
) -> FunctionTool:
    text = inspect.cleandoc(description or function.__doc__ or "")
    if not text:
        raise PluginError(f"the tool {name} needs a description or a docstring")
    arguments = _arguments(name, function)
    schema = arguments.model_json_schema(by_alias=True)
    schema.pop("title", None)
    for value in schema.get("properties", {}).values():
        value.pop("title", None)
    return FunctionTool(plugin, ToolSpec(name, text, schema, Risk(risk)), function, arguments)


def _arguments(name: str, function: Callable[..., Any]) -> type[BaseModel]:
    try:
        hints = get_type_hints(function, include_extras=True)
        fields: dict[str, Any] = {}
        for number, parameter in enumerate(inspect.signature(function).parameters.values()):
            if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
                raise PluginError(f"the tool {name} may not use *args, **kwargs or /")
            if parameter.name not in hints:
                raise PluginError(f"the tool {name} needs a type hint for {parameter.name}")
            default = ... if parameter.default is parameter.empty else parameter.default
            # The alias carries the real name, which might clash with a Pydantic method.
            fields[f"arg{number}"] = (
                hints[parameter.name],
                Field(default, alias=parameter.name),
            )
        return create_model(name, __config__=ConfigDict(extra="forbid"), **fields)
    except PluginError:
        raise
    except Exception as exc:
        raise PluginError(f"the tool {name} has arguments that cannot be described: {exc}") from exc


class PluginTools:
    """Implements ToolSource for all plugins together."""

    def __init__(self, tools: Mapping[str, FunctionTool]) -> None:
        self._tools = tools

    async def list_tools(self) -> list[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        tool = self._get(name)
        tool.parse(args)
        body = json.dumps(args, indent=2, ensure_ascii=False)
        return ToolCheck(tool.spec.risk, Preview(f"{tool.plugin}: {name}", body), name)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        tool = self._get(name)
        values = tool.parse(args)
        if inspect.iscoroutinefunction(tool.function):
            result = await tool.function(**values)
        else:
            result = await asyncio.to_thread(tool.function, **values)
        return _to_result(result)

    def _get(self, name: str) -> FunctionTool:
        if name not in self._tools:
            raise ToolInputError(f"unknown tool: {name}")
        return self._tools[name]


def _to_result(value: Any) -> ToolResult:
    if isinstance(value, ToolResult):
        text, is_error = value.content, value.is_error
    else:
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        is_error = False
    if len(text) > MAX_OUTPUT_CHARS:
        dropped = len(text) - MAX_OUTPUT_CHARS
        text = f"{text[:MAX_OUTPUT_CHARS]}\n[{dropped} more characters not shown]"
    return ToolResult(text or "(no output)", is_error)
