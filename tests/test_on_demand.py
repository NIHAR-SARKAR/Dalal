"""Tools of Dalal that the model of a chat only knows by name until it needs them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dalal.browser.tools import NAMES as WEB
from dalal.core.guard import Guard
from dalal.core.ports import (
    Preview,
    Risk,
    ToolCheck,
    ToolInputError,
    ToolRequest,
    ToolResult,
    ToolSource,
    ToolSpec,
)
from dalal.core.schema import bare, brief
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.research.tool import ResearchTools
from dalal.scheduler.tool import SchedulerTools
from dalal.tools import TOOL_NAMES, builtin_tools
from dalal.tools.memory import MemoryTools
from dalal.tools.on_demand import ON_DEMAND, SHORT, OnDemand
from tests.fakes import call, reply
from tests.test_cli_repl import Rig
from tests.test_mcp_lookup import Mail, Manager

SCHEMA = {
    "type": "object",
    "properties": {
        "what": {"type": "string", "default": ""},
        "n": {"type": "integer", "minimum": 1},
    },
    "required": ["n"],
    "additionalProperties": False,
}


class Own:
    """Some of Dalal's own tools."""

    def __init__(self, *names: str, risk: Risk = Risk.EXECUTE) -> None:
        self.names, self.risk = names, risk
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(n, f"All about {n}.", SCHEMA, self.risk) for n in self.names]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return ToolCheck(self.risk, Preview(f"real {name}", str(args)), f"{name}:site")

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        self.calls.append((name, args))
        return ToolResult("did it", is_news=True)


def size(specs: list[ToolSpec]) -> int:
    return sum(len(s.name) + len(s.description) + len(json.dumps(s.input_schema)) for s in specs)


async def test_few_tools_are_described_and_the_others_named() -> None:
    own = Own("read_file", "web_act", "scheduler")
    tools = OnDemand([own, Manager("on_demand").tools()])
    specs = {s.name: s for s in await tools.list_tools()}
    assert [s.name for s in specs.values() if s.listed] == ["read_file", LOOK_UP, CALL]
    text = specs[LOOK_UP].description
    assert f"web_act: {ON_DEMAND['web_act']}" in text and "All about" not in text
    assert "MCP server mail: send, list" in text  # one lookup for both
    assert "additionalProperties" not in specs["read_file"].input_schema
    details = (await tools.call(LOOK_UP, {"names": ["web_act", "mail__send"]})).content
    assert "All about web_act." in details and "Send a message." in details


async def test_servers_that_are_described_stay_as_they_are() -> None:
    specs = await OnDemand([Own("shell"), Manager("always").tools()]).list_tools()
    assert [s.name for s in specs] == ["shell", "mail__send", "mail__list"]
    assert specs[1] == Mail().specs[0]


async def test_a_call_is_checked_by_the_real_tool() -> None:
    own = Own("web_act")
    tools = OnDemand([own])
    await tools.list_tools()
    args = {"name": "web_act", "arguments": {"n": 1}}
    check = await tools.check(CALL, args)
    assert (check.risk, check.session_key) == (Risk.EXECUTE, "web_act:site")
    assert (await tools.call(CALL, args)).is_news and own.calls == [("web_act", {"n": 1})]
    # Some models use the name directly, or write it in their own way.
    assert await tools.check("web_act", {"n": 1}) == check
    odd = {"name": "functions.web_act", "arguments": {"n": 1}}
    assert await tools.check(CALL, odd) == check
    assert (await tools.call("web_act", {"n": 2})).content == "did it"
    for wrong in ({}, {"name": ""}, {"name": "web_act", "arguments": {}}, {"name": "shell"}):
        with pytest.raises(ToolInputError):
            await tools.check(CALL, wrong)
    with pytest.raises(ToolInputError):
        await tools.check("web_act", {})
    with pytest.raises(ToolInputError):
        await tools.check("nope", {"n": 1})


async def test_a_chat_asks_about_the_real_tool(tmp_path: Path) -> None:
    own = Own("web_act")
    act = {"name": "web_act", "arguments": {"n": 1}}
    rig = Rig(
        reply("", call(LOOK_UP, "1", names=["web_act"])),
        reply("", call(CALL, "2", **act)),
        reply("done"),
        answers=("No",),
        tools=own,
        folder=tmp_path,
    )
    text = await rig.send("click it")
    assert len(rig.questions) == 1 and "real web_act" in text and not own.calls
    assert CALL not in text


