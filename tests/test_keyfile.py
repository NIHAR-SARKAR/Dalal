"""`secrets.yaml`, which keeps API keys where there is no keyring."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from dalal.cli import startup
from dalal.cli.commands.configure import ask_missing_key
from dalal.cli.mentions import attach
from dalal.cli.prompts import Cancelled
from dalal.core.ports import ToolInputError
from dalal.plugins.loader import Plugins
from dalal.storage import config as cfg
from dalal.storage.config import merge
from dalal.storage.keyfile import KeyFile
from dalal.storage.secrets import SavedKeys, SecretStoreError, SessionKeys, find_api_key
from dalal.tools import builtin_tools
from tests.test_cli_app import home  # noqa: F401  (fixture)
from tests.test_cli_render import make_console
from tests.test_configure import NoKeyring, Rig
from tests.test_storage import MemoryStore

KEY = "the-secret-key"
CLAUDE = merge({"provider": "anthropic", "model": "m"})
OPENAI = merge({"provider": "openai_compat", "model": "m"})


def rig(path: Path, *answers: Any, keyring: MemoryStore, **options: Any) -> tuple[Rig, KeyFile]:
    file = KeyFile(path / "secrets.yaml")
    only_file = options.get("key_storage") == "file"
    store = SessionKeys(SavedKeys(keyring, file, only_file=only_file))
    return Rig(path, *answers, store=store, **options), file


def saved(file: KeyFile, settings: cfg.Settings = CLAUDE) -> str | None:
    """What a Dalal that starts now would find."""
    return find_api_key(settings, {}, SavedKeys(NoKeyring(), file))


async def test_a_key_is_typed_once(tmp_path: Path) -> None:
    first, file = rig(tmp_path, KEY, "Yes", "another-key", keyring=NoKeyring())
    await ask_missing_key(first.setup, CLAUDE)
    await ask_missing_key(first.setup, OPENAI)  # agreed before, so not asked again
    assert first.prompts.answers == []
    assert (saved(file), saved(file, OPENAI)) == (KEY, "another-key")
    elsewhere = merge({"provider": "anthropic", "model": "m", "base_url": "https://example.com"})
    assert saved(file, elsewhere) is None  # another server never gets the key
    assert KEY not in first.text and "secrets.yaml" in first.text and not first.path.exists()
    if os.name == "posix":
        assert file.path.stat().st_mode & 0o777 == 0o600
        file.path.chmod(0o644)
        assert saved(file) == KEY and file.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("answer", ["No", Cancelled])
async def test_saying_no(tmp_path: Path, answer: Any) -> None:
    refused, file = rig(tmp_path, KEY, answer, keyring=NoKeyring())
    await ask_missing_key(refused.setup, CLAUDE)
    assert not file.exists() and "until you leave" in refused.text
    assert find_api_key(CLAUDE, {}, refused.setup.store) == KEY


async def test_a_keyring_comes_first_and_takes_over(tmp_path: Path) -> None:
    keyring = MemoryStore()
    file = KeyFile(tmp_path / "secrets.yaml")
    file.set("anthropic@https://api.anthropic.com", "old-key")
    chat, _ = rig(tmp_path, KEY, keyring=keyring)
    await ask_missing_key(chat.setup, CLAUDE)
    assert KEY in keyring.entries.values() and not file.exists()


async def test_the_file_can_be_chosen(tmp_path: Path) -> None:
    keyring = MemoryStore()
    chat, file = rig(tmp_path, KEY, keyring=keyring, key_storage="file")
    await ask_missing_key(chat.setup, CLAUDE)
    assert not keyring.entries and saved(file) == KEY


def test_broken_files(tmp_path: Path) -> None:
    file = KeyFile(tmp_path / "secrets.yaml")
    keyring = MemoryStore(a="from the keyring")
    for text in (f"a: '{KEY}", f"- {KEY}"):
        file.path.write_text(text)
        with pytest.raises(SecretStoreError) as error:
            SavedKeys(keyring, file).get("other")
        assert KEY not in str(error.value) and error.value.__cause__ is None
        assert SavedKeys(keyring, file).get("a") == "from the keyring"
        with pytest.raises(SecretStoreError):
            file.set("a", "b")
        assert file.path.read_text() == text  # never replaced
    file.path.write_text("")
    assert file.get("a") is None


async def test_the_tools_do_not_open_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg, "user_config_dir", lambda: tmp_path)
    file = KeyFile(tmp_path / "secrets.yaml")
    tools = builtin_tools(tmp_path)
    with pytest.raises(ToolInputError, match="holds keys"):
        await tools.call("write_file", {"path": "secrets.yaml", "content": "x"})
    assert not file.exists()

    file.set("a", KEY)
    os.link(file.path, tmp_path / "copy.txt")
    (tmp_path / "other.txt").write_text(f"{KEY} here too")
    for name in ("secrets.yaml", "copy.txt", str(file.path), "./x/../secrets.yaml"):
        for tool, more in (
            ("read_file", {}),
            ("write_file", {"content": "x"}),
            ("edit_file", {"old_text": KEY, "new_text": "x"}),
            ("search", {"pattern": "."}),
        ):
            with pytest.raises(ToolInputError, match="holds keys"):
                await tools.call(tool, {"path": name, **more})
    found = await tools.call("search", {"pattern": KEY})
    assert found.content.splitlines() == [f"other.txt:1: {KEY} here too"]
    assert file.get("a") == KEY
    assert KEY not in attach("see @secrets.yaml", tmp_path, lambda text: text).text


async def test_a_start_without_questions_finds_it(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(startup, "KeyringStore", NoKeyring)
    file = KeyFile(startup.config_path().with_name("secrets.yaml"))
    file.set("anthropic@https://api.anthropic.com", KEY)
    file.set("unused", "a-key-of-another-model")
    runtime = await startup.prepare(make_console(), {}, ask=None, plugins=Plugins())
    await runtime.mcp.close()
    assert runtime.redact(f"{KEY} a-key-of-another-model").count("[redacted]") == 2


def test_a_project_cannot_choose_the_file(home: Path) -> None:  # noqa: F811
    (home / ".dalal").mkdir()
    (home / ".dalal" / "config.yaml").write_text("key_storage: file\n")
    keys = startup.saved_keys()
    keys.set("a", KEY)
    assert not startup.config_path().with_name("secrets.yaml").exists()
