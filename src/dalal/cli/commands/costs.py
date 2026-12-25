"""About how many tokens the tools add to every request, for the settings."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dalal.browser.tools import BrowserTools
from dalal.cli.commands.configure import TOKENS, TOOLS
from dalal.core.context import build_system_prompt
from dalal.core.ports import ToolSource, ToolSpec
from dalal.mcp.lookup import size
from dalal.research.tool import ResearchTools
from dalal.scheduler.tool import SchedulerTools
from dalal.storage.about import About
from dalal.tools import builtin_tools
from dalal.tools.memory import MemoryTools
from dalal.tools.on_demand import ON_DEMAND, OnDemand
from dalal.tools.system import describe_system, find_shell, shell_label


@dataclass(frozen=True)
class ToolCosts:
    each: Mapping[str, Mapping[str, int]]
    """Tokens of each built-in tool, for each level of token use."""
    rest: int
    """Tokens of the lookup that goes along with them."""


def tokens(characters: int) -> int:
    """Roughly: a token is about four characters."""
    return round(characters / 4)


async def tool_costs(folder: Path, web: BrowserTools | None) -> ToolCosts:
    """The same whether a tool is on or off now."""
    scheduler, memory, research = SchedulerTools(), MemoryTools(), ResearchTools()
    scheduler.arrange = memory.ask = research.start = _nothing  # or they would not be offered
    sources: list[ToolSource] = [builtin_tools(folder), scheduler, memory, research]
    if web is not None:
        sources.append(BrowserTools(web.browser, on=True))
    each: dict[str, dict[str, int]] = {}
    rest = 0
    for level in TOKENS:
        specs = await OnDemand(sources, low=level == "low").list_tools()
        costs = {spec.name: _cost(spec) for spec in specs if spec.name in TOOLS}
        for name, cost in costs.items():
            each.setdefault(name, {})[level] = cost
        rest = tokens(size([s for s in specs if s.listed])) - sum(costs.values())
    return ToolCosts(each, max(0, rest))


def _cost(spec: ToolSpec) -> int:
    if spec.listed:
        return tokens(size([spec]))
    return tokens(len(f"{spec.name}: {ON_DEMAND[spec.name]}\n"))  # all that is said about it


async def _nothing(_: object) -> str:
    return ""


def prompt_tokens(about: About | None) -> int:
    """The system prompt of a new chat, without what a project adds to it."""
    return tokens(
        len(
            build_system_prompt(
                folder=Path.cwd(),
                system=describe_system(),
                shell=shell_label(find_shell()),
                instructions=about.instructions() if about else (),
                about_user=about.known() if about else "",
            )
        )
    )
