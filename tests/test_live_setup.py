"""Changing settings inside a chat: /configure, /model, /mcp, /mode and /cls."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from dalal.cli.commands.services import service_name
from dalal.cli.mentions import typed_part
from dalal.core.messages import Message, OpaqueBlock, TextBlock
from dalal.core.permissions import Mode
from dalal.mcp.manager import McpManager
from dalal.storage import config as cfg
from dalal.storage.secrets import SecretStoreError, SessionKeys
from tests.fakes import call, reply
from tests.test_cli_repl import Rig
from tests.test_storage import MemoryStore

HERE, ALWAYS = "This chat only", "This chat and new ones"
SERVER = {
    "type": "stdio",
    "command": sys.executable,
    "args": [str(Path(__file__).with_name("mcp_server.py")), "stdio"],
}
LOCAL = {"provider": "openai_compat", "base_url": "http://localhost:1/v1", "model": "local"}


def rig_with(tmp_path: Path, *script: Any, answers: tuple[Any, ...] = (), **saved: Any) -> Rig:
    path = tmp_path / "config.yaml"
    if saved:
        cfg.save_user_config(path, saved)
    mcp = McpManager(tmp_path, dict(os.environ))
    return Rig(*script, answers=answers, mcp=mcp, config=path, folder=tmp_path)


def saved(rig: Rig) -> dict[str, Any]:
    assert rig.prompts.answers == []
    return cfg.read_config(rig.setup.config_path)


async def test_mode_and_colours_for_this_chat_or_for_all(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        answers=(
            *(("When to ask first", "auto"), ("Colours", "light"), ("Token use", "low"), "Done"),
            HERE,
            *(("Colours", "dark"), ("Token use", "normal"), "Done", ALWAYS),
        ),
    )
    text = await rig.send("/configure")
    assert rig.repl.agent.policy.mode is Mode.AUTO and saved_nothing(rig)
    assert "for this chat" in text and "anything your account can" in text
    light = rig.repl.palette
    assert "in new chats" in await rig.send("/configure")
    assert saved(rig) == {"theme": "dark", "tokens": "normal"}
    assert rig.repl.palette != light


def saved_nothing(rig: Rig) -> bool:
    return not rig.setup.config_path.exists()


async def test_project_settings_that_win_are_pointed_out(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=("chat", ALWAYS, "smart", ALWAYS))
    rig.setup.layers = [("This folder", {"mode": "smart"})]
    assert "This folder also sets mode" in await rig.send("/mode")
    assert "also sets" not in await rig.send("/mode")


async def test_switching_to_a_saved_model_keeps_the_conversation(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        *(reply("one"), reply("two")),
        answers=("home", ALWAYS),
        profiles={"home": LOCAL, "broken": {"provider": "anthropic", "model": "no-key"}},
    )
    await rig.send("hi")
    secret = OpaqueBlock(provider="anthropic", data={"signature": "x"})
    rig.repl.session.messages[-1] = Message(
        role="assistant", blocks=(secret, TextBlock(text="one"))
    )
    assert "No API key" in await rig.send("/model broken")
    assert rig.repl.settings.model == "model-a" and rig.repl.provider is rig.providers[0]
    assert "use /model home" in await rig.send("/profile home")

    assert "for this chat" in await rig.send("/model home")
    assert set(saved_file(rig)) == {"profiles"}
    assert service_name(rig.repl.settings) == "localhost:1" and rig.providers[0].closed >= 100
    await rig.send("again")
    sent = rig.providers[-1].requests[0]
    assert [typed_part(m.text) for m in sent] == ["hi", "one", "again"]
    assert not any(isinstance(b, OpaqueBlock) for m in sent for b in m.blocks)
    assert "home" in await rig.send("/status")

    await rig.send("/model")
    assert {k: v for k, v in saved(rig).items() if k != "profiles"} == LOCAL


def saved_file(rig: Rig) -> dict[str, Any]:
    return cfg.read_config(rig.setup.config_path)


async def test_choosing_a_model_in_the_chat(tmp_path: Path) -> None:
    """The new key is used at once, and another account never sees the old reasoning."""
    rig = rig_with(
        tmp_path,
        reply("one"),
        answers=(
            *("Model and provider", "Anthropic", "the-new-key", "model-b", "No", "", HERE),
            "Done",
        ),
    )
    await rig.send("hi")
    rig.repl.session.messages[-1] = Message(
        role="assistant",
        blocks=(OpaqueBlock(provider="anthropic", data={}), TextBlock(text="one")),
    )
    text = await rig.send("/configure")
    assert rig.repl.provider.model == "model-b" and "the-new-key" not in text
    assert len(rig.repl.session.messages[-1].blocks) == 1
    assert list(saved(rig)) == ["profiles"]
    assert rig.store.entries == {"anthropic@https://api.anthropic.com": "the-new-key"}


async def test_servers_come_and_go_in_a_chat(tmp_path: Path) -> None:
    rig = rig_with(
        tmp_path,
        *(reply("", call("calc__add", a=1, b=2)), reply("three"), reply("later"), reply("end")),
        answers=(
            *("calc", "Turn it on", HERE, "calc", "Show its tools", "Done"),
            "Always",
            *("calc", "Restart it", "calc", "Turn it off", ALWAYS, "Done"),
            *("Add or remove", "Remove an MCP server", "calc", "Yes", "Done"),
        ),
        extensions={"calc": {**SERVER, "enabled": False}},
    )
    rig.repl.agent._sources = (rig.tools, rig.repl.mcp.tools())
    text = await rig.send("/mcp")
    assert "calc is on, with 5 tools" in text and "Add two" in text
    assert saved_file(rig)["extensions"]["calc"]["enabled"] is False

    await rig.send("add")
    assert "calc__add" in rig.providers[0].tools_seen[0]
    assert rig.repl.agent.policy._remembered == {"calc__add"}
    await rig.send("/mcp")
    assert rig.repl.agent.policy._remembered == set()  # something else may answer now
    await rig.send("and now?")
    assert "calc__add" not in rig.providers[0].tools_seen[-1]

    assert "Removed calc" in await rig.send("/configure")
    assert saved(rig) == {} and rig.repl.mcp.known == {}
    await rig.repl.mcp.close()


async def test_a_restart_keeps_the_order_and_a_broken_server_is_explained(tmp_path: Path) -> None:
    manager = McpManager(tmp_path, dict(os.environ))
    parsed = cfg.merge({"extensions": {"a": SERVER, "b": SERVER}}).extensions
    await manager.start(parsed)
    source = manager.tools()
    before = [t.name for t in await source.list_tools()]
    await manager.stop("a")
    assert {t.name.partition("__")[0] for t in await source.list_tools()} == {"b"}
    manager.begin({"a": parsed["a"]})
    assert [t.name for t in await source.list_tools()] == before and len(before) == 10
    await manager.close()

    broken = {"type": "stdio", "command": "no-such-program-here"}
    rig = rig_with(
        tmp_path, answers=("x", "Turn it on", HERE, "x", "Back", "Done"), extensions={"x": broken}
    )
    assert "not found" in await rig.send("/mcp")


async def test_a_project_server_is_only_changed_for_the_chat(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, answers=("calc", "Turn it off", "Done"))
    rig.setup.layers = [("This folder", {"extensions": {"calc": SERVER}})]
    rig.repl.mcp.begin(cfg.merge({"extensions": {"calc": SERVER}}).extensions)
    assert "calc is off" in await rig.send("/mcp")
    assert saved(rig) == {} and "calc" in rig.repl.mcp.known


async def test_cls_keeps_the_conversation(tmp_path: Path) -> None:
    rig = rig_with(tmp_path, reply("one"))
    await rig.send("hi")
    rig.repl.console._force_terminal = True
    for text in ("/cls", "cls", "CLS"):
        shown = await rig.send(text)
        assert shown.startswith("\x1b[2J\x1b[3J\x1b[H")
        assert "D A L A L" in shown and "continued" in shown and "one" not in shown
    assert len(rig.repl.session.messages) == 2 and len(rig.providers[0].requests) == 1


def test_a_key_lasts_the_session_without_a_keyring() -> None:
    class Broken(MemoryStore):
        def set(self, account: str, secret: str) -> None:
            raise SecretStoreError("no keyring")

    keys = SessionKeys(Broken(old="1"))
    with pytest.raises(SecretStoreError):
        keys.set("new", "2")
    assert (keys.get("new"), keys.get("old"), keys.get("none")) == ("2", "1", None)
