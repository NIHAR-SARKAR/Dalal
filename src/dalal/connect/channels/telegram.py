"""Telegram, through the Bot API with long polling. No address has to be open to the internet."""

from __future__ import annotations

import contextlib
import warnings
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    ReplyParameters,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import (
    BadRequest,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
)
from telegram.ext import Application, ApplicationBuilder, ContextTypes, TypeHandler

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.media import kind_of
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
from dalal.connect.text import to_html, utf16

_WANTED = ["message", "callback_query"]
_BAD_TOKEN = "Telegram does not accept the bot token. Get it from @BotFather again."


class TelegramAdapter(BaseChannelAdapter):
    name: ClassVar[str] = "telegram"
    text_limit: ClassVar[int] = 4000
    edit_seconds: ClassVar[float] = 3.0  # a group takes 20 messages a minute
    api: ClassVar[str] = "https://api.telegram.org"

    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self._app: Application[Any, Any, Any, Any, Any, Any] | None = None
        self._told = ""

    @property
    def capabilities(self) -> frozenset[Capability]:
        return frozenset(Capability) - {
            Capability.REACTIONS,
            Capability.WEBHOOKS,
            Capability.MESSAGE_DELETE,
        }

    size = staticmethod(utf16)

    @property
    def _bot(self) -> Bot:
        if self._app is None:
            raise DeliveryError("Telegram is not connected.", retry_after=2)
        bot: Bot = self._app.bot
        return bot

    def _make(self) -> Application[Any, Any, Any, Any, Any, Any]:
        builder = ApplicationBuilder().token(self.context.secrets["token"])
        builder = builder.base_url(f"{self.api}/bot").base_file_url(f"{self.api}/file/bot")
        with warnings.catch_warnings():
            # It does not recognise its own files in the packaged program, and complains.
            warnings.filterwarnings("ignore", message=".*should be built via")
            return builder.build()

    async def probe(self) -> str:
        bot = self._make().bot
        try:
            async with bot:
                return f"@{bot.username}"
        except InvalidToken:
            raise SetupError(_BAD_TOKEN) from None
        except TelegramError as exc:
            raise ConnectError(f"Telegram: {exc.message}") from exc

    async def connect(self) -> None:
        self._app = app = self._make()
        app.add_handler(TypeHandler(Update, self._on_update))
        try:
            await app.initialize()
            self.account_id = str(app.bot.id)
            commands = [(name, help) for name, help in self.context.commands.items()]
            with contextlib.suppress(TelegramError):  # only the menu of the app
                await app.bot.set_my_commands(commands)
            await app.start()
            assert app.updater is not None
            await app.updater.start_polling(
                allowed_updates=_WANTED, error_callback=self._on_polling_error
            )
        except InvalidToken:  # its text can hold the token
            raise SetupError(_BAD_TOKEN) from None
        except TelegramError as exc:
            raise ConnectError(f"Telegram: {exc.message}") from exc

    def _on_polling_error(self, error: TelegramError) -> None:
        if error.message != self._told:  # it comes again with every try
            self._told = error.message
            self.context.report(f"Telegram: {error.message}")

    async def disconnect(self) -> None:
        app, self._app = self._app, None
        if app is None:
            return
        if app.updater is not None and app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()

    async def health_check(self) -> bool:
        app = self._app
        if app is None or app.updater is None or not app.updater.running:
            return False
        try:
            await app.bot.get_me()
        except TelegramError as exc:
            raise ConnectError(f"Telegram: {exc.message}") from exc
        return True

    # --- in ---

    async def _on_update(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await self.handle_incoming(update)

    async def handle_incoming(self, payload: Any) -> None:
        update: Update = payload
        if (query := update.callback_query) is not None:
            with contextlib.suppress(TelegramError):  # stops the little clock on the button
                await query.answer()
            prefix = self.context.settings.command_prefix
            text = action_command(query.data or "", prefix)
            if query.message is None or text is None:
                return
            message = query.message if isinstance(query.message, Message) else None
            await self.context.deliver(
                InboundMessage(
                    channel=self.name,
                    account_id=self.account_id,
                    user_id=str(query.from_user.id),
                    username=query.from_user.full_name,
                    chat_id=str(query.message.chat.id),
                    thread_id=_thread(message),
                    message_id=f"button {query.id}",
                    text=text,
                    is_group=query.message.chat.type != "private",
                )
            )
            return
        found = update.message
        if found is None or found.from_user is None or found.from_user.is_bot:
            return
        text, addressed = self._read(found)
        await self.context.deliver(
            InboundMessage(
                channel=self.name,
                account_id=self.account_id,
                user_id=str(found.from_user.id),
                username=found.from_user.full_name,
                chat_id=str(found.chat.id),
                thread_id=_thread(found),
                message_id=str(found.message_id),
                text=text,
                attachments=[self._attachment(*a) for a in _files(found)],
                reply_to=str(found.reply_to_message.message_id) if found.reply_to_message else "",
                timestamp=found.date.timestamp(),
                is_group=found.chat.type != "private",
                addressed=addressed,
            )
        )

    def _read(self, message: Message) -> tuple[str, bool]:
        """The text without the name of the bot, and whether it was meant for the bot."""
        text = message.text or message.caption or ""
        entities = message.parse_entities() or message.parse_caption_entities()
        name = f"@{self._bot.username}".lower()
        answered = message.reply_to_message
        addressed = (
            answered is not None
            and answered.from_user is not None
            and str(answered.from_user.id) == self.account_id
        )
        for entity, part in entities.items():
            if entity.type == MessageEntity.BOT_COMMAND and entity.offset == 0:
                _, at, bot = part.partition("@")
                addressed = not at or f"@{bot}".lower() == name
            elif entity.type == MessageEntity.MENTION and part.lower() == name:
                addressed = True
                text = text.replace(part, "", 1)
            elif entity.type == MessageEntity.TEXT_MENTION and entity.user is not None:
                addressed = addressed or str(entity.user.id) == self.account_id
        return text.strip(), addressed

    def _attachment(
        self, kind: str, file_id: str, name: str, mime: str, size: int | None
    ) -> MessageAttachment:
        return MessageAttachment.model_validate(
            {"kind": kind, "name": name, "mime": mime, "size": size, "fetch": self._fetch(file_id)}
        )

    def _fetch(self, file_id: str) -> Fetch:
        async def fetch(path: Path) -> None:
            try:
                file = await self._bot.get_file(file_id)  # refuses more than 20 MB
                if (file.file_size or 0) > self.context.max_bytes:
                    raise ConnectError("it is too large")
                await file.download_to_drive(path)
            except TelegramError as exc:
                raise ConnectError(f"Telegram: {exc.message}") from exc

        return fetch

    # --- out ---

    async def send_message(self, message: OutboundMessage) -> str:
        keyboard = [InlineKeyboardButton(b.label, callback_data=b.data) for b in message.buttons]
        options: dict[str, Any] = {
            "chat_id": int(message.chat_id),
            "message_thread_id": int(message.thread_id) if message.thread_id else None,
            "reply_markup": InlineKeyboardMarkup([keyboard]) if keyboard else None,
        }
        if message.reply_to.isdecimal():
            options["reply_parameters"] = ReplyParameters(
                int(message.reply_to), allow_sending_without_reply=True
            )
        async with _errors():
            if message.parse_mode == "markdown":
                try:
                    sent = await self._bot.send_message(
                        text=to_html(message.text), parse_mode=ParseMode.HTML, **options
                    )
                    return str(sent.message_id)
                except BadRequest as exc:
                    if "parse" not in exc.message.lower():
                        raise
            sent = await self._bot.send_message(text=message.text, **options)
        return str(sent.message_id)

    async def edit_message(self, chat_id: str, message_id: str, message: OutboundMessage) -> None:
        options: dict[str, Any] = {"chat_id": int(chat_id), "message_id": int(message_id)}
        async with _errors():
            try:
                if message.parse_mode == "markdown":
                    try:
                        await self._bot.edit_message_text(
                            to_html(message.text), parse_mode=ParseMode.HTML, **options
                        )
                        return
                    except BadRequest as exc:
                        if "parse" not in exc.message.lower():
                            raise
                await self._bot.edit_message_text(message.text, **options)
            except BadRequest as exc:
                if "not modified" not in exc.message.lower():
                    raise

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        async with _errors():
            await self._bot.send_chat_action(
                int(chat_id),
                ChatAction.TYPING,
                message_thread_id=int(thread_id) if thread_id else None,
            )

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        async with _errors():
            with path.open("rb") as file:
                await self._bot.send_document(
                    int(message.chat_id),
                    file,
                    caption=message.text or None,
                    filename=path.name,
                    message_thread_id=int(message.thread_id) if message.thread_id else None,
                    read_timeout=120,
                    write_timeout=120,
                )


@contextlib.asynccontextmanager
async def _errors() -> AsyncIterator[None]:
    try:
        yield
    except RetryAfter as exc:
        wait = exc.retry_after
        seconds = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
        raise DeliveryError("Telegram asks to slow down.", retry_after=seconds) from exc
    except (BadRequest, Forbidden) as exc:
        raise DeliveryError(f"Telegram: {exc.message}") from exc
    except NetworkError as exc:
        raise DeliveryError(f"Telegram: {exc.message}", retry_after=2) from exc
    except TelegramError as exc:
        raise DeliveryError(f"Telegram: {exc.message}") from exc


def _thread(message: Message | None) -> str:
    if message is None or not message.is_topic_message:
        return ""
    return str(message.message_thread_id or "")


def _files(message: Message) -> Iterator[tuple[str, str, str, str, int | None]]:
    if message.photo:
        best = message.photo[-1]
        yield "image", best.file_id, "photo.jpg", "image/jpeg", best.file_size
    if message.voice:
        voice = message.voice
        yield "voice", voice.file_id, "voice.ogg", voice.mime_type or "", voice.file_size
    if message.audio:
        audio = message.audio
        name = audio.file_name or "audio.mp3"
        yield "audio", audio.file_id, name, audio.mime_type or "", audio.file_size
    if message.video:
        video = message.video
        name = video.file_name or "video.mp4"
        yield "video", video.file_id, name, video.mime_type or "", video.file_size
    if message.document:
        document = message.document
        mime = document.mime_type or ""
        name = document.file_name or "document"
        yield kind_of(mime), document.file_id, name, mime, document.file_size


ADAPTER = TelegramAdapter
