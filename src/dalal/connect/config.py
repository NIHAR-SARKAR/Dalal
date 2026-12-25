"""Settings of Dalal Connect. They hold the names of variables, never a token."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from dalal.core.permissions import Mode

Scope = Literal["user", "chat", "thread", "user_chat"]
"""Who shares a conversation. `user_chat`: each person has their own in each chat and thread."""
STRICTNESS = (Mode.CHAT, Mode.APPROVE, Mode.SMART, Mode.AUTO)
"""The modes a chat app can have, the strictest first. Admin mode is for the terminal only."""


def _texts(value: Any) -> Any:
    """Ids are often written as numbers in YAML."""
    if isinstance(value, list):
        return [str(v) if isinstance(v, int) and not isinstance(v, bool) else v for v in value]
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    return value


Ids = Annotated[list[str], BeforeValidator(_texts)]


def _no_admin(value: Mode | None) -> Mode | None:
    if value is Mode.ADMIN:
        raise ValueError("must be chat, approve, smart or auto. Admin mode is for the terminal")
    return value


@dataclass(frozen=True)
class Credential:
    name: str
    variable: str
    label: str
    help: str = ""
    required: bool = True


class ChannelSettings(BaseModel):
    """What all chat apps have in common. Nobody may do anything until they are listed here."""

    model_config = ConfigDict(extra="forbid")

    id_pattern: ClassVar[str] = r".+"
    id_help: ClassVar[str] = ""

    enabled: bool = False
    allowed_users: Ids = Field(default_factory=list)
    owner: Annotated[str, BeforeValidator(lambda v: str(v) if isinstance(v, int) else v)] = ""
    """Who also sees and changes the tasks of the terminal, and what Dalal remembers.
    Empty: the first one in `allowed_users`."""
    allowed_groups: Ids = Field(default_factory=list)
    """Group chats that Dalal answers in, and then only to allowed users."""
    group_trigger: Literal["mention_only", "all"] = "mention_only"
    command_prefix: str = Field(default="/", min_length=1, max_length=3)
    permission_mode: Mode | None = None
    session_scope: Scope | None = None
    user_modes: Annotated[dict[str, Mode], BeforeValidator(_texts)] = Field(default_factory=dict)
    """The most that a user may choose with the command `mode`, instead of the usual one."""
    user_commands: Annotated[dict[str, list[str]], BeforeValidator(_texts)] = Field(
        default_factory=dict
    )
    """The only commands that a user may use. Users who are not here may use all."""

    @classmethod
    def clean_id(cls, value: str) -> str:
        """The form in which ids are compared. Raises ValueError."""
        value = value.strip()
        if not re.fullmatch(cls.id_pattern, value):
            raise ValueError(f"{value!r} is not a user id. {cls.id_help}".strip())
        return value

    @field_validator("allowed_users")
    @classmethod
    def _check_users(cls, value: list[str]) -> list[str]:
        return [cls.clean_id(user) for user in value]

    @field_validator("owner")
    @classmethod
    def _check_owner(cls, value: str) -> str:
        return cls.clean_id(value) if value else ""

    @field_validator("user_modes", "user_commands")
    @classmethod
    def _check_keys(cls, value: dict[str, Any]) -> dict[str, Any]:
        for mode in value.values():
            if isinstance(mode, Mode):
                _no_admin(mode)
        return {cls.clean_id(user): given for user, given in value.items()}

    @field_validator("permission_mode")
    @classmethod
    def _check_mode(cls, value: Mode | None) -> Mode | None:
        return _no_admin(value)

    def allows_group(self, chat: str, place: str = "") -> bool:
        """`place` is what the group is in, such as a server of Discord."""
        return chat in self.allowed_groups

    def credentials(self) -> list[Credential]:
        return []

    def problems(self) -> list[str]:
        """What is missing in the settings themselves, and how to add it."""
        return []


class TelegramSettings(ChannelSettings):
    id_pattern: ClassVar[str] = r"\d{1,20}"
    id_help: ClassVar[str] = "Telegram needs the number, because names can change hands."

    token_env: str = "DALAL_TELEGRAM_TOKEN"

    def credentials(self) -> list[Credential]:
        return [Credential("token", self.token_env, "Bot token", "From @BotFather in Telegram.")]


class DiscordSettings(ChannelSettings):
    id_pattern: ClassVar[str] = r"\d{5,25}"
    id_help: ClassVar[str] = "Discord needs the number: Copy User ID, with developer mode on."

    token_env: str = "DALAL_DISCORD_TOKEN"
    allowed_guilds: Ids = Field(default_factory=list)
    """Servers that Dalal answers in. Empty: only in direct messages."""

    def allows_group(self, chat: str, place: str = "") -> bool:
        return place in self.allowed_guilds or super().allows_group(chat, place)

    def credentials(self) -> list[Credential]:
        help = "From discord.com/developers/applications, page Bot."
        return [Credential("token", self.token_env, "Bot token", help)]


def _is_local(host: str | None) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


class WhatsAppSettings(ChannelSettings):
    id_pattern: ClassVar[str] = r"\d{6,15}"
    id_help: ClassVar[str] = "WhatsApp needs the phone number with its country code, digits only."

    backend: Literal["cloud_api", "bridge"] = "cloud_api"
    access_token_env: str = "DALAL_WHATSAPP_TOKEN"
    phone_number_id_env: str = "DALAL_WHATSAPP_PHONE_ID"
    verify_token_env: str = "DALAL_WHATSAPP_VERIFY_TOKEN"
    app_secret_env: str = "DALAL_WHATSAPP_APP_SECRET"
    api_version: str = Field(default="v23.0", pattern=r"^(?:v\d+\.\d+)$")
    webhook_path: str = Field(default="/webhooks/whatsapp", pattern=r"^(?:/[\w/-]+)$")
    template: str = ""
    """An approved template, sent when there is news more than 24 hours after the last message."""
    template_language: str = "en_US"
    bridge_url: str = ""
    bridge_secret_env: str = "DALAL_WHATSAPP_BRIDGE_SECRET"

    @classmethod
    def clean_id(cls, value: str) -> str:
        return super().clean_id(re.sub(r"[+\s()-]", "", value))

    @field_validator("bridge_url")
    @classmethod
    def _check_bridge(cls, value: str) -> str:
        parts = urlsplit(value)
        if value and not (
            parts.scheme == "https" or (parts.scheme == "http" and _is_local(parts.hostname))
        ):
            raise ValueError("needs https, or http on this computer")
        return value.rstrip("/")

    def credentials(self) -> list[Credential]:
        if self.backend == "bridge":
            help = "A long random text that the bridge knows too. It signs each message."
            return [Credential("bridge_secret", self.bridge_secret_env, "Bridge secret", help)]
        page = "From developers.facebook.com, your app, page WhatsApp > API Setup."
        return [
            Credential("access_token", self.access_token_env, "Access token", page),
            Credential("phone_number_id", self.phone_number_id_env, "Phone number ID", page),
            Credential(
                *("app_secret", self.app_secret_env, "App secret"),
                "Your app, App settings > Basic. It proves that messages come from Meta.",
            ),
            Credential(
                *("verify_token", self.verify_token_env, "Verify token"),
                "Any text you make up. Enter the same one for the webhook in your app.",
            ),
        ]

    def problems(self) -> list[str]:
        if self.backend == "bridge" and not self.bridge_url:
            return ["set bridge_url to the address of your bridge"]
        return []


class LineSettings(ChannelSettings):
    id_pattern: ClassVar[str] = r"U[0-9a-f]{32}"
    id_help: ClassVar[str] = "LINE ids start with U. `dalal connect users` shows who wrote."

    channel_access_token_env: str = "DALAL_LINE_ACCESS_TOKEN"
    channel_secret_env: str = "DALAL_LINE_CHANNEL_SECRET"
    webhook_path: str = Field(default="/webhooks/line", pattern=r"^(?:/[\w/-]+)$")
    allow_push: bool = True
    """Send answers that took longer than a reply token lasts. They count towards your quota."""
    public_url: str = ""
    """The https address of this computer's webhook. Only needed to send pictures."""

    @field_validator("public_url")
    @classmethod
    def _check_public(cls, value: str) -> str:
        if value and urlsplit(value).scheme != "https":
            raise ValueError("needs https, because LINE accepts nothing else")
        return value.rstrip("/")

    def credentials(self) -> list[Credential]:
        page = "From developers.line.biz, your channel, page {}."
        return [
            Credential(
                *("channel_access_token", self.channel_access_token_env, "Channel access token"),
                page.format("Messaging API"),
            ),
            Credential(
                *("channel_secret", self.channel_secret_env, "Channel secret"),
                page.format("Basic settings"),
            ),
        ]


