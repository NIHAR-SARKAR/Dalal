"""LINE, through the Messaging API. LINE calls a webhook, which needs an https address."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote

import httpx2

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.config import LineSettings
from dalal.connect.media import size_of, write_stream
from dalal.connect.models import (
    Capability,
    ConnectError,
    DeliveryError,
    Fetch,
    InboundMessage,
    MessageAttachment,
    OutboundMessage,
    SetupError,
    action_command,
)
from dalal.connect.text import to_plain, utf16
from dalal.connect.webhooks import Answer, Call

API = "https://api.line.me/v2/bot"
DATA = "https://api-data.line.me/v2/bot"
_TOKEN_SECONDS = 50.0
"""A reply token works once, and for a minute."""
_PICTURES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
_PICTURE_BYTES = 1_000_000
_KINDS = {"image": "image.jpg", "video": "video.mp4", "audio": "audio.m4a", "file": "file"}
_KEPT = 1000


class LineAdapter(BaseChannelAdapter):
    name: ClassVar[str] = "line"
    text_limit: ClassVar[int] = 4800
    max_parts: ClassVar[int] = 5
    typing_seconds: ClassVar[float] = 18.0
    tells_progress: ClassVar[bool] = False  # each message of its own costs quota

    def __init__(self, context: Context) -> None:
        super().__init__(context)
        assert isinstance(context.settings, LineSettings)
        self._settings = context.settings
        self._client = context.client()
        self._tokens: OrderedDict[str, float] = OrderedDict()
        """Reply tokens that were not used yet, and when they came."""

    @property
    def capabilities(self) -> frozenset[Capability]:
        able = {Capability.TEXT, Capability.TYPING, Capability.BUTTONS, Capability.WEBHOOKS}
        return frozenset(able | ({Capability.IMAGE} if self._settings.public_url else set()))

    size = staticmethod(utf16)

    async def _ask(
        self, method: str, path: str, body: Any = None, *, retry_key: str = ""
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.context.secrets['channel_access_token']}"}
        if retry_key:  # LINE then sends it once, however often it is asked
            headers["X-Line-Retry-Key"] = retry_key
        try:
            response = await self._client.request(method, API + path, json=body, headers=headers)
        except httpx2.HTTPError as exc:
            raise DeliveryError(f"LINE: {type(exc).__name__}", retry_after=3) from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        if response.is_success or (retry_key and response.status_code == 409):
            return data
        if response.status_code == 401:
            raise SetupError("LINE does not accept the channel access token.")
        what = data.get("message") or response.status_code
        again = 5 if response.status_code >= 500 else None
        if response.status_code == 429 and "monthly" not in str(what).lower():
            again = 5
        raise DeliveryError(f"LINE: {what}", retry_after=again)

    async def probe(self) -> str:
        try:
            data = await self._ask("GET", "/info")
            return f"{data.get('displayName', '')} ({data.get('basicId', '')})"
        finally:
            await self._client.aclose()

    async def connect(self) -> None:
        self.account_id = str((await self._ask("GET", "/info")).get("userId", ""))
        assert self.context.web is not None
        self.context.web.routes[self._settings.webhook_path] = self._on_call

    async def disconnect(self) -> None:
        web, path = self.context.web, self._settings.webhook_path
        if web is not None and web.routes.get(path) == self._on_call:
            del web.routes[path]
        await self._client.aclose()

    async def health_check(self) -> bool:
        await self._ask("GET", "/info")
        return self.context.web is not None and self.context.web.running

    # --- in ---

    async def _on_call(self, call: Call) -> Answer:
        secret = self.context.secrets["channel_secret"].encode()
        wanted = base64.b64encode(hmac.new(secret, call.body, hashlib.sha256).digest())
        given = call.headers.get("x-line-signature", "").encode()
        if call.method != "POST" or not hmac.compare_digest(given, wanted):
            return Answer(403)
        await self.handle_incoming(call.body)
        return Answer()

    async def handle_incoming(self, payload: Any) -> None:
        """Takes the body of a call whose signature was checked."""
        try:
            data = json.loads(payload)
            if data.get("destination") not in ("", None, self.account_id):
                return
            found = [self._message(event) for event in data.get("events", [])]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.context.report(f"LINE sent something unknown: {type(exc).__name__}")
            return
        for message in found:
            if message is not None:
                await self.context.deliver(message)

    def _message(self, event: dict[str, Any]) -> InboundMessage | None:
        kind, source = event.get("type"), event.get("source") or {}
        if event.get("mode", "active") != "active" or not source.get("userId"):
            return None
        text, addressed, attachments, quoted = "", True, [], ""
        if kind == "postback":
            data = str(event["postback"].get("data", ""))
            text = action_command(data, self._settings.command_prefix) or ""
            if not text:
                return None
        elif kind == "message":
            content = event["message"]
            quoted = str(content.get("quotedMessageId") or "")
            if content["type"] == "text":
                text, addressed = self._read(content)
            elif content["type"] in _KINDS:
                attachments = [self._attachment(content)]
                addressed = False  # a file cannot mention anybody
            else:
                return None
        else:
            return None
        if token := event.get("replyToken"):
            self._tokens[token] = time.monotonic()
            while len(self._tokens) > _KEPT:
                self._tokens.popitem(last=False)
        group = source.get("groupId") or source.get("roomId")
        return InboundMessage(
            channel=self.name,
            account_id=self.account_id,
            user_id=source["userId"],
            chat_id=group or source["userId"],
            message_id=str(event.get("webhookEventId") or event["message"]["id"]),
            text=text,
            attachments=attachments,
            reply_to=quoted,
            timestamp=float(event.get("timestamp", time.time() * 1000)) / 1000,
            is_group=bool(group),
            addressed=addressed,
            metadata={"reply_token": token or ""},
        )

    def _read(self, content: dict[str, Any]) -> tuple[str, bool]:
        text = str(content.get("text", ""))
        addressed = text.startswith(self._settings.command_prefix)
        mentions = (content.get("mention") or {}).get("mentionees", [])
        for mention in sorted(mentions, key=lambda m: -int(m.get("index", 0))):
            if mention.get("isSelf") or mention.get("userId") == self.account_id:
                addressed = True
                raw = text.encode("utf-16-le")  # LINE counts like this
                start = int(mention["index"]) * 2
                end = start + int(mention["length"]) * 2
                text = (raw[:start] + raw[end:]).decode("utf-16-le", errors="ignore")
        return text.strip(), addressed

    def _attachment(self, content: dict[str, Any]) -> MessageAttachment:
        kind = content["type"]
        name = content.get("fileName") or _KINDS[kind]
        fetch = self._fetch(str(content["id"]))
        known = "document" if kind == "file" else kind
        return MessageAttachment.model_validate(
            {"kind": known, "name": name, "size": content.get("fileSize"), "fetch": fetch}
        )

    def _fetch(self, id: str) -> Fetch:
        async def fetch(path: Path) -> None:
            url = f"{DATA}/message/{quote(id, safe='')}/content"
            headers = {"Authorization": f"Bearer {self.context.secrets['channel_access_token']}"}
            try:
                async with self._client.stream("GET", url, headers=headers) as response:
                    if response.status_code != 200:  # 202: LINE still prepares a long video
                        raise ConnectError(f"LINE answered {response.status_code}")
                    await write_stream(response.aiter_bytes(), path, self.context.max_bytes)
            except httpx2.HTTPError as exc:
                raise ConnectError(f"LINE: {type(exc).__name__}") from exc

        return fetch

    # --- out ---

    async def send_message(self, message: OutboundMessage) -> str:
        text = to_plain(message.text) if message.parse_mode == "markdown" else message.text
        content: dict[str, Any] = {"type": "text", "text": text}
        if message.buttons:
            content["quickReply"] = {
                "items": [
                    {
                        "type": "action",
                        "action": {
                            "type": "postback",
                            "label": b.label[:20],
                            "data": b.data,
                            "displayText": b.label,
                        },
                    }
                    for b in message.buttons
                ]
            }
        return await self._send(message, content)

    async def _send(self, message: OutboundMessage, content: dict[str, Any]) -> str:
        """With the free reply token if there is one, and otherwise as a push message."""
        try:
            token = str(message.metadata.get("reply_token", ""))
            came = self._tokens.pop(token, None)
            if came is not None and time.monotonic() - came < _TOKEN_SECONDS:
                body = {"replyToken": token, "messages": [content]}
                try:
                    return _id(await self._ask("POST", "/message/reply", body))
                except DeliveryError:
                    if not self._settings.allow_push:
                        raise
            if not self._settings.allow_push:
                raise DeliveryError(
                    "The answer took longer than LINE lets a reply take, and allow_push is off."
                )
            body = {"to": message.chat_id, "messages": [content]}
            key = str(uuid.uuid4())
            return _id(await self._ask("POST", "/message/push", body, retry_key=key))
        except SetupError as exc:
            raise DeliveryError(str(exc)) from exc

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        if chat_id.startswith("U"):  # LINE shows it only in direct chats
            body = {"chatId": chat_id, "loadingSeconds": 20}
            await self._ask("POST", "/chat/loading/start", body)

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        """LINE takes no files, only addresses of pictures, which it then fetches."""
        mime = _PICTURES.get(path.suffix.lower())
        if not self.can(Capability.IMAGE) or self.context.web is None or mime is None:
            raise self.unsupported(Capability.FILE if mime is None else Capability.IMAGE)
        if size_of(path) > _PICTURE_BYTES:
            raise DeliveryError("LINE takes pictures up to 1 MB from here.")
        url = self._settings.public_url + self.context.web.share(path, mime)
        picture = {"type": "image", "originalContentUrl": url, "previewImageUrl": url}
        await self._send(message, picture)


def _id(data: dict[str, Any]) -> str:
    sent = data.get("sentMessages")
    return str(sent[0].get("id", "")) if isinstance(sent, list) and sent else ""


ADAPTER = LineAdapter
