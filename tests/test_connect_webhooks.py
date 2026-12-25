"""WhatsApp and LINE: signed calls to the real web server, and a stand-in for their APIs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.channels.line import LineAdapter
from dalal.connect.channels.whatsapp import WhatsAppAdapter, signature
from dalal.connect.config import ConnectSettings
from dalal.connect.models import DeliveryError, OutboundMessage, SetupError, UnsupportedError
from dalal.connect.webhooks import MAX_BODY
from tests.connect_rig import Rig, until
from tests.fakes import call, reply

PHONE, ANN = "555000", "49170123456"
ANN_LINE, GROUP = "U" + "a" * 32, "C" + "b" * 32
CLOUD = {
    "access_token": "wa-token",
    "phone_number_id": PHONE,
    "app_secret": "app-secret",
    "verify_token": "verify-me",
}
LINE = {"channel_access_token": "line-token", "channel_secret": "line-secret"}


class Api:
    """What the servers of the platform would answer."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self.headers: list[httpx2.Headers] = []
        self.refuse: list[tuple[str, int, dict[str, Any]]] = []

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.answer))

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        try:
            body = json.loads(request.content or b"null")
        except ValueError:
            body = request.content
        path = request.url.path
        self.asked.append((request.method, path, body))
        self.headers.append(request.headers)
        for number, (part, status, data) in enumerate(self.refuse):
            if part in path:
                del self.refuse[number]
                return httpx2.Response(status, json=data)
        if path.endswith("/info"):
            return httpx2.Response(200, json={"userId": "Ubot", "displayName": "Dalal"})
        if path.endswith("/MEDIA1"):
            return httpx2.Response(200, json={"url": "https://lookaside.fbsbx.com/file"})
        if path.endswith("/EVIL"):
            return httpx2.Response(200, json={"url": "https://example.com/file"})
        if path in ("/file", "/v2/bot/message/77/content", "/media/m1"):
            return httpx2.Response(200, content=b"six pears")
        return httpx2.Response(
            200, json={"messages": [{"id": "wamid.out"}], "id": "m9", "account": "mine"}
        )

    def bodies(self, part: str) -> list[Any]:
        return [body for _, path, body in self.asked if part in path and body is not None]


def settings(name: str, **channel: Any) -> ConnectSettings:
    given = {"webhook": {"port": 0}, "channels": {name: {"enabled": True, **channel}}}
    return ConnectSettings.model_validate(given)


def rig_for(
    tmp_path: Path, api: Api, config: ConnectSettings, secrets: dict[str, str], *script: Any
) -> Rig:
    def build(name: str, context: Context) -> BaseChannelAdapter:
        context.client = api.client
        return LineAdapter(context) if name == "line" else WhatsAppAdapter(context)

    return Rig(tmp_path, *script, settings=config, secrets=secrets, build=build)


async def post(rig: Rig, path: str, body: bytes, headers: dict[str, str]) -> int:
    async with httpx2.AsyncClient() as client:
        url = f"http://127.0.0.1:{rig.gateway.web.port}{path}"
        return (await client.post(url, content=body, headers=headers)).status_code


# --- WhatsApp Cloud API ---


def wa(id: str, sender: str = ANN, **content: Any) -> bytes:
    message = {"id": id, "from": sender, "timestamp": str(int(time.time())), **content}
    value = {
        "metadata": {"phone_number_id": PHONE},
        "contacts": [{"wa_id": sender, "profile": {"name": "Ann"}}],
        "messages": [message],
    }
    return json.dumps({"entry": [{"changes": [{"value": value}]}]}).encode()


def wa_text(id: str, text: str, sender: str = ANN) -> bytes:
    return wa(id, sender, type="text", text={"body": text})


async def send_wa(rig: Rig, body: bytes, secret: str = "app-secret") -> int:
    headers = {"X-Hub-Signature-256": signature(secret, body)}
    return await post(rig, "/webhooks/whatsapp", body, headers)


