"""API keys and redaction."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urlsplit

import keyring
import keyring.errors

from dalal.storage.config import Settings

SERVICE = "dalal"
DEFAULT_KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai_compat": "OPENAI_API_KEY"}


class SecretStoreError(Exception):
    """The system keyring could not be used."""


class SecretStore(Protocol):
    def get(self, account: str) -> str | None: ...

    def set(self, account: str, secret: str) -> None: ...


class KeyringStore:
    def get(self, account: str) -> str | None:
        try:
            return keyring.get_password(SERVICE, account)
        except keyring.errors.NoKeyringError:
            return None
        except Exception as exc:  # backends raise their own error types
            raise SecretStoreError(f"The system keyring failed: {type(exc).__name__}") from exc

    def set(self, account: str, secret: str) -> None:
        try:
            keyring.set_password(SERVICE, account, secret)
        except keyring.errors.NoKeyringError as exc:
            raise SecretStoreError("This system has no keyring") from exc
        except Exception as exc:
            raise SecretStoreError(f"The system keyring failed: {type(exc).__name__}") from exc


def key_account(settings: Settings) -> str:
    """Keyring entry name. It includes the server so a key is only sent where it belongs."""
    parts = urlsplit(settings.effective_base_url)
    return f"{settings.provider}@{parts.scheme}://{parts.netloc}"


def key_env_name(settings: Settings) -> str | None:
    """Variable holding the key. The well-known names apply only to the official servers."""
    if settings.api_key_env:
        return settings.api_key_env
    if settings.provider and settings.uses_default_url:
        return DEFAULT_KEY_ENV[settings.provider]
    return None


def find_api_key(settings: Settings, env: Mapping[str, str], store: SecretStore) -> str | None:
    name = key_env_name(settings)
    return (env.get(name, "").strip() if name else "") or store.get(key_account(settings))


def secret_env_names(settings: Settings) -> set[str]:
    """Variables to keep away from commands the model runs."""
    names = set(DEFAULT_KEY_ENV.values())
    return names | {settings.api_key_env} if settings.api_key_env else names


_KEY_PATTERNS = re.compile(
    r"""
    \bsk-(?=[\w-]*\d)[A-Za-z0-9_-]{20,}
    | \bgh[pousr]_[A-Za-z0-9]{36,}
    | \bgithub_pat_[A-Za-z0-9_]{30,}
    | \bxox[abprs]-[A-Za-z0-9-]{10,}
    | \bAKIA[0-9A-Z]{16}\b
    | \bAIza[A-Za-z0-9_-]{35}
    | -----BEGIN\ [A-Z ]*PRIVATE\ KEY-----[\s\S]*?(?:-----END\ [A-Z ]*PRIVATE\ KEY-----|\Z)
    """,
    re.VERBOSE,
)


class Redactor:
    """Replaces known secrets, and text that looks like a common kind of key."""

    MARK = "[redacted]"

    def __init__(self) -> None:
        self._secrets: set[str] = set()

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 8:
            self._secrets.add(secret)

    def __call__(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, self.MARK)
        return _KEY_PATTERNS.sub(self.MARK, text)
