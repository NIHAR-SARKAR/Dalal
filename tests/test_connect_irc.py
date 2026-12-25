"""The real IRC library, talking to a small IRC server on this computer."""

from __future__ import annotations

import asyncio
import base64
import ssl
from pathlib import Path
from typing import Any

import pytest

from dalal.connect.adapter import Context
from dalal.connect.channels.irc import IrcAdapter
from dalal.connect.config import ConnectSettings
from dalal.connect.models import ConnectError
from tests.connect_rig import Rig, until
from tests.fakes import call, reply


class IrcServer:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.accounts = {"ann": "ann", "Ann_away": "ann"}
        self.writer: asyncio.StreamWriter | None = None
        self.connections = 0
        self.port = 0

    async def __aenter__(self) -> IrcServer:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()
        if self.writer is not None:
            self.writer.close()

    def say(self, line: str) -> None:
        assert self.writer is not None
        self.writer.write(f"{line}\r\n".encode())

    def write(self, text: str, nick: str = "ann", to: str = "DalalBot") -> None:
        self.say(f":{nick}!u@h PRIVMSG {to} :{text}")

    def sent(self, to: str) -> list[str]:
        start = f"PRIVMSG {to} "
        found = [line.removeprefix(start) for line in self.lines if line.startswith(start)]
        return [text.removeprefix(":") for text in found]

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.connections += 1
        while raw := await reader.readline():
            line = raw.decode().rstrip("\r\n")
            self.lines.append(line)
            word, _, rest = line.partition(" ")
            rest = rest.removeprefix(":")
            if line.startswith("CAP LS"):
                self.say(":srv CAP * LS :sasl")
            elif line.startswith("CAP REQ"):
                self.say(f":srv CAP * ACK :{line.rpartition(':')[2]}")
            elif word == "AUTHENTICATE":
                self.say("AUTHENTICATE +" if rest == "PLAIN" else ":srv 903 DalalBot :Welcome")
            elif line == "CAP END":
                self.say(":srv 001 DalalBot :Hello")
                self.say(":srv 422 DalalBot :No MOTD")
            elif word == "JOIN":
                self.say(f":DalalBot!d@h JOIN {rest}")
                self.say(f":srv 353 DalalBot = {rest} :DalalBot ann eve")
                self.say(f":srv 366 DalalBot {rest} :End")
            elif word == "PING":
                self.say(f":srv PONG srv :{rest}")
            elif word == "WHOIS":
                nick = rest.split()[-1]
                self.say(f":srv 311 DalalBot {nick} u h * :Real")
                if nick in self.accounts:
                    self.say(f":srv 330 DalalBot {nick} {self.accounts[nick]} :is logged in as")
                self.say(f":srv 318 DalalBot {nick} :End")


def settings(server: IrcServer, **more: Any) -> ConnectSettings:
    irc = {
        "enabled": True,
        "server": "127.0.0.1",
        "port": server.port,
        "tls": False,
        "channels": ["#team"],
        "allowed_users": ["ann"],
        **more,
    }
    return ConnectSettings.model_validate({"channels": {"irc": irc}})


def rig_for(tmp_path: Path, server: IrcServer, *script: Any, **more: Any) -> Rig:
    return Rig(
        tmp_path,
        *script,
        settings=settings(server, **more),
        secrets={"password": "hunter-two"},
        build=lambda name, context: IrcAdapter(context),
    )


async def test_people_channels_and_accounts(tmp_path: Path) -> None:
    script = (
        reply("**hi** ann"),
        reply("in the channel"),
        reply("", call("write", path="a")),
        reply("ok"),
    )
    async with IrcServer() as server:
        rig = rig_for(tmp_path, server, *script)
        async with rig.running():
            await until(lambda: "JOIN #team" in server.lines)
            signed = next(
                x for x in server.lines if x.startswith("AUTHENTICATE ") and "PLAIN" not in x
            )
            assert b"hunter-two" in base64.b64decode(signed.split()[1])
            server.say("PING :are-you-there")
            await until(lambda: any(line.startswith("PONG") for line in server.lines))

            server.write("hello")
            await until(lambda: server.sent("ann") == ["hi ann"])
            # Without the account, the nickname is worth nothing.
            server.accounts.pop("ann")
            server.write("let me in")
            server.write("me too", nick="eve")
            server.write("just talking to eve", nick="Ann_away", to="#team")
            server.write("DalalBot: and here?", nick="Ann_away", to="#team")
            await until(lambda: server.sent("#team") == ["in the channel"])
            assert len(rig.provider.requests) == 2
            assert rig.provider.requests[1][-1].text.startswith("and here?")

            server.write("write it", nick="Ann_away")
            await until(lambda: any("!approve" in x for x in server.sent("Ann_away")))
            line = next(x for x in server.sent("Ann_away") if "!approve" in x)
            id = line.split("!approve ")[1][:8]
            server.write(f"!approve {id}", nick="eve")
            server.write(f"!approve {id}", nick="Ann_away")
            await until(lambda: "ok" in server.sent("Ann_away"))
            assert len(rig.tools.calls) == 1
        await until(lambda: any(x.startswith("QUIT") for x in server.lines))


async def test_it_connects_again(tmp_path: Path) -> None:
    async with IrcServer() as server:
        rig = rig_for(tmp_path, server, reply("still here"))
        async with rig.running():
            assert server.writer is not None
            await until(lambda: "JOIN #team" in server.lines)
            server.writer.close()
            await until(lambda: server.connections == 2 and server.lines.count("JOIN #team") == 2)
            await until(lambda: rig.gateway.states()["irc"] == "connected")
            server.write("hello")
            await until(lambda: server.sent("ann") == ["still here"])


async def test_long_answers_are_short_lines_without_new_commands(tmp_path: Path) -> None:
    async with IrcServer() as server:
        rig = rig_for(tmp_path, server, reply("é" * 500 + "\r\nQUIT :gone"), trust_nicknames=True)
        async with rig.running():
            await until(lambda: "JOIN #team" in server.lines)
            server.write("hello", nick="ann")
            await until(lambda: "QUIT :gone" in server.sent("ann"))
            assert all(len(line.encode()) < 440 for line in server.lines)
            assert "".join(server.sent("ann")).count("é") == 500
            assert "QUIT :gone" not in server.lines


async def test_a_server_that_is_not_there() -> None:
    async with IrcServer() as server:
        config = settings(server).channel("irc")

    async def ignore(message: object) -> None:
        return

    with pytest.raises(ConnectError):
        await IrcAdapter(Context(config, {}, ignore)).connect()


async def test_certificates_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[Any] = []

    async def connect(*args: Any, ssl: Any, **options: Any) -> None:
        given.append(ssl)
        raise ConnectionRefusedError

    monkeypatch.setattr(asyncio, "open_connection", connect)
    config = ConnectSettings.model_validate({"channels": {"irc": {"server": "irc.example.net"}}})

    async def ignore(message: object) -> None:
        return

    with pytest.raises(ConnectError):
        await IrcAdapter(Context(config.channel("irc"), {}, ignore)).connect()
    assert given[0].verify_mode is ssl.CERT_REQUIRED and given[0].check_hostname
