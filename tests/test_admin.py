"""Admin mode: how it starts, what it asks, and what it remembers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dalal.cli import app as app_module
from dalal.cli import startup
from dalal.core.context import ADMIN_NOTE, NO_ADMIN_NOTE
from dalal.core.permissions import Mode
from dalal.mcp.manager import McpManager
from dalal.storage import config as cfg
from dalal.storage.admin import AdminTools
from tests.fakes import call, reply
from tests.test_cli_app import dalal, home, model  # noqa: F401  (fixtures)
from tests.test_cli_repl import ReplProvider
from tests.test_live_setup import SERVER, rig_with


def test_always_is_kept_for_one_tool_of_one_server(tmp_path: Path) -> None:
    address = "http://one"
    tools = AdminTools(tmp_path / "config" / "admin-tools.json", lambda tool: address)
    assert not tools.allows("chai__scan")
    tools.add("chai__scan")
    tools.add("shell")
    again = AdminTools(tmp_path / "config" / "admin-tools.json", lambda tool: address)
    assert again.allows("chai__scan") and not again.allows("chai__other")
    address = "http://two"  # another server took the name
    assert not again.allows("chai__scan")
    address = "http://one"
    again.forget("chai__scan")
    assert again.names() == ["shell"]
    again.forget()
    assert again.names() == []


@pytest.mark.parametrize("content", ["[]", "no json", '{"shell": true}'])
def test_a_broken_list_allows_nothing(tmp_path: Path, content: str) -> None:
    path = tmp_path / "admin-tools.json"
    path.write_text(content)
    assert not AdminTools(path, lambda tool: "").allows("shell")


async def test_asks_once_and_never_again(tmp_path: Path) -> None:
    script = [step for _ in range(3) for step in (reply("", call("write")), reply("ok"))]
    rig = rig_with(tmp_path, *script, answers=("Yes", "Always"))
    await rig.send("/admin")
    assert rig.repl.agent.policy.mode is Mode.ADMIN and "Admin mode" in rig.printed()
    for text in ("one", "two", "three"):
        await rig.send(text)
    assert len(rig.tools.calls) == 3 and rig.prompts.answers == []

    # The next start of Dalal does not ask either.
    later = rig_with(tmp_path, reply("", call("write")), reply("ok"))
    await later.send("/mode admin")
    await later.send("again")
    assert len(later.tools.calls) == 1
    await later.send("/admin list")
    assert "Never asked about: write" in later.printed()
    await later.send("/admin forget write")
    assert later.repl.admin_tools.names() == []
    assert cfg.read_config(later.setup.config_path) == {}  # the mode is never saved


async def test_everything_asks_nothing_until_admin_ends(tmp_path: Path) -> None:
    script = [step for _ in range(3) for step in (reply("", call("write")), reply("ok"))]
    rig = rig_with(tmp_path, *script, answers=("Everything", "No"))
    await rig.send("/admin on")
    await rig.send("one")
    await rig.send("two")
    assert len(rig.tools.calls) == 2 and rig.repl.admin_tools.names() == []
    await rig.send("/admin off")
    assert rig.repl.agent.policy.mode is Mode.SMART
    await rig.send("three")
    assert len(rig.tools.calls) == 2 and rig.prompts.answers == []
    first, *_, last = rig.providers[0].requests
    assert ADMIN_NOTE in first[-1].text and "not ask in words" in first[-1].text
    assert any(NO_ADMIN_NOTE in m.text for m in last)


async def test_commands_are_asked_about_after_everything_and_always(tmp_path: Path) -> None:
    def turn(name: str, **args: Any) -> list[Any]:
        return [reply("", call(name, **args)), reply("ok")]

    script = [
        *turn("write"),
        *turn("execute", command="a"),
        *turn("execute", command="a"),
        *turn("execute", command="b"),
        *turn("write"),
    ]
    rig = rig_with(tmp_path, *script, answers=("Everything", "Always", "No"))
    rig.tools.commands = frozenset({"execute"})
    await rig.send("/admin on")
    for text in ("one", "two", "again", "three", "four"):
        await rig.send(text)
    # "a" ran twice after one question, "b" was asked about and refused, and write never again.
    assert [name for name, _ in rig.tools.calls] == ["write", "execute", "execute", "write"]
    assert rig.prompts.answers == [] and rig.repl.admin_tools.names() == []
    assert "Commands (shell) are always asked about" in await rig.send("/admin list")


async def test_the_origin_of_an_mcp_tool_is_its_server(tmp_path: Path) -> None:
    rig = rig_with(tmp_path)
    assert isinstance(rig.repl.mcp, McpManager)
    servers = cfg.merge({"extensions": {"calc": SERVER}}).extensions
    rig.repl.mcp.known.update(servers)
    rig.repl.admin_tools.add("calc__add")
    assert rig.repl.admin_tools.allows("calc__add")
    rig.repl.mcp.known["calc"] = servers["calc"].model_copy(update={"timeout": 5.0})
    assert rig.repl.admin_tools.allows("calc__add")
    rig.repl.mcp.known["calc"] = servers["calc"].model_copy(update={"command": "other"})
    assert not rig.repl.admin_tools.allows("calc__add")


@pytest.mark.parametrize("args", [["-admin"], ["--admin"], ["--mode", "admin"]])
def test_the_command_line_turns_it_on(
    args: list[str],
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(app_module, "_start_chat", lambda flags, **_: seen.append(flags))
    assert dalal(*args).exit_code == 0
    assert seen[0]["mode"] == "admin"
    assert dalal("-admin", "--mode", "auto").exit_code == 2


def test_no_file_or_variable_turns_it_on(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = dalal("run", "-t", "x", "--mode", "admin")
    assert refused.exit_code == 2 and "auto" in refused.output
    with pytest.raises(cfg.ConfigError, match="dalal --admin"):
        startup.merge_settings({"mode": "admin"}, {})
    monkeypatch.setenv("DALAL_MODE", "admin")
    assert "cannot be a setting" in dalal("info").output
    monkeypatch.delenv("DALAL_MODE")
    assert startup.merge_settings({"mode": "auto"}, {"mode": "admin"}).mode is Mode.ADMIN
