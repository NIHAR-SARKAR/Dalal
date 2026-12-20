"""Settings: loading, merging, saving, and trust for project settings."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import platformdirs
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from dalal.core.permissions import Mode

ProviderName = Literal["anthropic", "openai_compat"]

DEFAULT_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "openai_compat": "https://api.openai.com/v1",
}
PROJECT_CONFIG = Path(".dalal") / "config.yaml"

_ENV_PREFIX = "DALAL_"
_ENV_KEYS = (
    *("provider", "model", "mode", "max_turns", "theme"),
    *("base_url", "api_key_env", "max_tokens", "context_window"),
)
# These describe one provider, so they do not carry over when a layer picks another.
_PROVIDER_KEYS = ("model", "base_url", "api_key_env", "max_tokens", "context_window")


class ConfigError(Exception):
    """A configuration problem with a message fit to show the user."""


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderName | None = None
    model: str | None = None
    mode: Mode = Mode.SMART
    max_turns: int = Field(default=40, ge=1)
    theme: Literal["auto", "dark", "light"] = "auto"
    base_url: str | None = None
    api_key_env: str | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    context_window: int | None = Field(default=None, ge=1)
    extensions: dict[str, Any] = Field(default_factory=dict)
    """Read in Phase 2."""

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

    @property
    def effective_base_url(self) -> str:
        return self.base_url or DEFAULT_BASE_URLS[self.provider or "anthropic"]

    @property
    def uses_default_url(self) -> bool:
        return self.effective_base_url == DEFAULT_BASE_URLS[self.provider or "anthropic"]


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
        merged.update({k: v for k, v in layer.items() if v is not None})
    return _validate(merged, "The combined configuration")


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
    _replace(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def _replace(path: Path, text: str) -> None:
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
        return self._load().get(str(folder.resolve())) == _digest(content)

    def trust(self, folder: Path, content: str) -> None:
        _replace(
            self._path,
            json.dumps(self._load() | {str(folder.resolve()): _digest(content)}, indent=2),
        )

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()
