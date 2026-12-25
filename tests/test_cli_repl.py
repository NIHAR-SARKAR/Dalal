from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text.utils import fragment_list_to_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from dalal.cli import repl as repl_module
from dalal.cli.commands import CommandRegistry
from dalal.cli.commands.chat import add_plugin_commands, builtin_commands
from dalal.cli.commands.setup import Setup
from dalal.cli.mentions import typed_part
from dalal.cli.prompts import Cancelled
from dalal.cli.repl import KeyWatcher, Repl, SlashCompleter
from dalal.cli.theme import DARK, UNICODE
from dalal.core.context import Session
from dalal.core.messages import ToolResultBlock, Usage
from dalal.core.permissions import Mode
from dalal.core.ports import ModelInfo, ToolSource
from dalal.mcp.manager import McpManager, ServerStatus
from dalal.plugins.loader import Plugins
from dalal.recipes import RecipeFile
from dalal.scheduler.store import TaskStore
from dalal.skills.loader import Skill
from dalal.storage.config import ConfigError, Settings
from dalal.storage.sessions import SessionError, SessionStore
from tests.fakes import (
    FakeProvider,
    FakeTools,
    ScriptedPrompts,
    Step,
    assert_valid_history,
    call,
    reply,
)
from tests.test_cli_render import make_console
from tests.test_storage import MemoryStore


class ReplProvider(FakeProvider):
    model = "model-a"

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo("model-a", 1000, 100), ModelInfo("model-b", 2000, 50)]

    async def aclose(self) -> None:
        self.closed += 100


class StartedServers(McpManager):
    def __init__(self) -> None:
        super().__init__(Path("project"), {})

    def statuses(self) -> list[ServerStatus]:
        return [ServerStatus("good", 3), ServerStatus("bad", error="broke")]


class Rig:
    def __init__(
        self,
        *script: Step,
        answers: tuple[Any, ...] = (),
        mcp: McpManager | None = None,
        tools: ToolSource | None = None,
        folder: Path = Path("project"),
        plugins: Plugins | None = None,
        recipes: Sequence[RecipeFile] = (),
        store: SessionStore | None = None,
        config: Path = Path("no-such-folder/config.yaml"),
        tools_off: set[str] | None = None,
        **settings: Any,
    ) -> None:
        self.tools = FakeTools()
        self.providers: list[ReplProvider] = []
        self.prompts = ScriptedPrompts(*answers)
        self.questions = self.prompts.asked
        self.saved: list[int] = []
        self.save_error = False
        self.script = list(script)
        commands = builtin_commands()
        add_plugin_commands(commands, plugins or Plugins())
        console = make_console()
        self.store = MemoryStore()
        self.setup = Setup(
            console, DARK, UNICODE, self.prompts, False, config, {}, self.store, self.make_client
        )
        self.repl = Repl(
            console=console,
            setup=self.setup,
            settings=Settings(
                provider="anthropic", model="model-a", context_window=1000, **settings
            ),
            folder=folder,
            tools=[tools or self.tools],
            commands=commands,
            make_provider=self.make_provider,
            system="sys",
            redact=lambda s: s,
            animate=False,
            env={},
            prompts=self.prompts,
            make_input=None,
            skills=[Skill("deploy", "How to deploy", "Run the script", Path("s"))],
            mcp=mcp or StartedServers(),
            save=self.save,
            store=store,
            plugins=plugins,
            recipes=recipes,
            tasks=TaskStore(folder / "schedule.db"),
            tools_off=tools_off,
        )

    def make_client(self, kind: str, **options: Any) -> ReplProvider:
        return self.make_provider(Settings(provider=kind, model=options["model"]))

    def make_provider(self, settings: Settings) -> ReplProvider:
        if settings.model == "no-key":
            raise ConfigError("No API key found.")
        provider = ReplProvider(self.script)
        provider.model = settings.model or ""
        self.providers.append(provider)
        return provider

    def save(self, session: Session, provider: str, model: str) -> None:
        self.saved.append(len(session.messages))
        if self.save_error:
            raise SessionError("disk full")

    def printed(self) -> str:
        file = self.repl.console.file
        assert isinstance(file, io.StringIO)
        return file.getvalue()

    async def send(self, *lines: str) -> str:
        file = self.repl.console.file
        assert isinstance(file, io.StringIO)
        start = len(file.getvalue())
        for line in lines:
            await self.repl.submit(line)
        assert_valid_history(self.repl.session)
        return file.getvalue()[start:]


async def test_message_and_status() -> None:
    rig = Rig(reply("hello there"))
    assert "hello there" in await rig.send("hi")
    status = await rig.send("/status")
    assert "2% of 1000" in status and "model-a" in status


@pytest.mark.parametrize(("answer", "ran", "asked"), [("y", 2, 2), ("No", 0, 2), ("Always", 2, 1)])
async def test_approval_answers(answer: str, ran: int, asked: int) -> None:
    rig = Rig(
        reply("", call("write", "1"), call("write", "2")), reply("ok"), answers=(answer, answer)
    )
    await rig.send("go")
    assert (len(rig.tools.calls), len(rig.questions)) == (ran, asked)


