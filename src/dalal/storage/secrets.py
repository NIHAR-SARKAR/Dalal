"""API keys and redaction."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urlsplit

from dalal.storage.config import PROVIDERS, Settings
from dalal.storage.keyfile import KeyFile
from dalal.storage.keyfile import SecretStoreError as SecretStoreError
from dalal.storage.unlock import Keyring, how_to_install, keyring_state

SERVICE = "dalal"
_LOCKED = "The system keyring is locked. Start `dalal` in a terminal to open it"


class SecretStore(Protocol):
    def get(self, account: str) -> str | None: ...

    def set(self, account: str, secret: str) -> None: ...

    def forget(self, account: str) -> None: ...

    def available(self) -> bool:
        """Whether it can keep a key at all. Many Linux systems without a desktop cannot."""
        ...


class KeyringStore:
    """The library is imported on demand: it loads slowly, and a variable may hold the key."""

    def get(self, account: str) -> str | None:
        state = keyring_state()
        if state is Keyring.NEW:
            return None
        if state is Keyring.LOCKED:
            raise SecretStoreError(_LOCKED)
        import keyring
        import keyring.errors

        try:
            return keyring.get_password(SERVICE, account)
        except keyring.errors.NoKeyringError:
            return None
        except Exception as exc:  # backends raise their own error types
            raise SecretStoreError(f"The system keyring failed: {type(exc).__name__}") from exc

    def set(self, account: str, secret: str) -> None:
        if keyring_state() in (Keyring.NEW, Keyring.LOCKED):
            raise SecretStoreError(_LOCKED)
        import keyring
        import keyring.errors

        try:
            keyring.set_password(SERVICE, account, secret)
        except keyring.errors.NoKeyringError as exc:
            raise SecretStoreError("This system has no keyring") from exc
        except Exception as exc:
            raise SecretStoreError(f"The system keyring failed: {type(exc).__name__}") from exc

    def forget(self, account: str) -> None:
        if keyring_state() in (Keyring.NEW, Keyring.LOCKED):
            return
        import keyring
        import keyring.errors

        try:
            keyring.delete_password(SERVICE, account)
        except (keyring.errors.PasswordDeleteError, keyring.errors.NoKeyringError):
            return  # it was not there
        except Exception as exc:
            raise SecretStoreError(f"The system keyring failed: {type(exc).__name__}") from exc

    def available(self) -> bool:
        if keyring_state() is not Keyring.ELSEWHERE:
            return True
        import keyring
        from keyring.backends import fail

        return not isinstance(keyring.get_keyring(), fail.Keyring)


class SavedKeys:
    """The keyring, and the key file for keys that no keyring could take.

    A key is in one place only, so the file can be asked first: that needs no password.
    """

    def __init__(self, keyring: SecretStore, file: KeyFile, *, only_file: bool = False) -> None:
        self._keyring, self._file, self._only_file = keyring, file, only_file

    def get(self, account: str) -> str | None:
        problem: SecretStoreError | None = None
        try:
            if found := self._file.get(account):
                return found
        except SecretStoreError as exc:
            problem = exc
        found = None if self._only_file else self._keyring.get(account)
        if found is None and problem is not None:
            raise problem
        return found

    def set(self, account: str, secret: str) -> None:
        """Raises if there is no keyring: whether to use the file is for the user to say."""
        if self._only_file:
            self._file.set(account, secret)
            return
        self._keyring.set(account, secret)
        with contextlib.suppress(SecretStoreError):
            self._file.remove(account)

    def forget(self, account: str) -> None:
        self._file.remove(account)
        if not self._only_file:
            self._keyring.forget(account)

    def available(self) -> bool:
        return self._only_file or self._keyring.available()


class SessionKeys:
    """Remembers keys until Dalal closes, so that one works even without a keyring."""

    def __init__(self, store: SecretStore) -> None:
        self._store = store
        self._typed: dict[str, str] = {}

    def get(self, account: str) -> str | None:
        return self._typed.get(account) or self._store.get(account)

    def set(self, account: str, secret: str) -> None:
        self._typed[account] = secret
        self._store.set(account, secret)

    def forget(self, account: str) -> None:
        self._typed.pop(account, None)
        self._store.forget(account)

    def available(self) -> bool:
        return self._store.available()


def key_account(settings: Settings) -> str:
    """Keyring entry name. It includes the server so a key is only sent where it belongs."""
    parts = urlsplit(settings.effective_base_url)
    return f"{settings.provider}@{parts.scheme}://{parts.netloc}"


def server_account(settings: Settings) -> str:
    """Tells one server, API or account from another. Holds no key."""
    return " ".join(filter(None, [key_account(settings), settings.api, settings.api_key_env]))


def key_env_name(settings: Settings) -> str | None:
    """Variable holding the key. The well-known names apply only to the official servers."""
    if settings.api_key_env:
        return settings.api_key_env
    if settings.provider in PROVIDERS and settings.is_official_server:
        return PROVIDERS[settings.provider].key_env
    return None


def find_api_key(settings: Settings, env: Mapping[str, str], store: SecretStore) -> str | None:
    name = key_env_name(settings)
    return (env.get(name, "").strip() if name else "") or store.get(key_account(settings))


def how_to_set(name: str) -> str:
    """How to give a key in a variable, without leaving it in the history of the shell."""
    if os.name == "posix":
        return f"run this before dalal, then paste the key:\n    read -rs {name} && export {name}"
    return f"set {name} before you start dalal"


def no_keyring(name: str) -> str:
    """What to do where keys cannot be kept."""
    for_now = f"For this terminal only, {how_to_set(name)}"
    if command := how_to_install():
        return f"To keep it for good, install a keyring:\n    {command}\n  {for_now}"
    return for_now


def secret_env_names(settings: Settings) -> set[str]:
    """Variables to keep away from commands the model runs."""
    names = {p.key_env for p in PROVIDERS.values() if p.key_env}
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
