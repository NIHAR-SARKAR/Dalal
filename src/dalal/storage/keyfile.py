"""`secrets.yaml`: API keys on systems that have no keyring to keep them.

It is plain text that only the user's account can read. It is separate from `config.yaml`, which
people share, and the agent's file tools refuse to open it.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import yaml

from dalal.storage import config as cfg

NAME = "secrets.yaml"
SIGN_INS = "sign-ins.json"
"""Cookies of the browser. Whoever has them is signed in, so this file is as private as a key."""
_HEADER = "# API keys for Dalal, not encrypted. Do not share this file.\n"


class SecretStoreError(Exception):
    """The place that keeps keys could not be used."""


def key_file_path() -> Path:
    return cfg.user_config_dir() / NAME


def browser_folder() -> Path:
    return cfg.user_data_dir() / "browser"


def is_key_file(path: Path) -> bool:
    """Whether it holds keys or sign-ins, also under another spelling or by a hard link."""
    return any(_is_same(path, own) for own in (key_file_path(), browser_folder() / SIGN_INS))


def _is_same(path: Path, own: Path) -> bool:
    try:
        return path.samefile(own)
    except OSError:  # one of them does not exist
        return path == own.parent.resolve() / own.name


class KeyFile:
    def __init__(self, path: Path) -> None:
        self.path = path

    def exists(self) -> bool:
        return self.path.exists()

    def has(self, account: str) -> bool:
        with contextlib.suppress(SecretStoreError):
            return self.get(account) is not None
        return False

    def get(self, account: str) -> str | None:
        return self.read().get(account)

    def set(self, account: str, secret: str) -> None:
        self._write(self.read() | {account: secret})

    def remove(self, account: str) -> None:
        keys = self.read()
        if keys.pop(account, None) is None:
            return
        if keys:
            self._write(keys)
        else:
            self.path.unlink(missing_ok=True)

    def read(self) -> dict[str, str]:
        try:
            if os.name == "posix" and self.path.stat().st_mode & 0o077:
                self.path.chmod(0o600)  # somebody copied or edited it
            data = yaml.safe_load(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError) as exc:
            raise SecretStoreError(f"Cannot read {self.path}: {type(exc).__name__}") from exc
        except yaml.YAMLError:
            # The error itself quotes the file, so it must not be shown or chained.
            raise SecretStoreError(f"{self.path} is not valid YAML") from None
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise SecretStoreError(f"{self.path} must contain lines such as `name: key`")
        return {str(name): str(secret) for name, secret in data.items() if secret}

    def _write(self, keys: dict[str, str]) -> None:
        temporary = self.path.with_name(f"{NAME}.{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.unlink(missing_ok=True)
            # Private from the first moment, and never half written.
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open(handle, "w", encoding="utf-8") as file:
                file.write(_HEADER + yaml.safe_dump(keys, allow_unicode=True))
            temporary.replace(self.path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise SecretStoreError(f"Cannot write {self.path}: {type(exc).__name__}") from exc
