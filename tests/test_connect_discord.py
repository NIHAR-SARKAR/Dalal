"""The real Discord library, talking to a small REST and gateway server on this computer."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import discord
import pytest
import yarl
from aiohttp import web

from dalal.connect.adapter import Context
from dalal.connect.channels.discord import DiscordAdapter
from dalal.connect.config import ConnectSettings
from dalal.connect.models import SetupError
from tests.connect_rig import Rig, until
from tests.fakes import call, reply

BOT, ANN, EVE, GUILD, CHANNEL, DIRECT = "900001", "900002", "900003", "900010", "900011", "900012"


class DiscordServer:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self.socket: web.WebSocketResponse | None = None
        self.identified: dict[str, Any] = {}
        self._ids = itertools.count(discord.utils.time_snowflake(datetime.now(UTC)))
        self._seq = itertools.count(1)

    async def start(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = web.Application()
        app.router.add_get("/ws", self._talk)
        app.router.add_get("/cdn/l.txt", self._file)
        app.router.add_route("*", "/api/{path:.*}", self._rest)
        self._runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = self._runner.addresses[0][1]
        monkeypatch.setattr(discord.http.Route, "BASE", f"http://127.0.0.1:{self.port}/api")
        monkeypatch.setattr(
            *(discord.gateway.DiscordWebSocket, "DEFAULT_GATEWAY"),
            yarl.URL(f"ws://127.0.0.1:{self.port}/ws"),
        )

    async def stop(self) -> None:
        await self._runner.cleanup()

    async def _file(self, request: web.Request) -> web.Response:
        return web.Response(text="seven plums")

    async def _rest(self, request: web.Request) -> web.Response:
        path, body = request.match_info["path"], None
        if request.content_type == "application/json":
            body = await request.json()
        elif request.can_read_body:
            body = await request.read()
        if request.headers.get("Authorization") == "Bot wrong":
            return _json({"message": "401: Unauthorized"}, status=401)
        self.asked.append((request.method, path, body))
        if path == "users/@me":
            return _json(self.user(BOT, "dalal", bot=True))
        if path == "oauth2/applications/@me":
            return _json(
                {
                    "id": BOT,
                    "name": "d",
                    "icon": None,
                    "owner": self.user(ANN, "x"),
                    "description": "",
                    "verify_key": "",
                    "flags": 0,
                }
                | {"bot_public": False, "bot_require_code_grant": False, "summary": ""}
            )
        if path.endswith("/commands"):
            commands = [
                {**c, "id": str(next(self._ids)), "application_id": BOT, "version": "1"}
                for c in body or []
            ]
            return _json(commands)
        if request.method == "POST" and path.endswith("/messages"):
            content = body if isinstance(body, dict) else {}
            return _json(self.message(content.get("content") or "", BOT))
        if path.endswith("/callback"):
            return _json({"interaction": {"id": path.split("/")[1], "type": 3}})
        if request.method == "PATCH":
            return _json(self.message("", BOT))
        return web.Response(status=204)

    async def _talk(self, request: web.Request) -> web.WebSocketResponse:
        self.socket = socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"op": 10, "d": {"heartbeat_interval": 40000}})
        async for frame in socket:
            data = json.loads(frame.data)
            if data["op"] == 2:
                self.identified = data["d"]
                guild = {"id": GUILD, "unavailable": True}
                ready = {
                    "v": 10,
                    "user": self.user(BOT, "dalal", bot=True),
                    "guilds": [guild],
                    "session_id": "s",
                    "resume_gateway_url": f"ws://127.0.0.1:{self.port}/ws",
                    "application": {"id": BOT, "flags": 0},
                }
                await self.push("READY", ready)
                channel = {"id": CHANNEL, "type": 0, "name": "team", "position": 0}
                await self.push(
                    "GUILD_CREATE",
                    {"id": GUILD, "name": "g", "owner_id": ANN, "member_count": 2}
                    | {"channels": [{**channel, "permission_overwrites": []}]}
                    | {"roles": [], "emojis": [], "members": [], "threads": [], "stickers": []},
                )
            elif data["op"] == 1:
                await socket.send_json({"op": 11})
        return socket

    async def push(self, kind: str, data: dict[str, Any]) -> None:
        assert self.socket is not None
        await self.socket.send_json({"op": 0, "t": kind, "s": next(self._seq), "d": data})

    @staticmethod
    def user(id: str, name: str, *, bot: bool = False) -> dict[str, Any]:
        return {"id": id, "username": name, "discriminator": "0", "avatar": None, "bot": bot}

    def message(self, text: str, author: str, channel: str = DIRECT, **more: Any) -> dict[str, Any]:
        return {
            "id": str(next(self._ids)),
            "channel_id": channel,
            "author": self.user(author, "someone", bot=author == BOT),
            "content": text,
            "timestamp": datetime.now(UTC).isoformat(),
            "edited_timestamp": None,
            **{"tts": False, "mention_everyone": False, "pinned": False, "type": 0},
            **{"mentions": [], "mention_roles": [], "attachments": [], "embeds": []},
            **more,
        }

    async def write(self, text: str, author: str = ANN, **more: Any) -> None:
        await self.push("MESSAGE_CREATE", self.message(text, author, **more))

    async def press(self, data: str, user: str) -> None:
        await self.push("INTERACTION_CREATE", self._interaction(3, user, {"custom_id": data}))

    async def slash(self, name: str, user: str) -> None:
        data = {"id": "5", "name": name, "type": 1, "options": []}
        await self.push("INTERACTION_CREATE", self._interaction(2, user, data))

    def _interaction(self, kind: int, user: str, data: dict[str, Any]) -> dict[str, Any]:
        found = {
            "id": str(next(self._ids)),
            "application_id": BOT,
            "type": kind,
            "token": "t",
            "version": 1,
            "channel_id": DIRECT,
            "channel": {"id": DIRECT, "type": 1, "recipients": [self.user(user, "x")]},
            "user": self.user(user, "x"),
            "data": {"component_type": 2, **data} if kind == 3 else data,
            "entitlements": [],
            "attachment_size_limit": 10_000_000,
            "authorizing_integration_owners": {},
        }
        if kind == 3:
            found["message"] = self.message("", BOT)
        return found

    def sent(self, channel: str = DIRECT) -> list[dict[str, Any]]:
        path = f"channels/{channel}/messages"
        return [b for m, p, b in self.asked if m == "POST" and p == path and isinstance(b, dict)]


def _json(data: Any, status: int = 200) -> web.Response:
    body = json.dumps(data).encode()  # the library knows only this exact type
    headers = {"Content-Type": "application/json"}
    return web.Response(body=body, status=status, headers=headers)


def settings(**more: Any) -> ConnectSettings:
    channel = {"enabled": True, "allowed_users": [ANN], "allowed_guilds": [GUILD], **more}
    return ConnectSettings.model_validate({"channels": {"discord": channel}})


async def test_discord(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = DiscordServer()
    await server.start(monkeypatch)
    script = (
        *(reply("hi **ann**"), reply("", call("write", path="a")), reply("written")),
        *(reply("plums"), reply("in the guild")),
    )
    rig = Rig(
        *(tmp_path, *script),
        settings=settings(),
        secrets={"token": "good"},
        build=lambda name, context: DiscordAdapter(context),
    )
    try:
        async with rig.running():
            assert not server.identified["intents"] & discord.Intents(message_content=True).value
            (commands,) = [b for m, p, b in server.asked if p.endswith("/commands")]
            assert {c["name"] for c in commands} >= {"help", "status", "cancel", "approve"}

            await server.write("hello")
            await until(lambda: server.sent())
            assert server.sent()[0]["content"] == "hi **ann**"
            assert server.sent()[0]["allowed_mentions"]["parse"] == []

            await server.write("write it")
            await until(lambda: any(b.get("components") for b in server.sent()))
            asked = next(b for b in server.sent() if b.get("components"))
            assert "/approve" in json.dumps(asked["embeds"])
            button = asked["components"][0]["components"][0]["custom_id"]
            await server.press(button, EVE)
            await until(lambda: "refused" in rig.events())
            assert rig.tools.calls == []
            await server.press(button, ANN)
            await until(lambda: any(b["content"] == "written" for b in server.sent()))
            assert len(rig.tools.calls) == 1

            file = {"id": "1", "filename": "l.txt", "size": 11, "content_type": "text/plain"}
            url = f"http://127.0.0.1:{server.port}/cdn/l.txt"
            await server.write("what?", attachments=[{**file, "url": url, "proxy_url": url}])
            await until(lambda: any(b["content"] == "plums" for b in server.sent()))
            assert "seven plums" in rig.provider.requests[-1][-1].text

            await server.slash("status", ANN)
            await until(lambda: any("Now: " in str(b["content"]) for b in server.sent()))

            there: dict[str, Any] = {"channel": CHANNEL, "guild_id": GUILD}
            await server.write("chatter", **there)
            await server.write(
                f"<@{BOT}> you", mentions=[server.user(BOT, "dalal", bot=True)], **there
            )
            await until(lambda: server.sent(CHANNEL))
            assert server.sent(CHANNEL)[0]["content"] == "in the guild"
            assert rig.provider.requests[-1][-1].text.startswith("you")
    finally:
        await server.stop()


async def test_a_wrong_token(monkeypatch: pytest.MonkeyPatch) -> None:
    server = DiscordServer()
    await server.start(monkeypatch)

    async def ignore(message: object) -> None:
        return

    context = Context(settings().channel("discord"), {"token": "wrong"}, ignore)
    try:
        with pytest.raises(SetupError, match="token"):
            await DiscordAdapter(context).probe()
        context.secrets = {"token": "good"}
        assert (await DiscordAdapter(context).probe()).startswith("dalal")
    finally:
        await server.stop()