class IrcSettings(ChannelSettings):
    id_pattern: ClassVar[str] = r"[^\s,:!@]{1,64}"
    id_help: ClassVar[str] = "IRC needs the name of the account, without spaces."

    command_prefix: str = Field(default="!", min_length=1, max_length=3)
    server: str = ""
    port: int = Field(default=6697, ge=1, le=65535)
    tls: bool = True
    nickname: str = Field(
        default="DalalBot", pattern=r"^(?:[A-Za-z\[\]\\`_^{|}][\w\[\]\\`^{|}-]{0,29})$"
    )
    username: str = Field(default="dalal", pattern=r"^(?:[\w.-]{1,20})$")
    channels: list[str] = Field(default_factory=list)
    """Joined at the start. Dalal answers in these and in private messages."""
    trust_nicknames: bool = False
    """Believe the nickname instead of asking for the account. Anyone can take a free nickname."""
    sasl: bool = True
    """Sign in while connecting. Off: tell NickServ the password afterwards."""
    password_env: str = "DALAL_IRC_PASSWORD"
    server_password_env: str = "DALAL_IRC_SERVER_PASSWORD"

    @classmethod
    def clean_id(cls, value: str) -> str:
        return super().clean_id(value).lower()

    @field_validator("channels")
    @classmethod
    def _check_channels(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.fullmatch(r"[#&+!][^\s,\x07:]{1,49}", name):
                raise ValueError(f"{name!r} is not a channel such as #dalal. Quote it in YAML")
        return [name.lower() for name in value]

    def allows_group(self, chat: str, place: str = "") -> bool:
        return chat in self.channels

    def credentials(self) -> list[Credential]:
        return [
            Credential(
                *("password", self.password_env, "Password of the bot's account"),
                "Empty if the bot has no account.",
                required=False,
            ),
            Credential(
                *("server_password", self.server_password_env, "Password of the server"),
                "Empty for public networks.",
                required=False,
            ),
        ]

    def problems(self) -> list[str]:
        return [] if self.server else ["set server to the address of the IRC network"]


class Channels(BaseModel):
    model_config = ConfigDict(extra="forbid")

    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    discord: DiscordSettings = Field(default_factory=DiscordSettings)
    whatsapp: WhatsAppSettings = Field(default_factory=WhatsAppSettings)
    line: LineSettings = Field(default_factory=LineSettings)
    irc: IrcSettings = Field(default_factory=IrcSettings)


NAMES = tuple(Channels.model_fields)
LABELS = {
    "telegram": "Telegram",
    "discord": "Discord",
    "whatsapp": "WhatsApp",
    "line": "LINE",
    "irc": "IRC",
}


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    permission_mode: Mode = Mode.SMART
    session_scope: Scope = "user_chat"
    max_concurrent_tasks: int = Field(default=3, ge=1, le=20)

    @field_validator("permission_mode")
    @classmethod
    def _check_mode(cls, value: Mode) -> Mode:
        _no_admin(value)
        return value


class WebhookSettings(BaseModel):
    """The one web server that all chat apps with webhooks share."""

    model_config = ConfigDict(extra="forbid")

    host: str = "127.0.0.1"
    port: int = Field(default=8787, ge=0, le=65535)


class ConnectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    defaults: Defaults = Field(default_factory=Defaults)
    webhook: WebhookSettings = Field(default_factory=WebhookSettings)
    approval_minutes: float = Field(default=10, gt=0, le=1440)
    messages_per_minute: int = Field(default=20, ge=1, le=600)
    max_file_mb: int = Field(default=20, ge=1, le=100)
    channels: Channels = Field(default_factory=Channels)

    def channel(self, name: str) -> ChannelSettings:
        found: ChannelSettings = getattr(self.channels, name)
        return found

    def active(self) -> list[str]:
        return [n for n in NAMES if self.enabled and self.channel(n).enabled]

    def variables(self) -> set[str]:
        """Variables that commands of the model must not see."""
        return {c.variable for n in NAMES for c in self.channel(n).credentials()}
