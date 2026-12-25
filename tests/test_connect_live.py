"""Every chat app as people use it: `dalal connect start --background` is a process of its own.

The service is a stand-in on this computer. No model is needed for what is asked here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

import httpx2
import pytest

from dalal.cli import startup
from dalal.cli.commands.connect_app import connect_app
from dalal.cli.commands.settings import configure
from dalal.cli.theme import DARK
from dalal.connect.audit import AuditLog
from dalal.connect.channels.whatsapp import signature
from dalal.connect.config import LABELS, NAMES
from dalal.connect.store import ConnectStore
from dalal.connect.webhooks import Answer, Call, Webhooks
from dalal.storage import config as cfg
from tests import test_connect_discord as discord_tests
from tests import test_connect_irc as irc_tests
from tests import test_connect_telegram as telegram_tests
from tests import test_connect_webhooks as web_tests
from tests.connect_rig import OWNER, until
from tests.test_cli_app import home  # noqa: F401  (fixture)
from tests.test_configure import Rig as Terminal
from tests.test_storage import MemoryStore

PYTHON = sys.executable


@dataclass
class Service:
    """One stand-in: how to reach it, how somebody writes, and what the bot answered."""

    settings: dict[str, Any]
    env: dict[str, str]
    patch: str
    """What the process has to change to talk to this one instead of the real one."""
    owner: Callable[[str], Awaitable[object]]
    stranger: Callable[[str], Awaitable[object]]
    said: Callable[[], str]


class AnyPath(dict[str, Any]):
    """The REST API of WhatsApp or LINE. Says yes to everything."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def get(self, path: str, default: Any = None) -> Any:
        async def answer(call: Call) -> Answer:
            self.asked.append(call.body.decode())
            return Answer(200, json.dumps({"userId": "Ubot", "messages": [{"id": "wamid.x"}]}))

        return answer


def free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return int(found.getsockname()[1])


async def telegram(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Service]:
    bot, server = await telegram_tests.api(monkeypatch)
    url = f"http://127.0.0.1:{server.port}"

    async def stranger(text: str) -> None:
        user = {"id": 6666, "is_bot": False, "first_name": "Eve"}
        bot.write(text, chat=6666, **{"from": user})

    async def owner(text: str) -> None:
        entity = {"type": "bot_command", "offset": 0, "length": len(text)}
        bot.write(text, entities=[entity])

    yield Service(
        {"allowed_users": [OWNER]},
        {"DALAL_TELEGRAM_TOKEN": telegram_tests.TOKEN},
        f"import dalal.connect.channels.telegram as t\nt.TelegramAdapter.api = {url!r}\n",
        *(owner, stranger, lambda: "\n".join(m["text"] for m in bot.sent())),
    )
    await server.stop()


async def discord(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Service]:
    server = discord_tests.DiscordServer()
    await server.start(monkeypatch)
    at = f"127.0.0.1:{server.port}"
    yield Service(
        {"allowed_users": [discord_tests.ANN]},
        {"DALAL_DISCORD_TOKEN": "good"},
        f"import discord, yarl\ndiscord.http.Route.BASE = 'http://{at}/api'\n"
        f"discord.gateway.DiscordWebSocket.DEFAULT_GATEWAY = yarl.URL('ws://{at}/ws')\n",
        server.write,
        lambda text: server.write(text, discord_tests.EVE),
        lambda: "\n".join(str(m["content"]) for m in server.sent()),
    )
    await server.stop()


async def irc(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Service]:
    async with irc_tests.IrcServer() as server:
        server.accounts["eve"] = "eve"

        async def owner(text: str) -> None:
            server.write(text.replace("/", "!"))

        async def stranger(text: str) -> None:
            server.write(text, nick="eve")

        yield Service(
            irc_tests.settings(server).channels.irc.model_dump(),
            {"DALAL_IRC_PASSWORD": "hunter-two"},
            "",
            *(owner, stranger, lambda: "\n".join(server.sent("ann") + server.sent("eve"))),
        )


async def _web(name: str, names: str, env: dict[str, str]) -> AsyncIterator[Service]:
    api, port = AnyPath(), free_port()
    server = Webhooks("127.0.0.1", 0, api)
    await server.start()

    async def write(user: str, text: str) -> None:
        write.count += 1  # type: ignore[attr-defined]
        id = f"wamid.{write.count}"  # type: ignore[attr-defined]
        if name == "whatsapp":
            body = web_tests.wa_text(id, text, user)
            headers = {"X-Hub-Signature-256": signature("app-secret", body)}
        else:
            event = web_tests.line_event(id, user, message=web_tests.text(text))
            body = json.dumps({"destination": "Ubot", "events": [event]}).encode()
            headers = {"X-Line-Signature": web_tests.line_signature(body)}
        async with httpx2.AsyncClient() as client:
            url = f"http://127.0.0.1:{port}/webhooks/{name}"
            assert (await client.post(url, content=body, headers=headers)).status_code == 200

    write.count = 0  # type: ignore[attr-defined]
    ann, eve = web_tests.ANN, "49000000"
    if name == "line":
        ann, eve = web_tests.ANN_LINE, "U" + "c" * 32
    patch = f"import dalal.connect.channels.{name} as m\n"
    patch += "".join(f"m.{n} = 'http://127.0.0.1:{server.port}'\n" for n in names.split())
    yield Service(
        {"allowed_users": [ann], "port": port},
        env,
        patch,
        *(lambda text: write(ann, text), lambda text: write(eve, text)),
        lambda: "\n".join(api.asked),
    )
    await server.stop()


