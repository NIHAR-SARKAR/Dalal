from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input

from dalal.cli.commands import CommandRegistry
from dalal.cli.commands.chat import add_plugin_commands, builtin_commands
from dalal.cli.repl import KeyWatcher, Repl, SlashCompleter
from dalal.core.context import Session
from dalal.core.messages import ToolResultBlock
from dalal.core.permissions import Mode
from dalal.core.ports import ModelInfo, ToolSource
from dalal.mcp.manager import ServerStatus
from dalal.plugins.loader import Plugins
from dalal.recipes import RecipeFile
from dalal.skills.loader import Skill
from dalal.storage.config import Settings
from dalal.storage.sessions import SessionError
from tests.fakes import FakeProvider, FakeTools, Step, assert_valid_history, call, reply
from tests.test_cli_render import make_console


class ReplProvider(FakeProvider):
    model = "model-a"

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo("model-a", 1000, 100), ModelInfo("model-b", 2000, 50)]

    async def aclose(self) -> None:
        self.closed += 100


class Rig:
    def __init__(
        self,
        *script: Step,
        answers: tuple[str | type[BaseException], ...] = (),
        tools: ToolSource | None = None,
        folder: Path = Path("project"),
        plugins: Plugins | None = None,
        recipes: Sequence[RecipeFile] = (),
        **settings: Any,
    ) -> None:
        self.tools = FakeTools()
        self.providers: list[ReplProvider] = []
        self.questions: list[str] = []
        self.answers = list(answers)
        self.saved: list[int] = []
        self.save_error = False
        self.script = list(script)
        commands = builtin_commands()
        add_plugin_commands(commands, plugins or Plugins())
        self.repl = Repl(
            console=make_console(),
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
            ask=self.ask,
            make_input=None,
            skills=[Skill("deploy", "How to deploy", "Run the script", Path("s"))],
            mcp_statuses=lambda: [ServerStatus("good", 3), ServerStatus("bad", error="broke")],
            save=self.save,
            plugins=plugins,
            recipes=recipes,
        )

    def make_provider(self, settings: Settings) -> ReplProvider:
        provider = ReplProvider(self.script)
        provider.model = settings.model or ""
        self.providers.append(provider)
        return provider

    def save(self, session: Session, model: str) -> None:
        self.saved.append(len(session.messages))
        if self.save_error:
            raise SessionError("disk full")

    async def ask(self, question: str) -> str:
        self.questions.append(question)
        answer = self.answers.pop(0)
        if isinstance(answer, str):
            return answer
        raise answer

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


@pytest.mark.parametrize(("answer", "ran", "asked"), [("y", 2, 2), ("no", 0, 2), ("Always", 2, 1)])
async def test_approval_answers(answer: str, ran: int, asked: int) -> None:
    rig = Rig(
        reply("", call("write", "1"), call("write", "2")), reply("ok"), answers=(answer, answer)
    )
    await rig.send("go")
    assert (len(rig.tools.calls), len(rig.questions)) == (ran, asked)


async def test_unclear_answers_are_asked_again() -> None:
    rig = Rig(reply("", call("write")), reply("ok"), answers=("", "yep", "y"))
    await rig.send("go")
    assert len(rig.questions) == 3 and len(rig.tools.calls) == 1


async def test_always_is_not_offered_outside_the_folder() -> None:
    rig = Rig(reply("", call("read")), reply("ok"), answers=("a", "n"))
    rig.tools.outside = frozenset({Path("/etc/passwd")})
    await rig.send("go")
    assert "lways" not in rig.questions[0]
    assert len(rig.questions) == 2 and rig.tools.calls == []


@pytest.mark.parametrize("stop", [KeyboardInterrupt, EOFError])
async def test_interrupting_an_approval_cancels_the_turn(stop: type[BaseException]) -> None:
    rig = Rig(reply("", call("write")), answers=(stop,))
    assert "Cancelled." in await rig.send("go")
    assert rig.tools.calls == []


async def test_mode_command() -> None:
    rig = Rig()
    assert "* smart" in await rig.send("/mode")
    assert "* auto" in await rig.send("/mode auto")
    assert rig.repl.agent.policy.mode is Mode.AUTO
    assert "Unknown mode" in await rig.send("/mode nope")
    assert rig.repl.agent.policy.mode is Mode.AUTO


async def test_model_command_switches_and_keeps_history() -> None:
    rig = Rig(reply("one"), reply("two"), max_tokens=80)
    await rig.send("hi")
    assert "model-b" in await rig.send("/model")
    await rig.send("/model model-b", "again")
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
    rig = Rig()
    assert "/theme" in await rig.send("/help")
    assert "[write]" in await rig.send("/tools")
    assert "light" in await rig.send("/theme light")
    assert "Use /theme" in await rig.send("/theme pink")
    assert "Unknown command" in await rig.send("/nope")
    assert await rig.send("   ") == ""
    await rig.send("/exit")
    assert rig.repl.leaving


async def test_mcp_and_skills_commands() -> None:
    rig = Rig(reply("ok"), reply("ok"))
    servers = await rig.send("/mcp")
    assert "3 tools" in servers and "broke" in servers
    assert "How to deploy" in await rig.send("/skills")
    assert "No skill" in await rig.send("/skills nope")
    await rig.send("/skills deploy", "/skills deploy", "ship it", "next")
    first, second = rig.providers[0].requests
    assert first[0].text.count("Run the script") == 1 and first[0].text.endswith("ship it")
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
