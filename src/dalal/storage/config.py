"""Settings: loading, merging, saving, and trust for project settings."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import platformdirs
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from dalal.connect.config import ConnectSettings
from dalal.core.permissions import Mode


@dataclass(frozen=True)
class ProviderDefaults:
    base_url: str
    """Empty if there is no single address, so that the user has to give one."""
    key_env: str | None = None
    """The usual variable for the key. Used only with the provider's own servers."""
    hosts: str | None = None
    """Pattern for the provider's own host names, besides the one in `base_url`."""
    apis: tuple[str, ...] = ()
    """Accepted values of the `api` setting."""
    key_optional: bool = False
    """There is another way to sign in."""


BUILTIN_PROVIDERS = {
    "anthropic": ProviderDefaults("https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    "openai_compat": ProviderDefaults(
        "https://api.openai.com/v1", "OPENAI_API_KEY", apis=("chat", "responses")
    ),
    "azure": ProviderDefaults(
        "",
        "AZURE_OPENAI_API_KEY",
        hosts=r"[a-z0-9-]+\.(?:openai|services\.ai|cognitiveservices)\.azure\.com",
        apis=("responses", "chat", "messages"),
    ),
    "bedrock": ProviderDefaults(
        "",
        "AWS_BEARER_TOKEN_BEDROCK",
        hosts=r"bedrock-runtime(?:-fips)?\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?",
        key_optional=True,
    ),
}
PROVIDERS = dict(BUILTIN_PROVIDERS)
"""Known providers. Plugins add theirs when they load."""

PROJECT_CONFIG = Path(".dalal") / "config.yaml"

_ENV_PREFIX = "DALAL_"
_ENV_KEYS = (
    *("provider", "model", "mode", "max_turns", "theme", "tokens", "animations"),
    *("base_url", "api", "api_key_env", "max_tokens", "context_window"),
)
# These describe one provider, so they do not carry over when a layer picks another.
_PROVIDER_KEYS = ("model", "base_url", "api", "api_key_env", "max_tokens", "context_window")


class ConfigError(Exception):
    """A configuration problem with a message fit to show the user."""


class _Server(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    timeout: float = Field(default=60, gt=0, le=3600)
    """Seconds allowed for starting, and for each call."""
    trusted: bool = False
    """Believe the server when it marks a tool read-only. Ignored in project settings."""
    tool_details: Literal["auto", "always", "on_demand"] = "auto"
    """When the model gets the descriptions of its tools. `auto`: with every request if they are
    short, and otherwise when it asks for them."""


class StdioServer(_Server):
    type: Literal["stdio"]
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)


class HttpServer(_Server):
    type: Literal["http"]
    url: str
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("must be an http or https address")
        return value


ServerConfig = Annotated[StdioServer | HttpServer, Field(discriminator="type")]
_SERVER_NAME = re.compile(r"[A-Za-z0-9](?:_?[A-Za-z0-9-]){0,30}")


class Profile(BaseModel):
    """A model and where it runs. Never holds a key, only the name of its variable."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api: Literal["chat", "responses", "messages"] | None = None
    """Which API to use, where a server has several."""
    api_key_env: str | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    context_window: int | None = Field(default=None, ge=1)

    @field_validator("base_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("must be an http or https address")
        if parts.username or parts.password:
            raise ValueError("must not contain a user name or password")
        return value.rstrip("/")


class BrowserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    visible: bool = False
    """Show the window while the model works. Scheduled tasks never do."""
    search_url: str = ""
    """A search page to use in place of the search service. {} stands for the words."""

    @field_validator("search_url")
    @classmethod
    def _check_search(cls, value: str) -> str:
        if value and (not value.startswith(("http://", "https://")) or "{}" not in value):
            raise ValueError("must be an address with {} where the words go")
        return value


class SecuritySettings(BaseModel):
    """The check in `core/guard.py`. It looks at tool calls and at what tools return."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    threshold: float = Field(default=0.8, ge=0.01, le=1)
    """How sure it has to be, from 0.01 to 1. Lower asks more often."""
    classifier_url: str = ""
    """A service that also judges what tools return. It gets those texts."""
    classifier_key_env: str = ""
    """The environment variable with its key."""

    @field_validator("classifier_url")
    @classmethod
    def _check_address(cls, value: str) -> str:
        if not value:
            return value
        parts = urlsplit(value)
        local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if not parts.hostname or not (
            parts.scheme == "https" or (parts.scheme == "http" and local)
        ):
            raise ValueError("needs https, or http on this computer")
        return value


