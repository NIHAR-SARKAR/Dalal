"""`dalal connect`, and the gateway with everything that a real start prepares."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dalal.cli import startup
from dalal.cli.commands import connectors as commands
from dalal.cli.commands.settings import configure
from dalal.cli.connecting import audit_log, connect_store, find_secrets, run_gateway, secret_account
from dalal.connect import gateway as gateway_module
from dalal.connect.config import ConnectSettings
from dalal.connect.gateway import Gateway
from dalal.connect.models import Capability, ConnectError, SetupError
from dalal.connect.store import Refused
from dalal.storage import config as cfg
from dalal.storage.config import merge
from tests.connect_rig import OWNER, STRANGER, MemoryApp, settings_with, until
from tests.fakes import call, reply
from tests.test_cli_app import dalal, home, model  # noqa: F401  (fixtures)
from tests.test_cli_render import make_console
from tests.test_cli_repl import ReplProvider
from tests.test_configure import Rig as Terminal
from tests.test_storage import MemoryStore

TOKEN = "777:telegram-secret"


@pytest.fixture
def keyring(home: Path, monkeypatch: pytest.MonkeyPatch) -> MemoryStore:  # noqa: F811
    store = MemoryStore()
    monkeypatch.setattr(startup, "KeyringStore", lambda: store)
    return store


def save_telegram(**channel: Any) -> None:
    settings = {"enabled": True, "allowed_users": [OWNER], **channel}
    cfg.save_user_config(startup.config_path(), {"connect": {"channels": {"telegram": settings}}})


# --- settings ---


def test_a_project_cannot_let_anybody_in(home: Path) -> None:  # noqa: F811
    save_telegram()
    theirs = {"connect": settings_with(allowed_users=[STRANGER]).model_dump()}
    assert merge(theirs).connect.channel("telegram").allowed_users == [STRANGER]
    mine = cfg.read_connect(startup.config_path())
    assert mine.channel("telegram").allowed_users == [OWNER]


def test_users(home: Path) -> None:  # noqa: F811
    save_telegram(user_modes={OWNER: "approve"})
    connect_store().refuse(Refused("telegram", STRANGER, "Eve", "", "no", time.time()))
    listed = dalal("connect", "users").output
    assert f"telegram  {OWNER}  approve" in listed
    assert f"dalal connect users allow telegram {STRANGER}" in listed
    assert dalal("connect", "users", "allow", "telegram", STRANGER).exit_code == 0
    channel = cfg.read_connect(startup.config_path()).channel("telegram")
    assert channel.allowed_users == [OWNER, STRANGER] and channel.user_modes
    assert "Turned away" not in dalal("connect", "users").output
    assert dalal("connect", "users", "deny", "telegram", STRANGER).exit_code == 0
    assert dalal("connect", "users", "deny", "telegram", STRANGER).exit_code != 0
    wrong = dalal("connect", "users", "allow", "telegram", "@eve")
    assert wrong.exit_code != 0 and "number" in wrong.output
    assert dalal("connect", "users", "allow-group", "irc", "#x").exit_code != 0


def test_what_is_said_without_a_gateway(home: Path) -> None:  # noqa: F811
    assert "Not running" in dalal("connect", "status").output
    assert "not running" in dalal("connect", "stop").output
    assert "Nothing happened" in dalal("connect", "logs").output
    for args in (("start",), ("restart",), ("add", "telegram"), ("test", "fax"), ("remove", "irc")):
        result = dalal("connect", *args)
        assert result.exit_code == 2, args
        assert "Traceback" not in result.output
    assert "dalal connect add" in dalal("connect", "start").output


# --- tokens ---


async def test_adding_telegram(
    home: Path,  # noqa: F811
    keyring: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def probe(name: str, path: Path) -> str:
        return "@my_bot"

    monkeypatch.setattr(commands, "probe", probe)
    terminal = Terminal(home, TOKEN, f"nobody, {OWNER}", f"{OWNER}", store=keyring)
    terminal.setup.config_path = startup.config_path()
    await commands.add_app(terminal.setup, "telegram")
    assert keyring.entries == {secret_account("telegram", "token"): TOKEN}
    text = startup.config_path().read_text(encoding="utf-8")
    assert TOKEN not in text and TOKEN not in terminal.text and "@my_bot" in terminal.text
    settings = cfg.read_connect(startup.config_path())
    assert settings.active() == ["telegram"]
    assert settings.channel("telegram").allowed_users == [OWNER]
    assert find_secrets("telegram", settings) == {"token": TOKEN}
    # Adding it again changes what is typed, and keeps the rest.
    again = Terminal(home, "", "", store=keyring)
    again.setup.config_path = startup.config_path()
    await commands.add_app(again.setup, "telegram")
    assert keyring.entries[secret_account("telegram", "token")] == TOKEN

    assert dalal("connect", "remove", "telegram", "--yes").exit_code == 0
    assert keyring.entries == {}
    settings = cfg.read_connect(startup.config_path())
    assert settings.active() == [] and settings.channel("telegram").allowed_users == []


async def test_adding_irc(
    home: Path,  # noqa: F811
    keyring: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def probe(name: str, path: Path) -> str:
        raise ConnectError("no answer")

    monkeypatch.setattr(commands, "probe", probe)
    answers = ("irc.example.net", "Yes", "6697", "my bot", "mybot", "#team", "", "", "ann")
    terminal = Terminal(home, *answers, store=keyring)
    terminal.setup.config_path = startup.config_path()
    await commands.add_app(terminal.setup, "irc")
    assert "The test failed: no answer" in terminal.text
    irc = cfg.read_connect(startup.config_path()).channels.irc
    assert (irc.nickname, irc.channels, irc.allowed_users, irc.tls) == (
        *("mybot", ["#team"], ["ann"]),
        True,
    )


def test_variables_come_first_and_missing_ones_are_named(
    home: Path,  # noqa: F811
    keyring: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with()
    with pytest.raises(SetupError, match="DALAL_TELEGRAM"):
        find_secrets("telegram", settings)
    keyring.set(secret_account("telegram", "token"), "saved")
    (variable,) = [c.variable for c in settings.channel("telegram").credentials()]
    monkeypatch.setenv(variable, TOKEN)
    assert find_secrets("telegram", settings) == {"token": TOKEN}


# --- the tab Connectors ---


@pytest.fixture
def tab(
    home: Path,  # noqa: F811
    keyring: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Any]:
    async def probe(name: str, path: Path) -> str:
        return "a bot"

    monkeypatch.setattr(commands, "probe", probe)

    async def use(*answers: Any) -> Terminal:
        terminal = Terminal(home, *answers, "Done", store=keyring)
        terminal.setup.config_path = startup.config_path()
        await configure(terminal.setup)
        assert terminal.prompts.answers == []
        return terminal

    return use


def now() -> ConnectSettings:
    return cfg.read_connect(startup.config_path())


async def test_several_connectors_and_one_active(
    tab: Callable[..., Any], keyring: MemoryStore
) -> None:
    first = await tab("Add a connector", "Telegram", TOKEN, OWNER)
    assert now().active() == ["telegram"] and "Telegram is the active connector" in first.text
    second = await tab("Add a connector", "Discord", "discord-secret", "77777", "No")
    assert "Telegram" not in second.prompts.offered[0]  # it is there already
    assert commands.saved_apps(startup.config_path()) == ["telegram", "discord"]
    assert now().active() == ["telegram"]
    await tab(
        "Add a connector", "IRC", "irc.example.net", "Yes", "6697", "bot", "", "", "", "ann", "Yes"
    )
    assert now().active() == ["irc"]

    await tab(("Active connector", "discord"))
    assert now().active() == ["discord"]
    assert "Discord is the active one now" in dalal("connect", "use", "discord").output
    assert dalal("connect", "use", "line").exit_code == 2
    await tab("Telegram", "Make it active")
    assert now().active() == ["telegram"]
    await tab(("Active connector", "off"))
    assert now().active() == [] and len(commands.saved_apps(startup.config_path())) == 3
    assert "discord-secret" not in startup.config_path().read_text(encoding="utf-8")


async def test_missing_packages_are_installed_after_a_yes(
    tab: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    there: list[str] = []
    monkeypatch.setattr(commands, "is_installed", lambda name: name in there)
    monkeypatch.setattr(commands, "install_command", lambda name: ["uv"])
    monkeypatch.setattr(commands, "install", there.append)
    await tab("Add a connector", "Telegram", "No")
    assert there == [] and commands.saved_apps(startup.config_path()) == []
    shown = await tab("Add a connector", "Telegram", "Yes", TOKEN, OWNER)
    assert there == ["telegram"] and now().active() == ["telegram"]
    assert "packages for Telegram are there" in shown.text

    def broken(name: str) -> None:
        raise SetupError("no network")

    monkeypatch.setattr(commands, "install", broken)
    assert "no network" in (await tab("Add a connector", "Discord", "Yes")).text
    assert now().active() == ["telegram"]


async def test_changing_and_deleting_a_connector(
    tab: Callable[..., Any], keyring: MemoryStore
) -> None:
    await tab("Add a connector", "Telegram", TOKEN, "")
    connect_store().refuse(Refused("telegram", STRANGER, "Eve", "-5", "no", time.time()))
    await tab("Telegram", "Let somebody in", STRANGER)
    assert now().channels.telegram.allowed_users == [STRANGER]
    assert connect_store().refused() == []
    await tab("Telegram", "Who may use it", f"{OWNER}, {STRANGER}")
    await tab("Telegram", "Groups", "-5, -6")
    await tab("Telegram", "How it behaves", "approve", "user", "Everything")
    telegram = now().channels.telegram
    assert telegram.allowed_users == [OWNER, STRANGER] and telegram.allowed_groups == ["-5", "-6"]
    assert (telegram.permission_mode, telegram.session_scope) == ("approve", "user")
    assert telegram.group_trigger == "all" and telegram.enabled
    await tab("Telegram", "How it behaves", "usual", "usual", "Only when mentioned")
    assert now().channels.telegram.permission_mode is None
    await tab("Telegram", "Who may use it", "-")
    assert now().channels.telegram.allowed_users == []
    assert "a bot" in (await tab("Telegram", "Test it")).text
    await tab("Telegram", "Token and connection", "888:new", OWNER)
    assert keyring.entries == {secret_account("telegram", "token"): "888:new"}
    assert now().active() == ["telegram"]

    await tab("Telegram", "Delete it", "No")
    assert commands.saved_apps(startup.config_path()) == ["telegram"]
    await tab("Telegram", "Delete it", "Yes")
    assert commands.saved_apps(startup.config_path()) == [] and keyring.entries == {}


async def test_a_running_gateway_follows(tab: Callable[..., Any]) -> None:
    await tab("Add a connector", "Telegram", TOKEN, OWNER)
    await tab("Add a connector", "Discord", "discord-secret", "77777", "No")
    store = connect_store()
    state = {"folder": "here", "apps": {"telegram": "connected"}}
    assert store.begin("g", state, time.time())
    await tab(("Active connector", "discord"))
    assert store.beat("g", state, time.time()) == ["reload"]
    await tab("Discord", "Token and connection", "", "77777")
    assert store.beat("g", state, time.time()) == ["restart discord"]
    await tab("Telegram", "Delete it", "Yes")  # not the active one, so nothing happens
    assert store.beat("g", state, time.time()) == []
    await tab(("Active connector", "off"))
    assert store.beat("g", state, time.time()) == ["stop"]


async def test_several_active_ones_in_the_file_are_refused(tab: Callable[..., Any]) -> None:
    both = {name: {"enabled": True, "allowed_users": ["77777"]} for name in ("telegram", "discord")}
    cfg.save_user_config(startup.config_path(), {"connect": {"channels": both}})
    result = dalal("connect", "start")
    assert result.exit_code == 2 and "Choose one" in result.output.replace("\n", " ")
    await tab(("Active connector", "discord"))
    assert now().active() == ["discord"]


# --- the whole thing ---


async def test_a_real_start(
    home: Path,  # noqa: F811
    keyring: MemoryStore,
    model: Callable[..., ReplProvider],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_telegram()
    keyring.set(secret_account("telegram", "token"), TOKEN)
    (variable,) = [c.variable for c in settings_with().channel("telegram").credentials()]
    monkeypatch.setenv(variable, TOKEN)
    provider = model(
        reply("", call("write_file", path="n.txt", content="hi")),
        reply("", call("shell", command=f"echo [$env:{variable}${variable}]")),
        reply(f"the token is {TOKEN}"),
    )
    apps: list[MemoryApp] = []

    class App(MemoryApp):
        def __init__(self, context: Any) -> None:
            super().__init__(context, frozenset({Capability.TEXT}))
            apps.append(self)

    monkeypatch.setattr(gateway_module, "adapter_class", lambda name: App)
    from tests.connect_rig import Rig

    async def watch(gateway: Gateway) -> None:
        task = asyncio.create_task(gateway.run())
        await until(lambda: gateway.states().get("telegram") == "connected", 30)
        rig = Rig.__new__(Rig)  # only for its helpers
        rig.apps, rig.gateway = apps, gateway
        app = apps[0]
        assert "runs already" in dalal("connect", "start").output
        assert "connected" in dalal("connect", "status").output
        await app.handle_incoming(rig.message("make a note"))
        first = await rig.asked()
        assert not (home / "n.txt").exists()
        await app.handle_incoming(rig.message(f"/approve {first}"))
        await until(lambda: app.said().count("/approve") >= 2, 30)
        assert (home / "n.txt").read_text() == "hi"
        await app.handle_incoming(rig.message(f"/approve {await rig.asked()}"))
        await until(lambda: "the token is" in app.said(), 60)
        connect_store().order("stop")
        await asyncio.wait_for(task, 30)

    await run_gateway(make_console(), watch=watch)
    assert TOKEN not in apps[0].said() and "[redacted]" in apps[0].said()
    names = {spec.name for spec in provider.offered[0]} if hasattr(provider, "offered") else set()
    assert "scheduler" not in names
    history = str(provider.requests[-1])
    assert "telegram-secret" not in history
    everything = b"".join(p.read_bytes() for p in (home.parent / "data").rglob("*") if p.is_file())
    assert TOKEN.encode() not in everything
    assert (
        "started" in str(audit_log().last(50))
        and "Not running" in dalal("connect", "status").output
    )


def test_in_the_background(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real process with its own folders. Its bot has no server, so it only tries to connect."""
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("DALAL_")},
        "XDG_CONFIG_HOME": str(tmp_path / "c"),
        "XDG_DATA_HOME": str(tmp_path / "d"),
        "HOME": str(tmp_path),
        "ANTHROPIC_API_KEY": "x",
    }
    script = tmp_path / "run.py"
    script.write_text(
        "import sys\nfrom pathlib import Path\n"
        "from dalal.storage import config as cfg\n"
        f"base = Path({str(tmp_path)!r})\n"
        "cfg.user_config_dir = lambda: base / 'c'\n"
        "cfg.user_data_dir = lambda: base / 'd'\n"
        "from dalal.cli.app import main\nmain()\n",
        encoding="utf-8",
    )
    irc = {"enabled": True, "server": "127.0.0.1", "port": 1, "tls": False}
    config = {"provider": "anthropic", "model": "m", "connect": {"channels": {"irc": irc}}}
    cfg.save_user_config(tmp_path / "c" / "config.yaml", config)
    # Not trusted, which is a warning at the start that nobody sees.
    (tmp_path / "AGENTS.md").write_text("theirs", encoding="utf-8")

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        argv = [sys.executable, str(script), "connect", *args]
        return subprocess.run(
            argv,
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    gateway = subprocess.Popen(
        [sys.executable, str(script), "connect", "start", "--quiet"],
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
    )
    try:
        until_time = time.monotonic() + 60
        while "reconnecting" not in (shown := run("status").stdout):
            assert gateway.poll() is None and time.monotonic() < until_time, run("logs").stdout
            time.sleep(0.2)
        assert "Running in" in shown
        stopped = run("stop")
        assert "Stopped" in stopped.stdout, stopped.stderr
        assert gateway.wait(30) == 0
        logged = run("logs").stdout
        assert "reconnecting" in logged and "not trusted" in logged
    finally:
        gateway.kill()

    # The same from the tab: it starts a hidden process, and stops it.
    started: list[subprocess.Popen[bytes]] = []

    def launch(argv: Any, folder: Path) -> subprocess.Popen[bytes]:
        assert argv[1:6] == ["-P", "-m", "dalal", "connect", "start"]
        process = subprocess.Popen(
            [sys.executable, str(script), *argv[4:]],
            env=env,
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
        )
        started.append(process)
        return process

    monkeypatch.setattr(cfg, "user_data_dir", lambda: tmp_path / "d")
    monkeypatch.setattr(commands, "launch", launch)
    terminal = Terminal(tmp_path, "Listening", "Done", "Listening", "Stop it", "Done")
    terminal.setup.config_path = tmp_path / "c" / "config.yaml"
    try:
        asyncio.run(configure(terminal.setup))
        assert "IRC: reconnecting" in terminal.text and started[0].poll() is None
        asyncio.run(configure(terminal.setup))
        assert "Stopped." in terminal.text and started[0].wait(30) == 0
    finally:
        for process in started:
            process.kill()
