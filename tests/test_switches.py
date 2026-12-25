"""Built-in tools that the user turned off."""

from __future__ import annotations

from pathlib import Path
from typing import get_args

import pytest

from dalal.cli import startup
from dalal.cli.commands.configure import TOOLS
from dalal.core.context import MEMORY_NOTE
from dalal.core.ports import ToolInputError
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.plugins.loader import Plugins
from dalal.storage import config as cfg
from dalal.storage.project import read_project
from dalal.tools import TOOL_NAMES
from dalal.tools.switches import Switched
from tests.fakes import call, reply
from tests.test_cli_app import home  # noqa: F401
from tests.test_cli_render import make_console
from tests.test_cli_repl import Rig
from tests.test_on_demand import Own


def test_all_built_in_tools_can_be_turned_off() -> None:
    assert set(get_args(cfg.ToolName)) == set(TOOLS)
    assert set(TOOLS) == TOOL_NAMES - {"load_skill", LOOK_UP, CALL}


async def test_a_tool_that_is_off_cannot_be_used() -> None:
    own, off = Own("shell", "search"), {"shell"}
    tools = Switched(own, off)
    assert [t.name for t in await tools.list_tools()] == ["search"]
    with pytest.raises(ToolInputError, match="turned shell off"):
        await tools.check("shell", {"n": 1})
    with pytest.raises(ToolInputError, match="turned shell off"):
        await tools.call("shell", {"n": 1})
    assert (await tools.call("search", {"n": 1})).content == "did it" and len(own.calls) == 1
    off.clear()
    assert len(await tools.list_tools()) == 2


async def test_in_a_chat(tmp_path: Path) -> None:
    off: set[str] = set()
    own = Own("shell", "search")
    rig = Rig(
        reply("", call("shell", "1", n=1)),
        reply("I cannot."),
        reply("ok"),
        tools=Switched(own, off),
        tools_off=off,
        folder=tmp_path,
        config=tmp_path / "config.yaml",
        answers=(["search", "web_search"], True, list(TOOLS), True),
    )
    assert "for this chat" in await rig.send("/tools off shell")
    assert off == {"shell"} and not (tmp_path / "config.yaml").exists()
    text = await rig.send("list the disks")
    assert "Unknown tool: shell" in text and not own.calls and not rig.questions
    sent = rig.providers[0].requests[0][-1].text
    assert "turned these tools shell off" in sent
    assert "Turned off: shell" in await rig.send("/tools")
    assert "shell" in await rig.send("/status")
    assert "no built-in tool nope" in await rig.send("/tools off nope")
    assert "Use /tools off NAME" in await rig.send("/tools off")
    await rig.send("/tools on shell")
    assert not off

    await rig.send("/tools choose")
    saved = cfg.read_config(tmp_path / "config.yaml")["disabled_tools"]
    assert set(saved) == set(TOOLS) - {"search", "web_search"} == off
    await rig.send("/tools choose")
    assert "disabled_tools" not in cfg.read_config(tmp_path / "config.yaml") and not off


async def test_the_setting_counts_everywhere_and_only_from_the_user(home: Path) -> None:  # noqa: F811
    keys = {"provider": "openai_compat", "model": "m", "base_url": "http://localhost:1/v1"}
    cfg.save_user_config(startup.config_path(), {**keys, "disabled_tools": ["shell", "web_search"]})
    (home / cfg.PROJECT_CONFIG).parent.mkdir(parents=True, exist_ok=True)
    (home / cfg.PROJECT_CONFIG).write_text("disabled_tools: [read_file]")
    startup.project_trust().trust(home, read_project(home).fingerprint)
    runtime = await startup.prepare(make_console(), {}, ask=None, plugins=Plugins())
    try:
        names = {t.name for source in runtime.tools for t in await source.list_tools()}
        assert "read_file" in names and not names & {"shell", "web_search"}
        assert "shell tool" not in runtime.system and "search the web" not in runtime.system
        assert MEMORY_NOTE not in runtime.system
        assert runtime.settings.disabled_tools == ["shell", "web_search"]
    finally:
        await runtime.close()
    with pytest.raises(cfg.ConfigError):
        cfg.save_user_config(startup.config_path(), {"disabled_tools": ["shel"]})