async def test_always_is_not_offered_outside_the_folder() -> None:
    rig = Rig(reply("", call("read")), reply("ok"), answers=("y", "n"))
    rig.tools.outside = frozenset({Path("/etc/passwd")})
    await rig.send("go")
    assert rig.prompts.offered[0] == ["Yes", "No"]
    assert len(rig.questions) == 1 and len(rig.tools.calls) == 1


async def test_a_stray_enter_allows_nothing() -> None:
    rig = Rig(reply("", call("write")), reply("ok"), answers=(None,))
    await rig.send("go")
    assert rig.tools.calls == []


async def test_leaving_an_approval_cancels_the_turn() -> None:
    rig = Rig(reply("", call("write")), answers=(Cancelled,))
    assert "Cancelled." in await rig.send("go")
    assert rig.tools.calls == []


async def test_mode_command() -> None:
    rig = Rig(answers=("approve", "This chat only", Cancelled))
    assert "asks before every tool" in await rig.send("/mode")
    assert await rig.send("/mode") == ""  # Esc changes nothing
    assert str(rig.repl.agent.policy.mode) == "approve"
    assert "auto: runs tools, but still asks about commands" in await rig.send("/mode auto")
    assert rig.repl.agent.policy.mode is Mode.AUTO
    assert "Unknown mode" in await rig.send("/mode nope")
    assert rig.repl.agent.policy.mode is Mode.AUTO


async def test_model_command_switches_and_keeps_history() -> None:
    rig = Rig(reply("one"), reply("two"), answers=("model-b", "This chat only"), max_tokens=80)
    await rig.send("hi")
    assert "Model: model-b" in await rig.send("/model")
    assert rig.prompts.offered[0] == ["model-a", "model-b"]
    await rig.send("again")
    assert rig.repl.provider is rig.providers[1] and rig.providers[0].closed >= 100
    assert rig.repl.settings.context_window == 2000 and rig.repl.settings.max_tokens == 50
    assert len(rig.providers[1].requests[0]) == 3
    await rig.send("/model unlisted")
    assert rig.repl.settings.context_window is None
    assert "15 tokens" in await rig.send("/status")


async def test_clear_forgets_history_and_approvals() -> None:
    rig = Rig(reply("", call("write")), reply("ok"), reply("", call("write")), answers=("a", "n"))
    await rig.send("go", "/clear")
    assert rig.repl.session.messages == []
    rig.script.append(reply("ok"))
    await rig.send("go")
    assert len(rig.questions) == 2


async def test_other_commands() -> None:
    rig = Rig(answers=("dark", "This chat only"))
    assert "Theme: dark" in await rig.send("/theme")
    assert "/theme" in await rig.send("/help")
    assert "[write]" in await rig.send("/tools")
    assert "light" in await rig.send("/theme light")
    assert "Use /theme" in await rig.send("/theme pink")
    assert "Unknown command" in await rig.send("/nope")
    assert await rig.send("   ") == ""
    await rig.send("/exit")
    assert rig.repl.leaving


async def test_mcp_and_skills_commands() -> None:
    rig = Rig(reply("ok"), reply("ok"), answers=("bad", "Back", "Done"))
    assert "bad: broke" in await rig.send("/mcp")
    assert rig.prompts.offered[0] == ["good", "bad", "Add an MCP server", "Done"]
    assert "How to deploy" in await rig.send("/skills")
    assert "No skill" in await rig.send("/skills nope")
    await rig.send("/skills deploy", "/skills deploy", "ship it", "next")
    first, second = rig.providers[0].requests
    assert first[0].text.count("Run the script") == 1 and typed_part(first[0].text).endswith(
        "ship it"
    )
    assert second[-1].text == "next"


async def test_compact_command() -> None:
    rig = Rig(reply("one"), reply("the summary"))
    assert "nothing" in await rig.send("/compact")
    assert "summarised" in await rig.send("hi", "/compact")
    assert "the summary" in rig.repl.session.messages[0].text


async def test_every_turn_is_saved_and_failure_is_said_once() -> None:
    rig = Rig(reply("one"), reply("two"), reply("three"))
    await rig.send("a")
    rig.save_error = True
    text = await rig.send("b", "c")
    assert rig.saved == [2, 4, 6] and text.count("disk full") == 1


def test_registry_refuses_duplicates_and_completes() -> None:
    commands = builtin_commands()
    with pytest.raises(ValueError, match="already"):
        commands.add("help", "", commands.get("help").handler)  # type: ignore[union-attr]
    assert CommandRegistry().get("x") is None
    completer = SlashCompleter(commands)

    def complete(text: str) -> list[str]:
        return [c.text for c in completer.get_completions(Document(text), CompleteEvent())]

    assert complete("/mo") == ["/mode", "/model"]
    assert complete("/mode a") == [] and complete("hi /mo") == []


