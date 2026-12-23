"""Behaviour that only applies inside the PyInstaller program."""

from __future__ import annotations

import sys

import pytest

from dalal.tools.search import WORKER_FLAG, worker_argv
from dalal.tools.shell import clean_env


def test_packaged_program_cleans_the_environment_of_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/mine")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle")
    assert clean_env()["LD_LIBRARY_PATH"] == "/bundle"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    env = clean_env()
    assert env["LD_LIBRARY_PATH"] == "/mine"
    assert "DYLD_LIBRARY_PATH" not in env and "LD_LIBRARY_PATH_ORIG" not in env


def test_packaged_program_is_its_own_search_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    assert WORKER_FLAG not in worker_argv()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker_argv() == [sys.executable, WORKER_FLAG]
