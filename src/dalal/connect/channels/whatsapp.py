"""WhatsApp, through Meta's official Cloud API or a bridge that you run yourself."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import mimetypes
import time
from collections import OrderedDict
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, ClassVar, Protocol, TypeVar
from urllib.parse import quote, urlsplit

import httpx2

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.config import WhatsAppSettings
from dalal.connect.media import kind_of, size_of, write_stream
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
from dalal.connect.text import literal_block, to_whatsapp
from dalal.connect.webhooks import Answer, Call

T = TypeVar("T")
GRAPH = "https://graph.facebook.com"
_MEDIA_HOSTS = (".fbsbx.com", ".facebook.com", ".whatsapp.net")
_CLOSED_WINDOW = 131047
_SLOW_DOWN = {4, 80007, 130429, 131048, 131056}
_BUTTON_TEXT = 1024
_CLOCK_SECONDS = 300
_KEPT = 1000


class Backend(Protocol):
    """What the adapter needs from either way to reach WhatsApp."""

    capabilities: frozenset[Capability]
    account: str

    async def check(self) -> str:
        """Who the credentials belong to. Raises ConnectError."""
        ...

    async def send(self, message: OutboundMessage, text: str) -> str: ...
    async def send_file(self, message: OutboundMessage, path: Path) -> None: ...
    async def typing(self, chat_id: str) -> None: ...
    def refuse(self, call: Call) -> Answer | None:
        """The answer to a call that must not be handled, or that needs no handling."""
        ...

    def read(self, data: Any) -> list[InboundMessage]: ...


def signature(secret: str, *parts: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), b"".join(parts), hashlib.sha256).hexdigest()


class CloudApi:
    capabilities = frozenset(
        {
            *(Capability.TEXT, Capability.IMAGE, Capability.FILE, Capability.AUDIO),
            *(Capability.VOICE, Capability.VIDEO, Capability.TYPING, Capability.BUTTONS),
            Capability.WEBHOOKS,
        }
    )

    def __init__(self, context: Context, client: httpx2.AsyncClient) -> None:
        assert isinstance(context.settings, WhatsAppSettings)
        self._context, self._settings, self._client = context, context.settings, client
        self._secrets = context.secrets
        self.account = self._secrets["phone_number_id"]
        self._last: OrderedDict[str, str] = OrderedDict()
        """The last message of each chat, which the typing sign belongs to."""

    def _url(self, *path: str) -> str:
        return "/".join([GRAPH, self._settings.api_version, *path])

    async def _ask(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._secrets['access_token']}"}
        try:
            response = await self._client.request(method, url, headers=headers, **options)
        except httpx2.HTTPError as exc:
            raise DeliveryError(f"WhatsApp: {type(exc).__name__}", retry_after=3) from exc
        data = _json(response)
        if response.is_success:
            return data
        error = data.get("error")
        error = error if isinstance(error, dict) else {}
        code = error.get("code")
        if response.status_code == 401 or code == 190:
            raise SetupError("WhatsApp does not accept the access token. It may have run out.")
        if code == _CLOSED_WINDOW:
            raise _WindowClosed(
                "WhatsApp allows free messages only for 24 hours after the last one from the user."
            )
        again = 5 if code in _SLOW_DOWN or response.status_code >= 500 else None
        what = error.get("message") or response.status_code
        raise DeliveryError(f"WhatsApp: {what}", retry_after=again)

    async def check(self) -> str:
        fields = {"fields": "display_phone_number,verified_name"}
        data = await self._ask("GET", self._url(self.account), params=fields)
        return f"{data.get('verified_name', '')} {data.get('display_phone_number', '')}".strip()

    async def send(self, message: OutboundMessage, text: str) -> str:
        body: dict[str, Any] = {"type": "text", "text": {"body": text, "preview_url": False}}
        if message.buttons and len(text) <= _BUTTON_TEXT:  # else the commands in the text do
            buttons = [
                {"type": "reply", "reply": {"id": b.data, "title": b.label[:20]}}
                for b in message.buttons[:3]
            ]
            body = {
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": text},
                    "action": {"buttons": buttons},
                },
            }
        if message.reply_to.startswith("wamid."):
            body["context"] = {"message_id": message.reply_to}
        try:
            return await self._post(message.chat_id, body)
        except _WindowClosed:
            await self._knock(message.chat_id)
            raise

    async def _knock(self, chat_id: str) -> None:
        """Send the approved template, which asks the user to write first."""
        if self._settings.template:
            language = {"code": self._settings.template_language}
            template = {"name": self._settings.template, "language": language}
            await self._post(chat_id, {"type": "template", "template": template})

    async def _post(self, to: str, body: dict[str, Any]) -> str:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **body}
        data = await self._ask("POST", self._url(self.account, "messages"), json=body)
        messages = data.get("messages")
        return str(messages[0].get("id", "")) if isinstance(messages, list) and messages else ""

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with path.open("rb") as file:
            data = await self._ask(
                "POST",
                self._url(self.account, "media"),
                data={"messaging_product": "whatsapp", "type": mime},
                files={"file": (path.name, file, mime)},
                timeout=120,
            )
        kind = "image" if mime in {"image/jpeg", "image/png"} else "document"
        content: dict[str, Any] = {"id": data.get("id")}
        if message.text:
            content["caption"] = message.text
        if kind == "document":
            content["filename"] = path.name
        await self._post(message.chat_id, {"type": kind, kind: content})

    async def typing(self, chat_id: str) -> None:
        if last := self._last.get(chat_id):
            body = {
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": last,
                "typing_indicator": {"type": "text"},
            }
            await self._ask("POST", self._url(self.account, "messages"), json=body)

    def refuse(self, call: Call) -> Answer | None:
        if call.method == "GET":  # Meta asks once whether this address is really ours
            token = call.query.get("hub.verify_token", "")
            good = hmac.compare_digest(token.encode(), self._secrets["verify_token"].encode())
            if call.query.get("hub.mode") == "subscribe" and good:
                return Answer(200, call.query.get("hub.challenge", ""))
            return Answer(403)
        wanted = signature(self._secrets["app_secret"], call.body)
        given = call.headers.get("x-hub-signature-256", "")
        return None if hmac.compare_digest(given.encode(), wanted.encode()) else Answer(403)

    def read(self, data: Any) -> list[InboundMessage]:
        found: list[InboundMessage] = []
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                if value.get("metadata", {}).get("phone_number_id") != self.account:
                    continue
                for status in value.get("statuses", []):
                    if status.get("status") == "failed":
                        errors = status.get("errors") or [{}]
                        self._context.report(f"WhatsApp did not deliver: {errors[0].get('title')}")
                names = {
                    c.get("wa_id"): c.get("profile", {}).get("name", "")
                    for c in value.get("contacts", [])
                }
                found += [self._message(m, names) for m in value.get("messages", [])]
        return found

    def _message(self, data: dict[str, Any], names: dict[str, str]) -> InboundMessage:
        kind, sender = data.get("type", ""), str(data["from"])
        given = data.get(kind)
        content: dict[str, Any] = given if isinstance(given, dict) else {}
        text = content.get("body", "") if kind == "text" else content.get("caption", "")
        if kind == "interactive":
            pressed = content.get("button_reply", {}).get("id", "")
            text = action_command(pressed, self._settings.command_prefix) or ""
        attachments = []
        if kind in {"image", "document", "audio", "video"} and content.get("id"):
            mime = str(content.get("mime_type", "")).partition(";")[0]
            name = content.get("filename") or f"{kind}{mimetypes.guess_extension(mime) or ''}"
            what = "voice" if content.get("voice") else kind
            attachments.append(_attachment(what, name, mime, None, self._fetch(content["id"])))
        self._last[sender] = str(data["id"])
        self._last.move_to_end(sender)
        while len(self._last) > _KEPT:
            self._last.popitem(last=False)
        return InboundMessage(
            channel="whatsapp",
            account_id=self.account,
            user_id=sender,
            username=names.get(sender, ""),
            chat_id=sender,
            message_id=str(data["id"]),
            text=text,
            attachments=attachments,
            reply_to=str(data.get("context", {}).get("id", "")),
            timestamp=float(data.get("timestamp") or time.time()),
        )

    def _fetch(self, media: str) -> Fetch:
        async def fetch(path: Path) -> None:
            url = str((await self._ask("GET", self._url(quote(media, safe="")))).get("url", ""))
            parts = urlsplit(url)
            if parts.scheme != "https" or not (parts.hostname or "").endswith(_MEDIA_HOSTS):
                raise ConnectError("the file is at an unexpected address")  # it gets the token
            headers = {"Authorization": f"Bearer {self._secrets['access_token']}"}
            await _download(self._client, url, headers, path, self._context.max_bytes)

        return fetch


class Bridge:
    """Another program of yours that speaks WhatsApp. `docs/connect/whatsapp.md` describes how."""

    capabilities = frozenset(
        {Capability.TEXT, Capability.IMAGE, Capability.FILE, Capability.WEBHOOKS}
    )
    account = "bridge"

    def __init__(self, context: Context, client: httpx2.AsyncClient) -> None:
        assert isinstance(context.settings, WhatsAppSettings)
        self._context, self._settings, self._client = context, context.settings, client
        self._secret = context.secrets["bridge_secret"]

    def _signed(self, body: bytes) -> dict[str, str]:
        now = str(int(time.time()))
        return {
            "X-Dalal-Timestamp": now,
            "X-Dalal-Signature": signature(self._secret, now.encode(), b".", body),
        }

    async def _ask(
        self, method: str, path: str, body: bytes = b"", kind: str = "application/json"
    ) -> dict[str, Any]:
        headers = self._signed(body) | {"Content-Type": kind}
        try:
            response = await self._client.request(
                method, self._settings.bridge_url + path, content=body, headers=headers
            )
        except httpx2.HTTPError as exc:
            raise DeliveryError(f"The bridge: {type(exc).__name__}", retry_after=3) from exc
        if response.is_success:
            return _json(response)
        if response.status_code in (401, 403):
            raise SetupError("The bridge does not accept the secret.")
        again = 5 if response.status_code == 429 or response.status_code >= 500 else None
        raise DeliveryError(f"The bridge answered {response.status_code}.", retry_after=again)

    async def check(self) -> str:
        data = await self._ask("GET", "/health")
        return str(data.get("account") or "bridge")

    async def send(self, message: OutboundMessage, text: str) -> str:
        data = {"chat_id": message.chat_id, "text": text, "reply_to": message.reply_to}
        return str((await self._ask("POST", "/messages", json.dumps(data).encode())).get("id", ""))

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        if size_of(path) > self._context.max_bytes:
            raise DeliveryError("The file is too large.")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        words = {"chat_id": message.chat_id, "name": path.name, "caption": message.text}
        query = "&".join(f"{k}={quote(v, safe='')}" for k, v in words.items())
        await self._ask("POST", f"/files?{query}", await asyncio.to_thread(path.read_bytes), mime)

    async def typing(self, chat_id: str) -> None:
        return

    def refuse(self, call: Call) -> Answer | None:
        if call.method != "POST":
            return Answer(405)
        at = call.headers.get("x-dalal-timestamp", "")
        fresh = at.isdecimal() and abs(time.time() - int(at)) < _CLOCK_SECONDS
        wanted = signature(self._secret, at.encode(), b".", call.body)
        given = call.headers.get("x-dalal-signature", "")
        good = hmac.compare_digest(given.encode(), wanted.encode())
        return None if fresh and good else Answer(403)

    def read(self, data: Any) -> list[InboundMessage]:
        sender = "".join(c for c in str(data["from"]).partition("@")[0] if c.isdecimal())
        attachments = [
            _attachment(
                str(a.get("kind", "document")),
                str(a.get("name", "")),
                str(a.get("mime", "")),
                a.get("size"),
                self._fetch(str(a["id"])),
            )
            for a in data.get("attachments", [])
        ]
        return [
            InboundMessage(
                channel="whatsapp",
                account_id=self.account,
                user_id=sender,
                username=str(data.get("name", "")),
                chat_id=str(data.get("chat_id") or data["from"]),
                message_id=str(data["id"]),
                text=str(data.get("text", "")),
                attachments=attachments,
                reply_to=str(data.get("reply_to", "")),
                timestamp=float(data.get("timestamp") or time.time()),
                is_group=bool(data.get("is_group", False)),
                addressed=bool(data.get("mentioned", False)),
            )
        ]

    def _fetch(self, media: str) -> Fetch:
        async def fetch(path: Path) -> None:
            url = f"{self._settings.bridge_url}/media/{quote(media, safe='')}"
            limit = self._context.max_bytes
            await _download(self._client, url, self._signed(b""), path, limit)

        return fetch


class _WindowClosed(DeliveryError):
    pass


class WhatsAppAdapter(BaseChannelAdapter):
    name: ClassVar[str] = "whatsapp"
    text_limit: ClassVar[int] = 3900
    typing_seconds: ClassVar[float] = 20.0

    def __init__(self, context: Context) -> None:
        super().__init__(context)
        assert isinstance(context.settings, WhatsAppSettings)
        self._path = context.settings.webhook_path
        self._client = context.client()
        kind = CloudApi if context.settings.backend == "cloud_api" else Bridge
        self._backend: Backend = kind(context, self._client)
        self.account_id = self._backend.account

    @property
    def capabilities(self) -> frozenset[Capability]:
        return self._backend.capabilities

    async def probe(self) -> str:
        try:
            return await self._backend.check()
        finally:
            await self._client.aclose()

    async def connect(self) -> None:
        await self._backend.check()
        assert self.context.web is not None
        self.context.web.routes[self._path] = self._on_call

    async def disconnect(self) -> None:
        web = self.context.web
        if web is not None and web.routes.get(self._path) == self._on_call:
            del web.routes[self._path]
        await self._client.aclose()

    async def health_check(self) -> bool:
        await self._backend.check()
        return self.context.web is not None and self.context.web.running

    async def _on_call(self, call: Call) -> Answer:
        if (answer := self._backend.refuse(call)) is not None:
            return answer
        await self.handle_incoming(call.body)
        return Answer()

    async def handle_incoming(self, payload: Any) -> None:
        """Takes the body of a call whose signature was checked."""
        try:
            messages = self._backend.read(json.loads(payload))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.context.report(f"WhatsApp sent something unknown: {type(exc).__name__}")
            return
        for message in messages:
            await self.context.deliver(message)

    async def send_message(self, message: OutboundMessage) -> str:
        text = to_whatsapp(message.text) if message.parse_mode == "markdown" else message.text
        if message.parse_mode == "plain" and any(sign in text for sign in "*_~`"):
            text = literal_block(text)  # or the signs would vanish from a command
        return await self._sent(self._backend.send(message, text))

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        await self._sent(self._backend.send_file(message, path))

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        if not self.can(Capability.TYPING):
            raise self.unsupported(Capability.TYPING)
        await self._backend.typing(chat_id)

    @staticmethod
    async def _sent(work: Awaitable[T]) -> T:
        try:
            return await work
        except SetupError as exc:
            raise DeliveryError(str(exc)) from exc


def _attachment(kind: str, name: str, mime: str, size: Any, fetch: Fetch) -> MessageAttachment:
    known = kind if kind in {"image", "document", "audio", "voice", "video"} else kind_of(mime)
    return MessageAttachment.model_validate(
        {"kind": known, "name": name, "mime": mime, "size": size, "fetch": fetch}
    )


def _json(response: httpx2.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _download(
    client: httpx2.AsyncClient, url: str, headers: dict[str, str], path: Path, limit: int
) -> None:
    try:
        async with client.stream("GET", url, headers=headers) as response:
            if not response.is_success:
                raise ConnectError(f"the server answered {response.status_code}")
            await write_stream(response.aiter_bytes(), path, limit)
    except httpx2.HTTPError as exc:
        raise ConnectError(type(exc).__name__) from exc


ADAPTER = WhatsAppAdapter
