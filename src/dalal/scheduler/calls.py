"""Runs the tools of a task that have fixed inputs. The model has no part in it."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from dalal.core.ports import ToolResult, ToolSource
from dalal.scheduler.store import Call

_PROBLEM_CHARS = 300


@dataclass(frozen=True)
class Outcome:
    tool: str
    content: str
    problem: str = ""
    """Why it failed, in one line. Empty if it worked."""


async def run_call(sources: Sequence[ToolSource], call: Call) -> Outcome:
    """The user chose this tool with these inputs, so it is not asked about. Never raises for a
    problem of the tool: the tools after it have to run too."""
    try:
        result = await _run(sources, call)
    except Exception as exc:
        result = ToolResult(str(exc) or type(exc).__name__, is_error=True)
    problem = result.content if result.is_error else _reported(result.content)
    problem = " ".join(problem.split())
    if result.is_error and not problem:
        problem = "It gave no reason."
    if len(problem) > _PROBLEM_CHARS:
        problem = f"{problem[:_PROBLEM_CHARS]}..."
    return Outcome(call.tool, result.content, problem)


async def _run(sources: Sequence[ToolSource], call: Call) -> ToolResult:
    for source in sources:
        if all(spec.name != call.tool for spec in await source.list_tools()):
            continue
        check = await source.check(call.tool, call.inputs)
        if check.outside_paths:
            return ToolResult("A task cannot use files outside its folder.", is_error=True)
        return await source.call(call.tool, call.inputs)
    return ToolResult("There is no such tool now. Is its MCP server running?", is_error=True)


def _reported(content: str) -> str:
    """Many servers return a problem as ordinary data, such as `{"error": "no access"}`."""
    try:
        data = json.loads(content)
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        error = error.get("message") or json.dumps(error, ensure_ascii=False)
    return str(error) if error else ""


def report(outcomes: Sequence[Outcome]) -> str:
    """What really ran, as Markdown. The words of a model are no proof of that."""
    return "\n".join(
        f"- {o.tool}: {f'failed. {o.problem}' if o.problem else 'done'}" for o in outcomes
    )


def readable(content: str) -> str:
    """The result as Markdown. Data is set apart, so that it keeps its lines."""
    try:
        data = json.loads(content)
    except ValueError:
        return content
    if not isinstance(data, dict | list):
        return content
    return f"~~~~json\n{json.dumps(data, indent=2, ensure_ascii=False)}\n~~~~"