async def test_whatsapp_cloud(tmp_path: Path) -> None:
    api = Api()
    config = settings("whatsapp", allowed_users=[ANN])
    script = reply("**hi**"), reply("", call("write", path="a")), reply("done"), reply("pears")
    rig = rig_for(tmp_path, api, config, CLOUD, *script)
    async with rig.running():
        url = f"http://127.0.0.1:{rig.gateway.web.port}/webhooks/whatsapp"
        ask = {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"}
        async with httpx2.AsyncClient() as client:
            good = await client.get(url, params=ask)
            bad = await client.get(url, params={**ask, "hub.verify_token": "guess"})
        assert (good.status_code, good.text, bad.status_code) == (200, "42", 403)

        body = wa_text("wamid.1", "hello")
        assert await send_wa(rig, body, "wrong") == 403
        assert await post(rig, "/webhooks/whatsapp", body, {}) == 403
        assert await post(rig, "/webhooks/other", body, {}) == 404
        assert await post(rig, "/webhooks/whatsapp", b"x" * (MAX_BODY + 1), {}) == 413
        assert rig.provider.requests == []

        assert [await send_wa(rig, body) for _ in range(3)] == [200, 200, 200]
        await until(lambda: any("text" in b for b in api.bodies("/messages")))
        await rig.settle()
        answers = [b for b in api.bodies("/messages") if b.get("type") == "text"]
        assert len(answers) == 1 and answers[0]["text"]["body"] == "*hi*"
        assert answers[0]["to"] == ANN and answers[0]["context"] == {"message_id": "wamid.1"}
        assert any("typing_indicator" in b for b in api.bodies("/messages"))

        await send_wa(rig, wa_text("wamid.2", "write it"))
        await until(lambda: any(b.get("type") == "interactive" for b in api.bodies("/messages")))
        asked = next(b for b in api.bodies("/messages") if b.get("type") == "interactive")
        button = asked["interactive"]["action"]["buttons"][0]["reply"]["id"]
        pressed = {"type": "button_reply", "button_reply": {"id": button, "title": "Yes"}}
        await send_wa(rig, wa("wamid.3", "49000000", type="interactive", interactive=pressed))
        assert rig.tools.calls == []
        await send_wa(rig, wa("wamid.4", type="interactive", interactive=pressed))
        await rig.settle()
        assert len(rig.tools.calls) == 1

        document = {"id": "MEDIA1", "mime_type": "text/plain", "filename": "l.txt"}
        await send_wa(rig, wa("wamid.5", type="document", document=document))
        await rig.settle()
        assert "six pears" in rig.provider.requests[-1][-1].text

        assert await send_wa(rig, b'{"entry": [{"changes": 5}]}') == 200
        assert "problem" in rig.events()


async def adapter_for(
    name: str, api: Api, secrets: dict[str, str], **channel: Any
) -> BaseChannelAdapter:
    async def ignore(message: object) -> None:
        return

    config = settings(name, **channel).channel(name)
    kind = LineAdapter if name == "line" else WhatsAppAdapter
    return kind(Context(config, secrets, ignore, client=api.client))


async def test_whatsapp_refusals(tmp_path: Path) -> None:
    api = Api()
    app = await adapter_for("whatsapp", api, CLOUD, template="hello")
    api.refuse = [("/messages", 400, {"error": {"code": 131047, "message": "window"}})]
    with pytest.raises(DeliveryError, match="24 hours"):
        await app.send_message(OutboundMessage(chat_id=ANN, text="late"))
    assert api.bodies("/messages")[-1]["template"]["name"] == "hello"
    api.refuse = [("/messages", 429, {"error": {"code": 130429, "message": "slow"}})]
    with pytest.raises(DeliveryError) as caught:
        await app.send_message(OutboundMessage(chat_id=ANN, text="x"))
    assert caught.value.retry_after
    # The token goes only to Meta.
    message = app._backend.read(json.loads(wa("w", type="image", image={"id": "EVIL"})))[0]  # type: ignore[attr-defined]
    fetch = message.attachments[0].fetch
    with pytest.raises(Exception, match="unexpected address"):
        await fetch(tmp_path / "x")
    # A command is shown with all its signs.
    await app.send_message(OutboundMessage(chat_id=ANN, text="rm *_a_*", parse_mode="plain"))
    assert "```" in api.bodies("/messages")[-1]["text"]["body"]
    api.refuse = [(PHONE, 401, {"error": {"code": 190}})]
    with pytest.raises(SetupError, match="access token"):
        await app.probe()


# --- WhatsApp through a bridge ---


async def test_whatsapp_bridge(tmp_path: Path) -> None:
    api, secret = Api(), "bridge-secret"
    config = settings(
        "whatsapp", backend="bridge", bridge_url="http://127.0.0.1:9", allowed_users=[ANN]
    )
    rig = rig_for(tmp_path, api, config, {"bridge_secret": secret}, reply("hi"))
    file = {"id": "m1", "kind": "document", "name": "l.txt", "mime": "text/plain"}
    data = {"id": "b1", "from": f"{ANN}@c.us", "text": "hello", "attachments": [file]}
    body = json.dumps(data).encode()

    async def send(at: int, key: str = secret) -> int:
        signed = signature(key, str(at).encode(), b".", body)
        headers = {"X-Dalal-Timestamp": str(at), "X-Dalal-Signature": signed}
        return await post(rig, "/webhooks/whatsapp", body, headers)

    now = int(time.time())
    async with rig.running():
        assert [await send(now, "wrong"), await send(now - 3600), await send(now)] == [
            403,
            403,
            200,
        ]
        await until(lambda: api.bodies("/messages"))
        await rig.settle()
        assert api.bodies("/messages")[0]["text"] == "hi"
        assert "six pears" in rig.provider.requests[0][-1].text
        assert all("x-dalal-signature" in headers for headers in api.headers)


# --- LINE ---


def line_event(id: str, user: str = ANN_LINE, **fields: Any) -> dict[str, Any]:
    source = fields.pop("source", {"type": "user", "userId": user})
    now = int(time.time() * 1000)
    base = {"webhookEventId": id, "replyToken": f"r-{id}", "timestamp": now, "mode": "active"}
    return {**base, "source": source, "type": "message", **fields}


def line_signature(body: bytes, secret: str = "line-secret") -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


async def send_line(rig: Rig, *events: dict[str, Any], secret: str = "line-secret") -> int:
    body = json.dumps({"destination": "Ubot", "events": events}).encode()
    signed = line_signature(body, secret)
    return await post(rig, "/webhooks/line", body, {"X-Line-Signature": signed})


def text(words: str, **more: Any) -> dict[str, Any]:
    return {"type": "text", "id": "1", "text": words, **more}


async def test_line(tmp_path: Path) -> None:
    api = Api()
    config = settings("line", allowed_users=[ANN_LINE], allowed_groups=[GROUP])
    script = (
        *(reply("**hi**"), reply("", call("write", path="a")), reply("done"), reply("pears")),
        reply("group"),
    )
    rig = rig_for(tmp_path, api, config, LINE, *script)
    async with rig.running():
        hello = line_event("e1", message=text("hello"))
        assert await send_line(rig, hello, secret="wrong") == 403
        assert await send_line(rig) == 200  # how LINE checks the address
        assert [await send_line(rig, hello), await send_line(rig, hello)] == [200, 200]
        await until(lambda: api.bodies("/message/reply"))
        await rig.settle()
        assert api.bodies("/message/reply") == [
            {"replyToken": "r-e1", "messages": [{"type": "text", "text": "hi"}]}
        ]

        await send_line(rig, line_event("e2", message=text("write it")))
        await until(lambda: len(api.bodies("/message/reply")) == 2)
        items = api.bodies("/message/reply")[1]["messages"][0]["quickReply"]["items"]
        data = {"data": items[0]["action"]["data"]}
        await send_line(rig, line_event("e3", "U" + "c" * 32, type="postback", postback=data))
        assert rig.tools.calls == []
        await send_line(rig, line_event("e4", type="postback", postback=data))
        await rig.settle()
        assert len(rig.tools.calls) == 1
        # The reply token of the request is used up, so the answer is pushed.
        assert api.bodies("/message/push")[0]["messages"][0]["text"] == "done"
        assert api.bodies("/message/push")[0]["to"] == ANN_LINE

        file = {"type": "file", "id": "77", "fileName": "l.txt", "fileSize": 9}
        await send_line(rig, line_event("e5", message=file))
        await rig.settle()
        assert "six pears" in rig.provider.requests[-1][-1].text

        there = {"type": "group", "groupId": GROUP, "userId": ANN_LINE}
        count = len(rig.provider.requests)
        await send_line(rig, line_event("e6", source=there, message=text("chatter")))
        mention = {"mentionees": [{"index": 3, "length": 6, "isSelf": True}]}
        words = text("😀 @Dalal here", mention=mention)
        await send_line(rig, line_event("e7", source=there, message=words))
        await rig.settle()
        assert len(rig.provider.requests) == count + 1
        assert "@Dalal" not in rig.provider.requests[-1][-1].text


async def test_line_without_push(tmp_path: Path) -> None:
    api = Api()
    app = await adapter_for("line", api, LINE, allow_push=False)
    with pytest.raises(DeliveryError, match="allow_push"):
        await app.send_message(OutboundMessage(chat_id=ANN_LINE, text="late"))
    (tmp_path / "a.txt").write_text("x")
    with pytest.raises(UnsupportedError):
        await app.send_file(OutboundMessage(chat_id=ANN_LINE, text=""), tmp_path / "a.txt")
    assert api.asked == []
    api.refuse = [("/info", 401, {})]
    with pytest.raises(SetupError, match="access token"):
        await app.probe()


async def test_pictures_are_shared_for_a_while(tmp_path: Path) -> None:
    api = Api()
    config = settings("line", allowed_users=[ANN_LINE], public_url="https://x.example")
    async with rig_for(tmp_path, api, config, LINE).running() as rig:
        (tmp_path / "p.png").write_bytes(b"png")
        keeper = rig.gateway.keepers["line"]
        assert keeper.adapter is not None
        message = OutboundMessage(chat_id=ANN_LINE, text="")
        await keeper.adapter.send_file(message, tmp_path / "p.png")
        address = api.bodies("/message/push")[0]["messages"][0]["originalContentUrl"]
        base = f"http://127.0.0.1:{rig.gateway.web.port}"
        async with httpx2.AsyncClient() as client:
            good = await client.get(address.replace("https://x.example", base))
            bad = await client.get(f"{base}/files/guess")
        assert (good.content, bad.status_code) == (b"png", 404)


async def test_a_taken_port_is_said(tmp_path: Path) -> None:
    api = Api()
    async with rig_for(tmp_path, api, settings("line"), LINE).running() as rig:
        config = settings("line")
        config.webhook.port = rig.gateway.web.port
        (tmp_path / "2").mkdir()
        other = rig_for(tmp_path / "2", api, config, LINE)
        with pytest.raises(SetupError, match="port"):
            await other.gateway.web.start()
