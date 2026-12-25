"""IRC. A nickname proves nothing there, so people are known by the account they signed in to."""

from __future__ import annotations

import asyncio
import contextlib
import re
import ssl
import time
import uuid
from collections import deque
from typing import Any, ClassVar

import pydle
import truststore
from pydle.connection import Connection

from dalal.connect.access import RateLimit
from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.config import IrcSettings
from dalal.connect.models import (
    Capability,
    ConnectError,
    DeliveryError,
    InboundMessage,
    OutboundMessage,
)
from dalal.connect.text import cut, to_plain, utf8

_CODES = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?|[\x00-\x1f\x7f]")
_WHOIS_SECONDS = 10.0
_READY_SECONDS = 45.0
_FRESH = 20.0
_BURST, _GAP = 4, 1.0
_LINE = 380
"""Bytes. A line has 512 with the names that the server adds."""


class _Connection(Connection):  # type: ignore[misc]
    """Trusts what the system trusts. The library itself finds no certificates on Windows."""

    def create_tls_context(self) -> ssl.SSLContext:
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


class _Bot(pydle.Client):  # type: ignore[misc]
    RECONNECT_ON_ERROR = False  # the gateway connects again, and does not give up

    def __init__(self, adapter: IrcAdapter, **options: Any) -> None:
        self._adapter = adapter
        self.ready = asyncio.Event()
        super().__init__(**options)

    async def _connect(
        self,
        hostname: str,
        port: int,
        *,
        password: str | None = None,
        tls: bool = False,
        reconnect: bool = False,
    ) -> None:
        self.password, self.encoding = password, "utf-8"
        self._autojoin_channels: list[str] = []
        self.connection = _Connection(hostname, port, tls=tls)
        await self.connection.connect()

    async def handle_forever(self) -> None:
        try:
            await super().handle_forever()
        except Exception:  # the library then still believes that it is connected
            with contextlib.suppress(Exception):
                await self.disconnect(expected=False)

    async def on_connect(self) -> None:
        await super().on_connect()
        self.ready.set()

    async def on_channel_message(self, target: str, by: str, message: str) -> None:
        await self._adapter.handle_incoming((target, by, message))

    async def on_private_message(self, target: str, by: str, message: str) -> None:
        await self._adapter.handle_incoming(("", by, message))


