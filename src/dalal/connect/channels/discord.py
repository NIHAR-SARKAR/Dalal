"""Discord, through a bot that keeps a connection open. The library handles its heartbeat."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections import OrderedDict
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar

import aiohttp
import discord
from discord import app_commands

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.media import kind_of, write_stream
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
from dalal.connect.text import literal_block, utf16

_BAD_TOKEN = "Discord does not accept the bot token. Reset it on the page Bot of your application."
_KEPT = 200


class _Client(discord.Client):
    def __init__(self, adapter: DiscordAdapter, intents: discord.Intents) -> None:
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self._adapter = adapter
        self.tree = app_commands.CommandTree(self)

    async def on_message(self, message: discord.Message) -> None:
        await self._adapter.handle_incoming(message)

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is discord.InteractionType.component:
            await self._adapter.handle_incoming(interaction)


class DiscordAdapter(BaseChannelAdapter):
    name: ClassVar[str] = "discord"
    text_limit: ClassVar[int] = 1900
    typing_seconds: ClassVar[float] = 8.0

    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self._client: _Client | None = None
        self._running: asyncio.Task[None] | None = None
        self._panels: OrderedDict[str, None] = OrderedDict()
        """Questions, which are shown in a box and so have to be changed in one."""

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset(Capability) - {
            Capability.REACTIONS,
            Capability.WEBHOOKS,
            Capability.MESSAGE_DELETE,
        }

    size = staticmethod(utf16)

    def _make(self) -> _Client:
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.dm_messages = True
        # Without this, Discord gives the text only of direct messages and mentions.
        intents.message_content = self.context.settings.group_trigger == "all"
        return _Client(self, intents)

    async def _login(self, client: _Client) -> None:
        try:
            await client.login(self.context.secrets["token"])
        except discord.LoginFailure:
            raise SetupError(_BAD_TOKEN) from None
        except (discord.HTTPException, aiohttp.ClientError) as exc:
            raise ConnectError(f"Discord: {type(exc).__name__}") from exc

    async def probe(self) -> str:
        client = self._make()
        try:
            await self._login(client)
            return str(client.user)
        finally:
            await client.close()

    async def connect(self) -> None:
        self._client = client = self._make()
        for name, help in self.context.commands.items():
            client.tree.add_command(self._slash(name, help))
        await self._login(client)
        assert client.user is not None
        self.account_id = str(client.user.id)
        try:
            await client.tree.sync()
        except discord.HTTPException as exc:
            self.context.report(f"Discord did not take the slash commands: {exc.text}")
        self._running = running = asyncio.create_task(client.connect(reconnect=True))
        ready = asyncio.create_task(client.wait_until_ready())
        try:
            await asyncio.wait({running, ready}, return_when=asyncio.FIRST_COMPLETED)
            if running.done():
                running.result()
                raise ConnectError("Discord closed the connection.")
        except discord.PrivilegedIntentsRequired:
            raise SetupError(
                "To read all messages of a channel, turn on Message Content Intent on the page Bot "
                "of your application, or set group_trigger to mention_only."
            ) from None
        except (discord.DiscordException, aiohttp.ClientError, OSError) as exc:
            raise ConnectError(f"Discord: {type(exc).__name__}") from exc
        finally:
            ready.cancel()

    def _slash(self, name: str, help: str) -> app_commands.Command[Any, Any, Any]:
        async def callback(interaction: discord.Interaction, text: str = "") -> None:
            await interaction.response.send_message("On it.", ephemeral=True)
            prefix = self.context.settings.command_prefix
            await self._from_interaction(interaction, f"{prefix}{name} {text}".strip())

        return app_commands.Command(name=name, description=help[:100], callback=callback)

    async def disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.close()
        if self._running is not None:
            self._running.cancel()
            await asyncio.gather(self._running, return_exceptions=True)
            self._running = None

    async def health_check(self) -> bool:
        client, running = self._client, self._running
        if client is None or running is None:
            return False
        if running.done():
            if not running.cancelled() and (problem := running.exception()) is not None:
                self.context.report(f"Discord: {type(problem).__name__}")
            return False
        if client.is_closed():
            return False
        if not client.is_ready():
            raise ConnectError("Discord connects again.")  # which the library does by itself
        return True

    # --- in ---

    async def handle_incoming(self, payload: Any) -> None:
        if isinstance(payload, discord.Interaction):
            given: dict[str, Any] = dict(payload.data or {})
            data = str(given.get("custom_id", ""))
            text = action_command(data, self.context.settings.command_prefix)
            with contextlib.suppress(discord.HTTPException):
                await payload.response.defer()
            if text is not None:
                await self._from_interaction(payload, text)
            return
        message: discord.Message = payload
        me = self._client.user if self._client is not None else None
        if message.author.bot or me is None or message.type not in _TYPED:
            return
        answered = message.reference.resolved if message.reference else None
        addressed = me in message.mentions or (
            isinstance(answered, discord.Message) and answered.author.id == me.id
        )
        chat, thread = _where(message.channel)
        await self.context.deliver(
            InboundMessage(
                channel=self.name,
                account_id=self.account_id,
                user_id=str(message.author.id),
                username=message.author.display_name,
                chat_id=chat,
                thread_id=thread,
                message_id=str(message.id),
                text=re.sub(rf"<@!?{me.id}>", "", message.content).strip(),
                attachments=[self._attachment(a) for a in message.attachments],
                reply_to=str(message.reference.message_id or "") if message.reference else "",
                timestamp=message.created_at.timestamp(),
                is_group=message.guild is not None
                or isinstance(message.channel, discord.GroupChannel),
                addressed=addressed,
                metadata={"guild_id": str(message.guild.id) if message.guild else ""},
            )
        )

    async def _from_interaction(self, interaction: discord.Interaction, text: str) -> None:
        if interaction.channel is None:
            return
        chat, thread = _where(interaction.channel)
        await self.context.deliver(
            InboundMessage(
                channel=self.name,
                account_id=self.account_id,
                user_id=str(interaction.user.id),
                username=interaction.user.display_name,
                chat_id=chat,
                thread_id=thread,
                message_id=f"interaction {interaction.id}",
                text=text,
                timestamp=interaction.created_at.timestamp(),
                is_group=interaction.guild_id is not None,
                metadata={"guild_id": str(interaction.guild_id or "")},
            )
        )

    def _attachment(self, file: discord.Attachment) -> MessageAttachment:
        mime = file.content_type or ""
        return MessageAttachment.model_validate(
            {
                "kind": "voice" if file.is_voice_message() else kind_of(mime),
                "name": file.filename,
                "mime": mime,
                "size": file.size,
                "fetch": self._fetch(file.url),
            }
        )

    def _fetch(self, url: str) -> Fetch:
        async def fetch(path: Path) -> None:
            try:
                async with aiohttp.ClientSession() as session, session.get(url) as response:
                    response.raise_for_status()
                    chunks = response.content.iter_chunked(65_536)
                    await write_stream(chunks, path, self.context.max_bytes)
            except aiohttp.ClientError as exc:
                raise ConnectError(f"Discord: {type(exc).__name__}") from exc

        return fetch

    # --- out ---

    def _channel(self, chat_id: str, thread_id: str) -> discord.PartialMessageable:
        """Whatever can take messages: a channel, a thread or a direct chat."""
        if self._client is None:
            raise DeliveryError("Discord is not connected.", retry_after=2)
        return self._client.get_partial_messageable(int(thread_id or chat_id))

    async def send_message(self, message: OutboundMessage) -> str:
        options: dict[str, Any] = {}
        if message.buttons:
            view = discord.ui.View(timeout=None)
            for button in message.buttons:
                good = button.data.startswith("approve:")
                style = discord.ButtonStyle.success if good else discord.ButtonStyle.danger
                view.add_item(
                    discord.ui.Button(label=button.label, custom_id=button.data, style=style)
                )
            view.stop()  # what is pressed comes through on_interaction, also after a restart
            options |= {"view": view, "embed": _panel(message.text)}
        else:
            options["content"] = _content(message)
        async with _errors():
            channel = self._channel(message.chat_id, message.thread_id)
            if message.reply_to.isdecimal():
                options["reference"] = discord.MessageReference(
                    message_id=int(message.reply_to),
                    channel_id=channel.id,
                    fail_if_not_exists=False,
                )
            sent = await channel.send(**options)
        if message.buttons:
            self._panels[str(sent.id)] = None
            while len(self._panels) > _KEPT:
                self._panels.popitem(last=False)
        return str(sent.id)

    async def edit_message(self, chat_id: str, message_id: str, message: OutboundMessage) -> None:
        async with _errors():
            channel = self._channel(chat_id, message.thread_id)
            found = channel.get_partial_message(int(message_id))
            if message_id in self._panels:
                await found.edit(embed=_panel(message.text), view=None)
            else:
                await found.edit(content=_content(message))

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        async with _errors():
            await self._channel(chat_id, thread_id).typing()

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        async with _errors():
            channel = self._channel(message.chat_id, message.thread_id)
            await channel.send(content=message.text or None, file=discord.File(path))


_TYPED = {
    discord.MessageType.default,
    discord.MessageType.reply,
    discord.MessageType.chat_input_command,
}


def _where(channel: Any) -> tuple[str, str]:
    """The channel, and the thread in it if there is one."""
    if isinstance(channel, discord.Thread):
        return str(channel.parent_id), str(channel.id)
    return str(channel.id), ""


def _panel(text: str) -> discord.Embed:
    return discord.Embed(
        title="Dalal asks you", description=literal_block(text), colour=discord.Colour.orange()
    )


def _content(message: OutboundMessage) -> str:
    if message.parse_mode == "markdown":
        return message.text
    escaped = discord.utils.escape_markdown(message.text)
    return escaped if utf16(escaped) <= 2000 else literal_block(message.text)


@contextlib.asynccontextmanager
async def _errors() -> AsyncIterator[None]:
    try:
        yield
    except discord.HTTPException as exc:
        # The library waits by itself when it is told to slow down.
        again = 3 if exc.status >= 500 else None
        raise DeliveryError(f"Discord: {exc.text or exc.status}", retry_after=again) from exc
    except discord.DiscordException as exc:
        raise DeliveryError(f"Discord: {type(exc).__name__}") from exc
    except (aiohttp.ClientError, OSError) as exc:
        raise DeliveryError(f"Discord: {type(exc).__name__}", retry_after=3) from exc


ADAPTER = DiscordAdapter
