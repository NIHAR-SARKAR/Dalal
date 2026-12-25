"""The real Telegram library, talking to a small Bot API on this computer."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest

from dalal.connect.adapter import Context
from dalal.connect.channels.telegram import TelegramAdapter
from dalal.connect.models import SetupError
from dalal.connect.webhooks import Answer, Call, Webhooks
from tests.connect_rig import OWNER, Rig, settings_with, until
from tests.fakes import call, reply

TOKEN = "123456:test-token"
BOT = {"id": 99, "is_bot": True, "first_name": "Dalal", "username": "dalal_bot"}


class BotApi(dict[str, Any]):
    """Answers every path. Holds what was asked, and what the bot gets next."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self.refuse: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        self.number = 0

    def get(self, path: str, default: Any = None) -> Any:
        async def answer(call: Call) -> Answer:
            return await self.answer(path, call)

        return answer

    async def answer(self, path: str, call: Call) -> Answer:
        if path.startswith("/file/"):
            return Answer(200, "file content")
        if f"/bot{TOKEN}/" not in path:
            return Answer(401, json.dumps({"ok": False, "error_code": 401, "description": "no"}))
        method = path.rpartition("/")[2]
        form = {k: v[0] for k, v in parse_qs(call.body.decode("utf-8", "replace")).items()}
        if method == "getUpdates":
            offset = int(form.get("offset", 0))
            found = [u for u in self.updates if u["update_id"] >= offset]
            if not found:
                await asyncio.sleep(0.02)
            return self._ok(found)
        self.asked.append((method, form))
        if self.refuse.get(method):
            status, data = self.refuse[method].pop(0)
            return Answer(status, json.dumps({"ok": False, "error_code": status, **data}))
        if method == "getMe":
            return self._ok(BOT)
        if method == "getFile":
            given = {"file_id": "f", "file_unique_id": "u", "file_size": 12, "file_path": "d/a.txt"}
            return self._ok(given)
        if method in ("sendMessage", "editMessageText", "sendDocument"):
            self.number += 1
            chat = {"id": 1, "type": "private"}
            return self._ok({"message_id": self.number, "date": int(time.time()), "chat": chat})
        return self._ok(True)

    @staticmethod
    def _ok(result: Any) -> Answer:
        return Answer(200, json.dumps({"ok": True, "result": result}))

    def put(self, kind: str, **fields: Any) -> None:
        self.updates.append({"update_id": len(self.updates) + 1, kind: fields})

    def write(self, text: str = "", chat: int = int(OWNER), **fields: Any) -> None:
        kind = "private" if chat > 0 else "supergroup"
        self.put(
            "message",
            **{
                "message_id": 500 + len(self.updates),
                "date": int(time.time()),
                "chat": {"id": chat, "type": kind},
                "from": {"id": int(OWNER), "is_bot": False, "first_name": "Ann"},
                **({"text": text} if text else {}),
                **fields,
            },
        )

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [form for name, form in self.asked if name == method]


class Local(TelegramAdapter):
    edit_seconds = 0.0


async def api(monkeypatch: pytest.MonkeyPatch) -> tuple[BotApi, Webhooks]:
    bot = BotApi()
    server = Webhooks("127.0.0.1", 0, bot)
    await server.start()
    monkeypatch.setattr(Local, "api", f"http://127.0.0.1:{server.port}")
    return bot, server


async def test_messages_buttons_and_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, server = await api(monkeypatch)
    script = reply("a **bold** answer"), reply("", call("write", path="a")), reply("written")
    rig = Rig(
        tmp_path,
        *(*script, reply("", call("send_file", path="out.txt")), reply("there"), reply("grouped")),
        settings=settings_with(allowed_groups=["-7"]),
        secrets={"token": TOKEN},
        build=lambda name, context: Local(context),
    )
    try:
        async with rig.running():
            bot.write("hello")
            await until(lambda: bot.sent())
            first = bot.sent()[0]
            assert first["text"] == "a <b>bold</b> answer" and first["parse_mode"] == "HTML"
            assert first["chat_id"] == OWNER
            assert len(bot.sent("setMyCommands")) == 1 and bot.sent("sendChatAction")

            bot.write("write it")
            await until(lambda: any("reply_markup" in m for m in bot.sent()))
            asked = next(m for m in bot.sent() if "reply_markup" in m)
            (row,) = json.loads(asked["reply_markup"])["inline_keyboard"]
            assert "parse_mode" not in asked and [b["text"] for b in row]
            pressed = {
                "id": "cb1",
                "chat_instance": "x",
                "from": {"id": 6666, "is_bot": False, "first_name": "Eve"},
                "message": {
                    "message_id": 9,
                    "date": int(time.time()),
                    "chat": {"id": int(OWNER), "type": "private"},
                },
                "data": row[0]["callback_data"],
            }
            bot.put("callback_query", **pressed)  # somebody else presses first
            await until(lambda: "refused" in rig.events())
            assert rig.tools.calls == []
            pressed["id"] = "cb2"
            pressed["from"] = {"id": int(OWNER), "is_bot": False, "first_name": "Ann"}
            bot.put("callback_query", **pressed)
            await until(lambda: any(m["text"] == "written" for m in bot.sent()))
            assert rig.tools.calls == [("write", {"path": "a"})]

            (rig.folder / "out.txt").write_text("x")
            document = {"file_id": "f", "file_unique_id": "u", "file_name": "a.txt"}
            bot.write(caption="read this", document={**document, "mime_type": "text/plain"})
            await until(lambda: any(m["text"] == "there" for m in bot.sent()))
            assert "file content" in rig.provider.requests[3][-1].text
            assert len(bot.sent("sendDocument")) == 1

            count = len(rig.provider.requests)
            bot.write("just chatting", chat=-7)
            entity = {"type": "mention", "offset": 0, "length": 10}
            bot.write("@dalal_bot you", chat=-7, entities=[entity])
            await until(lambda: any(m["text"] == "grouped" for m in bot.sent()))
            assert len(rig.provider.requests) == count + 1
            assert rig.provider.requests[-1][-1].text.startswith("you")
    finally:
        await server.stop()


async def test_refusals_of_telegram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bot, server = await api(monkeypatch)
    rig = Rig(
        *(tmp_path, reply("<b> **x**")),
        secrets={"token": TOKEN},
        build=lambda name, context: Local(context),
    )
    slow = {"description": "Too Many Requests", "parameters": {"retry_after": 0}}
    parse = {"description": "Bad Request: can't parse entities"}
    bot.refuse["sendMessage"] = [(429, slow), (400, parse)]
    try:
        async with rig.running():
            bot.write("hello")
            await until(lambda: len(bot.sent()) == 3)
            assert bot.sent()[-1]["text"] == "<b> **x**" and "parse_mode" not in bot.sent()[-1]
    finally:
        await server.stop()


async def test_a_wrong_token_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    _, server = await api(monkeypatch)

    async def ignore(message: object) -> None:
        return

    context = Context(settings_with().channel("telegram"), {"token": "1:other"}, ignore)
    try:
        with pytest.raises(SetupError, match="BotFather") as caught:
            await Local(context).probe()
        assert "1:other" not in str(caught.value)
        context.secrets = {"token": TOKEN}
        assert await Local(context).probe() == "@dalal_bot"
    finally:
        await server.stop()