class IrcAdapter(BaseChannelAdapter):
    name: ClassVar[str] = "irc"
    text_limit: ClassVar[int] = _LINE
    max_parts: ClassVar[int] = 15
    whois_seconds: ClassVar[float] = _WHOIS_SECONDS

    def __init__(self, context: Context) -> None:
        super().__init__(context)
        assert isinstance(context.settings, IrcSettings)
        self._settings = context.settings
        self._bot: _Bot | None = None
        self._nicks: dict[str, str] = {}
        """The nickname that an account was last seen with."""
        self._known: dict[str, tuple[str, float]] = {}
        self._sent: deque[float] = deque(maxlen=_BURST)
        self._sending = asyncio.Lock()
        self._asks = RateLimit(6), RateLimit(60)

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.TEXT})

    size = staticmethod(utf8)

    async def probe(self) -> str:
        await self.connect()
        assert self._bot is not None
        nickname = str(self._bot.nickname)
        await self.disconnect()
        return f"{nickname} on {self._settings.server}"

    async def connect(self) -> None:
        settings, secrets = self._settings, self.context.secrets
        password = secrets.get("password", "")
        signs_in = {}
        if password and settings.sasl:
            signs_in = {"sasl_username": settings.nickname, "sasl_password": password}
        self._bot = bot = _Bot(
            self,
            nickname=settings.nickname,
            fallback_nicknames=[f"{settings.nickname}_", f"{settings.nickname}__"],
            username=settings.username,
            realname="Dalal",
            **signs_in,
        )
        try:
            await bot.connect(
                *(settings.server, settings.port),
                password=secrets.get("server_password") or None,
                tls=settings.tls,
            )
            async with asyncio.timeout(_READY_SECONDS):
                await bot.ready.wait()
        except TimeoutError:
            raise ConnectError(f"{settings.server} did not let the bot in.") from None
        except OSError as exc:  # includes a certificate that is not valid
            reason = exc.strerror or type(exc).__name__
            raise ConnectError(f"{settings.server}: {reason}") from exc
        self.account_id = settings.server
        if password and not settings.sasl:
            await bot.rawmsg("PRIVMSG", "NickServ", f"IDENTIFY {password}")
        for channel in settings.channels:
            with contextlib.suppress(pydle.AlreadyInChannel):
                await bot.join(channel)

    async def disconnect(self) -> None:
        bot, self._bot = self._bot, None
        if bot is not None and bot.connected:
            with contextlib.suppress(OSError, TimeoutError):
                await bot.quit("Bye")

    async def health_check(self) -> bool:
        return self._bot is not None and bool(self._bot.connected)

    # --- in ---

    async def handle_incoming(self, payload: Any) -> None:
        channel, nick, raw = payload
        bot = self._bot
        if bot is None or bot.is_same_nick(nick, bot.nickname):
            return
        text, addressed = _CODES.sub("", raw).strip(), True
        if channel:
            text, addressed = self._read(text, str(bot.nickname))
            if not addressed and self.context.settings.group_trigger == "mention_only":
                return  # so that nobody is looked up for chatting with others
        user = await self._account(nick)
        if not user:
            return
        self._nicks[user] = nick
        await self.context.deliver(
            InboundMessage(
                channel=self.name,
                account_id=self.account_id,
                user_id=user,
                username=nick,
                chat_id=channel.lower() if channel else f"@{user}",
                message_id=uuid.uuid4().hex,  # IRC has none, and never sends one twice
                text=text,
                is_group=bool(channel),
                addressed=addressed,
            )
        )

    def _read(self, text: str, me: str) -> tuple[str, bool]:
        if text.startswith(self.context.settings.command_prefix):
            return text, True
        called = re.match(rf"@?{re.escape(me)}\s*[:,]?\s+", text, re.I)
        return (text[called.end() :], True) if called else (text, False)

    async def _account(self, nick: str, *, strict: bool = False) -> str:
        """Who is behind a nickname. Empty if they did not sign in. `strict`: ask again."""
        if self._settings.trust_nicknames:
            return nick.lower()
        each, all = self._asks
        if not strict and not (each.allows(nick.lower()) and all.allows("")):
            return ""
        if self._bot is None:
            return ""
        try:
            async with asyncio.timeout(self.whois_seconds):
                info = await self._bot.whois(nick)
        except (TimeoutError, OSError):
            return ""
        if not isinstance(info, dict) or not info.get("identified"):
            return ""
        account = str(info.get("account") or nick).lower()
        self._known[account] = (nick, time.monotonic())
        return account

    # --- out ---

    async def send_message(self, message: OutboundMessage) -> str:
        target = message.chat_id
        if target.startswith("@"):
            target = await self._nick_of(target[1:])
        text = to_plain(message.text) if message.parse_mode == "markdown" else message.text
        async with self._sending:
            for line in re.split(r"[\r\n]+", text.replace("\0", "")):
                for piece in cut(line, _LINE, utf8):
                    if piece.strip():
                        await self._say(target, piece)
        return ""

    async def _nick_of(self, account: str) -> str:
        """Somebody else may have the nickname by now, and must not get the answer."""
        nick = self._nicks.get(account, account)
        known, at = self._known.get(account, ("", -_FRESH))
        if self._settings.trust_nicknames or (known == nick and time.monotonic() - at < _FRESH):
            return nick
        if await self._account(nick, strict=True) != account:
            raise DeliveryError(f"{account} is not on IRC now.")
        return nick

    async def _say(self, target: str, line: str) -> None:
        """Slowly, because servers throw out who sends too fast."""
        now = time.monotonic()
        if len(self._sent) == _BURST and now - self._sent[0] < _BURST * _GAP:
            await asyncio.sleep(_GAP)
        self._sent.append(time.monotonic())
        bot = self._bot
        if bot is None or not bot.connected:
            raise DeliveryError("IRC is not connected.", retry_after=2)
        try:
            await bot.message(target, line)
        except (OSError, TimeoutError, AttributeError) as exc:  # the connection just went
            raise DeliveryError("IRC is not connected.", retry_after=2) from exc


ADAPTER = IrcAdapter
