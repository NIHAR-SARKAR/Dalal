"""Opening the system's keyring from a terminal. The keyring itself is a stand-in."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dalal.cli import startup
from dalal.cli.commands import keyring as steps
from dalal.cli.commands.configure import ask_missing_key
from dalal.cli.prompts import Cancelled
from dalal.plugins.loader import Plugins
from dalal.storage import config as cfg
from dalal.storage import secrets, unlock
from dalal.storage.config import merge
from dalal.storage.secrets import KeyringStore, SecretStoreError
from dalal.storage.unlock import Keyring
from tests.test_cli_app import home  # noqa: F401  (fixture)
from tests.test_cli_render import make_console
from tests.test_configure import Rig

CLAUDE = merge({"provider": "anthropic", "model": "m"})


class System:
    """A keyring that only its password opens."""

    def __init__(self, state: Keyring, password: str = "right") -> None:
        self.state, self.password = state, password
        self.tried: list[str] = []

    def open(self, password: str) -> bool:
        self.tried.append(password)
        if self.state is Keyring.NEW:
            self.password = password
        if password == self.password:
            self.state = Keyring.OPEN
        return self.state is Keyring.OPEN


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch) -> System:
    found = System(Keyring.LOCKED)
    for module in (secrets, steps):
        monkeypatch.setattr(module, "keyring_state", lambda: found.state)
    monkeypatch.setattr(steps, "open_keyring", found.open)
    return found


async def test_unlocking(system: System, tmp_path: Path) -> None:
    rig = Rig(tmp_path, "", "wrong", "right")
    await steps.open_system_keyring(rig.setup, CLAUDE, create=False)
    assert system.state is Keyring.OPEN and system.tried == ["wrong", "right"]
    assert "did not open" in rig.text and "wrong" not in rig.text and "right" not in rig.text
    await steps.open_system_keyring(rig.setup, CLAUDE, create=True)  # open now, so nothing is asked


async def test_giving_up(system: System, tmp_path: Path) -> None:
    await steps.open_system_keyring(Rig(tmp_path, "a", "b", "c").setup, CLAUDE, create=False)
    rig = Rig(tmp_path, Cancelled)
    await steps.open_system_keyring(rig.setup, CLAUDE, create=False)
    assert system.state is Keyring.LOCKED and "stays locked" in rig.text
    with pytest.raises(SecretStoreError, match="locked"):
        KeyringStore().get("a")
    with pytest.raises(SecretStoreError, match="locked"):
        KeyringStore().set("a", "b")
    assert KeyringStore().available()


async def test_a_new_keyring_is_made_only_when_there_is_a_key_to_keep(
    system: System, tmp_path: Path
) -> None:
    system.state = Keyring.NEW
    assert KeyringStore().get("a") is None
    await steps.open_system_keyring(Rig(tmp_path).setup, CLAUDE, create=False)
    assert not system.tried

    rig = Rig(tmp_path, "the-secret-key", "", "chosen", "chosne", "chosen")
    await ask_missing_key(rig.setup, merge({"provider": "anthropic", "model": "m"}))
    assert system.tried == ["chosen"] and rig.prompts.answers == []
    assert rig.store.get("anthropic@https://api.anthropic.com") == "the-secret-key"
    assert "chosen" not in rig.text


@pytest.mark.parametrize(
    ("changes", "asks"),
    [
        ({"provider": "anthropic"}, 1),
        ({"provider": "openai_compat", "base_url": "http://127.0.0.1:1/v1"}, 0),
    ],
)
async def test_nobody_is_asked_for_a_model_on_this_computer(
    home: Path,  # noqa: F811
    system: System,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
    asks: int,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    cfg.save_user_config(startup.config_path(), {**changes, "model": "m"})
    asked = []

    async def unlocked(_: cfg.Settings) -> None:
        asked.append(1)

    options: dict[str, Any] = {"ask": None, "plugins": Plugins(), "keys": KeyringStore()}
    try:
        runtime = await startup.prepare(make_console(), {}, unlock=unlocked, **options)
        runtime.make_provider(runtime.settings)  # works although the keyring is locked
        await runtime.mcp.close()
    except cfg.ConfigError as exc:
        raise AssertionError(exc) from exc
    except SecretStoreError as exc:
        assert asks and "Start `dalal`" in str(exc)
    assert len(asked) == asks


def test_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert unlock.keyring_state() is Keyring.ELSEWHERE

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(shutil, "which", lambda name: name)
    locked: list[bool | Exception] = [True, False, RuntimeError("no collection")]

    class Collection:
        def __init__(self, _: Any) -> None:
            self.answer = locked.pop(0)

        def is_locked(self) -> bool:
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    bus = SimpleNamespace(close=lambda: None)
    library = SimpleNamespace(dbus_init=lambda: bus, Collection=Collection)
    monkeypatch.setitem(sys.modules, "secretstorage", library)
    assert [unlock.keyring_state() for _ in range(3)] == [Keyring.LOCKED, Keyring.OPEN, Keyring.NEW]
    (tmp_path / "keyrings").mkdir()
    (tmp_path / "keyrings" / "login.keyring").touch()
    locked.append(RuntimeError("did not start"))
    assert unlock.keyring_state() is Keyring.LOCKED

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")  # the desktop asks there
    assert unlock.keyring_state() is Keyring.ELSEWHERE


def test_the_password_goes_only_to_the_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[Any] = []
    monkeypatch.setattr(subprocess, "run", lambda args, **options: runs.append((args, options)))
    monkeypatch.setattr(unlock, "keyring_state", lambda: Keyring.OPEN)
    assert unlock.open_keyring("a password")
    ((args, options),) = runs
    assert options["input"] == b"a password" and "a password" not in str((args, options["env"]))


def test_install_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: name if name == "dnf" else None)
    assert unlock.how_to_install() == "sudo dnf install gnome-keyring"
    assert "dnf" in secrets.no_keyring("X_KEY") and "X_KEY" in secrets.no_keyring("X_KEY")
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert unlock.how_to_install() == ""
