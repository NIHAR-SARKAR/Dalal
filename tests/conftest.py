"""Shared by all tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from dalal.browser import session
from dalal.browser.search import Hit
from dalal.cli import app, repl, startup
from dalal.cli.commands import keyring as keyring_steps
from dalal.storage import secrets
from dalal.storage.unlock import Keyring


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """The keyring of the computer that runs the tests must not matter, or be touched."""
    for module in (secrets, keyring_steps):
        monkeypatch.setattr(module, "keyring_state", lambda: Keyring.ELSEWHERE)


@pytest.fixture(autouse=True)
def nobody_in_particular(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Neither what Dalal knows about whoever runs the tests nor their browser must matter."""
    for module in (app, repl, startup):
        monkeypatch.setattr(module, "workspace_folder", lambda: tmp_path / "about-nobody")
    monkeypatch.setattr(startup, "browser_folder", lambda: tmp_path / "no-browser")
    monkeypatch.setattr(session, "find_browser", lambda data: None)

    async def no_search(query: str, count: int) -> list[Hit]:
        raise AssertionError("tests make no real searches")

    monkeypatch.setattr(session, "search_service", no_search)
    monkeypatch.setattr(session, "search_duckduckgo", no_search)