@pytest.mark.parametrize(
    ("keys", "cancels"), [("\x1b", True), ("\x03", True), ("\x1b[A", False), ("abc", False)]
)
async def test_key_watcher(keys: str, cancels: bool) -> None:
    presses = 0

    def cancel() -> None:
        nonlocal presses
        presses += 1

    with create_pipe_input() as pipe:
        watcher = KeyWatcher(cancel, lambda: pipe)
        watcher.start()
        watcher.start()  # starting twice is harmless
        pipe.send_text(keys)
        await asyncio.sleep(0.3)
        watcher.stop()
        watcher.stop()
    assert (presses > 0) is cancels


def _last_result(rig: Rig) -> str:
    blocks = [b for m in rig.repl.session.messages for b in m.blocks]
    return [b for b in blocks if isinstance(b, ToolResultBlock)][-1].content


async def test_fixes_a_failing_test_in_a_sample_project(tmp_path: Path) -> None:
    """The Phase 1 goal, with a scripted model and the real tools."""
    import os
    import sys

    from dalal.tools import builtin_tools

    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (tmp_path / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    prefix = "& " if os.name == "nt" else ""
    test = f'{prefix}"{sys.executable}" -B -m pytest -q -p no:cacheprovider test_calc.py'
    fix = {"path": "calc.py", "old_text": "a - b", "new_text": "a + b"}
    rig = Rig(
        reply("Running the tests.", call("shell", "1", command=test)),
        reply("", call("search", "2", pattern="def add"), call("read_file", "3", path="calc.py")),
        reply("", call("edit_file", "4", **fix)),
        reply("", call("shell", "5", command=test)),
        reply("Fixed: `add` subtracted instead of adding."),
        answers=("a", "y"),
        tools=builtin_tools(tmp_path),
        folder=tmp_path,
    )
    text = await rig.send("Fix the failing test")
    assert "1 passed" in _last_result(rig)
    assert "a + b" in (tmp_path / "calc.py").read_text()
    # Approved once for the command and once for the edit; the re-run was remembered.
    assert len(rig.questions) == 2
    assert "+    return a + b" in text and "✗ shell" in text and "✓ shell" in text


class SlowServers(StartedServers):
    left = 2

    def __init__(self) -> None:
        super().__init__()
        self.up = asyncio.Event()

    async def wait(self) -> None:
        await self.up.wait()
        self.left = 0

    @property
    def starting(self) -> int:
        return self.left


async def test_servers_start_while_the_prompt_is_open() -> None:
    servers = SlowServers()
    rig = Rig(reply("hello"), mcp=servers)
    assert ("loaded", "1 skill, starting 2 MCP servers") in rig.repl.facts()
    await rig.repl.show_home()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chat = asyncio.create_task(rig.repl.run())
        await asyncio.sleep(0.3)
        assert "starting 2 MCP" in fragment_list_to_text(rig.repl._status_bar())
        assert "good ready" not in rig.printed()
        servers.up.set()
        await asyncio.sleep(0.5)
        assert "✓ good ready, 3 tools" in rig.printed()
        assert "✗ bad is not available: broke" in rig.printed()
        assert "starting" not in fragment_list_to_text(rig.repl._status_bar())
        pipe.send_text("hi\r/exit\r")
        await asyncio.wait_for(chat, 5)
    assert ("loaded", "1 skill, 1 MCP server") in rig.repl.facts()  # the broken one is not counted
    assert rig.printed().count("good ready") == 1 and "hello" in rig.printed()


async def test_servers_that_are_ready_before_the_prompt_are_still_told_about() -> None:
    servers = SlowServers()
    rig = Rig(mcp=servers)
    await rig.repl.show_home()
    servers.up.set()
    servers.left = 0
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chat = asyncio.create_task(rig.repl.run())
        await asyncio.sleep(0.3)
        pipe.send_text("/exit\r")
        await asyncio.wait_for(chat, 5)
    assert rig.printed().count("good ready") == 1
    assert "bad is not available: broke" in rig.printed()


def test_status_bar_meter() -> None:
    rig = Rig()
    for tokens, style in ((100, "mode"), (650, "auto"), (900, "full")):
        rig.repl.session.last_usage = Usage(input_tokens=tokens)
        assert f"class:bottom-toolbar.{style}" in [f[0] for f in rig.repl._status_bar()[:2]]


async def test_the_model_is_told_the_day(monkeypatch: pytest.MonkeyPatch) -> None:
    class Day(date):
        now = date(2026, 12, 24)

        @classmethod
        def today(cls) -> Any:
            return cls.now

    monkeypatch.setattr(repl_module, "date", Day)
    rig = Rig(*[reply("ok")] * 4)
    await rig.send("one")
    await rig.send("two")
    Day.now = date(2026, 12, 25)
    await rig.send("three")
    await rig.send("/clear")
    await rig.send("four")
    sent = [request[-1].text for request in rig.providers[0].requests]
    assert sent[0].endswith("today is Thursday, 2026-12-24.)") and sent[1] == "two"
    assert "Friday, 2026-12-25" in sent[2] and "Friday, 2026-12-25" in sent[3]