class ResearchSettings(BaseModel):
    """What a new research starts with. Each one can have its own."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["md", "txt"] = "md"
    rounds: int = Field(default=3, ge=1, le=10)
    words: int = Field(default=1_500, ge=200, le=10_000)


ToolName = Literal[
    "read_file",
    "write_file",
    "edit_file",
    "list_dir",
    "search",
    "shell",
    "web_search",
    "web_open",
    "web_look",
    "web_act",
    "scheduler",
    "remember",
    "research",
]
"""Built-in tools that the user can turn off."""


class Settings(Profile):
    mode: Mode = Mode.SMART
    max_turns: int = Field(default=40, ge=1)
    theme: Literal["auto", "dark", "light"] = "auto"
    tokens: Literal["normal", "low"] = "normal"
    """How much a chat tells the model about its tools with every request."""
    animations: bool = True
    """Off is calmer, and better over a slow connection. `--no-anim` does it once."""
    profiles: dict[str, Profile] = Field(default_factory=dict)
    """Models to switch between. Read only from the user's own config, see `read_profiles`."""
    extensions: dict[str, ServerConfig] = Field(default_factory=dict)
    """MCP servers by name."""
    disabled_plugins: list[str] = Field(default_factory=list)
    """Read only from the user's own config: a project cannot turn plugins on or off."""

    disabled_tools: list[ToolName] = Field(default_factory=list)
    """Built-in tools that the model does not get. Read only from the user's own config."""

    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    """Read only from the user's own config, see `read_browser`."""

    security: SecuritySettings = Field(default_factory=SecuritySettings)
    """Read only from the user's own config, see `read_security`."""

    research: ResearchSettings = Field(default_factory=ResearchSettings)
    """Read only from the user's own config, see `read_research`."""

    connect: ConnectSettings = Field(default_factory=ConnectSettings)
    """Chat apps. Read only from the user's own config, see `read_connect`."""

    key_storage: Literal["auto", "file"] = "auto"
    """Where typed keys go. Read only from the user's own config. `file` never uses a keyring."""

    @field_validator("extensions")
    @classmethod
    def _check_names(cls, value: dict[str, ServerConfig]) -> dict[str, ServerConfig]:
        for name in value:
            if not _SERVER_NAME.fullmatch(name):
                raise ValueError(
                    "server names use up to 31 letters, digits, dashes and single underscores"
                )
        return value

    @property
    def profile(self) -> dict[str, Any]:
        """The settings that describe the model. Unset ones are None, so all are replaced."""
        return {key: getattr(self, key) for key in Profile.model_fields}

    @property
    def effective_base_url(self) -> str:
        return self.base_url or self._defaults.base_url

    @property
    def is_official_server(self) -> bool:
        """Whether the provider's usual key may be sent to this address."""
        if self.effective_base_url == self._defaults.base_url:
            return True
        parts = urlsplit(self.effective_base_url)
        pattern = self._defaults.hosts
        return (
            pattern is not None
            and parts.scheme == "https"
            and parts.port in {None, 443}
            and re.fullmatch(pattern, parts.hostname or "") is not None
        )

    @property
    def key_optional(self) -> bool:
        return self._defaults.key_optional

    @property
    def _defaults(self) -> ProviderDefaults:
        return PROVIDERS.get(self.provider or "anthropic", ProviderDefaults(""))

    def check_provider(self) -> None:
        """Provider names are open because plugins add to them, so check before use."""
        if self.provider is not None and self.provider not in PROVIDERS:
            raise ConfigError(
                f"Unknown provider: {self.provider}. Choose {', '.join(PROVIDERS)}, "
                "or install the plugin that adds it."
            )
        if self.provider is not None and not self.effective_base_url:
            raise ConfigError(
                f"{self.provider} needs a server address. Run `dalal configure` or set base_url."
            )
        if self.api is not None and self.api not in self._defaults.apis:
            choices = " or ".join(self._defaults.apis) or "no api setting"
            raise ConfigError(f"{self.provider or 'This provider'} takes {choices}, not {self.api}")


