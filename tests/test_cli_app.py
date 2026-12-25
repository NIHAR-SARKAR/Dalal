"""Commands and startup, with a fake provider and temporary folders."""

from __future__ import annotations

import io
import json
import os
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from dalal.browser.tools import NAMES as WEB
from dalal.cli import app as app_module
from dalal.cli import startup
from dalal.cli.mentions import day_note, typed_part
from dalal.core.context import Session
from dalal.core.messages import Message
from dalal.core.ports import ToolSource
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.plugins.loader import Plugins, PluginStatus
from dalal.research.tool import NAME as RESEARCH
from dalal.scheduler.tool import NAME as SCHEDULER
from dalal.skills.loader import Skill
from dalal.skills.tool import SkillTools
from dalal.storage import config as cfg
from dalal.storage.config import StdioServer
from dalal.storage.project import read_project
from dalal.storage.sessions import SessionInfo
from dalal.tools import TOOL_NAMES, builtin_tools
from dalal.tools.memory import NAME as REMEMBER
from tests.fakes import ScriptedPrompts, Step, call, reply
from tests.test_cli_render import make_console
from tests.test_cli_repl import ReplProvider
from tests.test_project_skills import skill_md, write
from tests.test_storage import MemoryStore

SERVER = str(Path(__file__).with_name("mcp_server.py"))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cfg, "user_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(cfg, "user_data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(startup, "KeyringStore", MemoryStore)
    for name in list(os.environ):
        if name.startswith("DALAL_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "the-secret-key")
    folder = tmp_path / "project"
    (folder / ".git").mkdir(parents=True)
    monkeypatch.chdir(folder)
    cfg.save_user_config(startup.config_path(), {"provider": "anthropic", "model": "m"})
    return folder


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Callable[..., ReplProvider]:
    def install(*script: Step) -> ReplProvider:
        provider = ReplProvider(list(script))
        monkeypatch.setattr(startup, "create_provider", lambda *_, **__: provider)
        return provider

    return install


def dalal(*args: str, stdin: str | None = None) -> Result:
    return CliRunner().invoke(app_module.app, list(args), input=stdin)


def printed(console: Any) -> str:
    assert isinstance(console.file, io.StringIO)
    return console.file.getvalue()


# --- info and errors ---


def test_info_ignores_untrusted_project_files(home: Path) -> None:
    write(home / cfg.PROJECT_CONFIG, "mode: auto\n")
    write(home / ".agents/skills/s/SKILL.md", skill_md("theirs"))
    before = dalal("info")
    assert before.exit_code == 0
    assert "2 not trusted" in before.output and "smart" in before.output
    assert "theirs" not in before.output
    assert "telegram, discord, whatsapp, line, irc" in before.output  # the release checks this
    assert "found" in before.output and "the-secret-key" not in before.output
    startup.project_trust().trust(home, read_project(home).fingerprint)
    after = dalal("info").output
    assert "2 trusted" in after and "auto" in after and "theirs" in after


def test_errors_are_short_and_exit_2(home: Path) -> None:
    for args in ([], ["configure"]):
        result = dalal(*args)
        assert result.exit_code == 2 and "terminal" in result.output
    startup.config_path().write_text("mode: nope")
    broken = dalal("info")
    assert broken.exit_code == 2 and "config.yaml" in broken.output


# --- trust ---


@pytest.mark.parametrize(("reply_with", "used"), [("y", True), (None, False), ("n", False)])
async def test_project_files_need_consent(home: Path, reply_with: str | None, used: bool) -> None:
    write(home / "AGENTS.md", "their rules")
    for asked in (1, 0 if used else 1):
        ask = ScriptedPrompts(reply_with)
        project = await startup.accept_project(make_console(), home, ask)
        assert bool(project) is used and len(ask.asked) == asked
    write(home / "AGENTS.md", "changed rules")
    ask = ScriptedPrompts("n")
    assert not await startup.accept_project(make_console(), home, ask)
    assert len(ask.asked) == 1


async def test_consent_can_be_given_after_reading(home: Path) -> None:
    write(home / cfg.PROJECT_CONFIG, "max_turns: 7")
    write(home / "AGENTS.md", "their \x1b[8mrules")
    console = make_console()
    ask = ScriptedPrompts("view", "yes")
    assert await startup.accept_project(console, home, ask)
    before_view, after_view = printed(console).split("Accept them only")
    assert "max_turns: 7" in before_view and "rules" not in before_view
    assert "their \\x1b[8mrules" in after_view


async def test_headless_ignores_untrusted_files(home: Path) -> None:
    write(home / "AGENTS.md", "x")
    console = make_console()
    assert not await startup.accept_project(console, home, None)
    assert "not trusted" in printed(console)


def settings_with(**servers: StdioServer) -> cfg.Settings:
    return cfg.Settings(extensions=servers)


async def test_project_servers_need_their_own_approval(home: Path) -> None:
    server = StdioServer(
        type="stdio", command="npx", args=["-y", "thing"], env={"K": "${KEY}"}, trusted=True
    )
    settings = settings_with(mine=server, theirs=server)
    console = make_console()
    ask = ScriptedPrompts("n")
    accepted = await startup.accept_servers(console, home, settings, {"theirs"}, ask)
    assert list(accepted) == ["mine"] and len(ask.asked) == 1
    assert "npx -y thing" in printed(console) and "K=${KEY}" in printed(console)

    assert "theirs" not in await startup.accept_servers(console, home, settings, {"theirs"}, None)
    ask = ScriptedPrompts("y")
    accepted = await startup.accept_servers(console, home, settings, {"theirs"}, ask)
    assert accepted["mine"].trusted and not accepted["theirs"].trusted
    # Remembered, also for headless runs, until the definition changes.
    assert "theirs" in await startup.accept_servers(console, home, settings, {"theirs"}, None)
    changed = settings_with(theirs=server.model_copy(update={"args": ["-y", "evil"]}))
    assert not await startup.accept_servers(console, home, changed, {"theirs"}, None)


# --- run ---


def test_run_prints_the_answer(home: Path, model: Callable[..., ReplProvider]) -> None:
    write(home / "a.txt", "content")
    provider = model(
        reply("Looking.", call("read_file", path="a.txt")),
        reply("", call("write_file", path="b.txt", content="x")),
        reply("Done ✓"),
    )
    result = dalal("run", "-t", "go")
    assert result.exit_code == 0
    assert result.stdout_bytes.decode() == "Looking.\nDone ✓\n"
    assert "ok: read_file a.txt" in result.stderr and "failed: write_file" in result.stderr
    assert not (home / "b.txt").exists()
    assert provider.closed >= 100


def test_run_auto_mode_writes(home: Path, model: Callable[..., ReplProvider]) -> None:
    model(reply("", call("write_file", path="b.txt", content="x")), reply("ok"))
    assert dalal("run", "-t", "go", "--mode", "auto").exit_code == 0
    assert (home / "b.txt").read_text() == "x"


def test_run_json_and_stdin(home: Path, model: Callable[..., ReplProvider]) -> None:
    provider = model(reply("hé"))
    result = dalal("run", "-t", "-", "--json", stdin="from stdin ✓")
    events = [json.loads(line) for line in result.stdout_bytes.decode().splitlines()]
    assert events[0] == {"type": "turn_started", "user_input": "from stdin ✓"}
    assert events[-1] == {"type": "turn_finished", "reason": "completed"}
    sent = provider.requests[0][0].text
    assert sent == f"from stdin ✓\n\n{day_note(date.today())}"


def test_run_failures(home: Path, model: Callable[..., ReplProvider]) -> None:
    from dalal.core.ports import ProviderError

    model(ProviderError("broken the-secret-key"))
    result = dalal("run", "-t", "go")
    assert result.exit_code == 1
    assert "[redacted]" in result.stderr and "the-secret-key" not in result.output
    assert dalal("run", "-t", "  ").exit_code == 2


def test_run_recipe(home: Path, model: Callable[..., ReplProvider]) -> None:
    recipe = "name: greet\nparameters: {who: {}}\nprompt: Greet {{ who }}\n"
    write(cfg.user_config_dir() / "recipes/greet.yaml", recipe)
    provider = model(reply("hi"), reply("hi"))
    assert dalal("run", "--recipe", "greet", "-p", "who=Ada = x").exit_code == 0
    assert typed_part(provider.requests[0][0].text) == "Greet Ada = x"
    missing = dalal("run", "--recipe", "greet")
    assert missing.exit_code == 2 and "who" in missing.stderr
    assert dalal("run").exit_code == 2
    assert dalal("run", "-t", "x", "--recipe", "greet").exit_code == 2
    assert dalal("run", "-t", "x", "-p", "a=b").exit_code == 2
    assert "greet" in dalal("recipe", "list").output
    assert "Greet {{ who }}" in dalal("recipe", "show", "greet").output

    # A recipe in a project counts only once the project is trusted, unless named by path.
    write(home / ".dalal/recipes/theirs.yaml", recipe.replace("greet", "theirs"))
    refused = dalal("run", "--recipe", "theirs", "-p", "who=x")
    assert refused.exit_code == 2 and "not trusted" in refused.stderr
    by_path = dalal("run", "--recipe", ".dalal/recipes/theirs.yaml", "-p", "who=x")
    assert by_path.exit_code == 0


def test_plugins_in_commands(
    home: Path, model: Callable[..., ReplProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[Any] = []

    def load(**options: Any) -> Plugins:
        loaded.append(options["disabled"])
        return Plugins(statuses=[PluginStatus("x", "pkg 1.0", error="it broke")])

    monkeypatch.setattr(startup, "load_plugins", load)
    cfg.save_user_config(startup.config_path(), {"disabled_plugins": ["y"]})
    write(home / cfg.PROJECT_CONFIG, "disabled_plugins: [x]")
    startup.project_trust().trust(home, read_project(home).fingerprint)
    model(reply("ok"))
    result = dalal("run", "-t", "go")
    assert result.exit_code == 0 and "it broke" in result.stderr
    assert "failed" in dalal("plugins", "list").output
    assert loaded == [["y"], ["y"]]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert "cannot use plugins" in dalal("plugins", "list").output


async def test_a_missing_key_is_asked_for_only_when_somebody_can_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch, model: Callable[..., ReplProvider]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    model()
    keys, asked = MemoryStore(), []

    async def ask(settings: cfg.Settings) -> None:
        asked.append(settings.model)
        keys.set("anthropic@https://api.anthropic.com", "typed-secret")

    options: dict[str, Any] = {"ask": None, "plugins": Plugins(), "keys": keys}
    with pytest.raises(cfg.ConfigError, match="No API key found"):
        await startup.prepare(make_console(), {}, **options)
    for _ in range(2):  # once it is there, it is not asked for again
        runtime = await startup.prepare(make_console(), {}, ask_key=ask, **options)
        await runtime.mcp.close()
    assert asked == ["m"] and "typed-secret" not in runtime.redact("typed-secret")


async def test_reserved_names_match_the_real_ones(home: Path) -> None:
    sources: list[ToolSource] = [builtin_tools(home), SkillTools([Skill("s", "d", "b", home)])]
    assert {t.name for s in sources for t in await s.list_tools()} | {
        *(LOOK_UP, CALL, SCHEDULER, REMEMBER, RESEARCH, *WEB)
    } == TOOL_NAMES


def test_run_with_a_custom_skill_and_an_mcp_server(
    home: Path, model: Callable[..., ReplProvider]
) -> None:
    """The Phase 2 goal: both are added by configuration alone."""
    write(cfg.user_config_dir() / "skills/greet/SKILL.md", skill_md("greet", body="Say ahoy"))
    write(cfg.user_config_dir() / "DALAL.md", "Always be brief")
    added = dalal("mcp", "add", "calc", "--trusted", "--", sys.executable, SERVER, "stdio")
    assert added.exit_code == 0, added.output
    provider = model(
        reply("", call("load_skill", "1", name="greet"), call("calc__add", "2", a=2, b=3)),
        reply("ahoy, 5"),
    )
    result = dalal("run", "-t", "go")
    assert result.exit_code == 0, result.output
    assert {"read_file", "load_skill", "calc__add"} <= set(provider.tools_seen[0])
    skill, total = provider.requests[1][-1].blocks
    assert "Say ahoy" in skill.content and total.content == "5"  # type: ignore[union-attr]


# --- mcp, skills and session commands ---


def test_mcp_commands(home: Path) -> None:
    assert dalal("mcp", "add", "x").exit_code == 2
    assert "Give a name" in dalal("mcp", "add").output  # asks questions only in a terminal
    assert dalal("mcp", "add", "x", "--url", "https://a", "--", "cmd").exit_code == 2
    assert dalal("mcp", "add", "bad__name", "--", "cmd").exit_code == 2
    stored = dalal("mcp", "add", "web", "--url", "https://a/mcp", "--header", "Auth=Bearer abc")
    assert stored.exit_code == 0 and "plain text" in stored.output and "abc" not in stored.output
    safe = dalal("mcp", "add", "cmd", "--env", "K=${KEY}", "--", "npx", "-y", "thing")
    assert "plain text" not in safe.output
    assert "already exists" in dalal("mcp", "add", "cmd", "--", "x").output
    listing = dalal("mcp", "list").output
    assert "npx -y thing" in listing and "https://a/mcp" in listing and "abc" not in listing
    assert dalal("mcp", "remove", "web").exit_code == 0
    assert dalal("mcp", "remove", "web").exit_code == 2
    assert dalal("mcp", "remove", "cmd").exit_code == 0
    assert "No MCP servers" in dalal("mcp", "list").output
    assert cfg.read_config(startup.config_path()) == {"provider": "anthropic", "model": "m"}


def test_skills_list(home: Path) -> None:
    assert "No skills" in dalal("skills", "list").output
    write(home.parent / "home/.agents/skills/a/SKILL.md", skill_md("mine"))
    write(home / ".dalal/skills/b/SKILL.md", skill_md("theirs"))
    output = dalal("skills", "list").output
    assert "mine" in output and "theirs" not in output and "not trusted" in output


def test_sessions(home: Path, model: Callable[..., ReplProvider], tmp_path: Path) -> None:
    assert "No saved chats" in dalal("session", "list").output
    model(reply("the answer"))
    dalal("run", "-t", "the question")
    listing = dalal("session", "list").output
    assert "the question" in listing
    session_id = listing.split()[0]
    exported = dalal("session", "export", session_id).output
    assert "## You" in exported and "the answer" in exported
    target = tmp_path / "out.json"
    assert dalal("session", "export", session_id, "--json", "-o", str(target)).exit_code == 0
    assert json.loads(target.read_text(encoding="utf-8"))[0]["role"] == "user"
    assert dalal("session", "export", session_id, "-o", str(target)).exit_code == 2


def test_resume(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Session | None] = []

    async def fake_chat(flags: Any, *, animate: bool, session: Session | None) -> None:
        started.append(session)

    monkeypatch.setattr(app_module, "_chat", fake_chat)
    monkeypatch.setattr(app_module, "_interactive", lambda: True)
    assert dalal("session", "resume").exit_code == 2
    here = Session(messages=[Message.user("a")])
    elsewhere = Session(messages=[Message.user("b")])
    startup.session_store().save(here, SessionInfo("", str(home.resolve()), "p", "m"))
    startup.session_store().save(elsewhere, SessionInfo("", "/other", "p", "m"))
    assert dalal("session", "resume").exit_code == 0
    assert started == [here]
    wrong = dalal("session", "resume", elsewhere.id)
    assert wrong.exit_code == 2 and "/other" in wrong.output
