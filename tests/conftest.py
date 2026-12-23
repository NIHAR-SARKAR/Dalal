"""Shared by all tests."""

from __future__ import annotations

import pytest

from dalal.cli.commands import keyring as keyring_steps
from dalal.storage import secrets
from dalal.storage.unlock import Keyring


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """The keyring of the computer that runs the tests must not matter, or be touched."""
    for module in (secrets, keyring_steps):
        monkeypatch.setattr(module, "keyring_state", lambda: Keyring.ELSEWHERE)