def whatsapp(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Service]:
    names = {"TOKEN": "access_token", "PHONE_ID": "phone_number_id", "APP_SECRET": "app_secret"}
    names["VERIFY_TOKEN"] = "verify_token"
    env = {f"DALAL_WHATSAPP_{k}": web_tests.CLOUD[v] for k, v in names.items()}
    return _web("whatsapp", "GRAPH", env)


def line(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Service]:
    env = {
        "DALAL_LINE_ACCESS_TOKEN": web_tests.LINE["channel_access_token"],
        "DALAL_LINE_CHANNEL_SECRET": web_tests.LINE["channel_secret"],
    }
    return _web("line", "API DATA", env)


SERVICES = {
    "telegram": telegram,
    "discord": discord,
    "whatsapp": whatsapp,
    "line": line,
    "irc": irc,
}


@pytest.fixture(params=NAMES)
async def app(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[str, Service]]:
    async with contextlib.asynccontextmanager(SERVICES[request.param])(monkeypatch) as service:
        yield request.param, service


async def test_in_its_own_process(app: tuple[str, Service], tmp_path: Path) -> None:
    name, service = app
    channel = {**service.settings, "enabled": True}
    connect: dict[str, Any] = {"channels": {name: channel}}
    if name in ("whatsapp", "line"):
        connect["webhook"] = {"port": channel.pop("port")}
    config = {"provider": "anthropic", "model": "m", "connect": connect}
    cfg.save_user_config(tmp_path / "c" / "config.yaml", config)
    (tmp_path / "AGENTS.md").write_text("theirs", encoding="utf-8")  # makes it warn
    script = tmp_path / "run.py"
    script.write_text(
        "from pathlib import Path\nfrom dalal.storage import config as cfg\n"
        f"base = Path({str(tmp_path)!r})\n"
        "cfg.user_config_dir = lambda: base / 'c'\ncfg.user_data_dir = lambda: base / 'd'\n"
        f"{service.patch}from dalal.cli.app import main\nmain()\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("DALAL_")}
    env |= {"ANTHROPIC_API_KEY": "x", **service.env}
    store = ConnectStore(tmp_path / "d" / "connect.db")
    log = AuditLog(tmp_path / "d" / "connect.log", str)
    with (tmp_path / "out").open("wb") as out:
        process = await asyncio.create_subprocess_exec(
            *(PYTHON, str(script), "connect", "start", "--quiet"),
            env=env,
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
        )

    def connected() -> bool:
        assert process.returncode is None, log.last(5)
        found = store.running()
        return found is not None and found.state["apps"].get(name) == "connected"

    try:
        await until(connected, 60)
        await service.stranger("let me in")
        await until(lambda: "only talk to people" in service.said(), 20)
        await service.owner("/status")
        await until(lambda: "Now: " in service.said(), 20)
        await service.owner("/scheduler")
        await until(lambda: "You have no tasks" in service.said(), 20)
        await service.owner("/tools")
        await until(lambda: "scheduler - acts" in service.said(), 20)
        assert "remember - acts" in service.said() and "research - acts" in service.said()
        store.order("stop")
        assert await asyncio.wait_for(process.wait(), 40) == 0
    except TimeoutError:
        pytest.fail(f"{name}: {store.running()} {log.last(20)} said {service.said()}")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    events = [e["event"] for e in log.last(50)]
    assert "warning" in events and not {"failed", "problem", "could not start"} & set(events)
    # Nothing may appear in a terminal, or be complained about at the end.
    assert (tmp_path / "out").read_text(encoding="utf-8", errors="replace") == ""


async def test_adding_it_in_the_settings(
    app: tuple[str, Service],
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All questions of the tab, and a real sign-in at the end."""
    name, service = app
    for line in service.patch.splitlines():
        if " = " in line and name != "discord":  # that one is patched here already
            target, _, value = line.partition(" = ")
            module = import_module(f"dalal.connect.channels.{name}")
            owner = module.TelegramAdapter if name == "telegram" else module
            monkeypatch.setattr(owner, target.rpartition(".")[2], value.strip("'"))
    user = service.settings["allowed_users"][0]
    secrets = list(service.env.values())
    port = str(service.settings.get("port", ""))
    answers = {
        "whatsapp": ("WhatsApp Business Cloud API", *secrets, user),
        "irc": ("127.0.0.1", "No", port, "DalalBot", "#team", *secrets, "", user),
    }.get(name, (*secrets, user))
    store = MemoryStore()  # one for the questions and the sign-in, as the real keyring is
    monkeypatch.setattr(startup, "KeyringStore", lambda: store)
    answers = ("Add a connector", LABELS[name], *answers, LABELS[name], "Test it", "Done")
    terminal = Terminal(home, *answers, store=store)
    terminal.setup.config_path = startup.config_path()
    await configure(terminal.setup)
    assert terminal.prompts.answers == []
    assert terminal.text.count("The test worked") == 2 and "failed" not in terminal.text
    assert cfg.read_connect(startup.config_path()).active() == [name]
    text = startup.config_path().read_text(encoding="utf-8")
    assert not any(secret in text for secret in secrets)


def test_every_colour_has_a_name() -> None:
    known = set(DARK.rich().styles)
    folder = Path(__file__).parents[1] / "src" / "dalal" / "cli"
    for file in (folder / "connecting.py", *folder.glob("commands/connect*.py")):
        text = file.read_text(encoding="utf-8")
        for style in re.findall(r'style="(\w+)"|, "(primary|muted|warning|error|\w+ing)"\)', text):
            assert (style[0] or style[1]) in known, f"{file.name}: {style}"
    assert connect_app.registered_commands
