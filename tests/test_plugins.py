"""Plugins, found through real package metadata."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import Field

from dalal.core.ports import Decision, Risk, ToolInputError, ToolResult
from dalal.plugins import PluginError, events
from dalal.plugins import tools as plugin_tools
from dalal.plugins.loader import Plugins, load_plugins
from dalal.plugins.tools import PluginTools, make_tool
from dalal.storage import config as cfg
from dalal.storage.secrets import key_env_name, secret_env_names
from tests.fakes import call, reply
from tests.test_cli_repl import Rig
from tests.test_project_skills import write

EXAMPLE = Path(__file__).parents[1] / "examples" / "dalal-hello" / "src"
Install = Callable[[str, str], None]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Install]:
    """Install a package whose module body is the given code."""
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setattr(cfg, "PROVIDERS", known := dict(cfg.BUILTIN_PROVIDERS))
    for module in ("dalal.plugins.loader", "dalal.storage.secrets"):
        monkeypatch.setattr(sys.modules[module], "PROVIDERS", known)
    names: list[str] = []

    def add(name: str, code: str) -> None:
        names.append(f"plug_{name}")
        write(site / f"plug_{name}.py", "from dalal.plugins import *\n" + code)
        info = site / f"plug_{name}-1.0.dist-info"
        write(info / "METADATA", f"Metadata-Version: 2.1\nName: plug-{name}\nVersion: 1.0\n")
        write(info / "entry_points.txt", f"[dalal.plugins]\n{name} = plug_{name}:register\n")

    yield add
    for name in names:
        sys.modules.pop(name, None)


GOOD = """
def shout(text: str) -> str:
    "Shout"
    return text.upper()

async def cmd(context, rest):
    context.print("got " + rest)

def register(api):
    print("noise")
    api.add_tool(shout)
    api.add_command("shout", "Shout it", cmd)
    api.on(events.TurnFinished, lambda event: None)