def user_data_dir() -> Path:
    return platformdirs.user_data_path("dalal", appauthor=False)


def user_config_dir() -> Path:
    return platformdirs.user_config_path("dalal", appauthor=False, roaming=True)


def read_config(path: Path) -> dict[str, Any]:
    """Read one config file. A missing file is empty."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    return parse_config(text, str(path))


def parse_config(text: str, source: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{source} is not valid YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{source} must contain settings such as `model: ...`")
    _validate(data, source)
    return data


def env_config(env: Mapping[str, str]) -> dict[str, Any]:
    values = {key: env[name] for key in _ENV_KEYS if env.get(name := _ENV_PREFIX + key.upper(), "")}
    _validate(values, "The DALAL_* environment variables")
    return values


def merge(*layers: Mapping[str, Any]) -> Settings:
    """Combine layers, lowest precedence first."""
    merged: dict[str, Any] = {}
    for layer in layers:
        chosen = layer.get("provider")
        if chosen is not None and chosen != merged.get("provider"):
            # Otherwise one provider's key could be sent to another provider's address.
            for key in _PROVIDER_KEYS:
                merged.pop(key, None)
        servers = {**merged.get("extensions", {}), **(layer.get("extensions") or {})}
        merged.update({k: v for k, v in layer.items() if v is not None})
        if servers:
            merged["extensions"] = servers
    return _validate(merged, "The combined configuration")


def change(settings: Settings, changes: Mapping[str, Any]) -> Settings:
    """Settings with some values replaced. None puts a value back to its default."""
    data = settings.model_dump() | dict(changes)
    return _validate({k: v for k, v in data.items() if v is not None}, "These settings")


def read_profiles(path: Path) -> dict[str, Settings]:
    """The user's saved models by name."""
    saved = read_config(path).get("profiles") or {}
    return {name: merge(profile) for name, profile in saved.items()}


def read_browser(path: Path) -> BrowserSettings:
    """A project cannot turn the browser on, or change where searches go."""
    return merge(read_config(path)).browser


def read_security(path: Path) -> SecuritySettings:
    """A project cannot turn the check off, make it blind, or send texts somewhere."""
    return merge(read_config(path)).security


def read_research(path: Path) -> ResearchSettings:
    """A project cannot make a research longer, because that costs the user tokens."""
    return merge(read_config(path)).research


def read_connect(path: Path) -> ConnectSettings:
    """A project cannot let anybody in, or change where messages go."""
    return merge(read_config(path)).connect


def _validate(data: Mapping[str, Any], source: str) -> Settings:
    try:
        return Settings.model_validate(dict(data))
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False)
        )
        raise ConfigError(f"{source}: {problems}") from exc


def save_user_config(path: Path, changes: Mapping[str, Any]) -> None:
    """Update some settings, keeping the rest. A value of None removes the setting."""
    data = read_config(path) | dict(changes)
    data = {key: value for key, value in data.items() if value is not None}
    _validate(data, str(path))
    replace_file(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def replace_file(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        raise ConfigError(f"Cannot write {path}: {exc}") from exc


class TrustStore:
    """Remembers which project settings the user has accepted.

    Trust covers the exact content, so a changed file is shown again. That matters
    because these settings can turn off approvals or redirect requests.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def is_trusted(self, folder: Path, content: str) -> bool:
        return self._load().get(str(folder.resolve())) == digest(content)

    def trust(self, folder: Path, content: str) -> None:
        replace_file(
            self._path,
            json.dumps(self._load() | {str(folder.resolve()): digest(content)}, indent=2),
        )

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()