@pytest.mark.parametrize(("tool", "named"), [("web_look", False), ("web_act", True)])
async def test_undo_names_only_what_changes_something(
    tmp_path: Path, tool: str, named: bool
) -> None:
    rig = Rig(
        reply("", call(CALL, "1", name=tool, arguments={"n": 1})),
        reply("done"),
        tools=Own(tool, risk=Risk.READ),
        folder=tmp_path,
    )
    used: list[str] = []
    rig.repl.undo.used = used.append  # type: ignore[assignment, method-assign]
    await rig.send("go")
    assert used == ([tool] if named else [])


async def test_what_goes_with_every_request_stays_small(tmp_path: Path) -> None:
    """Raise the limit only on purpose: every request of every chat pays for it."""
    assert set(ON_DEMAND) <= TOOL_NAMES and set(WEB) - set(ON_DEMAND) == {"web_search", "web_open"}
    scheduler, memory, research = SchedulerTools(), MemoryTools(), ResearchTools()

    async def nothing(_: Any) -> str:
        return ""

    scheduler.arrange = memory.ask = research.start = nothing
    sources: list[ToolSource] = [builtin_tools(tmp_path), scheduler, memory, research]
    view = OnDemand(sources)
    specs = [s for s in await view.list_tools() if s.listed]
    full = [spec for source in sources for spec in await source.list_tools()]
    assert size(specs) < 4_300 and size(specs) < size(full) * 0.8
    view.low = True
    low = [s for s in await view.list_tools() if s.listed]
    assert [s.name for s in low] == [s.name for s in specs] and size(low) < size(specs) * 0.7
    assert set(SHORT) | set(ON_DEMAND) | {"load_skill", LOOK_UP, CALL} == TOOL_NAMES


def test_brief_leaves_out_only_what_the_program_checks() -> None:
    assert brief(SCHEMA) == {
        "type": "object",
        "properties": {"what": {"type": "string"}, "n": {"type": "integer", "minimum": 1}},
        "required": ["n"],
    }
    described = {"properties": {"a": {"type": "string", "description": "x", "default": "."}}}
    assert bare(described) == {"properties": {"a": {"type": "string", "default": "."}}}
    assert SCHEMA["additionalProperties"] is False  # the original is not changed
    assert brief({"additionalProperties": True}) == {"additionalProperties": True}


async def test_the_security_check_sees_through_the_lookup(tmp_path: Path) -> None:
    """A path or command must not be hidden by the tool that passes it on."""

    class Files(Own):
        async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
            return ToolCheck(self.risk, Preview(name, "", "diff"), name)

    for risk, path in ((Risk.READ, "home/.ssh/id_rsa"), (Risk.WRITE, "home/.bashrc")):
        tools = OnDemand([Files("scheduler", risk=risk)])
        await tools.list_tools()
        args = {"name": "scheduler", "arguments": {"n": 1, "path": path}}
        with pytest.raises(ToolInputError):  # the schema does not know a path
            await tools.check(CALL, args)
        check = ToolCheck(risk, Preview("x", "", "diff"), "fs__file", args={"path": path})
        request = ToolRequest("1", CALL, {"name": "fs__file", "arguments": {}}, check)
        assert Guard().look_at_call(request) is not None
    mail = Manager("on_demand").tools()
    await mail.list_tools()
    checked = await mail.check(CALL, {"name": "mail__send", "arguments": {"to": "a"}})
    assert checked.args == {"to": "a"}


async def test_token_use_can_change_in_a_chat(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    rig = Rig(tools=Own("shell"), folder=tmp_path, config=config, answers=("low", True))

    async def description() -> str:
        return (await rig.repl.view.list_tools())[0].description

    assert await description() == "All about shell."
    assert "for this chat" in await rig.send("/tokens low")
    assert await description() == SHORT["shell"] and not config.exists()
    assert "low" in await rig.send("/status")
    assert "Use /tokens" in await rig.send("/tokens none")
    await rig.send("/tokens normal")
    assert await description() == "All about shell."
    await rig.send("/tokens")
    assert await description() == SHORT["shell"] and "tokens: low" in config.read_text()
    assert await Rig(tools=Own("shell"), folder=tmp_path, tokens="low").repl.view.list_tools()