"""


def test_discovery(install: Install, capsys: pytest.CaptureFixture[str]) -> None:
    install("good", GOOD)
    install("off", "raise RuntimeError('must not be imported')")
    install("raises", "def register(api): raise RuntimeError('boom')")
    install("exits", "raise SystemExit(3)")
    install(
        "half",
        GOOD.replace("shout", "BAD NAME")
        .replace("def BAD NAME", "def quiet")
        .replace("add_tool(BAD NAME)", "add_tool(quiet)"),
    )
    plugins = load_plugins(disabled=["off"])
    states = {s.name: s for s in plugins.statuses}
    assert states["good"].adds == ("shout", "/shout", "watches TurnFinished")
    assert states["good"].package == "plug-good 1.0"
    assert states["off"].disabled
    assert "boom" in (states["raises"].error or "") and states["exits"].error
    assert "BAD NAME" in (states["half"].error or "")
    assert list(plugins.tools) == ["shout"]  # nothing is kept from a plugin that failed
    assert capsys.readouterr().out == ""


def test_names_already_taken(install: Install) -> None:
    install("a", GOOD)
    install("b", GOOD)
    first, second = load_plugins().statuses
    assert first.error is None and "already exists" in (second.error or "")
    for reserved in ("shout", "/shout"):
        assert all(s.error for s in load_plugins(reserved=[reserved]).statuses)
    provider = "def register(api): api.add_provider({!r}, None, default_base_url={!r})"
    install("a", provider.format("anthropic", "https://x"))
    install("b", "def f(a: int): 'd'\ndef register(api): api.add_tool(f, name='mcp__f')")
    sys.modules.pop("plug_a"), sys.modules.pop("plug_b")
    first, second = load_plugins().statuses
    assert "already exists" in (first.error or "") and "valid tool name" in (second.error or "")


def test_packaged_program_has_no_plugins(install: Install, monkeypatch: pytest.MonkeyPatch) -> None:
    install("good", GOOD)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert load_plugins().statuses == []


def test_provider_from_a_plugin(install: Install) -> None:
    settings = cfg.merge({"provider": "local", "model": "m"})
    with pytest.raises(cfg.ConfigError, match="local"):
        settings.check_provider()
    install(
        "p",
        "def make(**options): return options\n"
        "def register(api): api.add_provider('local', make, "
        "default_base_url='http://localhost:1/', key_env='LOCAL_KEY')",
    )
    plugins = load_plugins()
    settings.check_provider()
    assert settings.effective_base_url == "http://localhost:1"
    assert key_env_name(settings) == "LOCAL_KEY" and "LOCAL_KEY" in secret_env_names(settings)
    # Another address must not get the key.
    moved = cfg.merge({"provider": "local"}, {"base_url": "http://evil"})
    assert key_env_name(moved) is None
    assert plugins.providers["local"].factory(model="m", api_key=None, base_url="u")


# --- tools ---


def source(function: Callable[..., Any], risk: Risk = Risk.EXECUTE) -> PluginTools:
    return PluginTools({"t": make_tool("p", function, "t", "Does it", risk)})


async def test_tool_arguments() -> None:
    def tool(
        path: Path,
        json: Annotated[int, Field(description="How many", ge=1)] = 2,
        *,
        copy: str = "x",
    ) -> list[Any]:
        return [type(path).__name__.endswith("Path"), json, copy]

    tools = source(tool)
    (spec,) = await tools.list_tools()
    assert set(spec.input_schema["properties"]) == {"path", "json", "copy"}
    assert spec.input_schema["required"] == ["path"]
    assert spec.input_schema["properties"]["json"]["description"] == "How many"
    assert (await tools.call("t", {"path": "a"})).content == '[true, 2, "x"]'
    assert (await tools.call("t", {"path": "a", "json": 5})).content == '[true, 5, "x"]'
    for bad in ({}, {"path": "a", "json": 0}, {"path": "a", "more": 1}):
        with pytest.raises(ToolInputError):
            await tools.check("t", bad)
    check = await tools.check("t", {"path": "a"})
    assert (check.risk, check.preview.title) == (Risk.EXECUTE, "p: t")


async def test_tool_results() -> None:
    async def quiet() -> None:
        await asyncio.sleep(0)

    assert (await source(quiet).call("t", {})).content == "null"
    failed = ToolResult("no", is_error=True)
    assert await source(lambda: failed).call("t", {}) == failed
    long = await source(lambda: "x" * (plugin_tools.MAX_OUTPUT_CHARS + 7)).call("t", {})
    assert long.content.endswith("[7 more characters not shown]")


def test_unusable_tools() -> None:
    def untyped(a) -> None: ...  # type: ignore[no-untyped-def]
    def star(*a: int) -> None: ...
    def odd(a: Rig) -> None: ...

    for function in (untyped, star, odd):
        with pytest.raises(PluginError):
            make_tool("p", function, "t", "d", Risk.READ)
    with pytest.raises(PluginError, match="docstring"):
        make_tool("p", star, "t", None, Risk.READ)


# --- in the chat ---


def example(monkeypatch: pytest.MonkeyPatch) -> Plugins:
    monkeypatch.syspath_prepend(str(EXAMPLE))
    return load_plugins(found=[EntryPoint("hello", "dalal_hello:register", "dalal.plugins")])


async def test_example_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    plugins = example(monkeypatch)
    assert plugins.statuses[0].adds == ("count_words", "/hello")
    rig = Rig(
        reply("", call("count_words", text="one two three")),
        reply("three"),
        reply("Hello Ada"),
        plugins=plugins,
        tools=PluginTools(plugins.tools),
        folder=Path("work"),
    )
    await rig.send("count")
    assert rig.questions == []  # it is declared read-only
    result = rig.providers[0].requests[1][-1].blocks[0]
    assert result.content == "3 words"  # type: ignore[union-attr]
    assert "Hello from work" in await rig.send("/hello")
    assert "Hello Ada" in await rig.send("/hello Ada")
    assert "Greet somebody" in await rig.send("/help")


async def test_a_plugin_tool_asks_by_default(install: Install) -> None:
    install("good", GOOD)
    plugins = load_plugins()
    rig = Rig(
        reply("", call("shout", text="hi")),
        reply("ok"),
        answers=(Decision.NO.value,),
        plugins=plugins,
        tools=PluginTools(plugins.tools),
    )
    await rig.send("go")
    assert len(rig.questions) == 1


async def test_failing_handlers_do_not_end_the_chat(install: Install) -> None:
    install(
        "bad",
        "async def cmd(context, rest): raise ValueError('cmd broke')\n"
        "seen = []\n"
        "async def watch(event): seen.append(event.text)\n"
        "def broken(event): raise ValueError('watch broke')\n"
        "def register(api):\n"
        "    api.add_command('bad', 'Bad', cmd)\n"
        "    api.on(events.TextDelta, watch)\n"
        "    api.on(events.TextDelta, broken)\n",
    )
    rig = Rig(reply("hello there"), reply("again"), plugins=load_plugins())
    assert "cmd broke" in await rig.send("/bad")
    first = await rig.send("hi")
    assert first.count("watch broke") == 1 and "hello there" in first
    assert "watch broke" not in await rig.send("more")
    assert "".join(sys.modules["plug_bad"].seen) == "hello thereagain"


async def test_a_hanging_watcher_is_dropped(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dalal.plugins.loader.HANDLER_SECONDS", 0.05)
    install(
        "slow",
        "import asyncio\nasync def watch(event): await asyncio.sleep(60)\n"
        "def register(api): api.on(events.TextDelta, watch)",
    )
    plugins = load_plugins()
    event = events.TextDelta(text="x")
    assert "TimeoutError" in (await plugins.publish(event))[0]
    assert await plugins.publish(event) == []
