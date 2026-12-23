"""MCP tools whose descriptions the model gets only when it asks. No server is started."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dalal.cli.render import describe_call
from dalal.core.permissions import Mode
from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.core.schema import slim
from dalal.mcp.lookup import CALL, LOOK_UP, ToolLookup, size
from dalal.mcp.manager import McpManager, on_demand
from dalal.storage.config import ServerConfig, StdioServer
from tests.fakes import call, reply
from tests.test_cli_repl import Rig

SCHEMA = {
    "type": "object",
    "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
    "required": ["to"],
    "additionalProperties": False,
}


class Mail:
    """One server's tools."""

    def __init__(self, server: str = "mail") -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.specs = [
            ToolSpec(f"{server}__send", "Send a message.", SCHEMA, Risk.EXECUTE),
            ToolSpec(f"{server}__list", "List messages.", {"type": "object"}, Risk.READ),
        ]

    async def list_tools(self) -> list[ToolSpec]:
        return self.specs

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        spec = next(s for s in self.specs if s.name == name)
        return ToolCheck(spec.risk, Preview(f"real {name}", str(args)), name)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        self.calls.append((name, args))
        return ToolResult("sent")


class Manager(McpManager):
    def __init__(self, when: str = "auto", *sources: Mail) -> None:
        super().__init__(Path("project"), {})
        self.sources_ = sources or (Mail(),)
        config = StdioServer.model_validate({"type": "stdio", "command": "x", "tool_details": when})
        self.config = config

    def configured(self) -> list[tuple[Any, ServerConfig]]:
        return [(source, self.config) for source in self.sources_]


def lookup(*sources: Mail) -> ToolLookup:
    found = ToolLookup()
    for source in sources or (Mail(),):
        found.add(source, source.specs)
    return found


async def test_only_names_are_sent_until_asked() -> None:
    tools = lookup()
    ask, use = await tools.list_tools()
    assert "mail: send, list" in ask.description and "Send a message" not in ask.description
    assert (ask.name, ask.risk, use.name, use.risk) == (LOOK_UP, Risk.READ, CALL, Risk.EXECUTE)
    for names in (["mail__send"], ["send"], "mail__send"):
        text = (await tools.call(LOOK_UP, {"names": names})).content
        assert text.startswith("mail__send: Send a message.") and '"required":["to"]' in text
        assert "mail__list" not in text
    assert "mail__list" in (await tools.call(LOOK_UP, {"names": ["mail"]})).content
    for wrong in ([], ["nope"], [1], None):
        with pytest.raises(ToolInputError):
            await tools.call(LOOK_UP, {"names": wrong})
    assert await ToolLookup().list_tools() == []


async def test_a_call_is_checked_as_the_real_tool() -> None:
    mail = Mail()
    tools = lookup(mail)
    for args in (
        {"name": "mail__send", "arguments": {"to": "a"}},
        {"name": "send", "arguments": '{"to": "a"}'},  # as text
        {"name": "send", "to": "a"},  # beside the name
    ):
        check = await tools.check(CALL, args)
        assert (check.risk, check.session_key) == (Risk.EXECUTE, "mail__send")
        assert check.preview.title == "real mail__send"
        assert (await tools.call(CALL, args)).content == "sent"
        assert mail.calls.pop() == ("mail__send", {"to": "a"})
    assert (await tools.check(CALL, {"name": "list"})).risk is Risk.READ


@pytest.mark.parametrize(
    ("args", "words"),
    [
        ({"name": "send", "arguments": {}}, "missing: to"),
        ({"name": "send", "arguments": {"to": "a", "cc": "b"}}, "unknown: cc"),
        ({"name": "send", "arguments": "{broken"}, "JSON object"),
        ({"name": "nope", "arguments": {}}, "no MCP tool"),
        ({}, "no MCP tool"),
    ],
)
async def test_a_call_that_cannot_work_is_not_asked_about(args: dict[str, Any], words: str) -> None:
    with pytest.raises(ToolInputError, match=words):
        await lookup().check(CALL, args)


async def test_the_same_name_on_two_servers_is_not_guessed() -> None:
    with pytest.raises(ToolInputError):
        await lookup(Mail("a"), Mail("b")).check(CALL, {"name": "list"})


async def test_only_long_descriptions_are_left_out() -> None:
    small = Mail()
    assert size(small.specs) < 400
    assert not on_demand(Manager().config, small.specs)
    many = [ToolSpec(f"mail__t{n}", "x" * 200, SCHEMA, Risk.READ) for n in range(10)]
    assert on_demand(Manager().config, many)
    assert not on_demand(Manager("always").config, many)
    assert on_demand(Manager("on_demand").config, small.specs)
    assert [t.name for t in await Manager("always").tools().list_tools()] == [
        *("mail__send", "mail__list")
    ]
    assert [t.name for t in await Manager("on_demand").tools().list_tools()] == [LOOK_UP, CALL]


async def test_approval_in_a_chat_is_for_the_real_tool(tmp_path: Path) -> None:
    mail = Mail()
    manager = Manager("on_demand", mail)
    send = {"name": "mail__send", "arguments": {"to": "a"}}
    rig = Rig(
        reply("", call(LOOK_UP, "1", names=["mail__send"])),
        reply("", call(CALL, "2", **send), call(CALL, "3", **send)),
        reply("", call(CALL, "4", name="mail__list", arguments={})),
        reply("done"),
        reply("", call(CALL, "5", **send)),
        reply("done"),
        answers=("a", "No"),
        tools=manager.tools(),
        folder=tmp_path,
    )
    text = await rig.send("mail them")
    # Looking up and reading are not asked about, and "always" covers the second call.
    assert len(rig.questions) == 1 and "real mail__send" in text
    assert [name for name, _ in mail.calls] == ["mail__send", "mail__send", "mail__list"]
    assert "✓ look up mail__send" in text and "✓ mail__send" in text and CALL not in text

    rig.repl.agent.policy.forget_tools("mail__")  # as when the server is started again
    await rig.send("again")
    assert len(rig.questions) == 2 and len(mail.calls) == 3
    rig.repl.agent.policy.mode = Mode.CHAT


def test_labels() -> None:
    args = {"name": "fs__read", "arguments": {"path": "a.txt"}}
    assert describe_call(CALL, args) == "fs__read a.txt"
    assert describe_call(LOOK_UP, {"names": ["a", "b"]}) == "look up a, b"
    assert describe_call(CALL, {"name": "x", "arguments": "{"}) == "x"
    assert describe_call(LOOK_UP, {}).strip() == "look up"


def test_slim_keeps_what_matters() -> None:
    schema = {
        "$schema": "x",
        "title": "Args",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string", "enum": ["title"]},
            "top": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
            "must": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "deep": {"type": "array", "items": {"title": "X", "$ref": "#/$defs/title"}},
        },
        "required": ["must"],
        "$defs": {"title": {"title": "T", "type": "object", "default": {"title": "kept"}}},
    }
    assert slim(schema) == {
        "type": "object",
        "properties": {
            "title": {"type": "string", "enum": ["title"]},
            "top": {"type": "integer"},
            "must": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "deep": {"type": "array", "items": {"$ref": "#/$defs/title"}},
        },
        "required": ["must"],
        "$defs": {"title": {"type": "object", "default": {"title": "kept"}}},
    }
    assert schema["title"] == "Args"  # the original is not changed
