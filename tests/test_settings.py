"""`/configure` and `dalal configure`: what the tabs say, and how changes are saved."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dalal.browser.session import Browser
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.configure import TOOLS
from dalal.cli.commands.costs import tokens, tool_costs
from dalal.cli.commands.settings import SETS, _Screen, _short, configure
from dalal.cli.panel import ON, Panel, Row
from dalal.cli.prompts import Cancelled
from dalal.core.permissions import Mode
from dalal.core.ports import ToolSource
from dalal.mcp.manager import McpManager
from dalal.research.tool import ResearchTools
from dalal.scheduler.tool import SchedulerTools
from dalal.storage import config as cfg
from dalal.storage.about import About
from dalal.tools import builtin_tools
from dalal.tools.memory import MemoryTools
from dalal.tools.switches import Switched
from tests.fakes import reply
from tests.test_cli_repl import Rig as ChatRig
from tests.test_configure import Rig
from tests.test_live_setup import ALWAYS, HERE, SERVER, rig_with, saved, saved_file
from tests.test_panel import picture

DOCS = {"type": "http", "url": "https://a/mcp"}


def web_tools(folder: Path, *, on: bool = True) -> BrowserTools:
    return BrowserTools(Browser(folder / "browser"), on=on)


async def panel_of(rig: Rig | ChatRig, about: About | None = None, web: Any = None) -> Panel:
    setup = rig.repl.setup if isinstance(rig, ChatRig) else rig.setup
    return Panel(*await _Screen(setup, about, web).tabs())


def find(panel: Panel, label: str) -> Row:
    return {row.label: row for row in panel._all()}[label]


def test_every_tool_can_be_switched() -> None:
    names = [n for _, parts in SETS.values() for group in parts.values() for n in group]
    assert sorted(names) == sorted(TOOLS)


async def test_the_tabs(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        provider="anthropic",
        model="m",
        max_turns=35,
        security={"threshold": 0.7},
        extensions={"docs": DOCS},
        profiles={"Work": {"provider": "anthropic", "model": "m"}},
    )
    about = About(tmp_path / "about")
    about.set_detail("Name", "Asha")
    about.set_text("SOUL.md", "Friendly\nand brief")
    panel = await panel_of(rig, about, web_tools(tmp_path))
    assert [tab.name for tab in panel.tabs] == ["Model", "Tools", "Chat", "Connectors", "You"]
    values = {row.label: panel.value(row) for row in panel._all()}
    assert values["Model and provider"] == "m on Anthropic" and values["Saved models"][:4] == "Work"
    assert values["Steps in one turn"] == "35" and values["Check for attacks"] == "from 70%"
    assert values["docs"] == ON and values["Files"] == ON and values["Search page"] == "DuckDuckGo"
    assert values["Details"] == "1 saved" and values["Tone"] == "Friendly and brief"
    places = {row.key: tab.name for tab in panel.tabs for g in tab.groups for row in g.rows}
    assert places["tokens"] == "Chat"
    assert "admin" not in find(panel, "When to ask first").options
    empty = await panel_of(Rig(tmp_path / "empty"))
    assert [tab.name for tab in empty.tabs] == ["Model", "Tools", "Chat", "Connectors"]
    assert "Saved models" not in {row.label for row in empty._all()}


@pytest.mark.parametrize("columns", [40, 60, 100])
async def test_all_tabs_fit(tmp_path: Path, columns: int) -> None:
    panel = await panel_of(Rig(tmp_path), About(tmp_path / "about"))
    connectors = "Connectors" if columns >= 60 else "Apps"
    for _ in panel.tabs:
        drawn = picture(panel, columns)
        names = drawn.splitlines()[1].replace("│", " ").split()
        assert names == ["Model", "Tools", "Chat", connectors, "You"]
        assert max(len(line) for line in drawn.splitlines()) <= columns
        assert "╮" in drawn.splitlines()[0]
        panel.turn(1)


async def test_tools_and_tokens_in_a_chat(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        *(reply("one"), reply("two")),
        answers=(
            *(("Commands", "off"), ("Files", "off"), ("Read files", "on"), "Done", "Nothing"),
            *(("Commands", "off"), ("Files", "off"), ("Read files", "on"), "Done", HERE),
            *(("Commands", "on"), "Done", ALWAYS),
        ),
    )
    assert "Nothing was changed" in await rig.send("/configure")
    assert rig.repl.settings.disabled_tools == []
    text = await rig.send("/configure")
    assert "read_file on" not in text and "shell off" in text and "for this chat" in text
    off = {"shell", "search", "edit_file", "write_file", "list_dir"}
    assert set(rig.repl.settings.disabled_tools) == off and not rig.setup.config_path.exists()
    await rig.send("/configure")
    assert set(saved(rig)["disabled_tools"]) == off - {"shell"}
    await rig.send("hi")
    assert "shell on" in rig.providers[0].requests[0][-1].text


async def test_settings_is_another_name_for_configure(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=(("Colours", "light"), "Done", ALWAYS))
    await rig.send("/settings")
    assert saved(rig) == {"theme": "light"}
    assert "/settings" in await rig.send("/help")


async def test_esc_in_the_last_question_goes_back(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=(("Colours", "light"), "Done", Cancelled, "Done", ALWAYS))
    await rig.send("/configure")
    assert saved(rig) == {"theme": "light"}


async def test_the_meter_tells_what_a_chat_really_sends(tmp_path: Path) -> None:
    """What it promises before a change is what goes with a request after it."""

    async def nothing(_: object) -> str:
        return ""

    rig, web = rig_with(tmp_path), web_tools(tmp_path)
    off = rig.repl._tools_off
    scheduler, memory, research = SchedulerTools(), MemoryTools(), ResearchTools()
    scheduler.arrange = memory.ask = research.start = nothing
    sources: list[ToolSource] = [builtin_tools(Path.cwd()), web, scheduler, memory, research]
    rig.repl.tools = [Switched(source, off) for source in sources]
    rig.repl.view._sources = tuple(rig.repl.tools)
    panel = await panel_of(rig, None, web)
    assert panel.meter is not None and panel.meter.note == "This chat so far: 0 in, 0 out"
    assert panel.tokens() == pytest.approx(tokens(await rig.repl.size_of_request()), abs=3)
    for row in ("Commands", "Search in files", "Remember"):
        panel.values[find(panel, row).key] = "off"
    panel.values["tokens"] = "low"
    promised = panel.tokens()
    assert promised < panel.most_tokens() - 200
    await rig.repl.use({"disabled_tools": ["shell", "search", "remember"], "tokens": "low"})
    assert promised == pytest.approx(tokens(await rig.repl.size_of_request()), abs=5)


async def test_costs_do_not_depend_on_the_switches(tmp_path: Path) -> None:
    costs = await tool_costs(tmp_path, web_tools(tmp_path, on=False))
    assert costs.each["shell"]["normal"] > costs.each["shell"]["low"] > 0
    assert costs.each["remember"]["normal"] == costs.each["remember"]["low"] < 40
    assert "web_search" in costs.each and costs.rest > 0


async def test_web_tools_turn_the_browser_on_again(tmp_path: Path) -> None:
    rig = Rig(tmp_path, ("Search the web", "on"), "Done", browser={"enabled": False})
    web = web_tools(tmp_path, on=False)
    await configure(rig.setup, None, web)
    assert web.on and "here and in new chats and tasks" in rig.text
    assert rig.saved() == {
        "browser": {"enabled": True},
        "disabled_tools": ["web_open", "web_look", "web_act"],
    }
    # Another change leaves a browser that is off alone.
    other = Rig(tmp_path / "other", ("Commands", "off"), "Done", browser={"enabled": False})
    await configure(other.setup, None, web_tools(tmp_path, on=False))
    assert other.saved() == {"browser": {"enabled": False}, "disabled_tools": ["shell"]}


async def test_browser_rows(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        *(("Show the window", "on"), "Search page", "ftp://x", "https://find.example/?q={}"),
        *("Search page", "-", "Done"),
    )
    web = web_tools(tmp_path)
    await configure(rig.setup, None, web)
    assert len(rig.prompts.refused) == 1 and "searches with find.example" in rig.text
    assert rig.saved() == {"browser": {"visible": True}} and web.browser.visible


async def test_the_security_check(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        answers=(
            *(("Check for attacks", "strict"), "Done"),
            *(("Check for attacks", "off"), "Done", "No"),  # and then it is still open
            *(("Check for attacks", "strict"), "Done"),
            *(("Check for attacks", "off"), "Done", "Yes"),
        ),
    )
    guard = rig.repl.agent.guard
    await rig.send("/configure")
    assert guard.threshold == 0.6 and saved_file(rig) == {"security": {"threshold": 0.6}}
    await rig.send("/configure")
    assert saved_file(rig) == {"security": {"threshold": 0.6}}
    assert "is off" in await rig.send("/configure")
    assert not guard.enabled and saved(rig)["security"] == {"enabled": False, "threshold": 0.6}


async def test_animations_and_steps_count_at_once(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=(("Steps in one turn", "100"), "Done", HERE))
    repl = rig.repl
    repl._can_animate = True
    await rig.send("/configure")
    assert repl.agent.max_turns == 100
    assert repl._animate and repl.setup.animate and repl.planner.animate and repl.desk.animate
    await repl.use({"animations": False})
    assert not (repl._animate or repl.setup.animate or repl.planner.animate or repl.desk.animate)


async def test_where_keys_are_kept(tmp_path: Path) -> None:
    rig = Rig(tmp_path, ("Where keys are kept", "file"), "Done")
    await configure(rig.setup)
    assert rig.saved() == {"key_storage": "file"} and "from the next start" in rig.text
    back = Rig(tmp_path, ("Where keys are kept", "keyring"), "Done")
    await configure(back.setup)
    assert back.saved() == {}


async def test_admin_mode_can_only_be_left(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=(("When to ask first", "smart"), "Done", HERE))
    await rig.repl.use({"mode": "admin"})
    assert "admin" in find(await panel_of(rig), "When to ask first").options
    await rig.send("/configure")
    assert rig.repl.agent.policy.mode is Mode.SMART


async def test_servers_in_a_chat(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        answers=(("calc", "off"), ("mine", "on"), "Done", HERE),
        extensions={"mine": {**SERVER, "enabled": False}},
    )
    rig.setup.layers = [("This folder", {"extensions": {"calc": SERVER}})]
    broken = {"type": "stdio", "command": "no-such-program-here"}
    both = cfg.merge({"extensions": {"calc": SERVER, "bad": broken}}).extensions
    manager = rig.repl.mcp
    assert isinstance(manager, McpManager)
    await manager.start(both)
    panel = await panel_of(rig)
    calc = find(panel, "calc")
    assert calc.hint == "5 tools, from this project, for this chat" and panel.cost(calc) > 20
    assert "failed: " in find(panel, "bad").hint and find(panel, "mine").value == "off"
    text = await rig.send("/configure")
    assert "calc is off" in text and "mine is on, with 5 tools" in text
    assert saved(rig)["extensions"]["mine"]["enabled"] is False
    await manager.close()


async def test_opening_does_not_wait_for_servers(tmp_path: Path) -> None:
    rig = rig_with(tmp_path)
    rig.repl.tools = [rig.tools, rig.repl.mcp.tools()]
    rig.repl.mcp.begin(cfg.merge({"extensions": {"calc": SERVER}}).extensions)
    panel = await panel_of(rig)
    assert rig.repl.mcp.starting and "starting" in find(panel, "calc").hint
    await rig.repl.mcp.wait()
    assert "5 tools" in find(await panel_of(rig), "calc").hint
    await rig.repl.mcp.close()


async def test_questions_about_the_user_and_research(tmp_path: Path) -> None:
    about = About(tmp_path / "about")
    rig = Rig(
        tmp_path,
        *("Details", "Name", "Asha", "Done", "Memory", "My standup is at 10"),
        *("Memory", "Remember something", "I like tea", "Memory", "Forget something", ["x"]),
        *("Tone", "Friendly", "Rules", "Run the tests", "New research", "5", "900", "txt", "Done"),
    )
    await configure(rig.setup, about)
    assert about.details()[0].value == "Asha" and len(about.facts()) == 2
    assert "Friendly" in about.text("SOUL.md") and "Run the tests" in about.text("AGENT.md")
    assert rig.saved() == {"research": {"format": "txt", "rounds": 5, "words": 900}}


def test_large_numbers_are_short() -> None:
    assert [_short(n) for n in (0, 3360, 123_456, 1_234_567)] == ["0", "3,360", "123k", "1.2M"]
